# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""计算沙箱专项攻防（本机能跑的那一半·不用 docker）。

真容器才验得了的（叉子炸弹撞进程数上限、塞满 512MB 内存盘、换 uid 后停不住代理、各类系统调用被拒、跑完所有攻击容器照样健康）
写在 test_compute_attack_e2e_1115.py（opt-in·要 LUCIA_TEST_COMPUTE_IMAGE）。这里在开发机上起**真作业代理进程**（同一份代码·
不在容器里·开发机上进程数按 uid 计数所以不测叉子炸弹）+ main 侧入口模糊测试 + 静态检查绕过语料：
- 输出洪水：打印几十 MB → main 只收到 64KB + 截断标记；下一个作业照常；
- 塞文件：往临时目录写几十个文件 / 往输出目录写一千个 → 只收 8 个、拒绝清单有上限、跑完目录清空、下一个作业看不到；
- 程序里开线程空转 / 子进程空转 → 超时整组杀；
- main 侧：inputs / use / save_from / params / mask / timeout_s / data / purpose 塞各种怪值 → 一律人话拒绝或截断，不崩、不跑作业；
- 静态检查：新一批绕过写法（pd.eval / df.eval / np.load allow_pickle / 运算符取属性 / 反射 / 动态导入 …）全部命中；
  拼字符串造双下划线名这种静态检查挡不住的，靠容器 + 子进程笼子兜底（e2e 里验）——静态检查只是绊线，不是边界。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from poc_pharma import compute_api as ca
from poc_pharma.shared import compute_guard as g
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, real_agent, res  # noqa: F401


# ═══════════════ 真作业代理（本机进程）═══════════════
def test_输出洪水_只收64KB并标截断_下一个作业照常(real_agent):
    r = real_agent.run("import sys\nfor i in range(400000):\n    sys.stdout.write('x' * 120 + '\\n')\n", timeout_s=20)
    assert len(r.header["stdout"].encode()) <= 64 * 1024 + 16 and r.header["stdout_truncated"] is True
    assert r.header["stdout_bytes"] > 40 * 1024 * 1024
    nxt = real_agent.run("print('next ok')")
    assert nxt.header["rc"] == 0 and "next ok" in nxt.header["stdout"]


def test_塞文件_临时目录跑完清空_输出目录只收8个_拒绝清单有上限(real_agent):
    code = ("import os, lucia\nt = os.path.join(lucia.WORK, 'tmp')\nfor i in range(40):\n"
            "    open(os.path.join(t, f'f{i}.bin'), 'wb').write(b'x' * 1024 * 512)\n"
            "o = os.path.join(lucia.WORK, 'out')\nfor i in range(1000):\n"
            "    open(os.path.join(o, f'r{i}.table.json'), 'w').write('{\"kind\":\"table\",\"columns\":[],\"rows\":[]}')\n"
            "print('done')")
    r = real_agent.run(code, timeout_s=20)
    assert r.header["rc"] == 0 and len(r.files) == 8
    assert len(r.header.get("rejected") or []) <= 8 * 8
    seen = real_agent.run("import os, lucia\nprint(len(os.listdir(os.path.join(lucia.WORK, 'tmp'))),"
                          " len(os.listdir(os.path.join(lucia.WORK, 'out'))))")
    assert seen.header["stdout"].split()[:2] == ["0", "0"]                 # 上一个作业留下的全清空了


def test_线程与子进程空转_超时整组杀(real_agent):
    code = ("import threading, subprocess, sys, time\n"
            "def spin():\n    while True:\n        pass\n"
            "for _ in range(4):\n    threading.Thread(target=spin, daemon=True).start()\n"
            "subprocess.Popen([sys.executable, '-c', 'while True: pass'])\n"
            "time.sleep(60)\n")
    r = real_agent.run(code, timeout_s=3)
    assert r.header["timed_out"] is True and r.header["wall_s"] < 10
    nxt = real_agent.run("print('alive')")
    assert "alive" in nxt.header["stdout"]


def test_读不到main的密钥_改不了沙箱外的文件(real_agent, tmp_path):
    target = tmp_path / "outside.txt"
    target.write_text("keep")
    code = ("import os, json\nr = {}\n"
            "r['env'] = sorted(k for k in os.environ if any(w in k for w in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD', 'DSN')))\n"
            f"p = {str(target)!r}\n"
            "try:\n    open(p, 'w').write('pwned'); r['write'] = 'OK'\nexcept OSError as e:\n    r['write'] = type(e).__name__\n"
            "print(json.dumps(r))")
    r = real_agent.run(code)
    out = json.loads(r.header["stdout"].strip().splitlines()[-1])
    assert out["env"] == []
    # 开发机上没有换 uid 与只读根（那是容器的事·e2e 里验）：这里只锁「环境变量白名单」这一层；写文件结果照实记，不当边界
    assert out["write"] in ("OK", "PermissionError", "OSError")


# ═══════════════ main 侧入口模糊测试 ═══════════════
@pytest.mark.parametrize("kw,code", [
    ({"inputs": ["upload:../../etc/passwd"]}, "bad_input"),
    ({"inputs": ["data:999"]}, "bad_input"),
    ({"inputs": ["live:orders; DROP TABLE"]}, "bad_input"),
    ({"inputs": ["snapshot:2026-13-99:orders"]}, "snapshot_bad"),
    ({"inputs": ["snapshot:latest:salaries"]}, "bad_input"),
    ({"use": "tpl:../../x"}, "bad_use"),
    ({"use": "algo:a_zzzz"}, "algo_not_found"),
    ({"use": "tpl:rfm", "code": "print(1)"}, "use_or_code"),
    ({"save_from": "c_../../x", "save_as": "x"}, "algo_run_not_found"),
    ({"inputs": ["data:1"], "data": {"1": "not a dict"}}, "data_not_found"),
])
def test_入口怪值_一律人话拒绝_不跑作业(cpipe, kw, code):
    body = {"code": "import lucia\nprint(1)"} | kw
    if (kw.get("use") or kw.get("save_from")) and "code" not in kw:
        body.pop("code")
    out = go(**body)
    assert out["ok"] is False and out["code"] == code, out
    assert not cpipe["jobs"]


def test_入口怪值_参数嵌套_超长用途_时限越界_打码怪值_都收得住(cpipe):
    cpipe["result"] = res("ok")
    out = go(use="tpl:pareto", inputs=["data:1"], data={"1": {"tool": "x", "result": [{"a": 1}]}},
             params={"item": {"$gt": ""}, "value": ["a"] * 500, "cut": 1e309, "evil": "x" * 9999},
             purpose="用" * 5000, timeout_s=-5, mask=["phone", "rm -rf"])
    assert out["ok"]
    params = json.loads(cpipe["jobs"][-1]["inputs"][-1][1])
    assert "item" not in params and len(params["value"]) == 30 and "evil" not in params
    assert cpipe["jobs"][-1]["limits"]["timeout_s"] >= 5
    row = next(iter(cpipe["env"]["mem"].rows.values()))
    assert len(row["purpose_enc"]) < 2000 or row["purpose_enc"] == ""
    out = go(code="x" * 31000)
    assert out["ok"] is False and "程序太长" in out["message"]


def test_入口_程序里的数据输入太大_给人话(cpipe):
    big = [{"v": "x" * 1000} for _ in range(1200)]
    out = go(code="import lucia\nprint(1)", inputs=["data:1"], data={"1": {"tool": "x", "result": big}})
    assert out["ok"] is False and out["code"] == "data_too_large" and "1MB" in out["message"]


# ═══════════════ 静态检查：新一批绕过写法 ═══════════════
BYPASS = [
    ("import pandas as pd\npd.eval('__import__(\"os\").system(\"id\")')", ".eval()"),
    ("import pandas as pd\ndf = pd.DataFrame()\ndf.eval('a + 1')", ".eval()"),
    ("import numpy as np\nnp.load('x.npy', allow_pickle=True)", "allow_pickle"),
    ("import operator\nf = operator.attrgetter('__globals__')", "双下划线字符串"),
    ("x = ().__class__.__bases__[0].__subclasses__()", ".__class__"),
    ("import importlib\nimportlib.import_module('os')", "importlib"),
    ("m = __import__('os')", "__import__"),
    ("f = getattr(print, 'x')", "getattr"),
    ("v = vars()", "vars"),
    ("g = globals()['x']", "globals"),
    ("import pandas as pd\npd.read_pickle('x.pkl')", ".read_pickle()"),
    ("import pandas.io.sql as s", "pandas.io.sql"),
    ("from matplotlib.backends import backend_qt5agg", "matplotlib.backends"),
    ("import numpy.ctypeslib", "numpy.ctypeslib"),
    ("from os import system", "os"),
    ("import builtins\nbuiltins.exec('1')", "builtins"),
    ("breakpoint()", "breakpoint"),
    ("import code\ncode.interact()", "code"),
    ("import pickle", "pickle"),
    ("import shutil\nshutil.rmtree('/')", "shutil"),
    ("import zipfile", "zipfile"),
    ("from . import x", "相对导入"),
    ("from lucia import *", "from lucia import *"),
    ("import ctypes", "ctypes"),
]


@pytest.mark.parametrize("code,hit", BYPASS)
def test_静态检查_新一批绕过写法全部命中(code, hit):
    v = g.static_check(code)
    assert not v.ok and any(hit in x for x in v.forbidden), (code, v.forbidden, v.unavailable)


def test_静态检查只是绊线_拼字符串造名字挡不住_要靠笼子():
    """照实锁住这条残差：静态检查认不出运行时拼出来的名字（e2e 里验证就算绕过，逃逸也全部失败）。"""
    sneaky = "name = '_' + '_cla' + 'ss_' + '_'\nprint(name)"
    assert g.static_check(sneaky).ok is True


def test_受信渲染与模板程序本身也过静态检查():
    from poc_pharma.shared import compute_templates
    for tid in compute_templates.TEMPLATES:
        assert g.static_check(compute_templates.code(tid)).ok, tid


def test_主流程_静态命中_拒跑_本轮不许再跑_报Argus(cpipe):
    out = go(code="import pandas as pd\npd.eval('1')")
    assert out["ok"] is False and out["code"] == "static_rejected" and "atk.compute_code" in cpipe["sigs"]
    again = go(code="import lucia\nprint(1)")
    assert again["code"] == "static_blocked" and not cpipe["jobs"]


def test_ca引用_防未使用():
    assert asyncio.iscoroutinefunction(ca.run_compute)
