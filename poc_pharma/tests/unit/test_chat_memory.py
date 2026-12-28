"""对话记忆（路标A）测试：顺序/截断/fail-open/杀开关/多轮价格红线。"""

from __future__ import annotations

import json

from poc_pharma.shared import chat_memory
from poc_pharma.shared.rx_filter import _RX_SAFE_REPLY, filter_rx_price


class FakeRedis:
    """够用的 LPUSH/LRANGE/LTRIM/EXPIRE 假 Redis。"""

    def __init__(self):
        self.lists: dict[str, list[str]] = {}

    async def lpush(self, key, *vals):
        # 真 Redis LPUSH 多值=依次插头（后值最终在最前）——与新契约(单命令原子写一问一答)对齐
        for v in vals:
            self.lists.setdefault(key, []).insert(0, v)

    async def lrange(self, key, start, stop):
        return self.lists.get(key, [])[start: stop + 1]

    async def ltrim(self, key, start, stop):
        self.lists[key] = self.lists.get(key, [])[start: stop + 1]

    async def expire(self, key, ttl):
        pass


async def _wire(monkeypatch):
    fake = FakeRedis()

    async def _get():
        return fake

    monkeypatch.setattr(chat_memory, "_get_redis", _get)
    monkeypatch.setenv("FF_CHAT_MEMORY", "1")  # conftest 全局默认关，本专测显式开
    return fake


async def test_记一轮取一轮_顺序正确(monkeypatch):
    await _wire(monkeypatch)
    await chat_memory.append("sales", "oc_1", "查维生素C", "维生素C 三款……")
    await chat_memory.append("sales", "oc_1", "第一款多少钱", "出厂价 ¥12")
    hist = await chat_memory.get_history("sales", "oc_1")
    assert [h["role"] for h in hist] == ["user", "assistant", "user", "assistant"]
    assert hist[0]["content"] == "查维生素C"
    assert hist[-1]["content"] == "出厂价 ¥12"


async def test_超出N轮只留最近N轮且单条截断(monkeypatch):
    from poc_pharma.shared import runtime_flags
    monkeypatch.setenv("FF_CONTEXT_SQUEEZE", "0")   # 默认开→显式关，只验 N 轮截断本身
    runtime_flags._CACHE.pop("FF_CONTEXT_SQUEEZE", None)
    await _wire(monkeypatch)
    total = chat_memory.MAX_TURNS + 4  # 比上限多 4 轮，验证只留最近 N 轮
    for i in range(total):
        await chat_memory.append("sales", "oc_2", f"问{i}", "答" * 5000)
    hist = await chat_memory.get_history("sales", "oc_2")
    assert len(hist) == chat_memory.MAX_TURNS * 2
    assert hist[0]["content"] == f"问{total - chat_memory.MAX_TURNS}"  # 最老的是第 N 轮前
    assert all(len(h["content"]) <= 2000 for h in hist)


async def test_redis挂_fail_open(monkeypatch):
    async def _boom():
        raise ConnectionError("redis down")

    monkeypatch.setattr(chat_memory, "_get_redis", _boom)
    assert await chat_memory.get_history("sales", "oc_3") == []
    await chat_memory.append("sales", "oc_3", "你好", "嗨")  # 不抛


async def test_杀开关_FF关闭即无记忆(monkeypatch):
    fake = await _wire(monkeypatch)
    monkeypatch.setenv("FF_CHAT_MEMORY", "0")
    await chat_memory.append("sales", "oc_4", "你好", "嗨")
    assert fake.lists == {}
    assert await chat_memory.get_history("sales", "oc_4") == []


async def test_无chat_id_不存不取(monkeypatch):
    fake = await _wire(monkeypatch)
    await chat_memory.append("sales", None, "你好", "嗨")
    assert fake.lists == {}
    assert await chat_memory.get_history("sales", None) == []


async def test_多轮价格红线_历史只可能含合规话术_新轮照样被过滤(monkeypatch):
    """第一轮问处方药→存进历史的是过滤后合规话术（无价格）；
    第二轮追问"多少钱"→即使 LLM 借历史上下文吐价、工具带处方药标记 → 仍被末轮过滤替换。"""
    await _wire(monkeypatch)
    round1 = filter_rx_price("阿莫西林出厂价 ¥30", "is_prescription ...")
    assert round1 == _RX_SAFE_REPLY  # 入库前已是合规话术
    await chat_memory.append("sales", "oc_rx", "阿莫西林多少钱", round1)
    hist = await chat_memory.get_history("sales", "oc_rx")
    blob = json.dumps(hist, ensure_ascii=False)
    assert "¥30" not in blob and "30" not in blob.replace("订单", "")  # 历史零价格
    # 第二轮：模拟 LLM 借上下文吐价 → 末轮过滤仍兜住
    round2 = filter_rx_price("它出厂价是 ¥30 哦", "compliance_note ...")
    assert round2 == _RX_SAFE_REPLY


async def test_空回复整对跳过_不进历史(monkeypatch):
    """毒历史根治：assistant 为空 → 整对不入库（空 assistant 会让后续调用 400 必败）。"""
    fake = await _wire(monkeypatch)
    await chat_memory.append("client", "oc_p1", "客户分析呢?", "")
    await chat_memory.append("client", "oc_p1", "客户分析呢?", "   ")
    assert fake.lists == {}  # 一条都没存
    assert await chat_memory.get_history("client", "oc_p1") == []


async def test_历史角色交替消毒_半截对被修复(monkeypatch):
    """历史里混入半截对（旧数据空回复被滤掉后剩单边 user）→ 读取时强制修复交替。"""
    fake = await _wire(monkeypatch)
    key = chat_memory._key("client", "oc_p2")
    # 手工构造受污染历史（新→旧）：[user悬空, assistant2, user2, user1(半截,assistant1曾为空被滤)]
    for item in [
        {"role": "user", "content": "悬空提问"},
        {"role": "assistant", "content": "答2"},
        {"role": "user", "content": "问2"},
        {"role": "user", "content": "问1"},
    ]:
        fake.lists.setdefault(key, []).append(json.dumps(item, ensure_ascii=False))
    hist = await chat_memory.get_history("client", "oc_p2")
    roles = [h["role"] for h in hist]
    # 必须 user 开头、assistant 结尾、严格交替（悬空 user 被丢弃）
    assert roles and roles[0] == "user" and roles[-1] == "assistant"
    assert all(roles[i] != roles[i + 1] for i in range(len(roles) - 1))


async def test_append同时写永久底账(monkeypatch):
    """append 这唯一咽喉里，热缓存(Redis)之外还把同一轮写进永久底账(conversation_store)。"""
    await _wire(monkeypatch)
    seen = {}

    async def _fake_record(agent, chat_id, u, a):
        seen.update(agent=agent, chat_id=chat_id, u=u, a=a)

    import poc_pharma.db.conversation_store as cstore
    monkeypatch.setattr(cstore, "record_turn", _fake_record)
    await chat_memory.append("sales", "oc_dual", "在吗", "在的")
    assert seen == {"agent": "sales", "chat_id": "oc_dual", "u": "在吗", "a": "在的"}


async def test_底账写失败不影响热缓存(monkeypatch):
    """底账写炸了也绝不拖累 Redis 热缓存与回复（fire-and-forget）。"""
    await _wire(monkeypatch)

    async def _boom(*a, **k):
        raise RuntimeError("db down")

    import poc_pharma.db.conversation_store as cstore
    monkeypatch.setattr(cstore, "record_turn", _boom)
    await chat_memory.append("sales", "oc_dual2", "在吗", "在的")  # 不抛
    hist = await chat_memory.get_history("sales", "oc_dual2")
    assert [h["role"] for h in hist] == ["user", "assistant"]  # 热缓存照常


async def test_四Agent记忆按身份隔离_同一会话绝不串号(monkeypatch):
    """红线：问 Atlas 绝不能翻出 Aria 的记忆。键=chat_mem:{agent}:{chat_id}，按身份硬隔离。"""
    await _wire(monkeypatch)
    await chat_memory.append("sales", "oc_same", "查维生素C片", "三款价格……")
    await chat_memory.append("cockpit", "oc_same", "库存情况", "处方药告急……")
    sales_hist = await chat_memory.get_history("sales", "oc_same")
    cockpit_hist = await chat_memory.get_history("cockpit", "oc_same")
    client_hist = await chat_memory.get_history("client", "oc_same")
    assert "维生素C片" in sales_hist[0]["content"] and "库存" not in str(sales_hist)
    assert "库存情况" in cockpit_hist[0]["content"] and "维生素C" not in str(cockpit_hist)
    assert client_hist == []  # 没聊过的就是空，不借别人的记忆
