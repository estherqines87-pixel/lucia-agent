"""额度·组织架构：某人某一项能自己办多大。

（模块名用 quota_policy 而不是设计稿写的 quota：shared/quota.py 早被「员工每日调用额度」空壳占了——两件不相干的事。）

**有数据才生效**（设计原则 1）：这家企业一行额度都没设 / 应急总闸 FF_ORG_POLICY=0 / 认不出企业 / 认不出人 → 一律「不适用」，
调用方走原来的代码路径（金额线 ¥50,000 走老板、经理改价一律审批……逐字段同原来）。

某人某项的有效额度（`effective` / `detail`·同步零 IO·只读进程缓存），按第 5.3 节顺序：
1. 老板 → 不限（但永不下放的事仍只认老板本人·第 5.4 节——那几处根本不接额度）；
2. 本对话临时破例（shared/temp_exceptions）→ 取 max(下面算出的额度, 破例值)，破例值本身 ≤ 授予人此刻的有效额度；只认会
   话号 + 被破例的人本人、没过期没收回没用完；**没有底子额度时破例只放宽不收紧**（check 里超了破例值 = 不适用）；
3. 老板对此人设的个人额度（granted_by_uid 空）→ 这个数；
4. 管理员 / 上级对此人设的个人额度（granted_by_uid 不空·起有入口 shared/org_grants）→min(这个数, max(管理员范围给的上
   限, 授予人此刻的有效额度))，授予人被调低 / 停用当场跟着收紧（都没有 = 0）；授予人离开 / 调岗 / 下属被调走在组织一变
   时当场删行（org_grants.reconcile）；
5. 老板设的角色额度 → 这个数；
6. 都没有 → None（这一项对此人不生效）。
客情单笔另与系统硬顶 COFFEE_MAX_CNY 取较小值（只能更低）。

一次判定 `check(item, value)`：不适用 / 放行（value ≤ 额度）/ 需要审批（带 measure={"item","value"}，调用方建单）。

授权源唯一化：额度只认库里老板再验身后写进去的行（quota_api `_boss_only_stepup`），永不从对话文本推断。
多租户：每行带企业号；人也按企业认（A 企业的额度永远不作用于 B 企业）。
缓存与刷新：与 capability_policy / org 同一套——改完跳缓存库 `capability:ver`，各进程 `maybe_refresh()` 3 秒内重读；
读不到库保留旧缓存（绝不因一次抖动把大家全放开或全锁死）。
"""
from __future__ import annotations

import math
import time
from typing import Any

from poc_pharma.shared import quota_items as qi

NA = "not_applicable"
PASS = "pass"
OVER = "needs_approval"
MAX_GRANT_DEPTH = 5                 # 下发套下发最多认几层（再深当 0·脏数据也不死循环）
_VER_KEY = "capability:ver"         # 与 capability_policy / org 同一个版本号
_CHECK_EVERY = 3.0
ROLES: tuple[str, ...] = ("manager", "sales", "ops", "default")   # 与能力权限同一组角色（老板不限）
ROLE_CN = {"manager": "经理", "sales": "销售", "ops": "运营", "default": "只读"}

# 给人看的话（中文原文·前端按英 / 马词典翻译·锁 test_quota_1112）
MSG: dict[str, str] = {
    "no_item": "没有这项额度",
    "bad_subject": "设置对象不对",
    "bad_role": "角色只能是经理 / 销售 / 运营 / 只读",
    "bad_number": "额度要填一个不小于 0 的数",
    "too_big": "额度不能超过 {x}",
    "gift_cap": "客情单笔不能超过系统上限（{x}）",
    "no_user": "没有这位员工，或不属于贵司",
    "boss_unlimited": "老板不受额度限制，不用单独设置",
    "no_enterprise": "当前账号未绑定企业",
}


class QuotaError(Exception):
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


# ── 表结构（三保险：迁移 0033 / schema.sql / 这里同一份·锁 test_quota_1112）────────────────────
_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS quota_policy ("
    " enterprise_id INTEGER NOT NULL,"
    " subject TEXT NOT NULL,"
    " item_key VARCHAR(32) NOT NULL,"
    " limit_value NUMERIC(14,4) NOT NULL,"
    " granted_by_uid BIGINT,"
    " updated_by VARCHAR(80) NOT NULL DEFAULT '',"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " PRIMARY KEY (enterprise_id, subject, item_key))",
)
TABLES = ("quota_policy",)

# ── SQL（集中在这里：测试的内存替身按这些常量认语句）──────────────────────────────────────────
SQL_ALL = "SELECT enterprise_id, subject, item_key, limit_value, granted_by_uid FROM quota_policy"
SQL_USERS_IN = ("SELECT user_id, enterprise_id, role, status, feishu_open_id FROM app_users "
                "WHERE enterprise_id = ANY($1::int[])")
SQL_WECOM_IN = ("SELECT user_id, wecom_userid FROM app_users WHERE enterprise_id = ANY($1::int[]) "
                "AND COALESCE(wecom_userid, '') <> ''")
SQL_UPSERT = ("INSERT INTO quota_policy(enterprise_id, subject, item_key, limit_value, granted_by_uid, updated_by) "
              "VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT (enterprise_id, subject, item_key) DO UPDATE "
              "SET limit_value=EXCLUDED.limit_value, granted_by_uid=EXCLUDED.granted_by_uid, "
              "updated_by=EXCLUDED.updated_by, updated_at=now()")
SQL_DELETE = "DELETE FROM quota_policy WHERE enterprise_id=$1 AND subject=$2 AND item_key=$3"
SQL_USER_OF = "SELECT user_id, name, role, status FROM app_users WHERE user_id=$1 AND enterprise_id=$2"

_READY: dict[str, bool] = {"ok": False}
# 进程内缓存：{企业号: {("role"|"user", 角色或账号, 额度项): (额度, 授予人账号|None)}}
_CACHE: dict[int, dict[tuple[str, str, str], tuple[float, int | None]]] = {}
# 有额度的企业里的账号：账号 → {"eid", "role", "status"}；飞书 open_id / wecom:成员号 → 账号
_USERS: dict[int, dict[str, Any]] = {}
_IDS: dict[str, int] = {}
_VER: dict[str, Any] = {"ver": None, "checked": 0.0, "loaded": 0.0}


def policy_on() -> bool:
    """应急总闸 FF_ORG_POLICY（与组织架构同一个·默认开）：关了 = 额度全部不适用，数据保留。"""
    try:
        from poc_pharma.shared import org
        return org.policy_on()
    except Exception:  # noqa: BLE001
        return False


async def ensure(conn: Any) -> None:
    if _READY["ok"]:
        return
    from poc_pharma.shared import ddl_guard  # 排队 + 逐句（语句不变）
    await ddl_guard.run(conn, _DDL, label="额度")
    _READY["ok"] = True


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# ── 缓存与刷新 ──────────────────────────────────────────────────────────────────────────
async def refresh() -> int:
    """载入全部企业的额度 + 这些企业的账号（角色 / 停用 / 飞书与企业微信身份）。读失败保留旧缓存，返回 -1。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            rows = await conn.fetch(SQL_ALL)
            new: dict[int, dict[tuple[str, str, str], tuple[float, int | None]]] = {}
            for r in rows:
                kind, _, who = str(r["subject"]).partition(":")
                v = _num(r["limit_value"])
                if kind not in ("role", "user") or not who or r["item_key"] not in qi.WIRED or v is None:
                    continue
                g = r["granted_by_uid"]
                new.setdefault(int(r["enterprise_id"]), {})[(kind, who, str(r["item_key"]))] = (
                    v, int(g) if g is not None else None)
            users: dict[int, dict[str, Any]] = {}
            ids: dict[str, int] = {}
            if new:
                for u in await conn.fetch(SQL_USERS_IN, sorted(new)):
                    uid = int(u["user_id"])
                    users[uid] = {"eid": int(u["enterprise_id"]) if u["enterprise_id"] is not None else None,
                                  "role": str(u["role"] or ""), "status": str(u["status"] or "")}
                    if u["feishu_open_id"]:
                        ids[str(u["feishu_open_id"])] = uid
                try:   # 老库没有企业微信那一列：跳过（飞书 / 网页身份照常）
                    for w in await conn.fetch(SQL_WECOM_IN, sorted(new)):
                        ids[f"wecom:{w['wecom_userid']}"] = int(w["user_id"])
                except Exception:  # noqa: BLE001
                    pass
        _CACHE.clear()
        _CACHE.update(new)
        _USERS.clear()
        _USERS.update(users)
        _IDS.clear()
        _IDS.update(ids)
        _VER["loaded"] = time.time()
        return sum(len(v) for v in new.values())
    except Exception as exc:  # noqa: BLE001
        print(f"[quota] 额度刷新失败(保留旧缓存): {type(exc).__name__}")
        return -1


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def maybe_refresh() -> None:
    """每 3 秒最多看一次缓存库版本号，变了才重载（老板改完几秒内各进程生效）。"""
    now = time.time()
    if now - float(_VER["checked"]) < _CHECK_EVERY:
        return
    _VER["checked"] = now
    try:
        v = await (await _redis()).get(_VER_KEY)
    except Exception:  # noqa: BLE001
        return
    if v != _VER["ver"] or not _VER["loaded"]:
        if await refresh() >= 0:   # 刷新失败不记版本号：下一次再试
            _VER["ver"] = v


async def bump() -> None:
    """改完：本进程立刻重读，再跳版本号让其它进程几秒内跟上。"""
    await refresh()
    try:
        await (await _redis()).incr(_VER_KEY)
    except Exception:  # noqa: BLE001
        pass


# ── 判定（同步·零 IO）──────────────────────────────────────────────────────────────────────
def _eid_now(subject_key: str = "") -> int | None:
    """这次按哪家企业：与 capability_policy._eid_now 同口径（请求上下文企业号 > 单租户唯一一家 >
    中央多租户只认能说清归属的会话号）。认不出 → None（不套任何企业的额度）。"""
    try:
        from poc_pharma.shared.runtime_flags import _current_eid
        eid = _current_eid.get()
    except Exception:  # noqa: BLE001
        eid = None
    if eid is not None:
        return int(eid)
    try:
        from poc_pharma.shared import tenant
        multi = tenant.is_multi_tenant_sync()
    except Exception:  # noqa: BLE001
        return None
    if not multi:
        return next(iter(_CACHE)) if len(_CACHE) == 1 else None
    try:
        from poc_pharma.shared import capability_policy
        got = capability_policy._multi_tenant_eid(subject_key)
    except Exception:  # noqa: BLE001
        return None
    return int(got) if got is not None else None


def active(eid: int | None = None, subject_key: str = "") -> bool:
    """这家企业设过额度没有（总闸关 = 没有）。调用方据此决定要不要多算一个数（没设 = 一句库都不多读）。"""
    if not policy_on():
        return False
    e = eid if eid is not None else _eid_now(subject_key)
    return e is not None and bool(_CACHE.get(int(e)))


def detail(uid: int | None, item: str, chat_id: str | None = None, *, eid: int | None = None,
           role: str | None = None, _depth: int = 0) -> dict[str, Any] | None:
    """某人某项的有效额度与来源：{"limit": 数, "source": boss|user|granted|role|exception, "granted_by": 账号|None}；这一项对
    此人不生效 → None。chat_id 给了→ 再看本对话的临时破例：取 max(底子额度, 破例值)。"""
    if item not in qi.WIRED or uid is None or not policy_on():
        return None
    e = eid if eid is not None else _eid_now()
    if e is None:
        return None
    base = _detail_base(int(uid), item, int(e), role, _depth)
    if chat_id and _depth == 0:
        x = _exception_value(int(e), int(uid), item, chat_id)
        if x is not None and (base is None or (base["source"] != "boss" and x[0] > float(base["limit"]))):
            return {"limit": x[0], "source": "exception", "granted_by": int(x[1]["granter_uid"]),
                    "exception_id": int(x[1]["exception_id"])}
    return base


def _exception_value(eid: int, uid: int, item: str, chat_id: str | None) -> tuple[float, dict[str, Any]] | None:
    """本对话给这个人开的额度类临时破例：(破例值·已按授予人此刻的额度收紧, 破例行)。没有 → None。同步零 IO。"""
    if not chat_id:
        return None
    try:
        from poc_pharma.shared import temp_exceptions
        return temp_exceptions.quota_row(eid, uid, item, chat_id)
    except Exception:  # noqa: BLE001
        return None


def _detail_base(uid: int, item: str, e: int, role: str | None, _depth: int) -> dict[str, Any] | None:
    pol = _CACHE.get(int(e))
    if not pol:
        return None
    u = _USERS.get(int(uid))
    if u is None or u.get("eid") != int(e) or u.get("status") == "disabled":
        return None                   # 别家企业的人 / 认不出 / 已停用：不套本企业任何额度
    r = role or str(u.get("role") or "")
    if r == "boss":
        return {"limit": math.inf, "source": "boss", "granted_by": None}
    out: dict[str, Any] | None = None
    got = pol.get(("user", str(int(uid)), item))
    if got is not None:
        v, granter = got
        if granter is None:
            out = {"limit": v, "source": "user", "granted_by": None}
        else:
            cap = 0.0
            if _depth < MAX_GRANT_DEPTH and int(granter) != int(uid):
                cap = _grant_cap(int(e), int(granter), item, _depth, target=int(uid))
            out = {"limit": min(v, cap), "source": "granted", "granted_by": int(granter)}
    else:
        rv = pol.get(("role", r, item))
        if rv is not None:
            out = {"limit": rv[0], "source": "role", "granted_by": None}
    if out is not None and item == "gift_spend":
        out["limit"] = min(float(out["limit"]), qi.gift_cap())
    return out


def _grant_cap(e: int, granter: int, item: str, _depth: int, *, target: int | None = None) -> float:
    """下发行的上限：授予人此刻的额度（原样）；起授予人若是范围包含这一项的管理员，再和老板划的上限取较大。给了 target（被下
    发的人）→ 再核「这个人此刻还在授予人手下」：上级那条（授予人自己的额度）只在他此刻仍是这个人的上级时算，管理员那条
    （老板划的上限）只在这个人此刻仍在管理员范围里时算；都不在 → 0（这条下发当场不算数·数据保留）。原来不看对象：人调
    出管理员范围后，管理员给他下发的额度照样生效。"""
    try:
        from poc_pharma.shared import org_grants
        if target is not None and org_grants.policy_on():
            in_team, in_scope = org_grants.target_under(int(e), int(granter), int(target), "quota", item)
        else:
            in_team, in_scope = True, True
    except Exception:  # noqa: BLE001 - 判不了 = 这条下发不算数（宁严）
        return 0.0
    cap = 0.0
    if in_team:
        g = detail(int(granter), item, eid=int(e), _depth=_depth + 1)
        cap = float(g["limit"]) if g is not None else 0.0
    if in_scope:
        try:
            if org_grants._S["admins"]:
                adm = org_grants.admin_row(int(e), int(granter))
                if adm is not None and item in adm["scope"].get("quota_caps", {}):
                    cap = max(cap, float(adm["scope"]["quota_caps"][item]))
        except Exception:  # noqa: BLE001
            pass
    return cap


def effective(uid: int | None, item: str, chat_id: str | None = None, *, eid: int | None = None,
              role: str | None = None) -> float | None:
    """某人某项的有效额度（老板 = math.inf 不限）；这一项对此人不生效 → None。同步·零 IO。"""
    d = detail(uid, item, chat_id, eid=eid, role=role)
    return None if d is None else float(d["limit"])


def current() -> tuple[int | None, str, str]:
    """本次请求的发起人：(账号, 角色, 身份键)。系统调用 / 海外陌生人只读身份 / 认不出账号 → 账号为 None。"""
    try:
        from poc_pharma.shared import rbac
        key = rbac.subject_key()
        if not key or rbac.is_stranger_readonly(key):
            return None, "", key or ""
        role = rbac.role_of(key)
    except Exception:  # noqa: BLE001
        return None, "", ""
    uid: int | None = None
    if key.startswith("web:"):
        try:
            uid = int(key[4:])
        except ValueError:
            uid = None
    else:
        uid = _IDS.get(key)
        if uid is None:   # 本企业没设额度、只有临时破例时，飞书 / 企业微信身份按 缓存认人
            try:
                from poc_pharma.shared import org_grants
                uid = org_grants.uid_of_key(key) if org_grants._S["exc"] else None
            except Exception:  # noqa: BLE001
                uid = None
    return uid, role, key


def check(item: str, value: Any, *, uid: int | None = None, role: str | None = None, eid: int | None = None,
          chat_id: str | None = None) -> dict[str, Any]:
    """一次额度判定。不传 uid = 本次请求的发起人。返回
    {"status": not_applicable|pass|needs_approval, "item", "value", "limit", "source", "measure": {"item","value"}}——
    不适用 = 调用方走原来的路；放行 = 额度内照办；需要审批 = 调用方建单（单子带 measure）。"""
    v = _num(value)
    out: dict[str, Any] = {"status": NA, "item": item, "value": v, "limit": None, "source": None,
                           "measure": {"item": item, "value": round(v, 4) if v is not None else None}}
    exc_possible = bool(chat_id) and _exc_any(chat_id)
    if item not in qi.WIRED or v is None or not policy_on() or not (_CACHE or exc_possible):
        return out
    key = ""
    if uid is None:
        uid, role0, key = current()
        role = role or role0
    if uid is None:
        return out
    e = eid if eid is not None else _eid_now(key)
    if e is None and exc_possible:
        e = _exc_eid(int(uid))
    if e is None or not (_CACHE.get(int(e)) or exc_possible):
        return out
    d = detail(int(uid), item, None, eid=int(e), role=role) if _CACHE.get(int(e)) else None
    x = _exception_value(int(e), int(uid), item, chat_id) if exc_possible else None
    if d is not None and v <= float(d["limit"]):
        x = None    # 底子额度本来就够：按普通放行（不带破例行·不占「只用 1 次」那一次）
    if x is not None and (d is None or (d["source"] != "boss" and x[0] > float(d["limit"]))):
        # 临时破例：有效额度 = max(底子额度, 破例值)
        if v <= x[0]:
            out.update(limit=x[0], source="exception", status=PASS, exception=x[1])
            return out
        if d is None:
            return out          # 没有底子额度时破例只放宽不收紧：超了破例值 = 不适用（照原来的规则）
        out.update(limit=x[0], source="exception", status=OVER)
        return out
    if d is None:
        return out
    out.update(limit=float(d["limit"]), source=d["source"], status=PASS if v <= float(d["limit"]) else OVER)
    return out


def _exc_any(chat_id: str | None) -> bool:
    try:
        from poc_pharma.shared import org_grants
        return bool(chat_id) and bool(org_grants._S["exc"].get(str(chat_id)))
    except Exception:  # noqa: BLE001
        return False


def _exc_eid(uid: int) -> int | None:
    try:
        from poc_pharma.shared import org_grants
        u = org_grants._S["users"].get(int(uid))
        return int(u["eid"]) if u and u.get("eid") is not None else None
    except Exception:  # noqa: BLE001
        return None


def describe_source(item: str, d: dict[str, Any] | None) -> str:
    """「老板设定：单笔 ≤ ¥50,000」这类给人看的来源说明（额度内自动通过的单子 decided_by 用）。"""
    if not d or d.get("limit") is None or math.isinf(float(d["limit"])):
        return ""
    head = "上级设定" if str(d.get("source")) == "granted" else "老板设定"
    unit = "单笔" if item in ("deal_amount", "gift_spend") else qi.label(item)
    return f"{head}：{unit} ≤ {qi.fmt(item, float(d['limit']))}"


# ── 存取（只老板·再验身·由 quota_api 调）──────────────────────────────────────────────────────
def _validate(item: str, limit: Any) -> float | None:
    if item not in qi.WIRED:
        raise QuotaError("no_item")
    if limit is None:
        return None
    v = _num(limit)
    if v is None or v < 0:
        raise QuotaError("bad_number")
    top = qi.upper(item)
    if item == "gift_spend" and top is not None and v > top:
        raise QuotaError("gift_cap", x=qi.fmt(item, top))
    if top is not None and v > top:
        raise QuotaError("too_big", x=qi.fmt(item, top))
    return round(v, 4)


async def set_limit(eid: int, subject: str, item: str, limit: Any, by_uid: int | None = None,
                    granted_by: int | None = None) -> float | None:
    """subject='role:sales' 或 'user:123'；limit=None = 删掉这条（恢复「没设」）。granted_by：上级 / 管理员下发时 = 授予人账
    号（只许个人行·权限核对在 shared/org_grants）；老板设的不传（= NULL）。"""
    v = _validate(item, limit)
    if granted_by is not None and not str(subject or "").startswith("user:"):
        raise QuotaError("bad_subject")
    kind, _, who = str(subject or "").partition(":")
    if kind == "role":
        if who not in ROLES:
            raise QuotaError("bad_role")
    elif kind == "user":
        if not who.isdigit():
            raise QuotaError("bad_subject")
    else:
        raise QuotaError("bad_subject")
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        if v is None:
            await conn.execute(SQL_DELETE, int(eid), subject, item)
        else:
            await conn.execute(SQL_UPSERT, int(eid), subject, item, v, granted_by,
                               f"uid:{int(by_uid)}" if by_uid is not None else "")
    await bump()
    extra = {"granted_by": int(granted_by)} if granted_by is not None else {}
    _log("quota_set", int(eid), subject=subject, item=item, limit=v, by_uid=by_uid, **extra)
    return v


def _log(event: str, eid: int | None, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, enterprise_id=eid, **kw)
    except Exception:  # noqa: BLE001
        pass


async def view(eid: int) -> dict[str, Any]:
    """给界面：额度项清单 + 各角色额度 + 每个人的个人额度（含来源与此刻生效的数）+ 客情系统上限。"""
    await refresh()
    pol = _CACHE.get(int(eid), {})
    roles = {r: {k: pol[("role", r, k)][0] for k in qi.WIRED if ("role", r, k) in pol} for r in ROLES}
    people: dict[str, dict[str, Any]] = {}
    for (kind, who, k), (v, g) in pol.items():
        if kind != "user":
            continue
        d = detail(int(who), k, eid=int(eid)) if who.isdigit() else None
        people.setdefault(who, {})[k] = {"set": v, "granted_by": g,
                                         "effective": None if d is None else float(d["limit"]),
                                         "source": d["source"] if d else ("granted" if g is not None else "user")}
    items = [{"key": k, "name": qi.ITEMS[k]["name"], "unit": qi.ITEMS[k]["unit"], "desc": qi.ITEMS[k]["desc"],
              "max": qi.upper(k)} for k in qi.WIRED]
    return {"items": items, "roles": roles, "people": people, "role_names": dict(ROLE_CN),
            "gift_cap": qi.gift_cap(), "enabled": policy_on()}
