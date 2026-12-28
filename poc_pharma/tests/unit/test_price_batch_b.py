# ruff: noqa: N802
"""价格补充 组行为锁。

B1 改价钩子（通知/语义缓存失效/台账镜像·rx 不带数字）+ 价格日历提醒（明天结束/明天生效·只提醒一次）
B2 价格体检（五类·最多点名 8·受管制只计数·零发现静默）
B3 协议一键续签（同价插新协议·老板直办/其他人审批·受管制拒绝·名字也认）
B4 查价异常告警（单人当天 > PRICE_QUERY_ALERT_PER_DAY·同通道同去重）
B5 毛利审批闸（低于出厂价/毛利率低于下限·非老板不出单建审批单·老板出单带警告·审批句无金额）
B6 客户机离机备份（脚本/安装器 cron+计划任务/出厂拷贝）
B7 价格台账镜像（无出厂价·受管制整行不进·seed 样本）
B8 「原价」真实基准（前 7 日最低正常价批发价）
B9 客户手册「改价怎么说」+ PDF 重渲染
DB/Redis/飞书全桩，零网络。
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import pathlib
import re
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.client.capabilities import price_admin as cap
from poc_pharma.agents.client.capabilities import price_agreements as pag
from poc_pharma.agents.orchestrator import scheduled_jobs
from poc_pharma.agents.sales.capabilities import contract_gen, quotation_gen
from poc_pharma.db import db_client
from poc_pharma.db import price_admin as pa
from poc_pharma.feishu import ledger_tables as lt
from poc_pharma.feishu import price_ledger as pl
from poc_pharma.shared import approval_gate, rbac, tool_risk
from poc_pharma.shared import employee_monitor as em
from poc_pharma.shared import margin_gate as mg
from poc_pharma.shared import price_events as pe
from poc_pharma.shared import price_health as ph
from poc_pharma.shared import price_watch as pw
from poc_pharma.shared import secretary_outbox as so
from poc_pharma.shared.clock import now_local

ROOT = pathlib.Path(__file__).resolve().parents[3]
D = date.fromisoformat
_FROZEN_NOW = now_local()
TODAY = _FROZEN_NOW.date()


@pytest.fixture(autouse=True)
def _freeze_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """「今天」在导入时算好，被测代码在运行时经 clock.now_local 再算——全量跑跨过当地零点两边差一天就误报。冻在导入那一刻：所
    有经 clock.now_local 取的「现在」都等于 _FROZEN_NOW（不论各模块怎么 import 它）。"""
    from datetime import datetime as _dt

    from poc_pharma.shared import clock as _clock

    class _Frozen(_dt):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return _FROZEN_NOW.astimezone(tz) if tz is not None else _FROZEN_NOW.replace(tzinfo=None)
    monkeypatch.setattr(_clock, "datetime", _Frozen)
TOMORROW = TODAY + timedelta(days=1)


# ── 桩 ─────────────────────────────────────────────────────────────────────

class _Conn:
    """按 SQL 片段匹配返回预设行；记录全部调用；可指定某片段抛错。"""

    def __init__(self, rows: list[tuple[str, Any]] | None = None, fail_on: str = "") -> None:
        self.rows = rows or []
        self.calls: list[tuple[str, tuple]] = []
        self.fail_on = fail_on

    def _hit(self, sql: str) -> None:
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("db down")

    def _match(self, sql: str) -> Any:
        for pat, rows in self.rows:
            if pat in sql:
                return rows
        return []

    async def execute(self, sql: str, *a: Any) -> str:
        self.calls.append((sql, a))
        self._hit(sql)
        return "UPDATE 1"

    async def fetch(self, sql: str, *a: Any) -> list[dict]:
        self.calls.append((sql, a))
        self._hit(sql)
        return list(self._match(sql))

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        self.calls.append((sql, a))
        self._hit(sql)
        r = self._match(sql)
        return r if isinstance(r, dict) else (r[0] if r else None)

    async def fetchval(self, sql: str, *a: Any) -> Any:
        self.calls.append((sql, a))
        return None

    def updates(self, frag: str) -> list[tuple[str, tuple]]:
        return [(s, a) for s, a in self.calls if s.startswith("UPDATE") and frag in s]


def _gc(conn: _Conn):  # noqa: ANN202
    @contextlib.asynccontextmanager
    async def gc(*a: Any, **k: Any):  # noqa: ANN202
        yield conn
    return gc


def _sent_box(monkeypatch: pytest.MonkeyPatch, delivered: bool = True) -> list[tuple[str, str, Any]]:
    sent: list[tuple[str, str, Any]] = []

    async def ns(text: str, from_agent: str = "team", eid: Any = None) -> bool:
        sent.append((text, from_agent, eid))
        return delivered
    monkeypatch.setattr(so, "notify_secretary", ns)
    return sent


def _row(pid: int, frm: date, to: date | None = None, *, factory=None, wholesale=None, retail=None,
         vip=None, voided=False, product_id: str = "P1", eid: Any = None, note: str = "") -> dict:
    return {"price_id": pid, "product_id": product_id, "factory_price": factory,
            "wholesale_price": wholesale, "retail_price": retail, "vip_price": vip,
            "effective_from": frm, "effective_to": to, "voided_at": "x" if voided else None,
            "enterprise_id": eid, "note": note}


_RX = frozenset({"受管制品类"})
_NO_CLI = re.compile(r"docker|curl|python|pip |\.py\b|token|claude|anthropic|opus|sonnet", re.I)


@pytest.fixture(autouse=True)
def _cny(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    monkeypatch.delenv("PRICE_STALE_DAYS", raising=False)
    monkeypatch.delenv("QUOTE_MIN_MARGIN_PCT", raising=False)
    monkeypatch.delenv("PRICE_QUERY_ALERT_PER_DAY", raising=False)


# ══ B1 改价钩子 ═══════════════════════════════════════════════════════════

async def test_b1_钩子_通知带摘要_缓存失效_台账镜像排队(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _sent_box(monkeypatch)
    bump = AsyncMock(return_value="9")
    monkeypatch.setattr("poc_pharma.shared.semantic_cache.bump_version", bump)
    mirror = AsyncMock(return_value={"synced": 1})
    monkeypatch.setattr(pl, "mirror_product", mirror)
    await pe.on_price_changed("normal", "P1", "维C", "批发价 ¥32.00→¥33.00", rx=False, eid=7)
    await asyncio.sleep(0)
    assert len(sent) == 1
    text, who, eid = sent[0]
    assert who == "Iris" and eid == 7
    assert "维C" in text and "P1" in text and "批发价 ¥32.00→¥33.00" in text and "正常价更新" in text
    assert bump.await_count == 1
    mirror.assert_awaited_once_with("P1", 7)


async def test_b1_钩子_受管制品类_摘要与数字一个都不进(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _sent_box(monkeypatch)
    monkeypatch.setattr("poc_pharma.shared.semantic_cache.bump_version", AsyncMock())
    monkeypatch.setattr(pl, "mirror_product", AsyncMock())
    await pe.on_price_changed("promo", "P1", "某管制品", "活动价 ¥28.00 到 2026-10-31", rx=True, eid=None)
    text = sent[0][0]
    assert "受管制品类·价格不显示" in text and "某管制品" in text
    assert not re.search(r"\d", text), "rx 通知一个数字都不能有（连产品 ID/日期也不带）"


async def test_b1_钩子_三件事全失败也绝不抛(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*a: Any, **k: Any) -> bool:
        raise RuntimeError("redis down")
    monkeypatch.setattr(so, "notify_secretary", boom)
    monkeypatch.setattr("poc_pharma.shared.semantic_cache.bump_version", AsyncMock(side_effect=RuntimeError("x")))

    def bad_mirror(*a: Any, **k: Any) -> None:
        raise ImportError("feishu missing")
    monkeypatch.setattr(pe, "_mirror_background", bad_mirror)
    await pe.on_price_changed("cancel", "P1", "维C", "撤回", rx=False, eid=None)   # 不抛即过


async def test_b1_钩子_五种kind都有人话标签() -> None:
    assert set(pe._KIND_LABEL) == {"normal", "promo", "agreement", "cancel", "status"}


# ══ B1 价格日历提醒 ═══════════════════════════════════════════════════════

def _wire_watch(monkeypatch: pytest.MonkeyPatch, conn: _Conn, *, multi: bool = False,
                delivered: bool = True) -> list[tuple[str, str, Any]]:
    monkeypatch.setattr(pw, "get_connection", _gc(conn))
    monkeypatch.setattr(pw, "ensure_price_schema", AsyncMock())
    monkeypatch.setattr(pw, "_sensitive", AsyncMock(return_value=_RX))
    monkeypatch.setattr(pw, "_multi", lambda: multi)
    return _sent_box(monkeypatch, delivered)


def _hit(price_id: int, *, frm: date, to: date | None, name: str, cat: str = "OTC", eid: Any = None,
         note: str = "", product_id: str = "P1") -> dict:
    return {"price_id": price_id, "product_id": product_id, "effective_from": frm, "effective_to": to,
            "note": note, "enterprise_id": eid, "product_name": name, "category": cat}


async def test_b1_日历_活动明天结束_后天回正常价带金额(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row(1, TODAY - timedelta(days=30), factory=20, wholesale=33, retail=40, vip=30),
            _row(2, TODAY - timedelta(days=5), TOMORROW, wholesale=28, note="国庆促销")]
    conn = _Conn([("FROM prices p JOIN products", [_hit(2, frm=rows[1]["effective_from"], to=TOMORROW,
                                                        name="维C", note="国庆促销")]),
                  ("product_id = ANY($1::text[])", rows)])
    sent = _wire_watch(monkeypatch, conn)
    stat = await pw.remind_price_calendar()
    assert stat == {"found": 1, "notified": 1, "marked": 1}
    text, who, eid = sent[0]
    assert who == "Iris" and eid is None
    assert "维C·国庆促销活动明天结束，后天起回正常价批发 ¥33.00" in text
    assert "明天有价格变动" in text and not _NO_CLI.search(text)
    assert conn.updates("reminded_at")[0][1][0] == [2]


async def test_b1_日历_新正常价明天生效_旧到新(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row(1, TODAY - timedelta(days=30), factory=20, wholesale=32, retail=40, vip=28),
            _row(2, TOMORROW, factory=21, wholesale=33, retail=41, vip=28)]
    conn = _Conn([("FROM prices p JOIN products", [_hit(2, frm=TOMORROW, to=None, name="感冒灵")]),
                  ("product_id = ANY($1::text[])", rows)])
    sent = _wire_watch(monkeypatch, conn)
    await pw.remind_price_calendar()
    text = sent[0][0]
    assert "感冒灵 批发价明天起 ¥32.00→¥33.00、零售价明天起 ¥40.00→¥41.00" in text
    assert "会员价" not in text, "没变的格不啰嗦"


async def test_b1_日历_受管制品类_不出任何金额(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row(1, TODAY - timedelta(days=30), factory=20, wholesale=33, retail=40, vip=30),
            _row(2, TODAY - timedelta(days=5), TOMORROW, wholesale=28, note="国庆促销")]
    conn = _Conn([("FROM prices p JOIN products", [_hit(2, frm=rows[1]["effective_from"], to=TOMORROW,
                                                        name="某管制品", cat="受管制品类", note="国庆促销")]),
                  ("product_id = ANY($1::text[])", rows)])
    sent = _wire_watch(monkeypatch, conn)
    stat = await pw.remind_price_calendar()
    text = sent[0][0]
    assert "某管制品（受管制品类·价格不显示）的活动明天结束" in text
    assert "¥" not in text and "28" not in text and "33" not in text and "国庆促销" not in text
    assert stat["marked"] == 1, "rx 行同样只提醒一次"


async def test_b1_日历_通知没送到不写水位(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row(1, TODAY - timedelta(days=30), factory=20, wholesale=33, retail=40, vip=30),
            _row(2, TODAY - timedelta(days=5), TOMORROW, wholesale=28)]
    conn = _Conn([("FROM prices p JOIN products", [_hit(2, frm=rows[1]["effective_from"], to=TOMORROW, name="维C")]),
                  ("product_id = ANY($1::text[])", rows)])
    _wire_watch(monkeypatch, conn, delivered=False)
    stat = await pw.remind_price_calendar()
    assert stat == {"found": 1, "notified": 0, "marked": 0} and not conn.updates("reminded_at")


async def test_b1_日历_多租户按企业分桶_无归属不发(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row(1, TODAY - timedelta(days=30), factory=20, wholesale=33, retail=40, vip=30, eid=1),
            _row(2, TODAY - timedelta(days=5), TOMORROW, wholesale=28, eid=1),
            _row(3, TODAY - timedelta(days=30), factory=20, wholesale=50, retail=60, vip=45, product_id="P2"),
            _row(4, TODAY - timedelta(days=5), TOMORROW, wholesale=44, product_id="P2")]
    conn = _Conn([("FROM prices p JOIN products",
                   [_hit(2, frm=rows[1]["effective_from"], to=TOMORROW, name="维C", eid=1),
                    _hit(4, frm=rows[3]["effective_from"], to=TOMORROW, name="感冒灵", eid=None, product_id="P2")]),
                  ("product_id = ANY($1::text[])", rows)])
    sent = _wire_watch(monkeypatch, conn, multi=True)
    stat = await pw.remind_price_calendar()
    assert [e for _, _, e in sent] == [1] and "维C" in sent[0][0] and "感冒灵" not in sent[0][0]
    assert stat["marked"] == 1 and conn.updates("reminded_at")[0][1][0] == [2]


async def test_b1_日历_零发现静默_库挂不抛(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _wire_watch(monkeypatch, _Conn())
    assert await pw.remind_price_calendar() == {"found": 0, "notified": 0, "marked": 0} and not sent
    _wire_watch(monkeypatch, _Conn(fail_on="FROM prices"))
    assert (await pw.remind_price_calendar())["notified"] == 0


def test_b1_ensure_price_schema_追加了reminded_at() -> None:
    src = inspect.getsource(db_client.ensure_price_schema)
    assert "ALTER TABLE prices ADD COLUMN IF NOT EXISTS reminded_at TIMESTAMPTZ" in src


def test_pb_定时任务已注册_日历每天9点_体检周一930() -> None:
    reg: dict[str, dict[str, Any]] = {}

    class _Sched:
        def add_interval(self, task: Any, job_id: str, **k: Any) -> None:
            reg[job_id] = {"kind": "interval", **k}

        def add_cron(self, task: Any, job_id: str, cron: str, description: str = "") -> None:
            reg[job_id] = {"kind": "cron", "cron": cron, "task": task}
    scheduled_jobs.register_orchestrator_jobs(_Sched(), None)   # type: ignore[arg-type]
    assert reg["pb_price_calendar"]["cron"] == "0 9 * * *"
    assert reg["pb_price_health"]["cron"] == "30 9 * * 1"
    assert all(j.startswith("pb_") for j in reg if "price" in j)


async def test_pb_定时任务包装层吞错(monkeypatch: pytest.MonkeyPatch) -> None:
    reg: dict[str, Any] = {}

    class _Sched:
        def add_interval(self, task: Any, job_id: str, **k: Any) -> None:
            pass

        def add_cron(self, task: Any, job_id: str, cron: str, description: str = "") -> None:
            reg[job_id] = task
    scheduled_jobs.register_orchestrator_jobs(_Sched(), None)   # type: ignore[arg-type]
    monkeypatch.setattr(pw, "remind_price_calendar", AsyncMock(side_effect=RuntimeError("x")))
    monkeypatch.setattr(ph, "weekly_check", AsyncMock(side_effect=RuntimeError("x")))
    await reg["pb_price_calendar"]()
    await reg["pb_price_health"]()


# ══ B2 价格体检 ═══════════════════════════════════════════════════════════

def test_b2_diagnose_五类问题逐条() -> None:
    assert ph.diagnose([], TODAY, 365) == ["没有任何有效价"]
    old = TODAY - timedelta(days=10)
    only_expired = [_row(1, old - timedelta(days=20), old, factory=20, wholesale=30, retail=40, vip=28)]
    assert ph.diagnose(only_expired, TODAY, 365) == ["活动已结束但它是唯一的价，没有正常价兜底"]
    bad = [_row(1, TODAY - timedelta(days=3), factory=20, wholesale=30, retail=25, vip=35)]
    assert ph.diagnose(bad, TODAY, 365) == ["零售价低于批发价", "会员价高于批发价"]
    stale = [_row(1, TODAY - timedelta(days=400), factory=20, wholesale=30, retail=40, vip=28)]
    assert ph.diagnose(stale, TODAY, 365) == ["超过 365 天没改过价"]
    assert ph.diagnose(stale, TODAY, 500) == []
    healthy = [_row(1, TODAY - timedelta(days=3), factory=20, wholesale=30, retail=40, vip=28)]
    assert ph.diagnose(healthy, TODAY, 365) == []
    voided_only = [_row(1, TODAY - timedelta(days=3), factory=20, wholesale=30, retail=40, vip=28, voided=True)]
    assert ph.diagnose(voided_only, TODAY, 365) == ["没有任何有效价"]


def _wire_health(monkeypatch: pytest.MonkeyPatch, conn: _Conn, *, multi: bool = False) -> list[tuple[str, str, Any]]:
    monkeypatch.setattr(ph, "get_connection", _gc(conn))
    monkeypatch.setattr(ph, "ensure_price_schema", AsyncMock())
    monkeypatch.setattr(ph, "_sensitive", AsyncMock(return_value=_RX))
    monkeypatch.setattr(ph, "_multi", lambda: multi)
    return _sent_box(monkeypatch)


def _prod(pid: str, name: str, cat: str = "OTC", status: str = "on_sale", until: date | None = None,
          eid: Any = None) -> dict:
    return {"product_id": pid, "product_name": name, "category": cat, "status": status,
            "off_shelf_until": until, "enterprise_id": eid}


async def test_b2_周检_汇总最多点名8_其余计数_受管制只计数不点名(monkeypatch: pytest.MonkeyPatch) -> None:
    products = [_prod(f"P{i}", f"品{i}") for i in range(10)] + [_prod("X1", "管制甲", "受管制品类"),
                                                                 _prod("X2", "管制乙", "受管制品类")]
    conn = _Conn([("FROM products", products), ("FROM prices WHERE voided_at IS NULL", [])])
    sent = _wire_health(monkeypatch, conn)
    stat = await ph.weekly_check()
    assert stat == {"products": 12, "issues": 12, "notified": 1}
    text, who, eid = sent[0]
    assert who == "Atlas" and eid is None
    assert "12 个在售品" in text and text.count("：没有任何有效价") == 8 and "……还有 2 个" in text
    assert "另有 2 个受管制品类有同类问题" in text
    assert "管制甲" not in text and "管制乙" not in text and "¥" not in text
    assert "Iris" in text and not _NO_CLI.search(text)


async def test_b2_周检_零发现静默_下架品跳过(monkeypatch: pytest.MonkeyPatch) -> None:
    products = [_prod("P1", "维C"), _prod("P2", "停售品", status="discontinued"),
                _prod("P3", "下架品", status="off_shelf", until=TODAY + timedelta(days=5))]
    prices = [_row(1, TODAY - timedelta(days=3), factory=20, wholesale=30, retail=40, vip=28)]
    conn = _Conn([("FROM products", products), ("FROM prices WHERE voided_at IS NULL", prices)])
    sent = _wire_health(monkeypatch, conn)
    stat = await ph.weekly_check()
    assert stat == {"products": 1, "issues": 0, "notified": 0} and not sent


async def test_b2_周检_PRICE_STALE_DAYS_可配(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRICE_STALE_DAYS", "30")
    products = [_prod("P1", "维C")]
    prices = [_row(1, TODAY - timedelta(days=40), factory=20, wholesale=30, retail=40, vip=28)]
    conn = _Conn([("FROM products", products), ("FROM prices WHERE voided_at IS NULL", prices)])
    sent = _wire_health(monkeypatch, conn)
    await ph.weekly_check()
    assert "维C：超过 30 天没改过价" in sent[0][0]


async def test_b2_周检_多租户分桶_库挂不抛(monkeypatch: pytest.MonkeyPatch) -> None:
    products = [_prod("P1", "甲", eid=1), _prod("P2", "乙", eid=2), _prod("P3", "丙", eid=None)]
    conn = _Conn([("FROM products", products), ("FROM prices WHERE voided_at IS NULL", [])])
    sent = _wire_health(monkeypatch, conn, multi=True)
    stat = await ph.weekly_check()
    assert sorted(e for _, _, e in sent) == [1, 2] and stat["notified"] == 2
    _wire_health(monkeypatch, _Conn(fail_on="FROM products"))
    assert (await ph.weekly_check())["notified"] == 0


# ══ B3 协议一键续签 ═══════════════════════════════════════════════════════

@pytest.fixture
def renew_world(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(pag, "_resolve_product", AsyncMock(return_value=(
        {"product_id": "P1", "product_name": "感冒灵", "category": "OTC"}, "")))
    monkeypatch.setattr(pag, "_resolve_customer", AsyncMock(return_value=(
        {"customer_id": "C1", "customer_name": "张三药店"}, "")))
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr("poc_pharma.shared.rx_categories.sensitive_categories", lambda: _RX)
    monkeypatch.setattr(pag, "_resolve_eid", AsyncMock(return_value=None))
    cur = {"agreement_id": 5, "agreed_price": 30, "valid_from": TODAY - timedelta(days=100),
           "valid_until": TODAY + timedelta(days=10)}
    find = AsyncMock(return_value=(cur, False))
    monkeypatch.setattr(pag, "_find_agreement", find)
    added = AsyncMock(return_value={"ok": True, "row": {"agreement_id": 9}})
    monkeypatch.setattr(pa, "add_agreement", added)
    submitted = AsyncMock(return_value=42)
    monkeypatch.setattr(approval_gate, "submit", submitted)
    monkeypatch.setattr(cap, "_grace_open", AsyncMock(return_value=False))
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_kind", AsyncMock(return_value="p2p"), raising=False)
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set("dash:1:sess")
    return {"added": added, "submitted": submitted, "find": find, "cur": cur, "mp": monkeypatch}


def _as(monkeypatch: pytest.MonkeyPatch, subj: str, role: str, name: str = "") -> None:
    monkeypatch.setattr(rbac, "subject_key", lambda: subj)
    monkeypatch.setattr(rbac, "role_of", lambda s: role)
    monkeypatch.setattr(rbac, "name_of", lambda s: name)


async def test_b3_老板续签_同价_从旧到期次日起_旧协议不动(renew_world) -> None:
    _as(renew_world["mp"], "ou_boss", "boss", "Alex")
    end = TODAY + timedelta(days=100)
    r = await pag.renew_agreement("张三药店", "感冒灵", end.isoformat())
    assert r["status"] == "ok" and r["agreement_id"] == 9 and r["renewed_from"] == 5
    kw = renew_world["added"].await_args.kwargs
    args = renew_world["added"].await_args.args
    assert args == ("C1", "P1", 30.0)
    assert kw["valid_from"] == TODAY + timedelta(days=11) and kw["valid_until"] == end
    assert kw["note"].startswith("续签自协议 #5") and kw["changed_by"] == "Alex"
    assert "¥30.00" in r["reply"] and "Alex" in r["reply"] and "原协议不动" in r["reply"]


async def test_b3_经理续签_落审批单_不写库(renew_world) -> None:
    _as(renew_world["mp"], "ou_mgr", "manager", "王经理")
    r = await pag.renew_agreement("C1", "P1", (TODAY + timedelta(days=100)).isoformat())
    assert r["status"] == "pending_approval" and r["ticket"] == 42
    task = renew_world["submitted"].await_args.args[2]
    assert task.startswith("【续签协议价】") and "张三药店" in task and "感冒灵" in task and "¥30.00" in task
    renew_world["added"].assert_not_awaited()


async def test_b3_系统调用拒绝(renew_world) -> None:
    _as(renew_world["mp"], "", "", "")
    r = await pag.renew_agreement("C1", "P1", (TODAY + timedelta(days=100)).isoformat())
    assert r["status"] == "refused" and renew_world["added"].await_count == 0


async def test_b3_受管制品类拒绝(renew_world) -> None:
    _as(renew_world["mp"], "ou_boss", "boss")
    renew_world["mp"].setattr(pag, "_resolve_product", AsyncMock(return_value=(
        {"product_id": "P9", "product_name": "管制品", "category": "受管制品类"}, "")))
    r = await pag.renew_agreement("C1", "P9", (TODAY + timedelta(days=100)).isoformat())
    assert r["status"] == "refused" and r["reply"] == cap._RX_REFUSE
    renew_world["added"].assert_not_awaited()


async def test_b3_长期协议不用续签(renew_world) -> None:
    _as(renew_world["mp"], "ou_boss", "boss")
    renew_world["find"].return_value = ({**renew_world["cur"], "valid_until": None}, False)
    r = await pag.renew_agreement("C1", "P1", (TODAY + timedelta(days=100)).isoformat())
    assert r["status"] == "ok" and "长期有效" in r["reply"] and renew_world["added"].await_count == 0


async def test_b3_已到期的协议_从今天起续(renew_world) -> None:
    _as(renew_world["mp"], "ou_boss", "boss")
    renew_world["find"].return_value = ({**renew_world["cur"], "valid_until": TODAY - timedelta(days=5)}, True)
    r = await pag.renew_agreement("C1", "P1", (TODAY + timedelta(days=60)).isoformat())
    assert r["status"] == "ok"
    assert renew_world["added"].await_args.kwargs["valid_from"] == TODAY and "已到期" in r["reply"]


async def test_b3_没协议_日期不合法_到期早于起始_都是人话错误(renew_world) -> None:
    _as(renew_world["mp"], "ou_boss", "boss")
    renew_world["find"].return_value = (None, False)
    r = await pag.renew_agreement("C1", "P1", "2030-01-01")
    assert r["status"] == "error" and "set_agreement_price" in r["reply"]
    renew_world["find"].return_value = (renew_world["cur"], False)
    assert (await pag.renew_agreement("C1", "P1", "下周一"))["status"] == "error"
    assert (await pag.renew_agreement("C1", "P1", ""))["status"] == "error"
    r = await pag.renew_agreement("C1", "P1", TODAY.isoformat())   # 早于旧到期+1
    assert r["status"] == "error" and "不能早于" in r["reply"]
    renew_world["added"].assert_not_awaited()


async def test_b3_名字多候选_原样返回反问(renew_world) -> None:
    _as(renew_world["mp"], "ou_boss", "boss")
    renew_world["mp"].setattr(pag, "_resolve_product", AsyncMock(return_value=(
        None, "「感冒」匹配到多个产品：感冒灵（P1）、感冒清（P2）——是哪一个？")))
    r = await pag.renew_agreement("C1", "感冒", "2030-01-01")
    assert r["status"] == "error" and "是哪一个" in r["reply"]
    renew_world["mp"].setattr(pag, "_resolve_product", AsyncMock(return_value=(
        {"product_id": "P1", "product_name": "感冒灵", "category": "OTC"}, "")))
    renew_world["mp"].setattr(pag, "_resolve_customer", AsyncMock(return_value=(None, "没找到客户「李四」")))
    r = await pag.renew_agreement("李四", "P1", "2030-01-01")
    assert r["status"] == "error" and "李四" in r["reply"]


def test_b3_b7_四处登记_工具描述认名字() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS, TOOL_DISPATCH
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS
    from poc_pharma.agents.cockpit.tool_runner import TOOL_DISPATCH as CD
    from poc_pharma.dashboard_api import _TOOL_LABELS
    tool = next(t for t in CLIENT_TOOLS if t["name"] == "renew_agreement")
    props = tool["input_schema"]["properties"]
    assert "或客户名" in props["customer_id"]["description"] and "或产品名" in props["product_id"]["description"]
    assert "当前时间" in tool["description"] and "不构成执行许可" in tool["description"]
    assert TOOL_DISPATCH["renew_agreement"] is pag.renew_agreement
    assert any(t["name"] == "sync_price_ledger" for t in COCKPIT_TOOLS) and CD["sync_price_ledger"] is pl.sync_price_ledger
    assert "renew_agreement" in rbac.ROLE_TOOLS["manager"] and "renew_agreement" not in rbac.ROLE_TOOLS["sales"]
    assert "sync_price_ledger" in rbac.ROLE_TOOLS["manager"]
    assert tool_risk.tier_of("renew_agreement") == "money" and tool_risk.tier_of("sync_price_ledger") == "op"
    assert _TOOL_LABELS["renew_agreement"] and _TOOL_LABELS["sync_price_ledger"]
    wl = (ROOT / "poc_pharma/tests/unit/test_agent_tool_whitelist.py").read_text(encoding="utf-8")
    assert '"renew_agreement"' in wl and '"sync_price_ledger"' in wl


# ══ B4 查价异常告警 ═══════════════════════════════════════════════════════

def test_b4_record_price_query_只记工具名_系统不记_活跃度已开不重复(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[tuple[str, dict]] = []
    monkeypatch.setattr(em, "log_decision", lambda ev, **f: logged.append((ev, f)))
    monkeypatch.setattr(em, "get_operator", lambda: "")
    em.record_price_query("lookup_price")
    assert not logged, "系统/定时调用不记"
    monkeypatch.setattr(em, "get_operator", lambda: "ou_a")
    em.record_price_query("generate_quotation")
    assert not logged, "非查价工具不记"
    em.record_price_query("query_product")
    assert logged == [("price_query", {"tool": "query_product"})]
    monkeypatch.setattr(em, "_activity_enabled", lambda: True)
    em.record_price_query("lookup_price")
    assert len(logged) == 1, "活跃度留痕已开 → tool_used 已覆盖，不重复记"


def test_b4_sales_tool_runner_接了计数() -> None:
    from poc_pharma.agents.sales import tool_runner
    assert "record_price_query(tool_name)" in inspect.getsource(tool_runner.run_tool)


async def test_b4_bursts_阈值可配_0即关(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn([("audit_log WHERE ts >= $1", [{"op": "ou_a", "cnt": 250}, {"op": "", "cnt": 999}])])
    assert await em._price_query_bursts(conn) == [("ou_a", 250)]
    sql, args = conn.calls[0]
    assert args[1] == "tool_used" and args[2] == ["lookup_price", "query_product"] and args[3] == "price_query"
    assert args[4] == 200 and "HAVING COUNT(*) > $5" in sql
    monkeypatch.setenv("PRICE_QUERY_ALERT_PER_DAY", "0")
    conn2 = _Conn([("audit_log WHERE ts >= $1", [{"op": "ou_a", "cnt": 250}])])
    assert await em._price_query_bursts(conn2) == [] and not conn2.calls


class _MonConn(_Conn):
    """员工监控桩：聚合三查询回空、告警去重 fetchrow 可控。"""

    def __init__(self, bursts: list[dict], alerted: Any = None) -> None:
        super().__init__([("audit_log WHERE ts >= $1", bursts), ("monitor_alerted", alerted or [])])
        self.alerted = alerted

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        self.calls.append((sql, a))
        return self.alerted if "monitor_alerted" in sql else None


async def test_b4_scan_and_alert_查价异常_同通道同去重(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MONITOR_ALERTS", "1")
    em._acks_ready = True
    sent: list[str] = []

    async def oncall(text: str, eid: Any = None) -> bool:
        sent.append(text)
        return True
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", oncall)
    logged: list[tuple[str, dict]] = []
    monkeypatch.setattr(em, "log_decision", lambda ev, **f: logged.append((ev, f)))
    monkeypatch.setattr(rbac, "name_of", lambda s: "小赵" if s == "ou_a" else "")
    res = await em.scan_and_alert(_MonConn([{"op": "ou_a", "cnt": 250}]), days=7)
    assert res["alerted"] == 1 and res["price_bursts"] == 1
    assert "小赵 今天查价 250 次，异常偏多，请留意" in sent[0] and "阈值 200 次/天" in sent[0]
    assert "¥" not in sent[0] and not _NO_CLI.search(sent[0])
    assert logged[-1][0] == "monitor_alerted" and logged[-1][1]["sig_event"] == "price_query_burst"
    assert logged[-1][1]["target_operator"] == "ou_a" and logged[-1][1]["count"] == 250
    res2 = await em.scan_and_alert(_MonConn([{"op": "ou_a", "cnt": 260}], alerted={"x": 1}), days=7)
    assert res2["alerted"] == 0 and len(sent) == 1, "同一人同一天只喊一次"


async def test_b4_查价规则失败不影响既有告警(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MONITOR_ALERTS", "1")
    em._acks_ready = True
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", AsyncMock(return_value=True))
    conn = _MonConn([])
    conn.fail_on = "audit_log WHERE ts >= $1"
    res = await em.scan_and_alert(conn, days=7)
    assert res["alerted"] == 0 and res["price_bursts"] == 0


# ══ B5 毛利审批 ═══════════════════════════════════════════════════════════

def test_b5_check_margin_纯函数(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [{"name": "甲", "unit_price": 10.0, "factory": 12.0},
             {"name": "乙", "unit_price": 10.0, "factory": 9.0},
             {"name": "丙", "unit_price": 10.0, "factory": None}]
    out = mg.check_margin(lines)
    assert [(i["name"], i["label"]) for i in out] == [("甲", "成交价低于出厂价")]
    assert out[0]["detail"] == "甲：成交价 10.00 低于出厂价 12.00"
    monkeypatch.setenv("QUOTE_MIN_MARGIN_PCT", "20")
    out = mg.check_margin(lines)
    assert [(i["name"], i["label"]) for i in out] == [("甲", "成交价低于出厂价"), ("乙", "毛利率低于下限")]
    assert "毛利率 10.0% 低于下限 20%" in out[1]["detail"]
    assert mg.check_margin([{"name": "丁", "unit_price": 10.0, "factory": 5.0}]) == []


@pytest.fixture
def quote_world(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(quotation_gen, "fetch_customer_by_id",
                        AsyncMock(return_value={"customer_id": "C1", "customer_name": "张三药店", "tier": "A"}))

    async def _prod(pid: str) -> dict:
        return {"product_id": pid, "product_name": f"品{pid}", "spec": "盒"}
    monkeypatch.setattr(quotation_gen, "fetch_product_by_id", _prod)

    async def _price(pid: str, cid: Any = None) -> dict:
        if pid == "P9":
            return {"product_id": pid, "is_prescription": True, "applicable_price": None}
        return {"product_id": pid, "applicable_price": 10.0, "factory_price": 12.0 if pid == "P1" else 5.0}
    monkeypatch.setattr(quotation_gen, "lookup_price", _price)
    pdf = MagicMock()

    def _pdf(data: Any, path: Any) -> None:
        pdf(data, path)
    monkeypatch.setattr(quotation_gen, "generate_quotation_pdf", _pdf)
    monkeypatch.setattr(quotation_gen, "company_display_name", AsyncMock(return_value="X公司"))
    submitted = AsyncMock(return_value=77)
    monkeypatch.setattr(approval_gate, "submit", submitted)
    consumed = AsyncMock(return_value=None)
    monkeypatch.setattr(approval_gate, "consume_approved", consumed)
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set("dash:1:q")
    return {"pdf": pdf, "submitted": submitted, "consumed": consumed, "mp": monkeypatch, "dir": tmp_path}


async def test_b5_报价_经理发起_低于出厂价_不出单建审批单_审批句无金额(quote_world) -> None:
    _as(quote_world["mp"], "ou_mgr", "manager")
    r = await quotation_gen.generate_quotation("C1", ["P1", "P2", "P9"], [2, 3, 1], output_dir=quote_world["dir"])
    assert r["status"] == "needs_approval" and r["ticket"] == 77 and "pdf_path" not in r
    assert "#77" in r["reply"] and "成交价低于出厂价" in r["reply"] and "品P1" in r["reply"]
    assert r["margin_issues"] == [{"name": "品P1", "label": "成交价低于出厂价"}]
    quote_world["pdf"].assert_not_called()
    chat_id, agent, task, reason = quote_world["submitted"].await_args.args
    assert chat_id == "dash:1:q" and agent == "sales"
    assert task == "【报价单审批】给客户 C1（张三药店）出报价单：品P1（成交价低于出厂价）"
    assert "10.00" not in task and "12.00" not in task, "审批句不带任何金额（底价只给老板）"
    assert "品P9" not in task, "受管制品在价格红线处已 None 价·进不到毛利闸"


async def test_b5_报价_老板发起_照出单带警告(quote_world) -> None:
    _as(quote_world["mp"], "ou_boss", "boss")
    r = await quotation_gen.generate_quotation("C1", ["P1", "P2"], [2, 3], output_dir=quote_world["dir"])
    assert "pdf_path" in r and r["items_count"] == 2
    assert r["margin_warnings"] == ["品P1：成交价 10.00 低于出厂价 12.00"]
    quote_world["submitted"].assert_not_awaited()


async def test_b5_报价_健康毛利_经理照出单无警告(quote_world) -> None:
    _as(quote_world["mp"], "ou_mgr", "manager")
    r = await quotation_gen.generate_quotation("C1", ["P2"], [3], output_dir=quote_world["dir"])
    assert "pdf_path" in r and "margin_warnings" not in r


async def test_b5_报价_审批门关_不建单也不放行(quote_world) -> None:
    _as(quote_world["mp"], "ou_mgr", "manager")
    quote_world["mp"].setenv("APPROVAL_GATE", "0")
    r = await quotation_gen.generate_quotation("C1", ["P1"], [2], output_dir=quote_world["dir"])
    assert r["status"] == "needs_approval" and "审批门已关闭" in r["reply"]
    quote_world["submitted"].assert_not_awaited() and quote_world["pdf"].assert_not_called()


async def test_b5_报价_老板批过_核销放行一次(quote_world) -> None:
    _as(quote_world["mp"], "ou_mgr", "manager")
    quote_world["consumed"].return_value = {"ticket_id": 77}
    r = await quotation_gen.generate_quotation("C1", ["P1"], [2], output_dir=quote_world["dir"])
    assert "pdf_path" in r and quote_world["submitted"].await_count == 0
    task = quote_world["consumed"].await_args.args[1]
    assert task == "【报价单审批】给客户 C1（张三药店）出报价单：品P1（成交价低于出厂价）"


async def test_b5_报价_毛利率下限_env(quote_world) -> None:
    _as(quote_world["mp"], "ou_mgr", "manager")
    quote_world["mp"].setenv("QUOTE_MIN_MARGIN_PCT", "60")   # P2 毛利 50% < 60
    r = await quotation_gen.generate_quotation("C1", ["P2"], [3], output_dir=quote_world["dir"])
    assert r["status"] == "needs_approval" and "毛利率低于下限" in r["reply"]


async def test_b5_合同_同口径(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setenv("APPROVAL_GATE", "1")
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set("oc_b5_contract")     # 没有来源会话就不建审批单；原来靠上一条用例留下的会话号才过
    monkeypatch.setattr("poc_pharma.db.db_client.resolve_customer_ref",
                        AsyncMock(return_value=({"customer_id": "C1", "customer_name": "张三药店"}, "")))

    async def _prod(pid: str) -> dict:
        return {"product_id": pid, "product_name": f"品{pid}", "spec": "盒"}
    monkeypatch.setattr(contract_gen, "fetch_product_by_id", _prod)
    monkeypatch.setattr(contract_gen, "lookup_price",
                        AsyncMock(return_value={"applicable_price": 10.0, "factory_price": 12.0}))
    docx = MagicMock()
    monkeypatch.setattr(contract_gen, "generate_contract_docx", lambda d, p: docx(d, p))
    monkeypatch.setattr(contract_gen, "company_display_name", AsyncMock(return_value="X公司"))
    submitted = AsyncMock(return_value=78)
    monkeypatch.setattr(approval_gate, "submit", submitted)
    monkeypatch.setattr(approval_gate, "consume_approved", AsyncMock(return_value=None))
    _as(monkeypatch, "ou_sales", "sales")
    r = await contract_gen.generate_contract("C1", ["P1"], [5], output_dir=tmp_path)
    assert r["status"] == "needs_approval" and r["ticket"] == 78 and r["doc"] == "合同"
    assert submitted.await_args.args[2] == "【合同审批】给客户 C1（张三药店）出合同：品P1（成交价低于出厂价）"
    docx.assert_not_called()
    _as(monkeypatch, "ou_boss", "boss")
    r = await contract_gen.generate_contract("C1", ["P1"], [5], output_dir=tmp_path)
    assert "contract_path" in r and r["margin_warnings"] == ["品P1：成交价 10.00 低于出厂价 12.00"]


async def test_b5_毛利闸自身异常_放行不拦单(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mg, "check_margin", lambda lines: (_ for _ in ()).throw(RuntimeError("x")))
    assert await mg.margin_gate([{"name": "a", "unit_price": 1, "factory": 2}], doc_label="报价单",
                                customer_id="C1", customer_name="x") == (None, [])


def test_b5_不改lookup_price() -> None:
    from poc_pharma.agents.sales.capabilities import price_lookup
    assert "margin" not in inspect.getsource(price_lookup).lower()


# ══ B6 客户机离机备份 ═════════════════════════════════════════════════════

# ══ B7 价格台账镜像 ═══════════════════════════════════════════════════════

def test_b7_build_record_无出厂价_状态_活动截止() -> None:
    prod = {"product_id": "P1", "product_name": "维C", "spec": "100片", "status": "on_sale",
            "updated_at": None}
    rows = [_row(1, TODAY - timedelta(days=30), factory=20, wholesale=33, retail=40, vip=30),
            _row(2, TODAY - timedelta(days=5), TODAY + timedelta(days=3), wholesale=28)]
    rec = pl.build_record(prod, rows, TODAY)
    assert rec["产品ID"] == "P1" and rec["品名"] == "维C" and rec["规格"] == "100片" and rec["状态"] == "在售"
    assert rec["批发价"] == 28.0 and rec["零售价"] == 40.0 and rec["会员价"] == 28.0   # 会员取低
    assert isinstance(rec["生效日期"], int) and isinstance(rec["活动截止日期"], int) and isinstance(rec["更新时间"], int)
    assert "出厂价" not in rec and "factory_price" not in rec and 20 not in rec.values()
    rec2 = pl.build_record({**prod, "status": "off_shelf", "off_shelf_until": TODAY + timedelta(days=2)}, rows[:1], TODAY)
    assert rec2["状态"] == "临时下架" and "活动截止日期" not in rec2
    assert pl.build_record({**prod, "status": "off_shelf", "off_shelf_until": TODAY - timedelta(days=1)}, rows, TODAY)["状态"] == "在售"
    assert pl.build_record({**prod, "status": "discontinued"}, rows, TODAY)["状态"] == "停售"
    empty = pl.build_record(prod, [], TODAY)
    assert "批发价" not in empty and "生效日期" not in empty and empty["状态"] == "在售"


def test_b7_seed样本_与台账名_覆盖写入列() -> None:
    assert lt._NAMES["price"] == "价格台账"
    seed = lt._SEED_SAMPLES["price"]
    prod = {"product_id": "P1", "product_name": "维C", "spec": "盒", "status": "on_sale"}
    rows = [_row(1, TODAY - timedelta(days=30), factory=20, wholesale=33, retail=40, vip=30),
            _row(2, TODAY - timedelta(days=5), TODAY + timedelta(days=3), wholesale=28)]
    assert set(pl.build_record(prod, rows, TODAY)) <= set(seed)
    assert "出厂价" not in seed
    for col in ("生效日期", "活动截止日期", "更新时间"):
        assert lt._infer_field(col, seed[col])["type"] == 5, f"{col} 必须建成日期字段"
    assert lt._infer_field("批发价", seed["批发价"])["type"] == 2


async def test_b7_load_records_受管制品类整行不进(monkeypatch: pytest.MonkeyPatch) -> None:
    products = [{"product_id": "P1", "product_name": "维C", "spec": "盒", "category": "OTC", "status": "on_sale"},
                {"product_id": "X1", "product_name": "管制甲", "spec": "盒", "category": "受管制品类", "status": "on_sale"}]
    prices = [_row(1, TODAY - timedelta(days=3), factory=20, wholesale=30, retail=40, vip=28),
              _row(2, TODAY - timedelta(days=3), factory=50, wholesale=80, retail=90, vip=70, product_id="X1")]
    conn = _Conn([("FROM products WHERE TRUE", products), ("FROM prices WHERE voided_at IS NULL AND product_id = ANY", prices)])
    monkeypatch.setattr(pl, "get_connection", _gc(conn))
    monkeypatch.setattr(pl, "ensure_price_schema", AsyncMock())
    monkeypatch.setattr(pl, "_sensitive", AsyncMock(return_value=_RX))
    monkeypatch.setattr(pl, "_resolve_eid", AsyncMock(return_value=None))
    data = await pl.load_records(None, None)
    assert data["total"] == 2 and data["rx_skipped"] == 1 and len(data["records"]) == 1
    # 台账里的日期/时间字段都是毫秒时间戳，随日期会含 "80" → 碰运气红（修了「更新时间」，跨日后「生效日期」又撞上）；凡毫秒
    # 时间戳（≥1e11 的整数）一律去掉再比，只比价格与品名
    def _no_ts(r: dict) -> dict:
        return {k: v for k, v in r.items() if not (isinstance(v, int) and not isinstance(v, bool) and v >= 10**11)}
    dumped = repr([_no_ts(r) for r in data["records"]])
    assert "管制甲" not in dumped and "X1" not in dumped and "80" not in dumped
    data2 = await pl.load_records(["P1"], None)
    sql, args = conn.calls[-2]
    assert "product_id = ANY($1::text[])" in sql and args[0] == ["P1"] and len(data2["records"]) == 1


async def test_b7_mirror_product_与_sync_price_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pl, "load_records", AsyncMock(return_value={"records": [{"产品ID": "P1"}], "total": 1, "rx_skipped": 0}))
    up = AsyncMock(return_value=1)
    monkeypatch.setattr(pl, "upsert_ledger", up)
    monkeypatch.setattr(pl, "_fc", lambda: object())
    assert await pl.mirror_product("P1", 3) == {"synced": 1, "rx_skipped": 0}
    assert up.await_args.args[1:] == ("price", [{"产品ID": "P1"}], "产品ID")
    monkeypatch.setattr("poc_pharma.feishu.ledger_links.ledger_link", lambda n: f"[{n}](u)")
    r = await pl.sync_price_ledger()
    assert r["recorded"] is True and r["synced"] == 1 and r["ledger_link"] == "[价格台账](u)" and "出厂价" in r["note"]
    monkeypatch.setattr(pl, "load_records", AsyncMock(side_effect=RuntimeError("db")))
    assert (await pl.mirror_product("P1"))["synced"] == 0   # 不抛


# ══ B8 「原价」真实基准 ═══════════════════════════════════════════════════

def test_b8_true_original_price_前7日最低正常价批发() -> None:
    rows = [_row(1, D("2026-10-01"), factory=20, wholesale=32, retail=40, vip=28),
            _row(2, D("2026-10-10"), factory=20, wholesale=30, retail=40, vip=28),
            _row(3, D("2026-10-12"), factory=20, wholesale=25, retail=40, vip=28, voided=True),   # 作废不算
            _row(4, D("2026-10-13"), D("2026-10-14"), wholesale=18)]                          # 活动行不算原价
    assert pe.true_original_price(rows, D("2026-10-15")) == 30.0      # 09 是 32，30 → 最低 30
    assert pe.true_original_price(rows, D("2026-10-05")) == 32.0
    assert pe.true_original_price(rows, "2026-10-15") == 30.0         # 字符串日期也认
    assert pe.true_original_price(rows, D("2026-09-20")) is None      # 前 7 天没有正常价 → 诚实 None
    assert pe.true_original_price([], D("2026-10-15")) is None and pe.true_original_price(rows, None) is None
    assert pe.true_original_price(rows, "bad") is None
    later = rows + [_row(5, D("2026-10-14"), factory=20, wholesale=35, retail=40, vip=28)]
    assert pe.true_original_price(later, D("2026-10-15")) == 30.0     # 涨价后 7 天内仍取最低


# ══ B9 客户手册 ═══════════════════════════════════════════════════════════
