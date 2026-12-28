"""审批按上级逐级走· 的「算路」部分。

只做纯计算：同步、零 IO、只读组织架构的进程内缓存（shared/org）。建单写库、换审批人、通知在 shared/approval_chain。

硬规矩：
- **有数据才生效**：永不下放类（删除账户 / 对外发布 / 红线类）、企业没有组织数据、应急总闸 FF_ORG_POLICY=0、认不出发起人、
  发起人是老板、发起人往上找不到任何非老板的上级 → 一律回 None（= legacy：只老板批，与原来逐字节相同）；
- **额度（已接）**：`power()` = 这一级审批人自己的有效额度（shared/quota_policy·不带临时破例；没设 = 不覆盖），额度够
  的那一级就能终审批准，不够只能「同意并上送 / 驳回」；带红线类 / 认不出数的单谁都覆盖不了 → 一路送到老板层；
- **授权源唯一化**：谁能把单子批到 APPROVED 只看库里的审批步与角色，永不从对话文本推断「上级同意了」；
- 代批（第 6.5 节·已接）：`can_decide` 多认「当前这一级审批人的有效代批人」与「老板层 / 只老板批的单由老板的代批人」——
  代批人的审批权 = min(caps[项], 委托人此刻的 power)，没数字的单只有勾了 allow_unmeasured 才能代；代批人是发起人→ 第一
  行就挡（自己不能批自己）；没有代批数据 → 返回与原来逐字段相同（不多一个键）。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.shared import org, org_policy

# 永不下放：这两类结构化单永远只老板批（删除账户 / 对外发布的最终确认）
NEVER_AGENTS = frozenset({"account", "content_pub"})
# 红线类的量（低于出厂价 / 毛利下限 / 出厂价可见 / 受管制品类价格）——带这些 measure 的单永远只老板
REDLINE_ITEMS = frozenset({"margin_redline", "below_factory", "margin_floor", "factory_price", "rx_price", "boss_only"})
# 审批步的结果
DECISIONS = ("pending", "forwarded", "approved", "rejected", "skipped", "auto_quota", "reassigned", "timeout_up")
# 「已经过了这一级」：同意并上送 / 超时自动上送 / 额度内自动通过——重算路线时这几级不再回头找他
PASSED = frozenset({"forwarded", "timeout_up", "auto_quota"})
ROUTE_MODES = ("stepwise", "direct")


def policy_on() -> bool:
    try:
        return org.policy_on()
    except Exception:  # noqa: BLE001
        return False


def snap_for(eid: int | None) -> dict[str, Any] | None:
    """这家企业的组织架构快照；总闸关 / 认不出企业 / 读缓存出错 → None（= 当没有组织架构）。"""
    try:
        return org._snap_for(int(eid) if eid is not None else None)
    except Exception:  # noqa: BLE001
        return None


def has_org(eid: int | None) -> bool:
    snap = snap_for(eid)
    return bool(snap and (snap.get("people") or snap.get("depts")))


def any_org() -> bool:
    """进程缓存里有没有哪家企业设了组织架构（总闸关 = 没有）。给「先看一眼再决定要不要查库」用。"""
    if not policy_on():
        return False
    try:
        return any(s.get("people") or s.get("depts") for s in org._CACHE.values())
    except Exception:  # noqa: BLE001
        return False


async def refresh() -> None:
    """要读组织架构的请求路径先调一下：与 capability_policy 同一个版本号、3 秒最多看一次（不给每个请求多读一次库）。额度（
    power 要用）同一个版本号，一起看。"""
    try:
        await org.maybe_refresh()
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import quota_policy
        await quota_policy.maybe_refresh()
    except Exception:  # noqa: BLE001
        pass
    try:   # 代批 / 临时破例 / 管理员同一个版本号
        from poc_pharma.shared import org_grants
        await org_grants.maybe_refresh()
    except Exception:  # noqa: BLE001
        pass
    try:   # 审批规则积木同一个版本号
        from poc_pharma.shared import governance
        await governance.maybe_refresh()
    except Exception:  # noqa: BLE001
        pass


def never_delegate(agent: str, measure: Any) -> bool:
    """永不下放类：删除账户 / 对外发布，或带红线类的数。measure 字典 / JSON 文字（真库读回的 jsonb）都认；
    有值却认不出 → 当红线（宁严：只老板）。"""
    if str(agent or "").strip().lower() in NEVER_AGENTS:
        return True
    if measure is None:
        return False
    m = measure if isinstance(measure, dict) else org_policy.jsonb_dict(measure)
    if m is None:
        return True
    return str(m.get("item") or "") in REDLINE_ITEMS


def measure_of(row: dict[str, Any]) -> dict[str, Any] | None:
    """单子上能比的数（字典 / 真库读回的 JSON 文字都认·坏值 → None）。"""
    return org_policy.measure_of(row)


def _snap_eid(snap: dict[str, Any] | None) -> int | None:
    """这份组织快照是哪家企业的（快照本身不带企业号：按进程缓存里的同一个对象认；认不出 → None = 按请求上下文认）。"""
    if not snap:
        return None
    if snap.get("eid") is not None:
        return int(snap["eid"])
    try:
        for e, s in org._CACHE.items():
            if s is snap:
                return int(e)
    except Exception:  # noqa: BLE001
        pass
    return None


def power(snap: dict[str, Any] | None, approver_uid: int | None,
          measure: dict[str, Any] | None) -> dict[str, Any] | None:
    """这一级审批人的额度能不能覆盖这张单（quota_policy.effective，不带破例）。

    返回 None = 不覆盖（只能同意并上送 / 驳回）；返回 {"item": ..., "limit": ...} = 覆盖（能终审批准）。老板层不走这里
    （不限）。没设额度视为 0（不覆盖）；认不出数的单（measure 空 / 不是额度项 / 红线类）谁都不覆盖。自办额度 = 审批额
    度，同一个数。"""
    if approver_uid is None or not isinstance(measure, dict):
        return None
    try:
        from poc_pharma.shared import quota_items, quota_policy
        item = str(measure.get("item") or "")
        value = quota_policy._num(measure.get("value"))
        if item not in quota_items.WIRED or value is None:
            return None
        lim = quota_policy.effective(int(approver_uid), item, eid=_snap_eid(snap))
    except Exception:  # noqa: BLE001 - 判不了 = 不覆盖（单子只会往上送，不会被放松）
        return None
    if lim is None or value > lim:
        return None
    return {"item": item, "limit": None if lim == float("inf") else lim}   # 快照进 jsonb：不限写 null（jsonb 不收 Infinity）


def covers(snap: dict[str, Any] | None, approver_uid: int | None, measure: dict[str, Any] | None) -> bool:
    if approver_uid is None:          # 老板层：不限
        return True
    return power(snap, approver_uid, measure) is not None


def uid_counts(snap: dict[str, Any], uid: int | None) -> bool:
    """这个账号现在还能当审批人：在组织里、在职、有账号、账号没停用、不是占位。"""
    if uid is None:
        return False
    pid = snap["uid_pid"].get(int(uid))
    return pid is not None and org.counts_in_chain(snap, pid)


def approver_chain(snap: dict[str, Any], requester_uid: int) -> list[int] | None:
    """发起人往上的审批人账号（非老板·最近的在前·跳过离开 / 停用 / 占位 / 发起人本人·去环）。
    认不出发起人 / 发起人是老板 → None；往上直接就是老板 → []。"""
    uid = int(requester_uid)
    if uid in snap["boss_uids"]:
        return None
    pid = snap["uid_pid"].get(uid)
    if pid is None:
        return None
    out: list[int] = []
    for x in org.effective_chain(snap, pid):
        u = int(snap["people"][x]["user_id"])
        if u in snap["boss_uids"]:
            break                     # 到了老板层：老板层 = 任何一位老板（最后统一补）
        if u == uid or u in out:
            continue
        out.append(u)
    return out


def plan(snap: dict[str, Any] | None, *, requester_uid: int | None, agent: str,
         measure: dict[str, Any] | None, facts: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """建单时算审批链。None = legacy（只老板批·与原来一样）。

    返回 {"route": stepwise|direct, "steps": [{"approver_uid": 账号|None(老板层), "power": 快照}], "fyi": [只收知会的
    账号]}；facts = 这张单建单时的事实（shared/approval_rules.facts_for·没有生效的规则时为 None）——有事实且这家企业有
    生效的审批规则时，按规则「指定审批人 / 追加一级 / 需要会签」改链路（永不下放类在第一行就回去了·涉及受管制品的单不
    看规则）；facts=None 或没有生效的规则 → 下面原来的算法一字不差。"""
    if never_delegate(agent, measure):
        return None
    if not snap or not (snap.get("people") or snap.get("depts")) or requester_uid is None:
        return None
    chain = approver_chain(snap, int(requester_uid))
    rules = _rules_for(snap, facts, int(requester_uid)) if chain is not None else None
    if chain is None or (not chain and not rules):
        return None                   # 认不出 / 老板发起 / 上级就是老板 → 同现在
    mode = str((snap.get("settings") or {}).get("route_mode") or "stepwise")
    approvers: list[int | None]
    fyi: list[int] = []
    if mode == "direct":
        final = next((u for u in chain if covers(snap, u, measure)), None)
        approvers = [final]
        fyi = list(chain if final is None else chain[:chain.index(final)])
    else:
        mode = "stepwise"
        approvers = []
        for u in chain:
            approvers.append(u)
            if covers(snap, u, measure):
                break
        else:
            approvers.append(None)
    steps = [{"approver_uid": u, "power": power(snap, u, measure) if u is not None else None} for u in approvers]
    if rules is not None and facts is not None:
        from poc_pharma.shared import approval_rules
        steps = approval_rules.apply(snap, steps, rules, facts, requester_uid=int(requester_uid), measure=measure)
        if [st["approver_uid"] for st in steps] == [None]:
            return None               # 规则把单子交给老板（或指定的人不在了）→ 与只老板批同一条路
        on_chain = {st["approver_uid"] for st in steps}
        fyi = [u for u in fyi if u not in on_chain]
    return {"route": mode, "fyi": fyi, "steps": steps}


def _rules_for(snap: dict[str, Any], facts: dict[str, Any] | None, requester_uid: int) -> list[dict[str, Any]] | None:
    """C6-4：这张单要看的审批规则（None = 不看；[] = 看了没命中）。没有事实 → None（零 IO·一个模块都不多导入）。"""
    if facts is None:
        return None
    try:
        from poc_pharma.shared import approval_rules
        return approval_rules.matching(_snap_eid(snap), facts, snap, requester_uid)
    except Exception:  # noqa: BLE001 - 判不了 = 不看规则（原来的路·最后一级照旧是额度覆盖的人或老板）
        return None


def desired(snap: dict[str, Any] | None, *, requester_uid: int | None, agent: str,
            measure: dict[str, Any] | None, facts: dict[str, Any] | None = None) -> list[int | None]:
    """按「现在的」组织架构，这张单应有的审批人顺序。组织里找不到路 → [老板层]。"""
    p = plan(snap, requester_uid=requester_uid, agent=agent, measure=measure, facts=facts)
    if p is None:
        return [None]
    return [s["approver_uid"] for s in p["steps"]]


def current(steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    """当前这一级 = 编号最小的 pending 步。"""
    pend = [s for s in steps if str(s.get("decision") or "") == "pending"]
    return min(pend, key=lambda s: int(s["step_no"])) if pend else None


def reroute(steps: list[dict[str, Any]], want: list[int | None]) -> dict[str, Any] | None:
    """组织变了以后在途单怎么改派。返回 None = 不用动；否则{"reassign_current": bool, "drop": [还没轮到的步号], "add": [要追
    加的审批人·第一个即新的当前这一级]}。

    - 已经过了的几级（同意并上送 / 超时上送）里**现在还在链上**的，要是新链的开头 → 接着往下走（上级离开 / 停用 / 占位
      = 动态跳到再上一级）；
    - 不是新链的开头（调岗换了上级、整批撤销导入后上级变了）→ **按新链路从头走**，已同意的记录保留展示。"""
    ordered = sorted(steps, key=lambda s: int(s["step_no"]))
    passed = [s.get("approver_uid") for s in ordered if str(s.get("decision") or "") in PASSED]
    pend = [s for s in ordered if str(s.get("decision") or "") == "pending"]
    if not pend or not want:
        return None
    alive = [u for u in passed if u in want]
    remaining = want[len(alive):] if want[:len(alive)] == alive else list(want)
    if not remaining:
        remaining = [None]
    if [s.get("approver_uid") for s in pend] == remaining:
        return None
    cur = pend[0]
    future = [int(s["step_no"]) for s in pend[1:]]
    if cur.get("approver_uid") == remaining[0]:
        return {"reassign_current": False, "drop": future, "add": list(remaining[1:])}
    return {"reassign_current": True, "drop": future, "add": list(remaining)}


def can_decide(row: dict[str, Any], steps: list[dict[str, Any]], uid: int | None, role: str,
               *, requester_uids: set[int] | None = None, snap: dict[str, Any] | None = None) -> dict[str, Any]:
    """这个人现在对这张单能做什么：{"approve", "forward", "reject", "step"}。

    - 单子不在待批 → 什么都不能；
    - 老板（同企业·调用方核过）→ 任何时候都能批准 / 驳回（越级）；
    - 其他人：只有按上级走的单（chain）、总闸开着、他就是当前这一级的审批人、且不是发起人本人（自己不能批自己）；
      这一级额度覆盖 → 能终审批准，否则只能同意并上送；都能驳回。
    - 代批：在这里加「或是当前这一级的有效代批人」，判定其它部分不变。"""
    out: dict[str, Any] = {"approve": False, "forward": False, "reject": False, "step": None}
    if str(row.get("status") or "") != "PENDING":
        return out
    chain = str(row.get("route_mode") or "") == "chain"
    cur = current(steps) if chain else None
    out["step"] = int(cur["step_no"]) if cur else None
    if role == "boss":
        out.update(approve=True, reject=True)
        return out
    if uid is None or not policy_on():
        return out
    if str(row.get("agent") or "") in NEVER_AGENTS or never_delegate(str(row.get("agent") or ""), row.get("measure")):
        return out
    if int(uid) in (requester_uids or set()):
        return out                    # 自己不能批自己（代批人恰好是发起人也在这里挡掉）
    if cur is None:
        return _delegate_can(out, row, None, int(uid), legacy=not chain) if not chain else out
    if cur.get("approver_uid") is None:
        return _delegate_can(out, row, cur, int(uid))          # 老板层：老板的代批人
    if int(cur["approver_uid"]) != int(uid):
        return _delegate_can(out, row, cur, int(uid))          # 这一级审批人的代批人
    if row.get("assignee_uid") is not None and int(row["assignee_uid"]) != int(uid):
        return out
    if snap is None or not uid_counts(snap, int(uid)):
        return out                    # 这一级的人已经不在链上了（离开 / 停用 / 退回占位·账号仍在用）：等改派，不让他批
    measure = measure_of(row)
    if covers(snap, int(uid), measure) and not _review_only(cur):
        out.update(approve=True, reject=True)
    else:
        out.update(forward=True, reject=True)
    return out


def _review_only(step: dict[str, Any] | None) -> bool:
    """C6-4 / C6-6：规则加的「只过目」步（追加一级 / 会签）——只能同意并上送或驳回，额度再够也不能在这一步终审。
    没有规则标记的步 → False（与原来一样）。"""
    if not step or step.get("power") is None:
        return False
    try:
        from poc_pharma.shared import approval_rules
        return approval_rules.review_only(step)
    except Exception:  # noqa: BLE001
        return True


def _delegate_can(out: dict[str, Any], row: dict[str, Any], cur: dict[str, Any] | None, uid: int, *,
                  legacy: bool = False) -> dict[str, Any]:
    """代批：uid 此刻能不能以代批人身份处理这张单（第 6.5 节）。不能 → 原样返回 out（与改前逐字段相同）。能 → out 多一个
    as_delegate={delegator_uid|None(老板层), delegation_id, legacy, boss_layer}。"""
    try:
        from poc_pharma.shared import delegation
        eid = row.get("enterprise_id")
        boss_layer = legacy or (cur is not None and cur.get("approver_uid") is None)
        measure = measure_of(row)
        if boss_layer:
            if row.get("assignee_uid") is not None:
                return out
            d = delegation.boss_acting(eid, uid, measure)   # 一人替两位老板代批：按这张单的项挑能批的那条
        else:
            delegator = int(cur["approver_uid"]) if cur is not None else None
            if row.get("assignee_uid") is not None and delegator is not None and int(row["assignee_uid"]) != delegator:
                return out
            snap = snap_for(eid)
            if delegator is None or snap is None or not uid_counts(snap, delegator):
                return out            # 委托人那一级已经不在链上：等改派（代批跟着人走，不跟着空位走）
            d = delegation.acting(eid, delegator, uid)
        if d is None:
            return out
        p = delegation.power(d, measure, eid, boss_layer=boss_layer)
        if p is None:
            return out
        if p == "approve" and not boss_layer and _review_only(cur):
            p = "forward"             # C6-6：替会签 / 追加一级的人代批，也只能同意并上送
        res = dict(out)
        res.update(approve=p == "approve", forward=p == "forward", reject=True,
                   as_delegate={"delegator_uid": None if boss_layer else int(d["delegator_uid"]),
                                "for_uid": int(d["delegator_uid"]),   # 替谁批（老板层 = 交出来的那位老板·回执写名字）
                                "delegation_id": int(d["delegation_id"]), "legacy": bool(legacy),
                                "boss_layer": bool(boss_layer)})
        return res
    except Exception:  # noqa: BLE001 - 判不了 = 不让代批（宁严）
        return out


def name_of(snap: dict[str, Any] | None, uid: int | None) -> str:
    """审批人的显示名（组织里记的名字 / 账号姓名）；老板层 = 「老板」。认不出 → 「同事」。"""
    if uid is None:
        return "老板"
    if snap:
        nm = (snap.get("user_names") or {}).get(int(uid))
        if nm:
            return str(nm)
        pid = snap["uid_pid"].get(int(uid))
        if pid is not None:
            return org.person_name(snap, pid) or "同事"
    return "同事"
