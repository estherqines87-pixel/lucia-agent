# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；env 夹具从 test_kb_contextual_1112 导入后按参数名注入
"""知识库与段落背景修复锁。

① 知识库页选「机密」上传的音视频：密级一路带到入库（上传 → spawn → 转写入库 → 重排），入库是机密、段落背景不选中；修复
   前入库的音视频默认不写背景；只读排查脚本只列不改。
② 新上传等 10 分钟。
③ 超长资料分卷：分卷前全文判一次机密红线词、所有卷统一；改密级改一卷整个系列一起改；段落背景按整个系列判机密。
④ 中央网关：段落背景请求（用途头 + 请求形状同时对上）对话快照只存占位。
⑤ 合规文档补段落背景与中央内部快照池两句（三语）。
⑥ 关掉再打开 / 复用背景重算与改回原样按每天本机重算段数封顶 + 每轮时间预算。
⑦ 红线名单读失败按有机密词处理（不改 confidential_terms 语义）；scope_eid 精确匹配；托管企业送出次数进数据去向；写好一
   批落一批、重启后接着写不重扣。
全部替身：不连库、不连缓存库、不调任何付费接口。
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import kb_contextual as kc
from poc_pharma.shared import kb_media, runtime_flags, tenant
from poc_pharma.shared import knowledge_base as kb
from poc_pharma.tests.unit.test_kb_contextual_1112 import (  # noqa: F401 - env 是夹具，按名注入
    DOC,
    NOW,
    FakeRedis,
    FakeWriter,
    env,
)

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


def _sent(w: FakeWriter) -> str:
    return "\n".join(r.document + "\n".join(t for _, t in r.segments) for r in w.calls)


# ════════════════════════ ① 机密音视频 ════════════════════════
@pytest.fixture()
def media_quiet(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool, str]]:
    """转写替身 + 不碰缓存库的排队标记 + 回执收集。"""
    receipts: list[tuple[str, bool, str]] = []

    async def _m2t(name: str, path: str, **_k: Any) -> tuple[str, list[str]]:
        return "【音视频转写资料】会议\n== 语音内容 ==\n" + "秘密转写内容：下季度的并购计划与谈判底线。\n" * 30, []

    async def _noop(*_a: Any, **_k: Any) -> None:
        return None

    async def _rr(scope: str, name: str, ok: bool, note: str, chunks: int = 0) -> None:
        receipts.append((name, ok, note))
    monkeypatch.setattr(kb_media, "media_to_text_path", _m2t)
    monkeypatch.setattr(kb_media, "_mark_pending", _noop)
    monkeypatch.setattr(kb_media, "_mark_started", _noop)
    monkeypatch.setattr(kb_media, "_unmark_pending", _noop)
    monkeypatch.setattr(kb_media, "record_result", _rr)
    return receipts


async def test_机密音视频_入库是机密_检索不到_段落背景不选中(env: Any, media_quiet: Any) -> None:
    r = await kb_media.transcribe_and_ingest("internal", "并购会议.mp4", b"VIDEO", sensitivity="confidential")
    assert r["ok"] is True
    src = env.db.src("internal", "并购会议.mp4")
    assert src is not None and src["kind"] == "media" and src["sensitivity"] == "confidential"
    assert {c["sensitivity"] for c in env.db.doc_chunks("internal", "并购会议.mp4")} == {"confidential"}
    assert not await kb.search("internal", "并购计划", top_k=5)              # AI 检索不到
    for s in env.db.sources:
        s["created_at"] = NOW() - timedelta(days=1)
    await kc.tick()
    assert env.w.calls == [] and "秘密转写内容" not in _sent(env.w)          # 一个字不送云端
    assert ("internal", "并购会议.mp4") not in env.db.ctx                    # 挑资料那一步就排除了


async def test_选内部的音视频_照旧按内部入库_重排标记逐字节不变(env: Any, media_quiet: Any,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    specs: list[Any] = []

    async def _mark(scope: str, name: str, path: str, **k: Any) -> None:
        specs.append(k.get("spec"))
    monkeypatch.setattr(kb_media, "_mark_pending", _mark)
    await kb_media.transcribe_and_ingest("internal", "例会.mp3", b"A",
                                         requeue_spec={"fr": {"eid": 1, "conf": False}})
    assert env.db.src("internal", "例会.mp3")["sensitivity"] == "internal"
    assert specs == [{"fr": {"eid": 1, "conf": False}}]
    await kb_media.transcribe_and_ingest("internal", "机密会.mp3", b"A", sensitivity="confidential")
    assert specs[-1] == {"sens": "confidential"}                             # 被重启打断后重排要用


async def test_spawn_把密级带到后台任务(monkeypatch: pytest.MonkeyPatch) -> None:
    got: list[dict[str, Any]] = []

    async def _fake(scope: str, name: str, raw: Any = None, **kw: Any) -> dict[str, Any]:
        got.append(kw)
        return {"ok": True}

    async def _sweep() -> int:
        return 0
    monkeypatch.setattr(kb_media, "transcribe_and_ingest", _fake)
    monkeypatch.setattr(kb_media, "sweep_orphans", _sweep)
    kb_media.spawn("internal", "a.mp4", path="/tmp/x", sensitivity="confidential")
    await asyncio.gather(*list(kb_media._TASKS), return_exceptions=True)
    assert got and got[0]["sensitivity"] == "confidential"


def test_上传端点_音视频分支带上所选密级() -> None:
    from poc_pharma import dashboard_api as d
    src = inspect.getsource(d.kb_upload)
    seg = src[src.index("kb_media.spawn("):]
    seg = seg[:seg.index(")\n") + 1]
    assert "sensitivity=_sens" in seg
    tsrc = inspect.getsource(kb_media.transcribe_and_ingest)
    assert "sensitivity=sensitivity" in tsrc and "ingest_document_whole" in tsrc


@pytest.mark.parametrize("spec,want", [
    ({"sens": "confidential"}, "confidential"),
    ({"sens": "public"}, "public"),
    ({"fr": {"eid": 3, "conf": True}}, "confidential"),     # 修复前写的老标记：画面识别那份「机密」也算数
    ({"fr": {"eid": 3, "conf": False}}, "internal"),
    (None, "internal"),
    ({"sens": "乱写"}, "internal"),
])
def test_重排标记里的密级(spec: Any, want: str) -> None:
    assert kb_media.spec_sensitivity(spec) == want


async def test_被重启打断的机密音视频_重排照样按机密入库(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(kb_media, "_spill_dir", lambda: str(tmp_path))
    f = tmp_path / "kbm_up_机密会.mp4"
    f.write_bytes(b"VIDEO")
    got: list[dict[str, Any]] = []

    async def _fake(scope: str, name: str, raw: Any = None, **kw: Any) -> dict[str, Any]:
        got.append(kw)
        return {"ok": True}
    monkeypatch.setattr(kb_media, "transcribe_and_ingest", _fake)

    class _R:
        async def set(self, *_a: Any, **_k: Any) -> bool:
            return True
    meta = {"boot": "old", "ts": 1, "path": str(f), "spec": {"sens": "confidential"}}
    assert await kb_media._requeue_orphan(_R(), "internal|机密会.mp4", "internal", "机密会.mp4", meta)
    await asyncio.sleep(0)
    assert got and got[0]["sensitivity"] == "confidential"


async def test_修复前入库的音视频_默认不写背景_修好之后入库的照常写(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    env.db.add_doc("internal", "旧录音.mp3", "旧录音转写 " + DOC, kind="media", age=timedelta(days=5))
    env.r.kv[kc._MEDIA_SINCE_KEY] = str(int((NOW() - timedelta(days=1)).timestamp()))   # 一天前升级到修好的这版
    env.db.add_doc("internal", "新录音.mp3", "新录音转写 " + DOC, kind="media", age=timedelta(hours=2))
    st = await kc.tick()
    assert st.get("legacy_media") == 1 and st.get("applied") == 1
    sent = _sent(env.w)
    assert "新录音转写" in sent and "旧录音转写" not in sent
    assert env.db.ctx[("internal", "旧录音.mp3")]["reason"] == "legacy_media"
    assert env.db.ctx[("internal", "旧录音.mp3")]["next_try_at"] > NOW() + timedelta(days=20)
    # 人工核过密级后显式放开
    monkeypatch.setenv("KB_CTX_LEGACY_MEDIA", "1")
    env.db.ctx[("internal", "旧录音.mp3")]["next_try_at"] = None
    st = await kc.tick()
    assert st.get("applied") == 1 and "旧录音转写" in _sent(env.w)


async def test_第一次跑时记下修好的时刻_之前入库的音视频一律当旧的(env: Any) -> None:
    env.db.add_doc("internal", "录音.mp3", "录音转写 " + DOC, kind="media", age=timedelta(minutes=30))
    st = await kc.tick()
    assert st.get("legacy_media") == 1 and env.w.calls == []
    assert kc._MEDIA_SINCE_KEY in env.r.kv


# ── 只读排查脚本 ──
class _AuditConn:
    """只认排查脚本那几句 SELECT；记下所有发出去的 SQL（断言没有任何写）。"""

    def __init__(self) -> None:
        self.sql: list[str] = []
        t0 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
        self.t0 = t0
        self.sources = [
            # 同批文档是机密 → 很可能选了机密
            {"source_id": 1, "chat_id": "internal", "source_name": "董事会.mp4", "sensitivity": "internal",
             "created_at": t0 + timedelta(hours=1), "chunk_count": 9, "uploaded_by": "ou_x", "kind": "media"},
            {"source_id": 2, "chat_id": "internal", "source_name": "董事会纪要.docx", "sensitivity": "confidential",
             "created_at": t0 + timedelta(minutes=3), "chunk_count": 2, "uploaded_by": "", "kind": "file"},
            # 分卷的长录音、没有任何佐证
            {"source_id": 3, "chat_id": "internal", "source_name": "培训.mp3(第1部分/共2)", "sensitivity": "internal",
             "created_at": t0 + timedelta(days=1), "chunk_count": 300, "uploaded_by": "ou_y", "kind": "media"},
            {"source_id": 4, "chat_id": "internal", "source_name": "培训.mp3(第2部分/共2)", "sensitivity": "internal",
             "created_at": t0 + timedelta(days=1), "chunk_count": 100, "uploaded_by": "ou_y", "kind": "media"},
            # 已经是机密：不列
            {"source_id": 5, "chat_id": "internal", "source_name": "已处理.mp4", "sensitivity": "confidential",
             "created_at": t0, "chunk_count": 1, "uploaded_by": "ou_x", "kind": "media"},
        ]
        self.uploads = [
            {"scope": "internal", "name": "董事会.mp4", "created_at": t0, "uploaded_by": "boss"},
            {"scope": "internal", "name": "董事会纪要.docx", "created_at": t0 + timedelta(minutes=4), "uploaded_by": "boss"},
            {"scope": "internal", "name": "培训.mp3", "created_at": t0 + timedelta(hours=20), "uploaded_by": "boss"},
        ]

    async def fetchval(self, sql: str, *a: Any) -> Any:
        self.sql.append(sql)
        return True

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        rows = await self.fetch(sql, *a)
        return rows[0] if rows else None

    async def fetch(self, sql: str, *a: Any) -> Any:
        from poc_pharma.scripts import kb_media_sensitivity_audit as au
        self.sql.append(sql)
        if sql == au._SQL_MEDIA:
            return [s for s in self.sources if s["kind"] == "media"]
        if sql == au._SQL_UPLOAD_ROW:
            return [u for u in self.uploads if u["scope"] == a[0] and u["name"] == a[1]][:1]
        if sql == au._SQL_BATCH:
            scope, by, name, lo, hi = a
            return [u for u in self.uploads if u["scope"] == scope and u["uploaded_by"] == by
                    and u["name"] != name and lo <= u["created_at"] <= hi]
        if sql == au._SQL_SENS:
            chat, names, _pats = a
            return [s for s in self.sources if s["chat_id"] == chat and s["source_name"] in names]
        return []


async def test_排查脚本_同批文档机密_判很可能_已机密不列_一条写语句都没有() -> None:
    from poc_pharma.scripts import kb_media_sensitivity_audit as au
    conn = _AuditConn()
    items = await au.collect(conn, [])
    by = {it["name"]: it for it in items}
    assert set(by) == {"董事会.mp4", "培训.mp3"}
    assert by["董事会.mp4"]["verdict"] == "很可能选了机密" and by["董事会.mp4"]["same_batch_confidential_docs"] == 1
    assert by["培训.mp3"]["verdict"] == "没有佐证（需人工确认）" and len(by["培训.mp3"]["parts"]) == 2
    assert items[0]["name"] == "董事会.mp4"                                  # 最可疑的排最前
    assert all(s.lstrip().upper().startswith("SELECT") for s in conn.sql)    # 只读
    # 访问日志佐证（docker logs --timestamps 格式）
    log = [f"{(conn.t0 + timedelta(hours=20, minutes=5)).strftime('%Y-%m-%dT%H:%M:%S')}.123456789Z INFO: "
           '172.18.0.1:1 - "POST /api/dashboard/kb/upload?scope=&sensitivity=confidential HTTP/1.1" 200 OK',
           "2026-11-01T09:00:00Z INFO: \"POST /api/dashboard/kb/upload?sensitivity=internal HTTP/1.1\" 200"]
    times = au.parse_access_log(log)
    assert len(times) == 1
    items = await au.collect(_AuditConn(), times)
    assert {it["name"]: it for it in items}["培训.mp3"]["verdict"] == "很可能选了机密"


def test_排查脚本_源码里没有写库语句_走只读事务() -> None:
    src = (ROOT / "poc_pharma" / "scripts" / "kb_media_sensitivity_audit.py").read_text(encoding="utf-8")
    code = re.sub(r'"""[\s\S]*?"""', "", src)
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|ALTER|DROP|TRUNCATE|CREATE)\b", code)
    assert "conn.transaction(readonly=True)" in src
    assert not re.search(r"Boss|Day\s?\d{2,3}|续[⁰¹²³⁴⁵⁶⁷⁸⁹]+", code)           # 出厂明文闸⑥同口径


# ════════════════════════ ② 每批复查 / 等待期 ════════════════════════
def _multi_batch(env: Any, monkeypatch: pytest.MonkeyPatch, name: str = "合同.docx") -> list[list[float]]:
    monkeypatch.setenv("KB_CTX_BATCH", "2")
    env.db.add_doc("internal", name, DOC)
    assert len(env.db.doc_chunks("internal", name)) >= 6
    return [list(c["embedding"]) for c in env.db.doc_chunks("internal", name)]


async def test_分批中途转机密_立刻停_不写向量_已写的背景删掉(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    base = _multi_batch(env, monkeypatch)
    real = env.w.write

    async def _w(req: Any) -> Any:
        out = await real(req)
        env.db.src("internal", "合同.docx")["sensitivity"] = "confidential"   # 写完，老板把它标了机密
        return out
    monkeypatch.setattr(env.w, "write", _w)
    st = await kc.tick()
    assert st.get("stopped_confidential") == 1 and len(env.w.calls) == 1        # 没有发出去
    assert [c["embedding"] for c in env.db.doc_chunks("internal", "合同.docx")] == base
    row = env.db.ctx[("internal", "合同.docx")]
    assert row["notes"] == "" and row["applied"] is False and row["reason"] == "confidential"


async def test_分批中途关开关_立刻停_背景留着_向量不动(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    base = _multi_batch(env, monkeypatch)
    real = env.w.write

    async def _w(req: Any) -> Any:
        out = await real(req)
        monkeypatch.setenv("FF_KB_CONTEXT", "0")
        return out
    monkeypatch.setattr(env.w, "write", _w)
    st = await kc.tick()
    assert st.get("stopped_off") == 1 and len(env.w.calls) == 1
    assert [c["embedding"] for c in env.db.doc_chunks("internal", "合同.docx")] == base
    row = env.db.ctx[("internal", "合同.docx")]
    assert row["reason"] == "off" and json.loads(row["notes"])[:2] != [None, None]   # 写好的背景留着（再开免费复用）


async def test_分批中途命中新机密红线词_立刻停(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import redline_levels
    base = _multi_batch(env, monkeypatch)
    real = env.w.write

    async def _terms() -> set[str]:
        return {"华康商贸"}

    async def _w(req: Any) -> Any:
        out = await real(req)
        monkeypatch.setattr(redline_levels, "confidential_terms", _terms)   # 老板刚把客户名设成机密红线词
        return out
    monkeypatch.setattr(env.w, "write", _w)
    st = await kc.tick()
    assert st.get("stopped_confidential") == 1 and len(env.w.calls) == 1
    assert env.db.ctx[("internal", "合同.docx")]["reason"] == "confidential_term"
    assert [c["embedding"] for c in env.db.doc_chunks("internal", "合同.docx")] == base


async def test_分批中途资料被重传_这一版不改向量(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _multi_batch(env, monkeypatch)
    real = env.w.write

    async def _w(req: Any) -> Any:
        out = await real(req)
        env.db.src("internal", "合同.docx")["source_id"] = 999                # 资料换了版本
        return out
    monkeypatch.setattr(env.w, "write", _w)
    st = await kc.tick()
    assert st.get("changed") == 1 and len(env.w.calls) == 1
    assert not any(sql in (kc._SQL_SET_EMB, kc._SQL_SET_EMB_PG) for sql in env.db.log)


async def test_新上传默认等10分钟再处理_可用env调(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KB_CTX_DELAY_SEC", raising=False)
    env.db.add_doc("internal", "刚传.docx", DOC, age=timedelta(minutes=5))
    await kc.tick()
    assert env.w.calls == []                                                 # 5 分钟前传的：还在等
    env.db.src("internal", "刚传.docx")["created_at"] = NOW() - timedelta(minutes=11)
    assert (await kc.tick()).get("applied") == 1
    monkeypatch.setenv("KB_CTX_DELAY_SEC", "60")
    env.db.add_doc("internal", "又传.docx", DOC + "\n补充", age=timedelta(minutes=2))
    assert (await kc.tick()).get("applied") == 1


# ════════════════════════ ③ 超长资料分卷 ════════════════════════
def test_分卷卷名识别() -> None:
    assert kb.series_base("报告.pdf(第2部分/共5)") == "报告.pdf"
    assert kb.series_base("报告.pdf(第3-2部分)") == "报告.pdf"
    assert kb.series_base("报告.pdf") is None
    assert kb.series_base("报告(第一部分说明).docx") is None
    assert kb.series_base("手册(第1部分/共2).pdf") is None                  # 用户自己起的名字（后面还有扩展名）不算


async def test_超长资料_分卷前全文判一次机密红线词_所有卷统一机密(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import redline_levels

    async def _terms() -> set[str]:
        return {"内部底价表"}
    monkeypatch.setattr(redline_levels, "confidential_terms", _terms)
    monkeypatch.setattr(kb, "MAX_CHUNKS_PER_DOC", 14)
    body = "\n".join(f"第{i}条 甲方与乙方约定付款与交货细节，按合同执行，逐条核对。" * 6 for i in range(160))
    body += "\n附：内部底价表见财务部。"                                      # 只在最后一卷出现
    r = await kb.ingest_document_whole("internal", "长合同.docx", body)
    assert len(r["parts"]) >= 3 and r["sensitivity"] == "confidential"
    vols = [s for s in env.db.sources if kb.series_base(s["source_name"]) == "长合同.docx"]
    assert len(vols) == len(r["parts"]) and {s["sensitivity"] for s in vols} == {"confidential"}
    assert {c["sensitivity"] for c in env.db.chunks} == {"confidential"}
    # 没有机密词的超长资料：照常按所选密级分卷
    monkeypatch.setattr(redline_levels, "confidential_terms", lambda: _empty())
    r2 = await kb.ingest_document_whole("internal", "长手册.docx", body.replace("内部底价表", "价目说明"))
    assert r2["sensitivity"] == "internal"
    assert {s["sensitivity"] for s in env.db.sources if kb.series_base(s["source_name"]) == "长手册.docx"} == {"internal"}


async def _empty() -> set[str]:
    return set()


async def test_改密级_改一卷整个系列一起改_别的资料不动(env: Any) -> None:
    for i in (1, 2, 3):
        env.db.add_doc("internal", f"年报.pdf(第{i}部分/共3)", f"第{i}卷 " + DOC)
    env.db.add_doc("internal", "年报.pdf 摘要.txt", "摘要 " + DOC)
    env.db.add_doc("internal", "别的(第1部分/共2)", "别的 " + DOC)
    env.db.add_doc("other", "年报.pdf(第1部分/共3)", "别的库 " + DOC)
    out = await kb.set_sensitivity("internal", "年报.pdf(第2部分/共3)", "confidential")
    assert sorted(out["series"]) == [f"年报.pdf(第{i}部分/共3)" for i in (1, 2, 3)]
    sens = {(s["chat_id"], s["source_name"]): s["sensitivity"] for s in env.db.sources}
    assert all(sens[("internal", f"年报.pdf(第{i}部分/共3)")] == "confidential" for i in (1, 2, 3))
    assert sens[("internal", "年报.pdf 摘要.txt")] == "internal"
    assert sens[("internal", "别的(第1部分/共2)")] == "internal"
    assert sens[("other", "年报.pdf(第1部分/共3)")] == "internal"             # 别的库一行不碰
    one = await kb.set_sensitivity("internal", "年报.pdf 摘要.txt", "confidential")
    assert "series" not in one and env.db.src("internal", "别的(第1部分/共2)")["sensitivity"] == "internal"


async def test_段落背景_同系列有一卷机密_其余卷也不送(env: Any) -> None:
    env.db.add_doc("internal", "长资料.docx(第1部分/共2)", "卷一秘密 " + DOC)
    env.db.add_doc("internal", "长资料.docx(第2部分/共2)", "卷二秘密 " + DOC, sens="confidential")
    env.db.add_doc("internal", "普通.docx", "普通资料 " + DOC)
    st = await kc.tick()
    sent = _sent(env.w)
    assert "卷一秘密" not in sent and "卷二秘密" not in sent and "普通资料" in sent
    assert st.get("confidential") == 1
    assert env.db.ctx[("internal", "长资料.docx(第1部分/共2)")]["reason"] == "series_confidential"


async def test_写向量前最后一道_同系列转机密也不写(env: Any) -> None:
    env.db.add_doc("internal", "长资料.docx(第1部分/共2)", DOC)
    env.db.add_doc("internal", "长资料.docx(第2部分/共2)", DOC + "\n二")
    env.db.src("internal", "长资料.docx(第2部分/共2)")["sensitivity"] = "confidential"
    ok = await kc._write_vectors("internal", "长资料.docx(第1部分/共2)",
                                 env.db.src("internal", "长资料.docx(第1部分/共2)")["source_id"], [], [])
    assert ok is False


# ════════════════════════ ④ 中央网关快照 ════════════════════════
def _req(headers: dict[str, str]) -> Any:
    from starlette.requests import Request
    return Request({"type": "http", "method": "POST", "path": "/v1/messages",
                    "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})


def _kbctx_body() -> dict[str, Any]:
    msgs = kc.build_messages(kc.WriteRequest("合同.docx", "整份资料：华康商贸与明远科技", [(0, "第一段原文")]))
    return json.loads(json.dumps({"model": kc.model(), "max_tokens": 600, "system": [{"type": "text", "text": kc.SYSTEM}],
                                  "messages": msgs, "thinking": {"type": "disabled"}}))


# ════════════════════════ ⑤ 合规文档 ════════════════════════
def _keys(fname: str) -> set[str]:
    return set(re.findall(r'^\s+"((?:[^"\\]|\\.)+)":', (SRC / fname).read_text(encoding="utf-8"), re.M))


# ════════════════════════ ⑥ 本机重算封顶 / 时间预算 ════════════════════════
async def test_关掉后改回原样_按每天本机重算封顶_转机密不受封顶(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(3):
        env.db.add_doc("internal", f"资料{i}.docx", f"资料{i} " + DOC, age=timedelta(days=3))
    await kc.tick()
    assert sum(1 for c in env.db.ctx.values() if c["applied"]) == 3
    per = len(env.db.doc_chunks("internal", "资料0.docx"))
    monkeypatch.setenv("KB_CTX_DAILY_REEMBED", str(per + 1))               # 今天只够改回一份
    monkeypatch.setenv("FF_KB_CONTEXT", "0")
    st = await kc.tick()
    assert st.get("reverted") == 1 and st.get("capped") == 2
    assert sum(1 for c in env.db.ctx.values() if c["applied"]) == 2           # 剩下的明天接着改
    env.db.src("internal", "资料1.docx")["sensitivity"] = "confidential"
    st = await kc.tick()
    assert st.get("wiped") == 1                                               # 转机密照常立刻收回
    assert env.db.ctx[("internal", "资料1.docx")]["notes"] == ""


async def test_再打开_复用背景重算按封顶分批铺开_新上传不受影响(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(3):
        env.db.add_doc("internal", f"旧{i}.docx", f"旧{i} " + DOC, age=timedelta(days=3))
    await kc.tick()
    monkeypatch.setenv("FF_KB_CONTEXT", "0")
    await kc.tick()
    assert not any(c["applied"] for c in env.db.ctx.values())
    calls = len(env.w.calls)
    per = len(env.db.doc_chunks("internal", "旧0.docx"))
    for k in [k for k in env.r.kv if k.startswith("kb:ctx:reembed:")]:     # 第二天（改回原样占的额度已经清零）
        del env.r.kv[k]
    monkeypatch.setenv("KB_CTX_DAILY_REEMBED", str(per + 1))
    monkeypatch.setenv("FF_KB_CONTEXT", "1")
    for c in env.db.ctx.values():
        c["next_try_at"] = None
    env.db.add_doc("internal", "新上传.docx", "新上传 " + DOC, age=timedelta(minutes=20))
    st = await kc.tick()
    assert st.get("applied") == 2 and st.get("capped") == 2                  # 新上传 + 一份复用；两份明天
    assert env.db.ctx[("internal", "新上传.docx")]["applied"] is True
    capped = [c for c in env.db.ctx.values() if c["reason"] == "reembed_cap"]
    assert len(capped) == 2 and all(c["next_try_at"] > NOW() for c in capped)
    assert len(env.w.calls) == calls + 1                                      # 复用的没再请云端


async def test_收回有时间预算_到点就停(env: Any) -> None:
    env.db.add_doc("internal", "a.docx", DOC)
    await kc.tick()
    import os
    os.environ["FF_KB_CONTEXT"] = "0"
    try:
        stats: dict[str, int] = {}
        await kc._revert_pass(stats, env.r, deadline=0.0)                     # 早就过点
        assert stats == {}
    finally:
        os.environ.pop("FF_KB_CONTEXT", None)
    src = inspect.getsource(kc.tick)
    assert "KB_CTX_REVERT_BUDGET_SEC" in src and "_revert_pass(stats, r, " in src


async def test_红线名单读失败_严格版返回None_原版语义不变(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import db_client
    from poc_pharma.shared import redline_levels as rl

    @contextlib.asynccontextmanager
    async def _down(dsn: Any = None) -> Any:
        raise OSError("库连不上")
        yield
    monkeypatch.setattr(db_client, "get_connection", _down)
    monkeypatch.setattr(rl, "_CACHE", {})
    monkeypatch.setattr(rl, "_cache_ts", 0.0)
    monkeypatch.setattr(rl, "_ready", True)
    assert await rl.confidential_terms() == set()                            # 入库那条路：读不到仍是空集
    assert await rl.confidential_terms_strict() is None                      # 段落背景：读不到 = 读失败
    assert await kc._has_confidential_term("任何内容") is True                # 当有机密词 → 不上云

    class _C:
        async def fetch(self, sql: str, *a: Any) -> list[dict[str, str]]:
            return [{"term": "底价", "level": "confidential"}]

    @contextlib.asynccontextmanager
    async def _up(dsn: Any = None) -> Any:
        yield _C()
    monkeypatch.setattr(db_client, "get_connection", _up)
    assert await rl.confidential_terms_strict() == {"底价"}
    assert await kc._has_confidential_term("这里有底价") is True
    assert await kc._has_confidential_term("普通内容") is False


async def test_scope_eid_中央多租户只认企业内部库(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _multi() -> bool:
        return True
    monkeypatch.setattr(tenant, "is_multi_tenant", _multi)
    monkeypatch.delenv("KB_INTERNAL_SCOPE", raising=False)
    assert await kc.scope_eid("internal:7") == 7
    for bad in ("foo:7", "concierge_kb:7", "dash:3:20:7", "internal:7:8", "internal:07", "internal:", "internal",
                "internal:-1", "xinternal:7"):
        assert await kc.scope_eid(bad) is None, bad


async def test_托管企业_段落背景送出次数进数据去向(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_egress, clock

    async def _multi() -> bool:
        return True
    monkeypatch.setattr(tenant, "is_multi_tenant", _multi)
    monkeypatch.setenv("KB_CTX_BATCH", "4")
    w = FakeWriter()
    w.name = "cloud"                                                          # 只有云端出口才算「送出」
    kc.set_writer(w)
    env.db.add_doc("internal:7", "合同.docx", DOC)
    assert (await kc.tick()).get("applied") == 1
    today = clock.now_local().date().isoformat()
    assert await kc.egress_counts(7, 30) == {today: len(w.calls)} and len(w.calls) >= 2
    assert await kc.egress_counts(8, 30) == {}

    class _Conn:
        def __init__(self, calls: int) -> None:
            self.calls = calls

        async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
            return [{"day": today, "agent": "kb_context", "calls": self.calls}] if self.calls else []
    got = await argus_egress._usage_counts(_Conn(0), True, 7, 30)
    assert got[("ai_kbctx", today)] == len(w.calls)                           # 用量表归不到这家时用这边的次数
    got = await argus_egress._usage_counts(_Conn(99), True, 7, 30)
    assert got[("ai_kbctx", today)] == 99                                     # 用量表带上企业号以后取大的，不重复加
    kc.set_writer(env.w)
    # 单租户客户机 / 替身出口：不记
    monkeypatch.setattr(tenant, "is_multi_tenant", lambda: _single())
    env.r.h.clear()
    env.db.add_doc("internal", "b.docx", DOC + "\n乙")
    await kc.tick()
    assert not any(k.startswith(kc._EGRESS_KEY) for k in env.r.h)


async def _single() -> bool:
    return False


class _Crash(BaseException):
    """模拟进程被重启（不是普通异常：后台循环接不住）。"""


async def test_写好一批落一批_重启后接着写_不重扣(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KB_CTX_BATCH", "2")
    env.db.add_doc("internal", "合同.docx", DOC)
    n = len(env.db.doc_chunks("internal", "合同.docx"))
    real = env.w.write
    state = {"k": 0}

    async def _w(req: Any) -> Any:
        state["k"] += 1
        if state["k"] == 3:
            raise _Crash()
        return await real(req)
    monkeypatch.setattr(env.w, "write", _w)
    with pytest.raises(_Crash):
        await kc.tick()
    row = env.db.ctx[("internal", "合同.docx")]
    notes = json.loads(row["notes"])
    assert notes[:4] == [f"《合同.docx》第{i}段，讲付款与交货" for i in range(4)] and notes[4] is None
    assert row["applied"] is False and row["next_try_at"] is None             # 下一轮马上接着写
    monkeypatch.setattr(env.w, "write", real)
    env.r.kv.pop("kb:ctx:leader", None)                                       # 重启后领头锁换了进程
    monkeypatch.setattr(kc, "_BOOT", "new-boot")
    first = len(env.w.calls)
    assert (await kc.tick()).get("applied") == 1
    redo = [i for r in env.w.calls[first:] for i, _ in r.segments]
    assert redo == list(range(4, n))                                          # 写好的四段不再请云端


def test_redline_levels_严格版只加不改() -> None:
    from poc_pharma.shared import redline_levels as rl
    src = inspect.getsource(rl.confidential_terms)
    assert "return {t for t, lv in _CACHE.items() if lv == \"confidential\"}" in src and "None" not in src
    assert "confidential_terms_strict" in rl.__all__
    assert "confidential_terms_strict" in inspect.getsource(kc._has_confidential_term)


def test_DDL与迁移没动() -> None:
    mig = (ROOT / "poc_pharma" / "db" / "migrations" / "0034_kb_contextual.sql").read_text(encoding="utf-8")
    assert kc.DDL in mig


def test_FakeRedis可用() -> None:          # 夹具自检：新加的两个哈希方法
    r = FakeRedis()
    assert asyncio.run(r.hincrby("k", "f", 2)) == 2 and asyncio.run(r.hgetall("k")) == {"f": "2"}
    assert runtime_flags.TOGGLEABLE  # 引用一下，免得 import 被当成没用
