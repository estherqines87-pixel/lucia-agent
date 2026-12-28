"""组织架构：上级 / 管理员下发、管理员范围、一键收回 + 三张表的共用缓存。

三张新表（迁移 0035·三保险）：approval_delegations 代批（shared/delegation）/ temp_exceptions 临时破例（shared/temp_exceptions）/
org_admins 管理员（本模块）；外加 capability_policy.granted_by_uid（谁设的·NULL = 老板＝与原来一样）。

**有数据才生效**（设计原则 1）：三张表都空、个人级能力 / 额度行都没有 granted_by → 本模块的判定一个都不进，所有判定与接口
逐字段同改前；应急总闸 FF_ORG_POLICY=0 → 全部当没有（数据保留）。

下发（第 10 节）：
- 上级（企业打开「上级可给下属开关能力 / 设额度」·出厂关）：只能给自己团队里的人设**个人级**；能力只能开他自己此刻整组都能用的，
  关可以随便关；额度 ≤ 他自己此刻的有效额度；老板直接给这个人设过的那一项改不了（「老板设定」锁）；
- 管理员（老板指定 + 范围）：范围内的部门（含子部门）里的人；能力只限 `cap_groups`、额度 ≤ `quota_caps`（老板划的上限，
  不是管理员自己有没有那项能力）；不能改自己 / 老板 / 角色级 / 永不下放的任何事（shared/org_policy）；
- 写入 `granted_by_uid = 授予人`；判定时**动态收紧**（同步零 IO）：授予人账号停用 → 下发的全部不算；能力 = 设的值 AND
  （授予人仍是范围包含这一项的管理员 OR 授予人此刻自己能用这项）；额度 = min(设的数, max(管理员上限, 授予人此刻的额度))；
  授予人离开 / 调岗 / 下属被调走 / 出了管理员范围 → 组织一变当场收回（reconcile·删行 + 留痕）。

一键收回（第 10 节·只老板·再验身）：收回某人给出去的一切 / 收回某人身上的一切临时与下发 / 收回某位管理员。全部留痕。

授权源唯一化：放行只认库里这几张表的硬状态（老板再验身后写入的管理员、上级在开关开着时写入的下发……），永不从对话文本推断。
多租户：每行带企业号；跨企业一律当不存在。不调任何通讯录接口。
"""
from __future__ import annotations

import json
import math
import time
from datetime import UTC, datetime
from typing import Any

MAX_DEPTH = 5                     # 下发套下发 / 授予人的能力再追授予人：最多认几层（再深当没有·脏数据也不死循环）
_VER_KEY = "capability:ver"       # 与 capability_policy / org / quota_policy 同一个版本号
_CHECK_EVERY = 3.0
EXC_RECENT_DAYS = 7               # 已结束的临时破例在缓存里留几天（对话里那行「临时口径已失效」用）

# 给人看的话（中文原文·前端按英 / 马词典翻译·锁 test_org_phase4_1112）
MSG: dict[str, str] = {
    "no_enterprise": "当前账号未绑定企业",
    "no_user": "没有这位员工，或不属于贵司",
    "not_allowed": "无权访问此功能",
    "policy_off": "组织架构的运维总闸关着，暂时不能下发",
    "boss_target": "老板永远全部能用、不受额度限制，不用单独设置",
    "self_target": "不能给自己设置",
    "boss_lock": "这一项是老板直接设定的，只有老板能改",
    "not_team": "这个人不在你的团队里",
    "switch_off": "老板还没打开「上级可给下属开关能力 / 设额度」",
    "not_own_cap": "你自己现在不能用这项能力，不能开给别人",
    "no_own_quota": "你自己没有这项额度，不能给别人设",
    "over_own_quota": "不能超过你自己的额度（{x}）",
    "not_in_scope": "这个人不在你管理的部门范围里",
    "cap_not_in_scope": "老板没把这项能力划给你管",
    "quota_not_in_scope": "老板没把这项额度划给你管",
    "over_admin_cap": "不能超过老板给你划的上限（{x}）",
    "bad_group": "没有这项能力",
    "bad_scope": "管理员范围填得不对",
    "admin_boss": "老板不用指定为管理员",
    "admin_disabled": "这个账号已停用",
    "no_admin": "这个人不是管理员",
    "bad_kind": "不认识的收回方式",
    "org_scope_dept": "这个部门不在你管理的范围里",
    "org_scope_person": "这个人不在你管理的部门范围里",
    "org_scope_out": "不能把人挪出你管理的部门范围",
    "org_scope_manager": "上级只能选你管理范围里的人",
    "org_scope_self": "管理员不能改自己在组织架构里的位置",
    "org_scope_self_manager": "管理员不能把自己设成别人的上级",
    "org_scope_claim": "把还没进组织架构的账号加进来，只能由老板操作",
    "org_scope_boss": "管理员不能改老板",
    "org_scope_top": "管理员不能新建最上层的部门",
    "org_scope_import": "这次导入改到了你管理范围以外的人或部门，请让老板来导入",
    "org_scope_no_edit": "老板没给你编辑组织架构的权限",
    "org_scope_no_import": "老板没给你导入表格的权限",
}

# 收回原因（approval_delegations.revoke_reason / 留痕 reason）
REASONS = ("manual", "expired", "left", "moved", "disabled", "deleted", "bulk")


class GrantError(Exception):
    """可以直接给人看的业务错误（接口转 400 / 403 / 404 / 409）。"""

    def __init__(self, key: str, status: int = 400, **extra: Any) -> None:
        text = MSG.get(key, key)
        try:
            text = text.format(**extra)
        except (KeyError, IndexError, ValueError):
            pass
        super().__init__(text)
        self.key = key
        self.status = status
        self.message = text


# ── 表结构（三保险：迁移 0035 / schema.sql / 这里同一份·锁 test_org_phase4_1112）──────────────────
# capability_policy 原来只由代码自愈建表：迁移里先写一遍与代码相同的建表，再补 granted_by_uid（DDL 在 capability_policy._DDL）
_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS approval_delegations ("
    " delegation_id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER NOT NULL,"
    " delegator_uid BIGINT NOT NULL,"
    " delegate_uid BIGINT NOT NULL CHECK (delegate_uid <> delegator_uid),"
    " starts_at TIMESTAMPTZ NOT NULL,"
    " ends_at TIMESTAMPTZ NOT NULL CHECK (ends_at > starts_at),"
    " caps JSONB NOT NULL DEFAULT '{}',"
    " allow_unmeasured BOOLEAN NOT NULL DEFAULT FALSE,"
    " created_by_uid BIGINT NOT NULL,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " revoked_at TIMESTAMPTZ,"
    " revoked_by VARCHAR(80) NOT NULL DEFAULT '',"
    " revoke_reason VARCHAR(16) NOT NULL DEFAULT '')",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_delegation_active"
    " ON approval_delegations (enterprise_id, delegator_uid) WHERE revoked_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_delegation_delegate"
    " ON approval_delegations (enterprise_id, delegate_uid) WHERE revoked_at IS NULL",
    "CREATE TABLE IF NOT EXISTS temp_exceptions ("
    " exception_id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER NOT NULL,"
    " grantee_uid BIGINT NOT NULL,"
    " granter_uid BIGINT NOT NULL CHECK (granter_uid <> grantee_uid),"
    " chat_id VARCHAR(120) NOT NULL,"
    " kind VARCHAR(10) NOT NULL,"
    " key VARCHAR(32) NOT NULL,"
    " value NUMERIC(14,4),"
    " from_ticket INTEGER NOT NULL,"
    " reason VARCHAR(200) NOT NULL DEFAULT '',"
    " max_uses INTEGER,"
    " used_count INTEGER NOT NULL DEFAULT 0,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " expires_at TIMESTAMPTZ NOT NULL,"
    " revoked_at TIMESTAMPTZ,"
    " revoked_by VARCHAR(80) NOT NULL DEFAULT '')",
    "CREATE INDEX IF NOT EXISTS idx_temp_exc_chat ON temp_exceptions (enterprise_id, chat_id) WHERE revoked_at IS NULL",
    "CREATE TABLE IF NOT EXISTS org_admins ("
    " enterprise_id INTEGER NOT NULL,"
    " user_id BIGINT NOT NULL,"
    " scope JSONB NOT NULL,"
    " created_by_uid BIGINT NOT NULL,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " revoked_at TIMESTAMPTZ,"
    " PRIMARY KEY (enterprise_id, user_id))",
)
TABLES = ("approval_delegations", "temp_exceptions", "org_admins")


def all_ddl() -> tuple[str, ...]:
    """迁移 0035 的完整内容（按顺序）：capability_policy 建表 + 补列，再三张新表。"""
    from poc_pharma.shared import capability_policy
    return tuple(capability_policy._DDL) + _DDL


# ── SQL（集中在这里：测试的内存替身按这些常量认语句）──────────────────────────────────────────
DELEG_COLS = ("delegation_id", "enterprise_id", "delegator_uid", "delegate_uid", "starts_at", "ends_at", "caps",
              "allow_unmeasured", "created_by_uid", "created_at", "revoked_at", "revoked_by", "revoke_reason")
EXC_COLS = ("exception_id", "enterprise_id", "grantee_uid", "granter_uid", "chat_id", "kind", "key", "value",
            "from_ticket", "reason", "max_uses", "used_count", "created_at", "expires_at", "revoked_at", "revoked_by")
SQL_DELEG_LIVE = f"SELECT {', '.join(DELEG_COLS)} FROM approval_delegations WHERE revoked_at IS NULL"
SQL_EXC_RECENT = (f"SELECT {', '.join(EXC_COLS)} FROM temp_exceptions "
                  f"WHERE revoked_at IS NULL OR revoked_at > now() - interval '{EXC_RECENT_DAYS} days'")
SQL_ADMINS_LIVE = "SELECT enterprise_id, user_id, scope, created_by_uid, created_at FROM org_admins WHERE revoked_at IS NULL"
SQL_USERS_IN = ("SELECT user_id, enterprise_id, role, status, name, feishu_open_id FROM app_users "
                "WHERE enterprise_id = ANY($1::int[])")
SQL_WECOM_IN = ("SELECT user_id, wecom_userid FROM app_users WHERE enterprise_id = ANY($1::int[]) "
                "AND COALESCE(wecom_userid, '') <> ''")
SQL_USER_ONE = "SELECT user_id, enterprise_id, role, status, name FROM app_users WHERE user_id=$1"
SQL_ADMIN_UPSERT = ("INSERT INTO org_admins(enterprise_id, user_id, scope, created_by_uid) VALUES($1,$2,$3::jsonb,$4) "
                    "ON CONFLICT (enterprise_id, user_id) DO UPDATE SET scope=EXCLUDED.scope, "
                    "created_by_uid=EXCLUDED.created_by_uid, created_at=now(), revoked_at=NULL")
SQL_ADMIN_REVOKE = ("UPDATE org_admins SET revoked_at=now() WHERE enterprise_id=$1 AND user_id=$2 "
                    "AND revoked_at IS NULL")
SQL_ADMINS_OF = ("SELECT enterprise_id, user_id, scope, created_by_uid, created_at, revoked_at FROM org_admins "
                 "WHERE enterprise_id=$1 ORDER BY user_id")
# 能力 / 额度的下发行（granted_by_uid 不空）
SQL_CAP_GRANTED_OF = ("SELECT enterprise_id, subject, group_key, allowed, granted_by_uid FROM capability_policy "
                      "WHERE enterprise_id=$1 AND granted_by_uid IS NOT NULL")
SQL_QUOTA_GRANTED_OF = ("SELECT enterprise_id, subject, item_key, limit_value, granted_by_uid FROM quota_policy "
                        "WHERE enterprise_id=$1 AND granted_by_uid IS NOT NULL")
# 组织变动当场收回一条下发：只删「还是这位授予人给的」那一行，并回删到的行（两次重算并发时只有一次删得到·只通知一次；
# 这期间老板 / 别人改设过这一行 → 不删）
SQL_CAP_DEL_ROW = ("DELETE FROM capability_policy WHERE enterprise_id=$1 AND subject=$2 AND group_key=$3 "
                   "AND granted_by_uid=$4 RETURNING group_key")
SQL_QUOTA_DEL_ROW = ("DELETE FROM quota_policy WHERE enterprise_id=$1 AND subject=$2 AND item_key=$3 "
                     "AND granted_by_uid=$4 RETURNING item_key")
SQL_CAP_DEL_BY = "DELETE FROM capability_policy WHERE enterprise_id=$1 AND granted_by_uid=$2"
SQL_QUOTA_DEL_BY = "DELETE FROM quota_policy WHERE enterprise_id=$1 AND granted_by_uid=$2"
SQL_CAP_DEL_TO = ("DELETE FROM capability_policy WHERE enterprise_id=$1 AND subject=$2 "
                  "AND granted_by_uid IS NOT NULL")
SQL_QUOTA_DEL_TO = "DELETE FROM quota_policy WHERE enterprise_id=$1 AND subject=$2 AND granted_by_uid IS NOT NULL"
SQL_QUOTA_DEL_USER_ALL = "DELETE FROM quota_policy WHERE subject=$1"
# 删除账户：他下发给别人的行删掉，同时拿回删了哪些（要告诉失去的人·grant_notice）
SQL_CAP_DEL_BY_ALL = ("DELETE FROM capability_policy WHERE granted_by_uid=$1 "
                      "RETURNING enterprise_id, subject, group_key, allowed")
SQL_QUOTA_DEL_BY_ALL = ("DELETE FROM quota_policy WHERE granted_by_uid=$1 "
                        "RETURNING enterprise_id, subject, item_key, limit_value")
SQL_ADMIN_REVOKE_ALL = "UPDATE org_admins SET revoked_at=now() WHERE user_id=$1 AND revoked_at IS NULL"
SQL_USER_ENT = "SELECT enterprise_id FROM app_users WHERE user_id=$1"

_READY: dict[str, bool] = {"ok": False}

# 进程内缓存（三张表 + 涉及企业的账号）：
#   deleg  {企业: [代批行（没收回的·含还没开始 / 刚到期没扫的）]}
#   exc    {会话号: [临时破例行（没收回的 + 最近 7 天结束的）]}
#   admins {企业: {账号: 管理员行}}
#   users  {账号: {"eid", "role", "status", "name"}} ；ids {飞书 open_id / wecom:成员号: 账号}
_S: dict[str, Any] = {"deleg": {}, "exc": {}, "admins": {}, "users": {}, "ids": {}}
_VER: dict[str, Any] = {"ver": None, "checked": 0.0, "loaded": 0.0}


def policy_on() -> bool:
    """应急总闸 FF_ORG_POLICY（与组织架构同一个·默认开）：关了 = 代批 / 破例 / 下发 / 管理员全部当没有（数据保留）。"""
    try:
        from poc_pharma.shared import org
        return org.policy_on()
    except Exception:  # noqa: BLE001
        return False


async def ensure(conn: Any) -> None:
    """每进程首次读写前幂等建表（与迁移 0035 / schema.sql 同一份）。"""
    if _READY["ok"]:
        return
    from poc_pharma.shared import (
        ddl_guard,  # 排队 + 补列在建索引前 + 逐句（语句不变）
    )
    await ddl_guard.run(conn, all_ddl(), label="代批与破例")
    _READY["ok"] = True


def _jload(v: Any) -> Any:
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _aware(v: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    try:
        d = datetime.fromisoformat(str(v))
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except ValueError:
        return None


def now() -> datetime:
    return datetime.now(UTC)


# ── 缓存与刷新（与 capability_policy 同一个版本号）──────────────────────────────────────────
def _deleg_row(r: Any) -> dict[str, Any]:
    d = {c: r[c] for c in DELEG_COLS if c in r}
    caps = _jload(d.get("caps")) or {}
    d["caps"] = {str(k): v for k, v in caps.items() if _num(v) is not None} if isinstance(caps, dict) else {}
    for k in ("starts_at", "ends_at", "created_at", "revoked_at"):
        d[k] = _aware(d.get(k))
    for k in ("delegation_id", "enterprise_id", "delegator_uid", "delegate_uid", "created_by_uid"):
        d[k] = int(d[k]) if d.get(k) is not None else None
    d["allow_unmeasured"] = bool(d.get("allow_unmeasured"))
    return d


def _exc_row(r: Any) -> dict[str, Any]:
    d = {c: r[c] for c in EXC_COLS if c in r}
    for k in ("created_at", "expires_at", "revoked_at"):
        d[k] = _aware(d.get(k))
    for k in ("exception_id", "enterprise_id", "grantee_uid", "granter_uid", "from_ticket", "used_count"):
        d[k] = int(d[k]) if d.get(k) is not None else 0
    d["max_uses"] = int(d["max_uses"]) if d.get("max_uses") is not None else None
    d["value"] = _num(d.get("value"))
    d["chat_id"] = str(d.get("chat_id") or "")
    return d


async def refresh() -> int:
    """载入 的三张表 + 涉及企业的账号。读失败保留旧缓存，返回 -1。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            dl = [_deleg_row(r) for r in await conn.fetch(SQL_DELEG_LIVE)]
            ex = [_exc_row(r) for r in await conn.fetch(SQL_EXC_RECENT)]
            ad = await conn.fetch(SQL_ADMINS_LIVE)
            ents = sorted({int(x["enterprise_id"]) for x in dl} | {int(x["enterprise_id"]) for x in ex}
                          | {int(r["enterprise_id"]) for r in ad})
            users: dict[int, dict[str, Any]] = {}
            ids: dict[str, int] = {}
            if ents:
                for u in await conn.fetch(SQL_USERS_IN, ents):
                    uid = int(u["user_id"])
                    users[uid] = {"eid": int(u["enterprise_id"]) if u["enterprise_id"] is not None else None,
                                  "role": str(u["role"] or ""), "status": str(u["status"] or ""),
                                  "name": str(u["name"] or "")}
                    if u["feishu_open_id"]:
                        ids[str(u["feishu_open_id"])] = uid
                try:   # 老库没有企业微信那一列：跳过
                    for w in await conn.fetch(SQL_WECOM_IN, ents):
                        ids[f"wecom:{w['wecom_userid']}"] = int(w["user_id"])
                except Exception:  # noqa: BLE001
                    pass
        deleg: dict[int, list[dict[str, Any]]] = {}
        for d in dl:
            deleg.setdefault(int(d["enterprise_id"]), []).append(d)
        exc: dict[str, list[dict[str, Any]]] = {}
        for e in ex:
            exc.setdefault(e["chat_id"], []).append(e)
        admins: dict[int, dict[int, dict[str, Any]]] = {}
        for r in ad:
            sc = _jload(r["scope"])
            admins.setdefault(int(r["enterprise_id"]), {})[int(r["user_id"])] = {
                "enterprise_id": int(r["enterprise_id"]), "user_id": int(r["user_id"]),
                "scope": norm_scope(sc if isinstance(sc, dict) else {}),
                "created_by_uid": r["created_by_uid"], "created_at": _aware(r["created_at"])}
        _S.update(deleg=deleg, exc=exc, admins=admins, users=users, ids=ids)
        _VER["loaded"] = time.time()
        return len(dl) + len(ex) + len(ad)
    except Exception as exc_:  # noqa: BLE001
        print(f"[org-grants] 阶段 4 缓存刷新失败(保留旧缓存): {type(exc_).__name__}")
        return -1


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def maybe_refresh() -> None:
    """每 3 秒最多看一次缓存库版本号，变了才重载（改完几秒内各进程生效）。
    组织架构缓存一起看（同一个版本号·各自 3 秒最多一次）：下发是否算数要核「这个人此刻还在授予人团队 / 管理员范围里」，
    同事进程原来只有在建审批单时才读组织缓存。"""
    try:
        from poc_pharma.shared import org
        await org.maybe_refresh()
    except Exception:  # noqa: BLE001
        pass
    t = time.time()
    if t - float(_VER["checked"]) < _CHECK_EVERY:
        return
    _VER["checked"] = t
    try:
        v = await (await _redis()).get(_VER_KEY)
    except Exception:  # noqa: BLE001
        return
    if v != _VER["ver"] or not _VER["loaded"]:
        if await refresh() >= 0:   # 刷新失败不记版本号：下一次再试
            _VER["ver"] = v


async def bump() -> None:
    """改完：本进程立刻重读（含能力 / 额度缓存），再跳版本号让其它进程几秒内跟上。"""
    await refresh()
    try:
        from poc_pharma.shared import capability_policy, quota_policy
        await capability_policy.refresh()
        await quota_policy.refresh()
    except Exception:  # noqa: BLE001
        pass
    try:
        await (await _redis()).incr(_VER_KEY)
    except Exception:  # noqa: BLE001
        pass


def has_data() -> bool:
    return bool(_S["deleg"] or _S["exc"] or _S["admins"])


def _log(event: str, eid: Any, **kw: Any) -> None:
    """留痕（落 audit_log 哈希链）：只记编号与计数，绝不记手机 / 邮箱。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, enterprise_id=eid, **kw)
    except Exception:  # noqa: BLE001
        pass


# ── 账号（同步·零 IO）──────────────────────────────────────────────────────────────────
def uid_of_key(key: str) -> int | None:
    """判定主体（web:账号 / 飞书 open_id / wecom:成员号）→ 账号。认不出 → None。"""
    k = str(key or "")
    if k.startswith("web:"):
        try:
            return int(k[4:])
        except ValueError:
            return None
    got = _S["ids"].get(k)
    if got is not None:
        return int(got)
    try:
        from poc_pharma.shared import capability_policy
        v = capability_policy._OID_UID.get(k)
        return int(v) if v is not None else None
    except Exception:  # noqa: BLE001
        return None


def account_disabled(uid: int | None) -> bool:
    """账号是否停用（rbac 的停用名单·各进程都有·改完几秒跟上）。"""
    if uid is None:
        return True
    try:
        from poc_pharma.shared import rbac
        if f"web:{int(uid)}" in rbac._DISABLED:
            return True
    except Exception:  # noqa: BLE001
        pass
    u = _S["users"].get(int(uid))
    return bool(u and u.get("status") == "disabled")


def role_of_uid(uid: int | None) -> str:
    if uid is None:
        return ""
    u = _S["users"].get(int(uid))
    if u and u.get("role"):
        return str(u["role"])
    try:
        from poc_pharma.shared import rbac
        return str(rbac.role_of(f"web:{int(uid)}"))
    except Exception:  # noqa: BLE001
        return ""


def name_of(uid: int | None) -> str:
    if uid is None:
        return "老板"
    u = _S["users"].get(int(uid))
    if u and u.get("name"):
        return str(u["name"])
    try:   # 组织架构缓存里的账号姓名（main / 编排进程都有）
        from poc_pharma.shared import org
        for snap in org._CACHE.values():
            nm0 = (snap.get("user_names") or {}).get(int(uid))
            if nm0:
                return str(nm0)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import rbac
        nm = rbac.name_of(f"web:{int(uid)}")
        if nm:
            return str(nm)
    except Exception:  # noqa: BLE001
        pass
    return "同事"


# ── 管理员范围 ─────────────────────────────────────────────────────────────────────────
def norm_scope(sc: dict[str, Any]) -> dict[str, Any]:
    """范围规范化：{"dept_ids": [int], "can_edit_org": bool, "can_import": bool, "cap_groups": [str],
    "quota_caps": {item: 数}}——认不出的键丢掉，额度项只认四项、数要 ≥ 0。"""
    from poc_pharma.shared import capability_policy, quota_items
    depts = []
    for x in sc.get("dept_ids") or []:
        try:
            depts.append(int(x))
        except (TypeError, ValueError):
            continue
    caps = {}
    raw = sc.get("quota_caps") or {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            f = _num(v)
            if k in quota_items.WIRED and f is not None and f >= 0:
                caps[str(k)] = f
    return {"dept_ids": sorted(set(depts)), "can_edit_org": bool(sc.get("can_edit_org")),
            "can_import": bool(sc.get("can_import")),
            "cap_groups": sorted({str(g) for g in (sc.get("cap_groups") or []) if str(g) in capability_policy.GROUPS}),
            "quota_caps": caps}


def admin_row(eid: int | None, uid: int | None) -> dict[str, Any] | None:
    """这位是不是本企业（没收回的）管理员：是 → 管理员行；不是 / 总闸关 / 账号停用 → None。同步零 IO。"""
    if eid is None or uid is None or not policy_on():
        return None
    row: dict[str, Any] | None = (_S["admins"].get(int(eid)) or {}).get(int(uid))
    if row is None or account_disabled(int(uid)):
        return None
    return row


def scope_depts(snap: dict[str, Any] | None, scope: dict[str, Any]) -> set[int]:
    """管理员范围里的部门（老板划的部门 + 全部子部门·只认没撤销的）。"""
    if not snap:
        return set()
    from poc_pharma.shared import org
    out: set[int] = set()
    for d in scope.get("dept_ids") or []:
        if org.active_dept(snap, int(d)):
            out.add(int(d))
            out |= {x for x in org.dept_descendants(snap, int(d)) if org.active_dept(snap, x)}
    return out


def person_in_scope(snap: dict[str, Any] | None, scope: dict[str, Any], pid: int | None) -> bool:
    if not snap or pid is None:
        return False
    p = snap["people"].get(int(pid))
    return bool(p and p.get("dept_id") is not None and int(p["dept_id"]) in scope_depts(snap, scope))


def uid_in_scope(snap: dict[str, Any] | None, scope: dict[str, Any], uid: int | None) -> bool:
    if not snap or uid is None:
        return False
    return person_in_scope(snap, scope, snap["uid_pid"].get(int(uid)))


# ── 判定时的动态收紧（同步·零 IO·capability_policy.decide / quota_policy.detail 调）──────────────
def granter_can_tool(eid: Any, granter: int | None, tool: str, depth: int = 0) -> bool:
    """授予人此刻自己能不能用这个工具（不带临时破例·递归到老板为止·深度上限）。账号停用 → 不能。"""
    if granter is None or depth > MAX_DEPTH or account_disabled(granter):
        return False
    role = role_of_uid(granter)
    if role == "boss":
        return True
    try:
        from poc_pharma.shared import capability_policy, rbac
        v = capability_policy.decide_for(eid, int(granter), role, tool, depth=depth + 1)
        if v is not None:
            return bool(v)
        allowed = rbac.ROLE_TOOLS.get(role, rbac.ROLE_TOOLS["default"])
        return allowed == rbac._ALL or tool in allowed
    except Exception:  # noqa: BLE001
        return False


def granter_has_group(eid: Any, granter: int | None, group: str) -> bool:
    """授予人此刻这一组能力是否**整组**都能用（上级只能开他自己整组都有的·第 10 节）。"""
    from poc_pharma.shared import capability_policy
    tools = capability_policy.GROUPS.get(group, ("", "", frozenset()))[2]
    return bool(tools) and all(granter_can_tool(eid, granter, t) for t in tools)


def target_under(eid: Any, granter: int | None, target: int | None, kind: str = "", key: str = "") -> tuple[bool, bool]:
    """被下发的人此刻还在不在授予人手下：(仍在他的团队里, 仍在他〔作为管理员〕的范围里)。同步·零 IO·读组织缓存。
    kind / key 只用来看管理员范围是否包含这一项（"cap" + 能力组 / "quota" + 额度项）——不包含就当不在范围里。
    读不到组织缓存 → (False, False)（宁严：这条下发当场不算数·数据保留，组织缓存一读到就恢复）。"""
    if eid is None or granter is None or target is None:
        return False, False
    try:
        from poc_pharma.shared import org
        snap = org._snap_for(int(eid))
        if not snap:
            return False, False
        pt = snap["uid_pid"].get(int(target))
        pg = snap["uid_pid"].get(int(granter))
        in_team = bool(pt is not None and pg is not None and org.counts_in_chain(snap, pt)
                       and pg in org.effective_chain(snap, pt))
        in_scope = False
        adm = admin_row(int(eid), int(granter))
        if adm is not None and uid_in_scope(snap, adm["scope"], int(target)):
            sc = adm["scope"]
            in_scope = (key in sc.get("cap_groups", [])) if kind == "cap" else \
                (key in sc.get("quota_caps", {})) if kind == "quota" else True
        return in_team, in_scope
    except Exception:  # noqa: BLE001
        return False, False


def cap_grant_alive(eid: Any, granter: int | None, group: str, tool: str, depth: int = 0,
                    target: int | None = None) -> bool:
    """一条上级 / 管理员下发的能力行此刻还算不算数（设的值另 AND）：授予人账号在用，且
    （授予人仍是范围包含这一项的管理员、**这个人此刻仍在他的范围里**）或（**这个人此刻仍在授予人团队里**、授予人此刻自己能用这个工具）。
    总闸关 → 不算。原来不看对象：人调出管理员范围后，管理员给他开的能力照样生效（收回管理员前做过的设置也一样）。
    target 不给 = 只核授予人（给授予人自己追上一级时用不到对象）。"""
    if granter is None or not policy_on() or account_disabled(granter):
        return False
    if target is not None:
        in_team, in_scope = target_under(eid, granter, target, "cap", group)
        if in_scope:
            return True
        return in_team and granter_can_tool(eid, granter, tool, depth)
    adm = admin_row(int(eid) if eid is not None else None, int(granter))
    if adm is not None and group in adm["scope"].get("cap_groups", []):
        return True
    return granter_can_tool(eid, granter, tool, depth)


def quota_grant_cap(eid: int, granter: int | None, item: str, depth: int = 0, target: int | None = None) -> float:
    """一条上级 / 管理员下发的额度行此刻的上限：max(管理员上限, 授予人此刻自己的额度)；都没有 / 停用 = 0。
    给了 target → 管理员上限只在这个人此刻仍在范围里时算、授予人自己的额度只在他仍是这个人的上级时算（同 quota_policy._grant_cap）。"""
    if granter is None or account_disabled(granter):
        return 0.0
    in_team, in_scope = (True, True) if target is None else target_under(eid, granter, target, "quota", item)
    cap = -1.0
    adm = admin_row(eid, int(granter))
    if in_scope and adm is not None and item in adm["scope"].get("quota_caps", {}):
        cap = float(adm["scope"]["quota_caps"][item])
    if in_team:
        try:
            from poc_pharma.shared import quota_policy
            g = quota_policy.detail(int(granter), item, eid=int(eid), _depth=depth + 1)
            if g is not None:
                cap = max(cap, float(g["limit"]))
        except Exception:  # noqa: BLE001
            pass
    return max(cap, 0.0)


# ── 写之前的权限核对（main·异步·读最新组织数据）─────────────────────────────────────────────
async def _fresh_snap(eid: int) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    from poc_pharma.shared import org
    try:
        async with db_client.get_connection() as conn:
            await org.ensure(conn)
            return await org.load_snap(conn, eid)
    except Exception as exc:  # noqa: BLE001
        print(f"[org-grants] 读组织架构失败: {type(exc).__name__}")
        return None


async def authority(user: dict[str, Any], target_uid: int | None = None) -> dict[str, Any]:
    """这个人现在能以什么身份下发（老板 / 管理员 / 上级）。target_uid 给了 → 再看对这个人有没有权。
    返回 {"boss", "admin": 管理员行|None, "superior": 开关开着且有团队, "switch", "team": set, "admin_ok", "superior_ok",
          "snap"}。不抛。"""
    out: dict[str, Any] = {"boss": user.get("role") == "boss", "admin": None, "superior": False, "switch": False,
                           "team": set(), "admin_ok": False, "superior_ok": False, "snap": None}
    eid = user.get("enterprise_id")
    uid = user.get("user_id")
    if eid is None or uid is None or not policy_on():
        return out
    await maybe_refresh()
    snap = await _fresh_snap(int(eid))
    out["snap"] = snap
    out["admin"] = admin_row(int(eid), int(uid))
    if snap:
        from poc_pharma.shared import org
        out["switch"] = bool((snap.get("settings") or {}).get("superiors_can_grant"))
        pid = snap["uid_pid"].get(int(uid))
        if pid is not None and org.counts_in_chain(snap, pid):
            out["team"] = {int(snap["people"][x]["user_id"]) for x in org.team_of(snap, pid)
                           if org.counts_in_chain(snap, x)}
        out["superior"] = bool(out["switch"] and out["team"])
    if target_uid is not None:
        out["admin_ok"] = bool(out["admin"] and uid_in_scope(snap, out["admin"]["scope"], int(target_uid)))
        out["superior_ok"] = bool(out["superior"] and int(target_uid) in out["team"])
    return out


def can_enter(user: dict[str, Any]) -> bool:
    """「下发」页的门（同步·只读缓存）：老板；或总闸开着时的管理员 / 打开了开关且有团队的上级。"""
    if user.get("role") == "boss":
        return True
    eid, uid = user.get("enterprise_id"), user.get("user_id")
    if eid is None or uid is None or not policy_on():
        return False
    if admin_row(int(eid), int(uid)) is not None:
        return True
    try:
        from poc_pharma.shared import org
        snap = org._snap_for(int(eid))
        if not snap or not bool((snap.get("settings") or {}).get("superiors_can_grant")):
            return False
        return bool(org.team_user_ids(int(uid), int(eid)))
    except Exception:  # noqa: BLE001
        return False


async def _target(eid: int, target_uid: int) -> dict[str, Any]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(SQL_USER_ONE, int(target_uid))
    if not row or row["enterprise_id"] is None or int(row["enterprise_id"]) != int(eid):
        raise GrantError("no_user", 404)
    return dict(row)


async def check_capability_grant(user: dict[str, Any], target_uid: int, group: str, allowed: bool | None) -> int:
    """上级 / 管理员给某人设个人级能力之前核一遍（第 10 节）。通过 → 返回要写进 granted_by_uid 的授予人账号；不行抛 GrantError。"""
    from poc_pharma.shared import capability_policy
    if group not in capability_policy.GROUPS:
        raise GrantError("bad_group")
    eid, uid = user.get("enterprise_id"), user.get("user_id")
    if eid is None:
        raise GrantError("no_enterprise")
    if uid is None:
        raise GrantError("not_allowed", 403)
    if not policy_on():
        raise GrantError("policy_off", 403)
    tgt = await _target(int(eid), int(target_uid))
    if str(tgt.get("role") or "") == "boss":
        raise GrantError("boss_target")
    if int(target_uid) == int(uid):
        raise GrantError("self_target", 403)
    await capability_policy.refresh()
    if boss_set_capability(int(eid), int(target_uid), group):
        raise GrantError("boss_lock", 403)
    a = await authority(user, int(target_uid))
    if a["admin_ok"]:
        if group not in a["admin"]["scope"].get("cap_groups", []):
            if not a["superior_ok"]:
                raise GrantError("cap_not_in_scope", 403)
        else:
            return int(uid)
    if a["superior_ok"]:
        if allowed is True and not granter_has_group(int(eid), int(uid), group):
            raise GrantError("not_own_cap", 403)
        return int(uid)
    if a["admin"] is not None:
        raise GrantError("not_in_scope", 403)
    if a["team"] and not a["switch"]:
        raise GrantError("switch_off", 403)
    if a["superior"]:
        raise GrantError("not_team", 403)
    raise GrantError("not_allowed", 403)


async def check_quota_grant(user: dict[str, Any], target_uid: int, item: str, limit: float | None) -> int:
    """上级 / 管理员给某人设个人额度之前核一遍。通过 → 授予人账号；不行抛 GrantError（超了「不能超过你自己的额度（¥X）」）。"""
    from poc_pharma.shared import quota_items, quota_policy
    if item not in quota_items.WIRED:
        raise GrantError(quota_policy.MSG["no_item"])
    eid, uid = user.get("enterprise_id"), user.get("user_id")
    if eid is None:
        raise GrantError("no_enterprise")
    if uid is None:
        raise GrantError("not_allowed", 403)
    if not policy_on():
        raise GrantError("policy_off", 403)
    tgt = await _target(int(eid), int(target_uid))
    if str(tgt.get("role") or "") == "boss":
        raise GrantError("boss_target")
    if int(target_uid) == int(uid):
        raise GrantError("self_target", 403)
    await quota_policy.refresh()
    if boss_set_quota(int(eid), int(target_uid), item):
        raise GrantError("boss_lock", 403)
    a = await authority(user, int(target_uid))
    errs: list[GrantError] = []
    if a["admin_ok"]:
        caps = a["admin"]["scope"].get("quota_caps", {})
        if item not in caps:
            errs.append(GrantError("quota_not_in_scope", 403))
        elif limit is not None and float(limit) > float(caps[item]) + 1e-9:
            errs.append(GrantError("over_admin_cap", 400, x=quota_items.fmt(item, float(caps[item]))))
        else:
            return int(uid)
    if a["superior_ok"]:
        if limit is None:
            return int(uid)
        own = quota_policy.effective(int(uid), item, eid=int(eid))
        if own is None:
            errs.append(GrantError("no_own_quota", 403))
        elif float(limit) > float(own) + 1e-9:
            errs.append(GrantError("over_own_quota", 400, x=quota_items.fmt(item, float(own))))
        else:
            return int(uid)
    if errs:
        raise errs[0]
    if a["admin"] is not None:
        raise GrantError("not_in_scope", 403)
    if a["team"] and not a["switch"]:
        raise GrantError("switch_off", 403)
    if a["superior"]:
        raise GrantError("not_team", 403)
    raise GrantError("not_allowed", 403)


def boss_set_capability(eid: int, target_uid: int, group: str) -> bool:
    """老板直接给这个人设过这一项能力（granted_by 空的个人行）→「老板设定」锁。同步·读缓存（调用方先 refresh）。"""
    from poc_pharma.shared import capability_policy
    key = ("user", str(int(target_uid)), group)
    pol = capability_policy._CACHE.get(int(eid)) or capability_policy._CACHE.get(eid) or {}
    return key in pol and key not in (capability_policy._GRANTED.get(int(eid)) or {})


def boss_set_quota(eid: int, target_uid: int, item: str) -> bool:
    from poc_pharma.shared import quota_policy
    got = (quota_policy._CACHE.get(int(eid)) or {}).get(("user", str(int(target_uid)), item))
    return got is not None and got[1] is None


async def set_capability(user: dict[str, Any], target_uid: int, group: str, allowed: bool | None) -> dict[str, Any]:
    """上级 / 管理员设个人级能力（核过权限再写·granted_by_uid=授予人）。allowed=None = 清掉这一条（回到老板设定 / 角色）。"""
    granter = await check_capability_grant(user, target_uid, group, allowed)
    from poc_pharma.shared import capability_policy
    eid = int(user["enterprise_id"])
    await capability_policy.set_rule(eid, f"user:{int(target_uid)}", group, allowed,
                                     by=f"uid:{int(granter)}", granted_by=granter)
    _log("grant_capability_set", eid, target=int(target_uid), group=group, allowed=allowed, by_uid=granter)
    return {"ok": True, "granted_by": granter}


async def set_quota(user: dict[str, Any], target_uid: int, item: str, limit: float | None) -> dict[str, Any]:
    from poc_pharma.shared import quota_policy
    eid = int(user["enterprise_id"])
    v = quota_policy._validate(item, limit)          # 先按额度项的上下限校验（与老板设同一套）
    granter = await check_quota_grant(user, target_uid, item, v)
    v2 = await quota_policy.set_limit(eid, f"user:{int(target_uid)}", item, v, by_uid=granter, granted_by=granter)
    _log("grant_quota_set", eid, target=int(target_uid), item=item, limit=v2, by_uid=granter)
    try:
        from poc_pharma.shared import approval_chain
        await approval_chain.after_org_change(eid)   # 额度变了：在途单谁能终审跟着变
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "limit": v2, "granted_by": granter}


# ── 管理员（只老板·再验身）──────────────────────────────────────────────────────────────
async def validate_scope(eid: int, scope: dict[str, Any]) -> dict[str, Any]:
    sc = norm_scope(scope if isinstance(scope, dict) else {})
    raw_caps = scope.get("quota_caps") if isinstance(scope, dict) else None
    if isinstance(raw_caps, dict):
        from poc_pharma.shared import quota_items, quota_policy
        for k, v in raw_caps.items():
            if k not in quota_items.WIRED:
                raise GrantError("bad_scope")
            try:
                quota_policy._validate(k, v)
            except quota_policy.QuotaError as exc:
                raise GrantError(exc.message) from None
    snap = await _fresh_snap(int(eid))
    if snap is not None:
        from poc_pharma.shared import org
        for d in sc["dept_ids"]:
            if not org.active_dept(snap, d):
                raise GrantError("bad_scope")
    return sc


async def assign_admin(eid: int, by_uid: int | None, user_id: int, scope: dict[str, Any]) -> dict[str, Any]:
    tgt = await _target(int(eid), int(user_id))
    if str(tgt.get("role") or "") == "boss":
        raise GrantError("admin_boss")
    if str(tgt.get("status") or "") == "disabled":
        raise GrantError("admin_disabled")
    sc = await validate_scope(int(eid), scope)
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        await conn.execute(SQL_ADMIN_UPSERT, int(eid), int(user_id), json.dumps(sc, ensure_ascii=False),
                           int(by_uid) if by_uid is not None else 0)
    await bump()
    _log("org_admin_set", eid, user_id=int(user_id), by_uid=by_uid, depts=len(sc["dept_ids"]),
         cap_groups=len(sc["cap_groups"]), quota_items=len(sc["quota_caps"]),
         can_edit_org=sc["can_edit_org"], can_import=sc["can_import"])
    return {"ok": True, "user_id": int(user_id), "scope": sc}


async def revoke_admin(eid: int, by_uid: int | None, user_id: int, *, reason: str = "manual") -> bool:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        st = await conn.execute(SQL_ADMIN_REVOKE, int(eid), int(user_id))
    changed = not str(st or "").endswith(" 0")
    if changed:
        await bump()
        _log("org_admin_revoked", eid, user_id=int(user_id), by_uid=by_uid, reason=reason)
    return changed


async def list_admins(eid: int) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        rows = await conn.fetch(SQL_ADMINS_OF, int(eid))
    out = []
    for r in rows:
        sc = _jload(r["scope"])
        out.append({"user_id": int(r["user_id"]), "name": name_of(int(r["user_id"])),
                    "scope": norm_scope(sc if isinstance(sc, dict) else {}),
                    "created_at": _iso(r["created_at"]), "revoked_at": _iso(r["revoked_at"]),
                    "active": r["revoked_at"] is None})
    return out


def _iso(v: Any) -> str:
    try:
        return v.isoformat() if v else ""
    except Exception:  # noqa: BLE001
        return str(v or "")


# ── 管理员编辑组织架构的范围核对（org_api 调·第 10 节「不能把人挪出自己的范围」）──────────────────
def check_dept_op(snap: dict[str, Any], scope: dict[str, Any], op: str, *, dept_id: int | None,
                  parent_id: int | None, head_person_id: int | None) -> None:
    inside = scope_depts(snap, scope)
    if op == "create":
        if parent_id is None or int(parent_id) not in inside:
            raise GrantError("org_scope_top" if parent_id is None else "org_scope_dept", 403)
        return
    if dept_id is None or int(dept_id) not in inside:
        raise GrantError("org_scope_dept", 403)
    if op == "move" and (parent_id is None or int(parent_id) not in inside):
        raise GrantError("org_scope_dept", 403)
    if op == "head" and head_person_id is not None and not person_in_scope(snap, scope, int(head_person_id)):
        raise GrantError("org_scope_person", 403)


def check_person_edit(snap: dict[str, Any], scope: dict[str, Any], actor_uid: int, fields: dict[str, Any], *,
                      person_id: int | None, user_id: int | None) -> None:
    """管理员改某人：这个人（改之前）在范围里、改之后部门也在范围里；不能改自己 / 老板；上级只能选范围里的人。"""
    pid = person_id
    if pid is None and user_id is not None:
        pid = snap["uid_pid"].get(int(user_id))
    if user_id is not None and int(user_id) == int(actor_uid):
        raise GrantError("org_scope_self", 403)
    if user_id is not None and int(user_id) in snap["boss_uids"]:
        raise GrantError("org_scope_boss", 403)
    if pid is not None:
        p = snap["people"].get(int(pid)) or {}
        if p.get("user_id") is not None and int(p["user_id"]) == int(actor_uid):
            raise GrantError("org_scope_self", 403)
        if p.get("user_id") is not None and int(p["user_id"]) in snap["boss_uids"]:
            raise GrantError("org_scope_boss", 403)
        if p and not person_in_scope(snap, scope, int(pid)):
            raise GrantError("org_scope_person", 403)
    # 认领还没进组织架构的账号（按账号新建一行 / 把占位对上一个账号）只给老板：管理员不能把范围外、甚至别的部门的人
    # 拉进自己范围、再给他下发能力额度（老板没看过这个人放在哪）
    if user_id is not None and int(user_id) not in snap["uid_pid"]:
        raise GrantError("org_scope_claim", 403)
    # 不能把自己设成别人的上级 / 第二上级（那等于管理员给自己加下属：审批要过他手、团队数据他能看）；原来就是他的不算改
    me = snap["uid_pid"].get(int(actor_uid))
    cur = snap["people"].get(int(pid)) if pid is not None else None
    for k in ("manager_person_id", "dotted_person_id"):
        v = fields.get(k)
        if v is not None and me is not None and int(v) == int(me) and (cur or {}).get(k) != me:
            raise GrantError("org_scope_self_manager", 403)
    inside = scope_depts(snap, scope)
    new_dept = fields.get("dept_id", "__keep__")
    if pid is None:
        # 新加进组织（占位或账号）：必须落在范围里的部门
        if new_dept == "__keep__" or new_dept is None or int(new_dept) not in inside:
            raise GrantError("org_scope_out", 403)
    elif new_dept != "__keep__" and (new_dept is None or int(new_dept) not in inside):
        raise GrantError("org_scope_out", 403)
    for k in ("manager_person_id", "dotted_person_id"):
        if k in fields and fields[k] is not None and not person_in_scope(snap, scope, int(fields[k])):
            raise GrantError("org_scope_manager", 403)


def import_scope_check(scope: dict[str, Any], actor_uid: int) -> Any:
    """管理员导入：生效前在内存里比对「改之前 / 改之后」——改到的人 / 部门全都要在范围里（改前改后都算），不能动自己与老板。"""
    def _check(snap: dict[str, Any], fin: dict[str, Any]) -> None:
        inside = scope_depts(snap, scope)
        cols = ("user_id", "display_name", "dept_id", "manager_person_id", "dotted_person_id", "title", "status")
        me = snap["uid_pid"].get(int(actor_uid))
        for pid, p in fin["people"].items():
            old = snap["people"].get(pid)
            if old is not None and all(old.get(c) == p.get(c) for c in cols):
                continue
            # 与手动改人同口径：认领还没进组织的账号只给老板；不能把自己设成别人的（第二）上级
            u_new = p.get("user_id")
            if u_new is not None and (old is None or old.get("user_id") != u_new) and int(u_new) not in snap["uid_pid"]:
                raise GrantError("org_scope_import", 403)
            for k in ("manager_person_id", "dotted_person_id"):
                if me is not None and p.get(k) is not None and int(p[k]) == int(me) and (old or {}).get(k) != me:
                    raise GrantError("org_scope_import", 403)
            for row in (old, p):
                if row is None:
                    continue
                u = row.get("user_id")
                if u is not None and (int(u) == int(actor_uid) or int(u) in snap["boss_uids"]):
                    raise GrantError("org_scope_import", 403)
                d = row.get("dept_id")
                if d is None or (int(d) > 0 and int(d) not in inside):
                    raise GrantError("org_scope_import", 403)
                if int(d) < 0 and not _new_dept_inside(fin, int(d), inside):   # 这次新建的部门：要挂在范围里
                    raise GrantError("org_scope_import", 403)
        for did, d in fin["depts"].items():
            old = snap["depts"].get(did)
            same = old is not None and all(old.get(c) == d.get(c) for c in ("name", "parent_id", "archived_at"))
            if same:
                continue
            if did > 0 and did not in inside:
                raise GrantError("org_scope_import", 403)
            if did < 0 and not _new_dept_inside(fin, did, inside):
                raise GrantError("org_scope_import", 403)
    return _check


def import_viewer(scope: dict[str, Any], actor_uid: int) -> Any:
    """管理员看导入（A）：只认他自己上传的批次；预览只留范围内的人和部门，范围外的只给人数（不出名字 /手机 / 邮箱）；看不见的
    变化有一条就整批拒。范围口径与 import_scope_check 同一套（scope_depts + 老板 / 自己不许动）。"""
    from poc_pharma.shared import org_import

    def _view(plan: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
        return org_import.scope_view(plan, snap, scope_depts(snap, scope),
                                     {int(u) for u in snap["boss_uids"]} | {int(actor_uid)})
    return org_import.Viewer(int(actor_uid), _view)


def _new_dept_inside(fin: dict[str, Any], did: int, inside: set[int]) -> bool:
    cur: int | None = did
    for _ in range(25):
        if cur is None:
            return False
        if cur > 0:
            return cur in inside
        par = (fin["depts"].get(cur) or {}).get("parent_id")
        cur = int(par) if par is not None else None
    return False


# ── 一键收回（只老板·再验身）/ 组织变了当场收回 / 删除账户 ─────────────────────────────────────────
async def revoke_all(eid: int, by_uid: int | None, kind: str, user_id: int) -> dict[str, int]:
    """granted_by=收回某人给出去的一切（他下发的能力 / 额度、他开的破例、他给出去的代批）；
    granted_to=收回某人身上的一切临时与下发（他身上的下发、给他开的破例、他当别人的代批人）；admin=收回某位管理员
    （他做过的设置保留，可再用 granted_by 一键清掉）。返回各类收回了几条。全部留痕。"""
    if kind not in ("granted_by", "granted_to", "admin"):
        raise GrantError("bad_kind")
    from poc_pharma.db import db_client
    from poc_pharma.shared import delegation, temp_exceptions
    out = {"capabilities": 0, "quotas": 0, "exceptions": 0, "delegations": 0, "admin": 0}
    uid = int(user_id)
    if kind == "admin":
        out["admin"] = int(await revoke_admin(eid, by_uid, uid, reason="manual"))
    else:
        async with db_client.get_connection() as conn:
            await ensure(conn)
            if kind == "granted_by":
                out["capabilities"] = _n(await conn.execute(SQL_CAP_DEL_BY, int(eid), uid))
                out["quotas"] = _n(await conn.execute(SQL_QUOTA_DEL_BY, int(eid), uid))
            else:
                out["capabilities"] = _n(await conn.execute(SQL_CAP_DEL_TO, int(eid), f"user:{uid}"))
                out["quotas"] = _n(await conn.execute(SQL_QUOTA_DEL_TO, int(eid), f"user:{uid}"))
        who = f"uid:{by_uid}" if by_uid else ""
        if kind == "granted_by":
            out["exceptions"] = await temp_exceptions.revoke_where(eid, by=who, granter=uid)
        else:
            out["exceptions"] = await temp_exceptions.revoke_where(eid, by=who, grantee=uid)
        if kind == "granted_by":
            out["delegations"] = await delegation.revoke_where(eid, by_uid, reason="bulk", delegator=uid)
            out["delegations"] += await delegation.revoke_where(eid, by_uid, reason="bulk", created_by=uid)
        else:
            out["delegations"] = await delegation.revoke_where(eid, by_uid, reason="bulk", delegate=uid)
    await bump()
    _log("org_revoke_" + kind, eid, user_id=uid, by_uid=by_uid, **out)
    try:
        from poc_pharma.shared import approval_chain
        await approval_chain.after_org_change(eid)
    except Exception:  # noqa: BLE001
        pass
    return out


def _n(status: Any) -> int:
    try:
        return int(str(status or "").rsplit(" ", 1)[-1])
    except ValueError:
        return 0


async def reconcile(eid: int | None, moved_uids: list[int] | None = None, *,
                    snap: dict[str, Any] | None = None) -> dict[str, int]:
    """组织 / 账号变了以后（main·approval_chain.after_org_change 调）：当场收回已经不成立的下发 / 代批 / 破例。
    - 下发的能力 / 额度行：授予人账号停用 / 离开，或（既不再是这个人的上级，也不再是范围包含他的管理员）→ 删掉；
    - 代批：委托人或代批人账号停用 / 离开 / 调岗（moved_uids）→ 收回；
    - 临时破例：被破例的人或授予人账号停用 / 离开 / 调岗 → 收回。
    总闸关 → 不动（关着时这些本来就都不算）。绝不抛。返回各类收回了几条。"""
    out = {"grants": 0, "delegations": 0, "exceptions": 0}
    if eid is None or not policy_on():
        return out
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import delegation, org, temp_exceptions
        await refresh()
        snap = snap if snap is not None else await _fresh_snap(int(eid))
        if snap is None:
            return out
        moved = {int(u) for u in moved_uids or []}

        def gone(u: int | None) -> str:
            if u is None:
                return "left"
            if int(u) in snap["disabled_uids"] or account_disabled(int(u)):
                return "disabled"
            pid = snap["uid_pid"].get(int(u))
            if pid is not None and (snap["people"].get(pid) or {}).get("status") == "left":
                return "left"
            return ""

        def team(u: int) -> set[int]:
            pid = snap["uid_pid"].get(int(u))
            if pid is None or not org.counts_in_chain(snap, pid):
                return set()
            return {int(snap["people"][x]["user_id"]) for x in org.team_of(snap, pid) if org.counts_in_chain(snap, x)}

        drop: list[tuple[str, str, str, int, str, Any]] = []    # (表, 对象, 项, 授予人, 原因, 开着与否 / 额度数)
        notes: list[dict[str, Any]] = []                         # 收回了什么 → grant_notice 告诉人（同删账户一套文案）
        async with db_client.get_connection() as conn:
            await ensure(conn)
            cap_rows = await conn.fetch(SQL_CAP_GRANTED_OF, int(eid))
            quota_rows = await conn.fetch(SQL_QUOTA_GRANTED_OF, int(eid))
            # 当过管理员的人（含已收回的）：他做过的设置不按组织关系自动删——第 10 节「收回管理员，他做过的设置保留，
            # 可另行一键清掉」；生效与否照判定时的动态收紧（不再是管理员 / 出了范围 → 当场不算数）
            ever_admin = {int(r["user_id"]) for r in await conn.fetch(SQL_ADMINS_OF, int(eid))} \
                if (cap_rows or quota_rows) else set()
            for table, rows, kcol in (("cap", cap_rows, "group_key"), ("quota", quota_rows, "item_key")):
                for r in rows:
                    g = int(r["granted_by_uid"])
                    kind, _, who = str(r["subject"]).partition(":")
                    if kind != "user" or not who.isdigit():
                        continue
                    target = int(who)
                    why = gone(g)
                    if not why and g not in ever_admin and target not in team(g):
                        why = "moved"         # 上级下发：他已经不是这个人的上级了（调岗 / 换上级 / 撤销导入）
                    if why:
                        drop.append((table, str(r["subject"]), str(r[kcol]), g, why,
                                     r["allowed"] if table == "cap" else r["limit_value"]))
            done: list[tuple[str, str, str, int, str, Any]] = []
            for item in drop:
                table, subject, key, g = item[0], item[1], item[2], item[3]
                got = await conn.fetchval(SQL_CAP_DEL_ROW if table == "cap" else SQL_QUOTA_DEL_ROW,
                                          int(eid), subject, key, int(g))
                if got is not None:
                    done.append(item)
            drop = done
        from poc_pharma.shared import grant_notice
        for table, subject, key, g, why, v in drop:
            _log("grant_revoked", eid, kind="capability" if table == "cap" else "quota", subject=subject, key=key,
                 granted_by=g, reason=why)
            it = grant_notice.cap_item(subject, key, v, g, why) if table == "cap" \
                else grant_notice.quota_item(subject, key, v, g, why)
            if it:
                notes.append(it)
        out["grants"] = len(drop)
        # 代批 / 临时破例
        for d in list(_S["deleg"].get(int(eid)) or []):
            wa, wb = gone(d["delegator_uid"]), gone(d["delegate_uid"])
            why = wa or wb
            if not why and (d["delegator_uid"] in moved or d["delegate_uid"] in moved):
                why = "moved"
            if why:
                n = await delegation.revoke_where(int(eid), None, reason=why, delegation_id=d["delegation_id"],
                                                  notify=False)
                out["delegations"] += n
                if n:
                    notes += grant_notice.delegation_items(d, wa, wb, moved=why == "moved")
        for rows in list(_S["exc"].values()):
            for e in rows:
                if int(e["enterprise_id"]) != int(eid) or e.get("revoked_at") is not None:
                    continue
                wg = gone(e["granter_uid"])
                why = gone(e["grantee_uid"]) or wg
                if not why and (e["grantee_uid"] in moved or e["granter_uid"] in moved):
                    why = "moved"
                if why:
                    n = await temp_exceptions.revoke_where(int(eid), reason=why, exception_id=e["exception_id"])
                    out["exceptions"] += n
                    if n and (wg or why == "moved"):        # 被破例的人自己不在了 → 不用告诉他
                        it = grant_notice.exception_item(e, wg or "moved")
                        if it:
                            notes.append(it)
        if any(out.values()):
            await bump()
        if notes:   # 收回时告诉失去的人 + 老板 / 此刻的上级汇总，并提醒如还需要就重新开一遍
            await grant_notice.send(int(eid), notes, cause="org_change", snap=snap)
    except Exception as exc:  # noqa: BLE001
        print(f"[org-grants] 组织变动后的收回失败(忽略): {type(exc).__name__}")
    return out


async def reconcile_all() -> int:
    """每家有 数据（或下发行）的企业都核一遍（每小时巡检兜底）。绝不抛。"""
    n = 0
    try:
        from poc_pharma.shared import capability_policy, quota_policy
        await refresh()
        ents = set(_S["deleg"]) | set(_S["admins"]) | {int(e["enterprise_id"]) for rows in _S["exc"].values()
                                                        for e in rows}
        ents |= {int(e) for e in capability_policy._GRANTED if e is not None}
        ents |= {int(e) for e, pol in quota_policy._CACHE.items() if any(v[1] is not None for v in pol.values())}
        for e in sorted(ents):
            r = await reconcile(e)
            n += sum(r.values())
    except Exception as exc:  # noqa: BLE001
        print(f"[org-grants] 全量核对失败(忽略): {type(exc).__name__}")
    return n


async def forget_user(uid: int, *, name: str = "") -> dict[str, int]:
    """删除账户时（account_lifecycle）：这个人的个人额度行删掉、他给别人下发的能力 / 额度删掉、代批（当委托人 / 代批人）标收
    回、临时破例（被破例 / 授予）收回、管理员授权收回。fail-soft，返回各类几条。A：收回之后告诉人——每个失去东西的人一
    条「某某开给你的「X」已收回（他的账户已删除）；如还需要，请找上级或老板重新开」，老板（与失去东西的人此刻的上级）
    一条汇总逐项列明（grant_notice）。name = 去标识之前的姓名（调用方先记下）。"""
    out = {"quotas": 0, "granted": 0, "delegations": 0, "exceptions": 0, "admin": 0}
    from poc_pharma.db import db_client
    from poc_pharma.shared import delegation, grant_notice, temp_exceptions
    u = int(uid)
    eid = None
    cap_rows: list[Any] = []
    quota_rows: list[Any] = []
    deleg_rows: list[dict[str, Any]] = []
    exc_rows: list[dict[str, Any]] = []
    try:
        async with db_client.get_connection() as conn:
            await ensure(conn)
            eid = await conn.fetchval(SQL_USER_ENT, u)
            out["quotas"] = _n(await conn.execute(SQL_QUOTA_DEL_USER_ALL, f"user:{u}"))
            cap_rows = list(await conn.fetch(SQL_CAP_DEL_BY_ALL, u))
            quota_rows = list(await conn.fetch(SQL_QUOTA_DEL_BY_ALL, u))
            out["granted"] = len(cap_rows) + len(quota_rows)
            out["admin"] = _n(await conn.execute(SQL_ADMIN_REVOKE_ALL, u))
    except Exception as exc:  # noqa: BLE001
        print(f"[org-grants] 删账户清理失败(忽略): {type(exc).__name__}")
    try:
        deleg_rows = await delegation.forget_user_rows(u)
        out["delegations"] = len(deleg_rows)
    except Exception:  # noqa: BLE001
        pass
    try:
        exc_rows = await temp_exceptions.forget_user_rows(u)
        out["exceptions"] = len(exc_rows)
    except Exception:  # noqa: BLE001
        pass
    await bump()
    _log("org_phase4_forget_user", eid, user_id=u, **out)
    if eid is None:   # 账号行读不到企业：从收回的行里认
        eid = next((r["enterprise_id"] for r in [*cap_rows, *quota_rows, *deleg_rows, *exc_rows]
                    if r["enterprise_id"] is not None), None)
    try:
        items = grant_notice.deletion_items(u, cap_rows, quota_rows, deleg_rows, exc_rows)
        await grant_notice.send(int(eid) if eid is not None else None, items, cause="deleted", subject_uid=u,
                                subject_name=str(name or ""), admin_revoked=out["admin"] > 0)
    except Exception:  # noqa: BLE001
        pass
    return out
