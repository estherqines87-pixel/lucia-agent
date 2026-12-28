"""组织架构：只是数据，不改任何判定。

多级部门 + 每人一个直属上级（主上级）+ 可选第二上级（虚线·只记录只展示）。老板在页面上点选，或上传管理后台
导出的表格（shared/org_import）；**不调任何一家的通讯录接口**。

的边界（硬规矩）：
- 只存、只看、只改组织数据；`rbac.can_use`、审批、风控、价格闸、审查员、注入防护、工具白名单**一行都不读这里**；
- 下面的判定类函数（上级链 / 团队成员）是给后续阶段准备的：同步、零 IO、只读进程内缓存；
  企业号推导与 `capability_policy._eid_now` 同口径，中央多租户认不出企业 → 什么都不返回；
- 应急总闸 `FF_ORG_POLICY`（默认开·env 置 0）：组织数据照存照改，判定类函数一律回到「没有组织架构」的结果
  （后续阶段的新判定据此全部走原来的路）。

缓存与刷新：与 `capability_policy` 同一套——改动后跳缓存库 `capability:ver`，各进程 `maybe_refresh()` 3 秒内重读；
读不到库保留旧缓存（绝不因一次抖动把大家全放开或全锁死）。

隐私：组织数据里**不存手机 / 邮箱明文**（只存 HMAC·见 org_import）；留痕只记编号与计数，不记手机邮箱。
"""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterable
from datetime import UTC
from typing import Any

MAX_DEPTH = 20                    # 上级链 / 部门树走多深就停（脏数据也绝不死循环）
STATUSES = ("active", "left")
SOURCES = ("manual", "feishu", "wecom", "dingtalk", "other")
ROUTE_MODES = ("stepwise", "direct")
NAME_MAX = 80
TITLE_MAX = 80
DEFAULT_SETTINGS: dict[str, Any] = {
    "route_mode": "stepwise", "step_timeout_h": 48, "self_quota_autopass": False,
    "superiors_can_grant": False, "superiors_can_delegate": False,
}
_LOCK_CLASS = 29112               # 事务级咨询锁的类号（同一企业的组织改动排队写·防两人同时改出循环）
_VER_KEY = "capability:ver"       # 与 capability_policy 同一个版本号（设计稿 4.6）
_CHECK_EVERY = 3.0

# 界面 / 接口直接给人看的话（中文原文；前端按英 / 马词典翻译·锁 test_org_phase1）
MSG: dict[str, str] = {
    "no_person": "组织里没有这个人",
    "no_user": "没有这位员工，或不属于贵司",
    "no_dept": "没有这个部门，或已撤销",
    "no_manager": "选的上级不在组织里",
    "self_manager": "不能把自己设成自己的上级",
    "boss_no_manager": "老板永远在最上面，不能设上级",
    "too_deep": "上级链超过 20 层，请先检查有没有设错",
    "dotted_same": "第二上级不能和主上级是同一个人",
    "dotted_self": "第二上级不能是自己",
    "boss_no_leave": "老板不能标成离开",
    "bad_status": "状态只能是在职或离开",
    "name_empty": "名字不能为空",
    "name_long": "名字太长了（最多 80 个字）",
    "title_long": "职务太长了（最多 80 个字）",
    "dept_dup": "同一级已经有叫这个名字的部门",
    "dept_self_parent": "部门不能挂在自己或自己的下级部门下面",
    "dept_has_children": "这个部门下面还有部门，请先撤销或移走下级部门",
    "dept_has_people": "这个部门里还有人，请先把他们调到别的部门",
    "bad_op": "不认识的操作",
    "user_linked": "这位员工已经在组织里了",
    "person_linked": "这个人已经对上了别的账号",
    "need_who": "请指定是哪一位",
    "bad_route": "审批方式只能是逐级或直达",
    "bad_timeout": "超时小时数要在 0 到 720 之间",
    "cycle": "{x} 的上级链里已经有 {y}，不能互为上级",
}


class OrgError(Exception):
    """可以直接给人看的业务错误（接口转 400 / 404 / 409）。"""

    def __init__(self, key: str, status: int = 400, **extra: Any) -> None:
        text = MSG.get(key, key)
        try:
            text = text.format(**{k: v for k, v in extra.items() if isinstance(v, (str, int))})
        except (KeyError, IndexError, ValueError):
            pass
        super().__init__(text)
        self.key = key
        self.status = status
        self.message = text
        self.extra = extra


# ── 表结构（三保险：迁移 0030 / schema.sql / 这里同一份·锁 test_org_phase1）──────────────────────
_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS org_departments ("
    " dept_id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER NOT NULL,"
    " name VARCHAR(80) NOT NULL,"
    " parent_id BIGINT REFERENCES org_departments(dept_id),"
    " head_person_id BIGINT,"
    " sort_no INTEGER NOT NULL DEFAULT 0,"
    " source VARCHAR(12) NOT NULL DEFAULT 'manual',"
    " ext_path TEXT NOT NULL DEFAULT '',"
    " archived_at TIMESTAMPTZ,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_org_dept_name"
    " ON org_departments (enterprise_id, COALESCE(parent_id, 0), name) WHERE archived_at IS NULL",
    "CREATE TABLE IF NOT EXISTS org_people ("
    " person_id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER NOT NULL,"
    " user_id BIGINT,"
    " display_name VARCHAR(80) NOT NULL DEFAULT '',"
    " dept_id BIGINT REFERENCES org_departments(dept_id),"
    " extra_dept_ids BIGINT[] NOT NULL DEFAULT '{}',"
    " manager_person_id BIGINT REFERENCES org_people(person_id),"
    " dotted_person_id BIGINT REFERENCES org_people(person_id),"
    " title VARCHAR(80) NOT NULL DEFAULT '',"
    " status VARCHAR(8) NOT NULL DEFAULT 'active',"
    " left_at TIMESTAMPTZ,"
    " ext_platform VARCHAR(12) NOT NULL DEFAULT '',"
    " ext_key_hash VARCHAR(64) NOT NULL DEFAULT '',"
    " match_hashes TEXT[] NOT NULL DEFAULT '{}',"
    " source VARCHAR(12) NOT NULL DEFAULT 'manual',"
    " updated_by VARCHAR(80) NOT NULL DEFAULT '',"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_org_people_user"
    " ON org_people (enterprise_id, user_id) WHERE user_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_org_people_mgr ON org_people (enterprise_id, manager_person_id)",
    "CREATE INDEX IF NOT EXISTS idx_org_people_dept ON org_people (enterprise_id, dept_id)",
    "CREATE TABLE IF NOT EXISTS org_settings ("
    " enterprise_id INTEGER PRIMARY KEY,"
    " route_mode VARCHAR(10) NOT NULL DEFAULT 'stepwise',"
    " step_timeout_h INTEGER NOT NULL DEFAULT 48,"
    " self_quota_autopass BOOLEAN NOT NULL DEFAULT FALSE,"
    " superiors_can_grant BOOLEAN NOT NULL DEFAULT FALSE,"
    " superiors_can_delegate BOOLEAN NOT NULL DEFAULT FALSE,"
    " updated_by VARCHAR(80) NOT NULL DEFAULT '',"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE TABLE IF NOT EXISTS org_import_batches ("
    " batch_id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER NOT NULL,"
    " platform VARCHAR(12) NOT NULL,"
    " filename_enc TEXT NOT NULL DEFAULT '',"
    " file_sha256 VARCHAR(64) NOT NULL,"
    " column_map JSONB NOT NULL,"
    " preview_enc TEXT NOT NULL DEFAULT '',"
    " summary JSONB NOT NULL DEFAULT '{}',"
    " before_enc TEXT NOT NULL DEFAULT '',"
    " status VARCHAR(10) NOT NULL DEFAULT 'preview',"
    " created_by_uid BIGINT,"
    " applied_by_uid BIGINT,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " applied_at TIMESTAMPTZ)",
    "CREATE INDEX IF NOT EXISTS idx_org_import_ent ON org_import_batches (enterprise_id, batch_id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_org_import_sha ON org_import_batches (enterprise_id, file_sha256)",
    "CREATE TABLE IF NOT EXISTS org_import_templates ("
    " enterprise_id INTEGER NOT NULL,"
    " platform VARCHAR(12) NOT NULL,"
    " column_map JSONB NOT NULL,"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " PRIMARY KEY (enterprise_id, platform))",
)
TABLES = ("org_departments", "org_people", "org_settings", "org_import_batches", "org_import_templates")

# ── SQL（集中在这里：测试的内存替身按这些常量认语句）──────────────────────────────────────────
DEPT_COLS = ("dept_id", "enterprise_id", "name", "parent_id", "head_person_id", "sort_no", "source",
             "ext_path", "archived_at")
PERSON_COLS = ("person_id", "enterprise_id", "user_id", "display_name", "dept_id", "extra_dept_ids",
               "manager_person_id", "dotted_person_id", "title", "status", "left_at", "ext_platform",
               "ext_key_hash", "match_hashes", "source", "updated_by")
SETTING_COLS = ("enterprise_id", "route_mode", "step_timeout_h", "self_quota_autopass",
                "superiors_can_grant", "superiors_can_delegate")
SQL_LOCK = f"SELECT pg_advisory_xact_lock({_LOCK_CLASS}, $1)"
SQL_DEPTS_OF = f"SELECT {', '.join(DEPT_COLS)} FROM org_departments WHERE enterprise_id=$1"
SQL_PEOPLE_OF = f"SELECT {', '.join(PERSON_COLS)} FROM org_people WHERE enterprise_id=$1"
SQL_SETTINGS_OF = f"SELECT {', '.join(SETTING_COLS)} FROM org_settings WHERE enterprise_id=$1"
SQL_ALL_DEPTS = f"SELECT {', '.join(DEPT_COLS)} FROM org_departments"
SQL_ALL_PEOPLE = f"SELECT {', '.join(PERSON_COLS)} FROM org_people"
SQL_ALL_SETTINGS = f"SELECT {', '.join(SETTING_COLS)} FROM org_settings"
SQL_USERS_OF = "SELECT user_id, name, role, status FROM app_users WHERE enterprise_id=$1"
SQL_USER_FLAGS = ("SELECT user_id, enterprise_id, role, status FROM app_users "
                  "WHERE role='boss' OR status='disabled'")
SQL_DEPT_INSERT = ("INSERT INTO org_departments(enterprise_id, name, parent_id, head_person_id, sort_no, source, "
                   "ext_path, archived_at) VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING dept_id")
SQL_DEPT_UPDATE = ("UPDATE org_departments SET name=$3, parent_id=$4, head_person_id=$5, sort_no=$6, source=$7, "
                   "ext_path=$8, archived_at=$9, updated_at=now() WHERE dept_id=$1 AND enterprise_id=$2")
SQL_DEPT_DELETE = "DELETE FROM org_departments WHERE dept_id=$1 AND enterprise_id=$2"
SQL_PERSON_INSERT = ("INSERT INTO org_people(enterprise_id, user_id, display_name, dept_id, extra_dept_ids, "
                     "manager_person_id, dotted_person_id, title, status, left_at, ext_platform, ext_key_hash, "
                     "match_hashes, source, updated_by) "
                     "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15) RETURNING person_id")
SQL_PERSON_UPDATE = ("UPDATE org_people SET user_id=$3, display_name=$4, dept_id=$5, extra_dept_ids=$6, "
                     "manager_person_id=$7, dotted_person_id=$8, title=$9, status=$10, left_at=$11, "
                     "ext_platform=$12, ext_key_hash=$13, match_hashes=$14, source=$15, updated_by=$16, "
                     "updated_at=now() WHERE person_id=$1 AND enterprise_id=$2")
SQL_PERSON_DELETE = "DELETE FROM org_people WHERE person_id=$1 AND enterprise_id=$2"
SQL_SETTINGS_UPSERT = ("INSERT INTO org_settings(enterprise_id, route_mode, step_timeout_h, self_quota_autopass, "
                       "superiors_can_grant, superiors_can_delegate, updated_by) VALUES($1,$2,$3,$4,$5,$6,$7) "
                       "ON CONFLICT (enterprise_id) DO UPDATE SET route_mode=EXCLUDED.route_mode, "
                       "step_timeout_h=EXCLUDED.step_timeout_h, self_quota_autopass=EXCLUDED.self_quota_autopass, "
                       "superiors_can_grant=EXCLUDED.superiors_can_grant, "
                       "superiors_can_delegate=EXCLUDED.superiors_can_delegate, "
                       "updated_by=EXCLUDED.updated_by, updated_at=now()")
SQL_PEOPLE_OF_USER = ("SELECT person_id, enterprise_id FROM org_people WHERE user_id=$1")

_READY: dict[str, bool] = {"ok": False}

# 进程内缓存：{企业号: 快照}。快照 = {"depts": {id: 行}, "people": {id: 行}, "uid_pid": {账号: 人},
#                                   "settings": {...}, "boss_uids": set, "disabled_uids": set}
_CACHE: dict[int, dict[str, Any]] = {}
_VER: dict[str, Any] = {"ver": None, "checked": 0.0, "loaded": 0.0}


def policy_on() -> bool:
    """应急总闸 FF_ORG_POLICY（默认开）：关了 = 组织数据保留，判定类函数一律回「没有组织架构」。"""
    from poc_pharma.shared.feature_flags import ff
    return ff("ORG_POLICY", True)


async def ensure(conn: Any) -> None:
    """每进程首次读写前幂等建表（与迁移 0030 / schema.sql 同一份）。"""
    if _READY["ok"]:
        return
    from poc_pharma.shared import ddl_guard  # 排队 + 逐句（语句不变）
    await ddl_guard.run(conn, _DDL, label="组织架构")
    _READY["ok"] = True


# ── 快照：读库 / 序列化 / 指纹 ─────────────────────────────────────────────────────────────
def _row(r: Any, cols: Iterable[str]) -> dict[str, Any]:
    d = {c: r[c] for c in cols}
    if "extra_dept_ids" in d:
        d["extra_dept_ids"] = [int(x) for x in (d["extra_dept_ids"] or [])]
    if "match_hashes" in d:
        d["match_hashes"] = [str(x) for x in (d["match_hashes"] or [])]
    return d


def empty_snap() -> dict[str, Any]:
    return {"depts": {}, "people": {}, "uid_pid": {}, "settings": dict(DEFAULT_SETTINGS),
            "boss_uids": set(), "disabled_uids": set(), "user_names": {}}


def _index(snap: dict[str, Any]) -> dict[str, Any]:
    snap["uid_pid"] = {int(p["user_id"]): pid for pid, p in snap["people"].items() if p.get("user_id") is not None}
    return snap


async def load_snap(conn: Any, eid: int) -> dict[str, Any]:
    """读一家企业的组织架构（含老板 / 停用名单与姓名）。调用方负责 ensure 与事务。"""
    snap = empty_snap()
    for r in await conn.fetch(SQL_DEPTS_OF, eid):
        d = _row(r, DEPT_COLS)
        snap["depts"][int(d["dept_id"])] = d
    for r in await conn.fetch(SQL_PEOPLE_OF, eid):
        p = _row(r, PERSON_COLS)
        snap["people"][int(p["person_id"])] = p
    srow = await conn.fetchrow(SQL_SETTINGS_OF, eid)
    if srow is not None:
        snap["settings"] = {c: srow[c] for c in SETTING_COLS if c != "enterprise_id"}
    for u in await conn.fetch(SQL_USERS_OF, eid):
        uid = int(u["user_id"])
        snap["user_names"][uid] = str(u["name"] or "")
        if str(u["role"] or "") == "boss":
            snap["boss_uids"].add(uid)
        if str(u["status"] or "") == "disabled":
            snap["disabled_uids"].add(uid)
    return _index(snap)


def _ts(v: Any) -> Any:
    return v.isoformat() if hasattr(v, "isoformat") else v


def serialize(snap: dict[str, Any]) -> dict[str, Any]:
    """组织数据 → 可存成 JSON 的形状（导入前快照用；只有部门与人，不含账号表信息）。"""
    return {"depts": [{k: _ts(v) for k, v in d.items()} for _, d in sorted(snap["depts"].items())],
            "people": [{k: _ts(v) for k, v in p.items()} for _, p in sorted(snap["people"].items())]}


def fingerprint(snap: dict[str, Any]) -> str:
    """组织数据的指纹（不看时间戳 / 操作人）：撤销导入前核对「之后有没有新改动」。"""
    def dkey(d: dict[str, Any]) -> list[Any]:
        return [d["dept_id"], d["name"], d["parent_id"], d["head_person_id"], d["sort_no"], d["source"],
                d["ext_path"], d.get("archived_at") is not None]

    def pkey(p: dict[str, Any]) -> list[Any]:
        return [p["person_id"], p["user_id"], p["display_name"], p["dept_id"], sorted(p["extra_dept_ids"]),
                p["manager_person_id"], p["dotted_person_id"], p["title"], p["status"], p["ext_platform"],
                p["ext_key_hash"], sorted(p["match_hashes"]), p["source"]]
    blob = json.dumps({"d": [dkey(d) for _, d in sorted(snap["depts"].items())],
                       "p": [pkey(p) for _, p in sorted(snap["people"].items())]},
                      ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ── 缓存与刷新（与 capability_policy 同一套）──────────────────────────────────────────────
async def refresh() -> int:
    """载入全部企业的组织架构。读失败保留旧缓存，返回 -1。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            depts = await conn.fetch(SQL_ALL_DEPTS)
            people = await conn.fetch(SQL_ALL_PEOPLE)
            settings = await conn.fetch(SQL_ALL_SETTINGS)
            flags = await conn.fetch(SQL_USER_FLAGS)
        new: dict[int, dict[str, Any]] = {}

        def snap_of(eid: Any) -> dict[str, Any]:
            return new.setdefault(int(eid), empty_snap())
        for r in depts:
            d = _row(r, DEPT_COLS)
            snap_of(d["enterprise_id"])["depts"][int(d["dept_id"])] = d
        for r in people:
            p = _row(r, PERSON_COLS)
            snap_of(p["enterprise_id"])["people"][int(p["person_id"])] = p
        for r in settings:
            snap_of(r["enterprise_id"])["settings"] = {c: r[c] for c in SETTING_COLS if c != "enterprise_id"}
        for u in flags:
            if u["enterprise_id"] is None or int(u["enterprise_id"]) not in new:
                continue
            s = new[int(u["enterprise_id"])]
            if str(u["role"] or "") == "boss":
                s["boss_uids"].add(int(u["user_id"]))
            if str(u["status"] or "") == "disabled":
                s["disabled_uids"].add(int(u["user_id"]))
        for s in new.values():
            _index(s)
        _CACHE.clear()
        _CACHE.update(new)
        _VER["loaded"] = time.time()
        return sum(len(s["people"]) for s in new.values())
    except Exception as exc:  # noqa: BLE001
        print(f"[org] 组织架构刷新失败(保留旧缓存): {type(exc).__name__}")
        return -1


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def maybe_refresh() -> None:
    """每 3 秒最多看一次缓存库版本号，变了才重载（改完几秒内各进程生效）。"""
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
    """改动后：本进程立刻重读，再跳版本号让其它进程几秒内跟上。"""
    await refresh()
    try:
        await (await _redis()).incr(_VER_KEY)
    except Exception:  # noqa: BLE001
        pass


# ── 判定类函数（同步·零 IO·只读缓存·没有任何判定调用它们）──────────────────────────────
def _eid_now(subject_key: str = "") -> int | None:
    """这次按哪家企业：与 capability_policy._eid_now 同口径（请求上下文企业号 > 单租户唯一一家 >
    中央多租户只认能说清归属的会话号）。认不出 → None。"""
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


def _snap_for(eid: int | None, subject_key: str = "") -> dict[str, Any] | None:
    if not policy_on():
        return None
    e = eid if eid is not None else _eid_now(subject_key)
    if e is None:
        return None
    return _CACHE.get(int(e))


def counts_in_chain(snap: dict[str, Any], pid: int) -> bool:
    """这个人算不算审批链 / 上级链上的一员：在职、有账号、账号没停用。"""
    p = snap["people"].get(pid)
    if not p or p.get("status") != "active" or p.get("user_id") is None:
        return False
    return int(p["user_id"]) not in snap["disabled_uids"]


def raw_chain(snap: dict[str, Any], pid: int) -> list[int]:
    """沿主上级往上走（不跳任何人），最多 MAX_DEPTH 层；遇到环就停。返回上级的 person_id，最近的在前。"""
    out: list[int] = []
    seen = {pid}
    cur = snap["people"].get(pid)
    while cur is not None and len(out) < MAX_DEPTH:
        nxt = cur.get("manager_person_id")
        if nxt is None or int(nxt) in seen or int(nxt) not in snap["people"]:
            break
        nxt = int(nxt)
        out.append(nxt)
        seen.add(nxt)
        cur = snap["people"].get(nxt)
    return out


def effective_chain(snap: dict[str, Any], pid: int) -> list[int]:
    """上级链，跳过离开 / 占位 / 账号停用的人（深度上限 20）。"""
    return [x for x in raw_chain(snap, pid) if counts_in_chain(snap, x)]


def team_of(snap: dict[str, Any], pid: int) -> set[int]:
    """团队 = 主上级关系的下属树（直属 + 间接·不含自己）；穿过离开的人往下找，结果只含在职的人。"""
    kids: dict[int, list[int]] = {}
    for q, p in snap["people"].items():
        m = p.get("manager_person_id")
        if m is not None:
            kids.setdefault(int(m), []).append(q)
    out: set[int] = set()
    seen = {pid}
    level = [pid]
    for _ in range(MAX_DEPTH):
        nxt: list[int] = []
        for x in level:
            for k in kids.get(x, ()):
                if k not in seen:
                    seen.add(k)
                    nxt.append(k)
        if not nxt:
            break
        out.update(k for k in nxt if snap["people"][k].get("status") == "active")
        level = nxt
    return out


def manager_chain(user_id: int, eid: int | None = None, subject_key: str = "") -> list[int]:
    """某账号往上的上级账号（最近的在前·跳过离开 / 占位 / 停用）。没组织数据 / 总闸关 / 认不出企业 → []。"""
    snap = _snap_for(eid, subject_key)
    if not snap:
        return []
    pid = snap["uid_pid"].get(int(user_id))
    if pid is None:
        return []
    return [int(snap["people"][x]["user_id"]) for x in effective_chain(snap, pid)]


def team_user_ids(user_id: int, eid: int | None = None, subject_key: str = "") -> set[int]:
    """某账号的团队成员账号（只含有账号且没停用的人）。没组织数据 / 总闸关 / 认不出企业 → 空集。"""
    snap = _snap_for(eid, subject_key)
    if not snap:
        return set()
    pid = snap["uid_pid"].get(int(user_id))
    if pid is None:
        return set()
    return {int(snap["people"][x]["user_id"]) for x in team_of(snap, pid) if counts_in_chain(snap, x)}


def has_org(eid: int | None = None, subject_key: str = "") -> bool:
    snap = _snap_for(eid, subject_key)
    return bool(snap and (snap["people"] or snap["depts"]))


# ── 校验（纯函数·在快照上算）──────────────────────────────────────────────────────────────
def person_name(snap: dict[str, Any], pid: int | None) -> str:
    """显示名：对上了账号的用账号上现在的姓名（员工改了名这里跟着变），占位用组织里记的名字。"""
    if pid is None:
        return ""
    p = snap["people"].get(int(pid))
    if not p:
        return ""
    uid = p.get("user_id")
    acct = str(snap["user_names"].get(int(uid), "")) if uid is not None else ""
    return acct or str(p.get("display_name") or "")


def is_boss_person(snap: dict[str, Any], pid: int) -> bool:
    p = snap["people"].get(pid)
    return bool(p and p.get("user_id") is not None and int(p["user_id"]) in snap["boss_uids"])


def check_manager(snap: dict[str, Any], pid: int, mgr: int | None) -> None:
    """给 pid 设主上级 mgr 之前查：不在组织里 / 是自己 / 老板不能有上级 / 环 / 太深。不对就抛 OrgError。"""
    if mgr is None:
        return
    if mgr == pid:
        raise OrgError("self_manager")
    if mgr not in snap["people"]:
        raise OrgError("no_manager", 404)
    if is_boss_person(snap, pid):
        raise OrgError("boss_no_manager")
    seen = {mgr}
    cur: int | None = mgr
    for _ in range(MAX_DEPTH):
        nxt = snap["people"][cur]["manager_person_id"] if cur is not None else None
        if nxt is None:
            return
        nxt = int(nxt)
        if nxt == pid:
            raise OrgError("cycle", 409, x=person_name(snap, mgr) or "?", y=person_name(snap, pid) or "?")
        if nxt in seen or nxt not in snap["people"]:
            return                     # 别处的脏环 / 断链：不是这次造成的，不挡
        seen.add(nxt)
        cur = nxt
    raise OrgError("too_deep")


def dept_descendants(snap: dict[str, Any], dept_id: int) -> set[int]:
    kids: dict[int, list[int]] = {}
    for d, row in snap["depts"].items():
        if row.get("parent_id") is not None:
            kids.setdefault(int(row["parent_id"]), []).append(d)
    out: set[int] = set()
    level = [dept_id]
    for _ in range(MAX_DEPTH + 1):
        nxt = [k for x in level for k in kids.get(x, ()) if k not in out and k != dept_id]
        if not nxt:
            break
        out.update(nxt)
        level = nxt
    return out


def dept_path(snap: dict[str, Any], dept_id: int | None) -> list[str]:
    """部门完整路径（从第一层到它）·最多 MAX_DEPTH 层。"""
    out: list[str] = []
    seen: set[int] = set()
    cur = dept_id
    while cur is not None and cur in snap["depts"] and cur not in seen and len(out) <= MAX_DEPTH:
        seen.add(cur)
        out.append(str(snap["depts"][cur]["name"]))
        par = snap["depts"][cur].get("parent_id")
        cur = int(par) if par is not None else None
    return list(reversed(out))


def active_dept(snap: dict[str, Any], dept_id: int | None) -> bool:
    return dept_id is not None and dept_id in snap["depts"] and snap["depts"][dept_id].get("archived_at") is None


def _clean_name(v: Any, limit: int = NAME_MAX, key_long: str = "name_long") -> str:
    s = " ".join(str(v or "").replace("\x00", "").split())
    if len(s) > limit:
        raise OrgError(key_long)
    return s


# ── 写：人 / 部门 / 设置（都在同一企业的咨询锁 + 事务里：先锁、再读、再校验、再写）──────────────────
def person_args(p: dict[str, Any]) -> tuple[Any, ...]:
    return (p["user_id"], p["display_name"], p["dept_id"], list(p["extra_dept_ids"]), p["manager_person_id"],
            p["dotted_person_id"], p["title"], p["status"], p["left_at"], p["ext_platform"], p["ext_key_hash"],
            list(p["match_hashes"]), p["source"], p["updated_by"])


def new_person(eid: int, **kw: Any) -> dict[str, Any]:
    p: dict[str, Any] = {"person_id": None, "enterprise_id": eid, "user_id": None, "display_name": "",
                         "dept_id": None, "extra_dept_ids": [], "manager_person_id": None,
                         "dotted_person_id": None, "title": "", "status": "active", "left_at": None,
                         "ext_platform": "", "ext_key_hash": "", "match_hashes": [], "source": "manual",
                         "updated_by": ""}
    p.update(kw)
    return p


async def insert_person(conn: Any, eid: int, p: dict[str, Any]) -> int:
    pid = int(await conn.fetchval(SQL_PERSON_INSERT, eid, *person_args(p)))
    p["person_id"] = pid
    return pid


async def update_person(conn: Any, eid: int, p: dict[str, Any]) -> None:
    await conn.execute(SQL_PERSON_UPDATE, int(p["person_id"]), eid, *person_args(p))


def dept_args(d: dict[str, Any]) -> tuple[Any, ...]:
    return (d["name"], d["parent_id"], d["head_person_id"], int(d.get("sort_no") or 0), d["source"],
            d["ext_path"], d["archived_at"])


async def insert_dept(conn: Any, eid: int, d: dict[str, Any]) -> int:
    did = int(await conn.fetchval(SQL_DEPT_INSERT, eid, *dept_args(d)))
    d["dept_id"] = did
    return did


async def update_dept(conn: Any, eid: int, d: dict[str, Any]) -> None:
    await conn.execute(SQL_DEPT_UPDATE, int(d["dept_id"]), eid, *dept_args(d))


def _by(uid: Any) -> str:
    return f"uid:{int(uid)}" if uid is not None else ""


def _now() -> Any:
    from datetime import datetime
    return datetime.now(UTC)


def _log(event: str, eid: int, **kw: Any) -> None:
    """留痕（落 audit_log）：只记编号与计数，绝不记手机 / 邮箱。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, enterprise_id=eid, **kw)
    except Exception:  # noqa: BLE001
        pass


def _unique_violation(exc: BaseException) -> bool:
    return type(exc).__name__ == "UniqueViolationError"


async def save_person(eid: int, by_uid: int | None, fields: dict[str, Any], *, person_id: int | None = None,
                      user_id: int | None = None) -> dict[str, Any]:
    """给某人设部门 / 主上级 / 第二上级 / 职务 / 状态 / 显示名。fields 里只放要改的键（值可为 None=清空）。

    person_id：改组织里已有的人；user_id：按账号找，组织里还没有就新建一行（显示名取账号姓名）；
    两个都给且这个人是占位 → 对上这个账号。都不给 → 新建占位（要给显示名）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        async with conn.transaction():
            await conn.execute(SQL_LOCK, eid)
            snap = await load_snap(conn, eid)
            created = False
            if person_id is not None:
                if person_id not in snap["people"]:
                    raise OrgError("no_person", 404)
                p = dict(snap["people"][person_id])
                if user_id is not None and p.get("user_id") != user_id:
                    if p.get("user_id") is not None:
                        raise OrgError("person_linked", 409)
                    if user_id not in snap["user_names"]:
                        raise OrgError("no_user", 404)
                    if user_id in snap["uid_pid"]:
                        raise OrgError("user_linked", 409)
                    p["user_id"] = user_id
            elif user_id is not None:
                if user_id not in snap["user_names"]:
                    raise OrgError("no_user", 404)
                if user_id in snap["uid_pid"]:
                    p = dict(snap["people"][snap["uid_pid"][user_id]])
                else:
                    p = new_person(eid, user_id=user_id, display_name=snap["user_names"].get(user_id, "")[:NAME_MAX])
                    created = True
            else:
                name = _clean_name(fields.get("display_name"))
                if not name:
                    raise OrgError("need_who")
                p = new_person(eid, display_name=name)
                created = True
            changed: list[str] = []
            if "display_name" in fields and not created:
                name = _clean_name(fields.get("display_name"))
                if not name and p.get("user_id") is None:
                    raise OrgError("name_empty")
                if name != p["display_name"]:
                    p["display_name"] = name
                    changed.append("name")
            if "title" in fields:
                title = _clean_name(fields.get("title"), TITLE_MAX, "title_long")
                if title != p["title"]:
                    p["title"] = title
                    changed.append("title")
            if "dept_id" in fields:
                dept = fields.get("dept_id")
                dept = int(dept) if dept is not None else None
                if dept is not None and not active_dept(snap, dept):
                    raise OrgError("no_dept", 404)
                if dept != p["dept_id"]:
                    p["dept_id"] = dept
                    changed.append("dept")
            if "status" in fields:
                st = str(fields.get("status") or "")
                if st not in STATUSES:
                    raise OrgError("bad_status")
                if st != p["status"]:
                    if st == "left" and p.get("user_id") is not None and int(p["user_id"]) in snap["boss_uids"]:
                        raise OrgError("boss_no_leave")
                    p["status"] = st
                    p["left_at"] = _now() if st == "left" else None
                    changed.append("status")
            pid_for_check = int(p["person_id"]) if p.get("person_id") is not None else -1
            if created:
                snap["people"][pid_for_check] = p   # 新人先放进快照里做校验（编号 -1）
            if "manager_person_id" in fields:
                mgr = fields.get("manager_person_id")
                mgr = int(mgr) if mgr is not None else None
                check_manager(snap, pid_for_check, mgr)
                if mgr != p["manager_person_id"]:
                    p["manager_person_id"] = mgr
                    changed.append("manager")
            if "dotted_person_id" in fields:
                dot = fields.get("dotted_person_id")
                dot = int(dot) if dot is not None else None
                if dot is not None:
                    if dot == pid_for_check:
                        raise OrgError("dotted_self")
                    if dot not in snap["people"]:
                        raise OrgError("no_manager", 404)
                    if is_boss_person(snap, pid_for_check):
                        raise OrgError("boss_no_manager")
                    if dot == p["manager_person_id"]:
                        raise OrgError("dotted_same")
                if dot != p["dotted_person_id"]:
                    p["dotted_person_id"] = dot
                    changed.append("dotted")
            if p["dotted_person_id"] is not None and p["dotted_person_id"] == p["manager_person_id"]:
                p["dotted_person_id"] = None   # 主上级改成了原来的第二上级：第二上级让位
            p["updated_by"] = _by(by_uid)
            try:
                if created:
                    snap["people"].pop(-1, None)
                    await insert_person(conn, eid, p)
                elif changed:
                    await update_person(conn, eid, p)
            except Exception as exc:  # noqa: BLE001
                if _unique_violation(exc):
                    raise OrgError("user_linked", 409) from None
                raise
    await bump()
    _log("org_person_set", eid, person_id=int(p["person_id"]), user_id=p.get("user_id"), created=created,
         changed=changed, by_uid=by_uid)
    return {"person_id": int(p["person_id"]), "created": created, "changed": changed}


async def dept_op(eid: int, by_uid: int | None, op: str, *, dept_id: int | None = None, name: Any = None,
                  parent_id: int | None = None, head_person_id: int | None = None,
                  sort_no: int | None = None, fields: Iterable[str] = ()) -> dict[str, Any]:
    """部门：create 新建 / rename 改名 / move 移动 / archive 撤销（归档·不删）/ head 设负责人 / sort 排序。"""
    from poc_pharma.db import db_client
    fields = set(fields)
    if op not in ("create", "rename", "move", "archive", "head", "sort"):
        raise OrgError("bad_op")
    async with db_client.get_connection() as conn:
        await ensure(conn)
        async with conn.transaction():
            await conn.execute(SQL_LOCK, eid)
            snap = await load_snap(conn, eid)

            def sibling_dup(par: int | None, nm: str, skip: int | None) -> bool:
                return any(d.get("archived_at") is None and d.get("parent_id") == par and d["name"] == nm
                           and did != skip for did, d in snap["depts"].items())
            if op == "create":
                nm = _clean_name(name)
                if not nm:
                    raise OrgError("name_empty")
                if parent_id is not None and not active_dept(snap, parent_id):
                    raise OrgError("no_dept", 404)
                if parent_id is not None and len(dept_path(snap, parent_id)) >= MAX_DEPTH:
                    raise OrgError("too_deep")
                if sibling_dup(parent_id, nm, None):
                    raise OrgError("dept_dup", 409)
                d: dict[str, Any] = {"dept_id": None, "enterprise_id": eid, "name": nm, "parent_id": parent_id,
                                     "head_person_id": None, "sort_no": int(sort_no or 0), "source": "manual", "ext_path": "",
                     "archived_at": None}
                await insert_dept(conn, eid, d)
                did = int(d["dept_id"])
            else:
                if dept_id is None or not active_dept(snap, dept_id):
                    raise OrgError("no_dept", 404)
                did = dept_id
                d = dict(snap["depts"][did])
                if op == "rename":
                    nm = _clean_name(name)
                    if not nm:
                        raise OrgError("name_empty")
                    if sibling_dup(d.get("parent_id"), nm, did):
                        raise OrgError("dept_dup", 409)
                    d["name"] = nm
                elif op == "move":
                    if parent_id is not None:
                        if parent_id == did or parent_id in dept_descendants(snap, did):
                            raise OrgError("dept_self_parent")
                        if not active_dept(snap, parent_id):
                            raise OrgError("no_dept", 404)
                    if sibling_dup(parent_id, d["name"], did):
                        raise OrgError("dept_dup", 409)
                    d["parent_id"] = parent_id
                elif op == "archive":
                    kids = [k for k in dept_descendants(snap, did) if snap["depts"][k].get("archived_at") is None]
                    if kids:
                        raise OrgError("dept_has_children", 409)
                    inside = [person_name(snap, q) for q, p in snap["people"].items()
                              if p.get("dept_id") == did and p.get("status") == "active"]
                    if inside:
                        raise OrgError("dept_has_people", 409, people=inside[:20])
                    d["archived_at"] = _now()
                elif op == "head":
                    if head_person_id is not None and head_person_id not in snap["people"]:
                        raise OrgError("no_person", 404)
                    d["head_person_id"] = head_person_id
                elif op == "sort":
                    d["sort_no"] = int(sort_no or 0)
                try:
                    await update_dept(conn, eid, d)
                except Exception as exc:  # noqa: BLE001
                    if _unique_violation(exc):
                        raise OrgError("dept_dup", 409) from None
                    raise
    await bump()
    _log("org_dept_" + op, eid, dept_id=did, by_uid=by_uid)
    return {"dept_id": did}


async def get_settings(eid: int) -> dict[str, Any]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        row = await conn.fetchrow(SQL_SETTINGS_OF, eid)
    out = dict(DEFAULT_SETTINGS)
    if row is not None:
        out.update({c: row[c] for c in SETTING_COLS if c != "enterprise_id"})
    return out


async def save_settings(eid: int, by_uid: int | None, fields: dict[str, Any]) -> dict[str, Any]:
    cur = await get_settings(eid)
    for k, v in fields.items():
        if k not in DEFAULT_SETTINGS:
            continue
        if k == "route_mode":
            if v not in ROUTE_MODES:
                raise OrgError("bad_route")
        elif k == "step_timeout_h":
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 720:
                raise OrgError("bad_timeout")
        else:
            v = bool(v)
        cur[k] = v
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        await conn.execute(SQL_SETTINGS_UPSERT, eid, cur["route_mode"], int(cur["step_timeout_h"]),
                           bool(cur["self_quota_autopass"]), bool(cur["superiors_can_grant"]),
                           bool(cur["superiors_can_delegate"]), _by(by_uid))
    await bump()
    _log("org_settings_set", eid, keys=sorted(k for k in fields if k in DEFAULT_SETTINGS), by_uid=by_uid)
    return cur


FORGOTTEN_NAME = "已删除成员"


async def forget_user(uid: int) -> int:
    """删除账户时（account_lifecycle）：组织里这个人的显示名去标识、导入认人用的 HMAC 清掉、标离开。返回改了几行。"""
    from poc_pharma.db import db_client
    n = 0
    async with db_client.get_connection() as conn:
        await ensure(conn)
        rows = await conn.fetch(SQL_PEOPLE_OF_USER, int(uid))
        for r in rows:
            eid = int(r["enterprise_id"])
            async with conn.transaction():
                await conn.execute(SQL_LOCK, eid)
                snap = await load_snap(conn, eid)
                p = snap["people"].get(int(r["person_id"]))
                if not p:
                    continue
                p = dict(p)
                p.update(display_name=FORGOTTEN_NAME, ext_key_hash="", match_hashes=[], status="left",
                         left_at=p.get("left_at") or _now(), updated_by="")
                await update_person(conn, eid, p)
                n += 1
    if n:
        await bump()
    return n
