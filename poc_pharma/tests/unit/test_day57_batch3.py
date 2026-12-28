"""回归：留痕耐久、重试防重、大额数字阈值、验签先于去重。

1. log_decision 双写 Postgres audit_log（stdout 随容器蒸发的根治）；AUDIT_DB=0 旁路。
2. reply_with_retry：失败但已有副作用（台账已写/文件已生成）→ 不整体重跑，
   改发防重兜底（绝不说"请再发一次"）；无副作用照常重试。
3. risk_check 大额数字阈值：金额达线+交易动作词 → 强制审批；查询语境/小额不误拦；
   既有关键词规则零回归。
4. webhook.token_ok：prod 未配 fail-closed / dev 宽松 / 错 token 拒——main 在去重前先调它。
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest

# ---------------- 1. 留痕落库 ----------------


class _FakeConn:
    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, *a: Any) -> str:
        self.executed.append((sql, a))
        return "OK"


class _FakeAcquire:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self._conn

    async def __aexit__(self, *_exc: Any) -> None:
        return None


@pytest.mark.asyncio
async def test_log_decision_落库_带trace与事件(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.db.db_client as dbc
    from poc_pharma.shared import observability as obs

    monkeypatch.setenv("AUDIT_DB", "1")
    monkeypatch.setattr(obs, "_audit_schema_ready", False)
    conn = _FakeConn()
    monkeypatch.setattr(dbc, "get_connection", lambda: _FakeAcquire(conn))

    obs.log_decision("risk_block", keyword="大额", reason="须审批")
    for _ in range(50):  # 等 fire-and-forget 任务跑完
        if not obs._audit_tasks:
            break
        await asyncio.sleep(0.01)

    sqls = [e[0] for e in conn.executed]
    assert any("CREATE TABLE IF NOT EXISTS audit_log" in s for s in sqls)  # 幂等建表
    inserts = [e for e in conn.executed if "INSERT INTO audit_log" in e[0]]
    assert len(inserts) == 1
    _, args = inserts[0]
    assert args[1] == "risk_block" and "大额" in args[2]


@pytest.mark.asyncio
async def test_log_decision_AUDIT_DB为0_不落库只stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.db.db_client as dbc
    from poc_pharma.shared import observability as obs

    monkeypatch.setenv("AUDIT_DB", "0")
    conn = _FakeConn()
    monkeypatch.setattr(dbc, "get_connection", lambda: _FakeAcquire(conn))
    obs.log_decision("anything", x=1)
    await asyncio.sleep(0.02)
    assert conn.executed == []  # 密闭：单测/显式关闭时绝不碰库


# ---------------- 2. 重试防重 ----------------


@pytest.mark.asyncio
async def test_重试_失败但已有副作用_不重跑发防重兜底() -> None:
    from poc_pharma.shared.llm_retry import (
        _DUPLICATE_GUARD_REPLY,
        mark_side_effect,
        reply_with_retry,
    )

    calls: list[int] = []

    async def _produce() -> str:
        calls.append(1)
        mark_side_effect()  # 模拟：台账已写/PDF 已生成
        raise TimeoutError("末轮 LLM 总结超时")

    sent: list[str] = []

    async def _send(txt: str) -> None:
        sent.append(txt)

    out = await reply_with_retry(_produce, _send, attempts=2, label="t")
    assert len(calls) == 1  # 有副作用→绝不重跑第二次
    assert out == _DUPLICATE_GUARD_REPLY
    assert sent == [_DUPLICATE_GUARD_REPLY]
    assert "再发一次" not in out  # 防重兜底绝不诱导重复提交


@pytest.mark.asyncio
async def test_重试_无副作用照常重试到成功() -> None:
    from poc_pharma.shared.llm_retry import reply_with_retry

    calls: list[int] = []

    async def _produce() -> str:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("瞬时错误")
        return "第二次成功"

    out = await reply_with_retry(_produce, attempts=2, label="t")
    assert out == "第二次成功" and len(calls) == 2  # 行为零回归


def test_防重兜底文案_合规中性无数字() -> None:
    from poc_pharma.shared.llm_retry import _DUPLICATE_GUARD_REPLY

    assert not re.search(r"\d", _DUPLICATE_GUARD_REPLY)
    assert "¥" not in _DUPLICATE_GUARD_REPLY and "￥" not in _DUPLICATE_GUARD_REPLY


# ---------------- 3. 大额数字阈值 ----------------


def test_大额_金额加动作词_强制审批() -> None:
    from poc_pharma.shared.risk_control import risk_check

    blocked, reason = risk_check("给示例连锁药店B出30万的合同")
    assert blocked and "审批" in reason and "300,000" in reason
    blocked2, reason2 = risk_check("按 ¥80,000 走一单付款")
    assert blocked2 and "审批" in reason2


def test_大额_查询语境与小额_不误拦() -> None:
    from poc_pharma.shared.risk_control import risk_check

    assert risk_check("查一下12万的订单到哪了")[0] is False   # 查询语境（无创建类动作词）
    assert risk_check("采购 3000 元的试剂")[0] is False        # 小额
    assert risk_check("我们去年营收100万")[0] is False          # 陈述无动作词
    assert risk_check("查 C00143 的客户档案")[0] is False       # 裸数字非金额


def test_大额_既有关键词规则零回归() -> None:
    from poc_pharma.shared.risk_control import risk_check

    blocked, reason = risk_check("这单走大额特批")
    assert blocked and "审批" in reason
    blocked2, _ = risk_check("阿莫西林是处方药吗")
    assert blocked2  # 处方药资质规则不动


# ---------------- 4. webhook.token_ok（main 去重前的前置闸） ----------------


def test_token_ok_三态(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu.webhook import FeishuWebhook

    monkeypatch.setenv("APP_ENV", "prod")
    assert FeishuWebhook(verification_token="").token_ok({"header": {}}) is False  # prod fail-closed
    wh = FeishuWebhook(verification_token="tok_a")
    assert wh.token_ok({"header": {"token": "bad"}}) is False
    assert wh.token_ok({"header": {"token": "tok_a"}}) is True
    monkeypatch.setenv("APP_ENV", "dev")
    assert FeishuWebhook(verification_token="").token_ok({"header": {}}) is True  # dev 宽松
