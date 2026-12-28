"""组织架构接口（shared/org + shared/org_import）。

权限：
- 所有写操作与导入只给老板，而且要先再验身份（与「权限设置」同口径 `_boss_only_stepup`）；
- `GET org/tree`：老板看全部；其他登录的人只看自己和自己往上的上级链（管理员 / 上级视角在后续阶段做）；
- 变更记录、设置、导入批次只给老板；
- 「一并停用 Lucia 账号」只老板能带，走「停用员工」同一个函数（dashboard_api.disable_employee）。部门 / 人的写操作开放
给「老板给了编辑组织架构」的管理员、导入开放给「老板给了导入」的管理员（仍要再验身）——只能动老板划的部门（含子部门）里
的人和部门，不能改自己 / 老板、不能把人挪出范围、不能建最上层部门；导入改到范围外的人 / 部门整批拒（一行都不写）。组织
设置、撤销导入、「一并停用」仍只老板（永不下放）。管理员看树 = 自己范围里的部门与人。A：管理员导入的预览只显示他范围内
的人和部门，范围外的变化只给一句「另有 N 人不在你的管理范围」（不出名字 / 手机 / 邮箱）、提交照旧整批拒；管理员只看得
到 / 只能动他自己上传的批次。

全部按企业隔离（只认会话里的企业号；中央多租户下认不出企业直接拒）；全部改动写留痕（audit_log·事件名 org_*），留痕只记
编号与计数，不记手机 / 邮箱。审批按上级逐级走——换上级 / 部门 / 状态、导入生效 / 撤销后，在途审批单当场改派或按新链路从
头走（shared/approval_chain）；权限、风控等其它判定仍一行都不读这里。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup, current_user
from poc_pharma.shared import org
from poc_pharma.shared import org_grants as og
from poc_pharma.shared import org_import as oi
from poc_pharma.shared import stepup as _stepup

router = APIRouter()

MSG: dict[str, str] = {
    "no_enterprise": "当前账号未绑定企业",
    "unavailable": "组织架构暂时读不到，请稍后再试",
    "no_disable": "停用账号没有成功，请到「员工与权限」里再停用一次",
}


class DeptOpBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    op: str = ""                       # create 新建 / rename 改名 / move 移动 / archive 撤销 / head 负责人 / sort 排序
    dept_id: int | None = None
    name: str | None = Field(default=None, max_length=200)
    parent_id: int | None = None
    head_person_id: int | None = None
    sort_no: int | None = None


class PersonBody(BaseModel):
    """只放要改的键；值为 null = 清空（主上级 null = 直接向老板汇报）。"""
    model_config = ConfigDict(extra="ignore")
    person_id: int | None = None
    user_id: int | None = None
    display_name: str | None = Field(default=None, max_length=200)
    dept_id: int | None = None
    manager_person_id: int | None = None
    dotted_person_id: int | None = None
    title: str | None = Field(default=None, max_length=200)
    status: str | None = None


class OrgSettingsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    route_mode: str | None = None
    step_timeout_h: int | None = None
    self_quota_autopass: bool | None = None
    superiors_can_grant: bool | None = None
    superiors_can_delegate: bool | None = None


class ImportMapBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    column_map: dict[str, str] = Field(default_factory=dict)
    dept_sep: str | None = None
    strip_root: bool | None = None
    infer_from_dept_head: bool | None = None
    left_values: list[str] | None = None


class ImportResolveBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    row: str = Field(default="", max_length=200)        # 冲突条目编号（如 c:mgr:12 / link:12）
    choice: str = Field(default="", max_length=200)


class ImportApplyBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    excluded_rows: list[str] = Field(default_factory=list)      # 老板取消勾选的差异条目编号
    also_disable_uids: list[int] = Field(default_factory=list)  # 「一并停用 Lucia 账号」（只老板·默认不勾）


class ImportEmptyBody(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail=MSG["no_enterprise"])
    return int(eid)


async def _admin_of(user: dict[str, Any]) -> dict[str, Any] | None:
    """这位是不是本企业此刻有效的管理员（只认库里老板指定的那一行）。"""
    if user.get("enterprise_id") is None or user.get("user_id") is None:
        return None
    try:
        await og.maybe_refresh()
        return og.admin_row(int(user["enterprise_id"]), int(user["user_id"]))
    except Exception:  # noqa: BLE001
        return None


def _denied() -> HTTPException:
    return HTTPException(status_code=403, detail="无权访问此功能")     # 与 _boss_only 逐字相同


async def _org_editor_view(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """部门 / 人的写操作：老板照旧；起「老板给了编辑组织架构」的管理员也进得来（范围在接口里按条核）。"""
    if user.get("role") == "boss":
        return user
    adm = await _admin_of(user)
    if adm is not None and adm["scope"].get("can_edit_org"):
        return user
    raise _denied()


async def _org_importer_view(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """导入：老板照旧；起「老板给了导入」的管理员也进得来（生效时按范围整批核）。"""
    if user.get("role") == "boss":
        return user
    adm = await _admin_of(user)
    if adm is not None and adm["scope"].get("can_import"):
        return user
    raise _denied()


_org_editor_stepup = _stepup.guarded(_org_editor_view)
_org_importer_stepup = _stepup.guarded(_org_importer_view)


async def _viewer(user: dict[str, Any]) -> oi.Viewer | None:
    """导入接口的视角（A）：老板 = None（逐字节同原来）；管理员 = 只认他自己上传的批次、预览只留范围内的人和部门（范围外只给
    人数·不出名字 / 手机 / 邮箱）、看不见的变化有一条就整批拒。授权这时已收回 → 拒。"""
    if user.get("role") == "boss":
        return None
    adm = await _admin_of(user)
    uid = _uid(user)
    if adm is None or uid is None:
        raise _denied()
    return og.import_viewer(adm["scope"], uid)


def _scope_http(exc: og.GrantError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user["user_id"]) if user.get("user_id") is not None else None
    except (TypeError, ValueError):
        return None


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, org.OrgError):
        if exc.extra.get("people"):
            return HTTPException(status_code=exc.status, detail={"message": exc.message, "notes": exc.extra["people"]})
        return HTTPException(status_code=exc.status, detail=exc.message)
    if isinstance(exc, oi.OrgImportError):
        return HTTPException(status_code=exc.status, detail=exc.message)
    raise exc


async def _snap(eid: int) -> dict[str, Any]:
    from poc_pharma.db import db_client
    try:
        async with db_client.get_connection() as conn:
            await org.ensure(conn)
            return await org.load_snap(conn, eid)
    except Exception as exc:  # noqa: BLE001
        print(f"[org_api] 读组织架构失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail=MSG["unavailable"]) from None


def _person_view(snap: dict[str, Any], pid: int, full: bool) -> dict[str, Any]:
    p = snap["people"][pid]
    uid = p.get("user_id")
    out: dict[str, Any] = {
        "person_id": pid, "name": org.person_name(snap, pid), "dept_id": p.get("dept_id"),
        "title": p.get("title") or "", "status": p.get("status"), "placeholder": uid is None,
        "is_boss": uid is not None and int(uid) in snap["boss_uids"],
    }
    if full:
        mgr = p.get("manager_person_id")
        eff = org.effective_chain(snap, pid)
        vacant = mgr is not None and (not eff or eff[0] != int(mgr))
        out.update(
            user_id=uid, extra_dept_ids=list(p.get("extra_dept_ids") or []), manager_person_id=mgr,
            dotted_person_id=p.get("dotted_person_id"), source=p.get("source") or "manual",
            account_disabled=uid is not None and int(uid) in snap["disabled_uids"],
            manager_vacant=vacant, acting_manager=org.person_name(snap, eff[0]) if (vacant and eff) else "",
        )
    return out


def _dept_view(snap: dict[str, Any], did: int) -> dict[str, Any]:
    d = snap["depts"][did]
    return {"dept_id": did, "name": d["name"], "parent_id": d.get("parent_id"), "head_person_id": d.get("head_person_id"),
            "sort_no": int(d.get("sort_no") or 0), "source": d.get("source") or "manual",
            "path": " / ".join(org.dept_path(snap, did)),
            "members": sum(1 for p in snap["people"].values() if p.get("dept_id") == did and p.get("status") == "active")}


@router.get("/api/dashboard/org/tree")
async def org_tree(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """老板：部门树 + 全部成员 + 还没进组织的账号；其他人：自己 + 自己往上的上级链。"""
    eid = _eid(user)
    snap = await _snap(eid)
    boss = user.get("role") == "boss"
    if boss:
        depts = [_dept_view(snap, d) for d, row in sorted(snap["depts"].items(), key=lambda kv: (
            int(kv[1].get("sort_no") or 0), kv[0])) if row.get("archived_at") is None]
        people = [_person_view(snap, pid, True) for pid in sorted(snap["people"])]
        linked = set(snap["uid_pid"])
        unassigned = [{"user_id": u, "name": nm, "is_boss": u in snap["boss_uids"],
                       "account_disabled": u in snap["disabled_uids"]}
                      for u, nm in sorted(snap["user_names"].items()) if u not in linked]
        return {"enabled": org.policy_on(), "is_boss": True, "departments": depts, "people": people,
                "unassigned": unassigned, "settings": snap["settings"],
                "stats": {"people": sum(1 for p in snap["people"].values() if p.get("status") == "active"),
                          "placeholders": sum(1 for p in snap["people"].values()
                                              if p.get("user_id") is None and p.get("status") == "active"),
                          "departments": len(depts)}}
    uid = _uid(user)
    adm = await _admin_of(user)
    if adm is not None:                      # 管理员看自己范围里的部门与人（可编辑的按 scope 标出）
        inside = og.scope_depts(snap, adm["scope"])
        depts = [_dept_view(snap, d) for d, row in sorted(snap["depts"].items(), key=lambda kv: (
            int(kv[1].get("sort_no") or 0), kv[0])) if row.get("archived_at") is None and d in inside]
        for dv in depts:                     # 父部门在范围外 → 这一层就是管理员眼里的根（前端也兜底当根）
            if dv["parent_id"] is not None and dv["parent_id"] not in inside:
                dv["parent_id"] = None
        people = [_person_view(snap, pid0, True) for pid0 in sorted(snap["people"])
                  if og.person_in_scope(snap, adm["scope"], pid0)]
        linked = set(snap["uid_pid"])
        unassigned = [{"user_id": u, "name": nm, "is_boss": u in snap["boss_uids"],
                       "account_disabled": u in snap["disabled_uids"]}
                      for u, nm in sorted(snap["user_names"].items())
                      if u not in linked and u not in snap["boss_uids"] and u != uid] \
            if adm["scope"].get("can_edit_org") else []
        return {"enabled": org.policy_on(), "is_boss": False, "is_admin": True, "admin_scope": adm["scope"],
                "departments": depts, "people": people, "unassigned": unassigned,
                "settings": snap["settings"], "me": snap["uid_pid"].get(uid) if uid is not None else None,
                "stats": {"people": sum(1 for p in people if p.get("status") == "active"),
                          "placeholders": sum(1 for p in people if p.get("placeholder") and p.get("status") == "active"),
                          "departments": len(depts)}}
    pid = snap["uid_pid"].get(uid) if uid is not None else None
    if pid is None:
        return {"enabled": org.policy_on(), "is_boss": False, "departments": [], "people": [], "chain": []}
    chain = org.effective_chain(snap, pid)
    show = [pid, *chain]
    dids = {snap["people"][x].get("dept_id") for x in show}
    depts = [{"dept_id": d, "name": snap["depts"][d]["name"], "path": " / ".join(org.dept_path(snap, d))}
             for d in sorted(x for x in dids if x is not None and org.active_dept(snap, x))]
    return {"enabled": org.policy_on(), "is_boss": False, "departments": depts,
            "people": [_person_view(snap, x, False) for x in show], "chain": chain, "me": pid}


@router.post("/api/dashboard/org/departments")
async def org_departments(body: DeptOpBody, user: dict[str, Any] = Depends(_org_editor_stepup)) -> dict[str, Any]:
    eid = _eid(user)
    if user.get("role") != "boss":           # 管理员只能动范围里的部门
        adm = await _admin_of(user)
        if adm is None:
            raise _denied()
        try:
            og.check_dept_op(await _snap(eid), adm["scope"], body.op, dept_id=body.dept_id, parent_id=body.parent_id,
                             head_person_id=body.head_person_id)
        except og.GrantError as exc:
            raise _scope_http(exc) from None
    try:
        out = await org.dept_op(eid, _uid(user), body.op, dept_id=body.dept_id, name=body.name,
                                parent_id=body.parent_id, head_person_id=body.head_person_id, sort_no=body.sort_no)
    except (org.OrgError, oi.OrgImportError) as exc:
        raise _http(exc) from None
    return {"ok": True, **out}


@router.post("/api/dashboard/org/person")
async def org_person(body: PersonBody, user: dict[str, Any] = Depends(_org_editor_stepup)) -> dict[str, Any]:
    """设部门 / 主上级 / 第二上级 / 职务 / 状态。环检测；返回「生效后会发生什么」。换了上级 / 部门 / 状态 → 在途审批单当场改
    派或按新链路从头走（approval_chain.after_org_change）。管理员只能改范围里的人、不能改自己 / 老板、不能把人挪出范围、
    上级只能选范围里的人。"""
    eid = _eid(user)
    keys = ("display_name", "dept_id", "manager_person_id", "dotted_person_id", "title", "status")
    fields = {k: getattr(body, k) for k in keys if k in body.model_fields_set}
    if user.get("role") != "boss":
        adm = await _admin_of(user)
        if adm is None or _uid(user) is None:
            raise _denied()
        try:
            og.check_person_edit(await _snap(eid), adm["scope"], int(_uid(user) or 0), fields,
                                 person_id=body.person_id, user_id=body.user_id)
        except og.GrantError as exc:
            raise _scope_http(exc) from None
    try:
        out = await org.save_person(eid, _uid(user), fields, person_id=body.person_id, user_id=body.user_id)
    except org.OrgError as exc:
        raise _http(exc) from None
    changed = set(out.get("changed") or [])
    routing = bool(changed & {"manager", "dept", "status"}) or bool(out.get("created"))
    rerouted = 0
    if routing:
        from poc_pharma.shared import approval_chain
        moved = await _moved_uid(eid, out["person_id"]) if changed & {"manager", "dept"} else None
        eff = await approval_chain.after_org_change(eid, [moved] if moved is not None else None)
        rerouted = int(eff.get("approvals_rerouted") or 0)
    out["effects"] = {"routing_changed": routing, "approvals_rerouted": rerouted}
    return {"ok": True, **out}


async def _moved_uid(eid: int, person_id: int) -> int | None:
    snap = await _snap(eid)
    p = snap["people"].get(int(person_id)) or {}
    return int(p["user_id"]) if p.get("user_id") is not None else None


@router.get("/api/dashboard/org/settings")
async def org_settings_get(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    return {"settings": await org.get_settings(_eid(user)), "enabled": org.policy_on()}


@router.post("/api/dashboard/org/settings")
async def org_settings_set(body: OrgSettingsBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    fields = {k: getattr(body, k) for k in body.model_fields_set if getattr(body, k) is not None}
    try:
        out = await org.save_settings(_eid(user), _uid(user), fields)
    except org.OrgError as exc:
        raise _http(exc) from None
    return {"ok": True, "settings": out}


# 变更记录多收额度 / 下发 / 代批 / 临时破例 / 管理员 / 一键收回（org_admin_* / org_revoke_* 本来就是 org_ 开头）
CHANGE_PREFIXES = ("org_", "quota_", "grant_", "delegation_", "exception_")
SQL_CHANGES = ("SELECT ts, event, fields FROM audit_log WHERE (event LIKE 'org\\_%' OR event LIKE 'quota\\_%' "
               "OR event LIKE 'grant\\_%' OR event LIKE 'delegation\\_%' OR event LIKE 'exception\\_%') "
               "AND fields->>'enterprise_id' = $1 AND ts > now() - make_interval(days => $2) "
               "ORDER BY audit_id DESC LIMIT 300")
_CHANGE_KEYS = ("batch_id", "person_id", "dept_id", "user_id", "created", "changed", "rows", "platform",
                "new_people", "new_depts", "updated", "excluded", "removed_people", "removed_depts", "keys", "kind",
                "subject", "item", "limit", "group", "allowed", "target", "granted_by", "delegation_id", "delegator",
                "delegate", "exception_id", "key", "value", "ticket", "grantee", "reason", "ends_at", "expires_at",
                "capabilities", "quotas", "exceptions", "delegations", "admin")


@router.get("/api/dashboard/org/changes")
async def org_changes(days: int = Query(30, ge=1, le=365),
                      user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """变更记录（读留痕里本企业的 org_* 事件·只出编号与计数）。"""
    eid = _eid(user)
    from poc_pharma.db import db_client
    try:
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(SQL_CHANGES, str(eid), int(days))
    except Exception:  # noqa: BLE001 - 留痕表还没建 / 没开留痕落库 → 空
        return {"items": []}
    snap = await _snap(eid)
    items = []
    for r in rows:
        f = r["fields"]
        if isinstance(f, str):
            try:
                f = json.loads(f)
            except ValueError:
                f = {}
        f = f or {}
        by = f.get("by_uid")
        items.append({"ts": org._ts(r["ts"]), "event": r["event"],
                      "by": snap["user_names"].get(int(by), "") if isinstance(by, int) else "",
                      "detail": {k: f[k] for k in _CHANGE_KEYS if k in f}})
    return {"items": items}


# ── 导入 ─────────────────────────────────────────────────────────────────────────────────
@router.post("/api/dashboard/org/import/upload")
async def org_import_upload(platform: str = Form("other"), file: UploadFile = File(...),
                            user: dict[str, Any] = Depends(_org_importer_stepup)) -> dict[str, Any]:
    raw = await file.read(oi.MAX_BYTES + 1)      # 多读 1 字节就知道超没超（原文件不落盘）
    try:
        scan: dict[str, Any] | None = None
        if platform in oi.PLATFORMS and 0 < len(raw) <= oi.MAX_BYTES:
            # 读表之前先查毒（与其它上传入口同一口径）——拦下 → 422 + 那句话，不读不建批次；来源不对 / 空 / 超大的照原样交给
            # oi.upload 报错（不记查毒记录）
            from poc_pharma.dashboard_api import _scan_or_422
            scan = await _scan_or_422(file.filename or "upload", raw, "org", user)
        out = await oi.upload(_eid(user), _uid(user), platform, file.filename or "upload", raw,
                              viewer=await _viewer(user))
        if scan is not None:
            out = {**out, "scan": scan}
        return out
    except oi.OrgImportError as exc:
        raise _http(exc) from None
    finally:
        del raw


@router.get("/api/dashboard/org/import/batches")
async def org_import_batches(user: dict[str, Any] = Depends(_org_importer_view)) -> dict[str, Any]:
    return {"items": await oi.list_batches(_eid(user), viewer=await _viewer(user))}


@router.get("/api/dashboard/org/import/{batch}")
async def org_import_get(batch: int, user: dict[str, Any] = Depends(_org_importer_view)) -> dict[str, Any]:
    try:
        return await oi.get_batch(_eid(user), batch, viewer=await _viewer(user))
    except oi.OrgImportError as exc:
        raise _http(exc) from None


@router.get("/api/dashboard/org/import/{batch}/diff.csv")
async def org_import_diff_csv(batch: int, user: dict[str, Any] = Depends(_org_importer_view)) -> Response:
    try:
        text = await oi.diff_csv(_eid(user), batch, viewer=await _viewer(user))
    except oi.OrgImportError as exc:
        raise _http(exc) from None
    return Response(content=("﻿" + text).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="org_import_{int(batch)}.csv"'})


@router.post("/api/dashboard/org/import/{batch}/map")
async def org_import_map(batch: int, body: ImportMapBody,
                         user: dict[str, Any] = Depends(_org_importer_stepup)) -> dict[str, Any]:
    opts: dict[str, Any] = {"dept_sep": body.dept_sep, "strip_root": body.strip_root,
                            "infer_from_dept_head": body.infer_from_dept_head,
                            "left_values": [str(x)[:40] for x in body.left_values[:50]]
                            if body.left_values is not None else None}
    try:
        return await oi.map_columns(_eid(user), _uid(user), batch, body.column_map, opts, viewer=await _viewer(user))
    except oi.OrgImportError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/org/import/{batch}/resolve")
async def org_import_resolve(batch: int, body: ImportResolveBody,
                             user: dict[str, Any] = Depends(_org_importer_stepup)) -> dict[str, Any]:
    try:
        return await oi.resolve(_eid(user), _uid(user), batch, body.row, body.choice, viewer=await _viewer(user))
    except oi.OrgImportError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/org/import/{batch}/apply")
async def org_import_apply(batch: int, body: ImportApplyBody,
                           user: dict[str, Any] = Depends(_org_importer_stepup)) -> dict[str, Any]:
    """确认生效（再验身·改了组织架构）。「一并停用」只老板能带：生效后逐个走「停用员工」同一个函数。"""
    if body.also_disable_uids and user.get("role") != "boss":
        raise HTTPException(status_code=403, detail="无权访问此功能")
    check = None
    viewer = await _viewer(user)
    if user.get("role") != "boss":          # 管理员导入——改到范围外的人 / 部门整批拒
        adm = await _admin_of(user)
        if adm is None or _uid(user) is None:
            raise _denied()
        check = og.import_scope_check(adm["scope"], int(_uid(user) or 0))
    before = await _snap(_eid(user))        # 生效前后各读一次库，比出调岗的人（收回旧上级的下发 / 相关代批与破例）
    try:
        if check is None:
            out = await oi.apply(_eid(user), _uid(user), batch, list(body.excluded_rows),
                                 [int(u) for u in body.also_disable_uids])
        else:
            out = await oi.apply(_eid(user), _uid(user), batch, list(body.excluded_rows),
                                 [int(u) for u in body.also_disable_uids], scope_check=check, viewer=viewer)
    except oi.OrgImportError as exc:
        raise _http(exc) from None
    except og.GrantError as exc:
        raise _scope_http(exc) from None
    disabled: list[int] = []
    failed: list[int] = []
    if body.also_disable_uids:
        from poc_pharma.dashboard_api import DisableEmployeeBody, disable_employee
        for u in dict.fromkeys(int(x) for x in body.also_disable_uids):
            try:
                await disable_employee(DisableEmployeeBody(user_id=u), user)
                disabled.append(u)
            except Exception:  # noqa: BLE001 - 组织架构已生效；停用失败如实回报，老板可到员工页再停
                failed.append(u)
    out.update(disabled=disabled, disable_failed=failed)
    if failed:
        out["warning"] = MSG["no_disable"]
    # 在途审批单按生效后的组织重算；调岗的人当场收回旧上级的下发 / 相关代批与破例
    from poc_pharma.shared import approval_chain
    moved = approval_chain.moved_between(before, await _snap(_eid(user)))
    out["effects"] = await approval_chain.after_org_change(_eid(user), moved or None)
    return out


@router.post("/api/dashboard/org/import/{batch}/undo")
async def org_import_undo(batch: int, body: ImportEmptyBody | None = None,
                          user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    before = await _snap(_eid(user))
    try:
        out = await oi.undo(_eid(user), _uid(user), batch)
    except oi.OrgImportError as exc:
        raise _http(exc) from None
    # 整批撤销导入 → 在途审批单按撤销后的组织重算；撤销导入造成的调岗同样当场收回
    from poc_pharma.shared import approval_chain
    moved = approval_chain.moved_between(before, await _snap(_eid(user)))
    out["effects"] = await approval_chain.after_org_change(_eid(user), moved or None)
    return out


@router.post("/api/dashboard/org/import/{batch}/discard")
async def org_import_discard(batch: int, body: ImportEmptyBody | None = None,
                             user: dict[str, Any] = Depends(_org_importer_stepup)) -> dict[str, Any]:
    try:
        return await oi.discard(_eid(user), _uid(user), batch, viewer=await _viewer(user))
    except oi.OrgImportError as exc:
        raise _http(exc) from None
