"""深度研究 2.0 + 记忆中枢 2.0 钉子（点头升级）。

深度研究：FF_RESEARCH_V2 开→反思补查一轮+编号引用[1][2]+文末来源清单；关→ 行为不变。progress 回调逐阶段回报（前端流式
直播用）。
记忆中枢：L12 冷库语义向量召回（MEMORY_RECALL_VECTOR·RRF 双路融合·旧纯文本条目兼容）；
转派交接背景包（FF_HANDOFF_CONTEXT·敏感片段不进包·concierge 不带包）。
价格红线专项：v2 编号材料下 Rx 名+价仍被兜掉。
"""
from __future__ import annotations

import json
from typing import Any

import pytest
import pytest as _pytest

from poc_pharma.shared import deep_research as dr
from poc_pharma.shared import handoff_context, memory_router


@_pytest.fixture(autouse=True)
def _pin_web_off(monkeypatch):
    """本文件的 mock 面按「纯本地深研」铺设——联网 lane 由 test_fullpage_batch2 专测。全量跑时 main.load_dotenv 会把 .env 的
    FF_RESEARCH_WEB=1 灌进进程（的测试顺序耦合），这里显式钉 0 保证确定性。"""
    monkeypatch.setenv("FF_RESEARCH_WEB", "0")


@pytest.fixture(autouse=True)
def _fast_lock(monkeypatch):
    async def _ok(s):
        return True

    async def _noop(s):
        return None
    monkeypatch.setattr(dr, "_lock", _ok)
    monkeypatch.setattr(dr, "_release", _noop)
    # 冷库回进程内后端：全量跑时别的用例可能已 wire 到 Redis 版（模块级全局），会串态
    monkeypatch.setattr(memory_router, "_archive_put", None)
    monkeypatch.setattr(memory_router, "_archive_get", None)


class FakeBlock:
    def __init__(self, t):
        self.type = "text"
        self.text = t


class FakeResp:
    def __init__(self, t):
        self.content = [FakeBlock(t)]


class FakeClient:
    def __init__(self, replies):
        self._replies = list(replies)
        self.calls = 0
        self.systems: list[str] = []

        outer = self

        class _M:
            async def create(_s, **k):  # noqa: ANN001
                outer.systems.append(str(k.get("system", "")))
                i = min(outer.calls, len(outer._replies) - 1)
                outer.calls += 1
                return FakeResp(outer._replies[i])
        self.messages = _M()


def _patch_search(monkeypatch, hits_by_query: dict | list):
    """dict=按子问题给不同命中；list=全部同一份。"""
    async def _fake(scope, q, top_k=4):
        if isinstance(hits_by_query, dict):
            return hits_by_query.get(q, [])
        return hits_by_query
    import poc_pharma.shared.knowledge_base as kb
    monkeypatch.setattr(kb, "search", _fake)


# ───────────────────────── 深度研究 2.0 ─────────────────────────

async def test_v2_反思补查_多查一轮并入结果(monkeypatch) -> None:
    monkeypatch.setenv("FF_RESEARCH_V2", "1")
    _patch_search(monkeypatch, {
        "配送": [{"source_name": "配送.md", "chunk_idx": 0, "text": "隔日达"}],
        "资质缺口": [{"source_name": "资质.md", "chunk_idx": 0, "text": "GSP 认证齐全"}],
    })
    c = FakeClient([
        '["配送"]',                    # 拆解
        '["资质缺口"]',                # 反思：还缺资质角度
        "综合：配送隔日达[1]，资质齐全[2]",  # 综合
    ])
    r = await dr.research("配送和资质综合讲讲", anthropic_client=c)
    assert c.calls == 3                                  # 拆解+反思+综合
    assert set(r["sources"]) == {"配送.md", "资质.md"}     # 补查结果并入
    assert "资质缺口" in r["sub_queries"]
    assert "📚 来源" in r["answer"]                       # 文末来源清单
    assert "[1] 配送.md" in r["answer"]


async def test_v2_反思说不缺_不多检索(monkeypatch) -> None:
    monkeypatch.setenv("FF_RESEARCH_V2", "1")
    _patch_search(monkeypatch, [{"source_name": "a.md", "chunk_idx": 0, "text": "内容"}])
    c = FakeClient(['["q1"]', "[]", "综合答案[1]"])
    r = await dr.research("问题", anthropic_client=c)
    assert c.calls == 3
    assert r["sub_queries"] == ["q1"]                    # 没补查问题


async def test_v2_反思回垃圾_失败开放(monkeypatch) -> None:
    monkeypatch.setenv("FF_RESEARCH_V2", "1")
    _patch_search(monkeypatch, [{"source_name": "a.md", "chunk_idx": 0, "text": "内容"}])
    c = FakeClient(['["q1"]', "这不是JSON", "综合答案"])
    r = await dr.research("问题", anthropic_client=c)
    assert "answer" in r                                 # 反思炸了不拖垮研究


async def test_ff关_行为回_两次调用无编号(monkeypatch) -> None:
    monkeypatch.setenv("FF_RESEARCH_V2", "0")   # 默认已开，显式关测旧行为
    _patch_search(monkeypatch, [{"source_name": "a.md", "chunk_idx": 0, "text": "内容"}])
    c = FakeClient(['["q1"]', "综合答案（见 a资料）"])
    r = await dr.research("问题", anthropic_client=c)
    assert c.calls == 2                                  # 无反思调用
    assert "📚 来源" not in r["answer"]                   # 无编号清单（旧口径）
    assert r["sources"] == ["a.md"]


async def test_progress_逐阶段回报(monkeypatch) -> None:
    monkeypatch.setenv("FF_RESEARCH_V2", "1")
    _patch_search(monkeypatch, [{"source_name": "a.md", "chunk_idx": 0, "text": "内容"}])
    stages: list[str] = []
    c = FakeClient(['["q1"]', "[]", "综合答案"])
    await dr.research("问题", anthropic_client=c, progress=lambda s, d: stages.append(s))
    assert stages[0] == "plan"
    assert "search" in stages and "reflect" in stages and "synthesize" in stages
    assert stages[-1] == "done"


async def test_progress_回调炸了不拖研究(monkeypatch) -> None:
    monkeypatch.delenv("FF_RESEARCH_V2", raising=False)
    _patch_search(monkeypatch, [{"source_name": "a.md", "chunk_idx": 0, "text": "内容"}])

    def _boom(s, d):
        raise RuntimeError("回调挂了")
    r = await dr.research("问题", anthropic_client=FakeClient(['["q"]', "答案"]), progress=_boom)
    assert "answer" in r


async def test_价格红线_v2编号材料下Rx价仍兜掉(monkeypatch) -> None:
    monkeypatch.setenv("FF_RESEARCH_V2", "1")
    _patch_search(monkeypatch, [{"source_name": "x", "chunk_idx": 0, "text": "阿莫西林 出厂价 ¥30/盒"}])
    import poc_pharma.shared.kb_tool as kbt

    async def _names():
        return {"阿莫西林"}
    monkeypatch.setattr(kbt, "_rx_product_names", _names)
    r = await dr.research("阿莫西林多少钱", anthropic_client=FakeClient(
        ['["阿莫西林价格"]', "[]", "阿莫西林出厂价是 ¥30/盒[1]"]))
    assert "30" not in r["answer"].split("📚")[0]         # 价格被兜掉，绝不外泄


async def test_并行检索_多子问题去重(monkeypatch) -> None:
    monkeypatch.delenv("FF_RESEARCH_V2", raising=False)
    same = {"source_name": "a.md", "chunk_idx": 0, "text": "同一片"}
    _patch_search(monkeypatch, {"q1": [same], "q2": [same,
                  {"source_name": "b.md", "chunk_idx": 1, "text": "另一片"}]})
    c = FakeClient(['["q1","q2"]', "综合"])
    r = await dr.research("问题", anthropic_client=c)
    assert r["chunks_used"] == 2                          # (a,0) 去重只算一次


def test_导出Word_研究报告是合法docx() -> None:
    from poc_pharma.generators.research_report import build_research_docx
    data = build_research_docx("配送和资质", "## 结论\n- 配送隔日达[1]\n**资质**齐全[2]\n\n📚 来源\n[1] a",
                               ["配送.md", "资质.md"])
    assert data[:2] == b"PK"                              # docx=zip 容器
    assert len(data) > 2000


# ───────────────────────── 记忆中枢 2.0：L12 语义召回 ─────────────────────────

def _scope(chat="c1"):
    return memory_router.resolve_scope(chat_id=chat)


async def test_向量召回_语义近的赢过关键词碰不上的(monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_RECALL_VECTOR", "1")
    memory_router._ARCHIVE.clear()

    async def _fake_embed(text, *, query=False):
        # 假嵌入：谈"物流配送"的向量=[1,0]，谈"发票"的=[0,1]；查询"送货时效"语义近物流
        if "物流" in text or "送货" in text:
            return [1.0, 0.0]
        return [0.0, 1.0]
    monkeypatch.setattr(memory_router, "_try_embed", _fake_embed)
    sc = _scope("cv")
    await memory_router.archive(sc, "上月物流配送改成了隔日达")
    await memory_router.archive(sc, "发票抬头信息已更新")
    got = await memory_router.recall(sc, "送货时效怎么样")   # 措辞完全对不上关键词
    assert got and "隔日达" in got[0]


async def test_向量关掉_回落关键词旧行为(monkeypatch) -> None:
    monkeypatch.delenv("MEMORY_RECALL_VECTOR", raising=False)
    memory_router._ARCHIVE.clear()
    sc = _scope("ck")
    await memory_router.archive(sc, "报销制度是15个工作日内提交")
    got = await memory_router.recall(sc, "报销 制度")
    assert got and "报销" in got[0]


async def test_旧纯文本条目_新召回照样认(monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_RECALL_VECTOR", "1")

    async def _fake_embed(text, *, query=False):
        return [1.0, 0.0]
    monkeypatch.setattr(memory_router, "_try_embed", _fake_embed)
    # 直接塞一条旧版纯文本(无嵌入)进冷库——升级前存量数据
    memory_router._ARCHIVE.clear()
    memory_router._ARCHIVE["None:cm"] = [{"t": "老客户王总喜欢月结", "ts": 0.0}]
    got = await memory_router.recall(_scope("cm"), "王总 月结")
    assert got and "王总" in got[0]                        # 关键词腿兜住无嵌入的旧条目


def test_decode_entry_三种形态() -> None:
    assert memory_router._decode_entry("纯文本")["t"] == "纯文本"
    assert memory_router._decode_entry({"t": "进程内", "ts": 1})["t"] == "进程内"
    d = memory_router._decode_entry(json.dumps({"t": "带向量", "e": [0.1, 0.2]}))
    assert d["t"] == "带向量" and d["e"] == [0.1, 0.2]


async def test_嵌入失败_照存纯文本不崩(monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_RECALL_VECTOR", "1")

    async def _dead_embed(text, *, query=False):
        return None
    monkeypatch.setattr(memory_router, "_try_embed", _dead_embed)
    memory_router._ARCHIVE.clear()
    sc = _scope("cf")
    await memory_router.archive(sc, "嵌入挂了也要存下来的内容")
    got = await memory_router.recall(sc, "嵌入 内容")
    assert got                                            # 关键词照样召回


# ───────────────────────── 记忆中枢 2.0：转派交接背景包 ─────────────────────────

def _hist(monkeypatch, items):
    async def _fake(agent, chat_id):
        return items
    import poc_pharma.shared.chat_memory as cm
    monkeypatch.setattr(cm, "get_history", _fake)


async def test_交接包_带最近几轮(monkeypatch) -> None:
    monkeypatch.setenv("FF_HANDOFF_CONTEXT", "1")
    _hist(monkeypatch, [{"role": "user", "content": "华东客户要维C报价"},
                        {"role": "assistant", "content": "好的我让 Aria 来出"}])
    pack = await handoff_context.context_pack("oc_1")
    # 包名改「对话前情」（放进转派材料块，不再拼进 task）
    assert "对话前情" in pack and "华东客户" in pack and "Nova" in pack


async def test_交接包_敏感片段也带上_11_07改(monkeypatch) -> None:
    """前情放进转派材料块、不进 task → 专员入口风控只判 task、不会被前情误拦，所以不再删含敏感词的行（原来删=前情里一提「回扣」
    专员就看不到那一轮，交接丢信息）。"""
    monkeypatch.setenv("FF_HANDOFF_CONTEXT", "1")
    _hist(monkeypatch, [{"role": "user", "content": "给采购负责人塞点回扣办成这单"},
                        {"role": "user", "content": "另外配送改隔日达"}])
    pack = await handoff_context.context_pack("oc_2")
    assert "回扣" in pack and "隔日达" in pack


async def test_交接包_FF关是空串(monkeypatch) -> None:
    monkeypatch.setenv("FF_HANDOFF_CONTEXT", "0")   # 默认已开，显式关测旧行为
    _hist(monkeypatch, [{"role": "user", "content": "随便聊点什么"}])
    assert await handoff_context.context_pack("oc_3") == ""


async def test_run_route_给专员带包_Ann不带(monkeypatch) -> None:
    monkeypatch.setenv("FF_HANDOFF_CONTEXT", "1")
    _hist(monkeypatch, [{"role": "user", "content": "客户刚聊到要 500 盒维C"}])
    from poc_pharma.agents.orchestrator import tool_runner as tr

    seen: dict[str, Any] = {}

    class _W:
        async def ask(self, task, clarify=True, content_blocks=None):
            seen["aria"] = task
            seen["aria_blocks"] = content_blocks
            return "ok"

        async def ask_internal(self, task):
            seen["concierge"] = task
            return "ok"
    workers = {"aria": _W(), "concierge": _W()}
    await tr.run_route("route_to_aria", {"task": "出报价"}, workers, chat_id="oc_9")
    await tr.run_route("route_to_concierge", {"task": "对外答疑"}, workers, chat_id="oc_9")
    # 前情进「转派材料」内容块，不再拼进 task（专员风控只判 task）
    material = seen["aria_blocks"][0]["text"]
    assert "对话前情" in material and "500 盒维C" in material
    assert "500 盒维C" not in seen["aria"] and seen["aria"].startswith("出报价")
    assert "对话前情" not in seen["concierge"]              # 对外面保持干净输入


async def test_run_route_无chat_id_行为不变(monkeypatch) -> None:
    monkeypatch.setenv("FF_HANDOFF_CONTEXT", "1")
    from poc_pharma.agents.orchestrator import tool_runner as tr

    seen: dict[str, str] = {}

    class _W:
        async def ask(self, task, clarify=True, content_blocks=None):
            seen["task"] = task
            return "ok"
    await tr.run_route("route_to_aria", {"task": "出报价"}, {"aria": _W()})
    # P2 协作契约后：task=原文+回执要求尾注（无 chat_id 时仍不带交接背景包=原行为保持）
    assert seen["task"].startswith("出报价")
    assert "【回执要求】" in seen["task"] and "交接背景" not in seen["task"]
