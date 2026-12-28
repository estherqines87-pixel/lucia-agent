"""Dashboard 只读聚合 API 测试。

覆盖：默认拒绝（无 token=403）/ 错 token=401 / 对 token 返回聚合 /
价格红线回归：返回体绝不含价格字段、SQL 绝不触碰 prices 表。
"""

from __future__ import annotations

import datetime
import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from poc_pharma import dashboard_api
from poc_pharma.dashboard_api import fetch_dashboard_summary, router


class FakeConn:
    """记录所有 SQL 的假连接，按查询关键字返回种子行。"""

    def __init__(self):
        self.queries: list[str] = []

    async def fetchrow(self, query, *args):
        self.queries.append(query)
        if "date_trunc('day'" in query:
            return {"cnt": 8, "amt": 125320.0}
        if "date_trunc('month'" in query:
            return {"cnt": 31, "amt": 348600.0}
        if "FROM customers" in query:
            return {"total": 1022, "vip": 86}
        if "FROM products" in query:
            return {"cnt": 3}
        raise AssertionError(f"意外查询: {query}")

    async def fetch(self, query, *args):
        self.queries.append(query)
        if "FROM products" in query:
            return [{"product_name": "阿莫西林胶囊", "category": "处方药", "stock": 12}]
        if "FROM orders o" in query:
            return [
                {
                    "order_id": "ORD-1",
                    "customer_name": "成都安康大药房",
                    "total_amount": 15328.0,
                    "status": "completed",
                    "order_date": datetime.datetime(2026, 6, 10, 14, 5),
                }
            ]
        raise AssertionError(f"意外查询: {query}")


async def test_summary_aggregates():
    conn = FakeConn()
    data = await fetch_dashboard_summary(conn)
    snap = data["snapshot"]
    assert snap["orders_today_count"] == 8
    assert snap["orders_today_amount"] == 125320.0
    assert snap["revenue_mtd"] == 348600.0
    assert snap["customers_total"] == 1022
    assert snap["customers_vip"] == 86
    assert snap["low_stock_count"] == 3
    assert data["low_stock"][0]["product"] == "阿莫西林胶囊"
    assert data["recent_orders"][0]["customer"] == "成都安康大药房"
    assert data["recent_orders"][0]["time"] == "06-10 14:05"


async def test_价格红线_返回体无价格字段且不查价格表():
    conn = FakeConn()
    data = await fetch_dashboard_summary(conn)
    blob = json.dumps(data, ensure_ascii=False).lower()
    # 返回体不许出现任何单价字段（订单总额 amount 是单据级聚合，不在此列）
    for banned in ("factory_price", "wholesale_price", "retail_price",
                   "vip_price", "agreed_price", "unit_price", "applicable_price"):
        assert banned not in blob, f"返回体泄漏价格字段: {banned}"
    # SQL 绝不触碰价格表
    all_sql = " ".join(conn.queries).lower()
    assert "prices" not in all_sql
    assert "customer_agreements" not in all_sql


@pytest.fixture(autouse=True)
def _isolate_verify_code(monkeypatch):
    """隔离 FF_VERIFY_CODE：不让宿主 .env 的开关泄进测试；需要开的用例自己 setenv。"""
    monkeypatch.delenv("FF_VERIFY_CODE", raising=False)


@pytest.fixture(autouse=True)
def _stub_touch_login(monkeypatch):
    """时间戳：登录成功会刷 app_users.last_login_at（真库写）——本文件的登录用例没桩 DB，统一桩成空操作，别让单测碰本机
    Postgres。该行为的专测在 test_timestamps_a。"""
    from poc_pharma.shared import account_watch

    async def _noop(account: str) -> bool:
        return True

    monkeypatch.setattr(account_watch, "touch_login", _noop)


@pytest.fixture
def api_app():
    app = FastAPI()
    app.include_router(router)
    return app


async def _get(app, token=None):
    headers = {"X-Dashboard-Token": token} if token else {}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        return await ac.get("/api/dashboard/summary", headers=headers)


async def test_默认拒绝_未登录未配token_401(api_app, monkeypatch):
    # P1-b：换真鉴权后，没会话 + 没有效旧 token → 401（未登录），比原"disabled 403"更准
    monkeypatch.delenv("DASHBOARD_TOKEN", raising=False)
    resp = await _get(api_app, token="anything")
    assert resp.status_code == 401


async def test_错token_401(api_app, monkeypatch):
    monkeypatch.setenv("DASHBOARD_TOKEN", "right-token")
    resp = await _get(api_app, token="wrong")
    assert resp.status_code == 401
    resp2 = await _get(api_app)  # 不带头也 401
    assert resp2.status_code == 401


async def test_对token_返回聚合(api_app, monkeypatch):
    # 旧共享口令 DASHBOARD_TOKEN 分支已删——配了也只是 401；真会话才拿得到聚合
    monkeypatch.setenv("DASHBOARD_TOKEN", "right-token")

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_get_connection(dsn=None):
        yield FakeConn()

    monkeypatch.setattr(dashboard_api.db_client, "get_connection", fake_get_connection)
    resp = await _get(api_app, token="right-token")
    assert resp.status_code == 401

    async def fake_get_session(tok):
        return {"account": "a", "role": "boss", "name": "老板"} if tok == "TOK-boss" else None

    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_get_session)
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        resp = await ac.get("/api/dashboard/summary", headers={"X-Session-Token": "TOK-boss"})
    assert resp.status_code == 200
    assert resp.json()["snapshot"]["customers_total"] == 1022


def test_main_app_挂载了dashboard路由():
    from poc_pharma.main import app

    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/dashboard/summary" in paths
    assert "/api/auth/login" in paths  # P1-b 登录端点也挂上了


# ── P1-b 真鉴权接入：登录 / 会话角色门 ──
async def _post(app, path, body=None, session=None):
    headers = {"X-Session-Token": session} if session else {}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        return await ac.post(path, json=body or {}, headers=headers)


async def test_login_成功发token_错误拒(api_app, monkeypatch):
    async def fake_auth(account, password):
        return {"user_id": 1, "account": account, "role": "boss", "name": "老板"} if password == "good" else None

    async def fake_session(user, **_kw):   # create_session 加了 extra（设备号哈希）
        return "TOK-boss"

    monkeypatch.setattr(dashboard_api.webauth, "authenticate", fake_auth)
    monkeypatch.setattr(dashboard_api.webauth, "create_session", fake_session)
    ok = await _post(api_app, "/api/auth/login", {"account": "13800138000", "password": "good"})
    assert ok.status_code == 200 and ok.json()["token"] == "TOK-boss"
    assert ok.json()["user"]["role"] == "boss"
    bad = await _post(api_app, "/api/auth/login", {"account": "13800138000", "password": "x"})
    assert bad.status_code == 401


async def test_会话角色门_boss进监控_员工被拒(api_app, monkeypatch):
    # 会话 token → 角色；boss 能进员工监控(boss专属)，sales 被 403
    sessions = {"TOK-boss": {"account": "a", "role": "boss", "name": "老板"},
                "TOK-sales": {"account": "b", "role": "sales", "name": "Aria"}}

    async def fake_get_session(tok):
        return sessions.get(tok)

    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_get_session)

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_conn(dsn=None):
        yield FakeConn()

    monkeypatch.setattr(dashboard_api.db_client, "get_connection", fake_conn)

    async def _get_mon(session):
        transport = ASGITransport(app=api_app)
        async with AsyncClient(transport=transport, base_url="http://t") as ac:
            return await ac.get("/api/dashboard/employee-monitor",
                                headers={"X-Session-Token": session})

    # employee_monitor 内部会调 em.aggregate(conn)，FakeConn 不支持 → 但 boss 应过鉴权(403 不会发生)
    import poc_pharma.shared.employee_monitor as em

    async def fake_agg(conn, days=7, eid=None):
        return {"ok": True}

    monkeypatch.setattr(em, "aggregate", fake_agg)
    boss_resp = await _get_mon("TOK-boss")
    assert boss_resp.status_code == 200
    sales_resp = await _get_mon("TOK-sales")
    assert sales_resp.status_code == 403  # 员工进不了 boss 专属板


# ── 企业注册 / 忘记密码 / 员工管理 / 厂商总览 ──
async def _get_path(app, path, session=None, vendor=None):
    headers = {}
    if session:
        headers["X-Session-Token"] = session
    if vendor:
        headers["X-Vendor-Token"] = vendor
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        return await ac.get(path, headers=headers)


async def test_register_enterprise_发邀请码(api_app, monkeypatch):
    monkeypatch.setenv("FF_SIGNUP_INVITE", "0")   # 本测走无邀请码流程（宿主 .env 已开闸·显式关）
    async def fake_ce(name, account, password, boss_name="", signup_code=""):
        assert name and account and password
        return {"ok": True, "invite_code": "ABCD1234",
                "enterprise": {"name": name, "invite_code": "ABCD1234"},
                "user": {"account": account, "role": "boss"}}

    monkeypatch.setattr(dashboard_api.webauth, "create_enterprise", fake_ce)
    r = await _post(api_app, "/api/auth/register-enterprise",
                    {"enterprise_name": "安康药业", "account": "13800138000",
                     "password": "secret123", "name": "张总"})
    assert r.status_code == 200
    assert r.json()["invite_code"] == "ABCD1234"
    assert r.json()["user"]["role"] == "boss"


async def test_send_code_生产面不回显_只有dev双条件才回显(api_app, monkeypatch):
    """原锁反着锁「端点回显 dev_code」——现在发码层就算回了 dev_code，非 dev 回显端点也一律剥掉。"""
    from poc_pharma.shared import verify_code

    async def fake_issue(account, purpose="register"):
        return {"ok": True, "channel": "phone", "dev": True, "dev_code": "123456"}

    async def _no_rl(*a, **k):
        return None

    monkeypatch.setattr(verify_code, "issue_code", fake_issue)
    monkeypatch.setattr(dashboard_api, "_rate_limit_window", _no_rl)
    monkeypatch.setenv("VERIFY_CODE_PROVIDER", "email")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.delenv("VERIFY_CODE_DEV_ECHO", raising=False)
    r = await _post(api_app, "/api/auth/send-code", {"account": "13800138000", "purpose": "register"})
    assert r.status_code == 200 and r.json() == {"ok": True, "channel": "phone"}
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("VERIFY_CODE_DEV_ECHO", "1")
    r2 = await _post(api_app, "/api/auth/send-code", {"account": "13800138000", "purpose": "register"})
    assert r2.status_code == 200 and r2.json()["dev_code"] == "123456"


async def test_注册需验证码_FF开(api_app, monkeypatch):
    monkeypatch.setenv("FF_SIGNUP_INVITE", "0")   # 本测走无邀请码流程（宿主 .env 已开闸·显式关）
    monkeypatch.setenv("FF_VERIFY_CODE", "1")
    from poc_pharma.shared import verify_code

    state = {"ok": False}

    async def fake_check(account, code, purpose="register"):
        return state["ok"]

    async def fake_ce(name, account, password, boss_name="", signup_code=""):
        return {"ok": True, "invite_code": "AB", "enterprise": {"name": name, "invite_code": "AB"},
                "user": {"account": account, "role": "boss"}}

    monkeypatch.setattr(verify_code, "check_code", fake_check)
    monkeypatch.setattr(dashboard_api.webauth, "create_enterprise", fake_ce)
    bad = await _post(api_app, "/api/auth/register-enterprise",
                      {"enterprise_name": "安康", "account": "13800138000", "password": "x", "code": "000000"})
    assert bad.status_code == 400  # 验证码错
    state["ok"] = True
    ok = await _post(api_app, "/api/auth/register-enterprise",
                     {"enterprise_name": "安康", "account": "13800138000", "password": "x", "code": "123456"})
    assert ok.status_code == 200


async def test_注册邀请制_FF开_无码挡_有码过(api_app, monkeypatch):
    """FF_SIGNUP_INVITE 开：无有效邀请码注册被 403 挡；有效码放行并把码传给 create_enterprise。"""
    monkeypatch.setenv("FF_SIGNUP_INVITE", "1")
    valid = {"codes": {"GOODCODE"}}

    async def fake_valid(code):
        return code in valid["codes"]

    seen = {}

    async def fake_ce(name, account, password, boss_name="", signup_code=""):
        seen["signup_code"] = signup_code
        return {"ok": True, "invite_code": "AB", "enterprise": {"name": name, "invite_code": "AB"},
                "user": {"account": account, "role": "boss"}}

    monkeypatch.setattr(dashboard_api.webauth, "signup_code_valid", fake_valid)
    monkeypatch.setattr(dashboard_api.webauth, "create_enterprise", fake_ce)
    bad = await _post(api_app, "/api/auth/register-enterprise",
                      {"enterprise_name": "安康", "account": "13800138000", "password": "x", "signup_code": "WRONG"})
    assert bad.status_code == 403   # 邀请制开 + 码无效 → 挡
    ok = await _post(api_app, "/api/auth/register-enterprise",
                     {"enterprise_name": "安康", "account": "13800138000", "password": "x", "signup_code": "GOODCODE"})
    assert ok.status_code == 200
    assert seen["signup_code"] == "GOODCODE"   # 有效码透传给 create_enterprise（事务内消费）


async def test_reset_password_自助找回(api_app, monkeypatch):
    from poc_pharma.shared import verify_code

    async def fake_check(account, code, purpose="register"):
        return purpose == "reset" and code == "123456"

    async def fake_set(account, new_password):
        return {"ok": True}

    async def fake_user(account):
        return None   # 重置后的会话作废/提醒链（T-01）在 test_v1102_doors_u1 专测；这里不碰库

    async def _no_rl(*a, **k):
        return None

    monkeypatch.setattr(verify_code, "check_code", fake_check)
    monkeypatch.setattr(dashboard_api.webauth, "set_password", fake_set)
    monkeypatch.setattr(dashboard_api.webauth, "get_user", fake_user)
    monkeypatch.setattr(dashboard_api, "_rate_limit_window", _no_rl)
    ok = await _post(api_app, "/api/auth/reset-password",
                     {"account": "13800138000", "code": "123456", "new": "NewPw#2026"})
    assert ok.status_code == 200
    bad = await _post(api_app, "/api/auth/reset-password",
                      {"account": "13800138000", "code": "000000", "new": "NewPw#2026"})
    assert bad.status_code == 400


async def test_register_employee_待审批(api_app, monkeypatch):
    async def fake_re(code, account, password, name="", position="", id_card=""):
        return {"ok": True, "enterprise_name": "安康药业", "pending": True, "user": {}}

    monkeypatch.setattr(dashboard_api.webauth, "register_employee", fake_re)
    r = await _post(api_app, "/api/auth/register-employee",
                    {"invite_code": "ABCD1234", "account": "13900139000",
                     "password": "emppass1", "name": "王晓明",
                     "position": "销售", "id_card": "11010119900307123X"})
    assert r.status_code == 200
    assert "审批" in r.json()["message"]


async def test_register_employee_坏码400(api_app, monkeypatch):
    async def fake_re(code, account, password, name="", position="", id_card=""):
        return {"error": "企业邀请码无效，请向贵司管理员核对"}

    monkeypatch.setattr(dashboard_api.webauth, "register_employee", fake_re)
    r = await _post(api_app, "/api/auth/register-employee",
                    {"invite_code": "NOPE", "account": "13900139000",
                     "password": "emppass1", "name": "王晓明"})
    assert r.status_code == 400


async def test_forgot_password_兼容端点(api_app):
    # 自助找回改走 send-code+reset-password；旧 forgot-password 端点保留、引导改用新流程
    ok = await _post(api_app, "/api/auth/forgot-password", {"account": "13800138000"})
    assert ok.status_code == 200 and "send-code" in ok.json().get("use", "")
    bad = await _post(api_app, "/api/auth/forgot-password", {"account": "不是账号"})
    assert bad.status_code == 400  # 非法账号挡掉


async def test_员工管理_boss可见员工被拒(api_app, monkeypatch):
    sessions = {"TOK-boss": {"role": "boss", "enterprise_id": 1, "account": "a"},
                "TOK-sales": {"role": "sales", "enterprise_id": 1, "account": "b"}}

    async def fake_gs(tok):
        return sessions.get(tok)

    async def fake_members(eid):
        assert eid == 1
        return [{"user_id": 1, "name": "张总", "role": "boss", "status": "active"},
                {"user_id": 2, "name": "李静", "role": "default", "status": "pending"}]

    async def _active(eid):
        return True

    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_gs)
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", _active)
    monkeypatch.setattr(dashboard_api.webauth, "list_enterprise_members", fake_members)
    boss = await _get_path(api_app, "/api/dashboard/employees", session="TOK-boss")
    assert boss.status_code == 200
    assert boss.json()["pending_count"] == 1
    sales = await _get_path(api_app, "/api/dashboard/employees", session="TOK-sales")
    assert sales.status_code == 403


async def test_审批员工_角色校验与作用域(api_app, monkeypatch):
    async def fake_gs(tok):
        return {"role": "boss", "enterprise_id": 7, "account": "a"} if tok == "TOK-boss" else None

    captured = {}

    async def fake_approve(user_id, role, enterprise_id=None):
        captured["eid"] = enterprise_id
        return {"ok": True, "user": {"user_id": user_id, "role": role, "enterprise_id": enterprise_id}}

    async def _active(eid):
        return True

    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_gs)
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", _active)
    monkeypatch.setattr(dashboard_api.webauth, "approve_member", fake_approve)
    ok = await _post(api_app, "/api/dashboard/employees/approve",
                     {"user_id": 2, "role": "sales"}, session="TOK-boss")
    assert ok.status_code == 200 and ok.json()["user"]["role"] == "sales"
    assert captured["eid"] == 7  # 作用域=老板自己的企业
    bad = await _post(api_app, "/api/dashboard/employees/approve",
                      {"user_id": 2, "role": "king"}, session="TOK-boss")
    assert bad.status_code == 400  # 未知角色挡掉


async def test_login_企业待开通或停用被拦(api_app, monkeypatch):
    async def fake_auth(account, password):
        return {"user_id": 5, "account": account, "role": "boss", "name": "张总", "enterprise_id": 1}

    async def fake_session(user, **_kw):   # create_session 加了 extra（设备号哈希）
        return "TOK"

    monkeypatch.setattr(dashboard_api.webauth, "authenticate", fake_auth)
    monkeypatch.setattr(dashboard_api.webauth, "create_session", fake_session)

    states = {"v": "pending"}

    async def fake_status(eid):
        return states["v"]

    monkeypatch.setattr(dashboard_api.webauth, "enterprise_status", fake_status)
    pending = await _post(api_app, "/api/auth/login", {"account": "13800138000", "password": "x"})
    assert pending.status_code == 403 and "开通" in pending.json()["detail"]   # 待开通

    states["v"] = "suspended"
    blocked = await _post(api_app, "/api/auth/login", {"account": "13800138000", "password": "x"})
    assert blocked.status_code == 403 and "暂停" in blocked.json()["detail"]   # 已停用

    states["v"] = "banned"   # #191 永久封禁：终态话术（不引导续费），含老板全员登不进
    dead = await _post(api_app, "/api/auth/login", {"account": "13800138000", "password": "x"})
    assert dead.status_code == 403 and "终止" in dead.json()["detail"]

    states["v"] = "active"
    ok = await _post(api_app, "/api/auth/login", {"account": "13800138000", "password": "x"})
    assert ok.status_code == 200 and ok.json()["token"] == "TOK"


async def test_login_个人待审批被拦_审批后放行(api_app, monkeypatch):
    """e2e 抓漏：企业闸之外还要查本人 status——凭码注册 pending 的员工，老板审批前登录必须被拦（原来漏了，pending 能以只读身份
    进系统）。"""
    u = {"user_id": 6, "account": "e", "role": "default", "name": "新员工",
         "enterprise_id": 1, "status": "pending"}

    async def fake_auth(account, password):
        return u

    async def fake_session(user, **_kw):   # create_session 加了 extra（设备号哈希）
        return "TOK-e"

    async def fake_status(eid):
        return "active"

    monkeypatch.setattr(dashboard_api.webauth, "authenticate", fake_auth)
    monkeypatch.setattr(dashboard_api.webauth, "create_session", fake_session)
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_status", fake_status)
    blocked = await _post(api_app, "/api/auth/login", {"account": "e", "password": "x"})
    assert blocked.status_code == 403 and "审批" in blocked.json()["detail"]
    u["status"] = "active"   # 老板批了 → 放行
    ok = await _post(api_app, "/api/auth/login", {"account": "e", "password": "x"})
    assert ok.status_code == 200 and ok.json()["token"] == "TOK-e"


async def test_停用立刻断_已登录会话被踢(api_app, monkeypatch):
    # #1：current_user 每请求复查；企业被停用→已登录会话访问任意端点即 402（断供·前端弹全屏拦截层）
    async def fake_gs(tok):
        return {"role": "boss", "enterprise_id": 1, "account": "a"}

    async def suspended(eid):
        return False

    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_gs)
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", suspended)
    r = await _get_path(api_app, "/api/dashboard/employees", session="TOK")
    assert r.status_code == 402 and ("暂停" in r.json()["detail"] or "开通" in r.json()["detail"])


async def test_飞书认领码端点(api_app, monkeypatch):
    async def fake_gs(tok):
        return {"role": "boss", "account": "13800138000", "name": "张总", "enterprise_id": 1} if tok == "TOK" else None

    async def _active(eid):
        return True

    async def fake_issue(account):
        assert account == "13800138000"
        return "AB3X9Z"

    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_gs)
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", _active)
    monkeypatch.setattr(dashboard_api.webauth, "issue_claim_code", fake_issue)
    ok = await _post(api_app, "/api/auth/feishu/claim-code", {}, session="TOK")
    assert ok.status_code == 200 and ok.json()["code"] == "AB3X9Z"
    assert "绑定 AB3X9Z" in ok.json()["hint"]
    no = await _post(api_app, "/api/auth/feishu/claim-code", {})   # 未登录
    assert no.status_code == 401


async def test_权限管控开关_boss可控员工被拒(api_app, monkeypatch):
    sessions = {"TOK-boss": {"role": "boss", "enterprise_id": 1},
                "TOK-sales": {"role": "sales", "enterprise_id": 1}}

    async def fake_gs(tok):
        return sessions.get(tok)

    async def _active(eid):
        return True

    from poc_pharma.shared import runtime_flags
    captured = {}

    async def fake_set(name, on, eid=None, by=""):   # 开关留痕加了 by=
        captured.update(name=name, on=on, eid=eid)
        return {"ok": True, "name": name, "on": on}

    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_gs)
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", _active)
    monkeypatch.setattr(runtime_flags, "set_flag", fake_set)
    monkeypatch.setattr(runtime_flags, "snapshot", lambda eid=None: {"FF_RBAC": False, "FF_CHAT_BOUNDARY": False})
    # 老板能看
    g = await _get_path(api_app, "/api/dashboard/flags", session="TOK-boss")
    assert g.status_code == 200 and "FF_RBAC" in g.json()["flags"]
    # 老板能开
    p = await _post(api_app, "/api/dashboard/flags",
                    {"name": "FF_RBAC", "on": True}, session="TOK-boss")
    assert p.status_code == 200 and captured == {"name": "FF_RBAC", "on": True, "eid": None}
    # eid=None：单租户走全局键（企业覆盖层只在多租户栈写 settings:ent:{eid}）员工被拒
    e = await _get_path(api_app, "/api/dashboard/flags", session="TOK-sales")
    assert e.status_code == 403


# ── 4A 软停门：厂商远程停用整套系统(网页+bot) + 停用时登录被拦 ──
class _FakeRedis:
    def __init__(self):
        self.kv = {}

    async def set(self, k, v, **kw):
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)


@pytest.fixture
def _gate_redis(monkeypatch):
    """给 instance_gate 接一个 FakeRedis + 复位缓存。"""
    from poc_pharma.shared import instance_gate
    instance_gate._CACHE.update({"suspended": False, "msg": instance_gate._DEFAULT_MSG})
    fr = _FakeRedis()

    async def _gr():
        return fr

    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    yield fr
    instance_gate._CACHE.update({"suspended": False, "msg": instance_gate._DEFAULT_MSG})


async def test_老板兑换cdk(api_app, monkeypatch):
    async def fake_gs(tok):
        return {"role": "boss", "name": "老板", "enterprise_id": 1} if tok == "TOK-boss" else None

    async def fake_active(eid):
        return True

    cap = {}

    async def fake_redeem(code, eid):
        cap.update(code=code, eid=eid)
        return {"ok": True, "tier_years": 1, "points_granted": 10000, "balance": 10000}

    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_gs)
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", fake_active)
    import poc_pharma.shared.points as pts
    monkeypatch.setattr(pts, "redeem_cdk", fake_redeem)

    r = await _post(api_app, "/api/dashboard/redeem-cdk", {"code": "A7K9-3MNP-Q2RS-TUVW"}, session="TOK-boss")
    assert r.status_code == 200 and r.json()["points_granted"] == 10000
    assert cap == {"code": "A7K9-3MNP-Q2RS-TUVW", "eid": 1}


async def test_我的订阅端点(api_app, monkeypatch):
    async def fake_gs(tok):
        return {"role": "boss", "name": "老板", "enterprise_id": 1} if tok == "TOK-boss" else None

    async def fake_active(eid):
        return True

    async def fake_sub(eid):
        return {"enterprise_id": eid, "name": "安康", "billing": "points",
                "points_balance": 19304, "points_ok": True, "points_in_grace": False}

    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_gs)
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", fake_active)
    monkeypatch.setattr(dashboard_api.webauth, "get_enterprise_subscription", fake_sub)

    r = await _get_path(api_app, "/api/dashboard/subscription", session="TOK-boss")
    assert r.status_code == 200
    d = r.json()
    # 计费只按积分：这些键一个都不许再下发
    assert d["billing"] == "points"
    assert d["subscription"]["points_balance"] == 19304
    for gone in ("service_fee_cny", "packs", "evolution_pack", "research_pack", "entitlement"):
        assert gone not in d, gone
    un = await _get_path(api_app, "/api/dashboard/subscription")  # 未登录
    assert un.status_code == 401


async def test_实例停用时_含老板登不进(api_app, monkeypatch, _gate_redis):
    from poc_pharma.shared import instance_gate

    async def fake_auth(account, password):
        return {"user_id": 1, "account": account, "role": "boss", "name": "老板", "enterprise_id": 1}

    monkeypatch.setattr(dashboard_api.webauth, "authenticate", fake_auth)
    instance_gate._CACHE["suspended"] = True                  # 实例被远程停用
    resp = await _post(api_app, "/api/auth/login",
                       {"account": "13800138000", "password": "good"})
    assert resp.status_code == 403                            # 老板也登不进
