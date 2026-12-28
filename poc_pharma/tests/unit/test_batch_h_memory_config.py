"""行为锁（借鉴 F2/config）：记忆引用闭环 / origins map /开关清除回未表态 / debug-config。"""
from __future__ import annotations

import pathlib

import pytest

from poc_pharma.shared import runtime_flags

_ROOT = pathlib.Path(__file__).resolve().parents[2]


# ---------- F2 记忆引用闭环 ----------

async def test_f2_标题出现在回复_记引用(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import team_assets as ta
    from poc_pharma.shared import memory_usage as mu

    mu._RECENT.clear()
    monkeypatch.setattr(mu, "_operator", lambda: "ou_boss")   # 无 operator=宁可少计
    marked: list[list[int]] = []

    async def fake_mark(ids: list[int]) -> int:
        marked.append(ids)
        return len(ids)
    monkeypatch.setattr(ta, "mark_cited_db", fake_mark)
    mu.note_hits([(7, "连锁客户报价模板"), (8, "复购跟进话术")])
    n = await mu.flush_citations("这份我参考了连锁客户报价模板改的，您过目。")
    assert n == 1 and marked == [[7]]


async def test_f2_没引用不记_短标题不参与(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import team_assets as ta
    from poc_pharma.shared import memory_usage as mu

    mu._RECENT.clear()
    monkeypatch.setattr(mu, "_operator", lambda: "ou_boss")

    async def boom(ids: list[int]) -> int:
        raise AssertionError("没引用不该回写")
    monkeypatch.setattr(ta, "mark_cited_db", boom)
    mu.note_hits([(7, "连锁客户报价模板"), (9, "模板")])   # "模板" <4 字=通用词不参与
    assert await mu.flush_citations("好的，这就发您一份模板。") == 0


async def test_f2_回写失败_failopen(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import team_assets as ta
    from poc_pharma.shared import memory_usage as mu

    mu._RECENT.clear()
    monkeypatch.setattr(mu, "_operator", lambda: "ou_boss")

    async def boom(ids: list[int]) -> int:
        raise RuntimeError("db down")
    monkeypatch.setattr(ta, "mark_cited_db", boom)
    mu.note_hits([(7, "连锁客户报价模板")])
    assert await mu.flush_citations("参考连锁客户报价模板。") == 0   # 绝不抛、绝不反噬回复


async def test_f2_无operator_宁可少计(monkeypatch: pytest.MonkeyPatch) -> None:
    """operator 空时环里是所有人的候选——匹配一切=跨会话错记，必须直接放弃。"""
    from poc_pharma.db import team_assets as ta
    from poc_pharma.shared import memory_usage as mu

    mu._RECENT.clear()
    monkeypatch.setattr(mu, "_operator", lambda: "")

    async def boom(ids: list[int]) -> int:
        raise AssertionError("无 operator 不许回写")
    monkeypatch.setattr(ta, "mark_cited_db", boom)
    mu._RECENT.append((__import__("time").time(), "ou_other", 7, "连锁客户报价模板"))
    assert await mu.flush_citations("参考连锁客户报价模板。") == 0
    assert len(mu._RECENT) == 1   # 别人的候选不被消费


def test_f2_排序引用优先_源码锁() -> None:
    src = (_ROOT / "db" / "team_assets.py").read_text()
    assert "ORDER BY cited_count DESC, use_count DESC" in src, "检索排序须引用信号优先"
    assert "cited_count INTEGER NOT NULL DEFAULT 0" in src


def test_f2_两端接线_源码锁() -> None:
    tool = (_ROOT / "shared" / "team_asset_tool.py").read_text()
    assert "note_hits(" in tool, "检索侧未登记命中"
    base = (_ROOT / "shared" / "service_base.py").read_text()
    assert base.count("flush_citations(") == 2, "回复出口须两处对账（/ask + 流式终帧）"


# ---------- 配置层：origins map + 清除语义 ----------

class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict = {}
        self.h: dict = {}

    async def set(self, k, v, **kw):  # noqa: ANN001, ANN003
        self.kv[k] = v
        return True

    async def get(self, k):  # noqa: ANN001
        return self.kv.get(k)

    async def delete(self, k):  # noqa: ANN001
        self.kv.pop(k, None)
        return 1

    async def hset(self, k, f, v):  # noqa: ANN001
        self.h.setdefault(k, {})[f] = v
        return 1

    async def hdel(self, k, f):  # noqa: ANN001
        self.h.get(k, {}).pop(f, None)
        return 1


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch):
    runtime_flags._CACHE.clear()
    runtime_flags._ECACHE.clear()
    fr = _FakeRedis()

    async def _gr():
        return fr
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    for k in runtime_flags.TOGGLEABLE:
        monkeypatch.delenv(k, raising=False)
    yield fr
    runtime_flags._CACHE.clear()
    runtime_flags._ECACHE.clear()


async def test_h_清除全局表态_回落env(fake, monkeypatch: pytest.MonkeyPatch) -> None:
    await runtime_flags.set_flag("FF_RBAC", True)
    assert runtime_flags.is_on("FF_RBAC") is True
    monkeypatch.setenv("FF_RBAC", "0")
    r = await runtime_flags.set_flag("FF_RBAC", None)   # 清除表态
    assert r.get("cleared") is True
    assert runtime_flags.is_on("FF_RBAC") is False      # 由 env 层接管
    assert "settings:ff_rbac" not in fake.kv            # Redis 键真删了


async def test_h_清除企业表态(fake) -> None:
    await runtime_flags.set_flag("FF_REVIEWER", True, eid=14)
    assert runtime_flags._ECACHE.get((14, "FF_REVIEWER")) is True
    await runtime_flags.set_flag("FF_REVIEWER", None, eid=14)
    assert (14, "FF_REVIEWER") not in runtime_flags._ECACHE
    assert fake.h.get("settings:ent:14", {}).get("FF_REVIEWER") is None


async def test_h_origin四层判定(fake, monkeypatch: pytest.MonkeyPatch) -> None:
    assert runtime_flags.origin("FF_RBAC") == "default"
    monkeypatch.setenv("FF_RBAC", "1")
    assert runtime_flags.origin("FF_RBAC") == "env"
    await runtime_flags.set_flag("FF_RBAC", False)
    assert runtime_flags.origin("FF_RBAC") == "global"
    await runtime_flags.set_flag("FF_RBAC", True, eid=5)
    assert runtime_flags.origin("FF_RBAC", eid=5) == "enterprise"
    assert runtime_flags.origin("FF_RBAC", eid=6) == "global"   # 别家不受影响


async def test_h_explain含各层与来源(fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_CHAT_BOUNDARY", "1")
    await runtime_flags.set_flag("FF_RBAC", True)
    m = runtime_flags.explain()
    assert m["FF_RBAC"]["source"] == "global" and m["FF_RBAC"]["on"] is True
    assert m["FF_CHAT_BOUNDARY"]["source"] == "env" and m["FF_CHAT_BOUNDARY"]["on"] is True
    assert m["FF_LOOSE_ENDS"]["source"] == "default" and m["FF_LOOSE_ENDS"]["on"] is True
    assert set(m["FF_RBAC"]["layers"]) == {"enterprise", "global", "env", "default"}


async def test_h_写全局时企业覆盖诚实警告(fake) -> None:
    await runtime_flags.set_flag("FF_REVIEWER", True, eid=14)
    await runtime_flags.set_flag("FF_REVIEWER", False, eid=15)
    assert runtime_flags.shadowing_enterprises("FF_REVIEWER") == [14, 15]
    src = (_ROOT / "dashboard_api.py").read_text()
    assert "shadowed_by_enterprises" in src, "写全局键须诚实告知被企业覆盖层压住"


async def test_h_debug_config端点(fake) -> None:
    from poc_pharma import dashboard_api as da

    out = await da.debug_config(user={"role": "boss", "enterprise_id": None})
    # 时间戳在同一端点追加 flag_changes/prompt_version/secret_ages → 改为超集断言
    assert {"flags", "layer_order", "notes"} <= set(out)
    assert out["layer_order"] == ["enterprise", "global", "env", "default"]
    assert "FF_REVIEWER" in out["flags"]
