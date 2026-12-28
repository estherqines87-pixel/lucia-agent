"""（候选）：发布链 / 计算镜像出厂闸的锁（不跑 docker，只核脚本与配方）。"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ───────────── 计算镜像闸 C4 白名单 = 构建上下文白名单 = strip 阶段实际拷进去的 .py ─────────────
def _dockerignore_shipped() -> set[str]:
    out = set()
    for ln in _read("deploy/compute/Dockerfile.dockerignore").splitlines():
        ln = ln.strip()
        if not ln.startswith("!poc_pharma/") or not ln.endswith(".py"):
            continue
        rel = ln[1:]
        if rel == "poc_pharma/shared/compute_agent.py":
            out.add("/opt/lucia-compute/compute_agent.py")
        else:
            assert rel.startswith("poc_pharma/compute_sandbox/"), rel
            out.add("/opt/lucia-compute/sbx/" + rel[len("poc_pharma/compute_sandbox/"):])
    return out


def _dockerfile_copied() -> set[str]:
    df = _read("deploy/compute/Dockerfile").replace("\\\n", " ")
    out = set()
    for m in re.finditer(r"^COPY (?!--from)(.+?) (/src/opt/lucia-compute/\S*)$", df, re.M):
        srcs, dest = m.group(1).split(), m.group(2)
        for s in srcs:
            if not s.endswith(".py"):
                continue
            target = dest + s.rsplit("/", 1)[-1] if dest.endswith("/") else dest
            out.add(target[len("/src"):])
    return out


# ───────────── arm64 计算镜像在 x86 发版机上经 QEMU 模拟构建：seccomp 探测必失败 ─────────────
def _agent(monkeypatch):  # type: ignore[no-untyped-def]
    from poc_pharma.shared import compute_agent as ag
    monkeypatch.setenv("COMPUTE_SBX_DIR", str(ROOT / "poc_pharma/compute_sandbox"))
    return ag


def test_模拟构建_只容忍装过滤被拒_并跳过身份分离探测(monkeypatch) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
    ag = _agent(monkeypatch)
    calls: list[str] = []
    monkeypatch.setattr(ag, "_privsep_probe", lambda: calls.append("privsep") or True)
    monkeypatch.setattr(ag.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ag, "_seccomp_probe_rc", lambda: ag._SECCOMP_REJECTED)
    assert ag.selftest(full=False, emulated=True) is True and calls == []
    # 不是模拟构建：装不上 seccomp 一律失败（原行为）
    assert ag.selftest(full=False, emulated=False) is False and calls == ["privsep"]
    # 模拟构建也不放过「装上了却拦不住套接字」/ 装之前就失败 / 被信号打死
    for rc in (3, 4, 5, -1):
        monkeypatch.setattr(ag, "_seccomp_probe_rc", lambda rc=rc: rc)
        assert ag.selftest(full=False, emulated=True) is False, rc
    # 模拟构建但 seccomp 其实装得上（原生节点）：身份分离照样真走一遍
    calls.clear()
    monkeypatch.setattr(ag, "_seccomp_probe_rc", lambda: 0)
    assert ag.selftest(full=False, emulated=True) is True and calls == ["privsep"]


def test_装过滤那一步被拒_探测返回专用退出码(monkeypatch) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
    import errno
    ag = _agent(monkeypatch)

    def _rejected() -> None:
        raise OSError(errno.EINVAL, "seccomp")
    monkeypatch.setattr(ag, "install_seccomp", _rejected)
    assert ag._seccomp_probe_rc() == ag._SECCOMP_REJECTED and ag._seccomp_probe() is False

    def _nnp() -> None:
        raise OSError(errno.EPERM, "no_new_privs")
    monkeypatch.setattr(ag, "install_seccomp", _nnp)
    assert ag._seccomp_probe_rc() == 5


def test_命令行_emulated只在显式带参时生效(monkeypatch) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
    ag = _agent(monkeypatch)
    seen: list[tuple[bool, bool]] = []
    monkeypatch.setattr(ag, "selftest", lambda full=True, emulated=False: seen.append((full, emulated)) or True)
    assert ag.main(["x", "--selftest"]) == 0 and ag.main(["x", "--selftest", "--emulated"]) == 0
    assert seen == [(True, False), (True, True)]


# ───────────── 计算容器开着但反复崩溃重启：同版本轮也要核对（原来永远不停用）─────────────
# ───────────── 灰度参数严格校验 + 核对回包 / --from 续跑核对补计算镜像配方与随包脚本 ─────────────
# ───────────── 开源清单静态核对补 deps/compute.lock（计算镜像单独按它装）─────────────
def _inv_with(deliverable: str, rows: dict[str, str]) -> dict:
    return {"deliverables": {
        **{d: {a: {"rows": []} for a in ("amd64", "arm64")} for d in ("agents", "kbvision")},
        deliverable: {a: {"rows": [{"kind": "python", "name": n, "version": v} for n, v in rows.items()]}
                      for a in ("amd64", "arm64")}}}
