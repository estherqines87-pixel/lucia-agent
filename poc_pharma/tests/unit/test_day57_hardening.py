"""加固批次回归：数据不丢、事不烂。

1. 台账死信：write_bitable_records 失败 → records 入死信（咽喉兜底）且仍然抛；
   capture 落库+喊 on-call；replay 成功→标记、失败→留队。
2. 审批单通知：真新建才喊 on-call；复用 PENDING 单不重复打扰。
3. KB 删除权：delete_source 同事务删 chunks+source，返回真实删除数。
4. 调度器：任意异常（含 KeyError）都进 _job_log，不再半静默逃逸。
"""

from __future__ import annotations

from typing import Any

import pytest

# ---------------- 假连接（与 test_day56 同款，多了 execute/transaction） ----------------


class _FakeTx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_exc: Any) -> None:
        return None


class _FakeConn:
    def __init__(self, fetchval_q: list[Any] | None = None,
                 execute_results: list[str] | None = None) -> None:
        self._fetchval_q = list(fetchval_q or [])
        self._exec_results = list(execute_results or [])
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, *a: Any) -> str:
        self.executed.append((sql, a))
        return self._exec_results.pop(0) if self._exec_results else "OK"

    async def fetchval(self, sql: str, *a: Any) -> Any:
        self.executed.append((sql, a))
        return self._fetchval_q.pop(0) if self._fetchval_q else None

    async def fetch(self, sql: str, *a: Any) -> list[Any]:
        self.executed.append((sql, a))
        return []

    def transaction(self) -> _FakeTx:
        return _FakeTx()


class _FakeAcquire:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self._conn

    async def __aexit__(self, *_exc: Any) -> None:
        return None


# ---------------- 1a. 咽喉兜底：写失败 → 入死信 + 仍然抛 ----------------


@pytest.mark.asyncio
async def test_台账写失败_入死信且仍然抛(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import bitable_dlq
    from poc_pharma.feishu import client as fclient

    captured: dict[str, Any] = {}

    async def _fake_capture(app_token: str, table_id: str, records: list, error: str) -> bool:
        captured.update(app_token=app_token, table_id=table_id, records=records, error=error)
        return True

    monkeypatch.setattr(bitable_dlq, "capture", _fake_capture)

    fc = fclient.FeishuClient(app_id="a", app_secret="s", mock_mode=False)

    async def _fake_token(self: Any) -> str:
        return "t"

    class _Resp:
        def json(self) -> dict:
            return {"code": 1254001, "msg": "FieldConvFail"}

    class _FakeHttp:
        async def post(self, *_a: Any, **_kw: Any) -> _Resp:
            return _Resp()

    monkeypatch.setattr(fclient.FeishuClient, "get_tenant_access_token", _fake_token)
    monkeypatch.setattr(fclient, "get_client", lambda: _FakeHttp())

    with pytest.raises(RuntimeError, match="1254001"):
        await fc.write_bitable_records("appX", "tblY", [{"客户": "测试"}])
    # 失败的 records 原样进了死信（不丢），错误原因带上（可排查）
    assert captured["table_id"] == "tblY"
    assert captured["records"] == [{"客户": "测试"}]
    assert "1254001" in captured["error"]


@pytest.mark.asyncio
async def test_台账mock模式_不触死信(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import bitable_dlq
    from poc_pharma.feishu.client import FeishuClient

    called: list[Any] = []

    async def _fake_capture(*a: Any, **kw: Any) -> bool:
        called.append(a)
        return True

    monkeypatch.setattr(bitable_dlq, "capture", _fake_capture)
    fc = FeishuClient(mock_mode=True)
    out = await fc.write_bitable_records("a", "t", [{"x": "1"}])
    assert out["code"] == 0 and not called


# ---------------- 1b. capture：落库 + 喊 on-call；杀开关旁路 ----------------


@pytest.mark.asyncio
async def test_死信capture_落库并通知(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import bitable_dlq
    from poc_pharma.shared import ops_notify

    monkeypatch.setenv("BITABLE_DLQ", "1")
    monkeypatch.setattr(bitable_dlq, "_schema_ready", True)
    conn = _FakeConn()
    monkeypatch.setattr(bitable_dlq, "get_connection", lambda: _FakeAcquire(conn))

    boss_msgs: list[str] = []
    vendor_msgs: list[str] = []

    async def _fake_oncall(text: str) -> bool:
        boss_msgs.append(text)
        return True

    async def _fake_vendor(text: str) -> bool:
        vendor_msgs.append(text)
        return True

    monkeypatch.setattr(ops_notify, "notify_oncall", _fake_oncall)
    monkeypatch.setattr(ops_notify, "notify_vendor", _fake_vendor)

    ok = await bitable_dlq.capture("appX", "tblY", [{"客户": "甲"}, {"客户": "乙"}], "boom")
    assert ok is True
    insert_sql, args = conn.executed[-1]
    assert "INSERT INTO bitable_dlq" in insert_sql
    assert args[1] == "tblY" and "甲" in args[2]
    # 老板侧：人话安抚，绝不出现命令行/技术黑话
    assert boss_msgs and "2 条" in boss_msgs[0]
    assert "docker" not in boss_msgs[0] and "bitable_dlq_replay" not in boss_msgs[0] and "table" not in boss_msgs[0]
    # 技术侧：补录命令走厂商渠道
    assert vendor_msgs and "bitable_dlq_replay" in vendor_msgs[0] and "tblY" in vendor_msgs[0]


@pytest.mark.asyncio
async def test_死信杀开关_BITABLE_DLQ为0时旁路(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import bitable_dlq

    monkeypatch.setenv("BITABLE_DLQ", "0")
    assert await bitable_dlq.capture("a", "t", [{"x": "1"}], "e") is False


# ---------------- 1c. replay：成功标记、失败留队、重放中不套娃 ----------------


@pytest.mark.asyncio
async def test_死信replay_成功标记失败留队(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import bitable_dlq

    rows = [
        {"dlq_id": 1, "app_token": "a", "table_id": "t1", "records": '[{"x": "1"}]',
         "error": "", "created_at": None},
        {"dlq_id": 2, "app_token": "a", "table_id": "t2", "records": '[{"x": "2"}]',
         "error": "", "created_at": None},
    ]

    async def _fake_pending(limit: int = 100, **_k) -> list[dict]:
        return rows

    monkeypatch.setattr(bitable_dlq, "pending", _fake_pending)
    conn = _FakeConn(fetchval_q=[True])   # 先拿补写互斥锁（pg_try_advisory_lock）
    monkeypatch.setattr(bitable_dlq, "get_connection", lambda: _FakeAcquire(conn))

    class _FakeFc:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def write_bitable_records(self, app_token: str, table_id: str, recs: list) -> dict:
            assert bitable_dlq._replaying.get() is True  # 重放中：再失败不得套娃入队
            if table_id == "t2":
                raise RuntimeError("still down")
            return {"code": 0}

    import poc_pharma.feishu.client as fclient
    monkeypatch.setattr(fclient, "FeishuClient", _FakeFc)

    res = await bitable_dlq.replay()
    assert res == {"pending": 2, "replayed": 1, "failed": 1}
    # 只有成功那条被标记 replayed_at；失败那条只记次数与错误、仍留队
    marked = [e for e in conn.executed if "replayed_at=NOW()" in e[0]]
    assert len(marked) == 1 and marked[0][1] == (1,)
    tried = [e for e in conn.executed if "attempts=COALESCE(attempts,0)+1" in e[0]]
    assert len(tried) == 1 and tried[0][1][0] == 2
    assert bitable_dlq._replaying.get() is False  # 重放结束标记复位


# ---------------- 2. 审批单通知 ----------------


@pytest.mark.asyncio
async def test_审批单_真新建才喊oncall(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import approval_gate as ag
    from poc_pharma.shared import ops_notify

    monkeypatch.setattr(ag, "_schema_ready", True)
    notified: list[str] = []

    async def _fake_notify(text: str, eid: object = None) -> bool:   # 真实签名新增 eid
        notified.append(text)
        return True

    monkeypatch.setattr(ops_notify, "notify_oncall", _fake_notify)

    # 新建：existing→None，INSERT→7 → 通知一次且带单号与处理命令
    conn = _FakeConn(fetchval_q=[None, 7])
    monkeypatch.setattr(ag, "get_connection", lambda: _FakeAcquire(conn))
    ticket = await ag.submit("oc_1", "sales", "给XX出30万合同", "大额须经老板审批")
    assert ticket == 7
    assert len(notified) == 1 and "#7" in notified[0] and "批准" in notified[0]
    assert "docker" not in notified[0]  # 老板可见消息零命令行

    # 复用 PENDING 单：existing→7 → 不再打扰
    conn2 = _FakeConn(fetchval_q=[7])
    monkeypatch.setattr(ag, "get_connection", lambda: _FakeAcquire(conn2))
    ticket2 = await ag.submit("oc_1", "sales", "给XX出30万合同", "大额须经老板审批")
    assert ticket2 == 7 and len(notified) == 1


# ---------------- 3. KB 删除权 ----------------


@pytest.mark.asyncio
async def test_kb删除_同事务删chunks和source_返回真实数(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import knowledge_base as kb

    monkeypatch.setattr(kb, "_schema_ready", True)
    conn = _FakeConn(execute_results=["DELETE 12", "DELETE 1"])
    monkeypatch.setattr(kb, "get_connection", lambda: _FakeAcquire(conn))

    res = await kb.delete_source("oc_1", "机密价目表.pdf")
    assert res == {"deleted_sources": 1, "deleted_chunks": 12}
    sqls = [e[0] for e in conn.executed]
    assert any("DELETE FROM kb_chunks" in s for s in sqls)
    assert any("DELETE FROM kb_sources" in s for s in sqls)
    # 不存在的资料：删 0 条如实返回
    conn2 = _FakeConn(execute_results=["DELETE 0", "DELETE 0"])
    monkeypatch.setattr(kb, "get_connection", lambda: _FakeAcquire(conn2))
    res2 = await kb.delete_source("oc_1", "不存在.pdf")
    assert res2["deleted_sources"] == 0


# ---------------- 4. 调度器任意异常留痕 ----------------


@pytest.mark.asyncio
async def test_调度器_KeyError也进job_log不再逃逸() -> None:
    from poc_pharma.shared.scheduler_base import AgentScheduler

    sched = AgentScheduler("cockpit")

    async def _boom() -> None:
        raise KeyError("factory_price")

    wrapped = sched._wrap_task(_boom, "morning_briefing", "晨报")
    await wrapped()  # 原实现这里会把 KeyError 抛给 APScheduler（不进 _job_log）
    rec = sched._job_log[-1]
    assert rec["status"] == "error"
    assert "KeyError" in rec["error"]


# ---------------- 5. 总线监听断线重连（哨兵 restart Redis 后互聊不再静默失效） ----------------


@pytest.mark.asyncio
async def test_总线监听_断线自动重订阅_消息不丢() -> None:
    import asyncio

    from poc_pharma.shared.redis_bus import AgentMessage, AgentMessageBus

    bus = AgentMessageBus.__new__(AgentMessageBus)  # 不走真连接
    bus.agent_name = "sales"
    bus._handlers = {}
    got: list[str] = []

    async def _h(msg: Any) -> None:
        got.append(msg.payload["x"])

    bus.on_message("*", _h)

    raw = {"type": "message",
           "data": AgentMessage(from_agent="nova", to_agent="sales",
                                msg_type="t", payload={"x": "hello"}).to_json()}

    class _PubsubDies:
        """第一轮 listen 抛连接错（模拟 Redis 被哨兵重启）。"""

        def listen(self):
            async def _gen():
                raise ConnectionError("redis restarted")
                yield  # pragma: no cover

            return _gen()

    class _PubsubOk:
        def listen(self):
            async def _gen():
                yield raw

            return _gen()

    bus.pubsub = _PubsubDies()
    resub: list[int] = []

    async def _fake_subscribe() -> None:
        resub.append(1)
        bus.pubsub = _PubsubOk()

    bus._subscribe = _fake_subscribe  # type: ignore[method-assign]

    task = asyncio.create_task(bus._listen_loop())
    await asyncio.wait_for(task, timeout=5)
    assert resub == [1]          # 断线后重订阅了一次
    assert got == ["hello"]      # 重连后的消息正常分发（不再静默失效）


# ---------------- 6. PDF 路径按请求隔离（并发派工不串号） ----------------


@pytest.mark.asyncio
async def test_pdf路径_并发任务互不串号() -> None:
    import asyncio

    from poc_pharma.agents.sales.agent import _LAST_PDF_VAR, PharmaSalesAgent

    agent = PharmaSalesAgent.__new__(PharmaSalesAgent)  # 只测隔离，不走 LLM

    async def _request(path: str) -> list[str]:
        _LAST_PDF_VAR.set([path])           # 模拟 ask() 内赋值
        await asyncio.sleep(0.01)           # 让另一个任务有机会"覆盖"
        return agent.take_last_pdf_paths()  # Nova 派工后的读取

    a, b = await asyncio.gather(_request("/tmp/a客户报价.pdf"), _request("/tmp/b客户报价.pdf"))
    assert a == ["/tmp/a客户报价.pdf"]  # 原实例属性写法这里会读到 b 的
    assert b == ["/tmp/b客户报价.pdf"]


# ---------------- 7. 对外 /chat 限流 ----------------


def test_chat限流_单IP超窗口上限被拒_其他IP不受累(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.concierge import service as svc

    monkeypatch.setattr(svc, "_RL_MAX", 3)
    monkeypatch.setattr(svc, "_RL_GLOBAL_MAX", 100)
    monkeypatch.setattr(svc, "_RL_WINDOW", 60.0)
    svc._rl_by_ip.clear()
    svc._rl_global.clear()

    t0 = 1000.0
    assert all(not svc.rate_limited("1.2.3.4", now=t0 + i) for i in range(3))
    assert svc.rate_limited("1.2.3.4", now=t0 + 3) is True   # 第 4 条被拒
    assert svc.rate_limited("5.6.7.8", now=t0 + 3) is False  # 别的 IP 不受累
    assert svc.rate_limited("1.2.3.4", now=t0 + 100) is False  # 窗口滑过后恢复


def test_chat限流_全局闸兜成本(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.concierge import service as svc

    monkeypatch.setattr(svc, "_RL_MAX", 100)
    monkeypatch.setattr(svc, "_RL_GLOBAL_MAX", 5)
    monkeypatch.setattr(svc, "_RL_WINDOW", 60.0)
    svc._rl_by_ip.clear()
    svc._rl_global.clear()

    t0 = 2000.0
    for i in range(5):
        assert svc.rate_limited(f"10.0.0.{i}", now=t0 + i) is False
    assert svc.rate_limited("10.0.0.99", now=t0 + 5) is True  # 全局 5 条满 → 新 IP 也拒
