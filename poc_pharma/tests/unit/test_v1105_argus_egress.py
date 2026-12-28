# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么（与 pyproject 里同类测试文件同口径）
"""Argus · 数据去向记录（B·「不另建台账」）。

锁住：① 次数只从已有记录现算（用量表 / 对话记录 / 内容中心发布结果）·不写任何新键、不读任何内容；
② 去向映射（本机算力不算离开·网页对话不算离开）；③ 中央多租户只算本企业；④ 时间线补零、没有记录的去向不显示次数；
⑤ CSV 防公式；⑥ 客户可见面没有模型名 / 用量单位 / 美元；
⑦ **每一条「做了什么保护」与「从未离开」都有一条锁住代码确实这么做**（代码一改说明就对不上、测试失败）。
"""
from __future__ import annotations

import asyncio
import inspect
import io
import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import argus_egress as eg
from poc_pharma.tests.unit.argus_fakes import FakeConn, patch_db

ROOT = Path(__file__).resolve().parents[3]
TODAY = date.today()
SECRET_CONTENT = "绝密客户张三的报价 ¥123"


def _handler(usage: list[dict[str, Any]] | None = None, chats: list[dict[str, Any]] | None = None,
             drafts: list[dict[str, Any]] | None = None, fail: str = "") -> Any:
    def h(sql: str, args: tuple[Any, ...]) -> Any:
        if "FROM vendor_usage" in sql:
            if fail == "usage":
                raise RuntimeError("no table")
            return list(usage or [])
        if "FROM chat_messages" in sql:
            if fail == "chat":
                raise RuntimeError("no table")
            return list(chats or [])
        if "FROM content_drafts" in sql:
            return list(drafts or [])
        return []
    return h


def _single(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def _own() -> int:
        return 7
    monkeypatch.setattr(tenant, "own_eid", _own)


def _multi(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


USAGE = [
    {"day": TODAY, "agent": "sales", "calls": 5},
    {"day": TODAY, "agent": "orchestrator", "calls": 3},
    {"day": TODAY - timedelta(days=1), "agent": "judge", "calls": 4},
    {"day": TODAY, "agent": "kb_vision", "calls": 2},
    {"day": TODAY, "agent": "hr", "calls": 1},
    {"day": TODAY, "agent": "deep_research_web", "calls": 2},
    {"day": TODAY, "agent": "render", "calls": 50},      # 本机出片：不算离开
    {"day": TODAY, "agent": "media_ai", "calls": 9},     # 本机识别：不算离开
]
CHATS = [
    {"day": TODAY, "chat_id": "oc_abc", "n": 6, "content_enc": SECRET_CONTENT},
    {"day": TODAY, "chat_id": "wecom-zhangsan", "n": 2},
    {"day": TODAY, "chat_id": "whatsapp-1a2b3c", "n": 3},
    {"day": TODAY, "chat_id": "dash:7:12:abc", "n": 40},   # 网页 / 桌面对话：在本系统里聊，不算离开
]
DRAFTS = [
    {"results": json.dumps({"channels": {
        "facebook": {"state": "published", "at": datetime.now(UTC).isoformat()},
        "douyin": {"state": "manual", "at": datetime.now(UTC).isoformat()},       # 人在 App 里发的：不经本系统
        "tiktok": {"state": "failed", "at": datetime.now(UTC).isoformat()}}})},
    {"results": {"channels": {"youtube": {"state": "published", "at": datetime.now(UTC).isoformat()}}}},
]


# ── ① ② 现算与映射 ──────────────────────────────────────────────────────────
def test_用途映射_本机算力不算离开() -> None:
    assert eg.usage_dest("judge") == "judge"
    assert eg.usage_dest("kb_vision") == eg.usage_dest("vision") == eg.usage_dest("hr") == "ai_vision"
    assert eg.usage_dest("deep_research_web") == "web"
    assert eg.usage_dest("sales") == eg.usage_dest("i18n") == eg.usage_dest("argus") == "ai"
    for a in ("render", "media_ai", "kb_ai"):
        assert eg.usage_dest(a) is None


def test_会话号映射_网页对话不算离开() -> None:
    assert eg.chat_dest("oc_123") == eg.chat_dest("ou_123") == "feishu"
    assert eg.chat_dest("wecom-abc") == eg.chat_dest("wecom:abc") == "wecom"
    for ch in ("whatsapp", "messenger", "instagram", "telegram", "dingtalk", "line", "zalo", "slack", "teams"):
        assert eg.chat_dest(f"{ch}-ab12") == "channels"
        assert eg.chat_dest(f"{ch}:0123456789abcdef") == "channels"                # Ann 回给对外客户的会话
    assert eg.chat_dest("dash:1:2:x") is None and eg.chat_dest("kefu-xyz") is None and eg.chat_dest("") is None


def test_单租户_从已有记录现算次数(monkeypatch: pytest.MonkeyPatch) -> None:
    _single(monkeypatch)
    conn = FakeConn(_handler(USAGE, CHATS, DRAFTS))
    patch_db(monkeypatch, conn)
    out = _run(eg.summary(None, 30))
    by = {d["key"]: d for d in out["destinations"]}
    assert by["ai"]["count"] == 8 and by["ai_vision"]["count"] == 3 and by["judge"]["count"] == 4
    assert by["web"]["count"] == 2 and "日常对话里的联网查询" in by["web"]["note"]
    assert by["feishu"]["count"] == 6 and by["wecom"]["count"] == 2 and by["channels"]["count"] == 3
    assert by["publish"]["count"] == 2                                # 只算系统真发出去的
    assert sorted(p["name"] for p in by["publish"]["platforms"]) == ["Facebook 主页", "YouTube"]
    assert by["vendor"]["count"] is None and by["vendor"]["has_record"] is False   # 没有单独记录：不显示次数
    s = out["summary"]
    assert s["left_times"] == 8 + 3 + 4 + 2 + 6 + 2 + 3 + 2
    assert s["destinations"] == 8
    assert s["deidentified_share"] == round((4 + 2) / s["left_times"], 3)   # 判断引擎 + 联网搜索
    assert {c["category"] for c in out["by_category"]} >= {"对话文字", "文件节选", "图片", "搜索关键词", "回复文字", "发布内容"}
    assert out["never_left"] == [x["text"] for x in eg.NEVER_LEFT]
    # 只读：一条写 SQL 都没有；内容列一个都没读
    for sql in conn.sqls:
        assert sql.lstrip().upper().startswith("SELECT"), sql
        assert "content_enc" not in sql and "title" not in sql.lower() and " body" not in sql.lower()
    assert SECRET_CONTENT not in json.dumps(out, ensure_ascii=False)


def test_某个来源读不到_如实标而不是写0(monkeypatch: pytest.MonkeyPatch) -> None:
    _single(monkeypatch)
    patch_db(monkeypatch, FakeConn(_handler(USAGE, CHATS, DRAFTS, fail="chat")))
    by = {d["key"]: d for d in _run(eg.summary(None, 7))["destinations"]}
    assert by["feishu"]["count"] is None and by["feishu"]["note"] == "这一项的记录暂时读不到"
    assert by["ai"]["count"] == 8


def test_不另建台账_不写任何缓存键(monkeypatch: pytest.MonkeyPatch) -> None:
    src = (ROOT / "poc_pharma" / "shared" / "argus_egress.py").read_text(encoding="utf-8")
    code = re.sub(r'"""[\s\S]*?"""|#[^\n]*', "", src)
    for bad in ("redis", "lpush", "hset", "INSERT", "UPDATE ", "DELETE", "log_decision"):
        assert bad not in code, bad


# ── ③ 多租户隔离 ─────────────────────────────────────────────────────────────
def test_多租户只算本企业(monkeypatch: pytest.MonkeyPatch) -> None:
    _multi(monkeypatch)
    conn = FakeConn(_handler(USAGE, CHATS, DRAFTS))
    patch_db(monkeypatch, conn)
    _run(eg.summary(42, 30))
    usage_sql = next(s for s in conn.sqls if "FROM vendor_usage" in s)
    assert "COALESCE(v.enterprise_id, u.enterprise_id) = $2" in usage_sql and "synthetic:%" in usage_sql
    chat_sql = next(s for s in conn.sqls if "FROM chat_messages" in s)
    assert "c.enterprise_id = $2" in chat_sql
    pub_sql = next(s for s in conn.sqls if "FROM content_drafts" in s)
    assert "eid = $2" in pub_sql


def test_多租户没有企业号_什么都不算(monkeypatch: pytest.MonkeyPatch) -> None:
    _multi(monkeypatch)
    conn = FakeConn(_handler(USAGE, CHATS, DRAFTS))
    patch_db(monkeypatch, conn)
    out = _run(eg.summary(None, 30))
    assert out["summary"]["left_times"] == 0 and conn.sqls == []


# ── ④ 时间线 ─────────────────────────────────────────────────────────────────
def test_时间线按天补零(monkeypatch: pytest.MonkeyPatch) -> None:
    _single(monkeypatch)
    patch_db(monkeypatch, FakeConn(_handler(USAGE, CHATS, DRAFTS)))
    t = _run(eg.timeline(None, "judge", 7))
    assert len(t["days"]) == 7 and t["days"][-1]["day"] == TODAY.isoformat()
    assert t["days"][-2]["count"] == 4 and t["days"][-1]["count"] == 0
    v = _run(eg.timeline(None, "vendor", 7))
    assert v["no_record"] is True and v["days"] == []
    with pytest.raises(ValueError):
        _run(eg.timeline(None, "nowhere", 7))
    assert eg._clamp_days(9999) == 400 and eg._clamp_days(0) == 1


# ── ⑤ CSV ────────────────────────────────────────────────────────────────────
def test_CSV_防公式_有汇总与明细(monkeypatch: pytest.MonkeyPatch) -> None:
    _single(monkeypatch)
    patch_db(monkeypatch, FakeConn(_handler(USAGE, CHATS, DRAFTS)))
    text = _run(eg.csv_text(None, 30))
    assert text.splitlines()[0].startswith("去向,数据类别,近 30 天次数")
    assert "没有单独记录" in text and "从未离开本服务器" in text
    assert eg._cell("=HYPERLINK(1)") == "'=HYPERLINK(1)" and eg._cell("@x") == "'@x" and eg._cell(5) == 5


# ── ⑥ 客户可见面 ─────────────────────────────────────────────────────────────
def test_接口只给老板() -> None:
    from poc_pharma import argus_egress_api as api
    from poc_pharma.dashboard_api import _boss_only
    for fn in (api.egress_overview, api.egress_timeline, api.egress_csv):
        dep = inspect.signature(fn).parameters["user"].default
        assert getattr(dep, "dependency", None) is _boss_only, fn.__name__
    paths = {r.path for r in api.router.routes}
    assert paths == {"/api/argus/egress", "/api/argus/egress/timeline", "/api/argus/egress.csv"}


def test_接口_未知去向404(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import argus_egress_api as api
    with pytest.raises(HTTPException) as e:
        _run(api.egress_timeline(dest="moon", days=7, user={"role": "boss", "enterprise_id": 1}))
    assert e.value.status_code == 404


# ── ⑦ 每条「做了什么保护」都锁住代码 ─────────────────────────────────────────
def _lock_rx_out() -> None:
    from poc_pharma.shared.rx_filter import filter_rx_price
    out = filter_rx_price("这个品 ¥99 一盒", '{"is_prescription": true, "compliance_note": "x"}')
    assert "99" not in out


def _lock_secret_out() -> None:
    from poc_pharma.shared.secrecy_filter import scrub_secrets
    assert "sk-ant-abcdefghijk123" not in scrub_secrets("钥匙是 sk-ant-abcdefghijk123")


def _lock_confidential_never() -> None:
    from poc_pharma.shared import kb_vision
    assert asyncio.run(kb_vision.is_confidential("internal", "a.pdf", "", "confidential")) is True


def _lock_vision_default_off() -> None:
    from poc_pharma.shared import runtime_flags
    assert "FF_KB_VISION" not in runtime_flags._DEFAULT_ON
    assert "FF_KB_VISION" in runtime_flags.TOGGLEABLE


def _lock_judge_mask() -> None:
    from poc_pharma.shared import judge
    raw = ["13812345678", "11010519491231002X", "6222021234567890128", "a.b@example.com",
           "ou_abcdefghijklmnopqrstuvwxyz", "sk-abcdefghijklmnopqrst"]
    out = judge.mask("手机 13812345678 身份证 11010519491231002X 卡 6222021234567890128 邮箱 a.b@example.com "
                     "ou_abcdefghijklmnopqrstuvwxyz 钥匙 sk-abcdefghijklmnopqrst")
    for r in raw:
        assert r not in out, r


def _lock_judge_clip() -> None:
    from poc_pharma.shared import judge
    assert len(judge.mask("字" * 100_000)) <= judge._STATE_CLIP


def _lock_web_private() -> None:
    from poc_pharma.shared import web_lookup
    assert web_lookup._private_markers("13812345678 明天天气") == "电话号码"
    assert web_lookup._private_markers("a@b.com 是什么") == "邮箱"
    assert web_lookup._private_markers("11010519491231002X 查一下") == "证件号"


def _lock_web_customer(mp: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import llm_client, web_lookup
    mp.setattr(web_lookup, "enabled", lambda: True)

    async def _cust(q: str) -> str:
        return "华康商贸" if "华康商贸" in q else ""
    mp.setattr(web_lookup, "_customer_name_in", _cust)

    class _Boom:
        def __init__(self, *a: Any, **k: Any) -> None:
            raise AssertionError("不该连出去")
    mp.setattr(llm_client, "AsyncAnthropic", _Boom)
    r = asyncio.run(web_lookup.web_lookup("华康商贸最近的新闻"))
    assert "error" in r and "不拿到外网去查" in r["error"]
    assert "error" in asyncio.run(web_lookup.web_lookup("帮我查 13812345678 是谁"))


def _lock_web_switch(mp: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import runtime_flags, web_lookup
    assert web_lookup.FLAG == "FF_WEB_LOOKUP" and "FF_WEB_LOOKUP" in runtime_flags.TOGGLEABLE
    mp.setattr(web_lookup, "enabled", lambda: False)
    assert "关闭" in asyncio.run(web_lookup.web_lookup("明天天气"))["error"]


def _lock_external_tenant() -> None:
    from poc_pharma import main
    body = {"header": {"tenant_key": "own"}, "event": {"sender": {"tenant_key": "other"}}}
    assert main._is_external_tenant(body) is True
    assert main._is_external_tenant({"header": {"tenant_key": "own"}, "event": {"sender": {"tenant_key": "own"}}}) is False


def _lock_sender_hash() -> None:
    from poc_pharma.channels import base
    h = base.sender_hash("whatsapp", "60123456789")
    assert re.fullmatch(r"[0-9a-f]{16}", h) and "60123456789" not in h


def _lock_publish_preview(mp: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import publish_approval as pa
    draft = {"id": 5, "approval_id": 9, "status": "pending", "kind": "post", "title": "t", "body": "b"}
    h = pa.cs.content_hash(draft)
    draft["content_hash"] = h

    async def _get(eid: Any, did: Any) -> dict[str, Any]:
        return dict(draft)
    mp.setattr(pa.cs, "get", _get)
    with pytest.raises(pa.NotPreviewedError):
        asyncio.run(pa._verified({"draft_id": 5, "content_hash": h}, ticket=9, eid=1))
    ok = asyncio.run(pa._verified({"draft_id": 5, "content_hash": h, "previewed_hash": h}, ticket=9, eid=1))
    assert ok["id"] == 5


def _lock_image_meta() -> None:
    from PIL import Image

    from poc_pharma.shared import image_privacy
    src = Image.new("RGB", (16, 16), (200, 10, 10))
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"                      # 相机厂商
    gps = exif.get_ifd(0x8825)                       # GPS：纬度
    gps[1] = "N"
    gps[2] = (22.0, 30.0, 0.0)
    buf = io.BytesIO()
    src.save(buf, "JPEG", exif=exif.tobytes())
    buf.seek(0)
    assert Image.open(buf).getexif().get_ifd(0x8825)       # 原图真带着 GPS
    buf.seek(0)
    out = io.BytesIO()
    image_privacy.save_jpeg(Image.open(buf), out)
    out.seek(0)
    got = Image.open(out)
    assert len(got.getexif()) == 0 and "exif" not in got.info


def _lock_fault_only() -> None:
    from poc_pharma.shared import error_signatures as es
    try:
        raise ValueError("客户张三 13812345678 价格 99")
    except ValueError as exc:
        sig = es.signature_of(exc, "http")
    blob = json.dumps(sig, ensure_ascii=False)
    assert sig is not None and set(sig) <= {"id", "t", "f", "v", "w", "c"}
    assert "13812345678" not in blob and "张三" not in blob
    clean = es.sanitize_sig({"id": sig["id"], "t": "ValueError", "f": ["poc_pharma/x.py:f:1", "客户原文 13812345678"],
                             "msg": "客户原文", "v": "1.0", "w": "http"})
    assert clean is not None and "msg" not in clean and clean["f"] == ["poc_pharma/x.py:f:1"]


def _lock_kbctx_confidential(mp: pytest.MonkeyPatch) -> None:
    """段落背景：机密 / AI 沉淀件不送去写背景——挑资料的查询就排除；万一挑到机密切片，写背景的出口一次都不调。"""
    from poc_pharma.shared import kb_contextual as kc
    from poc_pharma.shared import knowledge_base as kb
    assert set(kb.AI_DEPOSIT_KINDS) <= set(kc.SKIP_KINDS)
    assert "<> 'confidential'" in kc._SQL_CANDIDATES and "<> ALL($1::text[])" in kc._SQL_CANDIDATES

    class _Never:
        name = "never"

        def available(self) -> bool:
            return True

        async def write(self, req: Any) -> Any:
            raise AssertionError("机密资料不该送出")

    async def _load(chat_id: str, name: str) -> Any:
        return [{"chunk_id": 1, "idx": 0, "text": "机密底价细节", "sensitivity": "confidential", "source_id": 7}], None
    mp.setattr(kc, "_load", _load)
    kc.set_writer(_Never())
    try:
        out = asyncio.run(kc.process_source({"chat_id": "internal", "source_name": "a.txt", "source_id": 7}, 1, None))
    finally:
        kc.set_writer(None)
    assert out == "confidential"


def _lock_kbctx_switch() -> None:
    from poc_pharma.shared import kb_contextual as kc
    from poc_pharma.shared import runtime_flags
    assert kc.FLAG == "FF_KB_CONTEXT" and kc.FLAG in runtime_flags.TOGGLEABLE
    src = inspect.getsource(kc._settle_applied)
    assert "flag_on(eid)" in src and "reverted" in src          # 关了 → 后台把向量改回入库原样


def _lock_feedback_only() -> None:
    """意见反馈送到服务方：上报体只有白名单字段，账号 / 聊天 / 文件进不去（出本机前再收一次口）。
    多一个 fid＝客户端随机生成的去重编号（16 位十六进制·不含任何信息）。"""
    from poc_pharma.shared import feedback_relay as fr
    assert fr.WIRE_FIELDS == ("text", "category", "version", "ts", "fid")
    assert re.fullmatch(r"[0-9a-f]{16}", fr.new_fid()) and fr.clean_fid("boss@corp.example") == ""
    w = fr.wire("界面卡住了", "problem", "1.3.73", 1)
    assert set(w) == set(fr.WIRE_FIELDS) and w["category"] == "problem"
    src = inspect.getsource(fr._post)
    assert "body = {k: payload.get(k) for k in WIRE_FIELDS}" in src and "json=body" in src
    assert "account" not in inspect.getsource(fr.wire) and "account" not in src


def _lock_ui_error_only() -> None:
    """界面出错上报：上报体只有白名单字段，每个值只能是固定名单里的词（错误原文 / 输入 / 账号没有地方放）；出本机前只取白名单
    字段；中央再清洗一遍；企业级开关老板可关（关了一条都不出本机）。"""
    from poc_pharma.shared import runtime_flags
    from poc_pharma.shared import ui_error_relay as ue
    assert ue.WIRE_FIELDS == ("kind", "ts", "page", "comp", "etype", "ver")
    w = ue.wire("客户张三 13812345678", "RootErrorBoundary", "价格 99 元 boss@corp.example", "1.3.75 张三")
    assert w is not None and set(w) == set(ue.WIRE_FIELDS)
    assert (w["page"], w["etype"], w["ver"]) == (ue.OTHER_PAGE, ue.OTHER, "")
    assert ue.wire("经营概览", "张三的组件", "TypeError", "1.3.75") is None              # 组件不在固定名单 → 整条不发
    got = ue.parse_wire({"kind": "ui_error", "page": "经营概览", "comp": "LiquidChat", "etype": "HTTP_500",
                         "ver": "1.3.75", "ts": 1, "detail": "客户原文 13812345678", "account": "boss@corp.example"})
    assert got is not None and "detail" not in got and "account" not in got
    assert "13812345678" not in ue.detail_line(got) and "boss@" not in ue.detail_line(got)
    src = inspect.getsource(ue._post)
    assert "dict.fromkeys(WIRE_FIELDS)" in src and "if k in WIRE_FIELDS" in src and "json=body" in src
    sub = inspect.getsource(ue.submit)
    assert sub.index("enabled_for(eid)") < sub.index("_claim(") < sub.index("_post(w)")   # 关着：连去重名额都不占
    assert ue.FLAG == "FF_UI_ERROR_REPORT" and ue.FLAG in runtime_flags.TOGGLEABLE
    api_src = (ROOT / "poc_pharma" / "ui_error_api.py").read_text(encoding="utf-8")
    assert "message" not in api_src and "detail" not in api_src and "account" not in api_src


def _lock_health_counts() -> None:
    """使用情况上报：上报体只有白名单字段；人数 / 片数 / 次数只能是档位；渠道只能是固定名单；企业级开关老板可关。"""
    from poc_pharma.shared import health_beacon as hb
    from poc_pharma.shared import runtime_flags
    # 多了 features（各功能近 30 天按档位的使用次数·功能名单写死在 shared/feature_usage·只有代号与档位）
    assert hb.WIRE_FIELDS == ("version", "golive", "online", "users_active_7d", "users_total", "kb_chunks", "turns_7d",
                              "channels", "ts", "features")
    w = hb.wire({"users_active_7d": "张三", "kb_chunks": 37, "channels": ["feishu", "boss@corp.example"],
                 "golive": {"kb": True, "客户名": True}, "account": "13800000000", "chat": "原文"})
    assert set(w) == set(hb.WIRE_FIELDS) and w["users_active_7d"] == "0" and w["kb_chunks"] == "0"
    assert w["channels"] == ["feishu"] and w["golive"] == {"kb": True}
    w2 = hb.wire({"features": {"quotation": "6-10", "客户名": "1-2", "kb_upload": "张三", "approvals": 37}})
    assert w2["features"] == {"quotation": "6-10"}                                   # 只留名单里的功能代号 + 档位取值
    assert hb.bucket(7) == "6-10" and hb.FLAG in runtime_flags.TOGGLEABLE
    src = inspect.getsource(hb.send_once)
    # 合并修：发送语句改为先组白名单 payload（统一出口锁的调用点识别会把 .get( 当成 HTTP 调用）——仍只发 WIRE_FIELDS
    assert "dict.fromkeys(WIRE_FIELDS)" in src and "if k in WIRE_FIELDS" in src and "json=payload" in src and "enabled_for(eid)" in src


def _lock_ticket_text() -> None:
    """工单：客户机发给中央的只有标题 / 正文 / 类别 / 紧急程度 / 提交人指纹（不带账号原值）。"""
    from poc_pharma import support_api
    src = inspect.getsource(support_api.ticket_create)
    assert 'req = {"title": body.title[:200], "category": body.category[:16], "text": body.text[:4000],' in src
    assert '"priority": body.priority[:8], "fp": fp}' in src and "account" not in src.split("req = ", 1)[1].split("}", 1)[0]
    from poc_pharma.shared import commerce_client as cc
    fp = cc.op_fingerprint(1, "13800000000")
    assert len(fp) == 16 and "13800000000" not in fp


# ── 短信服务商 / 快递查询 / 邮件外发 / 开票资料 四个新去向的保护说明 ──
def _lock_sms_template(mp: pytest.MonkeyPatch) -> None:
    from poc_pharma.channels import sms_api
    from poc_pharma.shared import sms
    h = sms.phone_hash("13800001234")
    assert re.fullmatch(r"[0-9a-f]{64}", h) and "13800001234" not in h            # 退订名单只存不可逆编号
    mp.setenv("SMS_TEMPLATES", json.dumps([{"code": "free-text", "kind": "notify", "text": "随便写"},
                                           {"code": "SMS_123456", "kind": "notify", "text": "已审核"}]))
    assert [t["code"] for t in sms.templates()] == ["SMS_123456"]                   # 只认服务商审核过的模板编号
    send = inspect.getsource(sms_api.sms_send)
    assert "check_token(body.token" in send and "_claim_token(body.token)" in send   # 每批都要确认卡令牌·用完作废
    assert "{type(exc).__name__}" in inspect.getsource(sms.send_one) and "phone" not in inspect.getsource(sms_api._log)


def _lock_sms_rx_block(mp: pytest.MonkeyPatch) -> None:
    from poc_pharma.channels import sms_api
    from poc_pharma.shared import compute_guard, kb_tool

    async def _empty() -> set[str]:
        return set()
    mp.setattr(kb_tool, "_rx_product_names", _empty)

    def names(v: Any) -> Any:
        async def f() -> Any:
            return v
        return f
    mp.setattr(compute_guard, "restricted_names", names(None))
    assert asyncio.run(sms_api._rx_ok("【阿克米】您的订单已发货")) is False            # 名单读不到：一律不发
    mp.setattr(compute_guard, "restricted_names", names({"安眠宁片"}))
    assert asyncio.run(sms_api._rx_ok("【阿克米】安眠宁片 128/盒")) is False             # 受管制名 + 任何数字
    assert asyncio.run(sms_api._rx_ok("【阿克米】安眠宁片已发货")) is True


def _lock_logistics_min(mp: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import logistics
    seen: list[tuple[str, str, str]] = []

    class _P:
        async def detect(self, num: str) -> str:
            return "sf"

        async def query(self, num: str, com: str, tail: str = "") -> Any:
            seen.append((num, com, tail))
            return logistics.TrackResult(ok=True, carrier=com)
    mp.setattr(logistics, "enabled", lambda: True)
    mp.setattr(logistics, "provider", lambda: _P())
    logistics._cache.clear()
    asyncio.run(logistics.track("SF1234567890", "", "13812345678", eid=1))
    asyncio.run(logistics.track("SF1234567890", "", "13812345678", eid=1))
    assert seen == [("SF1234567890", "sf", "5678")]                                # 只发后四位
    assert set(re.findall(r'"(\w+)": ', inspect.getsource(logistics.Kuaidi100.query).split("param_d", 1)[1].split("}", 1)[0])) \
        <= {"com", "num", "resultv2"}


def _lock_email_confirm() -> None:
    from poc_pharma.agents.concierge import agent as ca
    from poc_pharma.channels import email_api
    send = inspect.getsource(email_api.email_send)
    assert "check_token(body.token" in send and "outbound_approval.gate(" in send
    assert "email_box.send" not in inspect.getsource(email_api.draft_one)          # 起草这一步绝不发信
    assert {"book_appointment", "leave_contact"} <= ca._DRAFT_SIDE_EFFECT_TOOLS and ca._draft_only("email:0123456789abcdef")


def _lock_email_receipt_fixed() -> None:
    """自动回执：出厂关；发出的只能是老板存的那两段字（这条路上没有模型调用）；同一发件人 24 小时一封；发之前问对外消息那一类
    的上限；文字先过风控与价格红线文本侧。"""
    from poc_pharma.channels import email_receipt as er
    from poc_pharma.shared import action_risk
    assert asyncio.run(_receipt_default_off(er))
    assert action_risk.category_of(er.ACTION_KEY) == "external_msg" and er.SENDER_WINDOW_SEC == 86400
    send = inspect.getsource(er.maybe_send)
    assert send.index('if not cfg["on"]') < send.index("check_text(") < send.index("action_risk.begin(") \
        < send.index("nx=True, ex=SENDER_WINDOW_SEC") < send.index("email_box.send(")
    assert 'build(addr, subj, body' in send                                   # 主题与正文 = 设置里的固定文字（过检查后的）
    whole = inspect.getsource(er)
    assert "ask_ann" not in whole and "messages.create" not in whole and "llm" not in whole.lower()
    chk = inspect.getsource(er.check_text)
    assert "risk_check(" in chk and "outbound_ok(" in chk and "injection_guard" in chk


async def _receipt_default_off(er: Any) -> bool:
    class _R:
        async def get(self, k: str) -> Any:
            return None
    from poc_pharma.channels import base

    old = base._redis_box.get("r")
    base._redis_box["r"] = _R()
    try:
        return (await er.load(7))["on"] is False
    finally:
        if old is None:
            base._redis_box.pop("r", None)
        else:
            base._redis_box["r"] = old


def _lock_invoice_only() -> None:
    from poc_pharma import commerce_api
    assert set(commerce_api.InvoiceBody.model_fields) == {"order_no", "title", "tax_no", "kind", "email", "note"}
    assert set(commerce_api.InvoiceProfileBody.model_fields) == {"title", "tax_no", "kind", "email", "auto_request"}
    assert 'req = body.model_dump()' in inspect.getsource(commerce_api.invoice_request)


def _lock_pay_min() -> None:
    # 在线充值下单发给服务方的只有这五样（地区取本机存的·下单人只发指纹）
    from poc_pharma import commerce_api
    assert set(commerce_api.PayOrderBody.model_fields) == {"package_id", "channel", "currency"}
    src = inspect.getsource(commerce_api.pay_create)
    assert ('req = {"package_id": body.package_id[:40], "channel": body.channel[:20], "currency": body.currency[:3], "op": op,'
            in src and '"region": await _region(eid)}' in src)
    assert "op = cc.op_fingerprint(eid," in src                                      # 下单人只发指纹
    ch = inspect.getsource(commerce_api.pay_channels)
    assert 'params={"region": region}' in ch                                         # 查档位只带地区代码


def _lock_image_no_price() -> None:
    # 产品图的描述文字不取价格字段；海报 / 演示图发出前逐段抹价（非路演类连金额也抹）
    from poc_pharma.agents.sales.capabilities import enterprise_visual_gen as ev
    from poc_pharma.agents.sales.capabilities import product_image_gen as pg
    p = pg._build_prompt({"product_name": "示例品", "spec": "10 片", "indication": "卖点甲", "advantage": "卖点乙",
                          "company_name": "某公司", "price": 88.5, "applicable_price": 88.5})
    assert "88.5" not in p and "示例品" in p and "NO price numbers" in p
    assert "price" not in inspect.getsource(pg._build_prompt).replace("NO price numbers", "").replace("绝不含价格", "")
    out, hit = ev._redact_prices("零售价：¥128 现货供应，全场 99 元起", allow_money=False)
    assert hit and "128" not in out and "99 元" not in out
    out2, hit2 = ev._redact_prices("出厂价 35.5 融资 ¥3000 万", allow_money=True)
    assert hit2 and "35.5" not in out2                                               # 路演类：单价照抹
    src = inspect.getsource(ev)
    assert src.count("_redact_prices(") >= 5                                         # 企业名 / 定位 / 标题 / 要点都过一遍


def _lock_image_key_gate(mp: pytest.MonkeyPatch) -> None:
    from poc_pharma.generators import ai_image
    from poc_pharma.shared import model_registry as mr
    mp.delenv("OPENAI_API_KEY", raising=False)
    mp.delenv("IMAGE_PROVIDER", raising=False)
    assert mr.image_available() is False and ai_image.gpt_image_available() is False
    assert ai_image.generate_image("x", ROOT / "nonexistent" / "never.png") == {"ok": False, "in_tokens": 0, "out_tokens": 0}
    src = inspect.getsource(ai_image.generate_image)
    assert src.index("if not gpt_image_available():") < src.index("OpenAI(")          # 没钥匙在建连接之前就返回


# ── 新增去向的保护说明锁（说明写的每一句都在代码里核对）────────────────────────
def _lock_crm_confirm() -> None:
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import crm_tool, crm_writeback
    assert sa.CRM_SPECS["crm_write"].kind == "confirm" and sa.CRM_SPECS["crm_write_deal"].kind == "confirm"
    assert sa.CRM_SPECS["crm_write_deal"].stepup is True                            # 改商机再验身份
    src = inspect.getsource(crm_tool.log_to_crm)
    assert '"op": "draft"' in src and "/api/internal/crm" in src                     # 同事只起草（出确认卡）·不直接写
    wb = inspect.getsource(crm_writeback)
    assert "compute_guard.restricted_names()" in wb and "guard_texts" in wb        # 受管制品类价格不写进去


def _lock_erp_readonly() -> None:
    import re as _re

    from poc_pharma.shared import erp_connect as ec
    src = inspect.getsource(ec)
    calls = _re.findall(r'_http\("([A-Z]+)",\s*([^,]+),', src)
    assert calls and {m for m, _u in calls} <= {"GET", "POST"}
    for m, u in calls:
        if m == "POST":
            assert "suiteql" in u or "LOGIN" in u or "QUERY" in u, u                 # POST 只有查询 / 登录
    for bad in ('"PUT"', '"DELETE"', '"PATCH"', "Save.common", "Submit.common", "Delete.common"):
        assert bad not in src, bad


def _lock_hook_owner() -> None:
    from poc_pharma.shared import open_api_hooks, open_api_jobs
    dl = inspect.getsource(open_api_jobs)
    assert "_guarded_request" in dl and "X-Lucia-Signature" in dl                   # 公网核对 + 签名
    assert "不带结果正文" in dl and "不带结果正文" in inspect.getsource(open_api_hooks)
    assert set(open_api_hooks.SAMPLES["job.finished"]) <= {"event", "job_id", "kind", "status", "finished_at"}
    for ev in open_api_hooks.SAMPLES.values():
        assert not ({"result", "text", "phone", "email", "contact", "name"} & set(ev)), ev


def _lock_mcp_self() -> None:
    from poc_pharma import mcp_server
    from poc_pharma.shared import mcp_tokens, runtime_flags
    assert "FF_MCP_SERVER" in runtime_flags.TOGGLEABLE and "FF_MCP_SERVER" not in runtime_flags._DEFAULT_ON   # 出厂关
    assert callable(mcp_tokens.revoke) and "user_uid" in inspect.getsource(mcp_tokens)   # 令牌按人·可作废
    assert "令牌主人" in inspect.getsource(mcp_tokens.authenticate)                      # 权限 = 令牌主人
    assert "_user_stepup" in inspect.getsource(mcp_server.my_mcp_token_create)          # 建令牌要再验身份


def _lock_mcp_provider() -> None:
    txt = eg.PROTECTIONS["mcp_provider"]
    assert "服务商" in txt and "不是 Lucia" in txt                                      # 如实说：经第三方工具发出由其服务商处理
    d = next(x for x in eg.DESTS if x["key"] == "mcp")
    assert "mcp_provider" in d["protections"] and d["deidentified"] is False


def _lock_storefront_public() -> None:
    from poc_pharma.shared import agent_storefront as sf
    from poc_pharma.shared import runtime_flags
    assert sf.FLAG == "FF_AGENT_STOREFRONT" and sf.FLAG not in runtime_flags._DEFAULT_ON   # 出厂关
    assert sf.DEFAULT_CFG["products"] == []                                              # 老板选了才公开
    cat = inspect.getsource(sf.catalog)
    assert 'it["price"] = None' in cat and "if restricted:" in cat                       # 受管制品类永不报价
    assert {"anon_rpm", "key_rpm"} <= set(sf.limits())                                   # 按来源限速

def _lock_dunning_confirm() -> None:
    from poc_pharma.shared import insights_dunning as dn
    send = inspect.getsource(dn.send)
    assert "if not auto and not check_token(token, did, uid, t, subj, body):" in send      # 人工发：确认卡令牌对不上不发
    assert send.index("check_token") < send.index("outbound_ok") < send.index("outbound_approval.gate(") < send.index("email_box.send")
    assert 'raise DunningError(MSG["rx"], 409)' in send                                    # 受管制名 + 数字：不发


def _lock_dunning_auto() -> None:
    from poc_pharma.channels import email_api
    from poc_pharma.shared import insights_dunning as dn
    from poc_pharma.shared import runtime_flags
    rn = inspect.getsource(email_api.runnable)
    assert "(not _multi())" in rn and "email_box.configured()" in rn                      # 接了自己的邮箱才有（多企业托管不算）
    auto = inspect.getsource(dn.auto_round)
    assert "if not auto_on(eid) or not channel_ready():" in auto
    assert auto.index("_auto_candidates(") < auto.index("_first_notice_gate(") < auto.index("send(eid, user, did")
    cands = inspect.getsource(dn._auto_candidates)
    assert "_contact(eid, key)" in cands and "timedelta(days=14)" in cands                # 只发给记过邮箱的·14 天内不重复
    rc = inspect.getsource(dn.remember_contact)
    assert "field_crypto.encryption_on()" in rc and "field_crypto.encrypt(to)" in rc       # 邮箱加密保存
    assert 'insights._daily_ok(eid, "dunning_auto", cap)' in auto                          # 每天有上限
    assert "amount_hold_reason(eid" in inspect.getsource(dn.send) and dn.amount_hold_reason(1, {"total": "99999999"})
    assert dn.first_wait_hours() >= 24 and "notify_bosses" in inspect.getsource(dn._first_notice_gate)
    assert "FF_DUNNING_AUTO_SEND" in runtime_flags.TOGGLEABLE                              # 老板可以随时关


def _lock_token_local(monkeypatch: pytest.MonkeyPatch) -> None:
    """原来是「从未离开本服务器：各平台授权令牌」的锁——只验得到「没钥匙拒存」，验不到「没离开」（续期要经服务方中转）。那一条
    已从「从未离开」里拿掉，这把锁改挂在「平时只加密存本机」这句上。"""
    from poc_pharma.channels import creds
    monkeypatch.setattr(creds, "encryption_ready", lambda: False)
    with pytest.raises(creds.NotEncryptedError):
        asyncio.run(creds.save(1, next(iter(creds.CHANNEL_ENV)), {}, {"token": "t"}))


def _call(fn: Any, mp: pytest.MonkeyPatch) -> None:
    if inspect.signature(fn).parameters:
        fn(mp)
    else:
        fn()


# ── 从未离开本服务器：每条有锁 ────────────────────────────────────────────────
def _nl_confidential() -> None:
    src = (ROOT / "poc_pharma" / "shared" / "knowledge_base.py").read_text(encoding="utf-8")
    assert src.count("sensitivity <> 'confidential'") >= 3        # 检索三处都把机密排除
    _lock_confidential_never()


def _nl_id_card() -> None:
    from poc_pharma.shared import webauth
    assert webauth.mask_id_card("11010519491231002X") == "110105********002X"
    src = (ROOT / "poc_pharma" / "shared" / "webauth.py").read_text(encoding="utf-8")
    assert "id_card_masked,id_card_hash" in src and ",id_card," not in src   # 只存打码与校验值


def _nl_password() -> None:
    from poc_pharma.shared import webauth
    h = webauth.hash_password("Pw-secret-1234")
    assert h.startswith("scrypt$") and "Pw-secret-1234" not in h and webauth.verify_password("Pw-secret-1234", h)


def _nl_totp(monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto, second_factor
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    try:
        blob = second_factor._encrypt("JBSWY3DPEHPK3PXP")
        assert blob.startswith("enc:") and "JBSWY3DPEHPK3PXP" not in blob
    finally:
        monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
        field_crypto._reset_for_test()


def _nl_rx_price() -> None:
    _lock_rx_out()


assert _nl_rx_price   # 锁本身留着：rx_out 保护那一条照样用它
