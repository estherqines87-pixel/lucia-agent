# ruff: noqa: N802
"""快速判断·老板面板三件行为锁。

① 红线品类建议 GET /api/dashboard/redline/suggest：add≥0.80 / skip≥0.90 / 其余 unsure（只往严里）·
   只建议不落库·24h 缓存·没 key/出错=全 unsure；
② 快速判断统计 GET /api/dashboard/judge/stats：judge.ask 计数（成功失败都记·disabled 不记）·
   落点目录与 FF_JEV_<SLOT> 白名单一一对应·顾客面不出模型名/供应商；
③ 知识库自测判题：期望来源未进 top_k 时快速判断「能答」才算命中，拿不准逐字节走原路·judge_used 计数。
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import re

import pytest

from poc_pharma import dashboard_api
from poc_pharma.shared import judge, judge_slots, runtime_flags

ROOT = pathlib.Path(__file__).resolve().parents[3]
_FORBIDDEN = ("jev", "typesafe", "token", "opus", "sonnet", "haiku", "claude", "模型")


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.h: dict[str, dict[str, int]] = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=False):
        if nx and k in self.kv:
            return False
        self.kv[k] = v
        return True

    async def hincrby(self, k, f, n):
        d = self.h.setdefault(k, {})
        d[f] = d.get(f, 0) + int(n)
        return d[f]

    async def expire(self, k, ttl):
        return True

    async def hgetall(self, k):
        return {f: str(v) for f, v in self.h.get(k, {}).items()}


def _resp(answers: dict, tokens: int = 100) -> dict:
    return {"answers": answers, "usage": {"input_tokens": tokens, "output_tokens": 0}}


def _choice(label: str, p: float) -> dict:
    other = "skip" if label == "add" else "add"
    return {"type": "choice", "choice": label, "probabilities": {label: p, other: 1 - p},
            "confidence": 0.9}


@pytest.fixture
def fake_redis(monkeypatch):
    fr = FakeRedis()

    async def _gr():
        return fr
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    return fr


@pytest.fixture
def jev_on(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-test-key")
    monkeypatch.delenv("FF_JEV", raising=False)
    for f in runtime_flags._JEV_SLOT_FLAGS:
        monkeypatch.delenv(f, raising=False)
        runtime_flags._CACHE.pop(f, None)
    yield


async def _drain() -> None:
    for _ in range(5):
        if not judge._STAT_TASKS:
            return
        await asyncio.gather(*list(judge._STAT_TASKS), return_exceptions=True)


# ── ① 红线建议·落点门槛 ─────────────────────────────────────────────────────────
async def test_redline_suggest_thresholds_only_stricter(jev_on, monkeypatch):
    async def post(payload, timeout):
        return _resp({"c0": _choice("add", 0.85), "c1": _choice("add", 0.75),
                      "c2": _choice("skip", 0.95), "c3": _choice("skip", 0.85)})
    monkeypatch.setattr(judge, "_post", post)
    got = await judge_slots.redline_suggest(["甲类", "乙类", "丙类", "丁类", "戊类"])
    assert got == {"甲类": "add", "乙类": "unsure", "丙类": "skip", "丁类": "unsure",
                   "戊类": "unsure"}   # 戊类没答 → unsure


async def test_redline_suggest_no_key_and_http_error_all_unsure(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)

    async def boom(*a, **k):
        raise AssertionError("no key must not call HTTP")
    monkeypatch.setattr(judge, "_post", boom)
    assert await judge_slots.redline_suggest(["甲", "乙"]) == {"甲": "unsure", "乙": "unsure"}
    monkeypatch.setenv("TYPESAFE_API_KEY", "k")

    async def bad(payload, timeout):
        raise RuntimeError("http 500")
    monkeypatch.setattr(judge, "_post", bad)
    assert await judge_slots.redline_suggest(["甲", "乙"]) == {"甲": "unsure", "乙": "unsure"}


async def test_redline_suggest_slot_flag_off(jev_on, monkeypatch):
    monkeypatch.setenv("FF_JEV_REDLINE_SUGGEST", "0")

    async def boom(*a, **k):
        raise AssertionError("slot off must not call HTTP")
    monkeypatch.setattr(judge, "_post", boom)
    assert await judge_slots.redline_suggest(["甲"]) == {"甲": "unsure"}


async def test_redline_suggest_batches(jev_on, monkeypatch):
    calls: list[int] = []

    async def post(payload, timeout):
        calls.append(len(payload["questions"]))
        return _resp({k: _choice("add", 0.9) for k in payload["questions"]})
    monkeypatch.setattr(judge, "_post", post)
    cats = [f"品类{i}" for i in range(45)]
    got = await judge_slots.redline_suggest(cats)
    assert calls == [30, 15] and set(got.values()) == {"add"}


# ── ① 红线建议·端点 ────────────────────────────────────────────────────────────
def _stub_scan(monkeypatch, names: list[str]) -> None:
    async def scan(eid=None):
        return {"unprotected": [{"name": n, "products": 3, "acked": False} for n in names]}
    monkeypatch.setattr("poc_pharma.shared.redline_health.scan", scan)


async def test_redline_suggest_endpoint_shape_and_cache(jev_on, fake_redis, monkeypatch):
    _stub_scan(monkeypatch, ["管制品", "日用品", "说不清"])
    n_post: list[int] = []

    async def post(payload, timeout):
        n_post.append(1)
        return _resp({"c0": _choice("add", 0.92), "c1": _choice("skip", 0.97),
                      "c2": _choice("add", 0.55)})
    monkeypatch.setattr(judge, "_post", post)
    out = await dashboard_api.redline_suggest(user={"role": "boss", "enterprise_id": 1})
    assert out["enabled"] is True
    assert [(i["category"], i["suggestion"]) for i in out["items"]] == [
        ("管制品", "add"), ("日用品", "skip"), ("说不清", "unsure")]
    assert all(isinstance(i["reason"], str) and i["reason"] for i in out["items"])
    low = json.dumps(out, ensure_ascii=False).lower()
    assert not any(w in low for w in _FORBIDDEN)
    # 第二次读缓存，不再判
    out2 = await dashboard_api.redline_suggest(user={"role": "boss", "enterprise_id": 1})
    assert out2 == out and len(n_post) == 1
    print("SAMPLE redline/suggest:", json.dumps(out, ensure_ascii=False))


async def test_redline_suggest_endpoint_disabled(fake_redis, monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    _stub_scan(monkeypatch, ["管制品"])
    out = await dashboard_api.redline_suggest(user={"role": "manager", "enterprise_id": 1})
    assert out["enabled"] is False
    assert out["items"][0]["suggestion"] == "unsure"


async def test_redline_suggest_never_writes_redline(jev_on, fake_redis, monkeypatch):
    """只建议不落库：端点源码不得调用任何加红线词/确认接口。"""
    import inspect
    src = inspect.getsource(dashboard_api.redline_suggest)
    for bad in ("add_term", "acknowledge", "remove_term", "set_level"):
        assert bad not in src


# ── ② 统计 + 落点目录 ──────────────────────────────────────────────────────────
async def test_ask_counts_success_and_failure_not_disabled(jev_on, fake_redis, monkeypatch):
    async def post(payload, timeout):
        return _resp({"q": {"type": "noul", "noul": 0.9}}, tokens=200)
    monkeypatch.setattr(judge, "_post", post)
    await judge.ask("x", {"q": judge.noul("y")}, slot="precheck")

    async def bad(payload, timeout):
        raise RuntimeError("http 500")
    monkeypatch.setattr(judge, "_post", bad)
    await judge.ask("x", {"q": judge.noul("y")}, slot="precheck")
    monkeypatch.setenv("FF_JEV_PRECHECK", "0")
    await judge.ask("x", {"q": judge.noul("y")}, slot="precheck")    # disabled → 不记
    await _drain()
    st = await judge.read_stats(judge.stats_bucket())
    assert st["calls"] == 2 and st["fails"] == 1 and st["in_tokens"] == 200


async def test_stats_bucket_single_vs_multi(monkeypatch):
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    assert judge.stats_bucket(7) == "all"
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    assert judge.stats_bucket(7) == "7"
    tok = runtime_flags._current_eid.set(9)
    try:
        assert judge.stats_bucket() == "9"
    finally:
        runtime_flags._current_eid.reset(tok)


class _Conn:
    def __init__(self, val: int) -> None:
        self.val = val
        self.sql: list[str] = []

    async def fetchval(self, sql, *a):
        self.sql.append(sql)
        return self.val


class _CM:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


async def test_judge_stats_no_calls_saved_pct_null(fake_redis, monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)

    def _boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(dashboard_api.db_client, "get_connection", _boom)
    out = await dashboard_api.judge_stats(user={"role": "boss", "enterprise_id": 1})
    assert out["enabled"] is False
    assert out["today"] == {"calls": 0, "avg_ms": 0, "points": 0, "saved_pct": None}


def test_slot_flags_toggleable_default_on():
    for f in runtime_flags._JEV_SLOT_FLAGS:
        assert f in runtime_flags.TOGGLEABLE and f in runtime_flags._DEFAULT_ON
    assert len(set(runtime_flags.TOGGLEABLE)) == len(runtime_flags.TOGGLEABLE)


def test_catalog_matches_flags_and_covers_every_slot_in_code():
    cat = [k for k, _l, _d in judge_slots.SLOT_CATALOG]
    assert len(cat) == len(set(cat))
    assert {f"FF_JEV_{k.upper()}" for k in cat} == set(runtime_flags._JEV_SLOT_FLAGS)
    used: set[str] = set()
    for p in (ROOT / "poc_pharma").rglob("*.py"):
        if "tests" in p.parts:
            continue
        s = p.read_text(encoding="utf-8")
        used |= set(re.findall(r'judge\.enabled\("([a-z_]+)"\)', s))
        used |= set(re.findall(r'slot="([a-z_]+)"', s))
    assert used, "源码扫描失效"
    assert used <= set(cat), f"有落点没进老板面板目录：{used - set(cat)}"
    for _k, label, desc in judge_slots.SLOT_CATALOG:
        low = (label + desc).lower()
        assert not any(w in low for w in _FORBIDDEN)


async def test_flag_toggle_via_set_flag_gates_slot(jev_on, fake_redis, monkeypatch):
    """老板经现有 POST /flags 关单个落点 → judge.enabled 立刻反映。"""
    r = await runtime_flags.set_flag("FF_JEV_RISK", False)
    try:
        assert r.get("ok") is True
        assert judge.enabled("risk") is False and judge.enabled("kb") is True
    finally:
        runtime_flags._CACHE.pop("FF_JEV_RISK", None)


# ── ③ 知识库自测判题 ────────────────────────────────────────────────────────────
def _stub_search(monkeypatch, hits_by_q: dict[str, list[dict]]):
    async def search(scope, q, top_k=3):
        return hits_by_q.get(q, [])
    monkeypatch.setattr("poc_pharma.shared.knowledge_base.search", search)


async def test_selftest_judge_only_hints_never_loosens_gate(jev_on, fake_redis, monkeypatch):
    from poc_pharma.shared import kb_self_test
    _stub_search(monkeypatch, {
        "q_hit": [{"source_name": "A", "text": "a"}],
        "q_yes": [{"source_name": "B", "text": "答案在这"}],
        "q_unsure": [{"source_name": "B", "text": "沾边"}],
        "q_no": [{"source_name": "B", "text": "无关"}],
    })
    seen: list[str] = []

    async def post(payload, timeout):
        q = payload["state"]["问题"]
        seen.append(q)
        p = {"q_yes": 0.95, "q_unsure": 0.5, "q_no": 0.02}[q]
        return _resp({"answerable": {"type": "noul", "noul": p}})
    monkeypatch.setattr(judge, "_post", post)
    qs = [{"q": "q_hit", "source": "A"}, {"q": "q_yes", "source": "A"},
          {"q": "q_unsure", "source": "A"}, {"q": "q_no", "source": "A"}]
    res = await kb_self_test.run_eval("internal", qs, top_k=3)
    assert "q_hit" not in seen                       # 名次命中不判
    # 快速判断只提示、不算命中：上线闸③读 recall，判断模型不许放宽上线门槛（只能更严）
    assert res["hit"] == 1 and res["recall"] == 0.25
    assert res["judge_used"] == 2 and res["judge_rescued"] == 1
    assert [m["q"] for m in res["misses"]] == ["q_yes", "q_unsure", "q_no"]


async def test_selftest_without_key_identical_to_before(monkeypatch):
    from poc_pharma.shared import kb_self_test
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    _stub_search(monkeypatch, {"q1": [{"source_name": "B", "text": "x"}]})
    res = await kb_self_test.run_eval("internal", [{"q": "q1", "source": "A"}], top_k=3)
    assert res["hit"] == 0 and res["recall"] == 0.0 and res["judge_used"] == 0
    assert res["misses"] == [{"q": "q1", "expected": "A", "got": ["B"]}]
    empty = await kb_self_test.run_eval("internal", [], top_k=3)
    assert empty["judge_used"] == 0
