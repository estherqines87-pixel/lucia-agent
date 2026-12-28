"""D2 语义缓存测试：五道准入/双闸命中/严格失效/fail-open。全 mock 零网络零真嵌入。"""

from __future__ import annotations

import pytest

from poc_pharma.shared import (
    kb_tool,  # noqa: F401 - 先加载好：_wire 会换掉嵌入模块，它若在那时第一次加载会失败，准入判断就一律不缓存
)
from poc_pharma.shared import semantic_cache as sc
from poc_pharma.shared.rx_filter import _RX_SAFE_REPLY


@pytest.fixture(autouse=True)
def _as_system():
    """起缓存按「看不看得到出厂价」分档：本文件的旧用例按系统调用（无发起人）跑，防别的用例遗留的 operator 把这里切到员工档（
    键多一个 :s 后缀）。"""
    from poc_pharma.shared.operator_context import current_operator, current_web_uid
    t1, t2 = current_operator.set(""), current_web_uid.set("")
    yield
    current_operator.reset(t1)
    current_web_uid.reset(t2)


class FakeRedis:
    def __init__(self):
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v):
        self.kv[k] = str(v)

    async def incr(self, k):
        self.kv[k] = str(int(self.kv.get(k, "0")) + 1)
        return int(self.kv[k])

    async def hget(self, k, f):
        return self.hashes.get(k, {}).get(f)

    async def hgetall(self, k):
        return dict(self.hashes.get(k, {}))

    async def hset(self, k, f, v):
        self.hashes.setdefault(k, {})[f] = v

    async def hlen(self, k):
        return len(self.hashes.get(k, {}))

    async def delete(self, k):
        self.hashes.pop(k, None)

    async def expire(self, k, ttl):
        pass


def _wire(monkeypatch, vec=None):
    fake = FakeRedis()

    async def _get():
        return fake

    monkeypatch.setattr(sc, "_get_redis", _get)
    monkeypatch.setenv("FF_SEMCACHE", "1")  # conftest 默认关，专测显式开
    # 假嵌入：按问题里是否含「价」给不同向量（可控相似度）
    def fake_embed(q):
        return vec if vec is not None else [1.0, 0.0, 0.0]

    monkeypatch.setattr("poc_pharma.shared.embeddings.embed_query", fake_embed, raising=False)
    import sys
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.embeddings",
                        type(sys)("fake_embeddings"))
    sys.modules["poc_pharma.shared.embeddings"].embed_query = fake_embed
    return fake


_GOOD_REPLY = "库里查到 3 款维生素C片，价格如下：出厂 ¥37.36 零售 ¥67.25。—— 销售助理 Aria"


async def test_准入_纯查价合规回复才缓存(monkeypatch):
    _wire(monkeypatch)
    assert await sc.put("sales", "维生素C片多少钱", _GOOD_REPLY, {"query_product"}) is True
    # 工具组合不纯 → 拒
    assert await sc.put("sales", "出个报价单", _GOOD_REPLY,
                        {"query_product", "generate_quotation"}) is False
    # 处方药合规话术 → 拒
    assert await sc.put("sales", "阿莫西林多少钱", _RX_SAFE_REPLY, {"query_product"}) is False
    # 兜底文案 → 拒
    assert await sc.put("sales", "维生素C片多少钱",
                        "抱歉，刚才有点忙没接住您的消息，请再发一次，我马上为您处理～",
                        {"query_product"}) is False
    # 提不出品名 → 拒（上下文相关性强）
    assert await sc.put("sales", "2", _GOOD_REPLY, {"query_product"}) is False


async def test_命中_精确归一化哈希(monkeypatch):
    _wire(monkeypatch)
    await sc.put("sales", "维生素C片多少钱", _GOOD_REPLY, {"query_product"})
    assert await sc.get("sales", "维生素C片多少钱？") == _GOOD_REPLY  # 标点归一化也命中
    assert await sc.get("cockpit", "维生素C片多少钱") is None  # 跨 agent 不串


async def test_命中_语义相似但品名不同_一票否决(monkeypatch):
    _wire(monkeypatch)
    await sc.put("sales", "维生素C片多少钱", _GOOD_REPLY, {"query_product"})
    # 向量完全相同（相似度 1.0）但品名提取不同 → 拒绝命中（防维C/维生素C级误命中）
    assert await sc.get("sales", "维C银翘片多少钱") is None


async def test_严格失效_版本一跳全部作废(monkeypatch):
    fake = _wire(monkeypatch)
    await sc.put("sales", "维生素C片多少钱", _GOOD_REPLY, {"query_product"})
    assert await sc.get("sales", "维生素C片多少钱") == _GOOD_REPLY
    # 价格一变 → bump_version → 旧缓存永不再命中
    async def _get():
        return fake
    v = await sc.bump_version()
    assert v == "1" or v.isdigit()
    assert await sc.get("sales", "维生素C片多少钱") is None


async def test_杀开关与failopen(monkeypatch):
    _wire(monkeypatch)
    monkeypatch.setenv("FF_SEMCACHE", "0")
    assert await sc.put("sales", "维生素C片多少钱", _GOOD_REPLY, {"query_product"}) is False
    assert await sc.get("sales", "维生素C片多少钱") is None
    monkeypatch.setenv("FF_SEMCACHE", "1")

    async def boom():
        raise ConnectionError("redis down")

    monkeypatch.setattr(sc, "_get_redis", boom)
    assert await sc.get("sales", "维生素C片多少钱") is None  # fail-open 当无缓存
    assert await sc.put("sales", "维生素C片多少钱", _GOOD_REPLY, {"query_product"}) is False


async def test_条目封顶_整体清空重积累(monkeypatch):
    fake = _wire(monkeypatch)
    monkeypatch.setattr(sc, "MAX_ENTRIES", 1)
    await sc.put("sales", "维生素C片多少钱", _GOOD_REPLY, {"query_product"})
    await sc.put("sales", "钙片多少钱", "钙片三款，零售 ¥30.80 起。—— 销售助理 Aria", {"query_product"})
    ver = await sc.current_version(fake)
    assert len(fake.hashes.get(f"semcache:sales:{ver}", {})) == 1  # 清空后只剩新条目
