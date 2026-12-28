"""CF 边缘通行证（Access 服务令牌）下发链行为锁。

链条：中央 .env「待下发」值 → 网关兑开通码时现取下发 → install.sh 写进客户机 .env →
实例每条访问中央的请求都带头 → 网关按路由观测「带没带」→ 服务方后台全绿才可在边缘开强制。
红线：①通行证只发给我方网关（中央/开发机、指向别处的地址一律不带）②实例→中央的调用一条不许漏
③开通码兑换端点自己不依赖通行证 ④坏值（空格/全角）宁可不带也不能让请求崩 ⑤观测绝不为未鉴权请求落键。"""
from __future__ import annotations

import pathlib
import re

import pytest

from poc_pharma.shared import central_headers

_ROOT = pathlib.Path(__file__).resolve().parents[2]          # poc_pharma/
_REPO = _ROOT.parent
_GW = "https://llm.example.com"


def _instance_env(monkeypatch: pytest.MonkeyPatch, *, soul: str | None = _GW, base: str | None = _GW) -> None:
    """模拟一台客户实例的环境（装机脚本会把两个地址都写成网关）。"""
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "abc.access")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "cfast_secret")
    for k, v in (("SOUL_REMOTE_URL", soul), ("ANTHROPIC_BASE_URL", base)):
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


def _issue_env(monkeypatch: pytest.MonkeyPatch, cid: str | None = "abc.access", sec: str | None = "cfast_secret") -> None:
    for k, v in (("CF_ACCESS_ISSUE_CLIENT_ID", cid), ("CF_ACCESS_ISSUE_CLIENT_SECRET", sec)):
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


# ---------- ① 通行证只发给我方网关 ----------

def test_llm_client_只有目标是我方网关才带(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared.llm_client import AsyncAnthropic

    _instance_env(monkeypatch)
    via = AsyncAnthropic(api_key="k")
    assert via.default_headers["CF-Access-Client-Id"] == "abc.access"
    assert via.default_headers["CF-Access-Client-Secret"] == "cfast_secret"

    for other in ("https://api.anthropic.com", "https://relay.thirdparty.example/v1"):
        named = AsyncAnthropic(api_key="k", base_url=other)                # 显式指向别处 → 不带
        assert "CF-Access-Client-Secret" not in named.default_headers, other

    _instance_env(monkeypatch, base=None)                                  # 没配地址=SDK 直连厂商
    assert "CF-Access-Client-Secret" not in AsyncAnthropic(api_key="k").default_headers
    _instance_env(monkeypatch, base="https://relay.thirdparty.example")    # 地址被改去中转站
    assert "CF-Access-Client-Secret" not in AsyncAnthropic(api_key="k").default_headers


def test_中央或开发机混进客户端变量名也不带(monkeypatch: pytest.MonkeyPatch) -> None:
    """真实泄露路径：中央 .env 被 env_file 全量带入。没有 SOUL_REMOTE_URL（=不是客户实例）就一律不带——
    哪怕 ANTHROPIC_BASE_URL 恰好指向某个地址。"""
    from poc_pharma.shared.llm_client import AsyncAnthropic

    for base in (None, "https://api.anthropic.com", "https://relay.thirdparty.example", _GW):
        _instance_env(monkeypatch, soul=None, base=base)
        assert central_headers.cf_access_headers() == {}
        assert central_headers.instance_headers("qkit_t") == {"x-instance-token": "qkit_t"}
        assert central_headers.bearer_headers("qkit_t") == {"Authorization": "Bearer qkit_t"}
        assert "CF-Access-Client-Secret" not in AsyncAnthropic(api_key="k").default_headers


# ---------- ④ 坏值宁可不带 ----------

# ---------- ② 实例→中央的调用一条不许漏 ----------

def test_出口函数都带通行证(monkeypatch: pytest.MonkeyPatch) -> None:
    _instance_env(monkeypatch)
    h = central_headers.instance_headers("qkit_t")
    assert h["x-instance-token"] == "qkit_t" and h["CF-Access-Client-Id"] == "abc.access"
    b = central_headers.bearer_headers("qkit_t")
    assert b["Authorization"] == "Bearer qkit_t" and b["CF-Access-Client-Secret"] == "cfast_secret"
    monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET")
    assert central_headers.bearer_headers("qkit_t") == {"Authorization": "Bearer qkit_t"}   # 缺一项=不带


_CENTRAL_PATHS = ("/soul/store", "/soul/evolve", "/entitlement", "/escrow/part", "/escrow/store",
                  "/points/redeem", "/config/billing", "/config/points", "/client/",
                  "/update/manifest", "/agent-prompt", "/attest\"")
_OK_HEADERS = re.compile(r"headers=(_central_headers|instance_headers|bearer_headers)\(")


# ---------- ③ 下发：兑开通码时现取 ----------

# ---------- ⑤ 观测：只为验明身份的请求落键·按路由记 ----------

class _R:
    def __init__(self) -> None:
        self.s: dict[str, object] = {}
        self.h: dict[str, dict[str, object]] = {}

    async def get(self, k):  # noqa: ANN001, ANN201
        return self.s.get(k)

    async def set(self, k, v, nx=False, ex=None):  # noqa: ANN001, ANN201
        self.s[k] = v
        return True

    async def incr(self, k):  # noqa: ANN001, ANN201
        self.s[k] = int(self.s.get(k, 0)) + 1  # type: ignore[call-overload]
        return self.s[k]

    async def expire(self, k, t):  # noqa: ANN001, ANN201
        return True

    async def hset(self, k, f, v):  # noqa: ANN001, ANN201
        self.h.setdefault(k, {})[f] = v

    async def hgetall(self, k):  # noqa: ANN001, ANN201
        return dict(self.h.get(k, {}))


def _fake_redis(monkeypatch: pytest.MonkeyPatch) -> _R:
    from poc_pharma.shared import webauth
    r = _R()

    async def _get() -> _R:
        return r
    monkeypatch.setattr(webauth, "_get_redis", _get)
    return r
