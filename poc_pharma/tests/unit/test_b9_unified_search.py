# ruff: noqa: N802
"""（一句话搜所有东西）+ （知识库音视频时间索引：讲话分段 + 画面文字按时间）。

本机检索、按人过滤（机密只老板·素材库员工只看自己的·对话只搜本人的）、某一路读不到如实报 partial、片段过价格红线文本侧出口；
时间索引：只音视频、开关 / 托管 / 失败一律不建（绝不影响入库）、画面文字连续相同合并成一段、入库成功才落表、删资料连带删、
三保险 DDL 同一份。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import media_time_index as mti
from poc_pharma.shared import unified_search as us

ROOT = Path(__file__).resolve().parents[3]
RX = "管制品A"


@pytest.fixture
def rx_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _names() -> set[str]:
        return {RX}
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)


# ═══════════════ 时间索引：纯函数 ═══════════════
def test_画面文字_连续相同合并_断开另起_空帧跳过() -> None:
    samples = [(0.0, "第一页 产品介绍"), (10.0, "第一页  产品介绍"), (20.0, "第一页 产品介绍!"), (30.0, ""),
               (40.0, "第二页 报价流程"), (50.0, "第二页 报价流程"), (80.0, "第二页 报价流程")]
    segs = mti.merge_screen(samples, 10.0)
    assert [(s["s"], s["e"]) for s in segs] == [(0.0, 30.0), (40.0, 60.0), (80.0, 90.0)], segs
    assert segs[0]["t"].startswith("第一页") and "_k" not in segs[0]


def test_段命中_全部词都在_带起止秒() -> None:
    segs = [{"s": 0, "e": 15, "t": "今天讲退货政策"}, {"s": 15, "e": 30, "t": "报价单 有效期 三十天"}]
    hits = mti.seg_hits(segs, "报价 有效期", "speech")
    assert hits == [{"kind": "speech", "s": 15.0, "e": 30.0, "text": "报价单 有效期 三十天"}]
    assert mti.seg_hits(segs, "不存在", "speech") == []


def test_只认音视频后缀() -> None:
    assert mti.kind_of("培训.MP4") == "video" and mti.kind_of("会议.m4a") == "audio" and mti.kind_of("a.pdf") == ""
    assert us.kind_of("图纸.png") == "image" and us.kind_of("会议.mp3") == "audio" and us.kind_of("说明.docx") == "doc"


# ═══════════════ 时间索引：建 ═══════════════
@pytest.fixture
def media_fakes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    from poc_pharma.shared import hosting, media_understand, ocr, video_ingest
    f = tmp_path / "培训.mp4"
    f.write_bytes(b"x")
    state: dict[str, Any] = {"path": str(f), "speech_calls": 0, "frames": []}

    async def _speech(path: Any, *, purpose: str, **k: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        state["speech_calls"] += 1
        return {"ok": True}, [{"s": 0, "e": 15, "t": "欢迎参加培训"}, {"s": 15, "e": 30, "t": "报价单有效期三十天"}]

    async def _grab(path: Any, t: float, probe: dict[str, Any], side: int = 896) -> bytes:
        state["frames"].append(t)
        return b"\xff\xd8" + str(int(t)).encode()

    def _ocr(raw: bytes) -> str:
        t = int(raw[2:].decode())
        return f"{RX} 单价 128 元" if t < 20 else "第二页 报价流程"
    monkeypatch.setattr(media_understand, "speech", _speech)
    monkeypatch.setattr(media_understand, "grab_frame", _grab)
    monkeypatch.setattr(ocr, "ocr_image_bytes", _ocr)
    monkeypatch.setattr(video_ingest, "_probe_duration", lambda p: 40.0)
    monkeypatch.setattr(hosting, "is_hosted", lambda: False)
    monkeypatch.setattr(mti, "flag_on", lambda eid=None: True)
    return state


def test_建索引_讲话分段与画面文字_价格红线抹价(media_fakes: dict[str, Any], rx_names: None) -> None:
    idx = asyncio.run(mti.capture("培训.mp4", media_fakes["path"]))
    assert idx is not None and idx["kind"] == "video" and idx["duration_s"] == 40.0
    assert [s["t"] for s in idx["speech"]] == ["欢迎参加培训", "报价单有效期三十天"]
    assert media_fakes["frames"] == [0.0, 10.0, 20.0, 30.0, 40.0]
    scr = idx["screen"]
    assert len(scr) == 2 and (scr[0]["s"], scr[0]["e"]) == (0.0, 20.0)
    assert RX in scr[0]["t"] and "128" not in scr[0]["t"], "受管制品名 + 价格同现 → 抹价（价格红线文本侧）"


def test_建索引_不是音视频_开关关_托管_都不建(media_fakes: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import hosting
    assert asyncio.run(mti.capture("说明.pdf", media_fakes["path"])) is None
    monkeypatch.setattr(mti, "flag_on", lambda eid=None: False)
    assert asyncio.run(mti.capture("培训.mp4", media_fakes["path"])) is None
    monkeypatch.setattr(mti, "flag_on", lambda eid=None: True)
    monkeypatch.setattr(hosting, "is_hosted", lambda: True)
    assert asyncio.run(mti.capture("培训.mp4", media_fakes["path"])) is None, "托管上出厂不建（吃我方算力·计费待定）"
    monkeypatch.setenv("KB_MEDIA_INDEX_HOSTED", "1")
    assert asyncio.run(mti.capture("培训.mp4", media_fakes["path"])) is not None
    assert media_fakes["speech_calls"] == 1


def test_建索引_讲话可关_失败不抛(media_fakes: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import media_understand
    monkeypatch.setenv("KB_MEDIA_INDEX_SPEECH", "0")
    idx = asyncio.run(mti.capture("培训.mp4", media_fakes["path"]))
    assert idx is not None and idx["speech"] == [] and media_fakes["speech_calls"] == 0

    async def _boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("x")
    monkeypatch.setattr(media_understand, "grab_frame", _boom)
    assert asyncio.run(mti.capture("培训.mp4", media_fakes["path"])) is None, "两样都没建出来 → None"


def test_入库那一趟接线_成功才落表_删资料连带删() -> None:
    """修复R2· 起：建索引挪出知识库转写的串行队列——入库落表、回执写完后交给 spawn_later 单独补建（文件由它删）。"""
    km = (ROOT / "poc_pharma/shared/kb_media.py").read_text(encoding="utf-8")
    assert "media_time_index.capture(" not in km, "串行队列里不再建索引"
    i_want = km.index("keep_for_index = media_time_index.wants(name, eid)")
    assert km.index("if not keep_file and not keep_for_index:", i_want) > i_want, "要建索引时暂存文件先留着"
    i_ok = km.index('await record_result(scope, name, True,')
    assert i_ok < km.index("handed = media_time_index.spawn_later(scope, name, path, eid=eid)"), "入库成功之后才交出去补建"
    assert "if not keep_file and not handed:" in km, "交出去的文件兜底处不再删（补建任务用完再删）"
    i_meter = km.index("with kb_vision.meter() as used_n:")
    seg = km[i_meter:i_want]
    assert "\n                if text:" in seg, "建索引不在计量块里（托管上不把第二遍转写算进资料识别）"
    kb = (ROOT / "poc_pharma/shared/knowledge_base.py").read_text(encoding="utf-8")
    assert "await media_time_index.forget(chat_id, source_name)" in kb and "await media_time_index.forget(chat_id)" in kb


def test_三保险_迁移_schema_代码同一份() -> None:
    from poc_pharma.shared import ddl_guard
    from poc_pharma.tests.unit.test_release_1373_supply_upgrade import _facts
    mig = (ROOT / "poc_pharma/db/migrations/0044_kb_media_index.sql").read_text(encoding="utf-8")
    want = set().union(*(_facts(s) for s in ddl_guard.split_statements(mig)))
    got = set().union(*(_facts(s) for s in mti._DDL))
    assert want == got
    sch = set().union(*(_facts(s) for s in ddl_guard.split_statements(
        (ROOT / "poc_pharma/db/schema.sql").read_text(encoding="utf-8"))))
    assert want <= sch
    for w in ("Boss", "价格红线", "Lucia"):
        assert w not in mig


class _Conn:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows, self.sql = rows, []

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        self.sql.append((sql, a))
        if "FROM unnest(" in sql:   # 时间索引查密级另起一句（同名原篇 + 各卷）——按行里的 sens 当同名原篇的密级
            return [{"base": r["source_name"], "source_name": r["source_name"], "sensitivity": r.get("sens")}
                    for r in self.rows]
        return self.rows

    async def execute(self, sql: str, *a: Any) -> str:
        self.sql.append((sql, a))
        return "OK"


def _db(monkeypatch: pytest.MonkeyPatch, conn: _Conn) -> None:
    from contextlib import asynccontextmanager

    from poc_pharma.db import db_client

    @asynccontextmanager
    async def _gc() -> Any:
        yield conn
    monkeypatch.setattr(db_client, "get_connection", _gc)
    mti._READY["ok"] = True


def test_时间索引检索_机密只给能看机密的人(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [{"source_name": "培训.mp4", "kind": "video", "speech": json.dumps([{"s": 15, "e": 30, "t": "报价单"}]),
             "screen": [], "sens": "internal"},
            {"source_name": "董事会.mp4", "kind": "video", "speech": [{"s": 60, "e": 75, "t": "报价底线"}], "screen": [],
             "sens": "confidential"}]
    _db(monkeypatch, _Conn(rows))
    got = asyncio.run(mti.search("internal", "报价"))
    assert [r["source"] for r in got] == ["培训.mp4"] and got[0]["hits"][0]["s"] == 15.0
    got = asyncio.run(mti.search("internal", "报价", include_confidential=True))
    assert [r["source"] for r in got] == ["培训.mp4", "董事会.mp4"] and got[1]["confidential"] is True


# ═══════════════ 一句话搜所有东西 ═══════════════
BOSS = {"user_id": 7, "enterprise_id": 1, "role": "boss", "account": "u7"}
STAFF = {"user_id": 9, "enterprise_id": 1, "role": "sales", "account": "u9"}


@pytest.fixture
def legs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"conf_called_for": [], "owners": None, "time_conf": None}

    async def _scope(user: dict[str, Any]) -> str:
        return "internal"

    async def _kb_search(scope: str, q: str, top_k: int = 5) -> list[dict[str, Any]]:
        return [{"source_name": "价目说明.pdf", "text": f"{RX} 单价 128 元；报价单有效期 30 天", "score": 0.9},
                {"source_name": "门店照片.jpg", "text": "门头照片里写着 报价热线", "score": 0.7}]

    async def _conf(user: dict[str, Any], q: str) -> list[dict[str, Any]]:
        seen["conf_called_for"].append(user["role"])
        if user["role"] != "boss":
            return []
        return [{"group": "doc", "title": "董事会纪要.docx", "snippet": "报价底线", "score": 0.5, "source": "kb",
                 "confidential": True, "ref": {}}]

    async def _mti_search(scope: str, q: str, *, include_confidential: bool = False, limit: int = 20) -> list[dict[str, Any]]:
        seen["time_conf"] = include_confidential
        return [{"source": "培训.mp4", "media_kind": "video", "confidential": False,
                 "hits": [{"kind": "screen", "s": 192.0, "e": 202.0, "text": "报价流程第三步"}]}]

    async def _library(eid: int, *, owners: Any, q: str = "", mode: str = "all", limit: int = 600, **k: Any) -> dict[str, Any]:
        seen["owners"] = owners
        return {"items": [{"draft_id": 3, "media_id": "m1", "label": "展会.mov", "proxy": {"url": "/p/3/m1"},
                           "hits": [{"type": "speech", "t": 33.0, "text": "报价可以再谈"}]},
                          {"draft_id": 4, "media_id": "m2", "label": "空", "hits": []}]}

    async def _past(user: dict[str, Any], cur: str, chat_id: str, q: str, limit: Any) -> dict[str, Any]:
        return {"found": 1, "results": [{"title": "上周报价", "date": "11-08", "excerpts": ["给华东客户出了报价"]}]}
    from poc_pharma.shared import knowledge_base, media_library, past_chats
    monkeypatch.setattr(us, "_kb_scope", _scope)
    monkeypatch.setattr(knowledge_base, "search", _kb_search)
    monkeypatch.setattr(us, "_kb_confidential_leg", _conf)
    monkeypatch.setattr(mti, "search", _mti_search)
    monkeypatch.setattr(media_library, "library", _library)
    monkeypatch.setattr(past_chats, "search", _past)
    us._LEGS = (("kb", us._kb_leg), ("kb_confidential", _conf), ("kb_time", us._time_leg), ("media", us._media_leg),
                ("chat", us._chat_leg))
    yield seen
    us._LEGS = (("kb", us._kb_leg), ("kb_confidential", us._kb_confidential_leg), ("kb_time", us._time_leg),
                ("media", us._media_leg), ("chat", us._chat_leg))


def _group(res: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return next((g["items"] for g in res["groups"] if g["key"] == key), [])


def test_一起搜_分组_带秒数_价格红线抹价(legs: dict[str, Any], rx_names: None) -> None:
    res = asyncio.run(us.search_all(BOSS, "  报价  "))
    assert res["q"] == "报价" and res["partial"] == []
    doc = _group(res, "doc")
    assert any(RX in it["snippet"] and "128" not in it["snippet"] for it in doc), "受管制品名 + 价格同现 → 抹价"
    assert any(it.get("confidential") for it in doc), "老板看得到机密资料"
    assert _group(res, "image")[0]["title"] == "门店照片.jpg"
    v = _group(res, "video")[0]
    assert v["t"] == 192.0 and v["hit_kind"] == "screen" and v["ref"]["t"] == 192.0
    m = _group(res, "media")
    assert len(m) == 1 and m[0]["t"] == 33.0 and m[0]["ref"]["play_url"] == "/p/3/m1"
    assert _group(res, "chat")[0]["title"] == "上周报价"
    assert legs["owners"] is None and legs["time_conf"] is True


def test_员工_素材库只看自己的_机密看不到(legs: dict[str, Any]) -> None:
    res = asyncio.run(us.search_all(STAFF, "报价"))
    assert not any(it.get("confidential") for g in res["groups"] for it in g["items"])
    assert legs["owners"] not in (None, []), "员工只看自己的草稿（归属键）"
    assert legs["time_conf"] is False


def test_某一路读不到_如实报partial_其余照常(legs: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import past_chats

    async def _down(*a: Any, **k: Any) -> dict[str, Any]:
        return {"error": "暂时查不了"}
    monkeypatch.setattr(past_chats, "search", _down)
    res = asyncio.run(us.search_all(BOSS, "报价"))
    assert res["partial"] == ["chat"] and _group(res, "doc")


def test_空查询_不查() -> None:
    assert asyncio.run(us.search_all(BOSS, "  \x00 ")) == {"q": "", "groups": [], "total": 0, "partial": []}
    assert len(us.clean_query("x" * 500)) == us.MAX_Q


def test_真实机密腿_只给老板_只查机密(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn([{"source_name": "纪要.docx", "text": "报价底线 100"}])
    _db(monkeypatch, conn)

    async def _scope(user: dict[str, Any]) -> str:
        return "internal"
    monkeypatch.setattr(us, "_kb_scope", _scope)
    assert asyncio.run(us._kb_confidential_leg(STAFF, "报价")) == [] and conn.sql == []
    got = asyncio.run(us._kb_confidential_leg(BOSS, "报价"))
    assert got and got[0]["confidential"] is True
    sql = conn.sql[-1][0]
    assert "sensitivity='confidential'" in sql and "chat_id=$1" in sql


def test_接口_认登录会话_厂商不行_开关关说清楚(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import unified_search_api as api

    async def _rl(*a: Any, **k: Any) -> None:
        return None

    async def _sa(user: dict[str, Any], q: Any) -> dict[str, Any]:
        return {"q": "x", "groups": [], "total": 0, "partial": []}
    monkeypatch.setattr(api, "_rate_limit", _rl)
    monkeypatch.setattr(us, "search_all", _sa)
    with pytest.raises(HTTPException) as e:
        asyncio.run(api.search_everything("x", {"role": "vendor", "enterprise_id": 1, "user_id": 1}))
    assert e.value.status_code == 403
    monkeypatch.setattr(us, "flag_on", lambda eid: False)
    with pytest.raises(HTTPException) as e:
        asyncio.run(api.search_everything("x", BOSS))
    assert "功能开关" in str(e.value.detail)
    monkeypatch.setattr(us, "flag_on", lambda eid: True)
    assert asyncio.run(api.search_everything("x", BOSS))["total"] == 0
    main = (ROOT / "poc_pharma/main.py").read_text(encoding="utf-8")
    assert "app.router.routes.extend(unified_search_router.routes)" in main


def test_本功能不调任何云端模型() -> None:
    src = (ROOT / "poc_pharma/shared/unified_search.py").read_text(encoding="utf-8")
    src += (ROOT / "poc_pharma/shared/media_time_index.py").read_text(encoding="utf-8")
    for bad in ("messages.create", "llm_client", "anthropic", "kb_vision.look", "judge."):
        assert bad not in src, bad


def test_界面_侧栏有全局搜索_两语齐() -> None:
    app = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    assert '"全局搜索"' in app and "<UnifiedSearch demo={demo}" in app
    from poc_pharma.shared import runtime_flags
    assert "FF_UNIFIED_SEARCH" in runtime_flags._DEFAULT_ON and "FF_KB_MEDIA_INDEX" in runtime_flags._DEFAULT_ON
