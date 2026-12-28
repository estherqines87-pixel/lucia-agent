"""中央控制面（LLM 网关 + 人设配置服务）单测：三道闸 + 转发计费 + 人设配置下发 + 远程加载器 fail-closed。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_PRIV = _ROOT / "keys" / "ceo_private_key.pem"
class _Resp:
    def __init__(self, status: int, data: dict):
        self.status_code = status
        self._data = data
        self.text = json.dumps(data)

    def json(self) -> dict:
        return self._data


class _FakeHTTP:
    """假上游：记录调用、返回固定响应。"""

    def __init__(self, resp: _Resp):
        self._resp = resp
        self.calls: list = []

    async def post(self, url, json=None, headers=None):  # noqa: A002
        self.calls.append((url, json, headers))
        return self._resp

    async def get(self, url, headers=None, params=None):
        self.calls.append((url, params, headers))
        return self._resp

    async def aclose(self) -> None:
        pass


def _patch_gates(monkeypatch, *, active=True, ent_active=True, points_ok=True,
                 ent=None):
    from poc_pharma.shared import instance_gate, points, webauth
    monkeypatch.setattr(instance_gate, "is_active", lambda: active)
    _ent = ent or {"enterprise_id": 7, "status": "active"}

    async def _by_tok(tok):
        return _ent if tok == "good" else None

    async def _active(eid):
        return ent_active

    async def _pstate(eid):
        return {"ok": points_ok, "balance": 100}

    monkeypatch.setattr(webauth, "get_enterprise_by_gateway_token", _by_tok)
    monkeypatch.setattr(webauth, "enterprise_active", _active)
    monkeypatch.setattr(points, "points_state", _pstate)


_BODY = {"model": "claude-x", "messages": [{"role": "user", "content": "hi"}], "stream": False}


# ── 客户端：人设配置远程加载器 ──
def test_remote_loader_fetch_and_cache(monkeypatch):
    import httpx

    from poc_pharma.jinnang import jinnang_loader
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")
    monkeypatch.setenv("SOUL_TOKEN", "tok-abc")
    jinnang_loader._REMOTE_CACHE.clear()
    jinnang_loader._REMOTE_TS.clear()
    calls: list = []

    class _R:
        status_code = 200

        def json(self):
            return {"jinnang": {"hello": "world", "_meta": {}}}

    def _fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, params, headers))
        return _R()

    monkeypatch.setattr(httpx, "get", _fake_get)
    out = jinnang_loader.load_jinnang()
    assert out["hello"] == "world"
    assert calls[0][0].endswith("/soul")
    assert calls[0][2]["x-instance-token"] == "tok-abc"
    # 命中内存缓存：第二次不再发请求
    jinnang_loader.load_jinnang()
    assert len(calls) == 1


def test_remote_loader_fail_closed(monkeypatch):
    import httpx

    from poc_pharma.jinnang import jinnang_loader
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")
    jinnang_loader._REMOTE_CACHE.clear()
    jinnang_loader._REMOTE_TS.clear()

    class _R:
        status_code = 403

    monkeypatch.setattr(httpx, "get", lambda *a, **k: _R())
    with pytest.raises(RuntimeError):  # 拒发 + 无缓存 → fail-closed
        jinnang_loader.load_jinnang(universal_name="nope_u", industry_name="nope_i",
                                    store_name="nope_s")


def test_remote_loader_off_reads_local(monkeypatch):
    """不配 SOUL_REMOTE_URL → 走本地 YAML（中央/开发机默认姿态）。"""
    from poc_pharma.jinnang import jinnang_loader
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    out = jinnang_loader.load_jinnang()
    assert isinstance(out, dict) and "_meta" in out


# ── 远程监控：/admin/instances + _touch ──
class _FakeRedis:
    def __init__(self, store: dict):
        self._s = store
        self._lists: dict = {}

    async def get(self, k):
        return self._s.get(k)

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self._s:
            return None                   # 真 redis SET NX：键已存在→不设、返回 None
        self._s[k] = v
        return True

    async def incr(self, k):
        self._s[k] = int(self._s.get(k, 0)) + 1
        return self._s[k]                 # 真 redis incr 返回新值（速率告警逻辑依赖它）

    async def lpush(self, k, v):
        self._lists.setdefault(k, []).insert(0, v)

    async def ltrim(self, k, a, b):
        self._lists[k] = self._lists.get(k, [])[a:b + 1]

    async def expire(self, k, t):
        pass

    async def lrange(self, k, a, b):
        lst = self._lists.get(k, [])
        return lst[a:] if b == -1 else lst[a:b + 1]

    async def delete(self, *keys):
        for k in keys:
            self._s.pop(k, None)
            self._lists.pop(k, None)


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows

    async def fetch(self, q, *a):
        return self._rows


class _FakeCM:
    def __init__(self, conn):
        self._c = conn

    async def __aenter__(self):
        return self._c

    async def __aexit__(self, *a):
        return False


# ── 对话监控（方案 A） ──
# ── 完整性证明执法（私有化·最高安全标准）──
def _attest_redis(monkeypatch, store=None):
    """把网关侧 webauth._get_redis 换成共享 FakeRedis，返回该实例供断言。"""
    from poc_pharma.shared import webauth
    fr = _FakeRedis(store if store is not None else {})

    async def _r():
        return fr

    monkeypatch.setattr(webauth, "_get_redis", _r)
    return fr


# ── 人设配置来源签名（防模拟中央/MITM·闸：私钥签 + 客户端内嵌公钥验）──
def test_soul_verify_off_accepts(monkeypatch):
    from poc_pharma.jinnang import jinnang_loader
    monkeypatch.delenv("FF_SOUL_VERIFY", raising=False)
    assert jinnang_loader._verify_soul({"a": 1}, None) is True       # 关=向后兼容直接接受


def test_soul_verify_on_missing_sig_fails(monkeypatch):
    from poc_pharma.jinnang import jinnang_loader
    monkeypatch.setenv("FF_SOUL_VERIFY", "1")
    assert jinnang_loader._verify_soul({"a": 1}, None) is False      # 强制验签但无签名→拒


# ── 完整性新鲜度执法（停报/断连超窗口即拒发·断连超时即停）──
# ── 调用速率异常告警（轻·fail-open）──
# ── 升级自动重钉（升级窗口内新指纹自动设为新基准·不报警）──
# ── 一键安装：开通码 redeem 端点（公开·码即凭证·单次）──
# ── config/billing 收归仅厂商可读（计价系数=毛利率是机密·对顾客隐藏）──
# ── 人设配置密封（封内部泄露·FF_SOUL_SEAL）中央↔客户端集成 ──
# ── 远程自动更新清单端点（签名下发）──
# ── 契约锁：对话捕获恒记录·只分池·纯工具轮跳过 ──

# ── 回执抹名：出网关的 model 字段=中性代号,计费仍用真值 ──

# ── 方案B：已停用实例「重新上线」探测───────────────────────────────
# ── /client/status：实例自查（VENDOR_TOKEN 落客户机根治）──────────
