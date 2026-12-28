# ruff: noqa: N802, N806
"""给任意一位客户**指定负责人**的界面入口（补断头——后端接口与前端封装早就有，界面上原来只有「待确认的负责人」在调）。

只动了前端：`BizView.tsx` 客户详情里多一行「负责人」（`OwnerRow`）。锁两类东西：

静态（读前端源码）：
  - 客户详情里有这一行，只在对象是客户时出现；老板 / 经理（后端给的 `can_manage`）才有按钮，员工只看——前端不自己猜角色；
  - 指定 / 换一位 / 取消指定都先过应用内确认（写明后果），再调带再验身的 `bvApi.setOwner`；没有原生弹框；没有批量；
  - 挑人的名单与「CRM 负责人对应」卡的下拉同一个来源（`GET …/owner-map` 的 `members`）；读不到分三态，不当成「没有成员」；
  - 没指定时「自动认」到的是谁，回包里没有 → 界面照实说显示不出，不编；
  - 全页调指定负责人接口的位置数：「CRM 负责人对应」卡里照旧（R4 / R5 / R8 的锁一条没改），客户详情这一行另有两处（指定或换人 / 取消）；
  - 询盘改派的回包里没有客户的实体编号 → 询盘页只保留那两句文字（哪天后端带上了编号，这把锁会红，提醒补「去指定负责人」直达）。

行为（真 `bizview` + 内存库）——界面上写给人看的那几句后果，后端确实是这样：
  - 指定了某人 → 原来自动认的负责人不再算数；取消指定（账号传 0 或空）→ 回到自动认的口径；
  - 详情回包里 `state.entity.owner_uid` 就是指定的账号（没指定是空），员工看时 `money_scope == "own"` 表示他是负责人；
  - 成员名单带部门与登录邮箱两栏、不含老板。
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import bizview_api as api
from poc_pharma import inquiry_api
from poc_pharma.shared import bizview as bv
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import EID, LI, MGR, ZHAO
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import mem as mem  # noqa: F401 (夹具)
from poc_pharma.tests.unit.test_fix1375_r4_owner_confirm import (
    USERS,
    _claim,
    _customer7,
    _fake_users,
    _route_dep,
)

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
NATIVE = re.compile(r"(?<![\w.])(window\.)?(prompt|confirm|alert)\(")


def _ui() -> str:
    return (SRC / "BizView.tsx").read_text(encoding="utf-8")


def _row(ui: str) -> str:
    return ui[ui.index("function OwnerRow("):ui.index("function PendingCard(")]


def _keys(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


# ── 静态：入口在不在、谁看得到按钮 ──────────────────────────────────────────────────────
def test_客户详情里有负责人一行_只在客户上出现_按钮只给后端说能管的人() -> None:
    ui = _ui()
    card = ui[ui.index("function EntityCard("):ui.index("function OwnerRow(")]
    # 只在对象是客户、且回包里带了这一栏时出现（老后端没有这一栏 → 不出现，不显示成「还没有指定」）
    assert '{e.kind === "customer" && "owner_uid" in e && (' in card
    assert ('<OwnerRow key={e.id} e={e} own={ent.money_scope === "own"} canManage={canManage} demo={demo} ping={ping}\n'
            "            team={team} teamFail={teamFail} onLoadTeam={onLoadTeam} onChanged={onOwnerSet} />") in card
    # 能不能管 = 后端 meta 接口给的 can_manage（老板 + 经理）；前端不读角色、不自己判E5-3：演示态里 ent 先过 tDemo（演示数
    # 据跟界面语言）·真实数据照旧原样传
    assert "<EntityCard ent={demo ? tDemo(ent) : ent} fail={entFail} canManage={!!meta.can_manage} demo={demo} ping={ping}" in ui
    assert '"can_manage": _biz(user)' in inspect.getsource(api.bizview_meta)
    row = _row(ui)
    for bad in ("useMyRole", "role ===", "is_boss", "isBoss", "localStorage"):
        assert bad not in row, bad
    # 员工：没有按钮、没有挑人的下拉；两个动作函数里再拦一次
    assert "right={canManage && !picking ? (" in row and ") : undefined}>" in row
    assert "{canManage && picking && " in row
    assert row.count("if (!canManage || busy") == 2, "指定 / 取消两个动作都先看 can_manage"
    # 员工看到的四种说法都只用回包里的两样（owner_uid 有没有、money_scope 是不是 own），不出现别人的姓名
    staff = row[row.index("const who = !canManage"):row.index(": cur == null ? t(")]
    for s in ('t("你是这位客户的负责人（老板 / 经理指定的）")', 't("老板 / 经理已经给这位客户指定了负责人")',
              't("你是这位客户的负责人（自动认的：订单上的销售、CRM 里对上的负责人或被分配询盘的同事是你）")', 't("还没有人指定负责人（按自动认的算）")'):
        assert s in staff, s
    assert "memberText" not in staff and "members" not in staff, "员工那一支不拿成员名单认人"


def test_指定_换人_取消都先过应用内确认_再调带再验身的接口_成功后刷新() -> None:
    ui = _ui()
    row = _row(ui)
    assert not NATIVE.search(ui), "整页没有原生弹框"
    save = row[row.index("const save = async"):row.index("const clear = async")]
    clear = row[row.index("const clear = async"):row.index("const who = ")]
    # 指定 / 换一位
    assert save.index("await uiConfirm(ask)") < save.index("await bvApi.setOwner(Number(e.id), uid)") < save.index("onChanged()")
    assert "指定后 TA 能看到这位客户的订单额、应收等金额；原来自动认的负责人不再算数。" in save, "确认框写明后果"
    assert "换了之后 TA 能看到这位客户的订单额、应收等金额；原来指定的那位、原来自动认的负责人都不再算数。" in save
    assert "{ x: memberText(m), y: cust }" in save, "确认框里写的是姓名（部门）· 登录邮箱 + 客户名"
    assert "const m = members.find((x) => Number(x.user_id) === uid);" in save and "|| !uid || !m || uid === cur) return;" in save, \
        "只发名单里有的人；选的就是现在这位不发"
    # 取消指定：后端把 0 / 空都当「取消」（行为锁在下面）
    assert clear.index("await uiConfirm(tf(") < clear.index("await bvApi.setOwner(Number(e.id), 0)") < clear.index("onChanged()")
    assert "取消后回到自动认的口径" in clear and "就看不到这位客户的金额了" in clear, "取消的后果写明"
    assert "|| cur == null) return;" in clear, "没有指定的时候没有东西可取消"
    for fn in (save, clear):
        assert 'if (demo) { ping(t("演示模式不会真的修改")); return; }' in fn
        assert "catch (x: any) { ping(ownerFailText(x)); }" in fn and "finally { setBusy(false); }" in fn
        assert "for (" not in fn and "Promise.all" not in fn and "setOwnerNoAsk" not in fn, "一次只动一位客户·每次都经再验身"
    # 失败怎么说：再验身没过 / 过期、没有权限、其余照后端给的原因
    fail = ui[ui.index("const ownerFailText = "):ui.index("const fmtDate = ")]
    assert 'x?.status === 428 ? t("身份验证没有通过或已过期")' in fail and 'x?.status === 403 ? t("只有老板和经理能指定负责人")' in fail
    assert 'td(String(x?.detail || t("没办成，请稍后再试")))' in fail
    # 再验身以后端为准：接口的门 = 老板 + 经理 + 再验身；前端封装包着 withReauth（R5 的原样·本路没动封装）
    assert _route_dep("/api/dashboard/bizview/entity/{entity_id}/owner", "POST") == [api._biz_viewer_stepup]
    a = (SRC / "bizviewApi.ts").read_text(encoding="utf-8")
    assert ("  setOwner: (entityId: number, ownerUid: number) =>\n"
            "    withReauth(() => apiReq(`/api/dashboard/bizview/entity/${Number(entityId)}/owner`, "
            "{ method: \"POST\", body: { owner_uid: Number(ownerUid) } })),") in a
    # 成功后：详情整块重读（三态）+ 「CRM 负责人对应」卡重读（待确认的那几行会变）
    assert ("const ownerSetHere = useCallback(() => { setOwnerRev((n) => n + 1); const id = selRef.current; "
            "if (id != null) void openEnt(id); }, [openEnt]);") in ui
    assert "onOwnerSet={ownerSetHere}" in ui and "useEffect(() => { void load(); }, [load, rev]);" in ui


def test_调指定负责人接口的位置数_CRM负责人对应卡照旧_客户详情另有两处_没有批量_没有新接口() -> None:
    ui = _ui()
    card = ui[ui.index("function OwnerMapCard("):ui.index("function RulesCard(")]
    row = _row(ui)
    # 「CRM 负责人对应」卡：与 R4 / R5 的锁同一组数（单条确认 1 处 + 分组循环 1 处·共出现 3 次名字），本路没动
    assert card.count("bvApi.setOwner(") == 1 and card.count("bvApi.setOwner") == 3 and card.count("uiConfirm(") == 2
    # 客户详情「负责人」一行：指定或换人 1 处 + 取消指定 1 处，各配一次应用内确认
    assert row.count("bvApi.setOwner(") == 2 and row.count("bvApi.setOwner") == 2 and row.count("uiConfirm(") == 2
    # 全页合计：就这两块在调，没有第三处
    assert ui.count("bvApi.setOwner(") == 3 and ui.count("bvApi.setOwner") == 5 and ui.count("setOwnerNoAsk") == 1
    for bad in ("全部确认", "确认全部", "confirmAll", "批量指定", "全部指定"):
        assert bad not in ui, bad
    # 接口封装没有多出一条（取消指定用的也是 setOwner）；后端也没有加接口
    a = (SRC / "bizviewApi.ts").read_text(encoding="utf-8")
    assert a.count("/owner`") == 2 and "owners" not in a and "clearOwner" not in a
    assert sorted(r.path for r in api.router.routes if "owner" in getattr(r, "path", "")) == [  # type: ignore[attr-defined]
        "/api/dashboard/bizview/entity/{entity_id}/owner", "/api/dashboard/bizview/owner-map", "/api/dashboard/bizview/owner-map"]


def test_挑人的名单与CRM负责人对应卡同一个来源_读不到分三态_没指定时不编是谁() -> None:
    ui = _ui()
    row = _row(ui)
    # 来源：GET …/owner-map 的 members——那张卡读到了就顺手交过来，没读到时这一行自己读一次；不调别的成员 / 通讯录接口
    assert "try { setTeam((await bvApi.ownerMap()).members || []); setTeamFail(null); }" in ui
    assert "onDataRef.current?.(d);" in ui and "onData={onOwnerData}" in ui
    assert "if (Array.isArray(d?.members)) { setTeam(d.members); setTeamFail(null); }" in ui
    assert 'from "./api"' not in ui and "teamOverview" not in ui and "employees" not in ui
    # 三态：404 = 需要升级服务端 / 其它 = LoadFail + 重试 / 读到才显示；读取中是骨架——只有真读到了空名单才说「没有可选的成员」
    assert 'setTeamFail(e?.status === 404 ? t("需要升级服务端后才能指定负责人") : loadErrMsg(e));' in ui
    assert "<LoadFail msg={teamFail} onRetry={onLoadTeam} />" in row
    pick = row[row.index("{canManage && picking && "):]
    assert pick.index("team == null ? <QsSkelRow i={0} />") < pick.index("!members.length ? ") < pick.index("<select ")
    # 下拉项：姓名（部门）· 登录邮箱（区分重名）；现在这位标出来且不能再选
    assert "const memberText = (m: any) =>" in ui and "m?.dept" in ui and "m?.account" in ui
    assert "disabled={Number(m.user_id) === cur}" in pick and 't("现在的负责人")' in pick
    # 现在是谁、怎么来的：回包里只有「指定的账号」——指定了说是谁（名单里找不到 / 名单没读到都照实说），没指定说显示不出自动认到的是谁
    who = row[row.index("const who = "):row.index("return (")]
    for s in ('t("还没有人指定负责人。现在按自动认的算：订单上的销售、CRM 里对上的负责人、被分配询盘的同事——这里显示不出自动认到的是谁。")',
              't("已经指定了负责人，但成员名单没读到，暂时显示不出是谁")', 't("正在读取成员名单…")',
              't("指定的负责人不在可选成员名单里（可能是老板本人，或这个账号已停用）")'):
        assert s in who, s
    assert 't("老板 / 经理指定的")' in row and 't("自动认的")' in row and 't("还没有指定")' in row
    assert "const cur: number | null = e.owner_uid == null ? null : Number(e.owner_uid);" in row
    # 后端详情回包里关于负责人确实只有这一栏（以后多给了别的，这里该跟着显示）
    assert '"owner_uid": ent.get("owner_uid")' in inspect.getsource(bv._brief)


def test_新加的文字都有英文和马来语_没有重复的键() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for k in ("指定负责人", "换一位", "取消指定", "先不改", "请选一位成员", "选一位成员", "现在的负责人", "老板 / 经理指定的", "自动认的", "还没有指定",
              "只有老板和经理能指定负责人", "需要升级服务端后才能指定负责人", "已指定，TA 现在是这位客户的负责人", "已取消指定，回到自动认的口径",
              "指定「{x}」为「{y}」的负责人？指定后 TA 能看到这位客户的订单额、应收等金额；原来自动认的负责人不再算数。",
              "正在读取成员名单…", "没有可选的成员：除老板外，本公司还没有在用的账号"):
        for name, d in (("i18n_en.ts", en), ("i18n_ms.ts", ms)):
            assert d.count(f'\n  "{k}": "') == 1, (name, k)


def test_询盘改派的回包里没有客户编号_询盘页只保留文字() -> None:
    """R5 的回执说「到业务全景给这位客户指定负责人」。要做「去指定负责人」直达得知道是哪位客户——改派接口与询盘列表的回包里都没有
    业务全景的实体编号，任务单定的是不为它改后端。哪天后端带上了，这把锁会红：到时候在询盘页补直达按钮。"""
    from poc_pharma.shared import inquiry_router as ir
    src = inspect.getsource(inquiry_api.inquiry_assign)
    assert 'return {"ok": True, **({"note": note} if note else {})}' in src and "entity" not in src
    assert "entity" not in inspect.getsource(ir.view), "询盘列表的每一行里也没有实体编号"
    panel = (SRC / "InquiryPanel.tsx").read_text(encoding="utf-8")
    assert "const r: any = await fn(); if (r?.note) notify(td(String(r.note))); else if (ok) notify(t(ok));" in panel, "回执照旧只是那一句话"
    assert "entity_id" not in panel and "bvApi" not in panel


# ── 行为：界面上写的后果，后端确实如此 ─────────────────────────────────────────────────
async def _see(ent: int, user: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return await api.bizview_entity(ent, "", user=user)
    except HTTPException as exc:
        assert exc.status_code == 404
        return None


async def test_指定后原来自动认的不再算数_取消指定传0或空都回到自动认的口径(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_users(monkeypatch, USERS)
    c7 = await _customer7()
    await _claim("7", "赵敏")                         # CRM 里带系统编号对上的负责人说法 → 自动认：赵敏（账号 6）
    # 没指定：详情里 owner_uid 是空；赵敏看时 money_scope == "own"（界面：「你是这位客户的负责人（自动认的…）」）
    r = await _see(c7, ZHAO)
    assert r is not None and r["money_scope"] == "own" and r["state"]["entity"]["owner_uid"] is None
    assert r["state"]["entity"]["kind"] == "customer"
    m = await _see(c7, MGR)
    assert m is not None and m["state"]["entity"]["owner_uid"] is None and m["money_scope"] == "all"
    # 详情回包里关于负责人只有这两样（以后多给了「自动认的是谁」之类，界面该跟着显示·这里会红）
    assert set(m) == {"state", "timeline", "can_see_money", "money_scope"}
    assert [k for k in m["state"]["entity"] if "owner" in k] == ["owner_uid"]
    assert await _see(c7, LI) is None, "小李和这位客户没关系"
    # 经理指定小李（账号 5）→ 小李是负责人；原来自动认的赵敏不再算数（连这位客户也看不到了）
    assert (await api.bizview_owner(c7, api.BizviewOwnerBody(owner_uid=5), user=MGR))["ok"] is True
    r = await _see(c7, LI)
    assert r is not None and r["money_scope"] == "own" and r["state"]["entity"]["owner_uid"] == 5
    assert (await _see(c7, MGR))["state"]["entity"]["owner_uid"] == 5        # type: ignore[index]
    assert await _see(c7, ZHAO) is None and await bv.money_can_see(EID, ZHAO, c7) is False
    # 取消指定：界面发的是 0（Number(0)）——回到自动认的口径：赵敏又算、小李不算
    assert (await api.bizview_owner(c7, api.BizviewOwnerBody(owner_uid=0), user=MGR))["ok"] is True
    assert bv._store.state.entities[c7]["owner_uid"] is None
    r = await _see(c7, ZHAO)
    assert r is not None and r["money_scope"] == "own" and r["state"]["entity"]["owner_uid"] is None
    assert await _see(c7, LI) is None and await bv.money_can_see(EID, LI, c7) is False
    # 传空同样是取消（两种写法一个意思）
    await api.bizview_owner(c7, api.BizviewOwnerBody(owner_uid=5), user=MGR)
    assert bv._store.state.entities[c7]["owner_uid"] == 5
    await api.bizview_owner(c7, api.BizviewOwnerBody(owner_uid=None), user=MGR)
    assert bv._store.state.entities[c7]["owner_uid"] is None
    src = inspect.getsource(api.bizview_owner) + inspect.getsource(bv.set_owner)
    assert "if body.owner_uid:" in src and "int(owner_uid) if owner_uid else None" in src


async def test_成员名单带部门与登录邮箱_不含老板_员工拿不到(mem: Any) -> None:
    got = await api.bizview_owner_map(user=MGR)
    assert [m["user_id"] for m in got["members"]] == [2, 5, 6], "除老板外在用的成员（老板本来就看全部，不用指定）"
    assert all(set(m) >= {"user_id", "name", "dept", "account"} for m in got["members"])
    assert _route_dep("/api/dashboard/bizview/owner-map", "GET") != [], "成员名单这条读接口有角色门（老板 + 经理）——员工那一支界面不调它"
    ui = _ui()
    row = _row(ui)
    assert "const needTeam = canManage && !demo && team == null && teamFail == null && (cur != null || picking);" in row
    assert "{meta.can_manage && <OwnerMapCard demo={demo} ping={ping} rev={ownerRev} onData={onOwnerData} onOwnerSet={ownerSetThere} />}" in ui
