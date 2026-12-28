"""后台真鉴权核心(P1-a)+企业分组测试：账号类型 / scrypt 哈希 / 用户 CRUD / 会话+ 企业建号发邀请码 / 员工凭码注册归入待审
批 / 老板审批分配角色 / 厂商分组总览 / 身份证脱敏哈希。

DB(Postgres)与 Redis 都 mock 掉，纯逻辑可离线跑。重点守住：密码/身份证不明文存、错密码进不来、
会话可发可吊销、邀请码归位、员工挂 pending、审批作用域限本企业、厂商总览分组正确且无价格。
"""
from __future__ import annotations

import datetime as dt

import pytest

from poc_pharma.shared import webauth

_NOW = dt.datetime(2026, 6, 19, 10, 0)


@pytest.fixture(autouse=True)
def _pin_pepper(monkeypatch):
    """全测固定身份证盐（走 env·不碰库）——register 等流程不再因 _id_pepper 查 mock 库而崩。
    专测每实例随机盐的用例自行 patch _id_pepper，不受本 fixture 影响。"""
    monkeypatch.setenv("ID_HASH_PEPPER", "test-pepper-fixed")
    webauth._pepper_cache = None
    yield
    webauth._pepper_cache = None


# ── 纯函数 ──
def test_account_type():
    assert webauth.account_type("13800138000") == "phone"
    assert webauth.account_type("a@b.com") == "email"
    assert webauth.account_type("notvalid") is None
    assert webauth.account_type("12345") is None
    assert webauth.account_type("") is None


def test_hash_verify_roundtrip():
    h = webauth.hash_password("MyPass123")
    assert h.startswith("scrypt$")
    assert webauth.verify_password("MyPass123", h) is True
    assert webauth.verify_password("wrong", h) is False


def test_hash_random_salt():
    h1, h2 = webauth.hash_password("same"), webauth.hash_password("same")
    assert h1 != h2
    assert webauth.verify_password("same", h1) and webauth.verify_password("same", h2)


def test_verify_bad_format():
    assert webauth.verify_password("x", "garbage") is False
    assert webauth.verify_password("x", "") is False


def test_password_policy():
    # 四选三：≥8 位 + 大写/小写/数字/符号里至少 3 类
    assert webauth.password_problem("Pw1!pass") is None        # 4 类
    assert webauth.password_problem("Password1") is None       # 大+小+数=3 类（缺符号也行）
    assert webauth.password_problem("password1!") is None      # 小+数+符=3 类
    assert webauth.password_problem("Pw1!aa") is not None      # 太短(6)
    assert webauth.password_problem("password1") is not None   # 仅小+数=2 类
    assert webauth.password_problem("aaaaaaaa") is not None    # 仅 1 类


# ── 身份证：脱敏 + 哈希（绝不明文）──
async def test_id_card_mask_and_hash(monkeypatch):
    # 用固定 env 盐让哈希可预测（不碰库）；核心哈希行为不变
    monkeypatch.setenv("ID_HASH_PEPPER", "test-pepper")
    webauth._pepper_cache = None                     # 清缓存让 env 生效
    masked = webauth.mask_id_card("11010119900307123X")
    assert masked == "110101********123X"           # 前 6 后 4，中间打码
    assert "19900307" not in masked                 # 出生日期段不外露
    h = await webauth.hash_id_card("11010119900307123X")
    assert h and len(h) == 64                        # sha256 hex
    assert h == await webauth.hash_id_card("11010119900307123x")  # 大小写归一→同哈希(可去重)
    assert webauth.mask_id_card("123") == "" and await webauth.hash_id_card("123") == ""  # 非法→空
    webauth._pepper_cache = None


async def test_id_pepper_no_hardcoded_default(monkeypatch):
    """**PIPL 安全锁**：绝不用全网固定默认盐——未配 env 时必须走本地库随机盐(每实例不同)，
    源码里不得留可复现的默认盐值。"""
    import inspect
    src = inspect.getsource(webauth)
    assert "pharmatech-id-pepper" not in src, "残留写死默认盐=离线爆破风险"
    # env 未配 → 必须从本地库取（异步·随机），不是硬编码常量
    assert 'os.getenv("ID_HASH_PEPPER", "' not in src or 'os.getenv("ID_HASH_PEPPER", "")' in src

    # 两个不同实例（不同随机盐）→ 同一身份证得不同哈希（无法跨库比对/撞库）
    monkeypatch.delenv("ID_HASH_PEPPER", raising=False)
    from unittest.mock import patch
    for pepper in ("aaa111", "bbb222"):
        webauth._pepper_cache = None
        with patch.object(webauth, "_id_pepper", new=_const_pepper(pepper)):
            globals().setdefault("_hashes", []).append(await webauth.hash_id_card("11010119900307123X"))
    assert globals()["_hashes"][-1] != globals()["_hashes"][-2]  # 不同盐→不同哈希
    webauth._pepper_cache = None


def _const_pepper(v):
    async def _p():
        return v
    return _p


def test_invite_code_shape():
    c = webauth.gen_invite_code()
    assert len(c) == 8 and all(ch in webauth._CODE_ALPHABET for ch in c)
    assert "0" not in c and "O" not in c and "I" not in c   # 去混淆字符


# ── mock Postgres：内存小库（支持事务/企业/审批/分组）──
class _NoTxn:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False


class _FakeConn:
    def __init__(self, db: dict):
        self.db = db  # {"users": {acc: row}, "ents": {code: row}, "uid": [n], "eid": [n]}

    def transaction(self):
        return _NoTxn()

    def _uid(self):
        self.db["uid"][0] += 1
        return self.db["uid"][0]

    def _eid(self):
        self.db["eid"][0] += 1
        return self.db["eid"][0]

    async def fetchrow(self, sql: str, *args):
        s = " ".join(sql.split())
        users, ents = self.db["users"], self.db["ents"]
        if s.startswith("SELECT user_id FROM app_users WHERE account"):
            u = users.get(args[0])
            return {"user_id": u["user_id"]} if u else None
        if s.startswith("SELECT 1 FROM enterprises WHERE invite_code"):
            return {"?column?": 1} if args[0] in ents else None
        if "INSERT INTO enterprises" in s:
            name, code = args[0], args[1]
            st = "pending" if "'pending'" in s else "active"
            row = {"enterprise_id": self._eid(), "name": name, "invite_code": code,
                   "boss_user_id": None, "plan": "trial", "status": st, "created_at": _NOW}
            ents[code] = row
            return {k: row[k] for k in
                    ("enterprise_id", "name", "invite_code", "plan", "status", "created_at")}
        if s.startswith("SELECT * FROM enterprises WHERE invite_code"):
            return ents.get(args[0])
        if s.startswith("SELECT status FROM enterprises WHERE enterprise_id"):
            for e in ents.values():
                if e["enterprise_id"] == args[0]:
                    return {"status": e["status"]}
            return None
        if "UPDATE enterprises SET status" in s:
            if "plan=$2" in s:
                status, plan, eid = args[0], args[1], args[2]
            else:
                status, plan, eid = args[0], None, args[1]
            for e in ents.values():
                if e["enterprise_id"] == eid:
                    e["status"] = status
                    if plan is not None:
                        e["plan"] = plan
                    return {k: e[k] for k in ("enterprise_id", "name", "plan", "status")}
            return None
        if "UPDATE enterprises SET plan" in s:
            plan, eid = args[0], args[1]
            for e in ents.values():
                if e["enterprise_id"] == eid:
                    e["plan"] = plan
                    return {k: e[k] for k in ("enterprise_id", "name", "plan", "status")}
            return None
        if "INSERT INTO app_users" in s and "id_card_hash" in s:
            (acc, atype, ph, role, name, foid, eid, pos, idm, idh, status, ver) = args
            row = {"user_id": self._uid(), "account": acc, "account_type": atype,
                   "password_hash": ph, "role": role, "name": name, "feishu_open_id": foid,
                   "enterprise_id": eid, "position": pos, "id_card_masked": idm,
                   "id_card_hash": idh, "status": status, "verified": ver, "created_at": _NOW}
            users[acc] = row
            keys = ("user_id", "account", "account_type", "role", "name", "status",
                    "verified", "feishu_open_id", "enterprise_id", "position", "id_card_masked")
            return {k: row[k] for k in keys}
        if "INSERT INTO app_users" in s and "'boss'" in s:
            (acc, atype, ph, name, eid) = args
            row = {"user_id": self._uid(), "account": acc, "account_type": atype,
                   "password_hash": ph, "role": "boss", "name": name, "feishu_open_id": "",
                   "enterprise_id": eid, "position": "", "id_card_masked": "",
                   "id_card_hash": "", "status": "active", "verified": False, "created_at": _NOW}
            users[acc] = row
            keys = ("user_id", "account", "account_type", "role", "name", "status", "enterprise_id")
            return {k: row[k] for k in keys}
        if s.startswith("SELECT * FROM app_users WHERE account"):
            return users.get(args[0])
        if "UPDATE app_users SET role" in s:
            role, uid = args[0], args[1]
            eid = args[2] if "enterprise_id" in s else None
            for u in users.values():
                if u["user_id"] == uid and (eid is None or u["enterprise_id"] == eid):
                    u["role"] = role
                    u["status"] = "active"
                    return {k: u[k] for k in
                            ("user_id", "account", "role", "name", "status", "enterprise_id")}
            return None
        if "UPDATE app_users SET password_hash" in s and "RETURNING" in s:
            ph, acc = args[0], args[1]
            eid = args[2] if "enterprise_id" in s else None
            u = users.get(acc)
            if u and (eid is None or u["enterprise_id"] == eid):
                u["password_hash"] = ph
                return {"user_id": u["user_id"]}
            return None
        if "UPDATE app_users SET feishu_open_id=$1" in s:   # bind_feishu 设置
            oid, acc = args[0], args[1]
            u = users.get(acc)
            if not u:
                return None
            u["feishu_open_id"] = oid
            return {k: u[k] for k in
                    ("user_id", "account", "role", "name", "status", "enterprise_id")}
        return None

    async def execute(self, sql: str, *args):
        s = " ".join(sql.split())
        users, ents = self.db["users"], self.db["ents"]
        if "UPDATE app_users SET password_hash" in s and "RETURNING" not in s:
            ph, acc = args[0], args[1]
            if acc in users:
                users[acc]["password_hash"] = ph
        if "UPDATE app_users SET feishu_open_id=''" in s:   # 从别的账号解绑同一 open_id
            oid, acc = args[0], args[1]
            for u in users.values():
                if u.get("feishu_open_id") == oid and u["account"] != acc:
                    u["feishu_open_id"] = ""
        if "UPDATE enterprises SET boss_user_id" in s:
            boss_uid, eid = args[0], args[1]
            for e in ents.values():
                if e["enterprise_id"] == eid:
                    e["boss_user_id"] = boss_uid
        return "OK"

    async def fetch(self, sql: str, *args):
        s = " ".join(sql.split())
        users, ents = self.db["users"], self.db["ents"]
        if "FROM enterprises ORDER BY created_at" in s:
            return list(ents.values())
        if "FROM app_users WHERE enterprise_id IS NOT NULL" in s:
            return [u for u in users.values() if u.get("enterprise_id") is not None]
        if "FROM app_users WHERE enterprise_id=" in s:
            return [u for u in users.values() if u.get("enterprise_id") == args[0]]
        return []


class _FakeCtx:
    def __init__(self, db: dict):
        self.db = db

    async def __aenter__(self):
        return _FakeConn(self.db)

    async def __aexit__(self, *a):
        return False


@pytest.fixture
def fake_db(monkeypatch):
    db: dict = {"users": {}, "ents": {}, "uid": [0], "eid": [0]}
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda *a, **k: _FakeCtx(db))
    return db


# ── 用户 CRUD ──
async def test_create_and_authenticate(fake_db):
    r = await webauth.create_user("13800138000", "Pw1!pass", role="boss", name="老板")
    assert r.get("ok") and r["user"]["role"] == "boss"
    assert fake_db["users"]["13800138000"]["password_hash"] != "Pw1!pass"  # 不明文存
    u = await webauth.authenticate("13800138000", "Pw1!pass")
    assert u and u["role"] == "boss"
    assert await webauth.authenticate("13800138000", "wrong") is None
    assert await webauth.authenticate("nobody@x.com", "Pw1!pass") is None


async def test_create_rejects_dup_invalid_weak(fake_db):
    await webauth.create_user("a@b.com", "Pw1!pass")
    assert "error" in await webauth.create_user("a@b.com", "Pw1!pass")
    assert "error" in await webauth.create_user("xx", "Pw1!pass")
    assert "error" in await webauth.create_user("13800138000", "123")


async def test_change_password(fake_db):
    await webauth.create_user("13800138000", "Old1!pass")
    assert "error" in await webauth.change_password("13800138000", "wrongold", "New1!pass")
    assert (await webauth.change_password("13800138000", "Old1!pass", "New1!pass")).get("ok")
    assert await webauth.authenticate("13800138000", "New1!pass")
    assert await webauth.authenticate("13800138000", "Old1!pass") is None


async def test_disabled_user_cannot_auth(fake_db):
    await webauth.create_user("13800138000", "Pw1!pass", status="disabled")
    assert await webauth.authenticate("13800138000", "Pw1!pass") is None


# ── 企业：老板建号发邀请码 ──
async def test_create_enterprise_issues_code_and_boss(fake_db):
    r = await webauth.create_enterprise("成都安康药业", "13800138000", "Pw1!pass", boss_name="张总")
    assert r.get("ok")
    code = r["invite_code"]
    assert len(code) == 8
    assert r["user"]["role"] == "boss"
    # 邀请码能查到这家企业；boss_user_id 已回填
    ent = await webauth.get_enterprise_by_code(code)
    assert ent and ent["name"] == "成都安康药业" and ent["boss_user_id"] == r["user"]["user_id"]
    # 老板能登录
    assert (await webauth.authenticate("13800138000", "Pw1!pass"))["role"] == "boss"


async def test_create_enterprise_rejects_bad(fake_db):
    assert "error" in await webauth.create_enterprise("", "13800138000", "Pw1!pass")  # 无名
    assert "error" in await webauth.create_enterprise("药企", "xx", "Pw1!pass")        # 账号非法
    assert "error" in await webauth.create_enterprise("药企", "13800138000", "12")      # 弱密码
    await webauth.create_enterprise("药企A", "13800138000", "Pw1!pass")
    assert "error" in await webauth.create_enterprise("药企B", "13800138000", "Pw1!pass")  # 账号占用


# ── 员工凭码注册：归入 + 待审批 + 真实信息脱敏 ──
async def test_register_employee_joins_pending(fake_db):
    ent = await webauth.create_enterprise("安康药业", "13800138000", "Pw1!pass")
    code = ent["invite_code"]
    r = await webauth.register_employee(
        code, "13900139000", "Emp1!pass",
        name="王晓明", position="销售经理", id_card="11010119900307123X",
    )
    assert r.get("ok") and r["pending"] is True and r["enterprise_name"] == "安康药业"
    u = r["user"]
    assert u["status"] == "pending" and u["role"] == "default"
    assert u["enterprise_id"] == ent["enterprise"]["enterprise_id"]
    assert u["id_card_masked"] == "110101********123X"
    # 明文身份证绝不落库
    stored = fake_db["users"]["13900139000"]
    assert stored["id_card_hash"] and "19900307" not in stored["id_card_masked"]
    assert "11010119900307123X" not in str(stored)


async def test_register_employee_bad_code_and_idcard(fake_db):
    assert "error" in await webauth.register_employee(
        "NOPECODE", "13900139000", "Emp1!pass", name="张三")        # 邀请码无效
    ent = await webauth.create_enterprise("安康", "13800138000", "Pw1!pass")
    assert "error" in await webauth.register_employee(
        ent["invite_code"], "13900139000", "Emp1!pass", name="")    # 缺姓名
    assert "error" in await webauth.register_employee(
        ent["invite_code"], "13900139000", "Emp1!pass", name="李四", position="销售", id_card="123")  # 身份证非法


# ── 审批：分配角色 + 激活，作用域限本企业 ──
async def test_approve_member_scoped(fake_db):
    ent = await webauth.create_enterprise("安康", "13800138000", "Pw1!pass")
    eid = ent["enterprise"]["enterprise_id"]
    emp = await webauth.register_employee(
        ent["invite_code"], "13900139000", "Emp1!pass", name="王晓明", position="销售", id_card="11010119900307123X")
    uid = emp["user"]["user_id"]
    # 审批前 pending 进不来（要看 status；authenticate 不拦 pending，但业务上前端按 status 处理）
    r = await webauth.approve_member(uid, "sales", enterprise_id=eid)
    assert r.get("ok") and r["user"]["role"] == "sales" and r["user"]["status"] == "active"
    # 换一家企业的 id 去审批同一人 → 作用域拦住
    bad = await webauth.approve_member(uid, "manager", enterprise_id=eid + 999)
    assert "error" in bad


async def test_admin_reset_password_scoped(fake_db):
    ent = await webauth.create_enterprise("安康", "13800138000", "Pw1!pass")
    eid = ent["enterprise"]["enterprise_id"]
    await webauth.register_employee(
        ent["invite_code"], "13900139000", "Emp1!pass", name="王晓明", position="销售", id_card="11010119900307123X")
    r = await webauth.admin_reset_password("13900139000", "Fresh1!a", enterprise_id=eid)
    assert r.get("ok")
    assert await webauth.authenticate("13900139000", "Fresh1!a")
    # 别家企业作用域不能重置
    assert "error" in await webauth.admin_reset_password(
        "13900139000", "Other1!a", enterprise_id=eid + 999)


# ── 厂商总览：分组正确 + 无价格 + 无密码/明文身份证 ──
async def test_list_enterprise_members(fake_db):
    ent = await webauth.create_enterprise("安康", "13800138000", "Pw1!pass", boss_name="张总")
    eid = ent["enterprise"]["enterprise_id"]
    await webauth.register_employee(
        ent["invite_code"], "13900139000", "Emp1!pass", name="王晓明", position="销售", id_card="11010119900307123X")
    members = await webauth.list_enterprise_members(eid)
    assert len(members) == 2
    assert {m["role"] for m in members} == {"boss", "default"}
    assert all("password_hash" not in m and "id_card_hash" not in m for m in members)
    # 绑定状态：刚注册都未绑飞书 → bound False（开 FF_RBAC 前老板据此判断谁还没绑）
    assert all(m["bound"] is False for m in members)
    await webauth.bind_feishu("13800138000", "ou_boss")        # 老板认领绑定
    members2 = await webauth.list_enterprise_members(eid)
    boss = next(m for m in members2 if m["role"] == "boss")
    assert boss["bound"] is True and "feishu_open_id" not in boss   # 只回布尔，不外泄 open_id


def test_pay_state_removed_points_only():
    """原锁「pay_state 未付/过期/快到期/已付」改写：服务费取消，没有「付费状态」可派生——函数与厂商标记付费到期的 setter 一并
    删（留着=还能在界面上显示已取消的月费口径）。"""
    assert not hasattr(webauth, "pay_state") and not hasattr(webauth, "set_enterprise_paid_until")


# ── #3 新企业=待开通(pending)：开通前登不进 ──
# ── #1+厂商停用/启用：没付款→该企业登不进 ──
# ── #6 厂商改套餐 ──
# ── #6 员工真实信息硬必填：职位/身份证缺失或非法 → 拦 ──
async def test_register_employee_requires_position_and_idcard(fake_db):
    ent = await webauth.create_enterprise("安康", "13800138000", "Pw1!pass")
    code = ent["invite_code"]
    assert "error" in await webauth.register_employee(
        code, "13900139000", "Emp1!pass", name="王晓明", position="", id_card="11010119900307123X")  # 缺职位
    assert "error" in await webauth.register_employee(
        code, "13900139000", "Emp1!pass", name="王晓明", position="销售", id_card="")  # 缺身份证
    assert "error" in await webauth.register_employee(
        code, "13900139000", "Emp1!pass", name="王晓明", position="销售", id_card="123")  # 身份证非法
    ok = await webauth.register_employee(
        code, "13900139000", "Emp1!pass", name="王晓明", position="销售", id_card="11010119900307123X")
    assert ok.get("ok")


# ── 飞书认领绑定（P1-e）──
async def test_feishu_bind_moves_open_id(fake_db, fake_redis):
    """同一飞书 open_id 改绑到别的账号时，旧账号自动解绑（一个飞书身份只认一个账号）。"""
    ent = await webauth.create_enterprise("安康", "13800138000", "Pw1!pass")
    await webauth.bind_feishu("13800138000", "ou_x")
    await webauth.register_employee(
        ent["invite_code"], "13900139000", "Emp1!pass", name="王", position="销售", id_card="11010119900307123X")
    await webauth.bind_feishu("13900139000", "ou_x")
    assert fake_db["users"]["13800138000"]["feishu_open_id"] == ""        # 旧账号被解绑
    assert fake_db["users"]["13900139000"]["feishu_open_id"] == "ou_x"


async def test_claim_code_invalid_or_empty(fake_redis):
    assert await webauth.consume_claim_code("NOPE") is None
    assert await webauth.consume_claim_code("") is None
    assert "error" in await webauth.bind_feishu_by_code("NOPE", "ou_x")    # 码无效
    assert "error" in await webauth.bind_feishu("13800138000", "")          # 缺 open_id


# ── 会话（mock Redis）──
class _FakeRedis:
    def __init__(self):
        self.kv: dict = {}

    async def set(self, k, v, ex=None):
        self.kv[k] = v

    async def get(self, k):
        return self.kv.get(k)

    async def delete(self, k):
        self.kv.pop(k, None)


@pytest.fixture
def fake_redis(monkeypatch):
    fr = _FakeRedis()

    async def _gr():
        return fr

    monkeypatch.setattr(webauth, "_get_redis", _gr)
    return fr


async def test_session_lifecycle(fake_redis):
    tok = await webauth.create_session(
        {"user_id": 1, "account": "13800138000", "role": "boss", "name": "老板", "enterprise_id": 7}
    )
    assert tok
    s = await webauth.get_session(tok)
    assert s and s["role"] == "boss" and s["account"] == "13800138000" and s["enterprise_id"] == 7
    await webauth.revoke_session(tok)
    assert await webauth.get_session(tok) is None
    assert await webauth.get_session(None) is None


# ── 一键开通 provision_existing_enterprise（私有化·后台「开通」与 CLI 同口径）──
class _ProvConn:
    """自包含小 fake：覆盖 provision_existing_enterprise + issue_gateway_token 的 SQL。"""

    def __init__(self, db: dict):
        self.db = db  # {"eid":1,"gateway_token":None|str,"points_balance":int,"paid_until":..,"status":..}

    async def fetchrow(self, sql: str, *args):
        s = " ".join(sql.split())
        if s.startswith("SELECT enterprise_id, status, gateway_token, gateway_token_enc, points_balance, paid_until"):
            if args[0] != self.db["eid"]:
                return None
            return {"enterprise_id": self.db["eid"], "status": self.db.get("status"),
                    "gateway_token": self.db["gateway_token"],
                    "gateway_token_enc": self.db.get("gateway_token_enc"),
                    "points_balance": self.db.get("points_balance", 0),
                    "paid_until": self.db.get("paid_until")}
        if "UPDATE enterprises SET gateway_token=$1" in s:        # issue_gateway_token(legacy 明文路)
            self.db["gateway_token"] = args[0]
            return {"enterprise_id": self.db["eid"]}
        if "gateway_token_hash=$1" in s and "UPDATE enterprises" in s:   # issue(哈希+加密路·#14c)
            self.db["gateway_token_hash"], self.db["gateway_token_enc"] = args[0], args[1]
            self.db["gateway_token"] = None
            return {"enterprise_id": self.db["eid"]}
        return None

    async def execute(self, sql: str, *args):
        s = " ".join(sql.split())
        if "UPDATE enterprises SET status='active', paid_until" in s:   # 首次：带 paid+points
            self.db["status"], self.db["paid_until"], self.db["points_balance"] = "active", args[0], args[1]
        elif "UPDATE enterprises SET status='active' WHERE" in s:        # 重复：只翻 active
            self.db["status"] = "active"
        return "OK"


class _ProvCtx:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return _ProvConn(self.db)

    async def __aexit__(self, *a):
        return False


async def test_provision_issues_token_when_missing(monkeypatch):
    db = {"eid": 1, "gateway_token": None, "points_balance": 0}
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda *a, **k: _ProvCtx(db))
    r = await webauth.provision_existing_enterprise(1, days=365, points=999)
    assert r["ok"] and r["enterprise_id"] == 1 and r["first_time"] is True
    assert r["gateway_token"].startswith("qkit_")          # 没令牌→签发
    assert db["status"] == "active" and db["points_balance"] == 999   # 首次：发初始积分
    assert r["paid_until"]


async def test_provision_keeps_existing_token_and_points(monkeypatch):
    # 重复开通：已花到 50k 的客户，不能被重置回默认 1M（防免费充值）
    db = {"eid": 1, "gateway_token": "qkit_OLDTOKEN", "points_balance": 50_000,
          "paid_until": "2027-01-01"}
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda *a, **k: _ProvCtx(db))
    r = await webauth.provision_existing_enterprise(1, points=1_000_000)
    assert r["gateway_token"] == "qkit_OLDTOKEN"            # 已有→不轮换(不断已连客户)
    assert r["first_time"] is False
    assert r["points"] == 50_000 and db["points_balance"] == 50_000   # 积分不被重置
    assert db["status"] == "active"


async def test_provision_missing_enterprise(monkeypatch):
    db = {"eid": 1, "gateway_token": None, "points_balance": 0}
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda *a, **k: _ProvCtx(db))
    r = await webauth.provision_existing_enterprise(999)    # 不存在
    assert "error" in r
