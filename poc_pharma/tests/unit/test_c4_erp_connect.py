# ruff: noqa: N802
"""进销存 / 财务软件官方接口——凭证没配一律即将开放（一个请求都不发）、只读（源码锁）、令牌没加密钥匙拒存、增量 + 分页 +
429 退避 + 断点续拉、401 经中央刷新一次、平台改接口进系统页提示并提醒老板、授权快过期提醒、内网地址校验、记进业务全景
时受管制品不出价；中央授权中转：只认本企业名下的刷新令牌、轮换换绑、pickup 交出即删、撤销只撤自己的。外部平台全部用替
身。"""
from __future__ import annotations

import inspect
import json
import re
import sys
import types
from typing import Any

import pytest

from poc_pharma.shared import erp_batches as eb
from poc_pharma.shared import erp_connect as ec
from poc_pharma.tests.unit._stable import stable


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.h: dict[str, dict[str, Any]] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, ex: int | None = None, nx: bool = False) -> bool:
        if nx and k in self.kv:
            return False
        self.kv[k] = v
        return True

    async def delete(self, *ks: str) -> int:
        n = 0
        for k in ks:
            n += int(self.kv.pop(k, None) is not None) + int(self.h.pop(k, None) is not None)
        return n

    async def expire(self, k: str, ttl: int) -> bool:
        return True

    async def incr(self, k: str) -> int:
        self.kv[k] = int(self.kv.get(k) or 0) + 1
        return int(self.kv[k])

    async def hset(self, k: str, f: str | None = None, v: Any = None, mapping: dict[str, Any] | None = None) -> int:
        self.h.setdefault(k, {})
        if mapping:
            self.h[k].update(mapping)
        if f is not None:
            self.h[k][f] = v
        return 1

    async def hget(self, k: str, f: str) -> Any:
        return self.h.get(k, {}).get(f)

    async def hgetall(self, k: str) -> dict[str, Any]:
        return dict(self.h.get(k, {}))

    async def hdel(self, k: str, f: str) -> int:
        return int(self.h.get(k, {}).pop(f, None) is not None)


class FakeBizview(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("poc_pharma.shared.bizview")
        self.rows: list[dict[str, Any]] = []

    def enabled(self, eid: int) -> bool:
        return True

    async def record_assertion(self, eid: int, **kw: Any) -> int:
        self.rows.append(kw)
        return len(self.rows)


class Resp:
    def __init__(self, status: int, body: Any, headers: dict[str, str] | None = None) -> None:
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self) -> Any:
        return self._body


class FakeClient:
    """按顺序回放预设的回包；记下每次请求（方法 / 网址 / 头 / 参数 / 体）。"""
    def __init__(self, script: list[Resp]) -> None:
        self.script, self.calls = list(script), []

    async def request(self, method: str, url: str, headers: Any = None, params: Any = None, json: Any = None) -> Resp:
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "params": params or {}, "json": json})
        return self.script.pop(0) if self.script else Resp(200, {})

    async def aclose(self) -> None:
        return None


@pytest.fixture
def w(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from cryptography.fernet import Fernet

    import poc_pharma.shared as pkg
    from poc_pharma.channels import connect
    from poc_pharma.shared import compute_guard, field_crypto, webauth
    r = FakeRedis()

    async def _gr() -> FakeRedis:
        return r
    monkeypatch.setattr(webauth, "_get_redis", _gr)

    async def _names() -> set[str]:
        return {"管制品A"}
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    bv = FakeBizview()
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", bv)
    monkeypatch.setattr(pkg, "bizview", bv, raising=False)
    eb.use_memory()
    eb._NO_EXTRA_KW["v"] = False            # 别的测试可能把「业务全景不认新参数」记成了真（进程内粘住）
    broker_calls: list[tuple[str, str, Any]] = []
    broker_replies: dict[str, tuple[int, dict[str, Any]]] = {"/erp/broker/config": (200, {"available": {
        "xero": True, "qbo": True, "netsuite": True}})}

    async def _broker(method: str, path: str, body: Any = None, timeout: float = 15.0) -> tuple[int, dict[str, Any]]:
        broker_calls.append((method, path, body))
        return broker_replies.get(path, (200, {}))
    monkeypatch.setattr(connect, "_broker", _broker)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example.test")
    ec._CFG.update(at=0.0, data=None)
    ec._HEALTH.clear()
    sleeps: list[float] = []

    async def _nosleep(s: float) -> None:
        sleeps.append(s)
    monkeypatch.setattr(ec.asyncio, "sleep", _nosleep)
    notes: list[str] = []

    async def _deliver(eid: Any, text: str, **kw: Any) -> bool:
        notes.append(text)
        return True
    from poc_pharma.shared import argus_notify
    monkeypatch.setattr(argus_notify, "deliver", _deliver)
    yield {"redis": r, "bv": bv, "calls": broker_calls, "replies": broker_replies, "sleeps": sleeps, "notes": notes}
    field_crypto._reset_for_test()


async def _connect_xero(w: dict[str, Any], *, expires_in: int = 1800) -> None:
    import time
    await ec.save_conn(5, "xero", {"label": "ABC Trading", "tenant_id": "t-1", "expires_at": int(time.time()) + expires_in,
                                   "status": "ok", "refresh_expires_at": int(time.time()) + 50 * 86400},
                       {"token": "AT-1", "refresh": "RT-1"})


def _contacts(n: int, start: int = 0) -> dict[str, Any]:
    return {"Contacts": [{"ContactID": f"c{i}", "Name": f"Cust {i}", "AccountNumber": f"A{i}", "EmailAddress": f"u{i}@x.co",
                          "Phones": [{"PhoneType": "DEFAULT", "PhoneNumber": "0123456789"}],
                          "UpdatedDateUTC": f"/Date({1762000000000 + i * 1000}+0000)/"} for i in range(start, start + n)]}


# ── 即将开放 / 只读 ──────────────────────────────────────────────────────────
async def test_没配中央地址_全部即将开放_一个请求都不发(w: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOUL_REMOTE_URL")
    import httpx

    def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("不许发请求")
    monkeypatch.setattr(httpx, "AsyncClient", _boom)
    items = {x["key"]: x for x in await ec.status(5)}
    assert {x["state"] for x in items.values()} == {"coming_soon"}
    assert w["calls"] == []
    assert "陪跑" in items["kingdee_k3cloud"]["reason"] and "导出文件" in items["yonyou_u8"]["reason"]
    assert items["grasp_cloud"]["state"] == "coming_soon" and items["kingdee_k3cloud"]["fields"]
    with pytest.raises(ec.SyncError) as e:
        await ec.sync(5, 1, "xero")
    assert e.value.code == "coming_soon"


async def test_中央说某家没配_那家即将开放_别家可连(w: dict[str, Any]) -> None:
    w["replies"]["/erp/broker/config"] = (200, {"available": {"xero": True, "qbo": False, "netsuite": False}})
    items = {x["key"]: x for x in await ec.status(5)}
    assert items["xero"]["state"] == "not_connected" and items["qbo"]["state"] == "coming_soon"


async def test_托管多租户_一律不开放(w: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    assert {x["state"] for x in await ec.status(5)} == {"coming_soon"}
    assert ec.health_notes() == []


def test_只读_源码里只有查询() -> None:
    src = inspect.getsource(ec)
    calls = re.findall(r'_http\("([A-Z]+)",\s*([^,]+),', src)
    assert calls and {m for m, _u in calls} <= {"GET", "POST"}
    for m, u in calls:
        if m == "POST":
            assert "suiteql" in u or "LOGIN" in u or "QUERY" in u, u
    for bad in ("Save.common", "BatchSave", "Submit.common", "Audit.common", "Delete.common", "\"PUT\"", "\"DELETE\"",
                "\"PATCH\"", "/batch", "sparse"):
        assert bad not in src, bad


def test_金蝶直连只用登录与查询两个服务() -> None:
    assert ec.KingdeeK3CloudAdapter.LOGIN.endswith("AuthService.LoginByAppSecret.common.kdsvc")
    assert ec.KingdeeK3CloudAdapter.QUERY.endswith("DynamicFormService.ExecuteBillQuery.common.kdsvc")


async def test_没有加密钥匙_拒存令牌(w: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import field_crypto
    monkeypatch.delenv("CONVO_ENC_KEY")
    field_crypto._reset_for_test()
    with pytest.raises(PermissionError):
        await ec.save_conn(5, "xero", {}, {"token": "x"})
    with pytest.raises(PermissionError):
        await ec.broker_start(5, "xero", "boss")


async def test_令牌加密存_界面视图里没有令牌(w: dict[str, Any]) -> None:
    await _connect_xero(w)
    raw = json.dumps(w["redis"].h)
    assert "AT-1" not in raw and "RT-1" not in raw
    view = json.dumps(await ec.status(5), ensure_ascii=False)
    assert "AT-1" not in view and "RT-1" not in view and "ABC Trading" in view


# ── 内网地址 ─────────────────────────────────────────────────────────────────
def test_内网地址校验() -> None:
    assert ec.check_base_url("http://192.168.1.10/k3cloud") == "http://192.168.1.10/k3cloud/"
    assert ec.check_base_url("https://abc.ik3cloud.com/k3cloud/") == "https://abc.ik3cloud.com/k3cloud/"
    for bad in ("http://127.0.0.1/k3cloud/", "http://localhost/x/", "http://169.254.169.254/latest/", "file:///etc/passwd",
                "ftp://10.0.0.1/", "http://user:pw@10.0.0.1/", "http://0.0.0.0/", "http://[::1]/"):
        with pytest.raises(ValueError):
            ec.check_base_url(bad)


async def test_金蝶直连_没开陪跑开关_即将开放_填凭证也拒(w: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ERP_DIRECT_PILOT", raising=False)
    with pytest.raises(LookupError):
        await ec.save_direct(5, "kingdee_k3cloud", {"base_url": "http://10.0.0.5/k3cloud/"}, "boss")


# ── 同步：增量 / 分页 / 退避 / 断点 ──────────────────────────────────────────────
async def test_Xero联系人_分页拉完_记进业务全景_个人信息只记指纹_数据截至(w: dict[str, Any]) -> None:
    await _connect_xero(w)
    cl = FakeClient([Resp(200, _contacts(100)), Resp(200, _contacts(30, 100))])
    out = await ec.sync(5, 1, "xero", ["customers"], client=cl)
    assert out["customers"]["status"] == "done" and out["customers"]["rows"] == 130
    assert [c["params"].get("page") for c in cl.calls] == [1, 2]
    assert cl.calls[0]["headers"]["xero-tenant-id"] == "t-1" and "If-Modified-Since" not in cl.calls[0]["headers"]
    rows = w["bv"].rows
    assert {r["source"] for r in rows} == {"erp:xero"} and all(r["legal_entity"] == "ABC Trading" for r in rows)
    assert "0123456789" not in json.dumps(rows) and "u1@x.co" not in json.dumps(rows)
    assert any(r["field"] == "custom:ContactID" for r in rows)                 # 对不上统一字段的原样保留
    st = (await ec.sync_state(5, "xero"))["customers"]
    assert st["full_done"] and st["cursor"] is None and st["since"] > 1762000000 and st["last_ok"]
    view = {x["key"]: x for x in await ec.status(5)}["xero"]
    assert view["state"] == "connected" and view["kinds"][0]["as_of"]
    # 第二次 = 增量（If-Modified-Since）
    cl2 = FakeClient([Resp(200, {"Contacts": []})])
    await ec.sync(5, 1, "xero", ["customers"], client=cl2)
    assert "If-Modified-Since" in cl2.calls[0]["headers"]


async def test_限流429_按RetryAfter退避_用完就停在这一页_下一轮从这页接着拉(w: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ERP_SYNC_MAX_RETRY", "2")
    await _connect_xero(w)
    rl = Resp(429, {}, {"retry-after": "7"})
    cl = FakeClient([Resp(200, _contacts(100)), rl, rl, rl])
    out = await ec.sync(5, 1, "xero", ["customers"], client=cl)
    assert out["customers"]["status"] == "paused" and w["sleeps"][:2] == [7.0, 7.0]
    st = (await ec.sync_state(5, "xero"))["customers"]
    assert st["cursor"] == "2" and not st.get("full_done")
    cl2 = FakeClient([Resp(200, _contacts(5, 100))])
    out = await ec.sync(5, 1, "xero", ["customers"], client=cl2)
    assert cl2.calls[0]["params"]["page"] == 2 and out["customers"]["status"] == "done"


async def test_首次全量_每轮页数有上限_断点留着下一轮接着拉(w: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ERP_SYNC_MAX_PAGES", "2")
    await _connect_xero(w)
    cl = FakeClient([Resp(200, _contacts(100)), Resp(200, _contacts(100, 100))])
    out = await ec.sync(5, 1, "xero", ["customers"], client=cl)
    assert out["customers"]["status"] == "paused" and out["customers"]["error"] == "page_budget"
    st = (await ec.sync_state(5, "xero"))["customers"]
    assert st["cursor"] == "3" and not st.get("full_done") and not st.get("since")
    cl2 = FakeClient([Resp(200, _contacts(10, 200))])
    out = await ec.sync(5, 1, "xero", ["customers"], client=cl2)
    assert cl2.calls[0]["params"]["page"] == 3 and out["customers"]["status"] == "done"
    assert (await ec.sync_state(5, "xero"))["customers"]["full_done"] is True


async def test_令牌过期_401经中央刷新一次_轮换的刷新令牌立刻存(w: dict[str, Any]) -> None:
    await _connect_xero(w)
    w["replies"]["/erp/xero/refresh"] = (200, {"status": "ok", "access_token": "AT-2", "refresh_token": "RT-2", "expires_in": 1800})
    cl = FakeClient([Resp(401, {}), Resp(200, _contacts(3))])
    out = await ec.sync(5, 1, "xero", ["customers"], client=cl)
    assert out["customers"]["status"] == "done"
    assert cl.calls[1]["headers"]["Authorization"] == "Bearer AT-2"
    assert ("POST", "/erp/xero/refresh") in [(m, p) for m, p, _b in w["calls"]]
    _rec, sec = await ec.load_conn(5, "xero")  # type: ignore[misc]
    assert sec == {"token": "AT-2", "refresh": "RT-2"}


async def test_刷新被拒_标授权失效_提醒老板_系统页有提示(w: dict[str, Any]) -> None:
    from poc_pharma.shared import go_live
    await _connect_xero(w, expires_in=-10)
    w["replies"]["/erp/xero/refresh"] = (403, {"error": "not bound"})
    with pytest.raises(ec.SyncError) as e:
        await ec.sync(5, 1, "xero", client=FakeClient([]))
    assert e.value.code == "needs_reauth"
    assert w["notes"] and "重新连接" in w["notes"][0]
    assert any("重新连接" in n for n in go_live.system_notes())
    assert {x["key"]: x for x in await ec.status(5)}["xero"]["state"] == "needs_reauth"


async def test_平台改接口_弃用响应头_停这一类_提醒一次_系统页提示(w: dict[str, Any]) -> None:
    from poc_pharma.shared import go_live
    await _connect_xero(w)
    cl = FakeClient([Resp(200, _contacts(2), {"deprecation": "@1767225600", "sunset": "Wed, 01 Jul 2026 00:00:00 GMT"})])
    out = await ec.sync(5, 1, "xero", ["customers"], client=cl)
    assert out["customers"]["status"] == "api_changed" and out["customers"]["error"] == "deprecation"
    assert any("已弃用或已变更" in n for n in go_live.system_notes())
    st = (await ec.sync_state(5, "xero"))["customers"]
    assert not st.get("full_done") and st["last_err"] == "deprecation"
    cl = FakeClient([Resp(410, {})])
    out = await ec.sync(5, 1, "xero", ["customers"], client=cl)
    assert out["customers"]["error"] == "gone" and len(w["notes"]) == 1                 # 同一类每天只提醒一次


def test_改接口识别规则() -> None:
    assert ec.api_change(410, {}, {}) == "gone"
    assert ec.api_change(200, {}, {"Deprecation": "true"}) == "deprecation"
    assert ec.api_change(200, {}, {"Warning": '299 - "Deprecated API"'}) == "deprecation"
    assert ec.api_change(400, {"Message": "This minorversion is no longer supported"}, {}) == "deprecation"
    assert ec.api_change(400, {"Message": "Validation failed"}, {}) == ""
    assert ec.api_change(200, {"deprecated_field": 1}, {}) == ""                         # 正常回包里带这个词不算


async def test_Xero发票行_受管制品不出价_应收按AmountDue(w: dict[str, Any]) -> None:
    await _connect_xero(w)
    inv = {"Invoices": [{"InvoiceNumber": "INV-1", "Type": "ACCREC", "Status": "AUTHORISED", "Contact": {"Name": "ABC"},
                         "DateString": "2026-11-01T00:00:00", "DueDateString": "2026-12-01T00:00:00", "Total": 300,
                         "AmountDue": 120, "CurrencyCode": "MYR", "UpdatedDateUTC": "/Date(1762000000000+0000)/",
                         "LineItems": [{"ItemCode": "P1", "Description": "Widget", "Quantity": 1, "UnitAmount": 100,
                                        "LineAmount": 100},
                                       {"ItemCode": "RX", "Description": "管制品A", "Quantity": 2, "UnitAmount": 88,
                                        "LineAmount": 176}]}]}
    out = await ec.sync(5, 1, "xero", ["sales", "receivables"], client=FakeClient([Resp(200, inv), Resp(200, inv)]))
    assert out["sales"]["rows"] == 2 and out["receivables"]["rows"] == 1
    lines = [r for r in w["bv"].rows if r["field"] == "line_item"]
    assert lines[0]["value"]["amount"] == "100" and lines[0]["currency"] == "MYR"
    assert "price" not in lines[1]["value"] and "176" not in stable(lines[1])
    due = [r for r in w["bv"].rows if r["field"] == "amount_due"]
    assert due and due[0]["value"] == "120"


async def test_QuickBooks_查询语句_增量与分页(w: dict[str, Any]) -> None:
    import time
    await ec.save_conn(5, "qbo", {"label": "Q", "realm_id": "9130", "expires_at": int(time.time()) + 1800, "status": "ok"},
                       {"token": "AT", "refresh": "RT"})
    rows = [{"Id": str(i), "DisplayName": f"C{i}", "MetaData": {"LastUpdatedTime": "2026-11-01T10:00:00-08:00"}}
            for i in range(1000)]
    cl = FakeClient([Resp(200, {"QueryResponse": {"Customer": rows}}), Resp(200, {"QueryResponse": {}})])
    out = await ec.sync(5, 1, "qbo", ["customers"], client=cl)
    assert out["customers"]["rows"] == 1000
    q1, q2 = cl.calls[0]["params"]["query"], cl.calls[1]["params"]["query"]
    assert "STARTPOSITION 1 MAXRESULTS 1000" in q1 and "STARTPOSITION 1001" in q2
    assert "/v3/company/9130/query" in cl.calls[0]["url"] and cl.calls[0]["params"]["minorversion"] == "75"
    cl2 = FakeClient([Resp(200, {"QueryResponse": {}})])
    await ec.sync(5, 1, "qbo", ["customers"], client=cl2)
    assert "MetaData.LastUpdatedTime >" in cl2.calls[0]["params"]["query"]


async def test_授权快过期_提醒老板一次(w: dict[str, Any]) -> None:
    import time
    await _connect_xero(w)
    await ec.update_rec(5, "xero", refresh_expires_at=int(time.time()) + 3 * 86400)
    assert await ec.check_expiry(5) == ["xero"]
    await ec.check_expiry(5)
    assert len(w["notes"]) == 1 and "到期" in w["notes"][0]


async def test_断开_请中央撤销_本机令牌与断点删掉(w: dict[str, Any]) -> None:
    await _connect_xero(w)
    w["replies"]["/erp/xero/revoke"] = (200, {"ok": True, "revoked": True})
    out = await ec.disconnect(5, "xero")
    assert out["revoked"] and await ec.load_conn(5, "xero") is None


async def test_授权结果取回_加密存好_清旧断点(w: dict[str, Any]) -> None:
    w["replies"]["/erp/xero/start"] = (200, {"session": "s" * 24, "launch_url": "https://central.example.test/connect/erp/xero?s=x"})
    st = await ec.broker_start(5, "xero", "boss")
    w["replies"]["/erp/xero/pickup"] = (200, {"status": "ready", "bundle": {
        "token": "AT-9", "refresh": "RT-9", "tenant_id": "t-9", "org_name": "Org 9", "expires_at": 9999999999}})
    await w["redis"].hset("erpsync:5:xero", "customers", json.dumps({"cursor": "3"}))
    assert (await ec.broker_progress(5, "xero", st["session"]))["status"] == "done"
    rec, sec = await ec.load_conn(5, "xero")  # type: ignore[misc]
    assert rec["tenant_id"] == "t-9" and sec["refresh"] == "RT-9" and await ec.sync_state(5, "xero") == {}
    assert (await ec.broker_progress(6, "xero", st["session"]))["status"] == "failed"          # 别的企业取不到


# ── 中央授权中转 ─────────────────────────────────────────────────────────────
def _req(path_params: dict[str, str], query: str = "") -> Any:
    from starlette.requests import Request
    return Request({"type": "http", "method": "GET", "path": "/", "path_params": path_params,
                    "query_string": query.encode(), "headers": []})
