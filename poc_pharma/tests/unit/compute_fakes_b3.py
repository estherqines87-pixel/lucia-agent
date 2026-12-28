"""计算沙箱测试共用的替身（不是测试文件·被 test_compute_*_1115.py 导入）。

- `cenv`：main 侧假缓存库 / 假账号 / 能力走出厂 / 总开关开 / 私有化 / 计算环境在；运行记录进内存库（compute_runs.MemBackend）。
- `cpipe`：在 cenv 之上换掉 compute_client.run（按作业返回预设结果）与受管制名单。
- `real_agent`：在本机起**真作业代理进程**（与容器里同一份代码·双保险模式一个进程跑多个作业·不在容器里），模板端到端用。
写法照 test_compute_sandbox_1107 的 env / pipeline 与 test_compute_agent_protocol 的 agent（同口径）。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import compute_api as ca
from poc_pharma.shared import compute_client as cc
from poc_pharma.shared import compute_guard as g
from poc_pharma.shared import compute_runs as cr

PKG = Path(__file__).resolve().parents[2]
NAMES = {"管制品A", "GEN-A", "P0099", "国药准字H001", "受管制品类"}
HOST_LIMITS = {"timeout_s": 20, "mem_mb": 1536, "cpu_s": 40, "fsize_mb": 64, "nproc": 100000}
_ORIG_RUN = cc.run          # 真作业代理用原函数（cpipe 会把 cc.run 换成替身）


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, ex: Any = None, nx: bool = False) -> bool:
        if nx and k in self.kv:
            return False
        self.kv[k] = v
        return True

    async def delete(self, *ks: str) -> int:
        n = 0
        for k in ks:
            n += self.kv.pop(k, None) is not None
        return n

    async def incr(self, k: str) -> int:
        self.kv[k] = int(self.kv.get(k) or 0) + 1
        return int(self.kv[k])

    async def expire(self, k: str, t: Any) -> bool:
        return True


USERS = {7: ("boss", 1, "active"), 8: ("manager", 1, "active"), 9: ("sales", 1, "active"),
         10: ("sales", 1, "disabled"), 12: ("boss", 2, "active")}


def live(env: dict[str, Any], chat_id: str) -> None:
    env["r"].kv[f"compute:live:{chat_id}"] = "t1"


@pytest.fixture
def cenv(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    r = FakeRedis()
    caps: dict[tuple[int, str], bool] = {}
    users = dict(USERS)

    async def _redis() -> FakeRedis:
        return r

    async def _user(chat_id: str) -> dict[str, Any] | None:
        m = ca.HUB_RE.match(chat_id or "")
        if not m:
            return None
        eid, uid = int(m.group(1)), int(m.group(2))
        u = users.get(uid)
        if not u or u[1] != eid or u[2] != "active":
            return None
        return {"user_id": uid, "account": f"u{uid}", "name": f"人{uid}", "role": u[0], "enterprise_id": eid,
                "conv": m.group(3)}

    async def _cap(user: dict[str, Any]) -> bool:
        if user["role"] == "boss":
            return True
        v = caps.get((user["enterprise_id"], f"user:{user['user_id']}"))
        if v is None:
            v = caps.get((user["enterprise_id"], f"role:{user['role']}"))
        return ca.factory_allowed(user["role"]) if v is None else v

    async def _avail(wait: float = 0.0) -> bool:
        return True

    mem = cr.MemBackend()
    monkeypatch.setattr(ca, "_redis", _redis)
    monkeypatch.setattr(ca, "_user_from_chat", _user)
    monkeypatch.setattr(ca, "capability_allowed", _cap)
    monkeypatch.setattr(ca, "flag_on", lambda eid: True)
    monkeypatch.setattr(ca, "_hosted_closed", lambda eid: False)
    monkeypatch.setattr(cc, "available", _avail)
    monkeypatch.setattr(cr, "_backend", mem)
    return {"r": r, "caps": caps, "users": users, "mem": mem}


@pytest.fixture
def cpipe(cenv: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    jobs: list[dict[str, Any]] = []
    state: dict[str, Any] = {"names": set(NAMES), "result": None, "render": [], "sigs": [], "jobs": jobs}

    async def _run(**k: Any) -> cc.JobResult:
        jobs.append(k)
        if k.get("trusted"):
            return cc.JobResult(header={"rc": 0, "files": []}, files=state["render"])
        res = state["result"]
        return res(k) if callable(res) else res

    async def _names() -> set[str] | None:
        return state["names"]

    async def _taint(cid: str) -> None:
        state.setdefault("taint", []).append(cid)
    monkeypatch.setattr(cc, "run", _run)
    monkeypatch.setattr(g, "restricted_names", _names)
    monkeypatch.setattr(ca, "_taint", _taint)
    monkeypatch.setattr(ca, "_argus", lambda eid, code, key, sev, title, detail, ttl=0: state["sigs"].append(code))
    live(cenv, "dash:1:7:main")
    live(cenv, "dash:1:8:main")
    live(cenv, "dash:1:9:main")
    state["env"] = cenv
    return state


def table_bytes(cols: list[Any], rows: list[list[Any]], fmt: str = "xlsx") -> bytes:
    return json.dumps({"kind": "table", "fmt": fmt, "columns": cols, "rows": rows}, ensure_ascii=False).encode()


def res(stdout: str = "", files: list[tuple[dict[str, Any], bytes]] | None = None, rc: int = 0, timed_out: bool = False,
        extracted: list[str] | None = None) -> cc.JobResult:
    files = files or []
    return cc.JobResult(header={"rc": rc, "timed_out": timed_out, "stdout": stdout, "extracted_text": extracted or [],
                                "extract_ok": True, "files": [f for f, _b in files], "wall_s": 1.2, "cpu_s": 1.0,
                                "maxrss_mb": 120, "stdout_bytes": len(stdout), "leftover_killed": 0, "rejected": []},
                        files=files)


def go(chat_id: str = "dash:1:7:main", **kw: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"chat_id": chat_id, "agent": "cockpit", "purpose": kw.pop("purpose", "汇总")}
    body.update(kw)
    return asyncio.run(ca.run_compute(ca._Body(**body)))


# ── 真作业代理（本机进程·不是容器）──────────────────────────────────────────────
class RealAgent:
    def __init__(self, sock: Path, proc: subprocess.Popen[bytes], base: Path) -> None:
        self.sock, self.proc, self.base = sock, proc, base

    def run(self, code: str, inputs: list[tuple[str, bytes]] | None = None, **lim: int) -> cc.JobResult:
        old = os.environ.get("LUCIA_COMPUTE_SOCK")
        os.environ["LUCIA_COMPUTE_SOCK"] = str(self.sock)
        try:
            return asyncio.run(_ORIG_RUN(job_id="t", code=code.encode("utf-8"), inputs=inputs or [],
                                      limits=dict(HOST_LIMITS, **lim), extract=False, connect_wait=5.0))
        finally:
            if old is None:
                os.environ.pop("LUCIA_COMPUTE_SOCK", None)
            else:
                os.environ["LUCIA_COMPUTE_SOCK"] = old


@pytest.fixture(scope="module")
def real_agent() -> Iterator[RealAgent]:
    base = Path(tempfile.mkdtemp(prefix="cb3", dir="/tmp"))     # 套接字路径上限 108 字节：放短目录
    sock, work = base / "a.sock", base / "work"
    work.mkdir()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "COMPUTE_AGENT_SOCK": str(sock), "COMPUTE_WORK": str(work),
           "COMPUTE_SBX_DIR": str(PKG / "compute_sandbox"), "COMPUTE_MPL_SEED": str(base / "noseed"),
           "COMPUTE_MAX_NPROC": "100000", "COMPUTE_RECYCLE": "batch:500:300"}
    proc = subprocess.Popen([sys.executable, "-B", str(PKG / "shared" / "compute_agent.py")], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 10
    while not sock.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert sock.exists(), (proc.stderr.read(2000) if proc.poll() is not None and proc.stderr else b"")
    cc.forget_info()
    try:
        yield RealAgent(sock, proc, base)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        shutil.rmtree(base, ignore_errors=True)
        cc.forget_info()
