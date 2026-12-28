# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么（与 pyproject 里同类测试文件同口径）
"""（出厂清洗 · 计算沙箱 · 网关）行为锁。

① 计算沙箱身份分离：开发机上能跑的那部分（真降权要 root，在一次性容器里验过）：sweep 小进程认错身份绝不 kill(-1)、容器
   口径下做不到身份分离就不服务、降权在 seccomp 之前、健康检查认「正在跑」、硬时限、版本号能被 compute_tag.sh 取到、编
   排与哨兵接上 unhealthy 重启；
② 出厂闸 ⑥ 认「月-日」开发史叙述（正反例）+ 现存命中已清；
③ 中央专用迁移不进客户镜像；交付包 schema.sql 与镜像同一条剥注释规则、已发迁移剥出来逐字节不变（客户机校验和不变）；
④ 宿主新脚本注释零开发日期。
"""
from __future__ import annotations

import ast
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from poc_pharma.shared import compute_agent as agent

ROOT = Path(__file__).resolve().parents[3]
AGENT = ROOT / "poc_pharma" / "shared" / "compute_agent.py"
# ═══════════════ ① 计算沙箱身份分离 ═══════════════
def _sleeper() -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])


@pytest.mark.parametrize("args", [
    lambda me: [str(me), str(me)],            # 沙箱 uid 与代理 uid 相同
    lambda me: [str(me + 1), str(me + 2)],    # 自己不是那个沙箱 uid
    lambda me: ["0", str(me)],                # 冒充 root
    lambda me: ["x", "y"],                    # 乱写
    lambda me: [],
])
def test_sweep小进程_身份不对一律拒绝_绝不以开发者账号kill全部进程(args) -> None:  # type: ignore[no-untyped-def]
    me = os.getuid()
    victim = _sleeper()
    try:
        p = subprocess.run([sys.executable, "-I", "-B", str(AGENT), "--sandbox-sweep", *args(me)],
                           capture_output=True, timeout=30, check=False)
        assert p.returncode == 2, p
        time.sleep(0.2)
        assert victim.poll() is None, "sweep 认错身份却动了手：开发者账号的进程被杀了"
    finally:
        victim.kill()
        victim.wait(timeout=5)


def test_容器口径_做不到身份分离就不服务(tmp_path: Path) -> None:
    sock = tmp_path / "a.sock"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "COMPUTE_AGENT_SOCK": str(sock),
           "COMPUTE_WORK": str(tmp_path / "w"), "COMPUTE_PRIVSEP": "1"}
    if os.geteuid() == 0:
        pytest.skip("以 root 跑测试时能降权，这条只在普通账号下有意义")
    p = subprocess.run([sys.executable, "-I", "-B", str(AGENT)], env=env, capture_output=True, timeout=30, check=False)
    assert p.returncode == 2 and b"refusing to serve" in p.stderr
    assert not sock.exists(), "拒绝服务时不该建出套接字"


def test_身份分离硬要求时_起子进程那一步也拒(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("COMPUTE_PRIVSEP", "1")
    monkeypatch.setitem(agent._PRIV, "sep", False)
    with pytest.raises(OSError):
        agent._spawn([sys.executable, "-c", "print(1)"], str(tmp_path), dict(agent.DEFAULT_LIMITS))


def test_容器里默认要求身份分离_开发机默认不要求(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COMPUTE_PRIVSEP", raising=False)
    monkeypatch.setenv("COMPUTE_CONTAINER", "1")
    assert agent.privsep_required() is True
    monkeypatch.setenv("COMPUTE_CONTAINER", "0")
    assert agent.privsep_required() is False
    assert agent.sandbox_ids() == (20002, 20002) and agent.agent_ids() == (20001, 20001)


def _func_src(name: str) -> str:
    tree = ast.parse(AGENT.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(AGENT.read_text(encoding="utf-8"), node) or ""
    raise AssertionError(name)


def test_顺序_子进程先降权后装seccomp_代理换uid之后才设不可转储_降权在建套接字之前() -> None:
    cs = _func_src("_child_setup")
    assert cs.index("_drop_to(*drop)") < cs.index("install_seccomp()")
    dp = _func_src("drop_agent_privileges")
    assert dp.index("PR_CAPBSET_DROP") < dp.index("os.setresuid(au, au, au)") < dp.index("_prctl(PR_SET_DUMPABLE, 0)")
    assert "_capset(_KEEP & perm, _KEEP & perm)" in dp
    dt = _func_src("_drop_to")
    assert "os.setgroups([])" in dt and "_capset(0, 0)" in dt and "caps not cleared" in dt
    sv = _func_src("serve")
    assert sv.index("drop_agent_privileges()") < sv.index("srv.bind(path)")
    assert "privsep_required() and not _PRIV[\"sep\"]" in sv and "return 2" in sv


def test_杀进程_身份分离时交给sweep小进程_不再直接killpg() -> None:
    kj = _func_src("_kill_job")
    assert kj.index("if privsep_on():") < kj.index("os.killpg")
    rl = _func_src("run_locked")
    assert "os.killpg" not in rl and "_kill_job(proc)" in rl
    wc = _func_src("_watch_conn")
    assert "os.killpg" not in wc and "_kill_job(proc)" in wc
    kl = _func_src("kill_leftovers")
    assert kl.index("_sandbox_sweep()") < kl.index("in_container")
    sw = _func_src("sweep_main")
    assert "me == 0 or me != su or me == au" in sw and "os.kill(-1, signal.SIGKILL)" in sw


def test_健康检查_正在跑作业没过硬时限就是健康_过了就去问套接字(tmp_path: Path) -> None:
    sock = str(tmp_path / "agent.sock")                  # 套接字不存在（= 跑作业时监听已关）
    assert agent.health(sock, timeout=0.5) is False
    agent._mark_busy(agent.busy_path(sock), time.time() + 60)
    assert agent.busy_until(sock) > time.time() and agent.health(sock, timeout=0.5) is True
    agent._mark_busy(agent.busy_path(sock), time.time() - 1)
    assert agent.health(sock, timeout=0.5) is False, "过了硬时限还标着「正在跑」= 不健康"


def test_硬时限_作业上限加提取加收发余量() -> None:
    lim = dict(agent.DEFAULT_LIMITS, timeout_s=600)
    assert agent.job_budget(lim, False) == 600 + 3 * agent.IO_TIMEOUT + 30
    assert agent.job_budget(lim, True) == 600 + agent.EXTRACT_TIMEOUT + 3 * agent.IO_TIMEOUT + 30
    sv = _func_src("serve")
    assert "threading.Timer(budget, _hard_exit)" in sv and "_mark_busy(bpath" in sv
    assert "jobs >= max_jobs or _DIRTY[\"v\"]" in sv, "收尾删不干净（身份分离下）→ 这个作业完就换新容器"
    assert "os._exit(3)" in _func_src("_hard_exit")


def test_版本号单独一行_compute_tag取得到() -> None:
    p = subprocess.run(["bash", "-c", ". scripts/compute_tag.sh; compute_tag_agent_version"], cwd=ROOT,
                       capture_output=True, text=True, timeout=30, check=False)
    assert p.stdout.strip() == agent.VERSION == "1.2"     # 工具包：多了报告 / 异常提醒 / 同事结论三种产出


def test_selftest以root跑时真走一遍身份分离() -> None:
    st = _func_src("selftest")
    assert "os.geteuid() == 0 and not _privsep_probe()" in st
    pp = _func_src("_privsep_probe")
    assert "os.kill(os.getppid(), signal.SIGSTOP)" in pp and "rc == -signal.SIGKILL" in pp
    assert signal.SIGKILL == 9


_SQL_SED_OLD = (r"^\s*--", r"\s+--\s.*$")
_SQL_SED_NEW = (r"^\s*--", r"\s*--.*$")


def _sed(text: str, rule: tuple[str, str]) -> str:
    out = []
    for line in text.split("\n"):
        if re.match(rule[0], line):
            continue
        out.append(re.sub(rule[1], "", line))
    return "\n".join(out)


# ═══════════════ ④ 宿主新脚本 ═══════════════
_DATE_IN_COMMENT = re.compile(r"(?<![0-9A-Za-z_./:-])(?:0?[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])(?![0-9/:-])"
                              r"|20\d{2}-[01]\d-[0-3]\d")


# ═══════════════ ⑤ 计算镜像明文：剥注释后过出厂闸 ⑥ 同一段规则 ═══════════════
_COMPUTE_FILES = ("poc_pharma/shared/compute_agent.py", "poc_pharma/compute_sandbox/boot.py",
                  "poc_pharma/compute_sandbox/lucia.py", "poc_pharma/compute_sandbox/trusted/extract.py",
                  "poc_pharma/compute_sandbox/trusted/render_chart.py", "poc_pharma/compute_sandbox/trusted/render_plan.py")


def test_硬时限_代理自己卡住_到点退出码3_由编排拉新容器() -> None:
    """真进程：把硬时限缩到 2 秒、让作业处理卡死（模拟代理本身出问题）——到点必须自己退出（退出码 3），
    而不是像原来那样监听已关、进程不退、容器永远不健康。"""
    import shutil
    import tempfile
    tmp_path = Path(tempfile.mkdtemp(prefix="cmphx", dir="/tmp"))     # 套接字路径上限 108 字节：放短目录
    sock = tmp_path / "a.sock"
    wrapper = (
        "import sys, time\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from poc_pharma.shared import compute_agent as ca\n"
        "ca.job_budget = lambda lim, extract: 2.0\n"
        "def _stuck(conn, job, work):\n"
        "    time.sleep(60)\n"
        "ca.run_job = _stuck\n"
        "sys.exit(ca.main(['x']))\n")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "COMPUTE_AGENT_SOCK": str(sock),
           "COMPUTE_WORK": str(tmp_path / "w"), "COMPUTE_SBX_DIR": str(ROOT / "poc_pharma" / "compute_sandbox"),
           "COMPUTE_MAX_NPROC": "100000"}
    proc = subprocess.Popen([sys.executable, "-B", "-c", wrapper], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 10
        while not sock.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert sock.exists()
        import asyncio

        from poc_pharma.shared import compute_client as cc
        os.environ["LUCIA_COMPUTE_SOCK"] = str(sock)
        cc.forget_info()

        async def _go() -> None:
            r, w = await asyncio.open_unix_connection(str(sock))
            await cc._write_frame(w, {"v": 1, "op": "run", "job": "t", "limits": {"timeout_s": 5}, "code_len": 5,
                                      "inputs": [], "extract": False, "trusted": None})
            await cc._write_blob(w, b"pass\n")
            ack = await cc._read_frame(r, 65536)
            assert ack.get("phase") == "accepted"
            busy = agent.busy_until(str(sock))
            assert busy > time.time(), "跑作业时要标着「正在跑·到某时为止」"
            w.close()
        asyncio.run(_go())
        rc = proc.wait(timeout=20)
        assert rc == 3, (rc, proc.stderr.read(500) if proc.stderr else b"")
    finally:
        os.environ.pop("LUCIA_COMPUTE_SOCK", None)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        shutil.rmtree(tmp_path, ignore_errors=True)


def test_身份分离后_HOME在可写的tmp_库的警告行不搅坏受信提取的JSON(monkeypatch: pytest.MonkeyPatch) -> None:
    """一次性容器里真跑出来的坑：/work 归代理（0755）后 ezdxf 建不了 ~/.cache，往输出（stderr 与 stdout 合流）打一行警告，
    受信提取的 JSON 解析失败 → 整次判「提取失败」→ 原样图全被扣。修：HOME 指 /work/tmp + 只取最后那段 JSON。"""
    env = agent.child_env("/work")
    assert env["HOME"] == "/work/tmp" == env["TMPDIR"]
    out = ("Cannot create cache home directory: '/.cache/ezdxf', cache files will not be saved.\n"
           '{"texts": ["a.dxf", "含 {\\"texts\\": 字样的正文"], "failed": [], "truncated": []}').encode()
    monkeypatch.setattr(agent, "run_locked", lambda *a, **k: {"rc": 0, "timed_out": False, "out": out,
                                                                 "out_bytes": len(out)})
    texts, ok, trunc = agent.run_extract("/work", dict(agent.DEFAULT_LIMITS), None)
    assert ok is True and trunc is False and texts == ["a.dxf", '含 {"texts": 字样的正文']
