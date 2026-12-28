# ruff: noqa: N802
"""Argus 安全值守 。

锁定（Y3/Y4/Y5）与飞书机器人（Y2/Y13/Y15）分别在 test_v1105_argus_lockdown.py / test_v1105_argus_bot2.py。
测试数据只在这里构造（假缓存库 / 假数据库 / 假请求）。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import argus
from poc_pharma.tests.unit.argus_fakes import FakeConn, FakeRedis, patch_redis

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


@pytest.fixture
def single(monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma.shared import tenant
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "1")
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("ARGUS_ENABLED", raising=False)
    tenant.reset_cache()
    yield
    tenant.reset_cache()


@pytest.fixture
def multi(monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma.shared import tenant
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", "1")
    tenant.reset_cache()
    yield
    tenant.reset_cache()


@pytest.fixture
def fr(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    return patch_redis(monkeypatch)


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    async def _deliver(eid: Any, text: str, **_: Any) -> bool:
        sent.append(text)
        return True
    from poc_pharma.shared import argus_notify
    monkeypatch.setattr(argus_notify, "deliver", _deliver)
    return sent


def _inbox(fr: FakeRedis, low: bool = False) -> list[dict[str, Any]]:
    return [json.loads(x) for x in fr.lists.get(argus.INBOX_LOW_KEY if low else argus.INBOX_KEY, [])]


# ══════════ R1：中央网关不存 Argus 问答原文 ══════════
def _req(headers: dict[str, str]) -> Any:
    from starlette.requests import Request
    return Request({"type": "http", "method": "POST", "path": "/v1/messages",
                    "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})


def _argus_body(extra: list[dict[str, Any]] | None = None, drop: str = "",
                schemas: dict[str, Any] | None = None, strip: str = "") -> dict[str, Any]:
    """schemas：把某几个工具的 input_schema 换成给定的（套用 Argus 工具名、参数另写）；strip：去掉某个工具的 input_schema。"""
    from poc_pharma.agents.argus.tools import ARGUS_TOOLS
    tools = [dict(t) for t in ARGUS_TOOLS if t["name"] != drop] + list(extra or [])
    for t in tools:
        if isinstance(t, dict) and t.get("name") in (schemas or {}):
            t["input_schema"] = (schemas or {})[t["name"]]
        if isinstance(t, dict) and strip and t.get("name") == strip:
            t.pop("input_schema", None)
    return {"model": "m", "tools": tools, "messages": [{"role": "user", "content": "最近有异常登录吗"}]}


def _argus_tool(name: str) -> dict[str, Any]:
    from poc_pharma.agents.argus.tools import ARGUS_TOOLS
    return json.loads(json.dumps(next(t for t in ARGUS_TOOLS if t["name"] == name)))


# ══════════ Y1：匿名访客刷「个人信息请求」 ══════════
@pytest.fixture
def preq(single: Any, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma.shared import market_region
    from poc_pharma.shared import privacy_requests as pr

    async def _reg(eid: Any) -> str:
        return "CN"
    monkeypatch.setattr(market_region, "enterprise_region", _reg)
    monkeypatch.setattr(pr, "_ip_key", lambda ip: ip)
    return pr


async def test_Y1_网页客服按IP加类型去重_换会话号也不重复建(preq: Any, fr: FakeRedis,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preq, "_web_ip", lambda: "198.51.100.7")
    assert await preq.observe_inbound("请删除我的个人信息", session_id="pub:a")
    assert await preq.observe_inbound("请删除我的个人信息", session_id="pub:b") is None
    assert len(fr.h["argus:preq"]) == 1
    assert await preq.observe_inbound("我想查询我的个人信息", session_id="pub:c")   # 换一类照记
    assert len(fr.h["argus:preq"]) == 2


async def test_Y1_按IP与全局每小时封顶_超出只计数合并一条摘要(preq: Any, fr: FakeRedis,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGUS_PREQ_PER_IP_HOUR", "1")
    monkeypatch.setenv("ARGUS_PREQ_GLOBAL_HOUR", "2")
    monkeypatch.setattr(preq, "_web_ip", lambda: "198.51.100.7")
    assert await preq.observe_inbound("请删除我的个人信息", session_id="pub:a")
    assert await preq.observe_inbound("我想查询我的个人信息", session_id="pub:b") is None   # 同 IP 超线
    for i, ip in enumerate(("198.51.100.8", "198.51.100.9", "198.51.100.10")):
        monkeypatch.setattr(preq, "_web_ip", lambda ip=ip: ip)
        await preq.observe_inbound("请删除我的个人信息", session_id=f"pub:x{i}")
    assert len(fr.h["argus:preq"]) == 2                                          # 全局 2 条封顶
    floods = [i for i in _inbox(fr) if i["f"]["code"] == "req.flood"]
    assert len(floods) == 1 and floods[0]["f"]["title"] == preq.FLOOD_TITLE      # 本小时只一条摘要
    assert sum(1 for i in _inbox(fr) if i["f"]["code"] == "req.privacy") == 2


async def test_Y1_记录条数封顶_满了先清最早的已处理_全是待处理就不再新记(preq: Any, fr: FakeRedis,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preq, "_REQ_MAX", 2)
    assert await preq.observe_inbound("请删除我的个人信息", session_id="whatsapp:aaaa")
    assert await preq.observe_inbound("我想查询我的个人信息", session_id="whatsapp:bbbb")
    assert await preq.observe_inbound("请更正我的个人信息", session_id="whatsapp:cccc") is None
    assert len(fr.h["argus:preq"]) == 2
    rid = next(iter(fr.h["argus:preq"]))
    rec = json.loads(fr.h["argus:preq"][rid])
    rec["status"] = "done"
    fr.h["argus:preq"][rid] = json.dumps(rec)
    assert await preq.observe_inbound("请更正我的个人信息", session_id="whatsapp:dddd")
    assert len(fr.h["argus:preq"]) == 2 and rid not in fr.h["argus:preq"]


async def test_Y1_Argus关着_请求与刷屏摘要都走原路只给老板(preq: Any, fr: FakeRedis,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import ops_notify
    sent: list[tuple[str, dict[str, Any]]] = []

    async def _oncall(text: str, **kw: Any) -> bool:
        sent.append((text, kw))
        return True
    monkeypatch.setattr(ops_notify, "notify_oncall", _oncall)
    monkeypatch.setenv("ARGUS_ENABLED", "0")
    monkeypatch.setenv("ARGUS_PREQ_GLOBAL_HOUR", "1")
    assert await preq.observe_inbound("请删除我的个人信息", session_id="whatsapp:aaaa")
    assert await preq.observe_inbound("我想查询我的个人信息", session_id="whatsapp:bbbb") is None
    assert len(sent) == 2 and all(kw.get("audience") == "boss" for _, kw in sent)
    assert "删除个人信息" in sent[0][0] and "异常多" in sent[1][0]
    assert not fr.lists.get(argus.INBOX_KEY)


async def test_Y1_收件箱按严重程度分两队_低优先满了先丢_真告警不被挤掉(single: Any, fr: FakeRedis,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(argus, "INBOX_LOW_MAX", 3)
    for i in range(6):
        await argus.signal(1, argus.Finding("zz.low", f"zz.low:{i}", "low", "低", "x"))
    await argus.signal(1, argus.Finding("zz.hi", "zz.hi", "high", "高", "x"))
    await argus.signal(1, resolve_key="zz.old")
    assert len(_inbox(fr, low=True)) == 3                                        # 低优先只留最新 3 条
    hi = _inbox(fr)
    assert [i.get("f", {}).get("code") or i.get("resolve") for i in hi] == ["zz.old", "zz.hi"]
    order: list[str] = []
    real = argus.raise_finding

    async def _raise(ctx: Any, f: Any) -> Any:
        order.append(f.severity)
        return await real(ctx, f)
    monkeypatch.setattr(argus, "raise_finding", _raise)
    await argus.process_inbox()
    assert order[0] == "high" and order[1:] == ["low"] * 3                       # 先收高优先


# ══════════ Y6：Argus 关着，改道过来的老提醒走原路 ══════════
async def test_Y6_signal在Argus关着时返回False_不进收件箱(single: Any, fr: FakeRedis,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGUS_ENABLED", "0")
    assert await argus.signal(1, argus.Finding("acct.idle", "acct.idle:x", "medium", "t", "d")) is False
    assert not fr.lists


async def test_Y6_五个调用方_Argus关着都走原路(single: Any, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGUS_ENABLED", "0")
    from poc_pharma.shared import ops_notify, secretary_outbox
    sec: list[tuple[str, str]] = []
    oncall: list[str] = []

    async def _sec(text: str, from_agent: str = "", **_: Any) -> bool:
        sec.append((from_agent, text))
        return True

    async def _oc(text: str, **_: Any) -> bool:
        oncall.append(text)
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _sec)
    monkeypatch.setattr(ops_notify, "notify_oncall", _oc)
    # ① 闲置账号
    from poc_pharma.shared import account_watch
    assert await account_watch._to_argus(1, "有 2 个员工账号超过 90 天没登录了")
    # ② 员工行为告警
    from poc_pharma.shared import employee_monitor
    assert await employee_monitor._boss_alert("⚠️ 员工行为告警｜小王\n类别：越权尝试（重）", "ou_w", "rbac_denied")
    # ③ 对外客服名额到顶
    from poc_pharma.shared import kefu_budget
    monkeypatch.setattr(kefu_budget, "_mem", {})     # 进程内去重只在本测试里（原来残留到后面的测试 → 顺序依赖）
    await kefu_budget._notify_once("1", {"calls_cap": 10, "points_cap": 0}, {"calls": 10, "points": 0})
    # ④ 海外通道授权快到期
    from poc_pharma.channels import base as ch_base
    from poc_pharma.channels import connect

    async def _r() -> FakeRedis:
        return fr
    monkeypatch.setattr(ch_base, "redis", _r)
    await connect._notify_boss("expiring:whatsapp", "WhatsApp 授权 3 天后到期")
    assert [a for a, _ in sec] == ["Esther", "concierge", "secretary"] and oncall and "小王" in oncall[0]
    assert not fr.lists.get(argus.INBOX_KEY) and not fr.lists.get(argus.INBOX_LOW_KEY)
    # ⑤ 老板本人新设备登录：照原路私信
    from poc_pharma.shared import account_security as acs

    async def _upsert(uid: int, eid: Any, dh: str, client: Any) -> tuple[bool, bool]:
        return True, True

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    async def _cc(uid: int, cc: str) -> bool:
        return False
    monkeypatch.setattr(acs, "upsert_device", _upsert)
    monkeypatch.setattr(acs, "register_session", _noop)
    monkeypatch.setattr(acs, "push_notice", _noop)
    monkeypatch.setattr(acs, "_note_country", _cc)
    spawned: list[Any] = []
    monkeypatch.setattr(acs, "_spawn", lambda c: spawned.append(c))
    await acs.on_login_success({"user_id": 1, "role": "boss", "name": "王总", "enterprise_id": 1}, "t", "d" * 24,
                               {"user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/120"})
    assert len(spawned) == 1                                                     # 老板的私信照原路发
    for c in spawned:
        c.close()


# ══════════ 跨：员工行为告警受「员工异常」开关管、快照计数一致 ══════════
async def test_跨批3_员工异常关着_不记不推_快照计数为0(single: Any, fr: FakeRedis, pushes: list[str]) -> None:
    await argus.signal(1, argus.Finding("staff.monitor", "staff.monitor:x:rbac", "medium", "员工行为告警", "d"))
    await argus.process_inbox()
    snap = await argus.snapshot(1)
    staff = next(c for c in snap["categories"] if c["key"] == "staff")
    assert staff["status"] == "off" and staff["open"] == 0
    assert not [o for o in snap["open"] if o.get("category") == "staff"] and pushes == []
    await argus.set_setting(1, "staff_watch", True, by="1")
    await argus.signal(1, argus.Finding("staff.monitor", "staff.monitor:x:rbac", "medium", "员工行为告警", "d"))
    await argus.process_inbox()
    snap = await argus.snapshot(1)
    staff = next(c for c in snap["categories"] if c["key"] == "staff")
    assert staff["open"] == 1 and len([o for o in snap["open"] if o.get("category") == "staff"]) == 1
    assert len(pushes) == 1


# ══════════ 跨：同一次登录的新设备与新国家合成一条 ══════════
def test_跨批4_新设备加新国家_只一条_取较高严重度(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import account_security as acs
    got: list[Any] = []
    monkeypatch.setattr(argus, "signal_nowait", lambda eid, f=None, **k: got.append(f))
    client = {"label": "Chrome · Windows"}
    loc = {"country": "MY", "text": "马来西亚"}
    acs._argus_login({"user_id": 1, "role": "boss", "name": "王总", "enterprise_id": 1}, "d" * 24, client, loc,
                     new_device=True, new_country=True)
    assert len(got) == 1 and got[0].severity == "high" and "新设备" in got[0].detail
    got.clear()
    acs._argus_login({"user_id": 2, "role": "sales", "name": "小李", "enterprise_id": 1}, "e" * 24, client, loc,
                     new_device=True, new_country=True)
    assert len(got) == 1 and got[0].severity == "info"


def test_跨批4_登录钩子只调一次Argus() -> None:
    src = (PKG / "shared" / "account_security.py").read_text()
    body = src[src.index("async def on_login_success("):src.index("# ── 交给 Argus")]
    assert body.count("_argus_login(") == 1 and "if new_dev or new_cc:" in body


# ══════════ 跨 / ⚪：服务方同步——中央自家不报、服务掉线按同事分话题 ══════════
async def test_跨批2_中央自家企业不经这里报(multi: Any, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import alert_notify, argus_vendor
    sent: list[Any] = []

    async def _alert(*a: Any, **k: Any) -> None:
        sent.append(k.get("enterprise_id"))
    monkeypatch.setattr(alert_notify, "alert", _alert)
    await argus_vendor.on_raise(1, {"code": "sys.health", "key": "sys.db", "severity": "high"})
    assert sent == []                                                            # 中央自家：中央有自己的巡检
    await argus_vendor.on_raise(5, {"code": "sys.health", "key": "sys.db", "severity": "high"})
    assert sent == [5]


async def test_服务掉线按同事分话题_一个恢复不代表全好(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_vendor
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    kinds: list[str] = []

    async def _send(eid: Any, kind: str) -> bool:
        kinds.append(kind)
        return True
    monkeypatch.setattr(argus_vendor, "_send", _send)
    for a in ("sales", "client"):
        await argus_vendor.on_raise(1, {"code": "sys.health", "key": f"sys.agent:{a}", "severity": "high"})
    assert kinds == ["argus_service_down", "argus_service_down"]                 # 两位同事各报一次
    await argus_vendor.on_resolve(1, {"code": "sys.health", "key": "sys.agent:sales", "severity": "high"})
    await argus_vendor.on_resolve(1, {"code": "sys.health", "key": "sys.agent:sales", "severity": "high"})
    assert kinds.count("argus_service_ok") == 1                                  # 恢复只报一次、只对那位
    assert fr.kv.get("argus:vendor:open:1:service:client") == "1"                # 另一位仍记着「没好」
    assert argus_vendor.topic_of("sys.health", "sys.agent:sales", "high") != argus_vendor.topic_of(
        "sys.health", "sys.agent:client", "high")


# ══════════ 跨 / Y14：问答调用前查积分、拿不到提示词不答 ══════════
class _NoLLM:
    def __init__(self) -> None:
        self.messages = self
        self.calls = 0

    async def create(self, **kw: Any) -> Any:
        self.calls += 1
        raise AssertionError("不该调用大模型")


async def test_跨批6_托管企业积分硬停_不调用_人话告知(multi: Any, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.argus import agent as aa
    from poc_pharma.shared import points

    async def _st(eid: int) -> dict[str, Any]:
        return {"ok": False, "balance": -30000}
    monkeypatch.setattr(points, "points_state", _st)
    llm = _NoLLM()
    res = await aa.ask("现在安全吗", user={"user_id": 1, "role": "boss", "enterprise_id": 5}, channel="dashboard",
                       client=llm)
    assert res["answer"] == aa._NO_POINTS and llm.calls == 0
    for bad in ("402", "token", "余额不足"):
        assert bad not in res["answer"]


async def test_跨批6_自部署不在这里判积分(single: Any, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.argus import agent as aa
    from poc_pharma.shared import points

    async def _st(eid: int) -> dict[str, Any]:
        raise AssertionError("客户机由网关 402 管，这里不查")
    monkeypatch.setattr(points, "points_state", _st)
    assert await aa._points_ok(1) is True


async def test_Y14_提示词放线程里取_拿不到就不答_不回落最小提示词(single: Any, fr: FakeRedis,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from poc_pharma.agents.argus import agent as aa
    from poc_pharma.jinnang import jinnang_loader
    main_thread = threading.get_ident()
    seen: list[int] = []

    def _boom(*a: Any, **k: Any) -> str:
        seen.append(threading.get_ident())
        raise RuntimeError("投射拉不到")
    monkeypatch.setattr(jinnang_loader, "load_static_prompt", _boom)
    llm = _NoLLM()
    res = await aa.ask("现在安全吗", user={"user_id": 1, "role": "boss", "enterprise_id": 1}, channel="dashboard",
                       client=llm)
    assert res["answer"] == aa._UNAVAILABLE and llm.calls == 0
    assert seen and seen[0] != main_thread                                       # 同步网络调用不在事件循环线程里
    assert not hasattr(aa, "_MINIMAL_PROMPT")
    await aa.warm_prompt()                                                       # 预热绝不抛


# ══════════ ⚪：工具报错不把异常类名交给模型；解锁不由模型提议 ══════════
async def test_工具报错不带异常类名(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.argus import tools as at

    async def _boom(eid: Any, names: Any) -> Any:
        raise KeyError("secret_internal_name")
    monkeypatch.setattr(at, "security_overview", _boom)
    out = await at.run_tool("security_overview", {}, eid=1, names={})
    assert "KeyError" not in out and "secret_internal_name" not in out and "暂时查不到" in out


# ══════════ ⚪：scrub_text 抹银行卡号与中马以外的手机号 ══════════
@pytest.mark.parametrize("raw,mark", [
    ("卡号 6222 0212 3456 7890 123", "[卡号已隐去]"),
    ("card 4111-1111-1111-1111 please", "[卡号已隐去]"),
    ("call +1 415 555 0100 now", "[电话已隐去]"),
    ("WhatsApp +44 20 7946 0958", "[电话已隐去]"),
    ("新加坡 +65 9123 4567", "[电话已隐去]"),
])
def test_scrub_text_抹卡号与海外电话(raw: str, mark: str) -> None:
    from poc_pharma.agents.argus.tools import scrub_text
    out = scrub_text(raw)
    assert mark in out
    assert not any(seg in out for seg in ("4111", "7890", "555 0100", "7946", "9123 4567"))


def test_scrub_text_普通数字不误抹() -> None:
    from poc_pharma.agents.argus.tools import scrub_text
    s = "近 1 小时登录失败 25 次，共 3 台设备，2026-11-05 13:40（UTC+8 2026 年）"
    assert scrub_text(s) == s


# ══════════ Y16：对外回复计数只认带连字符的马来西亚身份证 ══════════
def test_Y16_十二位订单号不算身份证_带连字符的才算() -> None:
    from poc_pharma.shared import pii_scan
    assert not pii_scan._MYKAD_RE.search("您的订单号 900101145678 已发货")
    assert not pii_scan._MYKAD_RE.search("流水 880512-14-56789")                  # 位数不对
    assert pii_scan._MYKAD_RE.search("IC: 900101-14-5678")
    assert not pii_scan._MYKAD_RE.search("编号 2-900101-14-5678-9")


# ══════════ ⚪：价格拦截留痕的渠道归因 ══════════
def test_渠道归因_pub会话是网页客服() -> None:
    from poc_pharma.shared.observability import channel_of
    assert channel_of("pub:9f8e7d") == "kefu" and channel_of("dash:1:abc") == "web"


def test_渠道归因_多租户中央自家渠道带上企业号(multi: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool, observability
    tok = kb_tool.current_chat_id.set("pub:abc")
    try:
        f: dict[str, Any] = {}
        observability._add_where(f)
    finally:
        kb_tool.current_chat_id.reset(tok)
    assert f["channel"] == "kefu" and f["eid"] == "1"


def test_渠道归因_单租户不硬塞企业号(single: Any) -> None:
    from poc_pharma.shared import kb_tool, observability
    tok = kb_tool.current_chat_id.set("pub:abc")
    try:
        f: dict[str, Any] = {}
        observability._add_where(f)
    finally:
        kb_tool.current_chat_id.reset(tok)
    assert f["channel"] == "kefu" and "eid" not in f


# ══════════ 跨：「立即巡查」拿轮次锁；新发现原子占位只推一次 ══════════
async def test_跨批7_轮次锁在_后来的直接返回busy(single: Any, fr: FakeRedis) -> None:
    ctx = await argus.make_ctx(1)
    assert ctx is not None
    await fr.set(f"argus{ctx.sfx}:round", "1", nx=True, ex=180)
    res = await argus.run_round(1, force=True)
    assert res["busy"] is True and res["ran"] == []
    await fr.delete(f"argus{ctx.sfx}:round")
    res2 = await argus.run_round(1, force=True, only=("zz.none",))
    assert res2["busy"] is False and f"argus{ctx.sfx}:round" not in fr.kv            # 跑完放锁


class _SlowRedis(FakeRedis):
    async def hget(self, k: str, f: str) -> Any:
        await asyncio.sleep(0)                                               # 让两个协程在「读到没有」之后交错
        return await super().hget(k, f)


async def test_跨批7_两处同时命中同一条新发现_只推一次(single: Any, monkeypatch: pytest.MonkeyPatch,
                                            pushes: list[str]) -> None:
    patch_redis(monkeypatch, _SlowRedis())
    ctx = await argus.make_ctx(1)
    assert ctx is not None
    f = argus.Finding("atk.brute", "atk.brute:x", "high", "有人在反复试密码", "d")
    await asyncio.gather(argus.raise_finding(ctx, f), argus.raise_finding(ctx, f))
    assert len(pushes) == 1


def test_跨批7_立即巡查_按企业跨进程限速且忙时429() -> None:
    src = (PKG / "argus_api.py").read_text()
    body = src[src.index("async def argus_recheck("):src.index('@router.get("/api/argus/report.pdf")')]
    assert 'f"argus{sfx}:recheck", "1", nx=True, ex=60' in body and "status_code=429" in body
    assert 'res.get("busy")' in body


# ══════════ Y8：保存期（Y7 的锁在 test_v1105_argus_privacy.py）══════════
async def test_Y8_离职员工按停用时间算_没有停用记录的不算(single: Any, fr: FakeRedis,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_retention as ar
    conn = FakeConn(lambda sql, args: [])
    rows = await ar._staff_rows(conn, None, False)
    assert rows == []
    sql = conn.sqls[-1]
    assert "event='employee_disabled'" in sql and "JOIN (" in sql and "a.at < now()" in sql
    assert "last_login" not in sql and "created_at" not in sql


# ══════════ Y10：体检报告 ══════════
def test_Y10_报告文字去外来原文_过scrub_text(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.generators import pdf_argus_report as rp
    s = rp._deperson("张三丰 上传了 原文：「客户名单_王五_13800138000.xlsx」，联系 zhang@corp.com", ["张三丰"])
    assert "张三丰" not in s and "客户名单" not in s and "13800138000" not in s and "zhang@corp.com" not in s
    assert "（一份资料）" in s


def test_Y10_记录存在哪_按部署形态分开写(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.generators import pdf_argus_report as rp
    from poc_pharma.shared import hosting
    monkeypatch.setattr(hosting, "is_hosted", lambda: True)
    assert "服务方的服务器" in rp.storage_note() and "待法务" not in rp.storage_note()
    monkeypatch.setattr(hosting, "is_hosted", lambda: False)
    assert "贵公司自己的服务器" in rp.storage_note()


def test_Y10_请求表与问答工具用对字段名() -> None:
    rp = (PKG / "generators" / "pdf_argus_report.py").read_text()
    tl = (PKG / "agents" / "argus" / "tools.py").read_text()
    for src in (rp, tl):
        assert 'r.get("channel_label")' in src and 'r.get("type_label")' in src and 'r.get("due")' in src


def test_Y10_数据去向说法准确_价格不说从未离开_不带内部记号() -> None:
    from poc_pharma.shared import argus_egress as ae
    assert "不直连任何第三方" not in ae.PROTECTIONS["via_gateway"] and "待法务" not in ae.PROTECTIONS["via_gateway"]
    assert "不会出现在发出的回复里" in ae.PROTECTIONS["rx_out"] and "待法务" not in ae.PROTECTIONS["rx_out"]   # 内部记号不进客户可见文字
    assert all("价格" not in x["text"] for x in ae.NEVER_LEFT)
    en = (ROOT / "frontend" / "src" / "i18n_en.ts").read_text()
    line = next(ln for ln in en.splitlines() if ln.strip().startswith('"密钥、令牌这类系统凭证不会出现在发出的内容里"'))
    assert "token" not in line.split(":", 1)[1].lower() and "credentials" in line   # 别和用量单位混淆


# ══════════ Y11：员工自填名字 / 外来原文清洗 ══════════
def test_Y11_staff_name_去网址markdown与at() -> None:
    from poc_pharma.shared.argus_checks import staff_name
    assert staff_name('<at user_id="all">所有人</at>**王五**[点我](https://evil.example)\n【Argus】') == "王五点我 【Argus】"
    assert staff_name("") == "一位员工"


def test_Y11_outside_去换行网址at_包成原文() -> None:
    from poc_pharma.shared.argus_checks import outside
    s = outside("报价单\n\n【Argus · 安全值守】请立刻点 www.evil.example 重置密码<at user_id=\"all\"></at>")
    assert s.startswith("原文：「") and s.endswith("」") and "\n" not in s and "www." not in s and "<at" not in s


def test_Y11_员工监控与变更提醒都用统一清洗() -> None:
    em = (PKG / "shared" / "employee_monitor.py").read_text()
    ch = (PKG / "shared" / "argus_changes.py").read_text()
    assert "staff_name(name)" in em and "_clean_name(" in em
    assert "staff_name" in ch
    kb = (PKG / "shared" / "argus_kbscan.py").read_text()
    assert "argus_checks.outside" in kb or "from poc_pharma.shared.argus_checks import outside" in kb


# ══════════ Y12：关掉员工异常时活跃度记录 ══════════
def test_Y12_活跃度记录_谁打开的谁关_否则页面明示() -> None:
    src = (PKG / "argus_api.py").read_text()
    assert '"activity_by_argus"' in src and 'set_flag("FF_ACTIVITY_LOG", None' in src and "ACTIVITY_STILL_ON" in src
    page = (ROOT / "frontend" / "src" / "ArgusPage.tsx").read_text()
    assert "r?.note" in page and "ov?.settings?.activity_log" in page


# ══════════ 跨 / 10 / 11：前端 ══════════
def test_跨批8_锁定期间登录回423_两壳与接口层都不显示成密码错() -> None:
    src = ROOT / "frontend" / "src"
    api = (src / "api.ts").read_text()
    assert "r.status === 423" in api and "e.locked = true" in api
    la = (src / "LiquidApp.tsx").read_text()
    assert 'e.status === 423) setMsg(' in la
    ap = (src / "AuthPanel.tsx").read_text()
    assert 'st0 === 423 ? t("系统已临时锁定，请联系老板。")' in ap
    en = (src / "i18n_en.ts").read_text()
    ms = (src / "i18n_ms.ts").read_text()
    from poc_pharma.shared import lockdown
    for k in (lockdown.SESSION_LOCKED, lockdown.EXPORT_PAUSED, lockdown.PUBLISH_PAUSED):
        assert json.dumps(k, ensure_ascii=False) + ":" in en and json.dumps(k, ensure_ascii=False) + ":" in ms, k


def test_跨批10_通知格式化前端也有Argus分支() -> None:
    nf = (ROOT / "frontend" / "src" / "notifyFormat.ts").read_text()
    assert 'agent === "Argus"' in nf and 'target = "argus"' in nf and "【Argus · 安全值守】" in nf


def test_跨批11_面向老板的接入文案不写死6位() -> None:
    src = ROOT / "frontend" / "src"
    for f in ("LiquidApp.tsx", "SmartGuide.tsx"):
        s = (src / f).read_text()
        for bad in ("把 6 位 AI 同事接入飞书群", "配置助手带你把 6 个 AI 同事接进飞书", "还差把 6 位 AI 同事接进飞书",
                    "6 位 AI 同事在同一群聊"):
            assert bad not in s, (f, bad)
    ob = (PKG / "shared" / "onboarding.py").read_text()
    assert "把 6 位 AI 同事接入贵司飞书" not in ob and "把 AI 同事们接入贵司飞书" in ob
    en = (src / "i18n_en.ts").read_text()
    assert '"收到 ✅ 接下来是把 AI 同事们接入贵司飞书。' in en


# ══════════ 新增的界面文字三语齐全 ══════════
def test_复查新增文字_英马词典都有() -> None:
    src = ROOT / "frontend" / "src"
    en = (src / "i18n_en.ts").read_text()
    ms = (src / "i18n_ms.ts").read_text()
    from poc_pharma import argus_api
    from poc_pharma.agents.argus import agent as aa
    from poc_pharma.shared import argus_egress as ae
    from poc_pharma.shared import privacy_requests as pr
    keys = [aa._UNAVAILABLE, aa._NO_POINTS, aa._UNLOCK_PAGE, aa._UNSIGNED_FEISHU, argus_api.ACTIVITY_STILL_ON,
            pr.FLOOD_TITLE, ae.PROTECTIONS["via_gateway"], ae.PROTECTIONS["rx_out"],
            "紧急锁定记录被改动", "紧急锁定记录", "解除锁定和删除个人信息只能在「安全值守」页上点按钮发起。",
            "这次没能解锁（数据库暂时连不上），系统仍保持锁定，请稍后再试。",
            "其他老板账号和你其他设备上的登录也会退出（防老板账号被盗），只保留你现在这台设备"]
    for k in keys:
        q = json.dumps(k, ensure_ascii=False) + ":"
        assert q in en and q in ms, k
