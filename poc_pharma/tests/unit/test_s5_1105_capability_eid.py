"""多企业权限兜底串企业（capability_policy._eid_now）+ 同类「只有一家就当它」兜底。

锁：
- 单租户客户机：请求没带企业号时，缓存里只有一家就是它（逐字节同以前）；两家则不套；
- 中央多租户：绝不看缓存里有几家——A 企业老板给「只读」打开 / 关掉的能力，不放行也不锁住 B 企业的飞书员工；
  网页会话（含 Esther 转达 relay:dash:…）按会话里的企业；飞书 / 企微等中央自家渠道 → CENTRAL_HOME_ENTERPRISE_ID
  那家（没配 = 出厂表）；网页账号却没带网页会话号 → 出厂表；转达会话收成哈希尾 → 出厂表；
- tenant.own_eid / seed 打戳：中央多租户库里只有一家也不认领（结果进程内永久缓存，第二家注册后会串）。
"""
from __future__ import annotations

import contextlib

import pytest

from poc_pharma.shared import capability_policy as cp
from poc_pharma.shared import rbac, tenant

A, B = 5, 6
OPEN = {("role", "default", "price_edit"): True}     # 「只读」角色被老板打开改价
CLOSE = {("role", "default", "quote"): False}        # 「只读」角色被老板关掉报价（出厂只读能查价）


@pytest.fixture
def ctx(monkeypatch):
    """FF_RBAC 开；缓存直接摆；按需切会话号 / 发起人（不连库）。"""
    from poc_pharma.shared import operator_context, runtime_flags
    from poc_pharma.shared.kb_tool import current_chat_id
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: name == "FF_RBAC" or bool(default))
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID", raising=False)
    cp._CACHE.clear()
    cp._OID_UID.clear()
    monkeypatch.setitem(rbac._USER_ROLES, "ou_b_staff", "default")
    monkeypatch.setitem(rbac._USER_ROLES, "web:31", "default")

    @contextlib.contextmanager
    def as_(chat: str, *, op: str = "", web: str = ""):
        t = (current_chat_id.set(chat), operator_context.current_operator.set(op),
             operator_context.current_web_uid.set(web), runtime_flags._current_eid.set(None))
        try:
            yield
        finally:
            current_chat_id.reset(t[0])
            operator_context.current_operator.reset(t[1])
            operator_context.current_web_uid.reset(t[2])
            runtime_flags._current_eid.reset(t[3])
    yield as_
    cp._CACHE.clear()
    cp._OID_UID.clear()


def _factory(tool: str) -> bool:
    return tool in rbac.ROLE_TOOLS["default"]


# ═════════════ 单租户：行为不变 ═════════════

def test_单租户_缓存只有一家就按它_两家不套(ctx):
    cp._CACHE[A] = dict(OPEN)
    with ctx("oc_group", op="ou_b_staff"):
        assert cp._eid_now("ou_b_staff") == A
        assert rbac.can_use("set_product_price") is True, "单租户：本机那家老板打开的，本机员工就能用（同以前）"
    cp._CACHE[B] = {}
    with ctx("oc_group", op="ou_b_staff"):
        assert cp._eid_now("ou_b_staff") is None
        assert rbac.can_use("set_product_price") is _factory("set_product_price")


def test_单租户_请求带了企业号照旧用它(ctx):
    from poc_pharma.shared import runtime_flags
    cp._CACHE[A] = dict(OPEN)
    cp._CACHE[B] = {}
    with ctx("oc_group", op="ou_b_staff"):
        tok = runtime_flags._current_eid.set(A)
        try:
            assert cp._eid_now("ou_b_staff") == A and rbac.can_use("set_product_price") is True
        finally:
            runtime_flags._current_eid.reset(tok)


# ═════════════ 中央多租户：两家互不串 ═════════════

@pytest.fixture
def multi(monkeypatch):
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    yield


def test_多租户_A打开的能力_不放行B的飞书员工(ctx, multi):
    """S5 原场景：缓存里只有 A 一家（只有 A 设过权限）；B 企业员工从飞书来（oc_…·请求没带企业号）。"""
    cp._CACHE[A] = dict(OPEN)
    with ctx("oc_b_group", op="ou_b_staff"):
        assert cp._eid_now("ou_b_staff") is None
        assert rbac.can_use("set_product_price") is _factory("set_product_price") is False


def test_多租户_A关掉的能力_不锁住B的员工(ctx, multi):
    cp._CACHE[A] = dict(CLOSE)
    assert _factory("lookup_price"), "前提：只读出厂能查价"
    with ctx("oc_b_group", op="ou_b_staff"):
        assert rbac.can_use("lookup_price") is True
    with ctx(f"dash:{B}:31", web="31"):
        assert rbac.can_use("lookup_price") is True, "B 的网页员工也不被 A 的设置锁住"
    with ctx(f"dash:{A}:31", web="31"):
        assert rbac.can_use("lookup_price") is False, "A 自己的员工照 A 的设置"


def test_多租户_网页会话与转达会话_按会话里的企业(ctx, multi):
    cp._CACHE[A] = dict(OPEN)
    cp._CACHE[B] = {("role", "default", "price_edit"): False}
    with ctx(f"dash:{A}:31", web="31"):
        assert cp._eid_now("web:31") == A and rbac.can_use("set_product_price") is True
    with ctx(f"relay:dash:{B}:31", web="31"):
        assert cp._eid_now("web:31") == B and rbac.can_use("set_product_price") is False
    with ctx("relay:h" + "0" * 24, op="ou_b_staff"):
        assert cp._eid_now("ou_b_staff") is None, "转达会话收成哈希尾：认不出原会话 → 出厂表"


def test_多租户_中央自家渠道_用自家企业_没配就出厂表(ctx, multi, monkeypatch):
    cp._CACHE[A] = dict(OPEN)
    cp._CACHE[B] = {("role", "default", "price_edit"): False}
    with ctx("oc_home_group", op="ou_b_staff"):
        assert cp._eid_now("ou_b_staff") is None, "没配 CENTRAL_HOME_ENTERPRISE_ID：归属不明 → 出厂表"
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", str(B))
    with ctx("oc_home_group", op="ou_b_staff"):
        assert cp._eid_now("ou_b_staff") == B
        assert rbac.can_use("set_product_price") is False, "飞书是中央自家渠道 → 套自家（B）的设置，不是 A 的"
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", str(A))
    with ctx("oc_home_group", op="ou_b_staff"):
        assert rbac.can_use("set_product_price") is True


def test_多租户_网页账号没带网页会话号_不归自家企业(ctx, multi, monkeypatch):
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", str(A))
    cp._CACHE[A] = dict(OPEN)
    with ctx("", web="31"):
        assert cp._eid_now("web:31") is None
        assert rbac.can_use("set_product_price") is False


def test_源码锁_判定不再看缓存里有几家_除非单租户():
    import inspect
    src = inspect.getsource(cp._eid_now)
    assert "if not multi:" in src and "len(_CACHE) == 1" in src
    assert src.index("if not multi:") < src.index("len(_CACHE) == 1"), "「只有一家就当它」只许在单租户分支里"
    assert "_multi_tenant_eid(subject_key)" in src
    assert "_CACHE.get(_eid_now(subject_key))" in inspect.getsource(cp.decide)


# ═════════════ 同类兜底：own_eid / seed 打戳 ═════════════

def _patch_fetch(monkeypatch, rows) -> None:
    class _Conn:
        async def fetch(self, *a, **k):
            return rows

    conn = _Conn()

    class _Ctx:
        async def __aenter__(self):
            return conn

        async def __aexit__(self, *a):
            return False
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda: _Ctx())
    tenant.reset_cache()


async def test_own_eid_多租户库里只有一家也不认领(monkeypatch):
    _patch_fetch(monkeypatch, [{"enterprise_id": 3}])
    assert await tenant.own_eid() == 3, "单租户：唯一一家就是本机（同以前）"
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    tenant.reset_cache()
    assert await tenant.own_eid() is None
    assert await tenant.current_eid(chat_id="oc_x") is None, "认不出归属的调用不再落到第一家"
    tenant.reset_cache()


async def test_seed打戳_多租户库里只有一家也不归它(monkeypatch):
    from poc_pharma.db import seed

    class _Conn:
        def __init__(self):
            self.executed: list = []

        async def fetch(self, *a, **k):
            return [{"enterprise_id": 3}]

        async def execute(self, *a, **k):
            self.executed.append(a)
    single = _Conn()
    await seed._stamp_business_tables(single)
    assert single.executed and all(a[1] == 3 for a in single.executed), "单租户：唯一一家就归它（同以前）"
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    multi = _Conn()
    await seed._stamp_business_tables(multi)
    assert multi.executed == [], "多租户：一行都不打戳"
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "8")
    pinned = _Conn()
    await seed._stamp_business_tables(pinned)
    assert pinned.executed and all(a[1] == 8 for a in pinned.executed), "钉了实例企业号=单租户·按它"
