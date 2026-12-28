"""CRM 有确认的回写（讨论定稿：「销售最讨厌录数据，AI 可以替他录」）。

AI 聊完客户后起草「跟进记录 / 下一步任务 / 商机阶段与金额变更」→ 对话里弹确认卡（**只给发起人**·执行走
sys_actions_api 的确认接口：只认发起人、只执行一次、10 分钟过期；改商机那一种另要「再验身份」）→ 人点确认才写进 CRM。
AI 自己永远写不进去：同事工具只能起草，写的那一步只在确认接口里。

几道闸（都在起草时判，执行时再核一遍）：
- **额度**：改商机金额 → `quota_policy.check("deal_amount")` 按发起人的单笔成交额度判；超了不出卡、建审批单
  （`approval_gate.submit` 带 measure·逐级审批照常），批准后自动续办那一轮核销放行一次再出卡；没设额度 = 不适用（原样出卡）。
- **价格红线**：目标商机 / 起草文字里有受管制品（宽名单 `compute_guard.restricted_names()`·读不到一律从严）→
  商机金额**不写出去**（只改阶段 / 日期；只剩金额可改就整张不出）；跟进 / 任务文字里的价格与数字抹成占位。
- **外来内容**：起草文字过注入防护（命中即中和）；本对话读过外部内容（污染标记）→ 卡片第一行提醒核对。
- 对方不支持的动作（纷享销客 / 销售易只读、Dynamics 不改阶段）→ 直说不支持，不出卡。
- **负责人**：改商机（阶段 / 预计成交日 / 金额）与查 CRM 同一口径——老板 / 经理不限；员工只能改**自己负责客户**的商机（
  `bizview_owners.crm_deal_owner_ok`·起草时判、确认执行时再核一遍），不是他的 → 不出卡、也不透露这条商机现在的任何数；
  是他的但这会儿看不了金额（企业把「员工看自己负责客户的金额」关了）→ 卡上旧金额写「（不显示）」。
"""
from __future__ import annotations

import time
from typing import Any

from poc_pharma.shared import crm_adapters as ca
from poc_pharma.shared import crm_model as cm
from poc_pharma.shared import crm_store as store

SPEC_PLAIN = "crm_write"          # 写跟进 / 建任务：发起人点确认
SPEC_DEAL = "crm_write_deal"      # 改商机：发起人点确认 + 再验身份（碰钱）
QUOTA_ITEM = "deal_amount"
PREVIEW = 300

MSG = {
    "off": "老板已关闭 CRM 连接，这类操作暂时做不了。",
    "none": "公司还没有连接任何 CRM（系统状态 → CRM 里连接）。",
    "which": "公司连了不止一个 CRM，要写进哪一个？（{names}）",
    "not_connected": "{name} 还没有连接。",
    "reconnect": "{name} 的授权已失效，需要老板在「系统状态 → CRM」里重新连接后才能写。",
    "readonly": "{name} 目前只支持读取，不能写回跟进记录或改商机。",
    "no_stage": "{name} 的商机阶段由业务流程控制，不能在对话里改阶段；金额和预计成交日可以改。",
    "no_target": "要写到 CRM 里的哪条记录上？请给客户名、联系人名或商机名。",
    "not_found": "{name} 里没找到「{q}」（{kind}）。数据可能还没同步过来，或者名字不一样——请换个说法，或先用「查 CRM」看看。",
    "many": "{name} 里叫「{q}」的{kind}不止一条，是哪一个？{cands}",
    "need_deal": "改商机只能对商机下手，请给商机名。",
    "bad_stage": "「{stage}」不是 {name} 里的商机阶段。可选：{opts}",
    "bad_date": "日期看不懂：「{v}」，请写成 2026-11-30 这样。",
    "nothing": "这张单子里没有要改的内容。",
    "rx_only": "这个商机涉及受管制品类，金额不写进 CRM；除了金额没有别的要改，所以这次不改。",
    "card_ok": "已在对话里弹出确认卡「{title}」，对方点「确认」才会写进 {name}；请告诉对方去点确认，别说已经写好。",
    "not_owner": "这条商机不是你负责的客户的，不能在这里改；请找这位客户的负责人、经理或老板来改。",
}
AMOUNT_HIDDEN = "（不显示）"


async def _deal_access(user: dict[str, Any], p: str, deal: dict[str, Any]) -> tuple[bool, bool]:
    """改这条商机：→ (能不能改, 能不能看到它现在的金额)。老板 / 经理 = 都能；员工 = 只有自己负责客户的商机能改，
    金额按 D2 的口径（负责人 + 企业开关开着）才看得到。判不出 → 都不能（从严）。"""
    if str(user.get("role") or "") in ("boss", "manager"):
        return True, True
    try:
        from poc_pharma.shared import bizview_owners as bo
        eid = int(user["enterprise_id"])
        co_id = str((deal.get("refs") or {}).get("company") or "")
        company = await store.get(eid, p, "company", co_id) if co_id else None
        if not await bo.crm_deal_owner_ok(eid, user, p, deal, company):
            return False, False
        # 看金额先过企业开关「员工看自己负责客户的金额」——原来业务全景里没记这位客户（或业务全景关着）时走「CRM 自己的负责人是
        # 不是他」那一支，不看开关：查 CRM 时藏着的旧金额在确认卡上照样显示。开关读不出 → 当关。（bizview_owners 那一头看金额时
        # 也先过开关；这里再挡一道——两处任何一处被改掉，另一处还在。）
        see = bool(await bo.crm_deal_money_ok(eid, user, p, deal, company))
        if see:
            from poc_pharma.shared import bizview as bv
            on = getattr(bv, "staff_money_on", None)        # 业务全景替身（单测）没有这个函数 → 以 bizview_owners 那一头为准
            see = bool(on(eid)) if on is not None else see
        return True, see
    except Exception:  # noqa: BLE001
        return False, False


def _fmt(key: str, **kw: Any) -> str:
    return MSG[key].format(**kw)


def _name(p: str) -> str:
    return cm.PROVIDERS.get(p, {}).get("name", p)


async def _pick_provider(eid: int, want: str) -> tuple[str, dict[str, Any] | None, str]:
    conns = await store.load_all_public(eid)
    if want:
        if want not in cm.PROVIDERS:
            return "", None, _fmt("none")
        rec = conns.get(want)
        return (want, rec, "") if rec else ("", None, _fmt("not_connected", name=_name(want)))
    if not conns:
        return "", None, _fmt("none")
    if len(conns) > 1:
        return "", None, _fmt("which", names="、".join(_name(p) for p in conns))
    p = next(iter(conns))
    return p, conns[p], ""


async def _resolve(eid: int, p: str, kind: str, q: str) -> tuple[dict[str, Any] | None, str]:
    q = cm.clip(q, 80)
    if not q:
        return None, _fmt("no_target")
    rows = await store.search(eid, q, kind=kind, provider=p, limit=6)
    exact = [r for r in rows if r.get("external_id") == q or str(r.get("name") or "").strip() == q.strip()]
    pick = exact if len(exact) == 1 else rows
    if not pick:
        return None, _fmt("not_found", name=_name(p), q=q, kind=cm.KIND_CN.get(kind, kind))
    if len(pick) > 1:
        cands = "；".join(f"{r.get('name') or r.get('external_id')}" for r in pick[:5])
        return None, _fmt("many", name=_name(p), q=q, kind=cm.KIND_CN.get(kind, kind), cands=cands)
    return pick[0], ""


def _refs_of(rec: dict[str, Any]) -> dict[str, str]:
    refs = {k: v for k, v in (rec.get("refs") or {}).items() if k in ("company", "contact", "deal") and v}
    refs[rec["kind"]] = rec["external_id"]
    return refs


async def _stage_value(eid: int, p: str, label: str) -> tuple[str, list[str]]:
    """HubSpot / Pipedrive：阶段名 → 阶段编号（同步时存的映射）。其余家阶段就是名字 → 原样。→ (值, 可选名)。"""
    if p not in ("hubspot", "pipedrive"):
        return label, []
    import json

    from poc_pharma.channels import base
    try:
        raw = await (await base.redis()).get(f"crm:stages:{int(eid)}:{p}")
        sm = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001
        sm = {}
    lab = label.strip().lower()
    for sid, name in sm.items():
        if str(name).strip().lower() == lab or str(sid).lower() == lab:
            return str(sid), []
    return "", sorted({str(v) for v in sm.values()})[:20]


async def _quota(user: dict[str, Any], chat_id: str, amount: str, task: str) -> dict[str, Any] | None:
    """改商机金额的额度闸。None = 放行（没设 / 额度内 / 刚批过这一单）；否则 = 回给 AI 的话（不出卡）。"""
    try:
        from poc_pharma.shared import quota_items as qi
        from poc_pharma.shared import quota_policy as qp
        await qp.maybe_refresh()
        q = qp.check(QUOTA_ITEM, amount, uid=int(user["user_id"]), role=str(user.get("role") or ""),
                     eid=int(user["enterprise_id"]), chat_id=chat_id)
        if q["status"] != qp.OVER:
            return None
        from poc_pharma.shared import approval_gate
        ok = await approval_gate.consume_approved(chat_id, task)
        if ok and (not ok.get("grace") or await approval_gate.grace_matches(chat_id, task)):
            return None
        head = (f"这次改成 {qi.fmt(QUOTA_ITEM, q['value'])}，超出你的单笔成交额度（{qi.fmt(QUOTA_ITEM, q['limit'])}），"
                "须经审批后才能写进 CRM")
        try:
            from poc_pharma.shared import quota_gate
            quota_gate.reset_route_note()
            ticket = await approval_gate.submit(chat_id, "client", task, "CRM 商机金额超出单笔成交额度，须经审批",
                                                requester_uid=int(user["user_id"]), measure=q["measure"])
            tail = quota_gate.route_tail()
        except approval_gate.NoEnterpriseError:
            return {"status": "needs_approval", "reply": f"{head}。{approval_gate.NO_ENTERPRISE_HINT}"}
        return {"status": "needs_approval", "ticket": ticket,
                "reply": f"{head}；已提交审批单 #{ticket}，{tail}我会自动继续办，不用再发一遍。"}
    except Exception as exc:  # noqa: BLE001 - 额度闸是附加门：出意外 = 原来的行为（照常出卡·卡上仍要人点确认）
        print(f"[crm] 额度闸异常(按不适用): {type(exc).__name__}")
        return None


async def draft(user: dict[str, Any], chat_id: str, req: dict[str, Any]) -> dict[str, Any]:
    """同事起草一次回写 → 出确认卡（或说清为什么不出）。返回给同事转述的 dict（人话在 error / 已弹确认卡 / reply）。"""
    from poc_pharma.shared import crm_sync
    if not crm_sync.enabled():
        return {"error": MSG["off"]}
    eid = int(user["enterprise_id"])
    action = str(req.get("action") or "")
    if action not in cm.WRITE_ACTIONS:
        return {"error": "不认识要做什么（写跟进 / 建任务 / 改商机）。"}
    p, rec, why = await _pick_provider(eid, str(req.get("provider") or ""))
    if not p or rec is None:
        return {"error": why}
    name = _name(p)
    if rec.get("status") == "error":
        return {"error": _fmt("reconnect", name=name)}
    ad = ca.get(p)
    if action not in ad.writes:
        return {"error": _fmt("readonly", name=name)}
    kind = "deal" if action == "update_deal" else str(req.get("target_kind") or "")
    if kind not in ("company", "contact", "deal"):
        return {"error": _fmt("need_deal") if action == "update_deal" else _fmt("no_target")}
    target, why = await _resolve(eid, p, kind, str(req.get("target") or ""))
    if target is None:
        return {"error": why}
    refs = _refs_of(target)

    from poc_pharma.shared import compute_guard, injection_guard
    names = await compute_guard.restricted_names()
    subject, body = cm.clip(req.get("subject"), 200), cm.clip(req.get("body"), cm.TEXT_MAX)
    neutralized = False
    if subject or body:
        try:
            v = await injection_guard.inspect(f"{subject}\n{body}", source="external:crm_draft",
                                              enterprise_id=eid, chat_id=chat_id)
            if v.blocked():
                subject, body, neutralized = injection_guard.neutralize(subject), injection_guard.neutralize(body), True
        except Exception:  # noqa: BLE001 - 防线 4 非承重
            pass
    ctx = [str(target.get("name") or "")]
    rx = bool(target.get("rx_hit")) or compute_guard.rx_hit([subject, body, *ctx], names)
    payload: dict[str, Any] = {"refs": refs}
    lines = [f"写到：{name} 的{cm.KIND_CN[kind]}「{target.get('name') or target['external_id']}」"]
    task_word = ""
    if action == "log_activity":
        t = str(req.get("activity_type") or "note")
        t = t if t in cm.ACTIVITY_TYPES else "note"
        if rx:
            (subject, body), _hit = compute_guard.guard_texts([subject, body], names, context=ctx)
        if not (subject or body):
            return {"error": "跟进记录要有内容。"}
        payload.update(type=t, subject=subject or cm.ACTIVITY_CN[t], body=body, at=time.time())
        lines += [f"类型：{cm.ACTIVITY_CN[t]}", f"主题：{payload['subject']}"]
        if body:
            lines.append(f"内容：{body[:PREVIEW]}{'…' if len(body) > PREVIEW else ''}")
    elif action == "create_task":
        due_raw = str(req.get("due_date") or "")
        due = cm.date_str(due_raw) if due_raw else ""
        if due_raw and not due:
            return {"error": _fmt("bad_date", v=due_raw)}
        if rx:
            (subject, body), _hit = compute_guard.guard_texts([subject, body], names, context=ctx)
        if not subject:
            return {"error": "任务要有一句标题（下一步要做什么）。"}
        payload.update(subject=subject, body=body, due=due)
        lines += [f"任务：{subject}"] + ([f"截止：{due}"] if due else []) + \
                 ([f"说明：{body[:PREVIEW]}{'…' if len(body) > PREVIEW else ''}"] if body else [])
    else:
        can_edit, see_amount = await _deal_access(user, p, target)
        if not can_edit:
            _audit("crm_write_denied", provider=p, action=action, uid=user.get("user_id"), why="not_owner")
            return {"error": MSG["not_owner"]}
        data = target.get("data") or {}
        payload["deal_id"] = target["external_id"]
        stage = cm.clip(req.get("deal_stage"), 120)
        if stage:
            if not ad.deal_stage_writable:
                return {"error": _fmt("no_stage", name=name)}
            sv, opts = await _stage_value(eid, p, stage)
            if not sv:
                return {"error": _fmt("bad_stage", stage=stage, name=name, opts="、".join(opts) or "（还没同步到阶段列表）")}
            payload.update(stage=stage, stage_value=sv)
            lines.append(f"阶段：{data.get('stage') or '（空）'} → {stage}")
        cd_raw = str(req.get("close_date") or "")
        if cd_raw:
            cd = cm.date_str(cd_raw)
            if not cd:
                return {"error": _fmt("bad_date", v=cd_raw)}
            payload["close_date"] = cd
            lines.append(f"预计成交日：{data.get('close_date') or '（空）'} → {cd}")
        amt = cm.amount_str(req.get("deal_amount"))
        if amt is not None:
            if rx:
                lines.append("金额：这个商机涉及受管制品类，金额不写进 CRM")
                if len(payload) <= 2:               # 只有 refs + deal_id：除了金额没别的要改
                    return {"error": MSG["rx_only"]}
            else:
                payload["amount"] = amt
                lines.append(f"金额：{(data.get('amount') or '（空）') if see_amount else AMOUNT_HIDDEN} → {amt}")
                task_word = (f"【CRM 商机金额审批】把 {name} 商机「{target.get('name') or target['external_id']}」"
                             f"的金额改成 {amt}（超出单笔成交额度）")
        if not any(k in payload for k in ("stage", "close_date", "amount")):
            return {"error": MSG["nothing"]}
    if task_word:
        gate = await _quota(user, chat_id, str(payload["amount"]), task_word)
        if gate is not None:
            return gate
    try:
        from poc_pharma.shared import taint
        tainted = await taint.is_tainted(chat_id)
    except Exception:  # noqa: BLE001
        tainted = False
    if neutralized:
        lines.insert(0, "⚠️ 起草的文字里有像在指挥 AI 的话，已经去掉，请核对")
    elif tainted:
        lines.insert(0, "⚠️ 这条是在读过外部资料（网页 / 上传文件 / 客户消息）之后起草的，请核对是不是你本人的意思")
    wid = await store.create_write(eid, p, action, kind, target["external_id"], payload,
                                   by_uid=int(user["user_id"]), chat_id=chat_id)
    title = f"写进 {name}：{cm.ACTION_CN[action]}"
    from poc_pharma import sys_actions_api as sa
    res = await sa.propose_in_turn(user, SPEC_DEAL if action == "update_deal" else SPEC_PLAIN, {"write_id": wid},
                                   title, lines, chat_id)
    if not res.get("ok"):
        await store.finish_write(wid, "cancelled", error="card")
        return {"error": str(res.get("error") or "确认卡没弹出来。")}
    _audit("crm_write_proposed", provider=p, action=action, uid=user.get("user_id"), rx=rx, tainted=tainted)
    return {"ok": True, "已弹确认卡": _fmt("card_ok", title=title, name=name)}


def _audit(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


async def execute(user: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """确认接口调（已核过：发起人本人·只执行一次·没过期·改商机已再验身）。业务拒绝 → HTTPException 400（可改正后再点）。"""
    from fastapi import HTTPException

    from poc_pharma.shared import compute_guard, crm_sync
    try:
        wid = int(params.get("write_id") or 0)
    except (TypeError, ValueError):
        wid = 0
    w = await store.get_write(wid) if wid else None
    if not w or int(w.get("enterprise_id") or -1) != int(user.get("enterprise_id") or -2) \
            or int(w.get("by_uid") or -1) != int(user.get("user_id") or -2):
        raise HTTPException(status_code=403, detail="只有起草这条的人能确认。")
    if w.get("status") != "proposed":
        raise HTTPException(status_code=409, detail="这条已经处理过了。")
    if not crm_sync.enabled():
        raise HTTPException(status_code=400, detail=MSG["off"])
    p, action, payload = str(w["provider"]), str(w["action"]), dict(w.get("payload") or {})
    name = _name(p)
    if action == "update_deal":                    # 执行前再核一遍负责人（起草之后改派了 / 这张卡是旧版本起草的）
        deal = await store.get(int(w["enterprise_id"]), p, "deal", str(payload.get("deal_id") or ""))
        if not (await _deal_access(user, p, deal or {"external_id": str(payload.get("deal_id") or "")}))[0]:
            await store.finish_write(wid, "rejected", error="not_owner")
            raise HTTPException(status_code=403, detail=MSG["not_owner"])
    if payload.get("amount") is not None:          # 执行前按此刻的受管制名单再核一次（名单读不到 = 从严·金额不写）
        tgt = await store.get(int(w["enterprise_id"]), p, "deal", str(payload.get("deal_id") or ""))
        names = await compute_guard.restricted_names()
        if (tgt and tgt.get("rx_hit")) or compute_guard.rx_hit([str((tgt or {}).get("name") or "")], names):
            payload.pop("amount", None)
            if not any(k in payload for k in ("stage", "close_date")):
                await store.finish_write(wid, "rejected", error="rx")
                raise HTTPException(status_code=400, detail=MSG["rx_only"])
    if not await store.claim_write(wid):
        raise HTTPException(status_code=409, detail="这条已经处理过了。")
    try:
        c = await crm_sync.conn_for(int(w["enterprise_id"]), p)
        ext = await ca.get(p).write(c, action, payload)
    except crm_sync.ConnError as e:
        if e.kind == "reconnect":
            await store.finish_write(wid, "failed", error="reconnect")
            raise HTTPException(status_code=400, detail=_fmt("reconnect", name=name)) from None
        await store.finish_write(wid, "proposed", error=e.kind)       # 中央 / 网络一时不通：可以再点一次
        raise HTTPException(status_code=502, detail=f"这次没连上 {name}，没有写进去，稍后再点一次确认。") from None
    except ca.CrmError as e:
        if e.kind in ("network", "server", "rate"):
            await store.finish_write(wid, "proposed", error=e.kind)
            raise HTTPException(status_code=502, detail=f"{name} 这会儿没响应（或太忙），没有写进去，稍后再点一次确认。") from None
        await store.finish_write(wid, "failed", error=f"{e.kind}:{e.code}")
        if e.kind == "auth":
            raise HTTPException(status_code=400, detail=_fmt("reconnect", name=name)) from None
        if e.kind == "unsupported":
            raise HTTPException(status_code=400, detail=_fmt("no_stage", name=name)) from None
        raise HTTPException(status_code=400, detail=f"{name} 拒绝了这次写入（{e.code or e.status}），没有写进去。") from None
    await store.finish_write(wid, "done", result_ext_id=ext)
    _audit("crm_write_done", provider=p, action=action, uid=user.get("user_id"))
    await _remember(int(w["enterprise_id"]), p, action, payload, ext, int(user["user_id"]))
    return {"ok": True, "provider": name, "action": cm.ACTION_CN[action], "id": ext}


async def _remember(eid: int, p: str, action: str, payload: dict[str, Any], ext: str, uid: int) -> None:
    """写成之后：本机同步表里先放一条（不用等下一轮同步）+ 业务全景记一条「Lucia 写的·人确认过」。全程不抛。"""
    try:
        refs = payload.get("refs") or {}
        rec: dict[str, Any] | None = None
        if action == "log_activity" and ext:
            rec = cm.activity(ext, str(payload.get("type") or "note"), payload.get("subject"), body=payload.get("body"),
                              at=payload.get("at"), company_id=refs.get("company"), contact_id=refs.get("contact"),
                              deal_id=refs.get("deal"))
        elif action == "create_task" and ext:
            rec = cm.task(ext, payload.get("subject"), body=payload.get("body"), due=payload.get("due"),
                          company_id=refs.get("company"), contact_id=refs.get("contact"), deal_id=refs.get("deal"))
        if rec:
            row = await store.prepare(rec, eid)
            await store.upsert_records(eid, p, [{**row, "rx_hit": False, "tainted": False}])
        from poc_pharma.shared import crm_sync
        bv = crm_sync._bizview()
        if bv is None or not bv.enabled(eid):
            return
        key = {"crm": f"{p}:{refs.get('deal') or refs.get('company') or ''}"}
        kind = "customer"
        if action == "update_deal":
            for fld in ("stage", "close_date", "amount"):
                # 字段名与同步用同一个函数取（cm.deal_field）——回写留的这一笔和同步来的落在同一条上；商机的真实编号放进凭证
                # （字段名里的那一段不一定是编号本身·不要从字段名倒推）
                name = cm.deal_field(payload.get("deal_id"), fld)
                if name and payload.get(fld) not in (None, ""):
                    await bv.record_assertion(eid, source="lucia", source_ref=f"{p}:write:{ext}", entity_kind=kind,
                                              entity_key={"crm": f"{p}:{refs.get('company') or ''}"},
                                              field=name, value=payload[fld],
                                              evidence={"system": _name(p), "confirmed_by_uid": uid, "kind": "deal",
                                                        "id": str(payload.get("deal_id") or "")[:128]}, by_uid=uid)
        elif refs.get("company"):
            await bv.record_assertion(eid, source="lucia", source_ref=f"{p}:write:{ext}", entity_kind=kind,
                                      entity_key={"crm": f"{p}:{refs['company']}"}, field="last_activity",
                                      value={"type": payload.get("type") or "task", "subject": payload.get("subject"),
                                             "at": payload.get("at") or time.time()},
                                      evidence={"system": _name(p), "confirmed_by_uid": uid}, by_uid=uid)
        del key
    except Exception:  # noqa: BLE001
        pass


__all__ = ["MSG", "SPEC_DEAL", "SPEC_PLAIN", "draft", "execute"]
