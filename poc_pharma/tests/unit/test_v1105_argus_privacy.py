# ruff: noqa: N802
"""Argus 安全值守 · 个人信息与授权（D/G/H/J/K + 对外回复里的个人信息）回归锁。

D 个人信息到期 + 一键删除（argus_retention）/ K 客户的个人信息请求（privacy_requests）/ priv.pii_outbound（argus_outbound）/
G 公开分享链接（share_audit）/ H 钥匙用太久（argus_keys·复用 secret_age）/ J 备份试恢复（backup_verify + 宿主脚本）/
接口只老板（argus_privacy_api）。测试数据只在这里构造（假缓存库 / 假数据库 / 假飞书）。
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import argus
from poc_pharma.tests.unit.argus_fakes import FakeConn, FakeRedis, patch_db, patch_redis

ROOT = Path(__file__).resolve().parents[3]


# ── 公共假件 ──────────────────────────────────────────────────────────────────
@pytest.fixture
def single(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "1")
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    tenant.reset_cache()
    yield
    tenant.reset_cache()


@pytest.fixture
def multi(monkeypatch: pytest.MonkeyPatch) -> None:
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


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    got: list[tuple[str, dict[str, Any]]] = []
    from poc_pharma.shared import observability
    monkeypatch.setattr(observability, "log_decision", lambda ev, **f: got.append((ev, f)))
    return got


async def _ctx(eid: Any = 1, now: float | None = None) -> argus.Ctx:
    ctx = await argus.make_ctx(eid, now=now)
    assert ctx is not None
    return ctx


def _old(days: int) -> datetime:
    return datetime.now() - timedelta(days=days)


# ══════════ D 个人信息到期 ══════════
def _ret_handler(resume: list[dict[str, Any]], staff: list[dict[str, Any]], chat: list[dict[str, Any]],
                 retention: Any = None):
    def h(sql: str, args: tuple[Any, ...]) -> Any:
        if "FROM resume_candidates" in sql:
            return resume
        if "FROM app_users" in sql:
            return staff
        if "enterprise_settings" in sql:
            return retention
        if "FROM conversations" in sql:
            return chat
        return []
    return h


async def test_d_到期三类各一条low_且每月只推一次汇总(single: None, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_retention as ar
    patch_db(monkeypatch, FakeConn(_ret_handler([{"id": 11, "created_at": _old(200)}],
                                                [{"user_id": 5, "at": _old(400)}], [{"id": 9, "at": _old(800)}])))
    ctx = await _ctx()
    got = await ar.check_expired(ctx)
    assert got is not None
    lows = [f for f in got if f.severity == "low"]
    assert {f.key for f in lows} == {"ret.expired:resume", "ret.expired:staff", "ret.expired:chat"}
    summ = [f for f in got if f.severity == "medium"]
    assert len(summ) == 1 and summ[0].ttl > 0 and "保存期" in summ[0].detail
    again = await ar.check_expired(await _ctx(now=time.time() + 3600))
    assert again is not None and not [f for f in again if f.severity == "medium"]   # 30 天内不再推汇总


async def test_d_没到期不出发现_库连不上判不了(single: None, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_retention as ar
    patch_db(monkeypatch, FakeConn(_ret_handler([], [], [])))
    assert await ar.check_expired(await _ctx()) == []
    from poc_pharma.db import db_client

    def _boom() -> Any:
        raise RuntimeError("db down")
    monkeypatch.setattr(db_client, "get_connection", _boom)
    assert await ar.check_expired(await _ctx()) is None


async def test_d_删完即恢复_引擎归档(single: None, fr: FakeRedis, pushes: list[str],
                               monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_retention  # noqa: F401 - 登记检查
    state = {"rows": [{"id": 11, "created_at": _old(200)}]}
    patch_db(monkeypatch, FakeConn(lambda sql, a: state["rows"] if "FROM resume_candidates" in sql else []))
    await argus.run_round(1, force=True, only=("ret.expired",))
    keys = {o["key"] for o in await argus.open_findings(1)}
    assert "ret.expired:resume" in keys
    state["rows"] = []
    await argus.run_round(1, force=True, only=("ret.expired",))
    keys = {o["key"] for o in await argus.open_findings(1)}
    assert "ret.expired:resume" not in keys


async def test_d_多租户按企业隔离_归属不明什么都不查(multi: None, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_retention as ar
    conn = FakeConn(_ret_handler([], [], [], retention=0))
    patch_db(monkeypatch, conn)
    await ar.summary(7)
    rs = [s for s in conn.sqls if "FROM resume_candidates" in s]
    assert rs and "b.enterprise_id = $2" in rs[0]
    st = [s for s in conn.sqls if "FROM app_users" in s]
    assert st and "enterprise_id = $2" in st[0]
    ch = [s for s in conn.sqls if "FROM conversations" in s]
    assert ch and "enterprise_id = $2" in ch[0]
    conn.sqls.clear()
    out = await ar.summary(None)
    assert all(v["count"] == 0 for v in out.values()) and conn.sqls == []
    r = await ar.purge(None, "chat", by="x")
    assert r["ok"] is False and conn.sqls == []


async def test_d_企业设了保存期的聊天不重复提醒(single: None, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_retention as ar
    conn = FakeConn(_ret_handler([], [], [{"id": 1, "at": _old(900)}], retention=30))
    patch_db(monkeypatch, conn)
    assert (await ar.summary(1))["chat"]["count"] == 0
    assert not [s for s in conn.sqls if "FROM conversations" in s]


async def test_d_删除前后都写审计_简历只去标识不删行(single: None, fr: FakeRedis, audits: list[Any], pushes: list[str],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_retention as ar

    def h(sql: str, a: tuple[Any, ...]) -> Any:
        if "UPDATE resume_candidates" in sql:
            return "UPDATE 2"
        if "FROM resume_candidates" in sql:
            return [{"id": 11, "created_at": _old(200)}, {"id": 12, "created_at": _old(300)}]
        return []
    conn = FakeConn(h)
    patch_db(monkeypatch, conn)
    r = await ar.purge(1, "resume", by="老板")
    assert r["ok"] and r["done"] == 2
    upd = [s for s in conn.sqls if "UPDATE resume_candidates" in s][0]
    # 分数记录只留分数类字段（score / match_level / status），其余整体清空
    for col in ("name_enc = ''", "contact_enc = ''", "resume_text_enc = ''", "raw_file_enc = NULL",
                "jsonb_build_object('score', result_json->'score', 'match_level', result_json->'match_level', "
                "'status', result_json->'status')"):
        assert col in upd
    assert not [s for s in conn.sqls if "DELETE FROM" in s.upper()]
    evs = [e for e, _f in audits]
    assert evs.index("argus_purge_begin") < evs.index("argus_purge_done")
    begin = dict(audits[evs.index("argus_purge_begin")][1])
    assert begin["kind"] == "resume" and begin["count"] == 2 and begin["by"] == "老板"


async def test_d_离职员工走现有删除账户去标识_聊天按会话删(single: None, fr: FakeRedis, audits: list[Any],
                                          pushes: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import account_lifecycle
    from poc_pharma.shared import argus_retention as ar
    called: list[int] = []

    async def _del(uid: int) -> bool:
        called.append(uid)
        return True
    monkeypatch.setattr(account_lifecycle, "execute_deletion", _del)

    def h(sql: str, a: tuple[Any, ...]) -> Any:
        if "FROM app_users" in sql:
            assert "NOT IN ('boss','vendor')" in sql and "NOT LIKE 'deleted-%'" in sql
            return [{"user_id": 5, "at": _old(400)}, {"user_id": 6, "at": _old(500)}]
        if "DELETE FROM conversations" in sql:
            return "DELETE 1"
        if "FROM conversations" in sql:
            return [{"id": 9, "at": _old(800)}]
        return []
    conn = FakeConn(h)
    patch_db(monkeypatch, conn)
    assert (await ar.purge(1, "staff", by="b"))["done"] == 2 and called == [5, 6]
    assert (await ar.purge(1, "chat", by="b"))["done"] == 1
    assert any("DELETE FROM conversations WHERE id = ANY" in s for s in conn.sqls)
    assert (await ar.purge(1, "bogus", by="b"))["ok"] is False


def test_d_保存期默认值可配_写坏回默认(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_retention as ar
    assert (ar.retain_days("resume"), ar.retain_days("staff"), ar.retain_days("chat")) == (180, 365, 730)
    monkeypatch.setenv("ARGUS_RETAIN_RESUME_DAYS", "90")
    monkeypatch.setenv("ARGUS_RETAIN_CHAT_DAYS", "abc")
    assert ar.retain_days("resume") == 90 and ar.retain_days("chat") == 730
    assert "待法务确认" in (ROOT / "poc_pharma/shared/argus_retention.py").read_text(encoding="utf-8")


# ══════════ K 客户的个人信息请求 ══════════
@pytest.mark.parametrize("text,kind", [
    ("请删除我的个人信息", "delete"), ("把我的资料删掉吧", "delete"), ("我要注销，清除我的个人数据", "delete"),
    ("Please delete my personal data", "delete"), ("I want you to erase all my information", "delete"),
    ("right to be forgotten please", "delete"), ("Tolong padam data peribadi saya", "delete"),
    ("麻烦更正一下我的个人信息", "correct"), ("我的资料写错了", "correct"),
    ("Can you update my personal details?", "correct"), ("Sila betulkan maklumat peribadi saya", "correct"),
    ("我想查询你们保存的我的个人信息", "access"), ("你们收集了我哪些信息？", "access"),
    ("I'd like a copy of my personal data", "access"), ("What data do you hold about me?", "access"),
    ("Saya mahu salinan data peribadi saya", "access"),
])
def test_k_三语规则认得出(text: str, kind: str) -> None:
    from poc_pharma.shared import privacy_requests as pr
    assert pr.detect(text) == kind


@pytest.mark.parametrize("text", ["帮我查询一下订单", "我想看看产品资料", "这个多少钱", "How much is it?",
                                  "Berapa harga produk ini?", "删除购物车里的东西", ""])
def test_k_普通咨询不误认(text: str) -> None:
    from poc_pharma.shared import privacy_requests as pr
    assert pr.detect(text) == ""


async def test_k_判断引擎没钥匙静默只走规则(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import judge
    from poc_pharma.shared import privacy_requests as pr
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)

    async def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("没钥匙不该调判断引擎")
    monkeypatch.setattr(judge, "ask", _boom)
    assert await pr._judge("关于我的个人信息隐私，你们怎么处理？") == ""


def test_k_期限_中国15个工作日_马来西亚21天_其它30天_可配(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import privacy_requests as pr
    fri = date(2026, 11, 6)
    assert fri.weekday() == 4
    assert pr.due_date("CN", fri) == date(2026, 11, 27)            # 跳过三个周末
    assert pr.add_working_days(date(2026, 11, 7), 1) == date(2026, 11, 9)   # 周六起算 → 下周一
    assert pr.due_date("MY", fri) == fri + timedelta(days=21)
    assert pr.due_date(None, fri) == fri + timedelta(days=30)
    monkeypatch.setenv("ARGUS_PREQ_DAYS_MY", "14")
    assert pr.due_date("MY", fri) == fri + timedelta(days=14)
    assert "待法务确认" in (ROOT / "poc_pharma/shared/privacy_requests.py").read_text(encoding="utf-8")


async def test_k_记一条只存必要信息_不存原话_推老板_同会话去重(single: None, fr: FakeRedis,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import market_region
    from poc_pharma.shared import privacy_requests as pr

    async def _reg(eid: Any) -> str:
        return "MY"
    monkeypatch.setattr(market_region, "enterprise_region", _reg)
    msg = "Tolong padam data peribadi saya, nombor saya 012-3456789 rahsia-XYZ"
    rec = await pr.observe_inbound(msg, contact="012-3456789", session_id="whatsapp:0123456789abcdef")
    assert rec and rec["type"] == "delete" and rec["channel"] == "whatsapp" and rec["contact"] == "012****6789"
    stored = json.dumps(fr.h, ensure_ascii=False) + json.dumps(fr.lists, ensure_ascii=False)
    assert "rahsia-XYZ" not in stored and "padam" not in stored         # 原话不进任何存储
    raw = list(fr.h["argus:preq"].values())[0]
    assert set(json.loads(raw)) == {"id", "channel", "ts", "type", "contact_enc", "due", "status"}
    inbox = [json.loads(x) for x in fr.lists[argus.INBOX_KEY]]
    assert inbox[0]["f"]["severity"] == "medium" and inbox[0]["f"]["key"].startswith("req.privacy:")
    assert await pr.observe_inbound(msg, contact="", session_id="whatsapp:0123456789abcdef") is None   # 24 小时内同类去重
    assert await pr.observe_inbound("这个多少钱", session_id="pub:x") is None


async def test_k_到期前3天与到期当天各推一次_标已处理后静默归档(single: None, fr: FakeRedis, pushes: list[str]) -> None:
    from poc_pharma.shared import privacy_requests as pr
    t0 = time.time()
    from poc_pharma.shared import clock
    # 到期日按代码同一个时区（clock.tz()·吉隆坡）算——按本机时区算，GitHub 在 UTC 上跑到吉隆坡零点后就差一天
    due = (datetime.fromtimestamp(t0, clock.tz()).date() + timedelta(days=10)).isoformat()
    rid = "a1b2c3d4e5f6"
    await fr.hset("argus:preq", rid, json.dumps({"id": rid, "channel": "kefu", "ts": int(t0), "type": "access",
                                                 "contact_enc": "", "due": due, "status": "open"}))
    await argus.signal(1, argus.Finding(code="req.privacy", key=f"req.privacy:{rid}", severity="medium",
                                        title=pr.TITLE, detail="x"))
    await argus.process_inbox()
    assert len(pushes) == 1                                             # 收到当时推一次
    for day in (0, 1, 6):                                               # 还剩 10/9/4 天：只在页面（不推）
        await argus.run_round(1, force=True, only=("req.privacy",), now=t0 + day * 86400)
    assert len(pushes) == 1
    await argus.run_round(1, force=True, only=("req.privacy",), now=t0 + 7 * 86400)    # 还剩 3 天 → 推
    await argus.run_round(1, force=True, only=("req.privacy",), now=t0 + 8 * 86400)    # 还剩 2 天 → 不再推
    assert len(pushes) == 2 and pr.DUE_SOON_TITLE in pushes[-1]
    await argus.run_round(1, force=True, only=("req.privacy",), now=t0 + 10 * 86400)   # 当天 → 推
    await argus.run_round(1, force=True, only=("req.privacy",), now=t0 + 11 * 86400)   # 逾期 → 不再推
    assert len(pushes) == 3 and pr.DUE_TODAY_TITLE in pushes[-1]
    assert await pr.mark_done(1, rid, by="老板")
    assert not [o for o in await argus.open_findings(1) if o["code"] == "req.privacy"]
    assert len(pushes) == 3                                             # 标已处理 = 静默归档（不推「已恢复」）
    lst = await pr.list_requests(1)
    assert lst[0]["status"] == "done" and lst[0]["done_by"] == "老板"
    assert not await pr.mark_done(1, "not-an-id", by="x")


# ══════════ 对外回复里的个人信息（只数次数） ══════════
async def test_pii外发_只记次数不存原文_访客自己的号码不算(single: None, fr: FakeRedis) -> None:
    from poc_pharma.shared import argus_outbound as ao
    visitor = "我的电话是 13812345678，请回电"
    reply = "好的，我们会打 13812345678 联系您。另：张三身份证 11010519491231002X"
    got = await ao.count_outbound(reply, visitor, session_id="pub:abc")
    assert got == {"id_card": 1}                                       # 访客自己报的手机号不算
    stored = json.dumps(fr.h, ensure_ascii=False)
    assert "11010519491231002X" not in stored and "张三" not in stored and "13812345678" not in stored
    k = [x for x in fr.h if x.startswith("argus:pii_out:")]
    assert k and fr.h[k[0]] == {"id_card": "1"} and fr.ttl[k[0]] == 3 * 86400


async def test_pii外发检查_命中_未命中_安静24小时恢复(single: None, fr: FakeRedis) -> None:
    from poc_pharma.shared import argus_outbound as ao
    t = time.time()
    assert await ao.check_pii_outbound(await _ctx(now=t)) == []
    for _ in range(2):
        await ao.count_outbound("联系 13900001111", "", session_id="pub:a", now=t)
    assert await ao.check_pii_outbound(await _ctx(now=t)) == []        # 手机号 2 次不提醒
    await ao.count_outbound("还有 13900002222", "", session_id="pub:a", now=t)
    got = await ao.check_pii_outbound(await _ctx(now=t))
    assert [f.severity for f in got] == ["medium"]
    await ao.count_outbound("卡号 6222021234567890128", "", session_id="pub:a", now=t)
    got = await ao.check_pii_outbound(await _ctx(now=t))
    assert sorted(f.severity for f in got) == ["high", "medium"]
    assert await ao.check_pii_outbound(await _ctx(now=t + 25 * 3600)) == []   # 安静满 24 小时


async def test_ann对外面_旁路不改回复_接了两处钩子(single: None, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from poc_pharma.agents.concierge import agent as ca
    from poc_pharma.shared import go_live
    seen: dict[str, Any] = {}

    async def _online(sid: Any) -> bool:
        return True

    async def _obs(text: str, **kw: Any) -> None:
        seen["in"] = text

    async def _cnt(reply: str, visitor: str = "", **kw: Any) -> dict[str, int]:
        seen["out"] = (reply, visitor)
        return {}

    async def _rwr(fn: Any, *a: Any, **k: Any) -> str:
        return "这是回复 13812345678"
    monkeypatch.setattr(go_live, "online_for_session", _online)
    monkeypatch.setattr(ca, "reply_with_retry", _rwr)
    monkeypatch.setattr(ca, "classify", lambda m: "")
    from poc_pharma.shared import argus_outbound, privacy_requests
    monkeypatch.setattr(privacy_requests, "observe_inbound", _obs)
    monkeypatch.setattr(argus_outbound, "count_outbound", _cnt)
    agent = ca.PharmaConciergeAgent.__new__(ca.PharmaConciergeAgent)
    out = await agent.ask("请删除我的个人信息", session_id="pub:zz")
    for _ in range(5):
        await asyncio.sleep(0)
    assert out == "这是回复 13812345678"                                  # 回复一字不改
    assert seen["in"] == "请删除我的个人信息" and seen["out"] == ("这是回复 13812345678", "请删除我的个人信息")
    src = (ROOT / "poc_pharma/agents/concierge/agent.py").read_text(encoding="utf-8")
    assert src.count("_argus_bg(_pii_outbound(") == 2 and src.count("_argus_bg(_privacy_request(") == 1


# ══════════ G 公开分享链接 ══════════
class FakeFC:
    def __init__(self, ent: dict[str, str] | None = None, code: int = 0) -> None:
        self.ent = ent or {}
        self.code = code
        self.calls: list[tuple[str, str]] = []

    async def call_api(self, method: str, path: str, data: Any = None) -> dict[str, Any]:
        self.calls.append((method, path))
        if self.code:
            return {"code": self.code, "msg": "Access denied. One of the following scopes is required"}
        tok = path.split("/permissions/")[1].split("/")[0]
        return {"code": 0, "data": {"permission_public": {"link_share_entity": self.ent.get(tok, "tenant_readable")}}}


def _fake_share(monkeypatch: pytest.MonkeyPatch, fc: FakeFC, ledger: str = "bascnLedger0000001") -> None:
    from poc_pharma.shared import share_audit

    async def _cl() -> FakeFC:
        return fc
    monkeypatch.setattr(share_audit, "_client", _cl)
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", ledger)
    patch_db(monkeypatch, FakeConn(lambda sql, a: []))


def test_g_认得出飞书文档链接() -> None:
    from poc_pharma.shared import share_audit as sa
    t = ("看这个 https://abc.feishu.cn/docx/AbCdEf123456 还有 https://x.larksuite.com/base/Bascn0000111 "
         "和 https://abc.feishu.cn/sheets/Shtcn99887766 重复 https://abc.feishu.cn/docx/AbCdEf123456")
    assert sa.links_in(t) == [("docx", "AbCdEf123456"), ("bitable", "Bascn0000111"), ("sheet", "Shtcn99887766")]


async def test_g_互联网公开出high_只调云文档权限接口_恢复(single: None, fr: FakeRedis, pushes: list[str],
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import share_audit as sa
    fc = FakeFC({"bascnLedger0000001": "anyone_editable"})
    _fake_share(monkeypatch, fc)
    got = await sa.check_public_share(await _ctx())
    assert got and got[0].severity == "high" and "分享" in got[0].detail and "系统不会替您改" in got[0].detail
    assert fc.calls and all(m == "GET" and p.startswith("/drive/v1/permissions/") and "/public?type=" in p
                            for m, p in fc.calls)
    src = (ROOT / "poc_pharma/shared/share_audit.py").read_text(encoding="utf-8")
    assert "/contact/" not in src and "contact/v3" not in src and '"PATCH"' not in src and '"POST"' not in src
    await argus.run_round(1, force=True, only=("share.public",))
    assert [o for o in await argus.open_findings(1) if o["code"] == "share.public"]
    fc.ent = {}
    await argus.run_round(1, force=True, only=("share.public",))
    assert not [o for o in await argus.open_findings(1) if o["code"] == "share.public"]


async def test_g_组织内分享不提醒(single: None, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import share_audit as sa
    _fake_share(monkeypatch, FakeFC({"bascnLedger0000001": "tenant_readable"}))
    assert await sa.check_public_share(await _ctx()) == []


async def test_g_没开权限显示暂缺不报错(single: None, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import share_audit as sa
    _fake_share(monkeypatch, FakeFC(code=99991672))
    assert await sa.check_public_share(await _ctx()) is None
    st = await sa.status(1)
    assert st["missing_scope"] and st["missing_scope"].startswith("暂缺：需要开 ") and "权限" in st["missing_scope"]
    fp = (ROOT / "poc_pharma/shared/feishu_provision.py").read_text(encoding="utf-8")
    assert '"drive:drive:readonly"' in fp and "contact" not in re.sub(r"#[^\n]*|\"\"\"[\s\S]*?\"\"\"", "", fp)


async def test_g_托管企业不查_不碰飞书(multi: None, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import share_audit as sa
    fc = FakeFC({"bascnLedger0000001": "anyone_readable"})
    _fake_share(monkeypatch, fc)
    assert await sa.check_public_share(await _ctx(7)) == []
    assert fc.calls == []


# ══════════ H 钥匙用太久 ══════════
async def test_h_平台授权超期_第一次推之后只在页面_换了就恢复(single: None, fr: FakeRedis,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.channels import creds
    from poc_pharma.shared import argus_keys as ak
    from poc_pharma.shared import feishu_provision
    old = int(time.time()) - 400 * 86400
    store: dict[str, dict[str, Any]] = {"telegram": {"connected_at": old},
                                        "whatsapp": {"connected_at": old, "expires_at": int(time.time()) + 999}}

    async def _pub(eid: int) -> dict[str, Any]:
        return store

    async def _none(eid: int) -> dict[str, Any]:
        return {}

    async def _no_creds() -> dict[str, Any]:
        return {}
    monkeypatch.setattr(creds, "load_all_public", _pub)
    monkeypatch.setattr(creds, "load_all_publish_public", _none)
    monkeypatch.setattr(feishu_provision, "all_configured", _no_creds)
    monkeypatch.delenv("WECOM_APP_SECRET", raising=False)
    got = await ak.check_key_age(await _ctx())
    assert [f.key for f in got] == ["keys.age:chan:telegram"] and got[0].severity == "medium"   # 带到期日的不算
    again = await ak.check_key_age(await _ctx())
    assert again[0].severity == "low"
    store["telegram"] = {"connected_at": old, "refreshed_at": int(time.time())}
    assert await ak.check_key_age(await _ctx()) == []
    monkeypatch.setenv("SECRET_ROTATE_DAYS", "500")                    # 复用 secret_age 的「多少天算该换」
    store["telegram"] = {"connected_at": old}
    assert await ak.check_key_age(await _ctx()) == []


async def test_h_飞书凭证_第一次见起算_钥匙一换重新起算(single: None, fr: FakeRedis,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.channels import creds
    from poc_pharma.shared import argus_keys as ak
    from poc_pharma.shared import feishu_provision
    cfg = {"orchestrator": {"app_id": "cli_test000000001", "app_secret": "secret-one-xxxxxxxx"}}

    async def _cfg() -> dict[str, Any]:
        return cfg

    async def _none(eid: int) -> dict[str, Any]:
        return {}
    monkeypatch.setattr(feishu_provision, "all_configured", _cfg)
    monkeypatch.setattr(creds, "load_all_public", _none)
    monkeypatch.setattr(creds, "load_all_publish_public", _none)
    assert await ak.check_key_age(await _ctx()) == []                  # 第一次见：从今天起算
    seen = json.loads(fr.h["argus:mem"]["keys.seen"])
    assert "secret-one" not in json.dumps(seen)                        # 只存指纹，不存钥匙
    seen["feishu:orchestrator"]["since"] = time.time() - 400 * 86400
    await fr.hset("argus:mem", "keys.seen", json.dumps(seen))
    got = await ak.check_key_age(await _ctx())
    assert got and "至少已用" in got[0].detail and "Nova" in got[0].detail
    cfg["orchestrator"] = {"app_id": "cli_test000000001", "app_secret": "secret-two-yyyyyyyy"}
    assert await ak.check_key_age(await _ctx()) == []                  # 换了钥匙 = 重新起算
    src = (ROOT / "poc_pharma/shared/argus_keys.py").read_text(encoding="utf-8")
    assert "secret_age._rotate_days()" in src and "secret_age._age_days(" in src and "secret_age._months_cn(" in src


# ══════════ J 备份试恢复 ══════════
async def _set_verify(fr: FakeRedis, **kw: Any) -> None:
    await fr.set("ops:backup:verify", json.dumps({"ts": int(time.time()), "ok": 0, "skipped": 0,
                                                  "reason_code": "", **kw}))


async def test_j_失败high给人话_空间不够medium_成功恢复(single: None, fr: FakeRedis, pushes: list[str]) -> None:
    from poc_pharma.shared import backup_verify as bv
    await _set_verify(fr, reason_code="decrypt_failed")
    got = await bv.check_backup_verify(await _ctx())
    assert [f.severity for f in got] == ["high"] and "口令" in got[0].detail
    await _set_verify(fr, reason_code="no_room", skipped=1)
    got = await bv.check_backup_verify(await _ctx())
    assert [f.severity for f in got] == ["medium"] and "磁盘" in got[0].detail
    await _set_verify(fr, reason_code="decrypt_failed")
    await argus.run_round(1, force=True, only=("sys.backup_verify",))
    assert [o for o in await argus.open_findings(1) if o["code"] == "sys.backup_verify"]
    await _set_verify(fr, ok=1, reason_code="ok")
    await argus.run_round(1, force=True, only=("sys.backup_verify",))
    assert not [o for o in await argus.open_findings(1) if o["code"] == "sys.backup_verify"]
    assert pushes and pushes[-1].startswith("已恢复：")


async def test_j_有备份但40天没确认过_medium_没装备份不提(single: None, fr: FakeRedis) -> None:
    from poc_pharma.shared import backup_verify as bv
    assert await bv.check_backup_verify(await _ctx()) == []           # 没装备份：什么都不提
    await fr.set("ops:backup:status", json.dumps({"ts": int(time.time()), "ok": 1, "hints": ""}))
    assert await bv.check_backup_verify(await _ctx()) == []           # 刚看到备份：从今天起算
    await fr.hset("argus:mem", "bv.first_backup_seen", json.dumps(time.time() - 50 * 86400))
    got = await bv.check_backup_verify(await _ctx())
    assert [f.severity for f in got] == ["medium"] and "天没有确认" in got[0].detail


async def test_j_托管模式不跑(multi: None, fr: FakeRedis) -> None:
    from poc_pharma.shared import backup_verify as bv
    await _set_verify(fr, reason_code="decrypt_failed")
    assert await bv.check_backup_verify(await _ctx(1)) == []


def _block(src: str, name: str) -> str:
    m = re.search(rf"# --- {name} begin ---.*?# --- {name} end ---", src, re.S)
    assert m
    return m.group(0)


# ══════════ 接口只老板 ══════════
def _client(role: str) -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from poc_pharma import argus_privacy_api, dashboard_api
    app = FastAPI()
    app.include_router(argus_privacy_api.router)
    app.dependency_overrides[dashboard_api.current_user] = lambda: {"role": role, "enterprise_id": 1, "user_id": 3,
                                                                    "name": "王总"}
    return TestClient(app)


@pytest.mark.parametrize("role", ["manager", "sales", "default"])
def test_接口_经理员工403(role: str) -> None:
    c = _client(role)
    assert c.get("/api/argus/privacy").status_code == 403
    assert c.post("/api/argus/privacy/requests/a1b2c3d4e5f6/done", json={}).status_code == 403


def test_接口_老板看得到_形状(single: None, fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_db(monkeypatch, FakeConn(lambda sql, a: []))
    from poc_pharma.shared import feishu_provision

    async def _none() -> Any:
        return None
    monkeypatch.setattr(feishu_provision, "primary_credentials", _none)
    c = _client("boss")
    r = c.get("/api/argus/privacy")
    assert r.status_code == 200
    d = r.json()
    assert set(d) == {"requests", "retention", "share", "keys", "backup_verify"}
    assert set(d["retention"]) == {"resume", "staff", "chat"}
    assert {"missing_scope", "public_docs"} <= set(d["share"])
    assert c.post("/api/argus/privacy/requests/a1b2c3d4e5f6/done", json={}).status_code == 404
