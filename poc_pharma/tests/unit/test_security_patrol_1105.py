# ruff: noqa: N802
"""安全巡检降噪两件（只改规则，真问题照样报）：

排除只认请求**自带的标记**（令牌头 + 无转发头 + 内网对端），绝不看内容。S4：「受管制品类价格」改成按企业名单 + 同一行/
    同一句才算（一条老板秘书汇总被误标 high）。测试数据全在这里构造，不读任何线上库。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from poc_pharma.shared import abuse_guard
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis

ROOT = Path(__file__).resolve().parents[3]
TOKEN = "t" * 43


class _H(dict):
    def get(self, k, d=None):  # type: ignore[override]
        return super().get(k.lower(), d)


def _req(headers: dict[str, str], host: str = "172.18.0.1"):
    return SimpleNamespace(headers=_H({k.lower(): v for k, v in headers.items()}), client=SimpleNamespace(host=host))


async def test_自带标记的本机探测才认_转发头或公网来源或令牌不对都不认() -> None:
    r = FakeRedis()
    await r.set(abuse_guard.SELFTEST_KEY, TOKEN)
    ok = {abuse_guard.SELFTEST_HEADER: TOKEN}
    assert await abuse_guard.selftest_request(_req(ok), r=r) is True
    assert await abuse_guard.selftest_request(_req(ok, host="127.0.0.1"), r=r) is True
    assert await abuse_guard.selftest_request(_req({**ok, "cf-connecting-ip": "1.2.3.4"}), r=r) is False
    assert await abuse_guard.selftest_request(_req({**ok, "X-Forwarded-For": "1.2.3.4"}), r=r) is False
    assert await abuse_guard.selftest_request(_req(ok, host="8.8.8.8"), r=r) is False
    assert await abuse_guard.selftest_request(_req({abuse_guard.SELFTEST_HEADER: "t" * 42 + "x"}), r=r) is False
    assert await abuse_guard.selftest_request(_req({}), r=r) is False
    await r.set(abuse_guard.SELFTEST_KEY, "short")            # 令牌太短（被人手工写坏）→ 不认
    assert await abuse_guard.selftest_request(_req({abuse_guard.SELFTEST_HEADER: "short"}), r=r) is False


async def test_没带标记的请求不碰缓存库() -> None:
    class _Boom:
        async def get(self, *_a, **_k):
            raise AssertionError("正常流量不该查令牌")
    assert await abuse_guard.selftest_request(_req({}), r=_Boom()) is False


def test_对外客服_标记在任何计数之前判定_只认请求头() -> None:
    src = (ROOT / "poc_pharma/agents/concierge/service.py").read_text(encoding="utf-8")
    body = src[src.index("async def chat(req: ChatRequest"):]
    i_mark = body.index("_ag.mark_selftest(await _ag.selftest_request(request))")
    assert i_mark < body.index("injection_guard.inspect(msg") < body.index('abuse_guard.note("ann_probe"')
    g = (ROOT / "poc_pharma/shared/abuse_guard.py").read_text(encoding="utf-8")
    fn = g[g.index("async def selftest_request"):g.index("def mark_selftest")]
    assert "message" not in fn and "body" not in fn, "只认请求自带的标记，绝不看内容"
