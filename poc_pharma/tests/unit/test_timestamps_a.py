"""全系统时间戳 组行为锁。

A1 客户最近联系/档案更新（customers.last_contact_at / updated_at）
A2 账号最后登录 + 闲置账号提醒（app_users.last_login_at / idle_notified_at·account_watch）
A3 激活码有效期（cdk_codes.expires_at）
A4 邀请码有效期（signup_codes.expires_at）
A5 实例密钥：只存 id_pepper，换盐=全部哈希失效，**不做轮换**（源码锁）

DB 全桩（monkeypatch db_client.get_connection）；「现在」走 shared/clock。
"""
from __future__ import annotations

import inspect
import pathlib
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest

from poc_pharma.shared import account_watch, clock, customer_touch, points, tenant, webauth

ROOT = pathlib.Path(__file__).resolve().parents[3]


# ── 公共假连接 ──
class _Conn:
    def __init__(self, fetch_rows: Any = None, row: Any = None, fail_ddl: bool = False):
        self.sqls: list[tuple[str, tuple]] = []
        self.fetch_rows = fetch_rows   # list 或 callable(sql)->list
        self.row = row                 # dict 或 callable(sql)->dict|None
        self.fail_ddl = fail_ddl

    async def execute(self, q: str, *a: Any):
        if self.fail_ddl and q.lstrip().upper().startswith("ALTER TABLE"):
            raise RuntimeError("no ddl permission")
        self.sqls.append((q, a))
        return "UPDATE 1" if q.lstrip().upper().startswith("UPDATE") else "OK"

    async def fetchrow(self, q: str, *a: Any):
        self.sqls.append((q, a))
        return self.row(q) if callable(self.row) else self.row

    async def fetch(self, q: str, *a: Any):
        self.sqls.append((q, a))
        if callable(self.fetch_rows):
            return self.fetch_rows(q)
        return list(self.fetch_rows or [])

    async def fetchval(self, q: str, *a: Any):
        self.sqls.append((q, a))
        return None

    @asynccontextmanager
    async def transaction(self):
        yield


class _CM:
    def __init__(self, c: Any):
        self.c = c

    async def __aenter__(self):
        return self.c

    async def __aexit__(self, *a):
        return False


def _patch_db(monkeypatch, conn: Any) -> None:
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", lambda *a, **k: _CM(conn))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    """每条用例：列缓存归零、租户缓存归零、单租户口径（除非用例自己开多租户）。"""
    monkeypatch.setattr(customer_touch, "_COLS_OK", False)
    monkeypatch.setattr(account_watch, "_COLS_OK", False)
    monkeypatch.setattr(points, "_EXPIRES_COL_READY", False)
    monkeypatch.setattr(points, "_EXPIRES_COL_OK", False)
    monkeypatch.setattr(webauth, "_signup_ready", {})
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    tenant.reset_cache()
    yield
    tenant.reset_cache()


def _updates(conn: _Conn, table: str) -> list[tuple[str, tuple]]:
    return [(q, a) for q, a in conn.sqls if q.lstrip().startswith(f"UPDATE {table}")]


# ═══════════════ A1 客户最近联系 / 档案更新 ═══════════════

async def test_a1_touch_contact_by_name_refreshes_both_cols_after_ddl(monkeypatch):
    conn = _Conn()
    _patch_db(monkeypatch, conn)
    assert await customer_touch.touch_contact(customer_name="协和医院") is True
    ddl = [q for q, _ in conn.sqls if "ADD COLUMN IF NOT EXISTS" in q]
    assert any("last_contact_at" in q for q in ddl) and any("updated_at" in q for q in ddl), "老库先幂等补列"
    (q, a), = _updates(conn, "customers")
    assert "last_contact_at = $2, updated_at = $2" in q and "customer_name = $1" in q
    assert a[0] == "协和医院" and a[1].tzinfo is not None, "时间走 clock.now_local（带时区）"
    assert "OR enterprise_id IS NULL" not in q


async def test_a1_touch_by_id_beats_name_and_updated_only_skips_contact(monkeypatch):
    conn = _Conn()
    _patch_db(monkeypatch, conn)
    await customer_touch.touch_updated(customer_name="协和医院", customer_id="C00143")
    (q, a), = _updates(conn, "customers")
    assert "customer_id = $1" in q and a[0] == "C00143", "有 ID 用 ID 精确匹配"
    assert "updated_at = $2" in q and "last_contact_at" not in q, "改档案≠联系过"


async def test_a1_touch_multi_tenant_filters_and_fail_closed(monkeypatch):
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    conn = _Conn()
    _patch_db(monkeypatch, conn)
    assert await customer_touch.touch_contact(customer_name="协和医院", eid=7) is True
    q, a = _updates(conn, "customers")[-1]
    assert "enterprise_id = $2" in q and a[1] == 7
    conn.sqls.clear()
    tenant.reset_cache()
    # 归属解析不出（无 operator·多租户 own_eid=None）→ AND FALSE 不写
    await customer_touch.touch_contact(customer_name="协和医院")
    q, _ = _updates(conn, "customers")[-1]
    assert " AND FALSE" in q


async def test_a1_touch_fail_soft_never_raises(monkeypatch):
    import poc_pharma.db.db_client as dbc

    def _boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(dbc, "get_connection", _boom)
    assert await customer_touch.touch_contact(customer_name="x") is False
    assert await customer_touch.touch_updated(customer_name="x") is False
    # 没名没 ID → 不写不抛
    conn = _Conn()
    _patch_db(monkeypatch, conn)
    assert await customer_touch.touch_contact() is False and not _updates(conn, "customers")


async def test_a1_ddl_failure_degrades_without_writing(monkeypatch):
    conn = _Conn(fail_ddl=True)
    _patch_db(monkeypatch, conn)
    assert await customer_touch.touch_contact(customer_name="协和医院") is False
    assert not _updates(conn, "customers"), "列补不上=本次不写（下次再试，不永久放弃）"
    assert customer_touch._COLS_OK is False


async def test_a1_record_follow_up_touches_only_after_ledger_success(monkeypatch):
    from poc_pharma.agents.client.capabilities import follow_up_to_bitable as fub
    calls: list[str] = []

    class _FC:
        def __init__(self, **k):
            pass

    async def _ledger(fc, slug, records):
        return None

    async def _touch(customer_name="", customer_id="", eid=None):
        calls.append(customer_name)
        return True

    monkeypatch.setattr(fub, "FeishuClient", _FC)
    monkeypatch.setattr(fub, "write_ledger", _ledger)
    monkeypatch.setattr(customer_touch, "touch_contact", _touch)
    out = await fub.record_follow_up_to_bitable("示例连锁药店B", "电话", "提醒续约", "已回复")
    assert out["recorded"] is True and out["last_contact_updated"] is True and calls == ["示例连锁药店B"]
    assert "recorded_at" in out and len(out["recorded_at"]) == 16

    async def _boom(fc, slug, records):
        raise RuntimeError("feishu 503")
    monkeypatch.setattr(fub, "write_ledger", _boom)
    with pytest.raises(RuntimeError):
        await fub.record_follow_up_to_bitable("示例连锁药店B", "电话", "x", "y")
    assert calls == ["示例连锁药店B"], "台账没写成功=没联系过，不刷"


async def test_a1_schedule_visit_touches_only_on_success(monkeypatch):
    from poc_pharma.agents.client.capabilities import schedule_visit as sv
    calls: list[str] = []

    async def _touch(customer_name="", customer_id="", eid=None):
        calls.append(customer_name)
        return True
    monkeypatch.setattr(customer_touch, "touch_contact", _touch)

    async def _ok(**k):
        return {"ok": True, "visit": k["customer"]}
    monkeypatch.setattr(sv, "add_visit", _ok)
    out = await sv.schedule_customer_visit("仁和药房", "2026-10-09 15:00")
    assert out["last_contact_updated"] is True and calls == ["仁和药房"]

    async def _err(**k):
        return {"error": "客户名不能为空"}
    monkeypatch.setattr(sv, "add_visit", _err)
    out = await sv.schedule_customer_visit("")
    assert "error" in out and "last_contact_updated" not in out and calls == ["仁和药房"]


async def test_a1_save_profile_refreshes_updated_at_not_contact(monkeypatch):
    from poc_pharma.db import customer_profile as store
    conn = _Conn(row=None)
    monkeypatch.setattr(store, "get_connection", lambda *a, **k: _CM(conn))
    r = await store.save_profile("协和医院", {"institution_type": "医院"}, updated_by="ou_x", eid=3)
    assert "error" not in r
    ups = _updates(conn, "customers")
    assert len(ups) == 1 and "updated_at = $" in ups[0][0] and "last_contact_at" not in ups[0][0]
    assert ups[0][1][0] == "协和医院"


async def test_a1_save_profile_touch_failure_does_not_break_profile(monkeypatch):
    from poc_pharma.db import customer_profile as store
    conn = _Conn(row=None)
    monkeypatch.setattr(store, "get_connection", lambda *a, **k: _CM(conn))

    async def _boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(customer_touch, "touch", _boom)
    r = await store.save_profile("协和医院", {"institution_type": "医院"}, eid=3)
    assert r.get("customer_name") == "协和医院" and "error" not in r


async def test_a1_lookup_customer_carries_last_contact_line(monkeypatch):
    import poc_pharma.agents.client.capabilities.lookup_customer as lc
    eight = clock.now_local() - timedelta(days=8, hours=2)

    async def _fetch(cid):
        return {"customer_name": "协和医院", "last_contact_at": eight}
    monkeypatch.setattr(lc, "fetch_customer_by_id", _fetch)
    out = await lc.lookup_customer_by_id("C00143")
    assert out["last_contact"] == f"最近联系：{eight.strftime('%Y-%m-%d')}（8 天前）"

    async def _fetch_none(cid):
        return {"customer_name": "协和医院"}   # 老库没这列
    monkeypatch.setattr(lc, "fetch_customer_by_id", _fetch_none)
    assert (await lc.lookup_customer_by_id("C00143"))["last_contact"] == "从未记录联系"


def test_a1_contact_line_formats():
    assert customer_touch.contact_line(None) == "从未记录联系"
    assert customer_touch.contact_line("") == "从未记录联系"
    assert customer_touch.contact_line("garbage") == "从未记录联系"
    now = clock.now_local()
    assert customer_touch.contact_line(now) == f"最近联系：{now.strftime('%Y-%m-%d')}（今天）"
    assert customer_touch.ago_or_never(None) == "从未"
    assert customer_touch.ago_or_never(now - timedelta(days=3, hours=1)) == "3 天前"


async def test_a1_follow_up_gaps_rows_carry_last_contact(monkeypatch):
    from poc_pharma.agents.client.capabilities import follow_up_gaps as fg
    from poc_pharma.shared import operator_context
    monkeypatch.setattr(operator_context, "get_operator", lambda: "")
    five = clock.now_local() - timedelta(days=5, hours=1)

    def _rows(q: str):
        if "LEFT JOIN orders" in q:
            return [{"customer_name": "A", "tier": "A", "is_vip": True, "last_order": None,
                     "days_ago": -1, "last_contact": five}]
        if "customer_agreements" in q:
            return [{"customer_name": "B", "tier": "B", "valid_until": "2026-10-20", "last_contact": None}]
        if "no_contact" in q:
            return [{"customer_name": "C", "tier": "C", "no_contact": True, "no_phone": False,
                     "last_contact": five}]
        return []
    conn = _Conn(fetch_rows=_rows)
    monkeypatch.setattr(fg, "get_connection", lambda *a, **k: _CM(conn))
    # tenant.own_eid 解析也走 db_client（单租户 tenant_and 恒空，这里只要不炸）
    _patch_db(monkeypatch, conn)
    out = await fg.list_follow_up_gaps()
    assert out["超期未跟进"][0]["最近联系"] == "5 天前"
    assert out["协议临期或已到期"][0]["最近联系"] == "从未"
    assert out["档案缺失"][0]["最近联系"] == "5 天前"
    sel = [q for q, _ in conn.sqls if "last_contact" in q and q.lstrip().startswith("SELECT")]
    assert len(sel) == 3 and all("c.last_contact_at" in q for q in sel)
    src = inspect.getsource(fg)
    for banned in ("price", "unit_price", "applicable_price"):
        assert banned not in src, "名单工具仍绝不带任何价格列"


async def test_a1_follow_up_gaps_degrades_to_null_when_ddl_fails(monkeypatch):
    from poc_pharma.agents.client.capabilities import follow_up_gaps as fg
    from poc_pharma.shared import operator_context
    monkeypatch.setattr(operator_context, "get_operator", lambda: "")
    conn = _Conn(fetch_rows=[], fail_ddl=True)
    monkeypatch.setattr(fg, "get_connection", lambda *a, **k: _CM(conn))
    _patch_db(monkeypatch, conn)
    out = await fg.list_follow_up_gaps()
    assert out["合计"] == {"超期未跟进": 0, "协议临期": 0, "档案缺失": 0}
    sel = [q for q, _ in conn.sqls if "last_contact" in q and q.lstrip().startswith("SELECT")]
    assert sel and all("NULL::timestamptz" in q and "last_contact_at" not in q for q in sel)


# ═══════════════ A2 账号最后登录 + 闲置提醒 ═══════════════

async def test_a2_touch_login_writes_now_after_ddl(monkeypatch):
    conn = _Conn()
    _patch_db(monkeypatch, conn)
    assert await account_watch.touch_login(" 13800138000 ") is True
    assert any("last_login_at TIMESTAMPTZ" in q for q, _ in conn.sqls) and any("idle_notified_at" in q for q, _ in conn.sqls)
    (q, a), = _updates(conn, "app_users")
    assert "SET last_login_at = $2 WHERE account = $1" in q and a[0] == "13800138000" and a[1].tzinfo is not None
    assert await account_watch.touch_login("") is False


async def test_a2_touch_login_fail_soft(monkeypatch):
    import poc_pharma.db.db_client as dbc

    def _boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(dbc, "get_connection", _boom)
    assert await account_watch.touch_login("a") is False


async def test_a2_auth_login_touches_and_survives_touch_failure(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from poc_pharma import dashboard_api
    app = FastAPI()
    app.include_router(dashboard_api.router)
    seen: list[str] = []

    async def fake_auth(account, password):
        return {"user_id": 1, "account": account, "role": "boss", "name": "老板"}

    async def fake_session(user, **_kw):   # create_session 加了 extra（设备号哈希）
        return "TOK"

    async def touch(account):
        seen.append(account)
        raise RuntimeError("db down")   # 刷失败也不能影响登录
    monkeypatch.setattr(dashboard_api.webauth, "authenticate", fake_auth)
    monkeypatch.setattr(dashboard_api.webauth, "create_session", fake_session)
    monkeypatch.setattr(account_watch, "touch_login", touch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        r = await ac.post("/api/auth/login", json={"account": "13800138000", "password": "good"})
    assert r.status_code == 200 and r.json()["token"] == "TOK" and seen == ["13800138000"]
    src = inspect.getsource(dashboard_api.auth_login)
    assert src.index("create_session") < src.index("account_watch.touch_login"), "只在登录真成功后才刷"


def test_a2_mask_and_notice_plain_words():
    assert account_watch.mask_account("13912349000") == "139****9000"
    assert account_watch.mask_account("wang@x.com") == "wa***@x.com"
    assert account_watch.mask_account("ab") == "a***"
    now = clock.now_local()
    rows = [{"name": f"员工{i}", "account": f"1390000{i:04d}", "last_login_at": now - timedelta(days=120),
             "created_at": now - timedelta(days=200)} for i in range(12)]
    rows[0]["last_login_at"] = None
    text = account_watch.compose_notice(rows, 90)
    assert text.startswith("有 12 个员工账号超过 90 天没登录了：")
    assert "员工0（139****0000）从未登录" in text and "员工1（139****0001）最后登录" in text
    assert "…还有 4 个" in text and "员工与权限" in text and "「停用」" in text   # 指到真按钮
    assert "员工9" not in text, "最多点名 8 个"
    for banned in ("token", "SQL", "null", "None", "last_login"):
        assert banned not in text, f"老板文案不许出现技术词: {banned}"


def test_a2_thresholds_env():
    import os
    os.environ["ACCOUNT_IDLE_DAYS"] = "45"
    os.environ["ACCOUNT_IDLE_RENOTIFY_DAYS"] = "0"
    try:
        assert account_watch.idle_days() == 45 and account_watch.renotify_days() == 1
        os.environ["ACCOUNT_IDLE_DAYS"] = "bad"
        assert account_watch.idle_days() == 90
    finally:
        os.environ.pop("ACCOUNT_IDLE_DAYS", None)
        os.environ.pop("ACCOUNT_IDLE_RENOTIFY_DAYS", None)


async def test_a2_scan_groups_by_enterprise_notifies_once_and_marks(monkeypatch):
    now = clock.now_local()
    since = now - timedelta(days=400)
    rows = [
        {"user_id": 11, "account": "13900000011", "name": "王一", "enterprise_id": 1,
         "last_login_at": now - timedelta(days=100), "created_at": now - timedelta(days=300)},
        {"user_id": 12, "account": "13900000012", "name": "", "enterprise_id": 1,
         "last_login_at": None, "created_at": now - timedelta(days=120)},
        {"user_id": 21, "account": "li@x.com", "name": "李二", "enterprise_id": 2,
         "last_login_at": now - timedelta(days=95), "created_at": now - timedelta(days=300)},
    ]
    conn = _Conn(fetch_rows=rows)
    _patch_db(monkeypatch, conn)
    sent: list[tuple[str, str, Any]] = []

    async def _notify(text, from_agent="team", eid=None):
        sent.append((text, from_agent, eid))
        return True

    async def _since():
        return since
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    monkeypatch.setattr(account_watch, "_since", _since)
    monkeypatch.setenv("ACCOUNT_IDLE_DAYS", "90")
    monkeypatch.setenv("ACCOUNT_IDLE_RENOTIFY_DAYS", "30")
    r = await account_watch.scan_idle_accounts()
    assert r == {"scanned": 3, "notified": 3, "enterprises": 2}
    assert [e for _, _, e in sent] == [1, 2] and all(f == "Esther" for _, f, _ in sent)
    assert "有 2 个员工账号超过 90 天没登录了" in sent[0][0] and "（未填姓名）" in sent[0][0]
    assert "李二（li***@x.com）最后登录" in sent[1][0]
    # 查询形状：排除 boss/vendor·只看 active·从未登录按 GREATEST(开户, 基准)·30 天内已提醒不重复
    sel, args = next((q, a) for q, a in conn.sqls if "FROM app_users" in q and q.lstrip().startswith("SELECT"))
    assert "NOT IN ('boss', 'vendor')" in sel and "status = 'active'" in sel
    assert "COALESCE(last_login_at, GREATEST(created_at, $1)) < $2" in sel
    assert "idle_notified_at IS NULL OR idle_notified_at < $3" in sel
    assert args[0] == since
    assert abs((args[1] - (now - timedelta(days=90))).total_seconds()) < 60
    assert abs((args[2] - (now - timedelta(days=30))).total_seconds()) < 60
    (q, a), = _updates(conn, "app_users")
    assert "idle_notified_at = $1 WHERE user_id = ANY($2::int[])" in q and sorted(a[1]) == [11, 12, 21]


async def test_a2_scan_off_when_zero_and_fail_soft(monkeypatch):
    monkeypatch.setenv("ACCOUNT_IDLE_DAYS", "0")
    assert await account_watch.scan_idle_accounts() == {"skipped": "off"}
    monkeypatch.setenv("ACCOUNT_IDLE_DAYS", "90")
    import poc_pharma.db.db_client as dbc

    def _boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(dbc, "get_connection", _boom)

    async def _since():
        return clock.now_local()
    monkeypatch.setattr(account_watch, "_since", _since)
    assert await account_watch.scan_idle_accounts() == {"error": "RuntimeError"}


async def test_a2_scan_multi_tenant_skips_unowned_rows(monkeypatch):
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    now = clock.now_local()
    rows = [{"user_id": 5, "account": "13900000005", "name": "孤儿", "enterprise_id": None,
             "last_login_at": now - timedelta(days=100), "created_at": now - timedelta(days=300)},
            {"user_id": 6, "account": "13900000006", "name": "张三", "enterprise_id": 9,
             "last_login_at": now - timedelta(days=100), "created_at": now - timedelta(days=300)}]
    conn = _Conn(fetch_rows=rows)
    _patch_db(monkeypatch, conn)
    sent: list[Any] = []

    async def _notify(text, from_agent="team", eid=None):
        sent.append(eid)
        return True

    async def _since():
        return now - timedelta(days=400)
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    monkeypatch.setattr(account_watch, "_since", _since)
    r = await account_watch.scan_idle_accounts()
    assert sent == [9] and r["notified"] == 1
    (q, a), = _updates(conn, "app_users")
    assert a[1] == [6], "归属不明的行既不通知也不标已提醒"


async def test_a2_scan_not_notified_when_delivery_fails(monkeypatch):
    now = clock.now_local()
    conn = _Conn(fetch_rows=[{"user_id": 1, "account": "13900000001", "name": "x", "enterprise_id": 1,
                              "last_login_at": now - timedelta(days=100), "created_at": now}])
    _patch_db(monkeypatch, conn)

    async def _notify(text, from_agent="team", eid=None):
        return False   # 入队失败 → 不标已提醒（下次再提）

    async def _since():
        return now - timedelta(days=400)
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    monkeypatch.setattr(account_watch, "_since", _since)
    r = await account_watch.scan_idle_accounts()
    assert r["notified"] == 0 and not _updates(conn, "app_users")


async def test_a2_since_falls_back_to_now_without_redis(monkeypatch):
    async def _boom():
        raise RuntimeError("no redis")
    monkeypatch.setattr(webauth, "_get_redis", _boom)
    s = await account_watch._since()
    assert abs((s - clock.now_local()).total_seconds()) < 5, "没 Redis=基准取现在=本轮不报「从未登录」"


async def test_a2_list_enterprise_members_carries_last_login_at(monkeypatch):
    now = clock.now_local()
    conn = _Conn(fetch_rows=[{"user_id": 1, "account": "a", "name": "n", "role": "default",
                              "position": "", "status": "active", "verified": False,
                              "id_card_masked": "", "feishu_open_id": "", "created_at": now,
                              "last_login_at": now}])
    _patch_db(monkeypatch, conn)
    m, = await webauth.list_enterprise_members(1)
    assert m["last_login_at"] == now.isoformat() and "password_hash" not in m
    sel = next(q for q, _ in conn.sqls if "FROM app_users" in q)
    assert ", last_login_at FROM app_users" in sel
    # DDL 失败 → 选 NULL 顶位，名单照出
    conn2 = _Conn(fetch_rows=[{"user_id": 1, "account": "a", "created_at": None}], fail_ddl=True)
    monkeypatch.setattr(account_watch, "_COLS_OK", False)
    _patch_db(monkeypatch, conn2)
    m2, = await webauth.list_enterprise_members(1)
    assert m2["last_login_at"] is None
    assert "NULL::timestamptz AS last_login_at" in next(q for q, _ in conn2.sqls if "FROM app_users" in q)


def test_a2_cron_registered_in_orchestrator():
    from poc_pharma.agents.orchestrator.scheduled_jobs import register_orchestrator_jobs

    class _S:
        def __init__(self):
            self.crons: dict[str, str] = {}

        def add_cron(self, task, job_id, cron, description=""):
            self.crons[job_id] = cron

        def add_interval(self, task, job_id, **k):
            pass
    s = _S()
    register_orchestrator_jobs(s, None)
    assert s.crons.get("ts_a_account_idle_scan") == "10 10 * * *"


# ═══════════════ A3 激活码有效期 ═══════════════

def _cdk_state(exp: Any) -> dict:   # CDK = 积分码（tier_months=0·面额 5000）
    return {"AAAA-BBBB-CCCC-DDDD": {"tier_months": 0, "points": 5000, "status": "unused", "expires_at": exp}}


class _CdkConn(_Conn):
    def __init__(self, cdk: dict):
        super().__init__()
        self.cdk = cdk
        self.ent = {1: {"paid_until": None, "points_balance": 0, "points_grace_until": None, "status": "active"}}

    async def fetchrow(self, q, *a):
        self.sqls.append((q, a))
        if "FROM cdk_codes" in q:
            return self.cdk.get(a[0])
        if "FROM enterprises" in q:
            return self.ent.get(a[0])
        return None

    async def execute(self, q, *a):
        self.sqls.append((q, a))
        if q.startswith("UPDATE cdk_codes SET status='used'"):
            self.cdk[a[1]]["status"] = "used"
        return "OK"


async def test_a3_redeem_expired_rejected_status_untouched(monkeypatch):
    exp = clock.now_local() - timedelta(days=1)
    conn = _CdkConn(_cdk_state(exp))
    _patch_db(monkeypatch, conn)
    r = await points.redeem_cdk("aaaa-bbbb-cccc-dddd", 1)
    assert r == {"error": f"激活码已于 {exp.strftime('%Y-%m-%d')} 过期，请联系厂商"}
    assert conn.cdk["AAAA-BBBB-CCCC-DDDD"]["status"] == "unused"
    assert not [q for q, _ in conn.sqls if q.startswith("UPDATE")], "过期只拒不烧·不改任何状态"
    sel = next(q for q, _ in conn.sqls if "FROM cdk_codes" in q)
    assert "expires_at" in sel and "FOR UPDATE" in sel


async def test_a3_redeem_null_or_future_expiry_ok(monkeypatch):
    for exp in (None, clock.now_local() + timedelta(days=10)):
        conn = _CdkConn(_cdk_state(exp))
        _patch_db(monkeypatch, conn)
        r = await points.redeem_cdk("AAAA-BBBB-CCCC-DDDD", 1)
        assert r.get("ok") and conn.cdk["AAAA-BBBB-CCCC-DDDD"]["status"] == "used", f"exp={exp}"


async def test_a3_redeem_without_column_skips_expiry_check(monkeypatch):
    """老库 DDL 失败 → 不选 expires_at、不验有效期，兑码照常（钱的链路不因新列倒）。"""
    conn = _CdkConn(_cdk_state(clock.now_local() - timedelta(days=1)))
    orig = conn.execute

    async def _exec(q, *a):
        if q.startswith("ALTER TABLE cdk_codes"):
            raise RuntimeError("no ddl")
        return await orig(q, *a)
    conn.execute = _exec   # type: ignore[method-assign]
    _patch_db(monkeypatch, conn)
    r = await points.redeem_cdk("AAAA-BBBB-CCCC-DDDD", 1)
    assert r.get("ok")
    assert "expires_at" not in next(q for q, _ in conn.sqls if "FROM cdk_codes" in q)


def test_a3_expired_helper_tolerant():
    assert points._cdk_expired(None) is False
    assert points._cdk_expired("junk") is False
    assert points._cdk_expired(clock.now_local() - timedelta(seconds=1)) is True
    naive = (clock.now_local() + timedelta(days=1)).replace(tzinfo=None)
    assert points._cdk_expired(naive) is False, "naive 按应用时区理解"


# ═══════════════ A4 邀请码有效期 ═══════════════

async def test_a4_signup_code_valid_rejects_expired(monkeypatch):
    now = clock.now_local()
    cases = [({"status": "unused", "expires_at": now - timedelta(hours=1)}, False),
             ({"status": "unused", "expires_at": now + timedelta(days=1)}, True),
             ({"status": "unused", "expires_at": None}, True),
             ({"status": "used", "expires_at": now + timedelta(days=1)}, False),
             (None, False)]
    for row, expect in cases:
        conn = _Conn(row=row)
        _patch_db(monkeypatch, conn)
        assert await webauth.signup_code_valid("ABCDEFGHJKMN") is expect, row
        assert "status, expires_at FROM signup_codes" in next(q for q, _ in conn.sqls if "FROM signup_codes" in q)
    assert await webauth.signup_code_valid("") is False


async def test_a4_consume_expired_returns_false_without_marking_used(monkeypatch):
    monkeypatch.setattr(webauth, "_signup_ready", {"ok": True})
    conn = _Conn(row={"status": "unused", "expires_at": clock.now_local() - timedelta(days=1)})
    assert await webauth._consume_signup_code(conn, "ABCDEFGHJKMN", "13800138000") is False
    assert not _updates(conn, "signup_codes"), "过期不改状态（厂商清单仍可见它是 unused）"
    sel = next(q for q, _ in conn.sqls if "FROM signup_codes" in q)
    assert "status, expires_at" in sel and "FOR UPDATE" in sel
    # 未过期照常消费
    conn2 = _Conn(row={"status": "unused", "expires_at": None})
    assert await webauth._consume_signup_code(conn2, "ABCDEFGHJKMN", "13800138000") is True
    assert _updates(conn2, "signup_codes")


async def test_a4_consume_in_txn_never_selects_new_col_before_ensure(monkeypatch):
    """事务内不能跑 DDL：本进程没确认过列在位 → 只选 status（老口径），绝不让 create_enterprise 事务炸。"""
    monkeypatch.setattr(webauth, "_signup_ready", {})
    conn = _Conn(row={"status": "unused"})
    assert await webauth._consume_signup_code(conn, "ABCDEFGHJKMN", "a") is True
    sel = next(q for q, _ in conn.sqls if "FROM signup_codes" in q)
    assert sel.startswith("SELECT status FROM signup_codes")
    # consume_signup_code（独立事务路径）会先在事务外自愈列
    conn2 = _Conn(row={"status": "unused", "expires_at": None})
    _patch_db(monkeypatch, conn2)
    assert await webauth.consume_signup_code("ABCDEFGHJKMN", "a") is True
    assert conn2.sqls[0][0].startswith("CREATE TABLE IF NOT EXISTS signup_codes")
    assert "status, expires_at" in next(q for q, _ in conn2.sqls if "FROM signup_codes" in q)


# ═══════════════ A5 实例密钥：只存盐·不轮换（结论锁） ═══════════════

def test_a5_instance_secrets_id_pepper_only_no_rotation():
    """instance_secrets 只存 id_pepper（身份证哈希盐）。换盐=全部旧哈希对不上（去重/核验失效），
    所以**不做轮换、不做到期提醒**——这条锁住「没有任何轮换入口」，谁要加必须先想清楚迁移。"""
    src = (ROOT / "poc_pharma" / "shared" / "webauth.py").read_text(encoding="utf-8")
    assert "instance_secrets WHERE key='id_pepper'" in src
    assert "rotate_pepper" not in src and "pepper_expires" not in src
    schema = (ROOT / "poc_pharma" / "db" / "schema.sql").read_text(encoding="utf-8")
    block = schema[schema.index("CREATE TABLE IF NOT EXISTS instance_secrets"):]
    block = block[:block.index(");")]
    assert "expires_at" not in block and "rotated" not in block


# ═══════════════ schema.sql 双落（新装机口径） ═══════════════
