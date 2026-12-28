"""数据值实时翻译（auto_translate）单测：_needs 过滤 / 缓存命中不调 LLM / 未命中调 LLM 并缓存 / fail-open。"""
import poc_pharma.shared.auto_translate as at


class _FakeRedis:
    def __init__(self) -> None:
        self.d: dict = {}

    async def mget(self, keys):
        return [self.d.get(k) for k in keys]

    def pipeline(self):
        return self

    def set(self, k, v, ex=None):
        self.d[k] = v
        return self

    async def execute(self):
        return None


def test_needs():
    assert at._needs("成都安康")          # 含中文
    assert not at._needs("Chengdu")       # 纯英文不译
    assert not at._needs("")              # 空
    assert not at._needs("12345")         # 纯数字
    assert not at._needs("好" * 200)       # 超长不译


async def test_cache_hit_skips_llm(monkeypatch):
    fake = _FakeRedis()
    fake.d[at._key("成都安康", "en")] = "Chengdu Ankang"

    async def gr():
        return fake

    called = {"v": False}

    async def no_llm(texts, to):
        called["v"] = True
        return {}

    monkeypatch.setattr(at, "_get_redis", gr)
    monkeypatch.setattr(at, "_llm_translate", no_llm)
    out = await at.translate_batch(["成都安康"], "en")
    assert out["成都安康"] == "Chengdu Ankang"
    assert called["v"] is False          # 缓存命中 → 不调 LLM


async def test_miss_calls_llm_and_caches(monkeypatch):
    fake = _FakeRedis()

    async def gr():
        return fake

    async def fake_llm(texts, to):
        return {t: t + "_EN" for t in texts}

    monkeypatch.setattr(at, "_get_redis", gr)
    monkeypatch.setattr(at, "_llm_translate", fake_llm)
    out = await at.translate_batch(["济世堂"], "en")
    assert out["济世堂"] == "济世堂_EN"
    assert fake.d.get(at._key("济世堂", "en")) == "济世堂_EN"   # 译完写缓存


async def test_fail_open_returns_original(monkeypatch):
    fake = _FakeRedis()

    async def gr():
        return fake

    async def empty_llm(texts, to):       # LLM 失败 → 返回空
        return {}

    monkeypatch.setattr(at, "_get_redis", gr)
    monkeypatch.setattr(at, "_llm_translate", empty_llm)
    out = await at.translate_batch(["示例连锁药店J"], "en")
    assert out["示例连锁药店J"] == "示例连锁药店J"   # fail-open 回退原文
