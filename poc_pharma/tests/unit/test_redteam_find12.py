"""来源。

装机首日「员工监控板」500：`audit_log` 只由 observability 首次写留痕时懒建，交付`schema.sql` 里没有 → 首条留痕落库前的
  窗口期，直读该表的聚合端点必 500。锁两件：①交付 schema 真的建了表（根治·一处覆盖所有读端）；②读端取数失败诚实降级不
  裸抛。断供话术：中央网关的结构化拒绝（402 中文文案）一条都不匹配大脑侧特征，于是「积分耗尽」「实例被停用」都掉进「请
  再发一次」——顾客会一直重发。锁分场景话术 + 不误伤。
"""
from __future__ import annotations

import pathlib
import re

import pytest

from poc_pharma.shared import employee_monitor as em
from poc_pharma.shared import llm_retry

SCHEMA_SQL = (pathlib.Path(__file__).resolve().parents[2] / "db" / "schema.sql").read_text(
    encoding="utf-8"
)


# ══════════ ①：交付 schema 必须建表（根治） ══════════

@pytest.mark.parametrize("table", ["audit_log", "audit_chain_head", "monitor_acks"])
def test_delivery_schema_creates_audit_tables(table):
    """交付 schema.sql 必须预建这三张表——只靠运行时懒建 = 全新装机窗口期 500。"""
    assert re.search(rf"CREATE TABLE IF NOT EXISTS {table}\b", SCHEMA_SQL), (
        f"schema.sql 缺 {table} 建表 → 装机首日读端会 500（FIND-1 回归）"
    )


def test_schema_ddl_stays_in_sync_with_lazy_ddl():
    """schema.sql 的 audit DDL 与 observability 懒建 DDL 同源：字段/索引/链头种子行都要在。

    两边幂等互不冲突，但**字段漂移**会让「先建表的那一方」赢、另一方的查询炸——
    所以把关键子句逐条锁住（改一边必须同步改另一边）。
    """
    from poc_pharma.shared.observability import _AUDIT_SCHEMA_SQL

    for stmt in (
        "CREATE TABLE IF NOT EXISTS audit_log",
        "CREATE INDEX IF NOT EXISTS idx_audit_log_ts",
        "CREATE INDEX IF NOT EXISTS idx_audit_log_event",
        "ADD COLUMN IF NOT EXISTS chain_hash",
        "CREATE TABLE IF NOT EXISTS audit_chain_head",
        "INSERT INTO audit_chain_head(id, last_hash) VALUES (1, '') ON CONFLICT DO NOTHING",
    ):
        assert stmt in _AUDIT_SCHEMA_SQL, f"懒建 DDL 少了 {stmt}（本锁的基准变了）"
        assert stmt in SCHEMA_SQL, f"schema.sql 与懒建 DDL 漂移：缺 {stmt}"
    # 字段本身也要一致（audit_log 五列 + chain_hash）
    for col in ("audit_id", "ts", "trace_id", "event", "fields"):
        assert col in SCHEMA_SQL


# ══════════ ②：读端取数失败诚实降级（不 500·不假绿） ══════════

class BrokenConn:
    """模拟「audit_log 尚未建表」：fetch 一律抛 UndefinedTableError 同类异常。"""

    def __init__(self):
        self.fetches = 0

    async def execute(self, sql, *args):
        return None

    async def fetch(self, sql, *args):
        self.fetches += 1
        raise RuntimeError('relation "audit_log" does not exist')


async def test_aggregate_degrades_instead_of_raising():
    """留痕表缺席 → 返回空看板而不是抛（老板点监控板拿 200 空态，不是 500）。"""
    em._acks_ready = False
    board = await em.aggregate(BrokenConn(), days=7)

    assert board["error"] == "unavailable"
    assert board["people"] == [] and board["unattributed"] == []
    assert board["summary"]["risk_events_total"] == 0
    assert board["window_days"] == 7


async def test_degraded_board_is_honest_not_fake_green():
    """降级看板绝不冒充「零风险」——必须带 error 标记且话术说明「不代表零风险」。"""
    em._acks_ready = False
    board = await em.aggregate(BrokenConn(), days=7)

    assert "error" in board, "降级必须带 error，否则前端把空数据读成零风险"
    assert "不代表零风险" in board["note"]


async def test_degraded_board_keeps_same_shape():
    """降级看板与正常看板**结构一致**，前端不用写两套渲染（少一类白屏）。"""
    em._acks_ready = False
    degraded = await em.aggregate(BrokenConn(), days=7)
    for key in ("window_days", "activity_enabled", "alerts_enabled", "people",
                "unattributed", "category_totals", "summary", "note"):
        assert key in degraded, f"降级看板缺字段 {key}"
    for key in ("employees_with_risk", "open_high_alerts", "risk_events_total"):
        assert key in degraded["summary"]


async def test_normal_aggregate_unaffected():
    """回归：正常取数路径不受容错改造影响（照旧真聚合，不被 try 吞成空）。"""
    import datetime as dt

    from poc_pharma.tests.unit.test_employee_monitor import FakeConn

    em._acks_ready = False
    conn = FakeConn(risk=[{"op": "ou_x", "event": "rbac_denied", "cnt": 3,
                           "last_ts": dt.datetime(2026, 6, 15, 10, 0)}])
    board = await em.aggregate(conn, days=7)

    assert "error" not in board, "正常路径不该带 error"
    assert board["summary"]["risk_events_total"] == 3
    assert board["people"] and board["people"][0]["open_id"] == "ou_x"


# ══════════ 网关结构化拒绝 → 分场景体面话术 ══════════

class _GwError(Exception):
    """模拟客户端 SDK 把网关非 2xx 包成的 APIStatusError（带 status_code + 文案原文）。"""

    def __init__(self, msg, status_code):
        super().__init__(msg)
        self.status_code = status_code


async def _reply_for(exc):
    async def produce():
        raise exc
    return await llm_retry.reply_with_retry(produce, attempts=1, deadline=5, label="t")


async def test_points_exhausted_gets_topup_wording():
    """积分耗尽=老板能自助解决 → 给可操作的充值话术，绝不「请再发一次」。"""
    r = await _reply_for(_GwError("积分已用尽，请充值后继续", 402))

    assert r == llm_retry._NOPOINTS_FALLBACK
    assert "再发一次" not in r, "积分耗尽时诱导重发=装傻（再发多少次都失败）"


async def test_instance_suspended_gets_maintenance_wording():
    """实例被远程停用/欠费 → 维护话术（不对普通员工暴露「公司欠费了」）。"""
    r = await _reply_for(_GwError("该实例已停用或欠费，请联系服务商续费开通", 402))

    assert r == llm_retry._MAINTENANCE_FALLBACK
    assert "再发一次" not in r


async def test_integrity_lock_gets_maintenance_wording():
    """完整性校验未通过（403 锁定）→ 同样是账户级，重试无意义。"""
    r = await _reply_for(_GwError("实例完整性校验未通过，服务已锁定，请联系服务商", 403))

    assert r == llm_retry._MAINTENANCE_FALLBACK


async def test_unknown_402_still_account_level():
    """网关文案将来改了也别退化：402=中央明确拒绝，一律按账户级兜底。"""
    r = await _reply_for(_GwError("some future gateway wording", 402))

    assert r == llm_retry._MAINTENANCE_FALLBACK
    assert "再发一次" not in r


async def test_ordinary_error_still_safe_fallback():
    """不误伤：普通瞬时错误照旧走通用兜底（「请再发一次」在这里是**对**的）。"""
    r = await _reply_for(RuntimeError("some transient thing"))

    assert r == llm_retry._SAFE_FALLBACK


async def test_brain_outage_regression():
    """回归：大脑侧断粮（Anthropic 余额）仍出维护话术（哨兵批 #1 不能被改坏）。"""
    r = await _reply_for(_GwError("Your credit balance is too low", 400))

    assert r == llm_retry._MAINTENANCE_FALLBACK


def test_nopoints_wording_compliance():
    """新话术同样合规中性：无数字、无货币符号、无产品名 → 物理上不可能泄价。

    且只用「积分」口径——客户可见面禁 tokens/模型名/输入输出数字/美元。
    """
    w = llm_retry._NOPOINTS_FALLBACK
    assert not any(ch.isdigit() for ch in w)
    assert "¥" not in w and "￥" not in w and "$" not in w
    for banned in ("token", "tokens", "美元", "claude", "opus", "sonnet", "模型"):
        assert banned not in w.lower(), f"顾客可见话术出现禁词 {banned}"
    assert "积分" in w, "积分口径是客户可见面唯一允许的计量说法"
