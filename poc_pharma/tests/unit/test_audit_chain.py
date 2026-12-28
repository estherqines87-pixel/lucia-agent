"""审计链防篡改（借鉴①）契约锁：改行断链/删行断链/砍尾对不上链头/降级可见。"""
from __future__ import annotations

from datetime import UTC, datetime

from poc_pharma.shared.observability import chain_link, check_links


def _mk(n: int) -> tuple[list[dict], str]:
    """造一条 n 环的完好链，返回 (rows, 链头)。"""
    rows: list[dict] = []
    prev = ""
    for i in range(1, n + 1):
        ts = datetime(2026, 7, 21, 10, 0, i, tzinfo=UTC)
        fjson = f'{{"k": {i}}}'
        ch = chain_link(prev, i, ts, f"t{i}", "evt", fjson)
        rows.append({"audit_id": i, "ts": ts, "trace_id": f"t{i}", "event": "evt",
                     "chain_hash": ch, "fjson": fjson})
        prev = ch
    return rows, prev


def test_完好链_全绿() -> None:
    rows, head = _mk(6)
    r = check_links(rows, head)
    assert r["ok"] is True and r["checked"] == 6 and r["broken"] == [] and r["head_match"]


def test_改中间一行内容_下一环断链() -> None:
    rows, head = _mk(6)
    rows[2]["fjson"] = '{"k": 999}'          # 改第3行内容,没重算哈希 → 第3环自身对不上
    r = check_links(rows, head)
    assert r["ok"] is False and 3 in r["broken"]


def test_改行且重算自身哈希_后一环仍断() -> None:
    rows, head = _mk(6)
    rows[2]["fjson"] = '{"k": 999}'
    rows[2]["chain_hash"] = chain_link(rows[1]["chain_hash"], 3, rows[2]["ts"], "t3", "evt", '{"k": 999}')
    r = check_links(rows, head)                # 攻击者补算了第3环 → 第4环材料里的上环变了 → 断在4
    assert r["ok"] is False and 4 in r["broken"]


def test_删中间一行_断链() -> None:
    rows, head = _mk(6)
    del rows[3]
    r = check_links(rows, head)
    assert r["ok"] is False and r["broken"]


def test_砍掉最新几条_链头对不上() -> None:
    rows, head = _mk(6)
    r = check_links(rows[:4], head)
    assert r["ok"] is False and r["head_match"] is False


def test_降级未串链行_跳过且如实计数() -> None:
    rows, head = _mk(4)
    rows.insert(2, {"audit_id": 99, "ts": rows[2]["ts"], "trace_id": "", "event": "evt",
                    "chain_hash": "", "fjson": "{}"})   # 降级写入的无链行(不参与链)
    r = check_links(rows, head)
    assert r["ok"] is True and r["unchained"] == 1 and r["checked"] == 4


def test_全是历史遗留无链行_不误报() -> None:
    rows = [{"audit_id": i, "ts": datetime.now(UTC), "trace_id": "", "event": "e",
             "chain_hash": "", "fjson": "{}"} for i in range(1, 4)]
    r = check_links(rows, "somehead")
    assert r["ok"] is True and r["checked"] == 0 and r["unchained"] == 3


async def test_写入路径_串链成功与降级回退(monkeypatch) -> None:
    from poc_pharma.shared import observability as ob

    class _Tx:
        def __init__(self, fail: bool):
            self.fail = fail

        async def __aenter__(self):
            if self.fail:
                raise RuntimeError("head 表不存在")
            return self

        async def __aexit__(self, *a):
            return False

    class _Conn:
        def __init__(self, fail_tx: bool):
            self.fail_tx = fail_tx
            self.executed: list[tuple] = []

        def transaction(self):
            return _Tx(self.fail_tx)

        async def fetchrow(self, sql, *a):
            if "audit_chain_head" in sql:
                return {"last_hash": ""}
            if "RETURNING" in sql:
                self.executed.append((sql, a))
                return {"audit_id": 7, "ts": datetime(2026, 7, 21, tzinfo=UTC), "fjson": '{"x": 1}'}
            return None

        async def execute(self, sql, *a):
            self.executed.append((sql, a))

    class _Ctx:
        def __init__(self, conn):
            self.conn = conn

        async def __aenter__(self):
            return self.conn

        async def __aexit__(self, *a):
            return False

    for fail, expect_chain in ((False, True), (True, False)):
        conn = _Conn(fail)
        monkeypatch.setattr("poc_pharma.db.db_client.get_connection", lambda c=conn: _Ctx(c))
        ob._audit_schema_ready = True
        await ob._persist_decision("evt", "tr", {"x": 1})
        joined = " ".join(s for s, _ in conn.executed)
        if expect_chain:
            assert "UPDATE audit_chain_head" in joined and "SET chain_hash" in joined
        else:   # 链路故障 → 回退普通 INSERT,留痕不丢
            assert "INSERT INTO audit_log" in joined and "audit_chain_head" not in joined
