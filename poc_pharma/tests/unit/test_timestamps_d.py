"""全系统时间戳 组行为锁：配置与运营「改了不知道谁、什么时候改的」。

D1 开关改动留痕 / D2 敏感词复核时间 / D3 产品口径带日期 / D4 提示词版本可观测 / D5 密钥年龄提醒。
铁律：价格红线判定集合语义零改动（源码锁）；一切留痕 fail-soft；密钥值绝不出现在任何输出。
"""
from __future__ import annotations

import importlib.util
import inspect
import json
import pathlib
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

import pytest

from poc_pharma.jinnang import jinnang_loader
from poc_pharma.jinnang import product_knowledge as pk
from poc_pharma.shared import clock, runtime_flags, secret_age
from poc_pharma.shared import redline_health as rh
from poc_pharma.shared import rx_categories as rx

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_REPO = _ROOT.parent


# ═══════════════════════ D1 开关改动留痕 ═══════════════════════

class _FakeRedis:
    """够 runtime_flags 用的最小 Redis：kv / hash / list。"""

    def __init__(self) -> None:
        self.kv: dict = {}
        self.h: dict = {}
        self.lists: dict[str, list[str]] = {}
        self.trims: list[tuple] = []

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

    async def hgetall(self, k):  # noqa: ANN001
        return dict(self.h.get(k, {}))

    async def scan_iter(self, match="*", count=100):  # noqa: ANN001
        for k in list(self.h):
            yield k

    async def lpush(self, k, v):  # noqa: ANN001
        self.lists.setdefault(k, []).insert(0, v)
        return len(self.lists[k])

    async def ltrim(self, k, a, b):  # noqa: ANN001
        self.trims.append((k, a, b))
        self.lists[k] = self.lists.get(k, [])[a:b + 1]
        return True

    async def lrange(self, k, a, b):  # noqa: ANN001
        return list(self.lists.get(k, []))[a:b + 1]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch):
    runtime_flags._CACHE.clear()
    runtime_flags._ECACHE.clear()
    runtime_flags._LAST_CHANGED.clear()
    fr = _FakeRedis()

    async def _gr():
        return fr
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    for k in runtime_flags.TOGGLEABLE:
        monkeypatch.delenv(k, raising=False)
    yield fr
    runtime_flags._CACHE.clear()
    runtime_flags._ECACHE.clear()
    runtime_flags._LAST_CHANGED.clear()


async def test_d1_set_flag_留痕_显式by优先(fake) -> None:
    await runtime_flags.set_flag("FF_RBAC", True, by="boss@acme")
    items = [json.loads(x) for x in fake.lists["settings:flag_log"]]
    assert len(items) == 1
    e = items[0]
    assert e["name"] == "FF_RBAC" and e["eid"] is None and e["old"] is None and e["new"] is True
    assert e["by"] == "boss@acme"
    assert e["ts"].startswith(clock.today_str())
    # 第二次改动：old 是上一次的值；最新在前
    await runtime_flags.set_flag("FF_RBAC", False, by="boss@acme")
    items = [json.loads(x) for x in fake.lists["settings:flag_log"]]
    assert items[0]["old"] is True and items[0]["new"] is False
    # 清除表态（on=None）也留痕：new=null
    await runtime_flags.set_flag("FF_RBAC", None, by="boss@acme")
    items = [json.loads(x) for x in fake.lists["settings:flag_log"]]
    assert items[0]["new"] is None and items[0]["old"] is False
    # 封顶 500：每次都 ltrim 0..499
    assert fake.trims and fake.trims[-1] == ("settings:flag_log", 0, 499)


async def test_d1_by_回落操作者上下文(fake) -> None:
    from poc_pharma.shared import operator_context as oc
    tok = oc.current_operator.set("ou_zhang")
    try:
        await runtime_flags.set_flag("FF_REVIEWER", False)
    finally:
        oc.current_operator.reset(tok)
    e = json.loads(fake.lists["settings:flag_log"][0])
    assert e["by"] == "ou_zhang"
    # 无任何上下文（定时任务）→ 空串，不编人
    await runtime_flags.set_flag("FF_REVIEWER", True)
    assert json.loads(fake.lists["settings:flag_log"][0])["by"] == ""


async def test_d1_flag_log_按企业隔离_最新在前(fake) -> None:
    await runtime_flags.set_flag("FF_RBAC", True, by="g1")
    await runtime_flags.set_flag("FF_REVIEWER", True, eid=14, by="e14")
    await runtime_flags.set_flag("FF_REVIEWER", False, eid=15, by="e15")
    await runtime_flags.set_flag("FF_RBAC", False, by="g2")
    g = await runtime_flags.flag_log(50)
    assert [x["by"] for x in g] == ["g2", "g1"]          # 全局视角看不到企业条目
    e14 = await runtime_flags.flag_log(50, eid=14)
    assert [x["by"] for x in e14] == ["e14"] and e14[0]["eid"] == 14   # 企业视角只看自己家
    assert await runtime_flags.flag_log(1) == [g[0]]     # limit 生效


async def test_d1_explain_带last_changed(fake) -> None:
    await runtime_flags.set_flag("FF_RBAC", True, by="boss@acme")
    ex = runtime_flags.explain()
    lc = ex["FF_RBAC"]["last_changed"]
    assert lc and lc["by"] == "boss@acme" and lc["ts"].startswith(clock.today_str())
    assert ex["FF_CHAT_BOUNDARY"]["last_changed"] is None   # 没人改过=null，不编
    # 企业视角：企业层改动比全局更近 → 取企业那条
    await runtime_flags.set_flag("FF_RBAC", False, eid=14, by="mgr14")
    assert runtime_flags.explain(eid=14)["FF_RBAC"]["last_changed"]["by"] == "mgr14"


async def test_d1_留痕失败不反噬开关(fake, monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*a, **k):  # noqa: ANN002, ANN003
        raise RuntimeError("redis list down")
    monkeypatch.setattr(fake, "lpush", boom)
    r = await runtime_flags.set_flag("FF_RBAC", True, by="x")
    assert r.get("ok") is True and runtime_flags.is_on("FF_RBAC") is True
    assert await runtime_flags.flag_log() == []           # 读也 fail-soft


async def test_d1_refresh_跨进程重建last_changed(fake) -> None:
    await runtime_flags.set_flag("FF_RBAC", True, by="boss@acme")
    runtime_flags._LAST_CHANGED.clear()                   # 模拟别的进程
    assert runtime_flags.explain()["FF_RBAC"]["last_changed"] is None
    await runtime_flags.refresh()
    assert runtime_flags.explain()["FF_RBAC"]["last_changed"]["by"] == "boss@acme"


def test_d1_面板端点显式传账号_源码锁() -> None:
    src = (_ROOT / "dashboard_api.py").read_text(encoding="utf-8")
    i = src.index("await runtime_flags.set_flag(")
    assert 'by=str(user.get("account", ""))' in src[i:i + 300], "面板开关端点须把当前账号显式传给留痕"


async def test_d1_debug_config_三个新字段(fake) -> None:
    from poc_pharma import dashboard_api as da
    await runtime_flags.set_flag("FF_RBAC", True, by="boss@acme")
    out = await da.debug_config(user={"role": "boss", "enterprise_id": None})
    assert out["flag_changes"] and out["flag_changes"][0]["by"] == "boss@acme"
    assert set(out["prompt_version"]) >= {"version", "signed_at", "age_days"}
    assert "TYPESAFE_API_KEY" in out["secret_ages"]
    assert out["flags"]["FF_RBAC"]["last_changed"]["by"] == "boss@acme"


# ═══════════════════════ D2 敏感词复核时间 ═══════════════════════

class _Conn:
    def __init__(self, *, fetch=None, execute=None):
        self._fetch = list(fetch or [])
        self._execute = list(execute or [])
        self.executed: list[tuple] = []

    async def execute(self, sql, *a):  # noqa: ANN001, ANN002
        self.executed.append((sql, a))
        if self._execute:
            r = self._execute.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        return "UPDATE 1"

    async def fetch(self, sql, *a):  # noqa: ANN001, ANN002
        if self._fetch:
            r = self._fetch.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        return []


def _patch_db(monkeypatch, conn) -> None:  # noqa: ANN001
    @asynccontextmanager
    async def fake():
        yield conn
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake)


async def _no_refresh(monkeypatch) -> None:  # noqa: ANN001
    async def _r():
        return None
    monkeypatch.setattr(rx, "refresh_extra", _r)


def test_d2_价格红线判定语义零改动_源码锁() -> None:
    assert inspect.getsource(rx.sensitive_categories).rstrip().endswith("return RX_CATEGORIES | _extra")
    src = inspect.getsource(rx.refresh_extra)
    assert "SELECT term FROM sensitive_terms" in src and "reviewed_at" not in src
    assert rx.RX_CATEGORIES == frozenset({"受管制品类", "敏感品类", "管制品类"})


def test_d2_迁移文件_只加一列() -> None:
    p = _ROOT / "db" / "migrations" / "0014_sensitive_terms_reviewed_at.sql"
    s = p.read_text(encoding="utf-8")
    assert "ALTER TABLE sensitive_terms ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ" in s
    assert "DROP" not in s.upper() and "DELETE" not in s.upper()


async def test_d2_list_terms_extra不变_多返回extra_meta(monkeypatch) -> None:
    await _no_refresh(monkeypatch)
    rx._extra = {"院内制剂", "试验用药"}
    t0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=clock.tz())
    _patch_db(monkeypatch, _Conn(fetch=[[
        {"term": "院内制剂", "added_at": t0, "reviewed_at": None},
        {"term": "试验用药", "added_at": t0, "reviewed_at": t0 + timedelta(days=3)},
    ]]))
    try:
        r = await rx.list_terms()
        assert r["extra"] == sorted(["院内制剂", "试验用药"])        # 原字段逐字节不变（仍是 sorted）
        assert r["defaults"] == sorted(rx.RX_CATEGORIES)
        meta = {m["term"]: m for m in r["extra_meta"]}
        assert [m["term"] for m in r["extra_meta"]] == r["extra"]   # 与 extra 同序
        assert meta["院内制剂"] == {"term": "院内制剂", "added_at": t0.isoformat(timespec="seconds"),
                                "reviewed_at": None}
        assert meta["试验用药"]["reviewed_at"] == (t0 + timedelta(days=3)).isoformat(timespec="seconds")
    finally:
        rx._extra = set()


async def test_d2_list_terms_库挂_名单照常只是没日期(monkeypatch) -> None:
    await _no_refresh(monkeypatch)
    rx._extra = {"院内制剂"}

    @asynccontextmanager
    async def boom():
        raise RuntimeError("db down")
        yield
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", boom)
    try:
        r = await rx.list_terms()
        assert r["extra"] == ["院内制剂"]
        assert r["extra_meta"] == [{"term": "院内制剂", "added_at": None, "reviewed_at": None}]
    finally:
        rx._extra = set()


async def test_d2_旧库没reviewed_at列_退一步只拿added_at(monkeypatch) -> None:
    await _no_refresh(monkeypatch)
    rx._extra = {"院内制剂"}
    t0 = datetime(2026, 1, 2, tzinfo=clock.tz())
    _patch_db(monkeypatch, _Conn(fetch=[RuntimeError("column reviewed_at does not exist"),
                                        [{"term": "院内制剂", "added_at": t0}]]))
    try:
        r = await rx.list_terms()
        assert r["extra_meta"][0]["added_at"] == t0.isoformat(timespec="seconds")
        assert r["extra_meta"][0]["reviewed_at"] is None
    finally:
        rx._extra = set()


async def test_d2_mark_reviewed(monkeypatch) -> None:
    assert "error" in await rx.mark_reviewed("")
    assert "error" in await rx.mark_reviewed("受管制品类")     # 系统默认不需复核
    c = _Conn(execute=["UPDATE 1"])
    _patch_db(monkeypatch, c)
    r = await rx.mark_reviewed(" 院内制剂 ")
    assert r["ok"] and r["term"] == "院内制剂" and r["reviewed_at"].startswith(clock.today_str())
    assert c.executed[0][0].startswith("UPDATE sensitive_terms SET reviewed_at=now()")
    assert c.executed[0][1] == ("院内制剂",)
    # 名单里没有这条 → error（UPDATE 0）
    _patch_db(monkeypatch, _Conn(execute=["UPDATE 0"]))
    assert "error" in await rx.mark_reviewed("不存在")


async def test_d2_mark_reviewed_旧库自愈加列(monkeypatch) -> None:
    c = _Conn(execute=[RuntimeError("column reviewed_at does not exist"), "ALTER TABLE", "UPDATE 1"])
    _patch_db(monkeypatch, c)
    r = await rx.mark_reviewed("院内制剂")
    assert r["ok"]
    assert "ADD COLUMN IF NOT EXISTS reviewed_at" in c.executed[1][0]


async def test_d2_review_overdue_从没复核按加入时间算(monkeypatch) -> None:
    now = clock.now_local()
    _patch_db(monkeypatch, _Conn(fetch=[[
        {"term": "老词", "added_at": now - timedelta(days=200), "reviewed_at": None},
        {"term": "复核过", "added_at": now - timedelta(days=400), "reviewed_at": now - timedelta(days=10)},
        {"term": "新词", "added_at": now - timedelta(days=5), "reviewed_at": None},
    ]]))
    assert await rx.review_overdue(180) == ["老词"]
    # 库挂 → 空（只提醒不代劳·宁可不提醒）
    @asynccontextmanager
    async def boom():
        raise RuntimeError("db down")
        yield
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", boom)
    assert await rx.review_overdue(180) == []


def _alert_stubs(monkeypatch, sent: list[str]) -> None:  # noqa: ANN001
    keys: dict[str, str] = {}

    class _R:
        async def set(self, k, v, ex=None, nx=False):  # noqa: ANN001
            if nx and k in keys:
                return None
            keys[k] = v
            return True

        async def exists(self, k):  # noqa: ANN001
            return 1 if k in keys else 0

    async def _r():
        return _R()
    monkeypatch.setattr(rh, "_redis", _r)

    async def _scan(eid=None):  # noqa: ANN001
        return {"status": "pending", "pending": ["某品类"], "mismatch": []}
    monkeypatch.setattr(rh, "scan", _scan)

    async def _notify(text):  # noqa: ANN001
        sent.append(text)
        return True
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", _notify)


async def test_d2_提醒文案_有超期才加那句(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_ENABLED", "0")   # Argus 关着时走原来的 30 天提醒（开着由 Argus 接手）
    sent: list[str] = []
    _alert_stubs(monkeypatch, sent)

    async def _overdue(days):  # noqa: ANN001
        assert days == 180
        return ["老词", "更老的词"]
    monkeypatch.setattr(rx, "review_overdue", _overdue)
    rx._extra = {"老词", "更老的词", "新词"}
    try:
        assert await rh.alert_if_needed() is True
    finally:
        rx._extra = set()
    assert "红线名单现有 3 条企业自定词，其中 2 条超过 180 天没复核" in sent[0]
    assert "老词" not in sent[0]                               # 不泄具体词条


async def test_d2_提醒文案_无超期不加_读不到不加(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_ENABLED", "0")   # Argus 关着时走原来的 30 天提醒（开着由 Argus 接手）
    sent: list[str] = []
    _alert_stubs(monkeypatch, sent)

    async def _none(days):  # noqa: ANN001
        return []
    monkeypatch.setattr(rx, "review_overdue", _none)
    assert await rh.alert_if_needed() is True
    assert "没复核" not in sent[0]
    # 读取抛错 → 原提醒照发、这句不加
    sent.clear()
    _alert_stubs(monkeypatch, sent)

    async def _boom(days):  # noqa: ANN001
        raise RuntimeError("db")
    monkeypatch.setattr(rx, "review_overdue", _boom)
    assert await rh.alert_if_needed() is True
    assert "没复核" not in sent[0]


def test_d2_复核天数_env可配(monkeypatch) -> None:
    monkeypatch.delenv("REDLINE_REVIEW_DAYS", raising=False)
    assert rh._review_days() == 180
    monkeypatch.setenv("REDLINE_REVIEW_DAYS", "90")
    assert rh._review_days() == 90
    monkeypatch.setenv("REDLINE_REVIEW_DAYS", "abc")
    assert rh._review_days() == 180


async def test_d2_复核端点_boss或manager_只盖时间戳(monkeypatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as da
    calls: list[str] = []

    async def _mark(term):  # noqa: ANN001
        calls.append(term)
        return {"ok": True, "term": term, "reviewed_at": "2026-10-08T09:00:00+08:00"}
    monkeypatch.setattr(rx, "mark_reviewed", _mark)
    src = inspect.getsource(da.redline_mark_reviewed)
    assert "Depends(_biz_viewer)" in src and "mark_reviewed(" in src and "add_term" not in src
    out = await da.redline_mark_reviewed(body=da.RedlineReviewBody(term="院内制剂"),
                                         user={"role": "manager", "account": "mgr"})
    assert out["ok"] and calls == ["院内制剂"]

    async def _err(term):  # noqa: ANN001
        return {"error": "名单里没有这一条"}
    monkeypatch.setattr(rx, "mark_reviewed", _err)
    with pytest.raises(HTTPException) as ei:
        await da.redline_mark_reviewed(body=da.RedlineReviewBody(term="x"),
                                       user={"role": "boss", "account": "b"})
    assert ei.value.status_code == 400


# ═══════════════════════ D3 产品口径带日期 ═══════════════════════

def _entry(**kw) -> dict[str, Any]:  # noqa: ANN003
    e = {"verified": True, "shareable_external": True, "selling_points": ["卖点A"]}
    e.update(kw)
    return e


def test_d3_没填verified_at_事实块逐字节不变() -> None:
    assert pk.render_facts_block(_entry()) == "【已核实卖点】卖点A"
    assert pk.render_facts_block(_entry(verified_at="")) == "【已核实卖点】卖点A"
    assert pk.render_facts_block(_entry(verified_at="不是日期")) == "【已核实卖点】卖点A"


def test_d3_新鲜口径_末尾一行(monkeypatch) -> None:
    monkeypatch.delenv("KNOWLEDGE_STALE_DAYS", raising=False)
    d = (clock.now_local() - timedelta(days=10)).date().isoformat()
    block = pk.render_facts_block(_entry(verified_at=d))
    assert block.endswith(f"\n（口径核实于 {d}）")
    assert "建议复核" not in block


def test_d3_超过一年_提示复核(monkeypatch) -> None:
    monkeypatch.delenv("KNOWLEDGE_STALE_DAYS", raising=False)
    d = (clock.now_local() - timedelta(days=400)).date().isoformat()
    assert pk.render_facts_block(_entry(verified_at=d)).endswith(f"（口径核实于 {d}·已超过一年，建议复核）")
    # 阈值 env 可配：30 天 → 文案跟着变
    monkeypatch.setenv("KNOWLEDGE_STALE_DAYS", "30")
    d2 = (clock.now_local() - timedelta(days=45)).date().isoformat()
    assert pk.render_facts_block(_entry(verified_at=d2)).endswith("·已超过30 天，建议复核）")
    assert pk.render_facts_block(_entry(verified_at=(clock.now_local() - timedelta(days=3)).date().isoformat())
                                 ).count("建议复核") == 0


def test_d3_yaml不带引号的日期也认() -> None:
    d = (clock.now_local() - timedelta(days=1)).date()
    assert pk.verified_at_str(_entry(verified_at=d)) == d.isoformat()
    assert pk.verified_at_str(_entry(verified_at=datetime(2026, 3, 1, 12, 0))) == "2026-03-01"
    assert pk.verified_at_str(_entry(verified_at="2026-03-01")) == "2026-03-01"
    assert pk.verified_at_str(_entry()) == "" and pk.verified_at_str(None) == ""


def test_d3_knowledge_for_doc_带verified_at(monkeypatch) -> None:
    monkeypatch.setattr(pk, "_cache", {
        "甲": _entry(verified_at="2026-03-01"),
        "乙": _entry(),
    })
    assert pk.knowledge_for_doc("甲")["verified_at"] == "2026-03-01"
    assert pk.knowledge_for_doc("乙")["verified_at"] == ""
    assert pk.knowledge_for_doc("不存在")["verified_at"] == ""
    assert pk.knowledge_for_doc("不存在")["selling"] == pk._DOC_PLACEHOLDER   # 占位语义不变


def test_d3_事实块仍不含价格() -> None:
    block = pk.render_facts_block(_entry(verified_at="2026-03-01"))
    for tok in ("¥", "￥", "元", "批发价", "出厂价"):
        assert tok not in block


# ═══════════════════════ D4 提示词/知识包版本 ═══════════════════════

@pytest.fixture
def _clear_version():
    jinnang_loader._VERSION_INFO.clear()
    yield
    jinnang_loader._VERSION_INFO.clear()


def test_d4_没签名加载_诚实留空(_clear_version) -> None:
    assert jinnang_loader.jinnang_version_info() == {
        "version": "", "signed_at": "", "age_days": None, "source": "unknown"}


def test_d4_登记后_算出age_days(_clear_version) -> None:
    ts = (clock.now_local() - timedelta(days=10)).isoformat()
    jinnang_loader._note_version("2026.10.01", ts, "signed_payload")
    info = jinnang_loader.jinnang_version_info()
    assert info["version"] == "2026.10.01" and info["signed_at"] == ts
    assert info["age_days"] == 10 and info["source"] == "signed_payload"
    # Z 结尾的 UTC 串也认；认不出的只给不算
    jinnang_loader._note_version("v2", "2026-10-01T00:00:00Z", "remote")
    assert jinnang_loader.jinnang_version_info()["age_days"] is not None
    jinnang_loader._note_version("v3", "昨天", "remote")
    assert jinnang_loader.jinnang_version_info() == {
        "version": "v3", "signed_at": "昨天", "age_days": None, "source": "remote"}


def test_d4_验签没过不登记_过了才登记(_clear_version, monkeypatch) -> None:
    from poc_pharma.sovereign_bridge import signing
    payload = {"universal_yaml": "a: 1\n", "industry_yaml": "b: 2\n", "store_yaml": "c: 3\n",
               "signature": "sig", "signed_at": "2026-10-01T00:00:00+08:00", "version": "9.9"}
    monkeypatch.setattr(signing, "verify_signature", lambda *a, **k: False)
    with pytest.raises(jinnang_loader.SignatureVerificationError):
        jinnang_loader.load_signed_jinnang(payload, b"pem")
    assert jinnang_loader.jinnang_version_info()["version"] == ""      # 没过=不记
    monkeypatch.setattr(signing, "verify_signature", lambda *a, **k: True)
    merged = jinnang_loader.load_signed_jinnang(payload, b"pem")
    assert merged["_meta"]["version"] == "9.9" and merged["_meta"]["signature_verified"] is True
    assert jinnang_loader.jinnang_version_info()["version"] == "9.9"
    assert jinnang_loader.jinnang_version_info()["source"] == "signed_payload"


def test_d4_验签逻辑零改动_源码锁() -> None:
    src = inspect.getsource(jinnang_loader.load_signed_jinnang)
    assert "content = make_signed_content(universal_yaml, industry_yaml, store_yaml, version, signed_at)" in src
    assert "if not verify_signature(public_key_pem, content, signature):" in src
    assert src.index("verify_signature(") < src.index("_note_version(")   # 登记在验签之后
    # 远程下发：只在 body 带 version/signed_at 时登记，且在 _verify_soul 之后
    rsrc = inspect.getsource(jinnang_loader._load_jinnang_remote)
    assert rsrc.index("_verify_soul(") < rsrc.index("_note_version(")


# ═══════════════════════ D5 密钥年龄提醒 ═══════════════════════

_SET_AT_VARS = ("ANTHROPIC_API_KEY_SET_AT", "TYPESAFE_API_KEY_SET_AT", "CF_ACCESS_ISSUE_SET_AT")


@pytest.fixture
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    for v in _SET_AT_VARS + ("SECRET_ROTATE_DAYS",):
        monkeypatch.delenv(v, raising=False)
    yield monkeypatch


def _days_ago_str(n: int) -> str:
    return (clock.now_local() - timedelta(days=n)).date().isoformat()


def test_d5_secret_ages_未知不提醒_只有天数(_clean_env) -> None:
    out = secret_age.secret_ages()
    assert set(out) == {"ANTHROPIC_API_KEY", "TYPESAFE_API_KEY", "CF_ACCESS_ISSUE"}
    for v in out.values():
        assert v["set_at"] == "" and v["age_days"] is None and v["overdue"] is False
        assert v["rotate_after_days"] == 365
        assert set(v) == {"label", "set_at", "age_days", "overdue", "rotate_after_days"}   # 没有「值」


def test_d5_secret_ages_超期判定_env阈值(_clean_env) -> None:
    _clean_env.setenv("TYPESAFE_API_KEY_SET_AT", _days_ago_str(400))
    _clean_env.setenv("CF_ACCESS_ISSUE_SET_AT", _days_ago_str(20))
    _clean_env.setenv("ANTHROPIC_API_KEY_SET_AT", "不是日期")
    out = secret_age.secret_ages()
    assert out["TYPESAFE_API_KEY"]["age_days"] == 400 and out["TYPESAFE_API_KEY"]["overdue"] is True
    assert out["CF_ACCESS_ISSUE"]["age_days"] == 20 and out["CF_ACCESS_ISSUE"]["overdue"] is False
    assert out["ANTHROPIC_API_KEY"]["set_at"] == "" and out["ANTHROPIC_API_KEY"]["overdue"] is False
    _clean_env.setenv("SECRET_ROTATE_DAYS", "10")
    assert secret_age.secret_ages()["CF_ACCESS_ISSUE"]["overdue"] is True
    _clean_env.setenv("SECRET_ROTATE_DAYS", "oops")
    assert secret_age._rotate_days() == 365


def _notify_stubs(monkeypatch, sent: list[str], ok: bool = True) -> dict[str, tuple]:  # noqa: ANN001
    keys: dict[str, tuple] = {}

    class _R:
        async def exists(self, k):  # noqa: ANN001
            return 1 if k in keys else 0

        async def set(self, k, v, ex=None, **kw):  # noqa: ANN001, ANN003
            keys[k] = (v, ex)
            return True

    async def _r():
        return _R()
    monkeypatch.setattr(secret_age, "_redis", _r)

    async def _nv(text):  # noqa: ANN001
        sent.append(text)
        return ok
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_vendor", _nv)
    return keys


async def test_d5_发失败不占节流坑_redis挂不发(_clean_env) -> None:
    _clean_env.setenv("TYPESAFE_API_KEY_SET_AT", _days_ago_str(395))
    sent: list[str] = []
    keys = _notify_stubs(_clean_env, sent, ok=False)
    assert await secret_age.check_and_notify() == []
    assert len(sent) == 1 and not keys                      # 明天再试

    async def _boom():
        raise RuntimeError("redis down")
    _clean_env.setattr(secret_age, "_redis", _boom)
    sent.clear()
    assert await secret_age.check_and_notify() == [] and sent == []


def test_d5_定时任务已注册() -> None:
    from poc_pharma.agents.orchestrator.scheduled_jobs import register_orchestrator_jobs

    class _S:
        def __init__(self) -> None:
            self.crons: dict[str, str] = {}

        def add_cron(self, task, job_id, cron, description=""):  # noqa: ANN001
            self.crons[job_id] = cron

        def add_interval(self, task, job_id, **kw):  # noqa: ANN001, ANN003
            pass
    s = _S()
    register_orchestrator_jobs(s, None)
    assert s.crons.get("ts_d_secret_age") == "20 9 * * *"


def _load_script(name: str):  # noqa: ANN202
    spec = importlib.util.spec_from_file_location(name, _REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod
