"""权限设置（c「老板来确认给经理什么权限，老板来确认给其他员工什么权限」）。

锁：能力里的工具都是真登记过的；没设过=出厂表逐字节不变；按角色设 → 该角色生效；按人设优先于角色；
老板永远全部；权限管控关着整体放行（与原来一致）；对话里两种确认卡；接口只给老板且改动要再验身；
界面面板与三语。
"""
from __future__ import annotations

import pathlib

import pytest

from poc_pharma.shared import capability_policy as cp
from poc_pharma.shared import rbac

ROOT = pathlib.Path(__file__).resolve().parents[3]


@pytest.fixture
def policy(monkeypatch):
    """直接摆缓存（不连库）；FF_RBAC 开；以网页身份 web:9（销售）发起。"""
    from poc_pharma.shared import operator_context, runtime_flags
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: name == "FF_RBAC" or bool(default))
    cp._CACHE.clear()
    cp._OID_UID.clear()
    monkeypatch.setitem(rbac._USER_ROLES, "web:9", "sales")
    monkeypatch.setitem(rbac._USER_ROLES, "web:7", "boss")
    monkeypatch.setitem(rbac._USER_ROLES, "ou_li", "sales")
    t1 = operator_context.current_operator.set("")
    t2 = operator_context.current_web_uid.set("9")
    yield cp._CACHE
    operator_context.current_operator.reset(t1)
    operator_context.current_web_uid.reset(t2)
    cp._CACHE.clear()
    cp._OID_UID.clear()


def test_能力里的工具都是真登记过的():
    from poc_pharma.tests.unit.test_agent_tool_whitelist import _APPROVED
    for g, (_n, _d, tools) in cp.GROUPS.items():
        assert tools <= _APPROVED, (g, tools - _APPROVED)
    assert len(cp.TOOL_GROUP) == sum(len(t) for _n, _d, t in cp.GROUPS.values()), "一个工具只能归一项能力"


def test_没设过_出厂表不变(policy):
    assert rbac.can_use("generate_quotation") is True      # 销售出厂能报价
    assert rbac.can_use("analyze_sales") is False          # 销售出厂看不了经营数据
    assert rbac.can_use("set_product_price") is False


def test_按角色设_生效(policy):
    policy[1] = {("role", "sales", "biz_data"): True, ("role", "sales", "quote"): False}
    assert rbac.can_use("analyze_sales") is True and rbac.can_use("generate_financial_report") is True
    assert rbac.can_use("generate_quotation") is False and rbac.can_use("lookup_price") is False
    # 不归任何能力的工具照出厂（起销售出厂已含知识库检索·见 test_v1112_staff_identity）
    assert rbac.can_use("search_knowledge_base") is ("search_knowledge_base" in rbac.ROLE_TOOLS["sales"])


def test_按人设优先于角色(policy):
    policy[1] = {("role", "sales", "biz_data"): True, ("user", "9", "biz_data"): False,
                 ("user", "9", "price_edit"): True}
    assert rbac.can_use("analyze_sales") is False
    assert rbac.can_use("set_product_price") is True


def test_飞书身份按绑定的账号认人(policy):
    from poc_pharma.shared import operator_context
    cp._OID_UID["ou_li"] = 9
    policy[1] = {("user", "9", "biz_data"): True}
    tok = operator_context.current_operator.set("ou_li")
    try:
        assert rbac.can_use("analyze_sales") is True
    finally:
        operator_context.current_operator.reset(tok)


def test_老板永远全部(policy):
    from poc_pharma.shared import operator_context
    policy[1] = {("role", "boss", "quote"): False}
    tok = operator_context.current_web_uid.set("7")
    try:
        assert rbac.can_use("generate_quotation") is True
    finally:
        operator_context.current_web_uid.reset(tok)


def test_权限管控关着整体放行(policy, monkeypatch):
    from poc_pharma.shared import runtime_flags
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: False)
    policy[1] = {("role", "sales", "quote"): False}
    assert rbac.can_use("generate_quotation") is True


def test_界面显示的出厂值_分全部部分没有():
    """原来「任一能用就显示开」，只读的「客户资料与跟进」出厂 14 项只开 1 项却显示开。"""
    assert cp.default_state("sales", "quote") == "all" and cp.default_allowed("sales", "quote") is True
    assert cp.default_state("sales", "biz_data") == "none"
    assert cp.default_state("default", "customers") == "partial" and cp.default_allowed("default", "customers") is False
    assert cp.default_state("default", "price_edit") == "none"


def test_多租户没企业号不套别家设置(monkeypatch):
    """多租户中央上飞书请求没企业号时，原来会把唯一设过规则的那家企业的设置套给所有企业。"""
    from poc_pharma.shared import tenant
    from poc_pharma.shared.kb_tool import current_chat_id
    cp._CACHE.clear()
    cp._CACHE[7] = {("role", "default", "price_edit"): True}
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID", raising=False)
    tok = current_chat_id.set("oc_feishu_group")   # 飞书原生会话（别的用例可能把网页会话号漏在上下文里）
    try:
        assert cp._eid_now() is None and cp.decide("ou_x", "default", "set_product_price") is None
        monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)
        assert cp._eid_now() == 7
    finally:
        current_chat_id.reset(tok)
        cp._CACHE.clear()


async def test_设置校验():
    with pytest.raises(ValueError):
        await cp.set_rule(1, "role:boss", "quote", False)
    with pytest.raises(ValueError):
        await cp.set_rule(1, "role:sales", "nope", False)
    with pytest.raises(ValueError):
        await cp.set_rule(1, "who:9", "quote", False)


async def test_对话里两种确认卡(monkeypatch):
    import json

    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import taint, webauth
    store: dict = {}

    class _R:
        async def set(self, k, v, ex=None, nx=False):
            store[k] = v
            return True

        async def rpush(self, k, v):
            store.setdefault(k, []).append(v)

        async def expire(self, k, t):
            return True

    async def _r():
        return _R()

    async def _no(_c):
        return False

    async def _view(eid):
        return {"roles": {r: {g: {"on": cp.default_allowed(r, g), "custom": False} for g in cp.GROUPS} for r in cp.ROLES}}

    async def _members(eid):
        return [{"user_id": 9, "account": "li@x.com", "name": "小李", "role": "sales", "status": "active"}]
    monkeypatch.setattr(sa, "_redis", _r)
    monkeypatch.setattr(taint, "is_tainted", _no)
    monkeypatch.setattr(cp, "view", _view)

    async def _cards_ok(_c):
        return True
    monkeypatch.setattr(sa, "_client_has_cards", _cards_ok)
    monkeypatch.setattr(webauth, "list_enterprise_members", _members)
    boss = {"user_id": 7, "account": "b", "name": "Alex", "role": "boss", "enterprise_id": 1}
    await sa._propose(boss, "set_role_capability", {"capability": "改价与上下架", "role": "sales", "on": True}, "dash:1:7:c")
    await sa._propose(boss, "set_person_capability", {"capability": "经营数据与报表", "employee": "小李", "reset": True}, "dash:1:7:c")
    cards = [json.loads(v) for k, v in store.items() if k.startswith("sysact:card:")]
    by = {c["action"]: c for c in cards}
    assert by["set_role_capability"]["params"] == {"role": "sales", "group": "price_edit", "allowed": True}
    assert by["set_role_capability"]["lines"][:2] == ["现在：不能用", "改成：能用（这一组 12 项全部放开）"]
    assert by["set_person_capability"]["params"] == {"user_id": 9, "group": "biz_data", "allowed": None}
    assert "跟随角色" in by["set_person_capability"]["title"]
    assert "可以设的有" in (await sa._propose(boss, "set_role_capability", {"capability": "瞎编", "role": "sales"}, "dash:1:7:c"))["error"]
    assert "老板永远" in (await sa._propose(boss, "set_role_capability", {"capability": "quote", "role": "boss"}, "dash:1:7:c"))["error"] \
        or "角色可选" in (await sa._propose(boss, "set_role_capability", {"capability": "quote", "role": "boss"}, "dash:1:7:c"))["error"]


def test_接口只给老板且改动要再验身():
    src = (ROOT / "poc_pharma" / "capability_api.py").read_text(encoding="utf-8")
    assert "get_capabilities(user: dict[str, Any] = Depends(_boss_only))" in src
    assert src.count("Depends(_boss_only_stepup)") == 2
    assert "老板永远全部能用，不用单独设置" in src
    main = (ROOT / "poc_pharma" / "main.py").read_text(encoding="utf-8")
    assert "app.router.routes.extend(capability_router.routes)" in main
    assert "capability_policy.decide(key, role, tool_name)" in (ROOT / "poc_pharma" / "shared" / "rbac.py").read_text(encoding="utf-8")
    sb = (ROOT / "poc_pharma" / "shared" / "service_base.py").read_text(encoding="utf-8")
    assert sb.count("await _cp.maybe_refresh()") == 2 and "capability_policy.refresh()" in sb


def test_界面面板与三语():
    app = (ROOT / "frontend" / "src" / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert "<CapabilityPanel " in app and "{capSec}" in app and 't("改角色")' in app
    panel = (ROOT / "frontend" / "src" / "CapabilityPanel.tsx").read_text(encoding="utf-8")
    assert "api.setRoleCapability" in panel and "api.setPersonCapability" in panel
    api = (ROOT / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")
    assert 'withReauth(() => req("/api/dashboard/capabilities/role"' in api
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        s = (ROOT / "frontend" / "src" / f).read_text(encoding="utf-8")
        for k in ("能力权限", "跟随角色", "不允许", "改角色", "单独给某个人设置", "恢复出厂"):
            assert f'"{k}":' in s, (f, k)
