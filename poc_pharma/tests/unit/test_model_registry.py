"""按企业选模型框架（P3-b）测试。

只放行 Anthropic 系；effective_model 空→兜底默认(行为不变)；resolve 失败→None(兜底)。
价格红线正交：换模型不碰价格逻辑。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from poc_pharma.shared import model_registry as mr


def test_catalog_and_assignable():
    cat = mr.catalog()
    keys = {m["key"] for m in cat}
    assert {"opus", "sonnet", "haiku", "deepseek", "qwen", "chatgpt", "gemini"} <= keys
    assert mr.is_assignable("opus") is True           # Anthropic=放行
    assert mr.is_assignable("deepseek") is False       # 未接入=不可指派
    assert mr.is_assignable("nope") is False
    assert mr.model_id_of("sonnet") == "claude-sonnet-4-6"
    assert mr.model_id_of("deepseek") is None          # 未接入→None
    assert mr.model_id_of("opus") == "claude-opus-4-8"


def test_effective_model_default_when_unset():
    mr.current_model.set("")
    assert mr.effective_model("claude-opus-4-8") == "claude-opus-4-8"   # 空→兜底默认
    mr.current_model.set("claude-sonnet-4-6")
    assert mr.effective_model("claude-opus-4-8") == "claude-sonnet-4-6"  # 设了→用它
    mr.current_model.set("")                            # 还原


async def test_resolve_for_operator(monkeypatch):
    assert await mr.resolve_for_operator("") is None    # 无 operator

    class _Conn:
        def __init__(self, key):
            self.key = key

        async def fetchval(self, *a, **k):
            return self.key

    @asynccontextmanager
    async def conn_with(key):
        yield _Conn(key)

    import poc_pharma.db.db_client as db_client
    # 企业指派 sonnet → 解析出真实 id
    monkeypatch.setattr(db_client, "get_connection", lambda: conn_with("sonnet"))
    assert await mr.resolve_for_operator("ou_x") == "claude-sonnet-4-6"
    # 企业指派未接入模型 → None(兜底默认)
    monkeypatch.setattr(db_client, "get_connection", lambda: conn_with("deepseek"))
    assert await mr.resolve_for_operator("ou_x") is None
    # 未指派(空) → None
    monkeypatch.setattr(db_client, "get_connection", lambda: conn_with(None))
    assert await mr.resolve_for_operator("ou_x") is None


async def test_set_request_model_failopen(monkeypatch):
    async def boom(_):
        raise RuntimeError("db down")
    monkeypatch.setattr(mr, "resolve_for_operator", boom)
    await mr.set_request_model("ou_x")                  # 解析炸 → 不抛
    assert mr.current_model.get("") == ""               # 设空=兜底默认


# ── 按模型成本表（计积分的基础）──
def test_cost_per_mtok_by_model(monkeypatch):
    for fam in ("OPUS", "SONNET", "HAIKU"):
        for k in ("IN", "OUT", "CACHE"):
            monkeypatch.delenv(f"MODEL_COST_{fam}_{k}", raising=False)
    # 真实 model_id（带后缀也认得家族）——改官方价：4.8=5/25（原 15/75 是老 Opus 4 价）
    assert mr.cost_per_mtok("claude-opus-4-8[1m]")[:2] == (5.0, 25.0)
    assert mr.cost_per_mtok("claude-sonnet-4-6")[:2] == (3.0, 15.0)
    assert mr.cost_per_mtok("claude-haiku-4-5-20251001")[:2] == (1.0, 5.0)
    # 输出比输入贵；Opus 比 Haiku 贵
    ci, co, _ = mr.cost_per_mtok("claude-opus-4-8")
    assert co > ci
    assert mr.cost_per_mtok("opus")[1] > mr.cost_per_mtok("haiku")[1]
    # 未知模型 → 按最贵档（独立兜底档·不再跟着 opus 降价）算，绝不少收
    assert mr.cost_per_mtok("某未知模型")[:2] == (15.0, 75.0)
    # env 可覆盖
    monkeypatch.setenv("MODEL_COST_OPUS_OUT", "80")
    assert mr.cost_per_mtok("claude-opus-4-8")[1] == 80.0
