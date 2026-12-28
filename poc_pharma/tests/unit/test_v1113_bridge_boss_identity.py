"""1. SECRETARY_OPERATOR[_<来源>] / SECRETARY_BOSS_OPEN_ID 只在秘书对接请求里认成老板——飞书「批准 N」、出厂价、
   全部工具、Esther 转达与读老板消息在别处一律不认（存量客户这里填的常是人类秘书本人）；
2. 秘书对接端点回给对接端的话不含内部代号（出厂闸⑥字符串面），全仓出厂字符串零残留；
3. Esther 的「是不是秘书对接」按会话号前缀判（会话号带来源/发送人后，原来的整串比较永远不成立）；
4. 服务启动先载一次角色表与能力设置再接请求（失败 / 卡住都不阻塞启动）；
5. 订单台账 / 协议台账同步归到经理（原来不在任何角色表里，权限管控默认开后经理也用不了）；
6. 团队成员列表老板那一行不出「重置密码」；非老板不出积分卡兑换 / 充值入口；
7. 飞书里待审批的账号与企业微信、海外通道同口径：私聊回「等老板审批」、群里不出声、认领绑定照常。
"""
from __future__ import annotations

import asyncio
import inspect
import pathlib
import time
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi import HTTPException

import poc_pharma.main as main
from poc_pharma.agents.secretary.capabilities import team_relay
from poc_pharma.shared import caller_identity, capability_policy, rbac, runtime_flags, service_base
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.shared.operator_context import current_operator, current_web_uid
from poc_pharma.tests.unit.test_v1104_feishu_identity_agg import (  # noqa: F401 - 复用 webhook 夹具
    _event,
    client,
    wh,
)

ROOT = pathlib.Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
_PENDING_REPLY = "你的账号还在等老板审批，审批通过后就能在这里派活了。"


@pytest.fixture(autouse=True)
def _ctx(monkeypatch):
    """无身份、无会话起步；角色缓存与能力设置用完原样还回去；本机 .env 渗进来的按来源代办身份清掉。"""
    t1, t2, t3 = current_operator.set(""), current_web_uid.set(""), current_chat_id.set("")
    saved = {n: dict(getattr(rbac, n)) for n in ("_USER_ROLES", "_ROLE_CACHE", "_ADMIN_ROLES")}
    for k in ("SECRETARY_OPERATOR_WECHAT", "SECRETARY_OPERATOR_WORKBUDDY", "RBAC_MEMBERS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(capability_policy, "_CACHE", {})
    yield
    current_operator.reset(t1)
    current_web_uid.reset(t2)
    current_chat_id.reset(t3)
    for n, snap in saved.items():
        d = getattr(rbac, n)
        d.clear()
        d.update(snap)


def _rbac_on(monkeypatch) -> None:
    monkeypatch.setitem(runtime_flags._CACHE, "FF_RBAC", True)


def _no_accounts(monkeypatch) -> None:
    """账号表里查不到这个人（老板没在网页注册 / 那个 open_id 本就不是账号）。"""
    class _C:
        async def fetchrow(self, q: str, *a: Any) -> Any:
            return None

    @asynccontextmanager
    async def _conn():
        yield _C()
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _conn)


# ══════════ 1. 装机配的老板身份只在秘书对接请求里认 ══════════
@pytest.mark.parametrize("chat_id,is_boss", [
    ("", False),                                           # main 进程（飞书「批准 N」）/ 定时任务
    ("oc_p2p_secretary", False),                           # 飞书私聊
    ("oc_team_group", False),
    ("dash:1:7:main", False),                              # 网页
    ("wecom-zhang", False),
    ("relay:oc_p2p", False),                               # 飞书里 Esther 转达给同事
    ("workbuddy-secretaryX", False),
    ("workbuddy-secretary", True),                         # 老会话号
    ("workbuddy-secretary:workbuddy", True),
    ("workbuddy-secretary:wechat:0a1b2c3d4e5f", True),
    ("relay:workbuddy-secretary:workbuddy", True),         # 对接请求经 Esther 转达给同事的那一跳
])
def test_env_boss_only_inside_secretary_bridge(monkeypatch, chat_id: str, is_boss: bool) -> None:
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_human_secretary")
    monkeypatch.setenv("SECRETARY_BOSS_OPEN_ID", "ou_boss_cfg")
    current_chat_id.set(chat_id)
    want = "boss" if is_boss else "default"
    assert rbac.role_of("ou_human_secretary") == want
    assert rbac.role_of("ou_boss_cfg") == want


def test_env_boss_gets_no_boss_power_outside_bridge(monkeypatch) -> None:
    """飞书里那个人（常是人类秘书本人）：不再看得到出厂价、不能用老板才有的工具；对接请求里照旧代老板办。"""
    _rbac_on(monkeypatch)
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_human_secretary")
    current_operator.set("ou_human_secretary")
    current_chat_id.set("oc_p2p_secretary")
    assert rbac.sees_factory_price() is False
    assert rbac.can_use("generate_financial_report") is False
    current_chat_id.set("workbuddy-secretary:workbuddy")
    assert rbac.sees_factory_price() is True
    assert rbac.can_use("generate_financial_report") is True


def test_per_source_operator_only_for_its_own_source(monkeypatch) -> None:
    """按来源单配的代办身份（SECRETARY_OPERATOR_WECHAT）只在那条对接里认。"""
    monkeypatch.setenv("SECRETARY_OPERATOR_WECHAT", "ou_wx_proxy")
    current_chat_id.set("workbuddy-secretary:wechat:0a1b2c3d4e5f")
    assert rbac.role_of("ou_wx_proxy") == "boss"
    current_chat_id.set("workbuddy-secretary:workbuddy")
    assert rbac.role_of("ou_wx_proxy") == "default"
    current_chat_id.set("oc_p2p")
    assert rbac.role_of("ou_wx_proxy") == "default"


def test_account_table_still_wins_and_channel_ids_never_env_boss(monkeypatch) -> None:
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_human_secretary")
    monkeypatch.setenv("SECRETARY_BOSS_OPEN_ID", "wecom:zhang")
    current_chat_id.set("workbuddy-secretary:workbuddy")
    monkeypatch.setitem(rbac._USER_ROLES, "ou_human_secretary", "default")
    assert rbac.role_of("ou_human_secretary") == "default", "账号表里有这人 → 以账号表为准"
    assert rbac.role_of("wecom:zhang") == "default", "带冒号的通道身份永不当老板"


async def test_caller_identity_and_esther_gates_outside_bridge(monkeypatch) -> None:
    """Esther 转达团队 / 读老板消息：飞书里那个人不再被当成老板；对接请求里照旧。"""
    _no_accounts(monkeypatch)
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_human_secretary")
    current_operator.set("ou_human_secretary")
    current_chat_id.set("oc_p2p_secretary")
    assert (await caller_identity.caller())[0] == caller_identity.STAFF
    sent: list[Any] = []

    async def _relay(message: str, key: str):
        sent.append((message, key))
        return {"reply": "ok", "member": key}
    monkeypatch.setattr(team_relay, "_relay_http", _relay)
    r = await team_relay.relay_to_team("出本月财务报表", "Atlas")
    assert r.get("boss_only") and sent == [], "不能以老板名义派活"
    assert (await team_relay.check_my_updates()).get("boss_only"), "不能读走老板的消息"
    current_chat_id.set("workbuddy-secretary:workbuddy")
    assert (await caller_identity.caller())[0] == caller_identity.BOSS
    assert (await team_relay.relay_to_team("出本月财务报表", "Atlas"))["reply"] == "ok"


async def test_feishu_approval_not_accepted_from_env_identity(monkeypatch) -> None:
    """飞书里回「批准 32」：装机配的那个 open_id 不再被当成老板（main 进程没有对接会话号）。"""
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_human_secretary")
    sent: list[str] = []

    async def _reply(fc, chat_id, text, **k):
        sent.append(text)
    decided: list[Any] = []

    async def _decide(*a: Any, **k: Any):
        decided.append(a)
        return None
    from poc_pharma.shared import approval_gate
    monkeypatch.setattr(main, "_send_reply", _reply)
    monkeypatch.setattr(approval_gate, "decide", _decide)
    await main._do_feishu_approval({"client": None}, "oc_p2p", "ou_human_secretary", True, 32, "")
    assert decided == [] and sent and "老板本人" in sent[0]


# ══════════ 2. 秘书对接端点回话不含内部代号 ══════════
async def test_secretary_endpoint_refusals_have_no_internal_codename(monkeypatch) -> None:
    from poc_pharma import dashboard_api as d
    monkeypatch.setenv("SECRETARY_TOKEN", "S3CRET")
    for k in ("SECRETARY_TOKEN_WORKBUDDY", "SECRETARY_ALLOWED_SENDERS", "SECRETARY_ALLOWED_SENDERS_WORKBUDDY",
              "SECRETARY_OPERATOR", "SECRETARY_BOSS_OPEN_ID"):
        monkeypatch.delenv(k, raising=False)
    details: list[str] = []

    async def _go(**kw: Any) -> None:
        with pytest.raises(HTTPException) as ei:
            await d.secretary_ask(body=d.SecretaryAskBody(message="本周销售额", **kw), x_secretary_token="S3CRET")
        details.append(str(ei.value.detail))
    await _go(sender="wx_stranger")          # 发送人不在白名单
    await _go()                              # 没配代办身份
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_gone")

    async def _inactive(op: str) -> bool:
        return False
    monkeypatch.setattr(d, "_secretary_operator_active", _inactive)
    await _go()                              # 代办账号已停用
    assert len(details) == 3
    for s in details:
        assert "秘书接入" not in s and "秘书对接" in s, s
    assert "白名单" in details[0], "对接端（MCP）按「白名单」认这一类拒绝"


# ══════════ 3. Esther 的「是不是秘书对接」按前缀判 ══════════
@pytest.mark.parametrize("chat_id,want", [
    ("workbuddy-secretary", True),
    ("workbuddy-secretary:workbuddy", True),
    ("workbuddy-secretary:wechat:0a1b2c3d4e5f", True),
    ("workbuddy-secretaryX", False),
    ("relay:workbuddy-secretary:wechat", False),
    ("dash:1:goal:secretary", False),
    ("", False),
])
def test_is_workbuddy_bridge_by_prefix(chat_id: str, want: bool) -> None:
    current_chat_id.set(chat_id)
    assert team_relay._is_workbuddy_bridge() is want


async def test_system_call_via_sourced_bridge_can_read_updates(monkeypatch) -> None:
    """没有个人身份、从带来源的对接会话进来（老部署没配代办身份时）：读老板消息那一路照旧认得出是对接。"""
    from poc_pharma.shared import secretary_outbox

    async def _drain(eid: Any = None, *a: Any, **k: Any):
        return [{"from": "Nova", "text": "出图好了"}]
    monkeypatch.setattr(secretary_outbox, "drain_team_updates", _drain)
    current_chat_id.set("workbuddy-secretary:workbuddy")
    assert (await team_relay.check_my_updates())["updates"][0]["from"] == "Nova"
    current_chat_id.set("dash:1:goal:secretary")
    assert (await team_relay.check_my_updates()).get("boss_only")


# ══════════ 4. 启动先载角色表 ══════════
class _RolesConn:
    async def fetch(self, q: str, *a: Any) -> list:
        if "SELECT user_id, feishu_open_id, role, name FROM app_users WHERE status='active'" in q:
            return [{"user_id": 1, "feishu_open_id": "ou_boss", "role": "boss", "name": "王总"}]
        return []

    async def execute(self, q: str, *a: Any) -> str:
        return "OK"


async def test_boss_not_readonly_right_after_startup(monkeypatch) -> None:
    """权限管控默认开：角色缓存空着时老板按只读判；启动预载一次之后立刻按老板判。"""
    _rbac_on(monkeypatch)
    rbac._USER_ROLES.clear()
    current_operator.set("ou_boss")
    assert rbac.can_use("generate_financial_report") is False, "前提：预载前角色缓存是空的"

    @asynccontextmanager
    async def _conn():
        yield _RolesConn()
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _conn)
    await service_base._warm_roles("cockpit")
    assert rbac.can_use("generate_financial_report") is True


async def test_warm_roles_never_blocks_startup(monkeypatch) -> None:
    """一步报错、一步卡住：各自限时吞掉，启动照常往下走。"""
    async def _boom():
        raise RuntimeError("db down")

    async def _hang():
        await asyncio.sleep(30)
    monkeypatch.setattr(rbac, "refresh_roles_from_app_users", _boom)
    monkeypatch.setattr(capability_policy, "refresh", _hang)
    monkeypatch.setattr(service_base, "_WARM_ROLES_TIMEOUT", 0.05)
    t0 = time.monotonic()
    await service_base._warm_roles("sales")
    assert time.monotonic() - t0 < 2


def test_lifespan_warms_roles_before_serving() -> None:
    src = inspect.getsource(service_base.create_agent_service)
    i = src.index("await _warm_roles(agent_name)")
    assert src.index("await init_pool()") < i < src.index("        yield\n"), "连接池之后、开始接请求之前"


# ══════════ 5. 台账同步归经理 ══════════
@pytest.mark.parametrize("role,ok", [("boss", True), ("manager", True), ("sales", False), ("ops", False),
                                     ("default", False)])
def test_ledger_sync_tools_reach_manager(monkeypatch, role: str, ok: bool) -> None:
    _rbac_on(monkeypatch)
    monkeypatch.setitem(rbac._USER_ROLES, "ou_x", role)
    current_operator.set("ou_x")
    for tool in ("sync_order_ledger", "sync_agreement_ledger"):
        assert rbac.can_use(tool) is ok, (role, tool)


def test_every_worker_tool_reachable_by_some_non_boss_role() -> None:
    """三位做事的同事（Aria/Iris/Atlas）登记的每个工具，至少有一个非老板角色能用——原来两个台账同步
    不在任何角色表里，权限管控默认开后只有老板用得了（真要只给老板的工具，在这里显式列出来）。"""
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    boss_only: set[str] = set()
    non_boss: set[str] = set()
    for tools in rbac.ROLE_TOOLS.values():
        if tools != rbac._ALL:
            non_boss |= set(tools)
    names = {str(t["name"]) for t in [*SALES_TOOLS, *CLIENT_TOOLS, *COCKPIT_TOOLS]}
    assert names - non_boss - boss_only == set()
    assert capability_policy.default_state("manager", "biz_data") == "all"
    assert capability_policy.default_state("sales", "biz_data") == "none"


# ══════════ 6. 前端两处 ══════════
def test_team_list_hides_reset_password_on_boss_row() -> None:
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert app.count("api.resetEmployeePw(m.account, npw)") == 2
    assert ('{!pend && !off && m && m.role !== "boss" && <QsBtn sm onClick={() => setInputModal('
            '{ tip: `给 ${m.name || m.account} 重置新密码`') in app, "浅色列表：老板那一行不出「重置密码」"
    assert ('{m.role !== "boss" && <Btn2 onClick={(e: any) => { e?.stopPropagation?.(); setInputModal('
            '{ tip: `给 ${m.name || m.account} 重置新密码`') in app, "深色列表同口径"


def test_wallet_redeem_entry_only_for_boss() -> None:
    """兑换码 / 通知服务台两个接口只给老板——员工那边不出入口（原来点了只会 403）。"""
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    wc = (SRC / "WalletCard.tsx").read_text(encoding="utf-8")
    assert 'canRedeem={demo || myRole === "boss"}' in app
    assert "canRedeem = true" in wc and "{!open && canRedeem && (" in wc and "{open && canRedeem && (" in wc
    assert '{(demo || myRole === "boss") && <button onClick={() => setPage("我的积分")}' in app, "深色侧栏卡同口径"


# ══════════ 7. 飞书待审批账号 ══════════
def test_feishu_pending_account_same_reply_as_wecom_and_channels(wh, monkeypatch) -> None:  # noqa: F811
    async def _pending(open_id: str) -> str:
        return "pending"
    sent: list[str] = []

    async def _reply(fc, chat_id, text, **k):
        sent.append(text)
    monkeypatch.setattr(main, "_feishu_account_status", _pending)
    monkeypatch.setattr(main, "_send_reply", _reply)
    r = client.post("/webhook", json=_event("cli_sales", "om_p1", "查下本月销售额", chat_type="p2p", open_id="ou_new"))
    assert r.json()["msg"] == "pending account" and wh["agg"] == [] and wh["bg"] == []
    assert sent == [_PENDING_REPLY]
    r = client.post("/webhook", json=_event("cli_sales", "om_p2", "@Aria 查下本月销售额", open_id="ou_new",
                                            mentions=[{"name": "Aria"}]))
    assert r.json()["msg"] == "pending account" and len(sent) == 1, "群里不出声"
    client.post("/webhook", json=_event("cli_sales", "om_p3", "绑定 ABC123", chat_type="p2p", open_id="ou_new"))
    assert wh["bind"] == ["ou_new"], "认领绑定照常"
    for rel in ("poc_pharma/wecom/service.py", "poc_pharma/channels/router.py"):
        assert _PENDING_REPLY in (ROOT / rel).read_text(encoding="utf-8"), f"{rel} 同一句话"


def test_feishu_active_account_unaffected(wh) -> None:  # noqa: F811
    client.post("/webhook", json=_event("cli_sales", "om_p4", "查下本月销售额", chat_type="p2p", open_id="ou_ok"))
    assert wh["agg"] and wh["agg"][0][2] == "ou_ok"
