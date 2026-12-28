# ruff: noqa: N802
"""客户机升级链修复批（D 路 D-01 / D-05 / D-06 / D-07 / D-09 + A 路 A-2 / A-3）的行为锁。

整份 auto_update.sh（现版与 git 历史里的 / 69 / 70 / 71 原版）在临时部署目录里真跑，docker / curl 换成假命令：
① D-01：hostsync 一次性容器只给连 QK_HOST_GPU 都不传的 旧更新器；原版更新器升到本版**不回滚**（它的全栈核对只放过
   kbvision，看到 hostsync「exited」就回滚——反证：硬塞回 hostsync 就真的回滚，证明假环境模拟到了那条判定）；
   原版照旧拿到 hostsync（它没有全栈核对也没有自更新），下一轮新更新器重生成片段时删掉这个孤儿容器；
② D-05：主程序升级没过回滚时，编排片段一并退回升级前那一份（升级前没有就撤掉；已换 Valkey 的机器退回的那份必须仍带 Valkey 段）；
③ D-06 / D-16：已换 Valkey、主编排还是旧 Redis 的机器，用不认 QK_KV 的镜像生成的片段（没有 Valkey 段）一律拒收、保留原片段并上报；
   镜像「无编排要求」也不撤片段；
④ A-2：缓存库换代在切换**之前**取不到带 Valkey 段的片段 → 按「本轮没做、下次再试」计数，不写回退记录、不标坏、新卷删掉；
⑤ A-3：装机重跑取不到编排项目名（compose config 失败）且本机还有 *_redis_data 旧卷 → 停下，绝不记成 QK_KV=valkey；
⑥ D-07：同版本轮识别镜像「比主程序旧」（版本段不同 / 清单 sha 变了）也补装，补完记 sha 不来回重下；
⑦ Mac bash 3.2 真跑（本机有 bash:3.2 镜像才跑）与三份基础编排（新 / /）× 片段形状的 docker compose config。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from poc_pharma.shared import deploy_requirements as dr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="需要 bash")


def _git_show(ref: str) -> str | None:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "show", ref], capture_output=True, text=True, check=True,
                              timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def _frag(env: dict[str, str]) -> str:
    """像更新器那样调 python -m deploy_requirements（只带指定的环境变量）。"""
    base = {k: v for k, v in os.environ.items() if not k.startswith("QK_")}
    return subprocess.run([sys.executable, "-m", "poc_pharma.shared.deploy_requirements"], cwd=ROOT,
                          env={**base, "PYTHONPATH": str(ROOT), **env}, capture_output=True, text=True,
                          check=True).stdout


# ═══════════════ ① 片段：hostsync 只给 旧更新器 ═══════════════
def test_片段_只有不传QK_HOST_GPU的旧更新器才带hostsync() -> None:
    assert "hostsync" in yaml.safe_load(_frag({}))["services"], "1.3.68 更新器一个 -e 都不传 → 要靠 hostsync 拿新更新器"
    for env in ({"QK_HOST_GPU": "0"}, {"QK_HOST_GPU": "1"}, {"QK_HOST_GPU": "1", "QK_HOST_WSL": "0", "QK_KV": ""},
                {"QK_HOST_GPU": "0", "QK_HOSTSYNC": "0"}):
        assert "hostsync" not in yaml.safe_load(_frag(env))["services"], env
    assert "hostsync" in yaml.safe_load(_frag({"QK_HOST_GPU": "1", "QK_HOSTSYNC": "1"}))["services"], "显式要就给"
    assert "hostsync" not in yaml.safe_load(_frag({"QK_HOSTSYNC": "0"}))["services"], "显式不要就不给"
    assert "hostsync" in yaml.safe_load(dr.compose_override(hostsync=True))["services"]
    assert "hostsync" not in yaml.safe_load(dr.compose_override(hostsync=False))["services"]
    a = yaml.safe_load(dr.compose_override(False, hostsync=True))
    b = yaml.safe_load(dr.compose_override(False, hostsync=False))
    del a["services"]["hostsync"]
    assert a == b, "除了 hostsync 这一个服务，片段其它部分逐项相同"


def test_hostsync段与1371发出去的逐字相同() -> None:
    old = _git_show("v1.3.71:poc_pharma/shared/deploy_requirements.py")
    if old is None:
        pytest.skip("没有 v1.3.71 标签")
    m = re.search(r"(?ms)^  hostsync:\n.*?max-file: \"2\"}\n", old)
    assert m, "v1.3.71 里找不到 hostsync 段"
    assert dr._HOSTSYNC == m.group(0), "容器定义一字不改（只是不再给已会自更新的更新器）"


FAKE_CURL = r'''#!@PY@
import json, os, shutil, sys
D = os.environ["FAKE_DIR"]
a = sys.argv[1:]
url = [x for x in a if x.startswith("http")][-1]
with open(os.path.join(D, "curl.log"), "a") as f:
    f.write(("POST " if "POST" in a else "GET ") + url + " " + (a[a.index("-d") + 1] if "-d" in a else "") + "\n")
if "-o" in a:
    urls = json.load(open(os.path.join(D, "urls.json")))
    if url not in urls:
        sys.exit(22)
    shutil.copyfile(urls[url], a[a.index("-o") + 1]); sys.exit(0)
if "/health" in url:
    sys.exit(int(os.environ.get("FAKE_HEALTH_RC", "0")))
sys.exit(0)
'''


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _services(txt: str) -> set[str]:
    return set((yaml.safe_load(txt) or {}).get("services") or {}) if txt else set()


# ═══════════════ ② D-05：回滚时编排片段一并退回 ═══════════════
def _old_override() -> str:
    return "# 升级前那一份（由上一版镜像生成）\n" + dr.compose_override(False, hostsync=False)


def test_D07_判定给出同版本的version字段() -> None:
    from poc_pharma.shared import release_manifest as rm
    man = {"version": "1.3.72", "images": {"amd64": {"url": "u", "sha256": "s"}},
           "kbv_images": {"amd64": {"url": "https://x/k.tar.gz", "sha256": "k" * 64}}}
    orig = rm.verify_manifest
    rm.verify_manifest = lambda payload, pub: man   # type: ignore[assignment]
    try:
        same = rm.decide_update("1.3.72", {}, b"", "amd64", now_ts=0)
        assert same["update"] is False and same["version"] == "1.3.72" and same["kbv_sha256"] == "k" * 64
        newer = rm.decide_update("1.3.73", {}, b"", "amd64", now_ts=0)
        assert newer["update"] is False and "version" not in newer and "kbv_url" not in newer
    finally:
        rm.verify_manifest = orig   # type: ignore[assignment]


def _compose_ok() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0
