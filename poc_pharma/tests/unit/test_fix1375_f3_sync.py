# ruff: noqa: N802
"""同步的可靠性（审计 reliability Y-4 / Y-5）。

- Y-4：CRM / 进销存刷新令牌——对方令牌接口一时不通（网络错 / 限流 / 5xx），中央回的是 HTTP 200 + failed；
        客户机不能把它当成「授权已失效」。中央回包带明确的 retryable，两侧同一个判定；
- Y-5：进销存官方接口每小时同步——这一轮一条记录都没拿到就不建批次；人工导入的批次不被接口批次挤出列表；
        没有任何记录的接口批次（以前留下的）过期清理。
"""
from __future__ import annotations

import inspect
import time
from typing import Any

import pytest

from poc_pharma.channels import connect


# ═══════════════ Y-4 两侧同一个判定 ═══════════════
@pytest.mark.parametrize(("body", "want"), [
    ({"status": "failed", "error": {"status": 0, "body": {}}}, True),                  # 中央到对方网络错
    ({"status": "failed", "error": {"status": 503, "body": {}}}, True),                # 对方 5xx
    ({"status": "failed", "error": {"status": 429, "body": {}}}, True),                # 对方限流
    ({"status": "failed", "error": {"status": 0, "body": {}, "reason": "identify"}}, True),
    ({"status": "failed", "error": {"status": 400, "body": {"error": "invalid_grant"}}}, False),   # 明确拒绝：确实失效
    ({"status": "failed", "error": {"status": 401, "body": {}}}, False),
    ({"status": "failed", "retryable": True, "error": {"status": 400}}, True),         # 中央明说了：以它为准
    ({"status": "failed", "retryable": False, "error": {"status": 503}}, False),
    ({"status": "failed"}, True),                                                      # 看不出对方回了什么：先当暂时的
    ({"status": "ok", "access_token": "x"}, False),
])
def test_Y4_暂时失败还是确实失效_一个判定(body: dict[str, Any], want: bool) -> None:
    assert connect.refresh_transient(body) is want


class _Req:
    def __init__(self, body: dict[str, Any], path_params: dict[str, str] | None = None) -> None:
        self._b = body
        self.path_params = path_params or {}
        self.headers: dict[str, str] = {}


# ═══════════════ Y-4 客户机：CRM ═══════════════
async def _crm_env(monkeypatch: pytest.MonkeyPatch, reply: tuple[int, dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from poc_pharma.channels import base
    from poc_pharma.shared import crm_store as store
    from poc_pharma.shared import crm_sync
    pub: dict[str, Any] = {"provider": "hubspot", "status": "ok", "last_sync": {"at": time.time() - 3600, "ok": True}}
    updates: list[dict[str, Any]] = []

    async def _load(eid: int, p: str) -> dict[str, Any]:
        return {**pub, "secrets": {"token": "old", "refresh": "r" * 40}, "expires_at": time.time() - 10, "extra": {}}

    async def _upd(eid: int, p: str, **f: Any) -> None:
        updates.append(f)
        pub.update(f)

    async def _broker(path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return reply

    class _R:
        async def get(self, k: str) -> None:
            return None

    async def _redis() -> Any:
        return _R()
    monkeypatch.setattr(base, "redis", _redis)
    monkeypatch.setattr(store, "load_conn", _load)
    monkeypatch.setattr(store, "update_public", _upd)
    monkeypatch.setattr(crm_sync, "_broker", _broker)
    return pub, updates


@pytest.mark.parametrize(("err_status", "kind"), [(0, "server"), (503, "server"), (429, "rate")])
async def test_Y4_审计复现_CRM_对方接口一时不通_不标授权失效_下一轮照常同步(
        monkeypatch: pytest.MonkeyPatch, err_status: int, kind: str) -> None:
    from poc_pharma.shared import crm_sync
    pub, updates = await _crm_env(monkeypatch, (200, {"status": "failed", "error": {"status": err_status, "body": {}}}))
    with pytest.raises(crm_sync.ConnError) as ei:
        await crm_sync.conn_for(7, "hubspot")
    assert ei.value.kind == kind and updates == []                     # 连接状态一个字没动、没有「请重新连接」
    assert pub["status"] == "ok" and crm_sync.due(pub, time.time() + 86400) is True      # 后台循环下一轮还会来
    assert kind in crm_sync.KIND_CN                                    # 连续失败的提醒里说得出人话


async def test_Y4_CRM_对方明确拒绝_才标授权失效(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import crm_sync
    pub, updates = await _crm_env(monkeypatch, (200, {"status": "failed",
                                                      "error": {"status": 400, "body": {"error": "invalid_grant"}}}))
    with pytest.raises(crm_sync.ConnError) as ei:
        await crm_sync.conn_for(7, "hubspot")
    assert ei.value.kind == "reconnect" and updates[0]["status"] == "error" and updates[0]["error"] == "reconnect"


# ═══════════════ Y-4 客户机：进销存 / 财务软件 ═══════════════
async def _erp_refresh(monkeypatch: pytest.MonkeyPatch, reply: tuple[int, dict[str, Any]]) -> tuple[bool, list[Any], list[str]]:
    from poc_pharma.shared import erp_connect as ec
    marks: list[dict[str, Any]] = []
    flags: list[str] = []

    async def _broker(method: str, path: str, body: Any = None, timeout: float = 15.0) -> tuple[int, dict[str, Any]]:
        return reply

    async def _upd(eid: int, key: str, **f: Any) -> None:
        marks.append(f)

    async def _flag(eid: int, key: str, why: str) -> None:
        flags.append(why)
    monkeypatch.setattr(connect, "_broker", _broker)
    monkeypatch.setattr(ec, "update_rec", _upd)
    monkeypatch.setattr(ec, "_flag_api_change", _flag)
    ok = await ec._refresh(7, "xero", {"status": "ok"}, {"token": "t", "refresh": "r" * 40})
    return ok, marks, flags


@pytest.mark.parametrize("err_status", [0, 503, 429])
async def test_Y4_审计复现_进销存_对方接口一时不通_不标需要重新授权(monkeypatch: pytest.MonkeyPatch, err_status: int) -> None:
    ok, marks, flags = await _erp_refresh(monkeypatch, (200, {"status": "failed", "error": {"status": err_status, "body": {}}}))
    assert ok is False and marks == [] and flags == []                 # 这一轮没刷成，但连接状态没动、没有提醒老板


async def test_Y4_进销存_对方明确拒绝_才标需要重新授权(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, marks, flags = await _erp_refresh(monkeypatch, (200, {"status": "failed",
                                                              "error": {"status": 400, "body": {"error": "invalid_grant"}}}))
    assert ok is False and marks == [{"status": "needs_reauth"}] and flags == ["auth"]
    ok, marks, flags = await _erp_refresh(monkeypatch, (403, {"error": "not bound"}))    # 中央说这把令牌不是这家的
    assert marks == [{"status": "needs_reauth"}]


# ═══════════════ Y-5 没有变化不建批次 ═══════════════
def _erp_mem(monkeypatch: pytest.MonkeyPatch, adapter: Any) -> tuple[Any, dict[str, dict[str, Any]]]:
    from poc_pharma.shared import erp_batches as eb
    from poc_pharma.shared import erp_connect as ec
    from poc_pharma.shared import erp_import as ei
    be = eb.use_memory()
    state: dict[str, dict[str, Any]] = {}

    async def _names() -> set[str]:
        return set()

    async def _sync_state(eid: int, key: str) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in state.items()}

    async def _put(eid: int, key: str, kind: str, st: dict[str, Any]) -> None:
        state[kind] = dict(st)
    monkeypatch.setattr(ei, "restricted_names", _names)
    monkeypatch.setattr(ec, "sync_state", _sync_state)
    monkeypatch.setattr(ec, "_put_state", _put)
    monkeypatch.setitem(ec.ADAPTERS, "xero", adapter)
    return be, state


async def test_Y5_审计复现_每小时一轮没有新数据_不建批次_人工导入的那一批一直在(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import erp_batches as eb
    from poc_pharma.shared import erp_connect as ec

    class _Empty:
        def __init__(self, rec: dict[str, Any], sec: dict[str, Any]) -> None:
            pass

        async def fetch(self, kind: str, since: Any, cursor: Any, client: Any) -> Any:
            return ec.Page(records=[], next=None, watermark=None, status=200)
    be, state = _erp_mem(monkeypatch, _Empty)
    mine = await eb.create_batch(7, 3, vendor="kingdee", edition="", kind="sales", via="file", name="十月订单.xlsx",
                                 sha="", mapping={}, rows_total=1200)
    await be.update(7, mine, status="done", rows_done=1200, assertions=4800)
    kinds = ec.SPECS["xero"].kinds
    for _hour in range(48):                                             # 两天·每小时一轮·对方一直没有新数据
        for kind in kinds:
            out = await ec._sync_kind(7, None, "xero", kind, {"label": "X"}, {"token": "t"}, None)
            assert out == {"status": "done", "error": "", "rows": 0, "batch": None}
    rows = await be.list(7, 10_000)
    assert [b["id"] for b in rows] == [mine]                            # 库里一条空批次都没有（原来两天 384 条）
    assert any(b["id"] == mine for b in await eb.list_batches(7))
    assert all(state[k].get("last_ok") and state[k].get("full_done") for k in kinds)     # 「数据截至」照常往前走


async def test_Y5_有新数据才建批次_出错但没拿到记录也不建(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import erp_batches as eb
    from poc_pharma.shared import erp_connect as ec
    plan: list[Any] = []

    class _Seq:
        def __init__(self, rec: dict[str, Any], sec: dict[str, Any]) -> None:
            pass

        async def fetch(self, kind: str, since: Any, cursor: Any, client: Any) -> Any:
            return plan.pop(0)
    be, state = _erp_mem(monkeypatch, _Seq)
    ingested: list[int] = []

    async def _ingest(eid: int, uid: Any, bid: int, **kw: Any) -> dict[str, int]:
        ingested.append(bid)
        return {"assertions": len(kw["records"]) * 2, "failed": 0, "masked": 0, "skipped": 0, "tainted": 0}
    monkeypatch.setattr(eb, "ingest_chunk", _ingest)
    plan.append(ec.Page(records=[], next=None, watermark=None, status=500))
    out = await ec._sync_kind(7, None, "xero", "sales", {"label": "X"}, {"token": "t"}, None)
    assert out["status"] == "failed" and out["batch"] is None and await be.list(7, 100) == []
    assert state["sales"]["last_err"] == "http_500"                    # 出错照实记在同步状态里（界面「官方接口」那一栏看得到）
    plan.extend([ec.Page(records=[{"a": "1"}, {"a": "2"}], next="p2", watermark=None, status=200),
                 ec.Page(records=[{"a": "3"}], next=None, watermark=None, status=200)])
    out = await ec._sync_kind(7, None, "xero", "sales", {"label": "X"}, {"token": "t"}, None)
    (b,) = await be.list(7, 100)
    assert out["status"] == "done" and out["rows"] == 3 and out["batch"] == b["id"] and ingested == [b["id"], b["id"]]
    assert b["via"] == "api" and b["rows_done"] == 3 and b["status"] == "done"       # 两页进同一个批次


async def test_Y5_列表里人工导入与接口同步分开取_接口批次再多也挤不掉人工的(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import erp_batches as eb
    be = eb.use_memory()
    mine = await eb.create_batch(7, 3, vendor="kingdee", edition="", kind="sales", via="file", name="十月订单.xlsx",
                                 sha="", mapping={}, rows_total=10)
    await be.update(7, mine, status="done", rows_done=10, assertions=40)
    for _ in range(300):                                                # 接口同步的批次（每个都有数据）远多于列表长度
        bid = await eb.create_batch(7, None, vendor="xero", edition="xero", kind="sales", via="api", name="Xero · 销售",
                                    sha="", mapping={}, rows_total=1)
        await be.update(7, bid, status="done", rows_done=1, assertions=4)
    items = await eb.list_batches(7)
    assert any(b["id"] == mine for b in items)
    api = [b for b in items if b["via"] == "api"]
    assert len(api) == eb.API_LIST_MAX and len(items) == eb.API_LIST_MAX + 1
    assert [b["id"] for b in items] == sorted((b["id"] for b in items), reverse=True)    # 仍是新 → 旧


async def test_Y5_没有任何记录的接口批次过期清理_有数据的和人工的不动(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import erp_batches as eb
    be = eb.use_memory()
    old = time.time() - 10 * 86400

    async def _mk(via: str, rows: int, at: float, status: str = "done") -> int:
        bid = await eb.create_batch(7, None, vendor="xero", edition="xero", kind="sales", via=via, name="x", sha="",
                                    mapping={}, rows_total=rows)
        await be.update(7, bid, status=status, rows_done=rows, assertions=rows * 2)
        be.rows[bid]["created_at"] = at
        return bid
    empty_old = await _mk("api", 0, old)
    empty_new = await _mk("api", 0, time.time())
    data_old = await _mk("api", 5, old)
    file_old = await _mk("file", 0, old, status="failed")
    running_old = await _mk("api", 0, old, status="running")
    assert await eb.prune_empty_api(7) == 1
    left = {b["id"] for b in await be.list(7, 100)}
    assert empty_old not in left and {empty_new, data_old, file_old, running_old} <= left
    from poc_pharma.shared import erp_connect as ec
    assert "prune_empty_api" in inspect.getsource(ec.run_round)
