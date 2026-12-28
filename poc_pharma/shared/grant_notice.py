"""权限被收回时告诉人（组织架构 补·A·附言「但是要上报权限被收回的时候，提醒要开一遍新的权限」）。

两条收回路径共用这一套文案：
- 删除员工账户（org_grants.forget_user）：他开给别人的能力 / 额度 / 代批 / 临时口径收回；他交给别人的代批（他当代批人）也收回；
- 组织变动当场收回（org_grants.reconcile·调岗 / 换上级 / 离开 / 账号停用 / 导入与撤销导入 / 每小时兜底）。

谁收到（都只发给本企业此刻在职、账号没停用的人）：
1) 每个失去东西的人一条：「某某开给你的「X」已收回（他的账户已删除）；如还需要，请找上级或老板重新开。」
   他交出去的代批因代批人那边的原因收回：「你交给某某的代批（D-n）已收回（…）；如还需要，请重新指定代批人。」
   上级给他「关掉」的能力随之删掉＝他反而恢复角色默认，这种不打扰他本人，只在汇总里写明；
2) 每位老板一条汇总：谁的哪几项收回了（逐项列明）+「如还需要，请重新开一遍」；删账户时他的管理员授权收回也写进去；
3) 失去东西的人此刻的直属上级（有、不是老板、不是被删 / 离开的人）一条汇总，只列他团队里那几个人的。

渠道与 审批通知同一套：通知中心点名到人（notify_secretary to_uid）+ 他绑定所经的飞书机器人 / 企业微信私信（
approval_chain._dm·按本地账号表·**不调通讯录**）；文字过价格红线文本侧清洗（approval_chain._scrub）。绝不抛。留痕
log_decision("grant_revoke_notified")：只记原因、条数与人数，不记名字。
"""
from __future__ import annotations

from typing import Any

# 失去东西的人看到的原因（「他」= 开给他的那个人；代批交出去那种「他」= 代批人）
WHY_TARGET: dict[str, str] = {
    "deleted": "他的账户已删除",
    "disabled": "他的账户已停用",
    "left": "他已离开",
    "moved": "组织架构调整：调岗或换了上级",
}
# 汇总里的原因（{g} = 开出去的那个人）
WHY_THIRD: dict[str, str] = {
    "deleted": "{g}的账户已删除",
    "disabled": "{g}的账户已停用",
    "left": "{g}已离开",
    "moved": "组织架构调整：调岗或换了上级",
}
HINT_TARGET = "如还需要，请找上级或老板重新开"
HINT_DELEG_OUT = "如还需要，请重新指定代批人"
HINT_SUMMARY = "如还需要，请重新开一遍"
KINDS = ("capability", "quota", "delegation", "exception", "delegation_out", "restored")
_FROM = "orchestrator"


# ── 条目（纯函数）─────────────────────────────────────────────────────────────────────────
def _item(kind: str, granter: Any, target: Any, label: str, why: str) -> dict[str, Any] | None:
    try:
        return {"kind": kind, "granter": int(granter), "target": int(target), "label": label,
                "why": why if why in WHY_TARGET else "moved"}
    except (TypeError, ValueError):
        return None


def _target_of(subject: Any) -> int | None:
    kind, _, who = str(subject or "").partition(":")
    return int(who) if kind == "user" and who.isdigit() else None


def cap_item(subject: Any, group: Any, allowed: Any, granter: Any, why: str) -> dict[str, Any] | None:
    """下发的能力行被删：开着的＝收回能力；关着的＝他恢复角色默认（只进汇总）。"""
    from poc_pharma.shared import capability_policy
    t = _target_of(subject)
    if t is None:
        return None
    name = capability_policy.GROUPS.get(str(group), (str(group), "", frozenset()))[0]
    if allowed:
        return _item("capability", granter, t, f"能力「{name}」", why)
    return _item("restored", granter, t, f"「{name}」", why)


def quota_item(subject: Any, key: Any, limit: Any, granter: Any, why: str) -> dict[str, Any] | None:
    from poc_pharma.shared import quota_items
    t = _target_of(subject)
    if t is None:
        return None
    k = str(key)
    try:
        val = quota_items.fmt(k, float(limit)) if limit is not None else ""
    except (TypeError, ValueError):
        val = ""
    return _item("quota", granter, t, f"额度「{quota_items.label(k)}" + (f" ≤ {val}」" if val else "」"), why)


def delegation_items(d: dict[str, Any], why_delegator: str, why_delegate: str, *,
                     moved: bool = False) -> list[dict[str, Any]]:
    """一条代批收回：委托人那边的原因 → 代批人失去「代批权」；代批人那边的原因 → 委托人失去「交出去的代批」；
    两边都还在、只是调岗 → 两个人都说一声。"""
    a, b = d.get("delegator_uid"), d.get("delegate_uid")
    did = d.get("delegation_id")
    out: list[dict[str, Any] | None] = []
    if why_delegator or moved:
        out.append(_item("delegation", a, b, f"代批权（D-{did}）", why_delegator or "moved"))
    if why_delegate or moved:
        out.append(_item("delegation_out", b, a, f"代批（D-{did}）", why_delegate or "moved"))
    return [x for x in out if x]


def exception_item(e: dict[str, Any], why: str) -> dict[str, Any] | None:
    from poc_pharma.shared import temp_exceptions
    try:
        lab = f"临时口径（{temp_exceptions.label(e)}·{temp_exceptions.code(e)}）"
    except Exception:  # noqa: BLE001
        lab = "临时口径"
    return _item("exception", e.get("granter_uid"), e.get("grantee_uid"), lab, why)


def deletion_items(uid: int, cap_rows: list[Any], quota_rows: list[Any], deleg_rows: list[Any],
                   exc_rows: list[Any]) -> list[dict[str, Any]]:
    """删除账户时收回的那些行 → 条目（原因一律「他的账户已删除」）。"""
    u = int(uid)
    out: list[dict[str, Any] | None] = []
    for r in cap_rows:
        out.append(cap_item(r["subject"], r["group_key"], r["allowed"], u, "deleted"))
    for r in quota_rows:
        out.append(quota_item(r["subject"], r["item_key"], r["limit_value"], u, "deleted"))
    for r in deleg_rows:
        d = dict(r)
        if d.get("delegator_uid") is not None and int(d["delegator_uid"]) == u:
            out += delegation_items(d, "deleted", "")
        elif d.get("delegate_uid") is not None and int(d["delegate_uid"]) == u:
            out += delegation_items(d, "", "deleted")
    for r in exc_rows:
        e = dict(r)
        if e.get("granter_uid") is not None and int(e["granter_uid"]) == u:
            out.append(exception_item(e, "deleted"))
    return [x for x in out if x]


# ── 文案（纯函数）─────────────────────────────────────────────────────────────────────────
def _groups(items: list[dict[str, Any]], key: Any) -> list[tuple[Any, list[dict[str, Any]]]]:
    seen: dict[Any, list[dict[str, Any]]] = {}
    for it in items:
        seen.setdefault(key(it), []).append(it)
    return list(seen.items())


def _labels(items: list[dict[str, Any]]) -> str:
    return "、".join(dict.fromkeys(str(it["label"]) for it in items))


def target_text(items: list[dict[str, Any]], nm: Any) -> str:
    """给失去东西的那个人：按（开给他的人, 原因）一行。restored 不进（他是恢复，不是失去）。"""
    lines = []
    for (g, why, kind), its in _groups([x for x in items if x["kind"] != "restored"],
                                       lambda x: (x["granter"], x["why"], x["kind"] == "delegation_out")):
        if kind:
            lines.append(f"你交给{nm(g)}的{_labels(its)}已收回（{WHY_TARGET[why]}）；{HINT_DELEG_OUT}。")
        else:
            lines.append(f"{nm(g)}开给你的{_labels(its)}已收回（{WHY_TARGET[why]}）；{HINT_TARGET}。")
    return "\n".join(lines)


def summary_text(items: list[dict[str, Any]], nm: Any, *, cause: str, subject: str = "",
                 admin_revoked: bool = False) -> str:
    """给老板 / 上级的汇总。cause=deleted：「某某的账户已删除，他开给 A、B 的以下权限 / 额度 / 代批已收回：…」；
    其余（组织变动）：「组织架构有变动，以下开出去的权限 / 额度 / 代批已收回：…」。逐项列明，结尾提醒重新开一遍。"""
    normal = [x for x in items if x["kind"] not in ("delegation_out", "restored")]
    lines: list[str] = []
    if cause == "deleted":
        who = subject or "这位员工"
        targets = list(dict.fromkeys(nm(x["target"]) for x in normal))
        head = (f"{who}的账户已删除，他开给 {'、'.join(targets)} 的以下权限 / 额度 / 代批已收回：" if targets
                else f"{who}的账户已删除，以下相关设置已收回：")
        for t, its in _groups(normal, lambda x: x["target"]):
            lines.append(f"· {nm(t)}：{_labels(its)}")
        for t, its in _groups([x for x in items if x["kind"] == "delegation_out"], lambda x: x["target"]):
            lines.append(f"· {nm(t)}交给他的{_labels(its)}也已收回")
        for t, its in _groups([x for x in items if x["kind"] == "restored"], lambda x: x["target"]):
            lines.append(f"· 他给 {nm(t)} 关掉的{_labels(its)}已恢复为角色默认")
        if admin_revoked:
            lines.append("· 他的管理员授权也已收回")
    else:
        head = "组织架构有变动，以下开出去的权限 / 额度 / 代批已收回："
        for (g, t, why), its in _groups(normal, lambda x: (x["granter"], x["target"], x["why"])):
            lines.append(f"· {nm(g)}开给 {nm(t)}：{_labels(its)}（{WHY_THIRD[why].format(g=nm(g))}）")
        for (g, t, why), its in _groups([x for x in items if x["kind"] == "delegation_out"],
                                        lambda x: (x["granter"], x["target"], x["why"])):
            lines.append(f"· {nm(t)}交给 {nm(g)} 的{_labels(its)}（{WHY_THIRD[why].format(g=nm(g))}）")
        for (g, t, why), its in _groups([x for x in items if x["kind"] == "restored"],
                                        lambda x: (x["granter"], x["target"], x["why"])):
            lines.append(f"· {nm(g)}给 {nm(t)} 关掉的{_labels(its)}已恢复为角色默认（{WHY_THIRD[why].format(g=nm(g))}）")
    return "\n".join([head, *lines, f"{HINT_SUMMARY}。"])


# ── 发送 ─────────────────────────────────────────────────────────────────────────────────
def _alive(snap: dict[str, Any], uid: int) -> bool:
    """本企业此刻在职、账号没停用（被删的人账号已停用＝不算）。"""
    from poc_pharma.shared import org_grants
    u = int(uid)
    if u not in snap["user_names"] or u in snap["disabled_uids"] or org_grants.account_disabled(u):
        return False
    pid = snap["uid_pid"].get(u)
    return not (pid is not None and (snap["people"].get(pid) or {}).get("status") == "left")


def _superior(snap: dict[str, Any], uid: int) -> int | None:
    """此刻的直属上级（跳过离开 / 占位 / 停用的人·与审批链同一口径）。"""
    from poc_pharma.shared import org
    pid = snap["uid_pid"].get(int(uid))
    if pid is None:
        return None
    chain = org.effective_chain(snap, pid)
    if not chain:
        return None
    u = snap["people"][chain[0]].get("user_id")
    return int(u) if u is not None else None


async def _push(eid: int, uid: int, text: str) -> bool:
    """通知中心点名到人 + 绑定机器人私信（与 审批通知同一套出口）。返回是否至少送到一处。"""
    from poc_pharma.shared import approval_chain as ac
    text = await ac._scrub(text)
    ok = await ac._notify_uid({"enterprise_id": eid}, int(uid), text)
    try:
        ok = await ac._dm(int(uid), eid, text) or ok
    except Exception:  # noqa: BLE001
        pass
    return bool(ok)


async def send(eid: int | None, items: list[dict[str, Any]], *, cause: str, snap: dict[str, Any] | None = None,
               subject_uid: int | None = None, subject_name: str = "", admin_revoked: bool = False) -> dict[str, int]:
    """把一批收回的条目告诉三类人（见模块说明）。没有要说的（条目都空 / 失去东西的人都已不在）→ 一条都不发。绝不抛。"""
    stat = {"targets": 0, "superiors": 0, "bosses": 0, "items": 0}
    if eid is None or (not items and not admin_revoked):
        return stat
    try:
        from poc_pharma.shared import org_grants
        snap = snap if snap is not None else await org_grants._fresh_snap(int(eid))
        if snap is None:
            return stat
        items = [x for x in items if x and x.get("kind") in KINDS and _alive(snap, x["target"])]
        if not items and not admin_revoked:
            return stat
        stat["items"] = len(items)

        def nm(u: Any) -> str:
            if u is None:
                return "老板"
            if subject_uid is not None and int(u) == int(subject_uid) and subject_name:
                return subject_name
            return str(snap["user_names"].get(int(u)) or org_grants.name_of(int(u)))

        for t, its in _groups(items, lambda x: x["target"]):
            text = target_text(its, nm)
            if text and await _push(int(eid), int(t), text):
                stat["targets"] += 1
        bosses = sorted(int(b) for b in snap["boss_uids"] if _alive(snap, int(b)))
        summary = summary_text(items, nm, cause=cause, subject=nm(subject_uid) if subject_uid is not None else "",
                               admin_revoked=admin_revoked)
        for b in bosses:
            if await _push(int(eid), b, summary):
                stat["bosses"] += 1
        per_sup: dict[int, list[dict[str, Any]]] = {}
        for it in items:
            sup = _superior(snap, it["target"])
            if sup is None or sup in bosses or sup == it["target"] or (subject_uid is not None and sup == int(subject_uid)) \
                    or not _alive(snap, sup):
                continue
            per_sup.setdefault(sup, []).append(it)
        for sup, its in per_sup.items():
            text = summary_text(its, nm, cause=cause, subject=nm(subject_uid) if subject_uid is not None else "")
            if await _push(int(eid), sup, text):
                stat["superiors"] += 1
        org_grants._log("grant_revoke_notified", eid, reason=cause, user_id=subject_uid, items=stat["items"],
                        targets=stat["targets"], superiors=stat["superiors"], bosses=stat["bosses"])
    except Exception as exc:  # noqa: BLE001
        print(f"[grant-notice] 收回通知失败(忽略): {type(exc).__name__}")
    return stat
