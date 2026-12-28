"""G3「平台与运营链」修复 行为锁。

`/api/version` 两端字段不一致（前端读 version·后端只回 client_version → backendAtLeast 恒假） install.sh 自检把
/health/deep 的 ok 当成「中央授权全部连通」（llm 不参与 ok） 升级窗口只在发布那刻开 14 天、清单却 30 天有效 → 关机回来
的合法 OTA 被判篡改 release.sh 6/9 只提交 package.json，qkdeploy 两脚本 VER 顶了不提交 brokers 共用的 `_instance` 准入
没接 `_attest_block`
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ═══════════════ 共用假 Redis（网关 attest/清单留痕用）═══════════════
class _R:
    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.kv: dict[str, Any] = dict(store or {})
        self.ttl: dict[str, int | None] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, nx: bool = False, ex: int | None = None) -> Any:
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        self.ttl[k] = ex
        return True

    async def delete(self, *keys: str) -> None:
        for k in keys:
            self.kv.pop(k, None)
            self.ttl.pop(k, None)

    async def expire(self, k: str, t: int) -> None:
        self.ttl[k] = t

    async def incr(self, k: str) -> int:
        self.kv[k] = int(self.kv.get(k, 0)) + 1
        return self.kv[k]

    async def smembers(self, k: str) -> set:
        return set()


def _use_redis(monkeypatch: pytest.MonkeyPatch, store: dict[str, Any] | None = None) -> _R:
    from poc_pharma.shared import webauth
    r = _R(store)

    async def _g() -> _R:
        return r

    monkeypatch.setattr(webauth, "_get_redis", _g)
    return r


def _patch_gates(monkeypatch: pytest.MonkeyPatch, *, ent_active: bool = True) -> None:
    from poc_pharma.shared import instance_gate, points, webauth
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)
    ent = {"enterprise_id": 7, "status": "active"}

    async def _by_tok(tok: str) -> dict[str, Any] | None:
        return ent if tok == "good" else None

    async def _active(eid: int) -> bool:
        return ent_active

    async def _pstate(eid: int) -> dict[str, Any]:
        return {"ok": True, "balance": 100}

    monkeypatch.setattr(webauth, "get_enterprise_by_gateway_token", _by_tok)
    monkeypatch.setattr(webauth, "enterprise_active", _active)
    monkeypatch.setattr(points, "points_state", _pstate)


# ═══════════════ api/version 两端字段 ═══════════════
def test_r1_前端读version兼容client_version_类型来自生成的VersionInfo() -> None:
    a = _src("frontend/src/api.ts")
    assert "const v = r?.version ?? r?.client_version;" in a        # 新后端 version·旧后端 client_version 都认
    assert "if (r?.version) _srvVer = String(r.version);" not in a   # 原来的只读 version（恒空）已删
    assert 'type ApiVersionInfo = _ApiSchemas["schemas"]["VersionInfo"];' in a
    assert "clientVersion: async (): Promise<ApiVersionInfo>" in a
    # 那条消费者一字未动：拿到后端版本后「点一条读一条」才会真发请求
    assert 'if (id && !(await api.backendAtLeast("1.3.69"))) return { ok: true, local: true };' in a
    t = _src("frontend/src/api-types.gen.ts")
    m = re.search(r"VersionInfo: \{(.*?)\};", t, re.S)
    assert m and "client_version: string;" in m.group(1) and "version: string;" in m.group(1)
    spec = json.loads(_src("frontend/openapi.json"))
    resp = spec["paths"]["/api/version"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert resp == {"$ref": "#/components/schemas/VersionInfo"}
    assert set(spec["components"]["schemas"]["VersionInfo"]["required"]) == {"version", "client_version"}


# ═══════════════ install.sh 诚实自检 ═══════════════
_LIB_RE = re.compile(r"# --- selfcheck-lib begin ---.*?\n(.*?)# --- selfcheck-lib end ---", re.S)


async def test_y2_health_probe的llm原因带HTTP状态(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import health_probe, llm_client

    class _PayError(Exception):
        status_code = 402

    class _Msgs:
        async def create(self, **kw: Any) -> Any:
            raise _PayError("payment required")

    class _Fake:
        def __init__(self, *a: Any, **k: Any) -> None:
            self.messages = _Msgs()

    monkeypatch.setattr(llm_client, "AsyncAnthropic", _Fake)
    ok, why = await health_probe._check_llm()
    assert ok is False and why == "_PayError:402"

    class _ConnError(Exception):
        pass

    class _Msgs2:
        async def create(self, **kw: Any) -> Any:
            raise _ConnError()

    class _Fake2(_Fake):
        def __init__(self, *a: Any, **k: Any) -> None:
            self.messages = _Msgs2()

    monkeypatch.setattr(llm_client, "AsyncAnthropic", _Fake2)
    ok, why = await health_probe._check_llm()
    assert ok is False and why == "_ConnError"            # 没状态码就只给类型名（原行为）


# ── 真跑自检段：假 curl 按脚本回放探测结果（系统 bash + 本机有镜像时真 bash 3.2）──
_FAKE_CURL = """#!/usr/bin/env bash
out=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift ;; esac
  shift
done
n=0; [ -f "$QK_FAKE_STATE/n" ] && n="$(cat "$QK_FAKE_STATE/n")"
n=$((n + 1)); echo "$n" > "$QK_FAKE_STATE/n"
i="$n"; [ "$i" -gt "$QK_FAKE_MAX" ] && i="$QK_FAKE_MAX"
cp "$QK_FAKE_DIR/$i.json" "$out"
cat "$QK_FAKE_DIR/$i.code"
"""

_HARNESS = """set -euo pipefail
CENTRAL="https://llm.example"
. "$QK_LIB"
rc=0
_qk_selfcheck || rc=$?
echo "RC=$rc"
"""


def _have_bash32_image() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "image", "inspect", "bash:3.2"],
                                                           capture_output=True).returncode == 0


@pytest.fixture(scope="module")
def bash32(tmp_path_factory: pytest.TempPathFactory) -> list[str]:
    """官方 bash:3.2 镜像里的 bash 3.2.57 + musl 加载器拷到宿主直接跑（同 test_v1025_valkey_window_retire）。"""
    if not _have_bash32_image():
        pytest.skip("本机没有 bash:3.2 镜像（docker pull bash:3.2 后这组才跑）")
    d = tmp_path_factory.mktemp("bash32")
    ld = {"x86_64": "ld-musl-x86_64.so.1", "aarch64": "ld-musl-aarch64.so.1", "arm64": "ld-musl-aarch64.so.1"}.get(
        platform.machine())
    if not ld:
        pytest.skip(f"不认识的架构 {platform.machine()}")
    name = "b7_b32_" + os.urandom(4).hex()
    subprocess.run(["docker", "create", "--name", name, "bash:3.2"], capture_output=True, check=True, timeout=60)
    try:
        for src in ("/usr/local/bin/bash", f"/lib/{ld}", "/usr/lib/libncursesw.so.6"):
            subprocess.run(["docker", "cp", "-L", f"{name}:{src}", str(d / Path(src).name)], capture_output=True,
                           check=True, timeout=60)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
    sh = [str(d / ld), "--library-path", str(d), str(d / "bash")]
    ver = subprocess.run(sh + ["-c", "echo $BASH_VERSION"], capture_output=True, text=True, timeout=30).stdout
    if not ver.startswith("3.2"):
        pytest.skip(f"拷出来的 bash 跑不起来或不是 3.2：{ver!r}")
    return sh


@pytest.fixture(params=["system", "bash32"])
def shell(request: pytest.FixtureRequest) -> list[str]:
    if request.param == "system":
        return ["bash"]
    return request.getfixturevalue("bash32")


def _probe(ok: bool, llm: Any, why: str = "") -> dict[str, Any]:
    return {"ok": ok, "db": ok, "redis": ok, "llm": llm, "llm_gates_ok": False,
            "detail": {"db": "", "redis": "", "llm": why}, "ms": 3, "service": "main"}


# ═══════════════ 升级窗口随清单下发 ═══════════════
def _ent7() -> dict[str, Any]:
    return {"enterprise_id": 7, "name": "测试企业"}


def _old_expected(r: _R, manifest: str = "OLD") -> None:
    r.kv["gw:attest:expected:7"] = json.dumps({"manifest": manifest, "hw": "h1", "ts": 1})
