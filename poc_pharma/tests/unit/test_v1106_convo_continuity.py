# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""对话中枢·对话连续性（shared/hub_transcript）。

锁住：①范围只认 `dash:{企业}:{账号}:{会话}`（别的会话逐字节走原路）；开关关=原行为；②谁接话都看同一份记录
（别的同事答的带短标签·main 展示 / 写记录前剥掉）；③上线前的老对话从 conversation_store 补齐；交替消毒；预算从最老的丢；
④压缩：超线才压·过 rx_scrub·摘要覆盖到哪行·加锁；⑤对外客服公网面拿不到；⑥文件说明块 + 诚实规则 + 记忆优先级；
⑦图片自动带上（轻路径·最多 4 张·预算内）；读不了的每天自动重读一次；⑧拆任务带最近 2 轮 + 有依赖不拆；粘性 7 天；
⑨三种删除 + 删掉的会话号永久记录；⑩加密落库；⑪这类会话不过 context_squeeze、跳过「本对话聊过的话题」层；
⑫迁移三保险同 DDL。数据库 / 缓存库 / 原件库一律用内存替身。"""
from __future__ import annotations

import asyncio
import inspect
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from poc_pharma.shared import chat_memory
from poc_pharma.shared import hub_transcript as ht

ROOT = Path(__file__).resolve().parents[3]
CHAT = "dash:7:3:c1"


class FakeKV:
    """缓存库替身：get/set(nx,ex)/delete/mget/lrange（够本模块与 chat_memory 回落路径用）。"""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.lists: dict[str, list[str]] = {}

    async def get(self, k: str) -> Any:
        return self.store.get(k)

    async def set(self, k: str, v: Any, ex: Any = None, nx: bool = False) -> Any:
        if nx and k in self.store:
            return None
        self.store[k] = v
        return True

    async def delete(self, k: str) -> None:
        self.store.pop(k, None)

    async def mget(self, keys: list[str]) -> list[Any]:
        return [self.store.get(k) for k in keys]

    async def lrange(self, k: str, a: int, b: int) -> list[str]:
        return list(self.lists.get(k, []))[a:(b + 1 if b >= 0 else None)]

    async def incr(self, k: str) -> int:
        self.store[k] = int(self.store.get(k) or 0) + 1
        return int(self.store[k])

    async def expire(self, k: str, s: int) -> None:
        return None


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("FF_CONVO_CONTINUITY", "1")
    monkeypatch.setenv("FF_CHAT_MEMORY", "1")
    monkeypatch.delenv("CONVO_HUB_BUDGET_CHARS", raising=False)
    monkeypatch.delenv("DASH_STICK_TTL", raising=False)
    be = ht.MemBackend()
    kv = FakeKV()
    monkeypatch.setattr(ht, "_backend", be)

    async def _kv() -> FakeKV:
        return kv
    monkeypatch.setattr(ht, "_kv", _kv)
    monkeypatch.setattr(chat_memory, "_get_redis", _kv)

    async def _no_prime(agent: str, chat_id: Any) -> None:
        return None
    from poc_pharma.shared import auto_memory
    monkeypatch.setattr(auto_memory, "prime", _no_prime)
    from poc_pharma.shared import upload_vault

    async def _exp(eid: Any, uid: int, ids: list[str]) -> dict[str, datetime]:
        return {}
    monkeypatch.setattr(upload_vault, "expiry_of", _exp)
    ht._HIST_CACHE.set(None)
    ht.clear_files()
    return {"be": be, "kv": kv}


async def _turn(user: str, reply: str, speakers: str = "sales", *, chat: str = CHAT,
                files: list[dict[str, Any]] | None = None, at: datetime | None = None) -> int:
    p = ht.parse(chat)
    assert p
    rid = await ht.record_turn(eid=p[0], uid=p[1], conv=p[2], user_text=user, reply=reply, speakers=speakers,
                               files=files, started_at=at)
    assert rid
    return rid


def _texts(hist: list[dict[str, Any]]) -> list[str]:
    out = []
    for m in hist:
        c = m["content"]
        out.append("".join(b["text"] for b in c) if isinstance(c, list) else c)
    return out


# ── ① 范围 / 开关 ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("cid,ok", [
    ("dash:7:3:main", False), ("dash:7:3:c1", True), ("dash:7:3:c1abcXYZ", True), ("dash:7:3:" + "a" * 32, True),
    ("dash:7:3:" + "a" * 33, False), ("dash:7:goal:sales", False), ("dash:7:sys", False),
    ("relay:dash:7:3:main", False), ("dash:7:3:content:ab12", False), ("dash:7:3:a-b", False),
    ("dash:7:3:", False), ("oc_abcdef", False), ("wecom:xx", False), ("", False), (None, False),
])
def test_范围正则只认对话中枢会话(hub: dict[str, Any], cid: Any, ok: bool) -> None:
    assert (ht.parse(cid) is not None) is ok
    assert ht.in_scope("sales", cid) is ok


def test_对外客服公网面永远不在范围_对内面在(hub: dict[str, Any]) -> None:
    assert ht.in_scope("concierge", "dash:7:3:c1") is False
    assert ht.in_scope("concierge_in", "dash:7:3:c1") is True


async def test_非对话中枢会话逐字节走原路_不碰记录表(hub: dict[str, Any]) -> None:
    await _turn("问过的事", "答过的事")
    kv: FakeKV = hub["kv"]
    kv.lists["chat_mem:sales:oc_abc"] = [json.dumps({"role": "assistant", "content": "R"}),
                                         json.dumps({"role": "user", "content": "U"})]
    calls: list[str] = []
    orig = hub["be"].turns_after

    async def spy(*a: Any, **k: Any) -> Any:
        calls.append("x")
        return await orig(*a, **k)
    hub["be"].turns_after = spy
    got = await chat_memory.get_history("sales", "oc_abc")
    assert got == [{"role": "user", "content": "U"}, {"role": "assistant", "content": "R"}]
    assert calls == [] and ht.context_block() == []


async def test_开关关_全部回到原行为(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    await _turn("问过的事", "答过的事")
    monkeypatch.setenv("FF_CONVO_CONTINUITY", "0")
    kv: FakeKV = hub["kv"]
    kv.lists[f"chat_mem:sales:{CHAT}"] = [json.dumps({"role": "assistant", "content": "旧R"}),
                                          json.dumps({"role": "user", "content": "旧U"})]
    got = await chat_memory.get_history("sales", CHAT)
    assert _texts(got) == ["旧U", "旧R"] and ht.context_block() == []
    assert await ht.record_turn(eid=7, uid=3, conv="c1", user_text="u", reply="r", speakers="sales") is None
    from poc_pharma import dashboard_api as dapi
    assert await dapi._hub_begin({"enterprise_id": 7, "user_id": 3}, CHAT, [], []) is None
    assert dapi._stick_ttl() == 600
    from poc_pharma.shared.llm_cache import cached_system
    assert all("本对话的文件" not in b["text"] for b in cached_system("x"))


async def test_对话记录读出错_回落原来的路径(hub: dict[str, Any]) -> None:
    async def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("db down")
    hub["be"].latest_summary = boom
    hub["kv"].lists[f"chat_mem:sales:{CHAT}"] = [json.dumps({"role": "assistant", "content": "R"}),
                                                 json.dumps({"role": "user", "content": "U"})]
    assert _texts(await chat_memory.get_history("sales", CHAT)) == ["U", "R"]
    assert ht.context_block() == []


# ── ② 跨同事共享 + 标签 ──────────────────────────────────────────────────────
async def test_换同事接话看得到前情_别人答的带短标签(hub: dict[str, Any]) -> None:
    await _turn("这个月营收多少", "本月营收 120 万", "cockpit")
    await _turn("给宝丰出个报价", "报价单已生成", "sales")
    h_sales = _texts(await chat_memory.get_history("sales", CHAT))
    assert h_sales == ["这个月营收多少", "〔Atlas〕本月营收 120 万", "给宝丰出个报价", "报价单已生成"]
    ht._HIST_CACHE.set(None)
    h_atlas = _texts(await chat_memory.get_history("cockpit", CHAT))
    assert h_atlas[1] == "本月营收 120 万" and h_atlas[3] == "〔Aria〕报价单已生成"
    ht._HIST_CACHE.set(None)
    assert ht.label_for("sales,client", "sales") == "〔Aria·Iris〕"
    assert ht.label_for("concierge", "concierge_in") == ""


def test_标签剥离_只认自家同事名() -> None:
    assert ht.strip_label("〔Atlas〕好的，本月营收如下") == "好的，本月营收如下"
    assert ht.strip_label("  〔Aria·Iris〕 〔Nova〕办好了") == "办好了"
    assert ht.strip_label("〔注意〕这是正文") == "〔注意〕这是正文"
    assert ht.strip_label("正文里的〔Atlas〕不动") == "正文里的〔Atlas〕不动"
    assert ht.label_pending("〔At") and not ht.label_pending("〔Atlas〕好") and not ht.label_pending("好的")


async def test_写记录前也剥标签(hub: dict[str, Any]) -> None:
    await _turn("问", "〔Atlas〕答")
    assert _texts(await chat_memory.get_history("sales", CHAT)) == ["问", "答"]


# ── ③ 老对话补齐 / 交替 / 预算 ──────────────────────────────────────────────
def _legacy_msg(i: int, conv: int, role: str, text: str, at: datetime, agent: str) -> dict[str, Any]:
    from poc_pharma.shared import field_crypto
    return {"id": i, "conversation_id": conv, "role": role, "content_enc": field_crypto.encrypt(text),
            "created_at": at, "agent": agent}


async def test_上线前的老对话从底账补在前面_不重复(hub: dict[str, Any]) -> None:
    t0 = datetime.now(UTC) - timedelta(days=30)
    t_hub = datetime.now(UTC) - timedelta(minutes=5)
    hub["be"].legacy_rows[CHAT] = [
        _legacy_msg(1, 10, "user", "老问题A", t0, "sales"), _legacy_msg(2, 10, "assistant", "老回答A", t0, "sales"),
        _legacy_msg(3, 11, "user", "老问题B", t0 + timedelta(hours=1), "cockpit"),
        _legacy_msg(4, 11, "assistant", "老回答B", t0 + timedelta(hours=1), "cockpit"),
        _legacy_msg(5, 12, "assistant", "孤零零的回答", t0 + timedelta(hours=2), "client"),     # 半截对：丢
        _legacy_msg(6, 10, "user", "上线后这轮", t_hub + timedelta(seconds=3), "sales"),           # 第一行之后：不补
        _legacy_msg(7, 10, "assistant", "上线后回答", t_hub + timedelta(seconds=4), "sales"),
        _legacy_msg(8, 13, "user", "对外客服的话", t0, "concierge"),                                # 公网面：不补
        _legacy_msg(9, 13, "assistant", "对外回答", t0, "concierge"),
    ]
    await _turn("上线后这轮", "上线后回答", "sales", at=t_hub)
    got = _texts(await chat_memory.get_history("sales", CHAT))
    assert got == ["老问题A", "老回答A", "老问题B", "〔Atlas〕老回答B", "上线后这轮", "上线后回答"]


async def test_交替消毒_user开头assistant结尾(hub: dict[str, Any]) -> None:
    await _turn("一", "甲")
    await _turn("二", "乙")
    got = await chat_memory.get_history("sales", CHAT)
    roles = [m["role"] for m in got]
    assert roles == ["user", "assistant"] * 2
    assert chat_memory._alternate([{"role": "assistant", "content": "x"}, {"role": "user", "content": "a"},
                                   {"role": "user", "content": "b"}, {"role": "assistant", "content": "c"},
                                   {"role": "user", "content": "d"}]) == [
        {"role": "user", "content": "a"}, {"role": "assistant", "content": "c"}]


async def test_预算从最老的丢_最新一轮一定在(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "2000")
    for i in range(10):
        await _turn(f"第{i}问" + "字" * 300, f"第{i}答" + "答" * 180)
    got = _texts(await chat_memory.get_history("sales", CHAT))
    assert got[-2].startswith("第9问") and got[-1].startswith("第9答")
    assert not any(t.startswith("第0问") for t in got)
    assert sum(len(t) for t in got) <= 2000
    ht._HIST_CACHE.set(None)
    await _turn("巨长" + "长" * 5000, "短答")
    got = _texts(await chat_memory.get_history("sales", CHAT))
    assert got[-1] == "短答" and got[-2].startswith("巨长") and len(got) == 2


async def test_单条回复按上限截(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_REPLY_CLIP", "500")
    await _turn("问", "答" * 3000)
    assert len(_texts(await chat_memory.get_history("sales", CHAT))[1]) == 500


# ── ④ 压缩 ──────────────────────────────────────────────────────────────────
async def test_压缩加锁_同一会话不并发重复压(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "2000")
    monkeypatch.setenv("CONVO_HUB_COMPACT_CHARS", "1000")
    for i in range(16):
        await _turn(f"第{i}问" + "字" * 200, "答" * 100)
    hub["kv"].store["hubcompact:7:3:c1"] = "1"           # 另一个进程正在压

    async def llm(system: str, text: str) -> str:
        raise AssertionError("锁住了不该调模型")
    assert await ht.maybe_compact(7, 3, "c1", llm) is False


async def test_摘要模型挂了不写_十分钟内不再试(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "2000")
    monkeypatch.setenv("CONVO_HUB_COMPACT_CHARS", "1000")
    for i in range(16):
        await _turn(f"第{i}问" + "字" * 200, "答" * 100)

    async def llm(system: str, text: str) -> str:
        return ""
    assert await ht.maybe_compact(7, 3, "c1", llm) is False
    assert await hub["be"].latest_summary(7, 3, "c1") is None
    assert hub["kv"].store.get("hubcompact:7:3:c1:fail") and "hubcompact:7:3:c1" not in hub["kv"].store
    hub["kv"].store.clear()

    async def llm_boom(system: str, text: str) -> str:
        raise RuntimeError("credit too low")
    assert await ht.maybe_compact(7, 3, "c1", llm_boom) is False
    assert hub["kv"].store.get("hubcompact:7:3:c1:fail")            # 抛错也退避，不每轮白打


# ── ⑤ 对外客服拿不到 ─────────────────────────────────────────────────────────
async def test_对外客服公网面拿不到这份记录(hub: dict[str, Any]) -> None:
    await _turn("内部机密的事", "内部回答", "cockpit", chat="dash:7:3:c1")
    got = await chat_memory.get_history("concierge", "dash:7:3:c1")
    assert all("内部" not in t for t in _texts(got)) and ht.context_block() == []


# ── ⑥ 文件块 / 诚实规则 / 记忆优先级 / 缓存断点 ─────────────────────────────────
async def test_最后一条历史带缓存断点_总断点不超4(hub: dict[str, Any]) -> None:
    await _turn("问", "答")
    got = await chat_memory.get_history("sales", CHAT)
    from poc_pharma.shared.llm_cache import _cache_control
    assert got[-1]["content"][0]["cache_control"] == _cache_control()   # 与人设同为 1 小时（同一个开关）
    from poc_pharma.shared.llm_cache import cached_system
    n = sum(1 for b in cached_system("x") if "cache_control" in b)
    n += sum(1 for m in got if isinstance(m["content"], list) for b in m["content"] if "cache_control" in b)
    assert n == 2 <= 4
    from poc_pharma.shared.llm_openai_adapter import (
        _to_openai_messages,  # 多供应商适配层吃得下块列表
    )
    assert _to_openai_messages("sys", got)[-1] == {"role": "assistant", "content": "答"}


async def test_这类会话不过context_squeeze_其它会话照旧(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import context_squeeze
    called: list[str] = []

    async def spy(agent: str, chat_id: str, history: Any) -> Any:
        called.append(chat_id)
        return history
    monkeypatch.setattr(context_squeeze, "squeeze", spy)
    await _turn("问", "答")
    await chat_memory.get_history("sales", CHAT)
    assert called == []
    hub["kv"].lists["chat_mem:sales:oc_x"] = [json.dumps({"role": "assistant", "content": "R"}),
                                              json.dumps({"role": "user", "content": "U"})]
    await chat_memory.get_history("sales", "oc_x")
    assert called == ["oc_x"]
    src = inspect.getsource(chat_memory._hub_history)
    assert "context_squeeze.squeeze(" not in src and "auto_memory.prime(" in src


async def test_自动记忆照旧预取(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import auto_memory
    called: list[str] = []

    async def spy(agent: str, chat_id: Any) -> None:
        called.append(f"{agent}|{chat_id}")
    monkeypatch.setattr(auto_memory, "prime", spy)
    await _turn("问", "答")
    await chat_memory.get_history("sales", CHAT)
    assert called == [f"sales|{CHAT}"]


async def test_本对话聊过的话题层对这类会话跳过_L6摘要照旧(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    from poc_pharma.db import db_client
    from poc_pharma.shared import kb_changes, memory_context, memory_router

    @asynccontextmanager
    async def fake_conn() -> Any:
        yield object()
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    topics: list[str] = []

    async def fetch_topics(conn: Any, agent: str, chat_id: str) -> list[str]:
        topics.append(chat_id)
        return ["上个月的报价"]

    async def fetch_digest(conn: Any, eid: Any) -> str:
        return "历史要点：宝丰是大客户"

    async def recent_lines(n: int) -> list[str]:
        return []
    monkeypatch.setattr(memory_context, "_fetch_topics", fetch_topics)
    monkeypatch.setattr(memory_context, "_fetch_digest", fetch_digest)
    monkeypatch.setattr(kb_changes, "recent_lines", recent_lines)
    monkeypatch.setattr(memory_context, "_CACHE_TTL", 0)
    monkeypatch.setenv("FF_MEMORY_CONTEXT", "1")
    await memory_context.prime("sales", CHAT)
    blk = memory_context.context_block()
    assert topics == [] and blk and "宝丰是大客户" in blk[0]["text"] and "过去聊过的话题" not in blk[0]["text"]
    await memory_context.prime("sales", "oc_feishu")
    assert topics == ["oc_feishu"]
    scope = memory_router.MemScope(chat_id=CHAT, agent="sales")
    assert await memory_router._src_chat_memory(scope, "") == ""
    assert await memory_router._src_session_topics(scope, "") == ""


# ── ⑦ 图片自动带上 / 自动重读 ─────────────────────────────────────────────────
def _ctx_files(*fs: tuple[int, str, str, str, bool]) -> dict[str, Any]:
    return {"files": [{"vault_id": v, "name": n, "kind": k, "ok": ok, "_idx": i} for i, v, n, k, ok in fs],
            "recent": [], "last_at": None}


def test_图片候选_最近6轮内_最多4张_去重() -> None:
    v = [c * 32 for c in "abcdef0"]
    ctx = _ctx_files((0, v[0], "1.jpg", "image", True), (0, v[0], "1.jpg", "image", True),
                     (1, v[1], "2.jpg", "image", True), (2, v[2], "x.pdf", "file", True),
                     (3, v[3], "3.jpg", "image", True), (4, v[4], "4.jpg", "image", True),
                     (5, v[5], "5.jpg", "image", True), (6, v[6], "6.jpg", "image", True),
                     (1, "", "无原件.jpg", "image", True))
    assert [n for _, n in ht.carry_candidates(ctx)] == ["1.jpg", "2.jpg", "3.jpg", "4.jpg"]
    far = _ctx_files((6, v[0], "7轮前.jpg", "image", True))
    assert ht.carry_candidates(far) == []


async def test_图片轻路径_只出图片块_受转发预算约束(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as dapi
    from poc_pharma.feishu import ingest
    from poc_pharma.shared import upload_vault
    reads: list[str] = []

    async def read(user: Any, vid: str) -> tuple[str, str, bytes]:
        reads.append(vid)
        return f"{vid[:1]}.heic", "image/heic", b"raw"
    monkeypatch.setattr(upload_vault, "read", read)
    monkeypatch.setattr(ingest, "_image_block",
                        lambda raw, notes, label="图片", name="": {"type": "image", "source": {"type": "base64",
                                                                                         "media_type": "image/jpeg", "data": "Z" * 1000}})

    async def no_ingest(*a: Any, **k: Any) -> Any:
        raise AssertionError("轻路径不许跑精读")
    monkeypatch.setattr(dapi, "_ingest_one", no_ingest)
    ctx = _ctx_files(*[(i, c * 32, f"{c}.jpg", "image", True) for i, c in enumerate("abcde")])
    out = await dapi._hub_carry({"enterprise_id": 7, "user_id": 3}, ctx)
    imgs = [b for b in out if b["type"] == "image"]
    assert len(imgs) == 4 and len(reads) == 4 and out[-1]["type"] == "text" and "没有新传附件" in out[-1]["text"]
    monkeypatch.setattr(dapi, "_FORWARD_BLOCK_BUDGET", 1024 * 1024 + 3200)     # 只够 2 张
    out = await dapi._hub_carry({"enterprise_id": 7, "user_id": 3}, ctx)
    assert len([b for b in out if b["type"] == "image"]) == 2


async def test_读不了的文件下一轮自动重读_每天一次(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as dapi
    from poc_pharma.shared import upload_vault

    async def read(user: Any, vid: str) -> tuple[str, str, bytes]:
        return "扫描.pdf", "application/pdf", b"%PDF"
    monkeypatch.setattr(upload_vault, "read", read)
    n = {"i": 0}

    async def ingest(name: str, raw: bytes, mime: str) -> dict[str, Any]:
        n["i"] += 1
        return {"name": name, "kind": "file", "blocks": [], "note": "",
                "derived": "用户上传扫描版 PDF「扫描.pdf」，以下是本地 OCR 识别出的内容：\n合同金额 30 万，交期 12 月"}
    monkeypatch.setattr(dapi, "_ingest_one", ingest)
    ctx = _ctx_files((0, "b" * 32, "扫描.pdf", "file", False), (1, "c" * 32, "好的.docx", "file", True))
    d, f = await dapi._hub_reread({"enterprise_id": 7, "user_id": 3}, ctx)
    assert len(d) == 1 and "系统已用最新读取能力重新读了「扫描.pdf」" in d[0] and "合同金额 30 万" in d[0]
    assert f == [{"vault_id": "b" * 32, "name": "扫描.pdf", "kind": "file", "ok": True, "reread": True}]
    assert await dapi._hub_reread({"enterprise_id": 7, "user_id": 3}, ctx) == ([], [])     # 同一天第二次：不重读
    assert n["i"] == 1
    later_ok = {"files": [{"vault_id": "b" * 32, "ok": True, "_idx": 0}, {"vault_id": "b" * 32, "ok": False, "_idx": 1}]}
    assert ht.reread_candidates(later_ok) == []          # 之后已读出来了：不再重读


async def test_重读还是读不出_不并进本轮(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as dapi
    from poc_pharma.shared import upload_vault

    async def read(user: Any, vid: str) -> tuple[str, str, bytes]:
        return "a.xyz", "", b"??"
    monkeypatch.setattr(upload_vault, "read", read)

    async def ingest(name: str, raw: bytes, mime: str) -> dict[str, Any]:
        return {"name": name, "kind": "file", "blocks": [], "note": "抽不出内容", "derived": "用户上传了文件「a.xyz」，但没能抽出文字内容。"}
    monkeypatch.setattr(dapi, "_ingest_one", ingest)
    ctx = _ctx_files((0, "d" * 32, "a.xyz", "file", False))
    assert await dapi._hub_reread({"enterprise_id": 7, "user_id": 3}, ctx) == ([], [])


def test_读没读出内容的判定() -> None:
    assert ht.item_ok({"note": "", "derived": "用户上传图片：x。", "blocks": []})
    assert ht.item_ok({"note": "已压缩", "derived": "x", "blocks": [{"type": "image"}]})
    assert ht.item_ok({"note": "扫描件已 OCR", "derived": "用户上传…\n" + "正文" * 20, "blocks": []})
    assert not ht.item_ok({"note": "太大", "derived": "用户上传了 PDF「a.pdf」，但太大。", "blocks": []})


# ── ⑧ 拆任务 / 粘性 ─────────────────────────────────────────────────────────
class _FakeLLM:
    def __init__(self, text: str, seen: dict[str, Any]) -> None:
        self.text, self.seen = text, seen
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        self.seen.update(kw)

        class _B:
            text = self.text
        return type("M", (), {"content": [_B()], "usage": None})()


def test_对话中枢粘性默认7天_关了回10分钟_env为准(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as dapi
    assert dapi._stick_ttl() == 604800
    monkeypatch.setenv("FF_CONVO_CONTINUITY", "0")
    assert dapi._stick_ttl() == 600
    monkeypatch.setenv("DASH_STICK_TTL", "123")
    monkeypatch.setattr(dapi, "_STICK_TTL", 123)
    assert dapi._stick_ttl() == 123


# ── ⑨ 删除 ──────────────────────────────────────────────────────────────────
async def test_对话同步删会话_只删删除时刻之前_会话号永久记录(hub: dict[str, Any]) -> None:
    old = datetime.now(UTC) - timedelta(hours=2)
    await _turn("要删的", "回答", at=old)
    await _turn("别的会话", "留着", chat="dash:7:3:c2", at=old)
    del_ms = (datetime.now(UTC) - timedelta(hours=1)).timestamp() * 1000
    # 服务器第一次见到墓碑时删除时刻＝max(客户端, 服务器此刻)——会话号又用上的新行要在那之后
    later = await _turn("会话号又用上了", "新的", at=datetime.now(UTC) + timedelta(minutes=10))
    assert await ht.forget_convs(7, 3, {"c1": del_ms, "bad id!": "x", "": 1}) == 1
    rows = hub["be"].rows
    assert [r["id"] for r in rows if r["conv_id"] == "c1"] == [later]
    assert await ht.forget_convs(7, 3, {"c1": del_ms}) == 0, "同一条墓碑重推（含重启后）：删除时刻不再往后推"
    assert [r["id"] for r in hub["be"].rows if r["conv_id"] == "c1"] == [later]
    assert any(r["conv_id"] == "c2" for r in rows)
    assert await ht.deleted_convs(7, 3) == {"c1"} and await ht.is_deleted(7, 3, "c1")
    assert not await ht.is_deleted(7, 3, "c2") and await ht.deleted_convs(8, 3) == set()


async def test_删过的会话_删除时刻之前的一律不读_老底账不补(hub: dict[str, Any]) -> None:
    t0 = datetime.now(UTC) - timedelta(days=3)
    hub["be"].legacy_rows[CHAT] = [_legacy_msg(1, 10, "user", "删前老问题", t0, "sales"),
                                   _legacy_msg(2, 10, "assistant", "删前老回答", t0, "sales")]
    stale = await _turn("删前没删干净的一行", "残留", at=datetime.now(UTC) - timedelta(hours=2))
    hub["be"].deleted[(3, "c1")] = (7, datetime.now(UTC) - timedelta(hours=1))   # 只记了墓碑、行没删掉
    await _turn("删后新开", "新回答", at=datetime.now(UTC))
    got = _texts(await chat_memory.get_history("sales", CHAT))
    assert got == ["删后新开", "新回答"]
    ctx = await ht.turn_context(7, 3, "c1")
    assert all(f.get("_row") != stale for f in ctx["files"]) and "残留" not in ht.split_context(ctx)


async def test_同步推送里带删除墓碑_后台删且不重复删(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as dapi
    calls: list[Any] = []

    async def forget(eid: Any, uid: Any, dels: Any) -> int:
        calls.append(dels)
        return 1
    monkeypatch.setattr(ht, "forget_convs", forget)
    # 同一批墓碑也删这些会话里同事生成的文件（test_output_files_keep_1108）
    from poc_pharma.shared import upload_vault

    out_calls: list[Any] = []

    async def forget_out(eid: Any, uid: Any, dels: Any) -> int:
        out_calls.append(dels)
        return 0
    monkeypatch.setattr(upload_vault, "forget_convs", forget_out)
    from poc_pharma.db import conversation_store  # 老底账同一批墓碑也删

    async def forget_old(eid: Any, uid: Any, items: Any) -> int:
        return 0
    monkeypatch.setattr(conversation_store, "forget_hub_convs", forget_old)
    dapi._HUB_DELS_SEEN.clear()
    user = {"enterprise_id": 7, "user_id": 3}
    data = json.dumps({"v": 2, "convs": [{"id": "c9", "msgs": [{"text": '假的 "dels":{"x":1}'}]}], "dels": {"c1": 1730000000000}},
                      separators=(",", ":"), ensure_ascii=False)
    dapi._hub_sync_dels(user, data)
    await asyncio.gather(*list(dapi._HUB_TASKS))
    dapi._hub_sync_dels(user, data)                       # 墓碑没变：不再删
    await asyncio.gather(*list(dapi._HUB_TASKS))
    assert calls == [{"c1": 1730000000000}] and out_calls == calls
    dapi._hub_sync_dels(user, json.dumps({"v": 2, "convs": [], "dels": {}}, separators=(",", ":")))
    assert len(calls) == 1


async def test_删账户全删_含删除记录(hub: dict[str, Any]) -> None:
    await _turn("a", "b")
    await _turn("c", "d", chat="dash:7:4:c1")
    await ht.forget_convs(7, 3, {"zz": datetime.now(UTC).timestamp() * 1000})
    assert await ht.forget_user(3) == 1
    assert {r["user_id"] for r in hub["be"].rows} == {4} and await ht.deleted_convs(7, 3) == set()
    from poc_pharma.shared import account_lifecycle
    src = inspect.getsource(account_lifecycle.execute_deletion)
    assert "hub_transcript.forget_user(uid)" in src


async def test_企业保留期一起清_连带摘要(hub: dict[str, Any]) -> None:
    old = datetime.now(UTC) - timedelta(days=40)
    await _turn("很早", "很早的回答", at=old)
    await _turn("最近", "最近的回答")
    await hub["be"].insert({"enterprise_id": 7, "user_id": 3, "conv_id": "c1", "kind": "summary",
                            "user_enc": ht._enc("摘要"), "reply_enc": "", "speakers": "", "files_enc": "",
                            "covers_upto": 1, "chars": 2, "created_at": datetime.now(UTC)})
    await _turn("别家企业的老记录", "x", chat="dash:8:3:c1", at=old)
    assert await ht.purge_expired_for(7, 30) == 1
    left = [(r["enterprise_id"], r["kind"]) for r in hub["be"].rows]
    assert left == [(7, "turn"), (8, "turn")]
    assert await ht.purge_expired_for(7, 0) == 0
    from poc_pharma.db import conversation_store
    assert "hub_transcript.purge_expired_for(" in inspect.getsource(conversation_store.purge_expired)


# ── ⑩ 加密落库 / 写记录 ───────────────────────────────────────────────────────
async def test_内容与文件名加密落库_读得回来(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    try:
        await _turn("宝丰的合同", "合同已出", files=[{"vault_id": None, "name": "宝丰合同.docx", "kind": "file", "ok": True}])
        r = hub["be"].rows[-1]
        for col in ("user_enc", "reply_enc", "files_enc"):
            assert r[col].startswith("enc:v1:") and "宝丰" not in r[col]
        assert _texts(await chat_memory.get_history("sales", CHAT)) == ["宝丰的合同", "合同已出"]
        monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())   # 换了钥匙：解不开的行当没有，绝不喂占位话术
        field_crypto._reset_for_test()
        ht._HIST_CACHE.set(None)
        assert await chat_memory.get_history("sales", CHAT) == []
    finally:
        monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
        field_crypto._reset_for_test()


def test_用户侧记录_每份2万字_每轮4万字_截了写明() -> None:
    t = ht.compose_user_text("看下", ["A" * 25000, "B" * 15000, "C" * 9000, "D" * 10], ["（诚实提示：xx）"])
    assert "A" * 20000 in t and "A" * 20001 not in t and "只留了前 20000 字" in t
    assert "B" * 15000 in t and "C" * 5000 in t and "C" * 5001 not in t
    assert "还有 1 份文件读出的文字超过对话记录上限" in t and t.endswith("（诚实提示：xx）")


async def test_空回复不写(hub: dict[str, Any]) -> None:
    assert await ht.record_turn(eid=7, uid=3, conv="c1", user_text="问", reply="  ", speakers="sales") is None
    assert await ht.record_turn(eid=7, uid=3, conv="c1", user_text="问", reply="〔Atlas〕", speakers="sales") is None
    assert hub["be"].rows == []


async def test_本轮文件_按上传那一笔对上_对不上按名字兜底_顺手认领会话(hub: dict[str, Any],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import upload_vault
    claimed: list[Any] = []

    async def claim(eid: Any, uid: int, ids: list[str], conv: str) -> int:
        claimed.append((ids, conv))
        return len(ids)

    async def recent(eid: Any, uid: int, conv: str, since: Any) -> list[dict[str, Any]]:
        return [{"id": "e" * 32, "name": "现场.jpg", "mime": "image/jpeg", "conv_id": ""}]
    monkeypatch.setattr(upload_vault, "claim_conv", claim)
    monkeypatch.setattr(upload_vault, "conv_uploads", recent)
    d1 = "用户上传 PDF「报价.pdf」（2页），请阅读…\n正文"
    await ht.note_upload(7, 3, {"name": "报价.pdf", "kind": "file", "derived": d1, "note": "", "blocks": []}, "a" * 32)
    d2 = "用户上传图片：现场.jpg。"
    d3 = "用户上传了文件「坏.xyz」，但没能抽出文字内容。"
    files = await ht.files_for_turn(7, 3, "c1", [d1, d2, d3], since=None,
                                    extra=[{"vault_id": "f" * 32, "name": "重读.pdf", "kind": "file", "ok": True, "reread": True}])
    assert files[0] == {"vault_id": "a" * 32, "name": "报价.pdf", "kind": "file", "ok": True}
    assert files[1] == {"vault_id": "e" * 32, "name": "现场.jpg", "kind": "image", "ok": True}
    assert files[2] == {"vault_id": None, "name": "坏.xyz", "kind": "file", "ok": False}
    assert files[3]["reread"] is True
    assert claimed == [(["a" * 32, "e" * 32, "f" * 32], "c1")]


async def test_原件库登记_到期时间_认领_会话内新存的(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import upload_vault as uv
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    be = uv.MemBackend()
    monkeypatch.setattr(uv, "_backend", be)
    sub = uv._subkey()
    assert sub
    now = datetime.now(UTC)

    def row(vid: str, uid: int, conv: str, created: datetime, name: str) -> dict[str, Any]:
        return {"vault_id": vid, "enterprise_id": 7, "owner_uid": uid, "conv_id": conv,
                "name_enc": uv.encrypt_name(sub, vid, name), "mime": "image/png", "size_bytes": 1,
                "sha256_keyed": "", "key_fp": uv.key_fp(sub), "created_at": created,
                "expires_at": created + timedelta(days=7), "deleted_at": None, "delete_reason": ""}
    be.rows = {"a" * 32: row("a" * 32, 3, "", now, "新.png"), "b" * 32: row("b" * 32, 3, "", now - timedelta(hours=1), "旧.png"),
               "c" * 32: row("c" * 32, 3, "c1", now - timedelta(hours=1), "本会话.png"), "d" * 32: row("d" * 32, 4, "", now, "别人.png")}
    got = {x["name"] for x in await uv.conv_uploads(7, 3, "c1", None)}
    assert got == {"新.png", "本会话.png"}
    assert {x["name"] for x in await uv.conv_uploads(7, 3, "c1", now - timedelta(minutes=5))} == {"新.png"}
    assert await uv.claim_conv(7, 3, ["a" * 32, "c" * 32, "d" * 32, "../x"], "c1") == 1
    assert be.rows["a" * 32]["conv_id"] == "c1" and be.rows["d" * 32]["conv_id"] == ""
    exp = await uv.expiry_of(7, 3, ["a" * 32, "d" * 32, "zz"])
    assert set(exp) == {"a" * 32}


# ── 端到端：/ask-multi 与 /ask ─────────────────────────────────────────────────
@pytest.fixture
def api(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma import dashboard_api as dapi

    async def _active(eid: Any) -> bool:
        return True
    monkeypatch.setattr(dapi.webauth, "enterprise_active", _active)
    import poc_pharma.shared.instance_gate as ig
    monkeypatch.setattr(ig, "is_suspended", lambda: False)

    async def sess(tok: Any) -> dict[str, Any]:
        return {"role": "boss", "enterprise_id": 7, "user_id": 3, "open_id": "o7"}
    monkeypatch.setattr(dapi.webauth, "get_session", sess)

    async def _r() -> FakeKV:
        return hub["kv"]
    monkeypatch.setattr(dapi, "_stick_r", _r)
    monkeypatch.setattr(dapi.webauth, "_get_redis", _r)
    app = FastAPI()
    app.include_router(dapi.router)
    return app


def _fake_worker(monkeypatch: pytest.MonkeyPatch, captured: list[dict[str, Any]], reply: str) -> None:
    class Resp:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {"reply": reply, "attachments": []}

    class Client:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *a: Any) -> bool:
            return False

        async def post(self, url: str, json: Any = None) -> Resp:
            captured.append({"url": url, **(json or {})})
            return Resp()

        def stream(self, *a: Any, **k: Any) -> Any:
            raise RuntimeError("no stream")
    monkeypatch.setattr(httpx, "AsyncClient", Client)


def _frames(text: str) -> list[dict[str, Any]]:
    return [json.loads(ln[6:]) for ln in text.split("\n") if ln.startswith("data: ")]


async def test_端到端_每轮写一行_回复剥标签_图片下一轮自动带上不拆任务(api: Any, hub: dict[str, Any],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as dapi
    from poc_pharma.feishu import ingest
    from poc_pharma.shared import upload_vault
    captured: list[dict[str, Any]] = []
    _fake_worker(monkeypatch, captured, "〔Atlas〕看到了，是一张发票")
    d_img = "用户上传图片：发票.jpg。"
    await ht.note_upload(7, 3, {"name": "发票.jpg", "kind": "image", "derived": d_img, "note": "", "blocks": []}, "a" * 32)

    async def read(user: Any, vid: str) -> tuple[str, str, bytes]:
        return "发票.jpg", "image/jpeg", b"jpg"
    monkeypatch.setattr(upload_vault, "read", read)
    monkeypatch.setattr(ingest, "_image_block", lambda raw, notes, label="图片", name="": {
        "type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QQ=="}})

    def _no_split() -> Any:
        raise AssertionError("带附件 / 自动带图的轮次不拆任务")
    monkeypatch.setattr(dapi, "_multi_client", _no_split)
    tr = ASGITransport(app=api)
    async with AsyncClient(transport=tr, base_url="http://t") as ac:
        r = await ac.post("/api/dashboard/ask-multi", headers={"X-Session-Token": "T"},
                          json={"message": "看下这张图", "conv": "c1",
                                "content": [{"type": "image", "source": {"type": "base64", "data": "x"}}],
                                "derived": [d_img]})
    done = next(f for f in _frames(r.text) if f.get("done"))
    assert done["reply"] == "看到了，是一张发票"
    await asyncio.gather(*list(dapi._HUB_TASKS))
    row = hub["be"].rows[-1]
    assert ht._dec(row["reply_enc"]) == "看到了，是一张发票" and row["speakers"] == "orchestrator"
    assert "发票.jpg" in ht._dec(row["user_enc"])
    assert json.loads(ht._dec(row["files_enc"]))[0]["vault_id"] == "a" * 32
    captured.clear()
    async with AsyncClient(transport=tr, base_url="http://t") as ac:
        r = await ac.post("/api/dashboard/ask-multi", headers={"X-Session-Token": "T"},
                          json={"message": "上面那张图的金额是多少", "conv": "c1"})
    fr = _frames(r.text)
    assert len(next(f for f in fr if "plan" in f)["plan"]) == 1
    fwd = captured[0]
    assert fwd["chat_id"] == "dash:7:3:c1"
    assert [b["type"] for b in fwd["content"]].count("image") == 1
    assert any("系统自动带上" in str(b.get("text")) for b in fwd["content"])
    await asyncio.gather(*list(dapi._HUB_TASKS))
    assert len([x for x in hub["be"].rows if x["kind"] == "turn"]) == 2
    assert hub["be"].rows[-1]["files_enc"] == ""          # 自动带上的图不算这一轮传的


async def test_端到端_失败的轮次不写(api: Any, hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as dapi
    _fake_worker(monkeypatch, [], "")
    tr = ASGITransport(app=api)
    async with AsyncClient(transport=tr, base_url="http://t") as ac:
        await ac.post("/api/dashboard/ask-multi", headers={"X-Session-Token": "T"},
                      json={"message": "你好", "conv": "c1", "agent": "aria"})
    await asyncio.gather(*list(dapi._HUB_TASKS))
    assert hub["be"].rows == []


async def test_端到端_非流式ask也写一行(api: Any, hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as dapi
    _fake_worker(monkeypatch, [], "〔Nova〕好的")
    tr = ASGITransport(app=api)
    async with AsyncClient(transport=tr, base_url="http://t") as ac:
        r = await ac.post("/api/dashboard/ask", headers={"X-Session-Token": "T"},
                          json={"message": "帮我记一下", "conv": "c1", "agent": "iris"})
    assert r.json()["reply"] == "好的"
    await asyncio.gather(*list(dapi._HUB_TASKS))
    row = hub["be"].rows[-1]
    assert row["speakers"] == "client" and ht._dec(row["reply_enc"]) == "好的" and row["conv_id"] == "c1"


# ── ⑫ 迁移三保险 ─────────────────────────────────────────────────────────────
def _cols(ddl: str, table: str) -> set[str]:
    i = ddl.index(f"{table} (") + len(f"{table} (")
    depth, cur, parts = 0, "", []
    for ch in ddl[i:]:
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                break
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return {x.strip().split()[0] for x in parts if x.strip()}


def test_新模块进mypy渐进闸_出厂字符串不带开发史与厂商名() -> None:
    gate = (ROOT / "scripts/typecheck_gradual.sh").read_text(encoding="utf-8")
    assert "  shared/hub_transcript.py \\" in gate
    import ast
    import re
    bad = re.compile(r"Boss|Day\s?\d{2,3}|续[⁰¹²³⁴⁵⁶⁷⁸⁹]+|Claude|Anthropic|价格红线|Lucia")
    tree = ast.parse((ROOT / "poc_pharma/shared/hub_transcript.py").read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and n.body and isinstance(n.body[0], ast.Expr)}
    hits = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docs and bad.search(n.value)]
    assert hits == []
