"""深度研究：拆子问题→跨多篇检索→综合带出处。价格红线/无资料/锁/解析。"""
from __future__ import annotations

import pytest
import pytest as _pytest

from poc_pharma.shared import deep_research as dr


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

        class _M:
            async def create(_s, **k):  # noqa: ANN001
                i = min(self.calls, len(self._replies) - 1)
                self.calls += 1
                return FakeResp(self._replies[i])
        self.messages = _M()


def _patch_search(monkeypatch, hits):
    async def _fake(scope, q, top_k=4):
        return hits
    import poc_pharma.shared.knowledge_base as kb
    monkeypatch.setattr(kb, "search", _fake)


async def test_研究_综合带出处(monkeypatch) -> None:
    _patch_search(monkeypatch, [
        {"source_name": "配送政策.md", "chunk_idx": 0, "text": "隔日达，满5000包邮"},
        {"source_name": "售后政策.md", "chunk_idx": 0, "text": "七天无理由退货"}])
    c = FakeClient(['["配送怎么样","售后怎么样"]', "综合：配送隔日达（见配送政策），售后七天退（见售后政策）"])
    r = await dr.research("配送和售后综合讲讲", anthropic_client=c)
    assert "综合" in r["answer"]
    assert set(r["sources"]) == {"配送政策.md", "售后政策.md"}
    assert len(r["sub_queries"]) == 2


async def test_无资料_报错(monkeypatch) -> None:
    _patch_search(monkeypatch, [])
    c = FakeClient(['["子问题"]', "不该走到这"])
    r = await dr.research("问个没资料的", anthropic_client=c)
    assert "error" in r


async def test_进化包取消_经验报告片对所有企业进综合(monkeypatch) -> None:
    """计费只按积分：就算有人把 experience_allowed 改回 False，深研也不再看它（门控调用点已删）。"""
    from poc_pharma.shared import soul_evolution
    _patch_search(monkeypatch, [
        {"source_name": "经验沉淀-回款打法-#3", "chunk_idx": 0, "text": "AI 提炼的成交打法"},
        {"source_name": "配送政策.md", "chunk_idx": 0, "text": "隔日达"}])

    async def _blocked():
        return False

    monkeypatch.setattr(soul_evolution, "experience_allowed", _blocked)
    c = FakeClient(['["打法"]', "综合：隔日达（见配送政策）"])
    r = await dr.research("讲讲打法", anthropic_client=c)
    assert "经验沉淀-回款打法-#3" in r.get("sources", [])
    assert "配送政策.md" in r.get("sources", [])


async def test_进化门控_开通则经验片进综合(monkeypatch) -> None:
    from poc_pharma.shared import soul_evolution
    _patch_search(monkeypatch, [
        {"source_name": "经验沉淀-回款打法-#3", "chunk_idx": 0, "text": "AI 提炼的成交打法"}])

    async def _allowed():
        return True

    monkeypatch.setattr(soul_evolution, "experience_allowed", _allowed)
    c = FakeClient(['["打法"]', "综合：成交打法（见经验沉淀）"])
    r = await dr.research("讲讲打法", anthropic_client=c)
    assert "经验沉淀-回款打法-#3" in r.get("sources", [])       # 开通后经验片可用


async def test_价格红线_答案过filter(monkeypatch) -> None:
    _patch_search(monkeypatch, [{"source_name": "x", "chunk_idx": 0, "text": "内容"}])
    seen = {}
    import poc_pharma.shared.rx_filter as rxf
    monkeypatch.setattr(rxf, "filter_rx_price", lambda t, x: (seen.update(c=1) or t))
    await dr.research("问题", anthropic_client=FakeClient(['["q"]', "答案"]))
    assert seen.get("c") == 1


async def test_锁被占_提示(monkeypatch) -> None:
    async def _busy(s):
        return False
    monkeypatch.setattr(dr, "_lock", _busy)
    r = await dr.research("问题", anthropic_client=FakeClient(["x"]))
    assert "note" in r


async def test_空问题_报错() -> None:
    r = await dr.research("  ", anthropic_client=FakeClient(["x"]))
    assert "error" in r


def test_工具已挂4个agent() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS
    from poc_pharma.agents.client.tool_runner import TOOL_DISPATCH as CD
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS
    from poc_pharma.agents.cockpit.tool_runner import TOOL_DISPATCH as KD
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    from poc_pharma.agents.sales.tool_runner import TOOL_DISPATCH as SD
    from poc_pharma.agents.secretary.tool_runner import _TOOL_FUNCS, SECRETARY_TOOLS
    for tools, disp in ((SALES_TOOLS, SD), (CLIENT_TOOLS, CD), (COCKPIT_TOOLS, KD)):
        assert "deep_research" in {t["name"] for t in tools} and "deep_research" in disp
    assert "deep_research" in {t["name"] for t in SECRETARY_TOOLS} and "deep_research" in _TOOL_FUNCS


def test_工具已登记RBAC_四角色可用() -> None:
    from poc_pharma.shared import rbac
    for role in ("sales", "ops", "manager"):
        assert "deep_research" in rbac.ROLE_TOOLS[role]


async def test_包装_无会话仍查公司库(monkeypatch) -> None:
    """第13轮红⑤后新契约：无会话 ≠ 报错——公司知识库(internal)永远在检索面里
    （原来只查会话 scope，公司库全落 internal → 聊天里深研永远「没找到资料」）。"""
    from poc_pharma.shared import deep_research as dr
    got = {}

    async def _research(query, scope="internal", **kw):
        got["scope"] = scope
        return {"answer": "ok"}
    monkeypatch.setattr(dr, "research", _research)
    r = await dr.deep_research_tool("问题", chat_id="")
    assert "error" not in r and got["scope"].startswith("internal")


async def test_防幻觉_无出处金额_加软提示(monkeypatch) -> None:
    """第3道防幻觉：综合答案里冒出原文没有的金额→尾部软提示(不拦不改写)。"""
    _patch_search(monkeypatch, [
        {"source_name": "合作政策.md", "chunk_idx": 0, "text": "支持月结、隔日达、专属客服"}])
    # LLM 综合时编了个原文里没有的 ¥888
    c = FakeClient(['["合作政策"]', "合作很灵活，起订门槛约 ¥888（见合作政策）"])
    r = await dr.research("合作政策综合讲讲", anthropic_client=c)
    assert "以原始资料为准" in r["answer"]   # 无出处金额→软提示


async def test_防幻觉_金额有出处_不加提示(monkeypatch) -> None:
    """金额在原文里能找到出处→不加软提示(不误报)。"""
    _patch_search(monkeypatch, [
        {"source_name": "合作政策.md", "chunk_idx": 0, "text": "起订门槛 ¥5000，满额包邮"}])
    c = FakeClient(['["合作政策"]', "起订 ¥5000（见合作政策）"])
    r = await dr.research("起订多少", anthropic_client=c)
    assert "以原始资料为准" not in r["answer"]


def test_provenance_登记deep_research() -> None:
    """Agent 调深度研究后能标「📊 数据来源」(provenance 认得 deep_research)。"""
    from poc_pharma.shared.provenance import source_line
    assert "深度研究" in source_line({"deep_research"})


async def test_价格红线_片含Rx名加价_答案被兜掉(monkeypatch) -> None:
    """深度研究价格红线:任一检索片含处方药名+价格→综合答案里的价格被 filter_rx_price 兜掉。"""
    _patch_search(monkeypatch, [{"source_name": "x", "chunk_idx": 0, "text": "阿莫西林 出厂价 ¥30/盒"}])
    import poc_pharma.shared.kb_tool as kbt

    async def _names():
        return {"阿莫西林"}
    monkeypatch.setattr(kbt, "_rx_product_names", _names)
    # LLM 综合时吐了价格 → 应被价格红线兜掉
    r = await dr.research("阿莫西林多少钱", anthropic_client=FakeClient(['["阿莫西林价格"]', "阿莫西林出厂价是 ¥30/盒哦"]))
    assert "30" not in r["answer"]    # 价格被兜掉，绝不外泄
