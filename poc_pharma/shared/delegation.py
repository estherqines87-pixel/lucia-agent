"""代批（组织架构）：A 把自己「审批人」的职责在一段时间内交给 B。

- 谁能建：老板给任何有审批职责的人建（含老板自己）；企业打开「上级可自己指定代批人」（出厂关）时，上级可给**自己**建；
- 有效代批：开始 ≤ 现在 < 结束（**判定时按时间实时算，到点即失效，不靠定时任务**）、没收回、代批人与委托人账号在用；
- 代批人的审批权 = min(caps[项], 委托人此刻的 power)；caps 没写的项 = 不能代批这一项；**没有数字的单只有建代批时勾了
  allow_unmeasured 才能代批**（默认不能）；超出代批额度 → 视同委托人这一级额度不够，照常往上送（委托人自己随时仍能批）；
- 代批人恰好是这张单的发起人 → 这张单不让他代批（自己不能批自己·org_route.can_decide 第一行就挡）；
- 老板的代批人：管「老板层」——按上级走的单走到老板层的那一级、以及只老板批的单（legacy）；永不下放类（删除账户 / 对外
  发布 / 红线类）永远碰不到；
- 期限：默认 30 天、最长 90 天；建好后可延长 / 缩短 / 提前收回（新的结束时间仍 ≤ 开始 + 90 天，到期要再用就续建一条）；
  一人同时只交给一个人（库里唯一索引兜底）；
- 委托人或代批人离开 / 停用 / 调岗 → 当场收回（shared/org_grants.reconcile·reason left / disabled / moved）；
- 每小时扫一遍把到期的标收回（expired）并通知双方；步骤上记 acting_uid / delegation_id，回执写「李伟（代王总批）」。

判定同步零 IO（读 shared/org_grants._S["deleg"]）；三张表空 / 总闸 FF_ORG_POLICY 关 → 一个都不算（与改前逐字节相同）。
授权源唯一化：只认库里的代批行（老板 / 开关开着时的上级再验身后写入），永不从对话文本推断「王总说让李伟代批」。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from poc_pharma.shared import org_grants as og

DEFAULT_DAYS = 30
MAX_DAYS = 90

MSG: dict[str, str] = {
    "no_user": "没有这位员工，或不属于贵司",
    "same": "代批人不能是委托人自己",
    "no_duty": "这个人没有审批职责（组织里没有下属），不用代批",
    "disabled": "这个账号已停用",
    "not_allowed": "无权访问此功能",
    "switch_off": "老板还没打开「上级可自己指定代批人」，请找老板设置",
    "self_only": "上级只能给自己指定代批人",
    "bad_time": "结束时间要晚于开始时间",
    "past_start": "开始时间不能早于现在",
    "too_long": "代批最长 90 天（从开始算）",
    "bad_caps": "代批额度填得不对",
    "exists": "这个人已经交给别人代批了，请先收回那一条再建",
    "no_delegation": "没有这条代批，或已经收回",
    "not_yours": "只有老板或委托人本人能改这条代批",
    "ended": "这条代批已经结束，到期要再用请新建一条",
    "policy_off": "组织架构的运维总闸关着，暂时不能设代批",
}

COLS = og.DELEG_COLS
SQL_INSERT = ("INSERT INTO approval_delegations(enterprise_id, delegator_uid, delegate_uid, starts_at, ends_at, caps, "
              "allow_unmeasured, created_by_uid) VALUES($1,$2,$3,$4,$5,$6::jsonb,$7,$8) RETURNING delegation_id")
SQL_GET = f"SELECT {', '.join(COLS)} FROM approval_delegations WHERE delegation_id=$1"
SQL_LIST = (f"SELECT {', '.join(COLS)} FROM approval_delegations WHERE enterprise_id=$1 "
            "ORDER BY delegation_id DESC LIMIT 300")
SQL_EXTEND = ("UPDATE approval_delegations SET ends_at=$3 WHERE delegation_id=$1 AND enterprise_id=$2 "
              "AND revoked_at IS NULL RETURNING delegation_id")
SQL_EXPIRE_ONE_DELEGATOR = ("UPDATE approval_delegations SET revoked_at=now(), revoked_by='system', "
                            "revoke_reason='expired' WHERE enterprise_id=$1 AND delegator_uid=$2 "
                            "AND revoked_at IS NULL AND ends_at <= now() RETURNING delegation_id")
SQL_REVOKE_ID = ("UPDATE approval_delegations SET revoked_at=now(), revoked_by=$3, revoke_reason=$4 "
                 "WHERE delegation_id=$1 AND enterprise_id=$2 AND revoked_at IS NULL "
                 "RETURNING delegation_id, delegator_uid, delegate_uid, enterprise_id")
SQL_REVOKE_DELEGATOR = ("UPDATE approval_delegations SET revoked_at=now(), revoked_by=$3, revoke_reason=$4 "
                        "WHERE enterprise_id=$1 AND delegator_uid=$2 AND revoked_at IS NULL "
                        "RETURNING delegation_id, delegator_uid, delegate_uid, enterprise_id")
SQL_REVOKE_DELEGATE = ("UPDATE approval_delegations SET revoked_at=now(), revoked_by=$3, revoke_reason=$4 "
                       "WHERE enterprise_id=$1 AND delegate_uid=$2 AND revoked_at IS NULL "
                       "RETURNING delegation_id, delegator_uid, delegate_uid, enterprise_id")
SQL_REVOKE_CREATOR = ("UPDATE approval_delegations SET revoked_at=now(), revoked_by=$3, revoke_reason=$4 "
                      "WHERE enterprise_id=$1 AND created_by_uid=$2 AND revoked_at IS NULL "
                      "RETURNING delegation_id, delegator_uid, delegate_uid, enterprise_id")
SQL_REVOKE_USER_ALL = ("UPDATE approval_delegations SET revoked_at=now(), revoked_by='system', revoke_reason='deleted' "
                       "WHERE (delegator_uid=$1 OR delegate_uid=$1) AND revoked_at IS NULL "
                       "RETURNING delegation_id, delegator_uid, delegate_uid, enterprise_id")
SQL_EXPIRE = ("UPDATE approval_delegations SET revoked_at=now(), revoked_by='system', revoke_reason='expired' "
              "WHERE revoked_at IS NULL AND ends_at <= now() "
              "RETURNING delegation_id, delegator_uid, delegate_uid, enterprise_id")


class DelegationError(Exception):
    def __init__(self, key: str, status: int = 400) -> None:
        super().__init__(MSG.get(key, key))
        self.key = key
        self.status = status
        self.message = MSG.get(key, key)


# ── 判定（同步·零 IO）──────────────────────────────────────────────────────────────────
def usable(row: dict[str, Any], now: datetime | None = None) -> bool:
    """这条代批此刻有效：时间窗内（开始 ≤ 现在 < 结束·实时算）、没收回、委托人与代批人账号在用、总闸开着。"""
    if not og.policy_on() or row.get("revoked_at") is not None:
        return False
    n = now or og.now()
    st, en = row.get("starts_at"), row.get("ends_at")
    if st is None or en is None or not (st <= n < en):
        return False
    return not og.account_disabled(row.get("delegator_uid")) and not og.account_disabled(row.get("delegate_uid"))


def live(eid: Any) -> list[dict[str, Any]]:
    if eid is None:
        return []
    return [r for r in og._S["deleg"].get(int(eid)) or [] if usable(r)]


def acting(eid: Any, delegator: int | None, delegate: int | None) -> dict[str, Any] | None:
    """delegate 此刻是不是 delegator 的有效代批人：是 → 代批行；不是 → None。"""
    if delegator is None or delegate is None:
        return None
    for r in live(eid):
        if int(r["delegator_uid"]) == int(delegator) and int(r["delegate_uid"]) == int(delegate):
            return r
    return None


def boss_acting(eid: Any, delegate: int | None, measure: Any = None) -> dict[str, Any] | None:
    """delegate 此刻是不是**某位老板**的有效代批人（管老板层）：是 → 代批行。
    同一个人替两位老板代批（两条代批行）时：给了这张单的 measure → 按这张单的项挑——能终审的优先、其次这一项额度大的
    （原来按「额度表里写了几项」挑，可能挑到恰好不含这一项的那条，明明另一条能批却显示批不了）；没给 measure（只问「是不是」）
    → 额度项最多的那条（与原来一样）。"""
    if delegate is None:
        return None
    rows = [r for r in live(eid)
            if int(r["delegate_uid"]) == int(delegate) and og.role_of_uid(int(r["delegator_uid"])) == "boss"]
    if not rows:
        return None
    if measure is None:
        best = None
        for r in rows:
            if best is None or len(r.get("caps") or {}) > len(best.get("caps") or {}):
                best = r
        return best
    from poc_pharma.shared import org_policy
    m = measure if isinstance(measure, dict) else org_policy.jsonb_dict(measure)
    item = str((m or {}).get("item") or "")

    def rank(r: dict[str, Any]) -> tuple[int, float]:
        p = power(r, m, eid, boss_layer=True)
        cap = og._num((r.get("caps") or {}).get(item)) if item else None
        return (1 if p == "approve" else 0, cap if cap is not None else -1.0)
    return max(rows, key=rank)


def delegators_of(eid: Any, delegate: int | None) -> list[int]:
    """delegate 此刻替哪些人代批（审批中心「待我审批」要带上他们的单）。"""
    if delegate is None:
        return []
    return sorted({int(r["delegator_uid"]) for r in live(eid) if int(r["delegate_uid"]) == int(delegate)})


def delegate_of(eid: Any, delegator: int | None) -> dict[str, Any] | None:
    """delegator 此刻交给了谁（通知时也告诉代批人一声）。"""
    if delegator is None:
        return None
    for r in live(eid):
        if int(r["delegator_uid"]) == int(delegator):
            return r
    return None


def boss_delegates(eid: Any) -> list[dict[str, Any]]:
    return [r for r in live(eid) if og.role_of_uid(int(r["delegator_uid"])) == "boss"]


def power(row: dict[str, Any], measure: dict[str, Any] | None, eid: Any, *, boss_layer: bool = False) -> str | None:
    """代批人对这张单能做什么：「approve」能终审 /「forward」只能同意并上送 / None 碰不了（第 6.5 节）。
    - 有数字的单：caps 里没这一项 → None；有 → 额度 = min(caps[项], 委托人此刻的 power)（老板层 = caps）；≤ 额度 → approve，否则
      forward（老板层上面没人了 → None，留给老板）；
    - 没有数字的单：建代批时勾了 allow_unmeasured → forward（老板层 → approve）；没勾 → None；
    - 红线类：永远 None（这类单本来就只老板批）。"""
    from poc_pharma.shared import org_policy, quota_items, quota_policy
    if measure is not None and not isinstance(measure, dict):
        measure = org_policy.jsonb_dict(measure)     # 真库读回的 jsonb 是 JSON 文字
        if measure is None:
            return None                              # 有值却认不出：当红线（宁严·只老板）
    m = measure if isinstance(measure, dict) else None
    item = str((m or {}).get("item") or "")
    if org_policy.never_key(item):
        return None
    value = og._num((m or {}).get("value"))
    if item in quota_items.WIRED and value is not None:
        caps = row.get("caps") or {}
        if item not in caps:
            return None
        lim = float(caps[item])
        if not boss_layer:
            own = quota_policy.effective(int(row["delegator_uid"]), item, eid=int(eid) if eid is not None else None)
            lim = min(lim, float(own) if own is not None else 0.0)
        if value <= lim:
            return "approve"
        return None if boss_layer else "forward"
    if not row.get("allow_unmeasured"):
        return None
    # 合并时补：老板那一层没数字的单不让代批终审——改到低于出厂价 / 改出厂价本身这类价格红线改价单建单时算不出幅度、不带数（
    # price_admin / 价格页），从单子上认不出是不是红线；宁严，一律留给老板本人（低于出厂价永远只老板）。其它层照旧只能「同
    # 意并上送」。
    return None if boss_layer else "forward"


def by_text(delegate_name: str, delegator_uid: int | None) -> str:
    """回执 / 签名里的写法：「李伟（代王总批）」。"""
    return f"{delegate_name}（代{og.name_of(delegator_uid)}批）"[:80]


# ── 建 / 改时间 / 收回 / 列表 / 到期（main·异步·再验身在接口层）──────────────────────────────────
def _caps(raw: Any) -> dict[str, float]:
    from poc_pharma.shared import quota_items, quota_policy
    out: dict[str, float] = {}
    if raw in (None, ""):
        return out
    if not isinstance(raw, dict):
        raise DelegationError("bad_caps")
    for k, v in raw.items():
        if k not in quota_items.WIRED:
            raise DelegationError("bad_caps")
        if v in (None, ""):
            continue
        try:
            f = quota_policy._validate(k, v)
        except quota_policy.QuotaError:
            raise DelegationError("bad_caps") from None
        if f is not None:
            out[str(k)] = float(f)
    return out


def _dt(v: Any) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        d = v
    else:
        try:
            d = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
        except ValueError:
            raise DelegationError("bad_time") from None
    if d.tzinfo is None:
        from poc_pharma.shared import clock
        d = d.replace(tzinfo=clock.tz())
    return d


async def _who(eid: int, uid: int) -> dict[str, Any]:
    from poc_pharma.shared import approval_chain
    u = (await approval_chain.users_by_id({int(uid)})).get(int(uid)) or {}
    if not u or u.get("enterprise_id") is None or int(u["enterprise_id"]) != int(eid):
        raise DelegationError("no_user", 404)
    return u


async def create(user: dict[str, Any], *, delegator_uid: int, delegate_uid: int, starts_at: Any = None,
                 ends_at: Any = None, caps: Any = None, allow_unmeasured: bool = False) -> dict[str, Any]:
    """建一条代批。老板：给任何有审批职责的人（含自己）；上级（开关开着）：只能给自己。"""
    from poc_pharma.db import db_client
    if not og.policy_on():
        raise DelegationError("policy_off", 403)
    eid = user.get("enterprise_id")
    uid = user.get("user_id")
    if eid is None or uid is None:
        raise DelegationError("not_allowed", 403)
    eid = int(eid)
    boss = str(user.get("role") or "") == "boss"
    a, b = int(delegator_uid), int(delegate_uid)
    if a == b:
        raise DelegationError("same")
    ua, ub = await _who(eid, a), await _who(eid, b)
    for u in (ua, ub):
        if str(u.get("status") or "active") != "active":
            raise DelegationError("disabled")
    snap = await og._fresh_snap(eid)
    if not boss:
        if a != int(uid):
            raise DelegationError("self_only", 403)
        if not snap or not bool((snap.get("settings") or {}).get("superiors_can_delegate")):
            raise DelegationError("switch_off", 403)
    if str(ua.get("role") or "") != "boss":   # 有审批职责 = 老板，或组织里有下属
        from poc_pharma.shared import org
        pid = snap["uid_pid"].get(a) if snap else None
        if snap is None or pid is None or not org.team_of(snap, pid):
            raise DelegationError("no_duty")
    now = og.now()
    st = _dt(starts_at) or now
    if st < now - timedelta(minutes=5):
        raise DelegationError("past_start")
    en = _dt(ends_at) or (st + timedelta(days=DEFAULT_DAYS))
    if en <= st:
        raise DelegationError("bad_time")
    if en > st + timedelta(days=MAX_DAYS, minutes=1):
        raise DelegationError("too_long")
    cp = _caps(caps)
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        async with conn.transaction():
            await conn.fetch(SQL_EXPIRE_ONE_DELEGATOR, eid, a)       # 到期没扫的旧行先标掉（唯一索引只认没收回的）
            try:
                did = await conn.fetchval(SQL_INSERT, eid, a, b, st, en, json.dumps(cp, ensure_ascii=False),
                                          bool(allow_unmeasured), int(uid))
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "UniqueViolationError":
                    raise DelegationError("exists", 409) from None
                raise
    await og.bump()
    og._log("delegation_created", eid, delegation_id=int(did), delegator=a, delegate=b, by_uid=int(uid),
            items=sorted(cp), allow_unmeasured=bool(allow_unmeasured), starts_at=st.isoformat(), ends_at=en.isoformat())
    await _notify_pair(eid, a, b, f"代批已设好：{og.name_of(b)}替{og.name_of(a)}审批，"
                                  f"{_span(st, en)}（单号 D-{int(did)}）。")
    return {"ok": True, "delegation_id": int(did), "starts_at": st.isoformat(), "ends_at": en.isoformat(),
            "caps": cp, "allow_unmeasured": bool(allow_unmeasured)}


def _span(st: datetime, en: datetime) -> str:
    from poc_pharma.shared import clock
    a, b = st.astimezone(clock.tz()), en.astimezone(clock.tz())
    return f"{a:%m-%d %H:%M} 起到 {b:%m-%d %H:%M}"


async def _load(eid: int, delegation_id: int) -> dict[str, Any]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        row = await conn.fetchrow(SQL_GET, int(delegation_id))
    if row is None or int(row["enterprise_id"]) != int(eid):
        raise DelegationError("no_delegation", 404)
    return og._deleg_row(row)


def _can_manage(user: dict[str, Any], row: dict[str, Any]) -> bool:
    if str(user.get("role") or "") == "boss":
        return True
    uid = user.get("user_id")
    return uid is not None and int(uid) in (int(row["delegator_uid"]), int(row["created_by_uid"] or -1))


async def extend(user: dict[str, Any], delegation_id: int, ends_at: Any) -> dict[str, Any]:
    """改结束时间（延长 / 缩短）：新的结束时间要晚于现在、晚于开始，且 ≤ 开始 + 90 天；改到现在之前请用「收回」。"""
    from poc_pharma.db import db_client
    eid = int(user["enterprise_id"])
    row = await _load(eid, delegation_id)
    if not _can_manage(user, row):
        raise DelegationError("not_yours", 403)
    now = og.now()
    if row.get("revoked_at") is not None or (row.get("ends_at") and row["ends_at"] <= now):
        raise DelegationError("ended", 409)
    en = _dt(ends_at)
    if en is None or en <= row["starts_at"] or en <= now:
        raise DelegationError("bad_time")
    if en > row["starts_at"] + timedelta(days=MAX_DAYS, minutes=1):
        raise DelegationError("too_long")
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        got = await conn.fetchval(SQL_EXTEND, int(delegation_id), eid, en)
    if got is None:
        raise DelegationError("no_delegation", 404)
    await og.bump()
    og._log("delegation_extended", eid, delegation_id=int(delegation_id), by_uid=user.get("user_id"),
            old_ends_at=og._iso(row["ends_at"]), ends_at=en.isoformat())
    await _notify_pair(eid, row["delegator_uid"], row["delegate_uid"],
                       f"代批 D-{int(delegation_id)} 的结束时间改为 {_span(row['starts_at'], en).split('到 ')[-1]}。")
    return {"ok": True, "delegation_id": int(delegation_id), "ends_at": en.isoformat()}


async def revoke(user: dict[str, Any], delegation_id: int) -> dict[str, Any]:
    eid = int(user["enterprise_id"])
    row = await _load(eid, delegation_id)
    if not _can_manage(user, row):
        raise DelegationError("not_yours", 403)
    n = await revoke_where(eid, user.get("user_id"), reason="manual", delegation_id=int(delegation_id))
    if not n:
        raise DelegationError("no_delegation", 404)
    return {"ok": True, "delegation_id": int(delegation_id)}


async def revoke_where(eid: int, by_uid: int | None, *, reason: str = "manual", delegation_id: int | None = None,
                       delegator: int | None = None, delegate: int | None = None,
                       created_by: int | None = None, notify: bool = True) -> int:
    """按条件收回；每条留痕并通知双方。返回收回了几条。
    notify=False：组织变动当场收回（org_grants.reconcile）那条路径——由 grant_notice 统一告诉人（同一套「如还需要，请…重新开」
    文案 + 老板 / 上级汇总），这里不再各发一条。"""
    from poc_pharma.db import db_client
    by = f"uid:{int(by_uid)}" if by_uid is not None else "system"
    rs = reason if reason in og.REASONS else "manual"
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        if delegation_id is not None:
            rows = await conn.fetch(SQL_REVOKE_ID, int(delegation_id), int(eid), by, rs)
        elif delegator is not None:
            rows = await conn.fetch(SQL_REVOKE_DELEGATOR, int(eid), int(delegator), by, rs)
        elif delegate is not None:
            rows = await conn.fetch(SQL_REVOKE_DELEGATE, int(eid), int(delegate), by, rs)
        elif created_by is not None:
            rows = await conn.fetch(SQL_REVOKE_CREATOR, int(eid), int(created_by), by, rs)
        else:
            return 0
    for r in rows:
        og._log("delegation_revoked", eid, delegation_id=int(r["delegation_id"]), reason=rs, by_uid=by_uid)
        if not notify:
            continue
        await _notify_pair(int(eid), r["delegator_uid"], r["delegate_uid"],
                           f"代批 D-{int(r['delegation_id'])}（{og.name_of(r['delegate_uid'])}替"
                           f"{og.name_of(r['delegator_uid'])}审批）已收回（{_REASON_CN.get(rs, rs)}）。")
    if rows:
        await og.bump()
    return len(rows)


_REASON_CN = {"manual": "手动收回", "expired": "到期", "left": "离开", "moved": "调岗", "disabled": "账号停用",
              "deleted": "账号已删除", "bulk": "一键收回"}


async def list_for(user: dict[str, Any]) -> list[dict[str, Any]]:
    """代批清单：老板看全企业；其他人看跟自己有关的（委托人 / 代批人 / 建的人）。"""
    from poc_pharma.db import db_client
    eid = int(user["enterprise_id"])
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        rows = [og._deleg_row(r) for r in await conn.fetch(SQL_LIST, eid)]
    boss = str(user.get("role") or "") == "boss"
    uid = user.get("user_id")
    now = og.now()
    out = []
    for r in rows:
        mine = uid is not None and int(uid) in (r["delegator_uid"], r["delegate_uid"], r["created_by_uid"] or -1)
        if not boss and not mine:
            continue
        if r["revoked_at"] is not None:
            st = "expired" if r["revoke_reason"] == "expired" else "revoked"
        elif r["ends_at"] <= now:
            st = "expired"
        elif r["starts_at"] > now:
            st = "scheduled"
        else:
            st = "active" if usable(r, now) else "paused"
        out.append({"id": r["delegation_id"], "code": f"D-{r['delegation_id']}", "status": st,
                    "delegator_uid": r["delegator_uid"], "delegate_uid": r["delegate_uid"],
                    "delegator": og.name_of(r["delegator_uid"]), "delegate": og.name_of(r["delegate_uid"]),
                    "starts_at": og._iso(r["starts_at"]), "ends_at": og._iso(r["ends_at"]),
                    "max_ends_at": og._iso(r["starts_at"] + timedelta(days=MAX_DAYS)),
                    "caps": r["caps"], "allow_unmeasured": r["allow_unmeasured"],
                    "revoke_reason": r["revoke_reason"],
                    "can_manage": st in ("active", "scheduled", "paused") and _can_manage(user, r)})
    return out


async def sweep() -> int:
    """每小时：到期的标收回（expired）并通知双方（判定本来就按时间实时算，这里只是落状态、留痕、告诉人）。绝不抛。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await og.ensure(conn)
            rows = await conn.fetch(SQL_EXPIRE)
    except Exception as exc:  # noqa: BLE001
        print(f"[delegation] 到期巡检失败(忽略): {type(exc).__name__}")
        return 0
    for r in rows:
        og._log("delegation_revoked", r["enterprise_id"], delegation_id=int(r["delegation_id"]), reason="expired")
        await _notify_pair(int(r["enterprise_id"]), r["delegator_uid"], r["delegate_uid"],
                           f"代批 D-{int(r['delegation_id'])}（{og.name_of(r['delegate_uid'])}替"
                           f"{og.name_of(r['delegator_uid'])}审批）已到期，自动收回；还要用请新建一条。")
    if rows:
        await og.bump()
    return len(rows)


async def forget_user(uid: int) -> int:
    return len(await forget_user_rows(uid))


async def forget_user_rows(uid: int) -> list[dict[str, Any]]:
    """删除账户时：他当委托人 / 代批人的代批全部标收回（留痕）。返回收回的那几行（org_grants 拿去告诉人·grant_notice）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        rows = [dict(r) for r in await conn.fetch(SQL_REVOKE_USER_ALL, int(uid))]
    for r in rows:
        og._log("delegation_revoked", r["enterprise_id"], delegation_id=int(r["delegation_id"]), reason="deleted")
    return rows


async def _notify_pair(eid: int, a: Any, b: Any, text: str) -> None:
    """通知委托人与代批人本人（通知中心点名到人·不进群）。绝不抛。"""
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        for u in {int(x) for x in (a, b) if x is not None}:
            await notify_secretary(text, from_agent="orchestrator", eid=eid, to_uid=u)
    except Exception:  # noqa: BLE001
        pass
