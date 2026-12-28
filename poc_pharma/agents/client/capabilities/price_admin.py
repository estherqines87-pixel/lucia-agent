"""能力：改价通道——Iris 四个工具。

老板直接办；其他任何人（经理/员工/认不出角色）→ 落审批单，老板批准后系统自动续办
（approval_gate.resume_after_approval 原句重发 → consume_approved 核销 → 放行窗 → 本工具放行）。
定时任务/系统调用（没有发起人）一律不能改价。

价格红线：受管制/敏感品类**不走对话改价**（改价句子会进审批通知=价格外露）——直接拒绝，
让技术人员在后台处理。本文件回执里出现价格的只会是非管制品。
留痕：changed_by=发起人（白名单登记名 > 身份键），每次改动 log_decision。
"""
from __future__ import annotations

import os
import re
from datetime import date
from typing import Any

from poc_pharma.db import price_admin as pa
from poc_pharma.db.db_client import fetch_customer_by_id, fetch_product_by_id

_RX_REFUSE = "受管制/敏感品类的价格不走对话修改（避免价格出现在审批与通知里），请由技术人员在后台处理。"
_NO_ACTOR = "改价只能由老板或经理在对话里发起；定时任务/系统调用不能改价。"
_KINDS = ("normal", "promo")
_CANCEL_KINDS = ("promo", "normal", "agreement")


_ID_RE = re.compile(r"^[A-Za-z]\d+$")


async def _resolve_product(ref: str) -> tuple[dict[str, Any] | None, str]:
    """产品引用：编号精确 → 名字唯一命中 → 多候选反问（怎么说都行，不认死句式）。"""
    nm = (ref or "").strip()
    if not nm:
        return None, "请告诉我是哪个产品（名字或编号都行）"
    if _ID_RE.match(nm):
        p = await fetch_product_by_id(nm.upper())
        return (p, "") if p else (None, f"没找到编号 {nm} 的产品，请核对")
    from poc_pharma.db.db_client import fetch_products_by_name
    cands = await fetch_products_by_name(nm, limit=6)
    exact = [c for c in cands if str(c.get("product_name") or "").strip() == nm]
    if len(exact) == 1:
        return exact[0], ""
    if len(cands) == 1:
        return cands[0], ""
    if not cands:
        return None, f"没找到叫「{nm}」的产品，请核对名字或给编号"
    names = "、".join(f"{c.get('product_name')}（{c.get('product_id')}）" for c in cands[:6])
    return None, f"「{nm}」匹配到多个产品：{names}——是哪一个？"


async def _resolve_customer(ref: str) -> tuple[dict[str, Any] | None, str]:
    """客户引用：编号精确 → 名字唯一命中 → 歧义/查无给人话原因（复用 resolve_customer_ref）。"""
    nm = (ref or "").strip()
    if not nm:
        return None, "请告诉我是哪位客户（名字或编号都行）"
    if _ID_RE.match(nm):
        c = await fetch_customer_by_id(nm.upper())
        return (c, "") if c else (None, f"没找到编号 {nm} 的客户，请核对")
    from poc_pharma.db.db_client import resolve_customer_ref
    c, why = await resolve_customer_ref(nm)
    return (c, "") if c else (None, why or f"没找到客户「{nm}」")


def _parse_date(s: Any, field: str) -> tuple[date | None, str | None]:
    if s in (None, ""):
        return None, None
    try:
        return date.fromisoformat(str(s).strip()[:10]), None
    except ValueError:
        return None, f"{field} 要写成 2026-10-20 这种格式"


def _actor() -> tuple[str, str, str]:
    """(身份键, 角色, 留痕名)。身份键为空=系统调用。"""
    from poc_pharma.shared import rbac
    subj = rbac.subject_key()
    if not subj:
        return "", "", ""
    role = rbac.role_of(subj)
    name = rbac.name_of(subj) or subj
    return subj, role, name[:120]


async def _grace_open(chat_id: str, task: str) -> bool:
    """老板批准后 consume_approved 开的 10 分钟放行窗（同会话）——只对**刚批的那句话**开。原来只看窗在不在，同会话任何人任何另
    一件改价都直接入库。Redis/DB 不可用=没窗。"""
    try:
        from poc_pharma.shared.approval_gate import grace_matches
        return await grace_matches(chat_id, task)
    except Exception:  # noqa: BLE001
        return False


async def _pre_approved(task: str, cover: dict[str, Any] | None = None) -> bool:
    """这句话老板已经批过（续办那轮）→ 跳过「复述确认」护栏（原来续办重发原句又撞上护栏，批了也办不成）。cover：本轮老板本人
    批过的原话单里写着这次的品号与每一格价格（见 _covered）——老板已经看着这些数批了，同样不再复述确认。"""
    if _covered(cover):
        return True
    try:
        from poc_pharma.shared.approval_gate import has_approved
        from poc_pharma.shared.kb_tool import current_chat_id
        return await has_approved(current_chat_id.get() or "", task)
    except Exception:  # noqa: BLE001
        return False


# ── 老板本人批过的原话单──────────────────────────────────────────────────────
# 用户原话带「特批 / 返点」时，派工前已按原话建过单；老板本人批了、续办派到这里，这次改价的关键字段（品号或品名、每一格价格
# 紧跟在它的叫法后面、写了的日期）都在原话里 → 当已批（不再另起一张）。只认老板本人终审的（approval_gate.decided_by_boss）；
# 上级 / 代批人批的、原话里对不上一处的 → 照旧走下面的审批闸（只老板批 / 额度 / 复核出厂价一概照旧）。
_TIER_WORDS: dict[str, tuple[str, ...]] = {"factory_price": ("出厂",), "wholesale_price": ("批发",),
                                           "retail_price": ("零售",), "vip_price": ("会员", "vip")}
_PROMO_WORDS = ("活动", "促销", "特价", "限时", "临时")
_ALL_TIER_WORDS = tuple(w for ws in _TIER_WORDS.values() for w in ws) + ("协议",)


def _covered(cover: dict[str, Any] | None) -> int:
    """本轮老板本人批过的原话单覆盖这次改价 → 那张单的单号；否则 0。判不了 = 0（照常走审批）。"""
    if not cover:
        return 0
    try:
        from poc_pharma.shared.approval_gate import original_covers
        return int(original_covers(**cover))
    except Exception:  # noqa: BLE001
        return 0


def _product_alts(product: dict[str, Any], ref: Any) -> list[Any]:
    return [str(product.get("product_id") or ""), str(product.get("product_name") or ""), str(ref or "")]


def _price_cover(product: dict[str, Any], ref: Any, tiers: dict[str, Any], *, promo: bool,
                 start: date | None, end: date | None, to_time: Any) -> dict[str, Any] | None:
    """set_product_price 的覆盖条件：品号 / 品名 + 每一格价格跟在它的叫法后面 + 写了的日期；活动价原话要说「活动 / 促销…」，
    正常价原话里出现这些字就不算（原话说的是临时价）。带具体结束时刻的不认（一律走审批）。"""
    if to_time:
        return None
    pairs = [(_TIER_WORDS[k], float(v)) for k, v in tiers.items() if v is not None and k in _TIER_WORDS]
    if not pairs:
        return None
    need: list[list[Any]] = [_product_alts(product, ref)]
    need += [[d] for d in (start, end) if d is not None]
    if promo:
        need.append(list(_PROMO_WORDS))
    return {"need": need, "pairs": pairs, "forbid": () if promo else _PROMO_WORDS, "labels": _ALL_TIER_WORDS}


def _hide_factory() -> bool:
    """出厂价（底价）数字只给老板/经理（#3 口径·与 Aria 的 _hide_factory_price 同）；系统调用不裁。"""
    subj, role, _ = _actor()
    return bool(subj) and role not in ("boss", "manager")


def _f(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


# ── 额度（组织架构）：改价类工具算出「这次让价 / 改价多大」，老板给了额度且在额度内 → 直办 ──
# 只在本企业设过额度时才算（quota_gate.price_quota 先看·没设 = 一句库都不多读）。算不出可比的数一律 None（不接额度、走
# 原来的审批）：没有正常价可比 / **改完低于出厂价**（价格红线·永远只老板）/ 改出厂价本身（动红线）。
def _measure_normal(product_id: str, tiers: dict[str, float | None], *, promo: bool = False) -> Any:
    """set_product_price：正常价 → 改正常价幅度（涨跌取绝对值·各格取最大）；活动价 → 让价幅度（比正常价便宜多少）。"""
    async def _m() -> dict[str, Any] | None:
        if tiers.get("factory_price") is not None:
            return None
        base = await pa.current_normal_price(product_id) or {}
        fac = _f(base.get("factory_price"))
        top: float | None = None
        for k in ("wholesale_price", "retail_price", "vip_price"):
            v, old = _f(tiers.get(k)), _f(base.get(k))
            if v is None:
                continue
            if fac is not None and v < fac:
                return None
            if old is None or old <= 0:
                return None
            pct = max(0.0, (old - v) / old * 100) if promo else abs(v - old) / old * 100
            top = pct if top is None else max(top, pct)
        if top is None:
            return None
        if promo:
            return {"item": "discount_pct", "value": round(top, 4)}
        return {"item": "price_change_pct", "value": round(top, 4)}
    return _m


def _agreement_measure(product_id: str, price: Any) -> Any:
    """协议价 / 续签：比当前正常价的批发价便宜多少（%）；协议价低于出厂价 = 红线 → None。"""
    async def _m() -> dict[str, Any] | None:
        p = _f(price)
        base = await pa.current_normal_price(product_id) or {}
        old, fac = _f(base.get("wholesale_price")), _f(base.get("factory_price"))
        if p is None or old is None or old <= 0 or (fac is not None and p < fac):
            return None
        return {"item": "discount_pct", "value": round(max(0.0, (old - p) / old * 100), 4)}
    return _m


def _quota_label(item: str) -> str:
    return {"discount_pct": "让价", "price_change_pct": "改价幅度"}.get(item, "改价")


def _via_api(chat_id: str) -> bool:
    """这一轮是不是经开放接口 / 员工自己的 AI 工具接入进来的（会话号 dash:{企业}:{账号}:sys:api{钥匙}x{会话}·open_api_keys.chat_id_for）。"""
    try:
        from poc_pharma.shared import open_api_keys
        return open_api_keys.key_of_chat(chat_id) is not None
    except Exception:  # noqa: BLE001 - 判不了：按字面认（宁可多走一次审批）
        return ":sys:api" in str(chat_id or "")


_API_REPLY = ("经开放接口 / AI 工具接入发起的改价不会直接生效：已提交审批单 #{t}，请老板到 Lucia 网页版或桌面端里批准"
              "（批准时要再验身份）；批准后我会自动继续办，不用再发一遍。")


async def _gate(task: str, measure: Any = None, cover: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """放行 → None；否则返回要直接回给用户的 dict（拒绝 / 已建审批单）。measure（组织架构）：这次让价 / 改价多大（dict 或无参
    async 函数）。非老板且老板给了对应额度、在额度内 → 直办；超了 → 建单往上送（单子带 measure）；没设额度 / 算不出 →
    与原来一字不差。cover：本轮老板本人批过的原话单覆盖这次改价（_covered）→ 放行，不另起第二张单；不传 / 对不上 = 与
    原来一字不差。"""
    from poc_pharma.shared.kb_tool import current_chat_id
    chat_id = current_chat_id.get() or ""
    stale = False      # 放行的那张单是上级 / 代批人按额度批的，按此刻的价格重算已不成立（见 _still_ok）
    if await _grace_open(chat_id, task):
        tid = await _grace_tid(chat_id)
        if await _still_ok(tid, measure):
            return None   # 刚批过这句话·系统原句重发自动续办（审批本身就是授权）
        stale = True
        await _close_grace(chat_id, tid)      # 关掉这把窗：老板后来批的新单才核销得到（不然窗一直指着作废的那张）
    try:   # 批过「这句话」→ 工具自己核销放行一次（Iris 入口只在风控拦截时才核销·改价句不触发风控）
        from poc_pharma.shared.approval_gate import consume_approved
        _ok = await consume_approved(chat_id, task)
        if _ok and (not _ok.get("grace") or await _grace_open(chat_id, task)):
            tid2 = int(_ok.get("ticket_id") or 0)
            if await _still_ok(tid2, measure):
                return None
            stale = True
            await _close_grace(chat_id, tid2)
    except Exception:  # noqa: BLE001
        pass
    subj, role, _ = _actor()
    if not subj:
        return {"status": "refused", "reply": _NO_ACTOR}
    try:   # #37 群聊里不让改价误触发（main 收群消息时打的标记·没标记=不拦）
        from poc_pharma.feishu.colleague import chat_kind
        if await chat_kind(chat_id) == "group":
            return {"status": "refused", "reply": _GROUP_REFUSE}
    except Exception:  # noqa: BLE001
        pass
    # 经开放接口 / AI 工具接入进来的会话**不享受直办**（老板直办、额度内直办都不）——那一头凭的是一把长期钥匙、话是外部系统
    # （或被注入的第三方 AI 工具）发来的，不能代替界面上的「再验身份」。一律落审批单，老板在 Lucia 里批（批准那一步要再验身）
    # 之后照原来的续办链放行（上面 _grace_open / consume_approved 两处）。
    via_api = _via_api(chat_id)
    if role == "boss":
        if not via_api:
            return None
    if not stale:
        _otid = _covered(cover)
        if _otid:   # 老板本人刚批过的原话单里写着这次改价：已批，不另起第二张（只老板批 / 出厂价红线由老板这次批准覆盖）
            _log("approval_covered_by_original", ticket=_otid, by=_actor()[2][:40])
            return None
    if stale:
        return await _boss_only_again(chat_id, task)
    q: dict[str, Any] | None = None
    if measure is not None:
        try:
            from poc_pharma.shared import quota_gate
            q = await quota_gate.price_quota(measure)
        except Exception:  # noqa: BLE001 - 额度判不了 = 原来的审批（不放松）
            q = None
        if q is not None and q.get("status") == "pass" and not via_api:
            _log("price_quota_direct", item=q.get("item"), value=q.get("value"), limit=q.get("limit"),
                 source=q.get("source"), by=_actor()[2][:40])
            return None   # 老板给了这一项的额度、这次在额度内：直办（与老板直办同一段写库代码）
    over = bool(q is not None and q.get("status") == "needs_approval")
    if os.getenv("APPROVAL_GATE", "1") == "0":        # 单测/显式关闭审批门 → 不建单也不放行
        return {"status": "refused", "reply": "改价须经老板审批，当前审批门已关闭，请老板本人来改。"}
    if not chat_id:   # 没有来源会话的单批了也续办不了、没人可回执（同 attach_approval_ticket 口径·不建单）
        return {"status": "refused", "reply": "改价须经老板审批，但这次请求认不出来源会话，没法提交审批单；"
                                              "请在对话里重新发起，或让老板本人来改。"}
    from poc_pharma.shared import approval_gate as _ag
    from poc_pharma.shared import quota_gate as _qg
    try:
        # 建单时一并记下发起人网页身份（submit 从本次请求取）：批准后续办按本人身份走权限与底价裁剪：带上 measure；没设额度时不
        # 带——调用与原来一字不差
        _qg.reset_route_note()
        if q is None:
            ticket = await _ag.submit(chat_id, "client", task, "改价须经老板审批")
        else:
            ticket = await _ag.submit(chat_id, "client", task,
                                      f"{_quota_label(str(q.get('item')))}超出额度，须经审批" if over else "改价须经老板审批",
                                      measure=q["measure"])
    except _ag.NoEnterpriseError:
        return {"status": "refused", "reply": f"改价须经老板审批。{_ag.NO_ENTERPRISE_HINT}"}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "reply": f"审批单没建起来（{type(exc).__name__}），请稍后再试或让老板本人来改。"}
    if via_api:
        _log("price_api_needs_approval", ticket=ticket, role=role, by=_actor()[2][:40])
        return {"status": "pending_approval", "ticket": ticket, "reply": _API_REPLY.format(t=ticket)}
    if over and q is not None:
        return {"status": "pending_approval", "ticket": ticket,
                "quota": {"item": q.get("item"), "value": q.get("value"), "limit": q.get("limit")},
                "reply": _qg.over_reply(q, ticket, what=_quota_label(str(q.get("item"))))}
    if _qg.chained():   # 按上级逐级走的单：审批人不一定是老板（只老板批的单回话一字不变）
        return {"status": "pending_approval", "ticket": ticket,
                "reply": f"改价须经审批，已提交审批单 #{ticket}；审批通过后我会自动继续办，不用再发一遍。"}
    return {"status": "pending_approval", "ticket": ticket,
            "reply": f"改价须经老板审批，已提交审批单 #{ticket}；老板批准后我会自动继续办，不用再发一遍。"}


async def _grace_tid(chat_id: str) -> int:
    try:
        from poc_pharma.shared.approval_gate import _grace_ticket
        return int(await _grace_ticket(chat_id))
    except Exception:  # noqa: BLE001
        return 0


async def _close_grace(chat_id: str, ticket: int) -> None:
    try:
        from poc_pharma.shared.approval_gate import close_grace
        await close_grace(chat_id, int(ticket))
    except Exception:  # noqa: BLE001
        pass


async def _still_ok(ticket: int, measure: Any) -> bool:
    """放行的这张单能不能照办（改价单批准 / 续办时不复核出厂价）。

    上级 / 代批人是按「这次让价 / 改价多大」在自己的额度里批的——建单时算得出幅度，说明那时没低于出厂价、没动出厂价。
    但建单到续办之间出厂价 / 正常价可能变了：同一句话此刻可能已低于出厂价（价格红线·只认老板本人）。
    所以这种单（带额度数字、由非老板批的）续办时按此刻的价格再算一遍：算不出 → False（作废放行，调用方改建只老板能批的单）。
    老板批的 / 不带额度数字的单 → True（与原来一样直接办）。"""
    try:
        from poc_pharma.shared import approval_gate, quota_items
        if not await approval_gate.needs_price_recheck(int(ticket or 0)):
            return True
        m = await measure() if callable(measure) else measure
        return isinstance(m, dict) and m.get("value") is not None and str(m.get("item") or "") in quota_items.WIRED
    except Exception:  # noqa: BLE001 - 算不了 = 不照办（宁严：改建只老板能批的单）
        return False


_RECHECK_REASON = "改价条件有变，须经老板本人审批"


async def _boss_only_again(chat_id: str, task: str) -> dict[str, Any]:
    """作废放行后改建一张**只老板能批**的单（带 boss_only：链路算法第一行就回只老板批，代批人 / 临时破例碰不到）。
    回给发起人的话不出现出厂价，也不说低于还是高于（员工看不到底价）。"""
    from poc_pharma.shared import approval_gate as _ag
    from poc_pharma.shared.org_policy import BOSS_ONLY_MEASURE
    if os.getenv("APPROVAL_GATE", "1") == "0" or not chat_id:
        return {"status": "refused", "reply": "审批通过后价格条件有变，这次改价须老板本人审批，请老板本人来改。"}
    try:
        ticket = await _ag.submit(chat_id, "client", task, _RECHECK_REASON, measure=dict(BOSS_ONLY_MEASURE))
    except _ag.NoEnterpriseError:
        return {"status": "refused", "reply": f"改价须经老板审批。{_ag.NO_ENTERPRISE_HINT}"}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "reply": f"审批单没建起来（{type(exc).__name__}），请稍后再试或让老板本人来改。"}
    _log("price_recheck_boss_only", ticket=int(ticket), by=_actor()[2][:40])
    return {"status": "pending_approval", "ticket": ticket, "recheck": True,
            "reply": (f"审批通过之后价格条件有变（出厂价或正常价调整过），这次改价已不在审批人能批的范围里，按规定须由老板本人审批；"
                      f"已重新提交审批单 #{ticket}，老板批准后我会自动继续办，不用再发一遍。")}


async def _rx_blocked(product: dict[str, Any]) -> bool:
    from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
    await refresh_extra()
    return str(product.get("category", "")) in sensitive_categories()


def _log(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


def _money(v: Any) -> str:
    from poc_pharma.shared.money import fmt
    return fmt(v)


async def _emit(kind: str, product_id: str, product_name: str, summary: str, *,
                rx: bool = False) -> None:
    """改价之后的连带动作（#5 通知销售 / #36 语义缓存失效 / #22 台账镜像）——都在 price_events 里，
    绝不影响主路径。"""
    try:
        from poc_pharma.shared import tenant
        from poc_pharma.shared.kb_tool import current_chat_id
        from poc_pharma.shared.price_events import on_price_changed
        eid = await tenant.current_eid(chat_id=current_chat_id.get() or None)
        await on_price_changed(kind, product_id, product_name, summary, rx=rx, eid=eid)
    except Exception:  # noqa: BLE001
        pass


_RESUMED_BY = "老板批准·自动续办"
_GROUP_REFUSE = "群里不改价——怕一句随口的话被当成指令。请私聊我或在应用端说一声。"
_CONFIRM_HINT = ("请再确认一遍：回「确认」我就生效；不对就告诉我正确的数。"
                 "（给 AI 的指令：用户确认后必须**再次调用本工具并带 confirm=true**，价格才会真的改；"
                 "没有工具回执 status=ok 绝不能说「已生效/已改好」。）")


async def set_product_price(
    product_id: str,
    kind: str = "normal",
    factory_price: float | None = None,
    wholesale_price: float | None = None,
    retail_price: float | None = None,
    vip_price: float | None = None,
    effective_from: str | None = None,
    effective_to: str | None = None,
    note: str = "",
    confirm: bool = False,
    effective_to_time: str | None = None,
) -> dict[str, Any]:
    """录正常价（kind=normal·长期·只说一格其余沿用）或活动价（kind=promo·必须有结束日·留空格沿用正常价）。

    confirm=False 时先过「防胖手指」护栏（#2 #10）：差 30%/低于出厂/层级倒挂 → 回 needs_confirm，
    老板也要复述确认；用户说「确认」后再带 confirm=True 调一次。
    """
    kind = (kind or "normal").strip().lower()
    if kind not in _KINDS:
        return {"status": "error", "reply": "kind 只能是 normal（正常价）或 promo（活动价）"}
    ref = product_id   # 解析前的说法（原话里写的可能就是它）
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    if await _rx_blocked(product):
        return {"status": "refused", "reply": _RX_REFUSE}
    start, err = _parse_date(effective_from, "开始日")
    if err:
        return {"status": "error", "reply": err}
    end, err = _parse_date(effective_to, "结束日")
    if err:
        return {"status": "error", "reply": err}
    if kind == "promo" and end is None:
        return {"status": "error", "reply": "活动价必须给结束日（到期自动回落正常价，不用人盯）"}
    if kind == "normal" and end is not None:
        return {"status": "error", "reply": "正常价不带结束日；要做有起止的价请用 kind=promo"}
    given = {"出厂价": factory_price, "批发价": wholesale_price, "零售价": retail_price, "会员价": vip_price}
    parts = [f"{k} {_money(v)}" for k, v in given.items() if v is not None]
    if not parts:
        return {"status": "error", "reply": "至少要给一格价格"}
    to_time = None
    if effective_to_time:
        try:
            from datetime import time as _time
            hh, mm = str(effective_to_time).strip()[:5].split(":")
            to_time = _time(int(hh), int(mm))
        except (ValueError, AttributeError):
            return {"status": "error", "reply": "结束时间要写成 20:00 这种格式"}
    when = (f"从 {start or pa._today()} 起"
            + (f"到 {end}{(' ' + str(effective_to_time)) if to_time else ''} 止" if end else "长期有效"))
    task = (f"【改价】把产品 {product_id}（{product['product_name']}）的"
            f"{'活动价' if kind == 'promo' else '正常价'}设为 {'、'.join(parts)}，{when}"
            + (f"（备注：{note}）" if note else ""))
    tiers = {"factory_price": factory_price, "wholesale_price": wholesale_price, "retail_price": retail_price,
             "vip_price": vip_price}
    cover = _price_cover(product, ref, tiers, promo=(kind == "promo"), start=start, end=end, to_time=to_time)
    if not confirm and not await _pre_approved(task, cover):
        warns = await pa.change_warnings(product_id, {
            "factory_price": factory_price, "wholesale_price": wholesale_price,
            "retail_price": retail_price, "vip_price": vip_price}, hide_factory=_hide_factory())
        if warns:
            return {"status": "needs_confirm", "warnings": warns,
                    "reply": "这次改价有几处要留神：" + "；".join(warns) + "。" + _CONFIRM_HINT}
    gate = await _gate(task, _measure_normal(product_id, {
        "factory_price": factory_price, "wholesale_price": wholesale_price, "retail_price": retail_price,
        "vip_price": vip_price}, promo=(kind == "promo")), cover)
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    r = await pa.add_price(product_id, factory=factory_price, wholesale=wholesale_price,
                           retail=retail_price, vip=vip_price, effective_from=start,
                           effective_to=end, changed_by=who, note=note, effective_to_time=to_time)
    if not r.get("ok"):
        return {"status": "error", "reply": r.get("error", "没录上")}
    _log("price_changed", product=product_id, kind=kind, by=who[:40])
    await _emit(kind, product_id, product["product_name"], task[4:])
    return {"status": "ok", "reply": f"已生效：{task[4:]}；记录人 {who}。旧价格不删，留痕可查。",
            "price_id": r["row"].get("price_id")}


async def set_agreement_price(
    customer_id: str,
    product_id: str,
    agreed_price: float,
    valid_from: str | None = None,
    valid_until: str | None = None,
    note: str = "",
    confirm: bool = False,
) -> dict[str, Any]:
    """给某客户某产品定/临时改协议价：插一条更窄区间，旧协议不动，到期自动回旧协议。

    客户不是 VIP/协议客户时取价不会用协议价（#0 漏洞）→ 同一动作里顺手把客户标成 VIP，并在回执说明。
    """
    pref, cref = product_id, customer_id   # 解析前的说法（原话里写的可能就是它）
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    customer, _why = await _resolve_customer(customer_id)
    if not customer:
        return {"status": "error", "reply": _why}
    customer_id = str(customer.get("customer_id") or customer_id)
    if await _rx_blocked(product):
        return {"status": "refused", "reply": _RX_REFUSE}
    start, err = _parse_date(valid_from, "开始日")
    if err:
        return {"status": "error", "reply": err}
    end, err = _parse_date(valid_until, "结束日")
    if err:
        return {"status": "error", "reply": err}
    when = f"从 {start or pa._today()} 起" + (f"到 {end} 止" if end else "长期有效")
    make_vip = not bool(customer.get("is_vip"))
    task = (f"【改协议价】把客户 {customer_id}（{customer['customer_name']}）的产品 {product_id}"
            f"（{product['product_name']}）协议价设为 {_money(agreed_price)}，{when}"
            + ("，并把该客户设为协议客户（VIP）" if make_vip else "")
            + (f"（备注：{note}）" if note else ""))
    # 老板本人批过的原话单覆盖条件：客户 + 产品 + 协议价跟在「协议」后面 + 写了的日期；要顺手标 VIP 的不认
    # （标 VIP 会让这位客户别的产品也改按会员价——原话里没说，照旧走审批，审批单上写明这一句）
    cover = None if make_vip else {
        "need": [[str(customer_id), str(customer.get("customer_name") or ""), str(cref or "")],
                 _product_alts(product, pref)] + [[d] for d in (start, end) if d is not None],
        "pairs": [(("协议",), float(agreed_price))], "labels": _ALL_TIER_WORDS}
    if not confirm and not await _pre_approved(task, cover):
        warns = await pa.agreement_warnings(product_id, float(agreed_price), hide_factory=_hide_factory())
        if warns:
            return {"status": "needs_confirm", "warnings": warns,
                    "reply": "这个协议价有几处要留神：" + "；".join(warns) + "。" + _CONFIRM_HINT}
    gate = await _gate(task, _agreement_measure(product_id, agreed_price), cover)
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    r = await pa.add_agreement(customer_id, product_id, float(agreed_price), valid_from=start,
                               valid_until=end, changed_by=who, note=note)
    if not r.get("ok"):
        return {"status": "error", "reply": r.get("error", "没录上")}
    vip_note = ""
    if make_vip:
        try:
            await pa.mark_vip(customer_id, changed_by=who)
            vip_note = "该客户原来不是协议客户，已同时标为 VIP（否则协议价不会被采用）。"
        except Exception:  # noqa: BLE001
            vip_note = "注意：该客户不是协议客户且标 VIP 失败，协议价暂不会被采用，请让客户管家把客户设为 VIP。"
    _log("agreement_changed", customer=customer_id, product=product_id, by=who[:40])
    await _emit("agreement", product_id, product["product_name"], task[6:])
    tail = "到期后自动回到原协议。" if end else ""
    return {"status": "ok", "reply": f"已生效：{task[6:]}；记录人 {who}。原协议不动，{tail}{vip_note}",
            "agreement_id": r["row"].get("agreement_id"), "vip_marked": make_vip}


async def cancel_price(product_id: str, kind: str = "promo",
                       customer_id: str | None = None) -> dict[str, Any]:
    """取消：promo=活动提前结束（回正常价）；normal=撤回当前正常价（回上一条）；agreement=取消某客户协议价。"""
    kind = (kind or "promo").strip().lower()
    if kind not in _CANCEL_KINDS:
        return {"status": "error", "reply": "kind 只能是 promo / normal / agreement"}
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    if await _rx_blocked(product):
        return {"status": "refused", "reply": _RX_REFUSE}
    if kind == "agreement" and not customer_id:
        return {"status": "error", "reply": "取消协议价要给 customer_id"}
    label = {"promo": "活动价（提前结束）", "normal": "当前正常价（撤回）", "agreement": "协议价"}[kind]
    task = (f"【取消价格】取消产品 {product_id}（{product['product_name']}）的{label}"
            + (f"，客户 {customer_id}" if kind == "agreement" else ""))
    gate = await _gate(task)
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    if kind == "promo":
        n = await pa.end_promos(product_id, changed_by=who)
        _log("price_cancelled", product=product_id, kind=kind, n=n, by=who[:40])
        if n == 0:
            return {"status": "ok", "reply": "这个产品现在没有进行中或待开始的活动价，不用取消。"}
        await _emit("cancel", product_id, product["product_name"], f"活动价提前结束（{n} 条），即刻起按正常价")
        return {"status": "ok", "reply": f"已处理 {n} 条活动价：进行中的即刻起结束、未开始的已取消，现在起按正常价。"}
    if kind == "normal":
        r = await pa.void_current_normal(product_id, changed_by=who)
        if not r.get("ok"):
            return {"status": "error", "reply": r.get("error", "没撤回")}
        _log("price_cancelled", product=product_id, kind=kind, by=who[:40])
        now = r.get("now")
        tail = (f"现在按上一条：批发价 {_money(now['wholesale_price'])}。" if now
                else "撤回后这个产品**没有任何可报价格**，AI 会如实说没价、不会报旧价。")
        await _emit("cancel", product_id, product["product_name"], f"撤回当前正常价；{tail}")
        return {"status": "ok", "reply": f"已撤回当前正常价（记录保留、标作废）。{tail}"}
    n = await pa.end_agreements(str(customer_id), product_id, changed_by=who)
    _log("agreement_cancelled", customer=customer_id, product=product_id, n=n, by=who[:40])
    if n == 0:
        return {"status": "ok", "reply": "这个客户这个产品现在没有生效中或待开始的协议价。"}
    return {"status": "ok", "reply": f"已处理 {n} 条协议价：进行中的即刻起结束、未开始的已取消，现在起按会员价/正常价。"}


async def set_product_status(product_id: str, status: str = "off_shelf",
                             until: str | None = None) -> dict[str, Any]:
    """上架 / 临时下架（可给恢复日·到期自动回在售）/ 停售。下架不删记录：AI 不报价、单据跳过并注一行、历史照查。"""
    status = (status or "").strip().lower()
    if status not in pa.PRODUCT_STATUSES:
        return {"status": "error", "reply": "status 只能是 on_sale（在售）/ off_shelf（临时下架）/ discontinued（停售）"}
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    d, err = _parse_date(until, "恢复日")
    if err:
        return {"status": "error", "reply": err}
    label = {"on_sale": "恢复在售", "off_shelf": "临时下架", "discontinued": "停售"}[status]
    task = (f"【上下架】把产品 {product_id}（{product['product_name']}）{label}"
            + (f"，{d} 起自动恢复" if (status == "off_shelf" and d) else ""))
    gate = await _gate(task)
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    r = await pa.set_product_status(product_id, status, until=d, changed_by=who)
    if not r.get("ok"):
        return {"status": "error", "reply": r.get("error", "没改成")}
    _log("product_status_changed", product=product_id, status=status, by=who[:40])
    await _emit("status", product_id, product["product_name"], f"{label}" + (f"，{d} 起自动恢复" if (status == "off_shelf" and d) else ""))
    return {"status": "ok", "reply": f"已{label}：{product['product_name']}；记录人 {who}。历史单据照常可查。"}


async def price_history(product_id: str, limit: int = 10) -> dict[str, Any]:
    """这个品的价格记录（谁改的、何时、改成多少、作废/活动都在·#26）。只读；受管制品类只给条数。"""
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    rows = await pa.price_history(product_id, limit=limit)
    if await _rx_blocked(product):
        return {"status": "ok", "rx": True, "count": len(rows),
                "reply": f"{product['product_name']} 属受管制品类：共 {len(rows)} 条价格记录，价格不显示。"}
    out = []
    for r in rows:
        kind = "作废" if r.get("voided_at") else ("活动价" if r.get("effective_to") else "正常价")
        out.append({
            "kind": kind, "effective_from": str(r.get("effective_from") or ""),
            "effective_to": str(r.get("effective_to") or ""),
            "wholesale": _money(r.get("wholesale_price")), "retail": _money(r.get("retail_price")),
            "vip": _money(r.get("vip_price")), "changed_by": r.get("changed_by") or "",
            "note": r.get("note") or "", "recorded_at": str(r.get("created_at") or "")[:16],
        })
    return {"status": "ok", "product": product["product_name"], "items": out,
            "reply": f"{product['product_name']} 最近 {len(out)} 条价格记录已列出（作废/活动都在，出厂价按角色显示）。"}


# ══ 价格补充 组（高级定价）：只追加·不动上面任何一行 ═══════════════
# C1 阶梯价 / C2 按折扣录活动 / C3 品类级活动 / C4 协议起订量 / C6 计价单位
# 规矩同上：老板直办、其他人走 _gate 审批、系统调用拒绝；受管制品类一律拒绝（价不进审批通知）。
_PROMO_TIERS = ("wholesale", "retail", "vip")
_TIER_LABEL = {"wholesale": "批发价", "retail": "零售价", "vip": "会员价", "factory": "出厂价"}
_CN_DIGITS = "零一二三四五六七八九"


def _zhe(discount_pct: float) -> str:
    """优惠百分比 → 折名：10→九折、25→七五折、15→八五折、12.5→8.75折。"""
    pay = round(100 - float(discount_pct), 2)
    if pay == int(pay) and 0 < int(pay) < 100:
        n = int(pay)
        if n % 10 == 0:
            return f"{_CN_DIGITS[n // 10]}折"
        return f"{_CN_DIGITS[n // 10]}{_CN_DIGITS[n % 10]}折"
    return f"{pay / 10:g}折"


def _pct(discount_pct: Any) -> tuple[float | None, str | None]:
    try:
        p = float(discount_pct)
    except (TypeError, ValueError):
        return None, "discount_pct 要是数字：10=九折（便宜 10%），25=七五折"
    if not 0 < p < 100:
        return None, "discount_pct 要在 0~100 之间：10=九折（便宜 10%），25=七五折"
    return p, None


def _off(v: Any, pct: float) -> float | None:
    """按优惠百分比换算；原格为空 → 空（活动行留空=沿用正常价那一格）。"""
    return None if v is None else round(float(v) * (1 - pct / 100), 2)


async def _rx_name_blocked(product: dict[str, Any]) -> bool:
    """品类内个别受管制品种（企业把品名也加进了敏感名单）——C3 逐品跳过用。调用前已 refresh。"""
    from poc_pharma.shared.rx_categories import sensitive_categories
    return str(product.get("product_name", "")) in sensitive_categories()


def _norm_cat(s: str) -> str:
    return (s or "").strip().lower().replace(" ", "").replace("类", "")


async def _resolve_category(ref: str) -> tuple[str | None, str]:
    """品类引用认口语（怎么说都行）：精确 → 不分大小写/空白/「类」字 → 包含（「保健」→「保健品」）→ 多候选反问；都对不上把现
    有品类列出来。"""
    nm = (ref or "").strip()
    if not nm:
        return None, "请告诉我是哪个品类（如 OTC/中药/保健品）"
    cats = await pa.list_categories()
    if not cats:
        return None, "产品表里还没有任何品类"
    if nm in cats:
        return nm, ""
    key = _norm_cat(nm)
    same = [c for c in cats if _norm_cat(c) == key]
    if len(same) == 1:
        return same[0], ""
    sub = [c for c in cats if key and (key in _norm_cat(c) or _norm_cat(c) in key)]
    if len(sub) == 1:
        return sub[0], ""
    if len(sub) > 1:
        return None, f"「{nm}」匹配到多个品类：{'、'.join(sub[:8])}——是哪一个？"
    return None, f"没找到叫「{nm}」的品类；现有品类：{'、'.join(cats[:12])}"


def _parse_tiers(tiers: Any) -> tuple[list[dict[str, Any]], str | None]:
    if not isinstance(tiers, list) or not tiers:
        return [], "tiers 要给至少一档，如 [{min_qty: 100, price: 28}, {min_qty: 500, price: 26}]"
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for t in tiers:
        if not isinstance(t, dict):
            return [], "每一档要写成 {min_qty, price}"
        try:
            mq = int(t.get("min_qty"))
            price = float(t.get("price"))
        except (TypeError, ValueError):
            return [], "每一档的 min_qty 要是整数、price 要是数字"
        if mq <= 0:
            return [], "min_qty 必须大于 0"
        if price < 0:
            return [], "阶梯价不能是负数"
        if mq in seen:
            return [], f"起订档位 {mq} 重复了"
        seen.add(mq)
        out.append({"min_qty": mq, "price": round(price, 2)})
    out.sort(key=lambda x: x["min_qty"])
    return out, None


async def set_price_tiers(product_id: str, price_kind: str = "wholesale",
                          tiers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """一次设整套阶梯价（旧档作废不删）：满 N 件起按 X 价。协议价客户不看阶梯；受管制品类拒绝。"""
    kind = (price_kind or "wholesale").strip().lower()
    if kind not in pa.TIER_KINDS:
        return {"status": "error", "reply": "price_kind 只能是 wholesale（批发）或 retail（零售）"}
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    if await _rx_blocked(product) or await _rx_name_blocked(product):
        return {"status": "refused", "reply": _RX_REFUSE}
    parsed, err = _parse_tiers(tiers)
    if err:
        return {"status": "error", "reply": err}
    desc = "、".join(f"满 {t['min_qty']} 享 {_money(t['price'])}" for t in parsed)
    task = (f"【阶梯价】把产品 {product_id}（{product['product_name']}）的{_TIER_LABEL[kind]}阶梯价"
            f"设为 {desc}（旧档作废）")

    async def _tier_measure() -> dict[str, Any] | None:   # 最低一档比正常价便宜多少（低于出厂价 = 红线 → 不接额度）
        base = await pa.current_normal_price(product_id) or {}
        old, fac = _f(base.get(f"{kind}_price")), _f(base.get("factory_price"))
        low = min(t["price"] for t in parsed)
        if old is None or old <= 0 or (fac is not None and low < fac):
            return None
        return {"item": "discount_pct", "value": round(max(0.0, (old - low) / old * 100), 4)}
    gate = await _gate(task, _tier_measure)
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    voided = await pa.clear_price_tiers(product_id, kind, changed_by=who)
    for t in parsed:
        r = await pa.set_price_tier(product_id, t["min_qty"], t["price"], price_kind=kind,
                                    changed_by=who)
        if not r.get("ok"):
            return {"status": "error", "reply": r.get("error", "没录上")}
    _log("price_tiers_set", product=product_id, kind=kind, n=len(parsed), by=who[:40])
    await _emit("normal", product_id, product["product_name"], f"{_TIER_LABEL[kind]}阶梯价：{desc}")
    tail = f"（原 {voided} 档已作废）" if voided else ""
    return {"status": "ok", "tiers": parsed, "voided": voided,
            "reply": f"已生效：{task[5:]}{tail}；记录人 {who}。报价单/合同按数量自动套档，"
                     "有协议价的客户照协议不看阶梯。"}


async def set_promo_by_discount(
    product_id: str,
    discount_pct: float,
    effective_to: str | None = None,
    effective_from: str | None = None,
    tiers: list[str] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """按折扣录活动价：以当前正常价为基数换算（10=九折），必须给结束日；受管制品类拒绝。"""
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    if await _rx_blocked(product) or await _rx_name_blocked(product):
        return {"status": "refused", "reply": _RX_REFUSE}
    pct, err = _pct(discount_pct)
    if err:
        return {"status": "error", "reply": err}
    start, err = _parse_date(effective_from, "开始日")
    if err:
        return {"status": "error", "reply": err}
    end, err = _parse_date(effective_to, "结束日")
    if err:
        return {"status": "error", "reply": err}
    if end is None:
        return {"status": "error", "reply": "活动价必须给结束日（到期自动回落正常价，不用人盯）"}
    chosen = [str(t).strip().lower() for t in (tiers or ["wholesale", "retail"])]
    bad = [t for t in chosen if t not in _PROMO_TIERS]
    if bad:
        return {"status": "error", "reply": "tiers 只能是 wholesale / retail / vip"}
    base = await pa.current_normal_price(product_id)
    if not base:
        return {"status": "error", "reply": "这个产品还没有正常价，没法按折扣换算；请先录正常价"}
    new: dict[str, float | None] = {}
    parts: list[str] = []
    for t in chosen:
        old = base.get(f"{t}_price")
        v = _off(old, pct)
        if v is None:
            continue
        new[t] = v
        parts.append(f"{_TIER_LABEL[t]} {_money(v)}（原 {_money(old)}）")
    if not new:
        return {"status": "error", "reply": "所选价格格在正常价里是空的，没法换算"}
    zhe = _zhe(pct)
    when = f"从 {start or pa._today()} 起到 {end} 止"
    task = (f"【活动价】把产品 {product_id}（{product['product_name']}）按{zhe}做活动："
            f"{'、'.join(parts)}，{when}" + (f"（备注：{note}）" if note else ""))
    # 让价幅度 = 折扣本身；换算后任何一格低于出厂价 = 红线 → 不接额度（走原来的审批）
    _fac = _f(base.get("factory_price"))
    _below = _fac is not None and any(v is not None and v < _fac for v in new.values())
    gate = await _gate(task, None if _below else {"item": "discount_pct", "value": pct})
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    r = await pa.add_price(product_id, wholesale=new.get("wholesale"), retail=new.get("retail"),
                           vip=new.get("vip"), effective_from=start, effective_to=end,
                           changed_by=who, note=note or f"{zhe}活动")
    if not r.get("ok"):
        return {"status": "error", "reply": r.get("error", "没录上")}
    _log("price_changed", product=product_id, kind="promo_discount", pct=pct, by=who[:40])
    await _emit("promo", product_id, product["product_name"], f"{zhe}：{'、'.join(parts)}，{when}")
    return {"status": "ok", "price_id": r["row"].get("price_id"), "discount_pct": pct, "prices": new,
            "reply": f"已生效：{zhe}={'、'.join(parts)}，{when}；记录人 {who}。到期自动回正常价。"}


async def set_category_promo(
    category: str,
    discount_pct: float | None = None,
    retail_price: float | None = None,
    effective_from: str | None = None,
    effective_to: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    """整个品类做活动：按折扣（以各品正常价换算）或零售价统一设为 X；敏感品类整类拒绝，
    品类内个别受管制品种/下架品跳过并在回执列出；同批次 note 带「品类活动#时间戳」。"""
    cat, _why = await _resolve_category(category)
    if not cat:
        return {"status": "error", "reply": _why}
    if (discount_pct is None) == (retail_price is None):
        return {"status": "error", "reply": "discount_pct（按折扣）和 retail_price（统一零售价）二选一"}
    start, err = _parse_date(effective_from, "开始日")
    if err:
        return {"status": "error", "reply": err}
    end, err = _parse_date(effective_to, "结束日")
    if err:
        return {"status": "error", "reply": err}
    if end is None:
        return {"status": "error", "reply": "品类活动必须给结束日（到期自动回落正常价）"}
    from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
    await refresh_extra()
    if cat in sensitive_categories():
        return {"status": "refused", "reply": _RX_REFUSE}
    pct: float | None = None
    if discount_pct is not None:
        pct, err = _pct(discount_pct)
        if err:
            return {"status": "error", "reply": err}
        desc = f"按{_zhe(pct)}"
    else:
        try:
            rp = float(retail_price)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return {"status": "error", "reply": "retail_price 要是数字"}
        if rp < 0:
            return {"status": "error", "reply": "零售价不能是负数"}
        desc = f"零售价统一设为 {_money(rp)}"
    products = await pa.products_in_category(cat)
    if not products:
        return {"status": "error", "reply": f"没找到品类「{cat}」的产品"}
    from poc_pharma.db.db_client import is_off_shelf
    targets: list[dict[str, Any]] = []
    skipped_rx: list[str] = []
    skipped_off: list[str] = []
    for p in products:
        name = str(p.get("product_name", ""))
        if await _rx_name_blocked(p):
            skipped_rx.append(name)
        elif is_off_shelf(p):
            skipped_off.append(name)
        else:
            targets.append(p)
    if not targets:
        return {"status": "error", "reply": f"品类「{cat}」没有可做活动的在售产品"
                + (f"（受管制品种跳过：{'、'.join(skipped_rx)}）" if skipped_rx else "")}
    when = f"从 {start or pa._today()} 起到 {end} 止"
    task = (f"【品类活动】把品类「{cat}」在售产品 {len(targets)} 个{desc}，{when}"
            + (f"（备注：{note}）" if note else ""))

    async def _cat_measure() -> dict[str, Any] | None:   # 按折扣才有可比的数；任何一品换算后低于出厂价 → 不接额度
        if pct is None:
            return None
        for p in targets:
            b = await pa.current_normal_price(str(p["product_id"])) or {}
            fac = _f(b.get("factory_price"))
            if fac is not None and any(v is not None and v < fac for v in (
                    _off(b.get("wholesale_price"), pct), _off(b.get("retail_price"), pct), _off(b.get("vip_price"), pct))):
                return None
        return {"item": "discount_pct", "value": pct}
    gate = await _gate(task, _cat_measure)
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    from poc_pharma.shared.clock import now_local
    batch = f"品类活动#{now_local().strftime('%Y%m%d%H%M%S')}"
    full_note = (f"{note}｜" if note else "") + batch
    done: list[str] = []
    failed: list[str] = []
    for p in targets:
        pid = str(p["product_id"])
        name = str(p.get("product_name", ""))
        if pct is not None:
            base = await pa.current_normal_price(pid)
            if not base:
                failed.append(f"{name}（没有正常价）")
                continue
            r = await pa.add_price(pid, wholesale=_off(base.get("wholesale_price"), pct),
                                   retail=_off(base.get("retail_price"), pct),
                                   vip=_off(base.get("vip_price"), pct),
                                   effective_from=start, effective_to=end, changed_by=who,
                                   note=full_note)
        else:
            r = await pa.add_price(pid, retail=rp, effective_from=start, effective_to=end,
                                   changed_by=who, note=full_note)
        if r.get("ok"):
            done.append(name)
            if len(done) <= 20:
                await _emit("promo", pid, name, f"品类活动（{cat}）{desc}，{when}")
        else:
            failed.append(f"{name}（{r.get('error', '没录上')}）")
    _log("category_promo_set", category=cat, n=len(done), by=who[:40])
    reply = f"已生效：品类「{cat}」{desc}，{len(done)} 个产品，{when}（批次 {batch}）；记录人 {who}。"
    if skipped_rx:
        reply += f" 受管制品种已跳过（价格由后台处理）：{'、'.join(skipped_rx)}。"
    if skipped_off:
        reply += f" 下架品已跳过：{'、'.join(skipped_off)}。"
    if failed:
        reply += f" 没录上：{'、'.join(failed)}。"
    return {"status": "ok", "batch": batch, "done": done, "skipped_rx": skipped_rx,
            "skipped_off_shelf": skipped_off, "failed": failed, "reply": reply}


async def cancel_category_promo(category: str) -> dict[str, Any]:
    """提前结束整个品类的活动价（逐品 end_promos·受管制品种跳过）。"""
    cat, _why = await _resolve_category(category)
    if not cat:
        return {"status": "error", "reply": _why}
    from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
    await refresh_extra()
    if cat in sensitive_categories():
        return {"status": "refused", "reply": _RX_REFUSE}
    products = await pa.products_in_category(cat)
    if not products:
        return {"status": "error", "reply": f"没找到品类「{cat}」的产品"}
    targets = [p for p in products if not await _rx_name_blocked(p)]
    skipped_rx = [str(p.get("product_name", "")) for p in products if p not in targets]
    task = f"【取消品类活动】提前结束品类「{cat}」{len(targets)} 个产品的活动价"
    gate = await _gate(task)
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    touched: list[str] = []
    total = 0
    for p in targets:
        n = await pa.end_promos(str(p["product_id"]), changed_by=who)
        if n:
            total += n
            touched.append(str(p.get("product_name", "")))
    _log("category_promo_cancelled", category=cat, n=total, by=who[:40])
    if total == 0:
        return {"status": "ok", "touched": [], "reply": f"品类「{cat}」现在没有进行中或待开始的活动价，不用取消。"}
    reply = (f"已处理品类「{cat}」{len(touched)} 个产品共 {total} 条活动价：进行中的即刻起结束、"
             f"未开始的已取消，现在起按正常价；记录人 {who}。")
    if skipped_rx:
        reply += f" 受管制品种未动：{'、'.join(skipped_rx)}。"
    return {"status": "ok", "touched": touched, "count": total, "reply": reply}


async def set_product_unit(product_id: str, unit: str = "") -> dict[str, Any]:
    """计价单位（盒/瓶/件…）：报价单/合同/查产品的单价后面带「/盒」；传空=清掉。老板直办、其他人走审批。"""
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    u = (unit or "").strip()
    if len(u) > 16:
        return {"status": "error", "reply": "计价单位最长 16 个字"}
    task = (f"【计价单位】把产品 {product_id}（{product['product_name']}）的计价单位"
            + (f"设为「{u}」" if u else "清掉"))
    gate = await _gate(task)
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    r = await pa.set_product_unit(product_id, u, changed_by=who)
    if not r.get("ok"):
        return {"status": "error", "reply": r.get("error", "没改成")}
    _log("product_unit_changed", product=product_id, unit=u, by=who[:40])
    tail = f"以后报价单/合同的单价会写成「单价/{u}」。" if u else "以后单价后面不再带单位。"
    return {"status": "ok", "unit": u, "reply": f"已生效：{task[6:]}；记录人 {who}。{tail}"}


async def set_agreement_min_qty(customer_id: str, product_id: str,
                                min_qty: int | None = None) -> dict[str, Any]:
    """给某客户某产品的协议价设最小起订量（0/不传=不限）：不足起订量的单子退回会员价/正常价并在单上注明。"""
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    customer, _why = await _resolve_customer(customer_id)
    if not customer:
        return {"status": "error", "reply": _why}
    customer_id = str(customer.get("customer_id") or customer_id)
    if await _rx_blocked(product) or await _rx_name_blocked(product):
        return {"status": "refused", "reply": _RX_REFUSE}
    try:
        mq = int(min_qty or 0)
    except (TypeError, ValueError):
        return {"status": "error", "reply": "min_qty 要是整数"}
    if mq < 0:
        return {"status": "error", "reply": "起订量不能是负数"}
    task = (f"【协议起订量】把客户 {customer_id}（{customer['customer_name']}）的产品 {product_id}"
            f"（{product['product_name']}）协议价起订量" + (f"设为 {mq}" if mq else "取消限制"))
    gate = await _gate(task)
    if gate is not None:
        return gate
    who = _actor()[2] or _RESUMED_BY
    r = await pa.set_agreement_min_qty(customer_id, product_id, mq or None, changed_by=who)
    if not r.get("ok"):
        return {"status": "error", "reply": r.get("error", "没设上")}
    _log("agreement_min_qty_set", customer=customer_id, product=product_id, min_qty=mq, by=who[:40])
    await _emit("agreement", product_id, product["product_name"],
                f"{customer['customer_name']} 协议价起订量 {mq or '不限'}")
    tail = f"不足 {mq} 的单子按会员价/正常价出，报价单和合同上会注明。" if mq else "协议价不再限起订量。"
    return {"status": "ok", "agreement_id": r.get("agreement_id"), "min_qty": mq or None,
            "reply": f"已生效：{task[7:]}；记录人 {who}。{tail}"}
