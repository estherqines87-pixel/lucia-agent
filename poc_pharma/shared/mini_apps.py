"""说一句话生成小应用：巡检表、报名表、简单审批流程。

**只做声明式**：一个小应用 = 一段数据描述（名字 / 类型 / 要填的字段 / 审批步骤），字段类型与审批人类型都是固定枚举；**
不生成任何可执行代码、不能导出成独立运行的应用**——只在 Lucia 里打开、填写、审批，数据存在本企业库（biz_docs）。（必须
绑定在我们的系统里，不能单独使用。）
  · 类型：form 表单（报名表等）/ checklist 检查表（巡检表：每项「正常 / 异常」+ 备注）/ approval 审批（填完按步骤逐级批）；
  · 字段类型：text / textarea / number / date / select / multi / checkbox / check（检查项）；
  · 审批人：某个角色（经理 / 老板）/ 某个人 / 提交人的上级（按组织架构·没设组织 → 老板）；最多 5 步。
「说一句话」两条路：① 对 Nova / Esther 说（lucia_action create_mini_app → 确认卡）；② 页面「用一句话生成」（模型只出上面那种
数据描述，规范化后给老板预览改完再保存）。两条路最后都过 `normalize`（认不得的类型 / 字段一律丢掉或报错）。
谁能建：老板和经理；谁能填：老板设的角色（不设 = 全员）；谁能看全部记录：老板、经理与审批人（提交人看自己的）。
文本值过价格红线文本侧 rx_scrub（受管制品名 + 价格同现 → 抹价）。总开关 FF_MINI_APPS（企业级·出厂开）。
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

FLAG = "FF_MINI_APPS"
KIND = "mini_app"
REC = "mini_record"
KINDS = ("form", "checklist", "approval")
KIND_CN = {"form": "表单", "checklist": "检查表", "approval": "审批"}
FIELD_TYPES = ("text", "textarea", "number", "date", "select", "multi", "checkbox", "check")
TYPE_CN = {"text": "文字", "textarea": "多行文字", "number": "数字", "date": "日期", "select": "单选", "multi": "多选",
           "checkbox": "是 / 否", "check": "检查项（正常 / 异常）"}
ROLE_CN = {"boss": "老板", "manager": "经理", "sales": "销售", "ops": "运营", "default": "只读"}
MAX_APPS, MAX_FIELDS, MAX_STEPS, MAX_OPTIONS = 50, 30, 5, 20
PURPOSE = "mini_app"

MSG = {
    "off": "小应用功能已关闭（老板可在「助手与自动化」页打开）",
    "name": "请给小应用起个名字（最多 20 个字）",
    "kind": "小应用类型只能是表单、检查表或审批",
    "fields": "至少要有一个要填的字段（最多 30 个）",
    "steps": "审批类小应用至少要有一步审批（最多 5 步）",
    "options": "单选 / 多选字段要写选项",
    "too_many": "每家公司最多 50 个小应用",
    "not_found": "没有这个小应用",
    "rec_nf": "没有这条记录",
    "role": "只有老板和经理能建小应用",
    "no_fill": "这个小应用你暂时不能填写",
    "required": "有必填项没填",
    "bad_value": "有一项填得不对",
    "not_yours": "这一步不归你审批",
    "done": "这条记录已经处理完了",
    "draft": "没能从这句话生成小应用，请换个说法或直接手动建",
}


class MiniAppError(ValueError):
    pass


def _clip(v: Any, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def _norm_field(f: dict[str, Any], i: int) -> dict[str, Any] | None:
    label = _clip(f.get("label"), 30)
    if not label:
        return None
    ftype = str(f.get("type") or "text")
    if ftype not in FIELD_TYPES:
        ftype = "text"
    out: dict[str, Any] = {"key": f"f{i + 1}", "label": label, "type": ftype, "required": bool(f.get("required"))}
    if ftype in ("select", "multi"):
        opts = f.get("options") or []
        if isinstance(opts, str):
            opts = re.split(r"[/、，,；;|]+", opts)
        clean = [o for o in dict.fromkeys(_clip(o, 30) for o in opts) if o][:MAX_OPTIONS]
        if not clean:
            raise MiniAppError(MSG["options"])
        out["options"] = clean
    return out


def _norm_step(s: Any) -> dict[str, Any] | None:
    if isinstance(s, str):
        s = {"name": s, "approver": s}
    if not isinstance(s, dict):
        return None
    ap = s.get("approver")
    if isinstance(ap, str):
        txt = ap.strip()
        role = next((k for k, v in ROLE_CN.items() if txt in (k, v)), "")
        if role in ("boss", "manager"):
            ap = {"type": "role", "role": role}
        elif txt in ("上级", "直属上级", "提交人的上级", "submitter_manager"):
            ap = {"type": "submitter_manager"}
        else:
            ap = {"type": "role", "role": "boss"}
    if not isinstance(ap, dict):
        return None
    t = str(ap.get("type") or "")
    if t == "role" and ap.get("role") in ("boss", "manager"):
        a: dict[str, Any] = {"type": "role", "role": ap["role"]}
    elif t == "user" and str(ap.get("uid") or "").isdigit():
        a = {"type": "user", "uid": int(ap["uid"])}
    elif t == "submitter_manager":
        a = {"type": "submitter_manager"}
    else:
        return None
    return {"name": _clip(s.get("name"), 20) or step_label({"approver": a}), "approver": a}


def step_label(s: dict[str, Any]) -> str:
    a = s.get("approver") or {}
    if a.get("type") == "role":
        return f"{ROLE_CN.get(str(a.get('role')), '老板')}审批"
    if a.get("type") == "user":
        return "指定人审批"
    return "上级审批"


def normalize(body: dict[str, Any]) -> dict[str, Any]:
    """任何来源（界面 / 对话 / 模型草稿）的描述 → 规范形状。认不得的丢掉；关键缺失 → MiniAppError。"""
    name = _clip(body.get("name"), 20)
    if not name:
        raise MiniAppError(MSG["name"])
    kind = str(body.get("kind") or "form")
    if kind not in KINDS:
        raise MiniAppError(MSG["kind"])
    raw = [f for f in (body.get("fields") or []) if isinstance(f, dict)][:MAX_FIELDS]
    fields = [x for x in (_norm_field(f, i) for i, f in enumerate(raw)) if x]
    for i, f in enumerate(fields):
        f["key"] = f"f{i + 1}"
    if not fields:
        raise MiniAppError(MSG["fields"])
    steps = [x for x in (_norm_step(s) for s in (body.get("steps") or [])[:MAX_STEPS]) if x] if kind == "approval" else []
    if kind == "approval" and not steps:
        raise MiniAppError(MSG["steps"])
    roles = [r for r in dict.fromkeys(str(x) for x in (body.get("roles") or [])) if r in ROLE_CN and r != "boss"]
    return {"name": name, "kind": kind, "desc": _clip(body.get("desc"), 200), "fields": fields, "steps": steps,
            "roles": roles}


def body_from_chat(p: dict[str, Any]) -> dict[str, Any]:
    """对话里同事给的参数（app_name / app_kind / app_fields / app_steps / app_roles）→ 界面同形。"""
    fields = []
    for f in p.get("app_fields") or []:
        if isinstance(f, dict):
            fields.append(f)
        elif isinstance(f, str) and f.strip():
            parts = [x.strip() for x in re.split(r"[:：]", f, maxsplit=2)]
            tname = {v: k for k, v in TYPE_CN.items()}.get(parts[1], parts[1]) if len(parts) > 1 else "text"
            fields.append({"label": parts[0], "type": tname, "options": parts[2] if len(parts) > 2 else []})
    kind = str(p.get("app_kind") or ("approval" if p.get("app_steps") else "form"))
    kind = {v: k for k, v in KIND_CN.items()}.get(kind, kind)
    return {"name": p.get("app_name"), "kind": kind, "desc": p.get("app_desc") or "", "fields": fields,
            "steps": list(p.get("app_steps") or []), "roles": list(p.get("app_roles") or [])}


# ── 小应用：建 / 改 / 看 ───────────────────────────────────────────────────────
def _manager(user: dict[str, Any]) -> bool:
    return user.get("role") in ("boss", "manager")


def can_fill(spec: dict[str, Any], role: str) -> bool:
    return role in ("boss", "manager") or not spec.get("roles") or role in spec["roles"]


def view(doc: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    return {"id": doc["id"], "status": doc.get("status"), **(doc.get("data") or {}),
            "created_at": biz_store.iso(doc.get("created_at"))}


async def create(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    if not _manager(user):
        raise MiniAppError(MSG["role"])
    spec = normalize(body)
    eid = user.get("enterprise_id")
    if len(await biz_store.store().list(KIND, eid, limit=200)) >= MAX_APPS:
        raise MiniAppError(MSG["too_many"])
    did = await biz_store.store().insert(KIND, eid, spec, status="active", owner_uid=_uid(user))
    _audit("mini_app_created", eid=eid, id=did, kind=spec["kind"], fields=len(spec["fields"]))
    return view(await biz_store.store().get(KIND, eid, did) or {"id": did, "data": spec})


async def _app(user: dict[str, Any], app_id: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(KIND, user.get("enterprise_id"), int(app_id))
    if not doc:
        raise MiniAppError(MSG["not_found"])
    return doc


async def update(user: dict[str, Any], app_id: int, body: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    if not _manager(user):
        raise MiniAppError(MSG["role"])
    doc = await _app(user, app_id)
    spec = normalize(body)
    await biz_store.store().update(KIND, user.get("enterprise_id"), doc["id"], {"data": spec})
    return view(await biz_store.store().get(KIND, user.get("enterprise_id"), doc["id"]) or doc)


async def set_status(user: dict[str, Any], app_id: int, status: str) -> None:
    from poc_pharma.shared import biz_store
    if not _manager(user) or status not in ("active", "disabled"):
        raise MiniAppError(MSG["role"])
    doc = await _app(user, app_id)
    await biz_store.store().update(KIND, user.get("enterprise_id"), doc["id"], {"status": status})


async def remove(user: dict[str, Any], app_id: int) -> None:
    from poc_pharma.shared import biz_store
    if not _manager(user):
        raise MiniAppError(MSG["role"])
    doc = await _app(user, app_id)
    await biz_store.store().delete(KIND, user.get("enterprise_id"), doc["id"])


async def list_for(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    role = str(user.get("role") or "default")
    docs = await biz_store.store().list(KIND, user.get("enterprise_id"), limit=200)
    return [view(d) for d in docs if _manager(user) or (d.get("status") == "active" and can_fill(d["data"], role))]


async def draft_from_sentence(user: dict[str, Any], sentence: str) -> dict[str, Any]:
    """页面「用一句话生成」：模型只出数据描述（不出代码），规范化后返回给老板预览（不保存）。"""
    from poc_pharma.shared import biz_llm
    if not _manager(user):
        raise MiniAppError(MSG["role"])
    material, _flag = biz_llm.as_material(sentence, 1000)
    system = content_text("business.mini_app_sys")
    res = await biz_llm.structure(user.get("enterprise_id"), system, material, purpose=PURPOSE, max_tokens=1500,
                                  tag="request")
    if not res:
        raise MiniAppError(MSG["draft"])
    try:
        return normalize(await biz_llm.scrub(res))
    except MiniAppError:
        raise MiniAppError(MSG["draft"]) from None


# ── 记录：填写 / 审批 ──────────────────────────────────────────────────────────
async def _clean_values(spec: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import rx_scrub
    out: dict[str, Any] = {}
    for f in spec["fields"]:
        v = (values or {}).get(f["key"])
        t = f["type"]
        if v in (None, "", []):
            if f.get("required") and t not in ("checkbox",):
                raise MiniAppError(MSG["required"])
            continue
        if t in ("text", "textarea"):
            out[f["key"]] = await rx_scrub.scrub_text(str(v)[: 500 if t == "text" else 3000])
        elif t == "number":
            try:
                out[f["key"]] = float(v)
            except (TypeError, ValueError):
                raise MiniAppError(MSG["bad_value"]) from None
        elif t == "date":
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(v)):
                raise MiniAppError(MSG["bad_value"])
            out[f["key"]] = str(v)
        elif t == "select":
            if str(v) not in f.get("options", []):
                raise MiniAppError(MSG["bad_value"])
            out[f["key"]] = str(v)
        elif t == "multi":
            vals = [str(x) for x in (v if isinstance(v, list) else [v])]
            if any(x not in f.get("options", []) for x in vals):
                raise MiniAppError(MSG["bad_value"])
            out[f["key"]] = vals
        elif t == "checkbox":
            out[f["key"]] = bool(v)
        elif t == "check":
            st = v.get("state") if isinstance(v, dict) else v
            if st not in ("ok", "bad"):
                raise MiniAppError(MSG["bad_value"])
            note = await rx_scrub.scrub_text(str(v.get("note") or "")[:300]) if isinstance(v, dict) else ""
            out[f["key"]] = {"state": st, "note": note}
    return out


async def _approvers(eid: Any, step: dict[str, Any], submitter: int) -> list[int]:
    """这一步谁能批（账号号码）。角色 → 本企业该角色的在岗账号；上级 → 组织架构最近的上级，没有 → 老板。

    **提交人本人一律不算审批人**（原来按角色取会把提交人自己算进去 = 自己批自己）；排掉之后没人 → 上送老板（提交人自己
    就是老板、又没有别的老板时才是他本人——老板本来就能批任何一条）。"""
    from poc_pharma.shared import webauth
    a = step.get("approver") or {}
    members = [m for m in await webauth.list_enterprise_members(int(eid)) if str(m.get("status") or "") == "active"] \
        if eid is not None else []
    bosses = [int(m["user_id"]) for m in members if m.get("role") == "boss"]
    me = int(submitter or 0)

    def _pick(cands: list[int]) -> list[int]:
        out = [u for u in dict.fromkeys(int(x) for x in cands) if u != me]
        return out or [u for u in bosses if u != me] or bosses

    if a.get("type") == "user":
        return _pick([int(a["uid"])] if any(int(m["user_id"]) == int(a["uid"]) for m in members) else bosses)
    if a.get("type") == "submitter_manager":
        try:
            from poc_pharma.shared import org
            chain = org.manager_chain(int(submitter), eid=int(eid) if eid is not None else None)
        except Exception:  # noqa: BLE001
            chain = []
        return _pick(list(chain[:1]) if chain else bosses)
    role = str(a.get("role") or "boss")
    return _pick([int(m["user_id"]) for m in members if m.get("role") == role] or bosses)


async def submit(user: dict[str, Any], app_id: int, values: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await _app(user, app_id)
    spec = doc["data"]
    if doc.get("status") != "active" or not can_fill(spec, str(user.get("role") or "default")):
        raise MiniAppError(MSG["no_fill"])
    clean = await _clean_values(spec, values)
    eid, uid = user.get("enterprise_id"), int(user.get("user_id") or 0)
    now = datetime.now(UTC).isoformat()
    data: dict[str, Any] = {"app_id": doc["id"], "app_name": spec["name"], "values": clean, "step": 0,
                            "approvers": [], "history": [{"at": now, "by": uid, "action": "submit"}],
                            "by_name": str(user.get("name") or user.get("account") or "")}
    status = "done"
    if spec["kind"] == "approval":
        data["approvers"] = await _approvers(eid, spec["steps"][0], uid)
        status = "pending"
    rid = await biz_store.store().insert(REC, eid, data, status=status, owner_uid=uid, ref=f"app{doc['id']}")
    if status == "pending":
        await _tell(eid, data["approvers"], f"「{spec['name']}」有一条待你审批（{spec['steps'][0]['name']}）："
                                             f"{data['by_name']} 提交。请到「助手与自动化 › 小应用」处理")
    _audit("mini_record_submitted", eid=eid, app=doc["id"], id=rid, status=status)
    return {"id": rid, "status": status}


def _rec_view(r: dict[str, Any], spec: dict[str, Any] | None = None) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    d = r.get("data") or {}
    step_name = ""
    if spec and r.get("status") == "pending" and int(d.get("step") or 0) < len(spec.get("steps") or []):
        step_name = spec["steps"][int(d.get("step") or 0)]["name"]
    return {"id": r["id"], "status": r.get("status"), "app_id": d.get("app_id"), "app_name": d.get("app_name"),
            "values": d.get("values") or {}, "by": r.get("owner_uid"), "by_name": d.get("by_name", ""),
            "step": d.get("step"), "step_name": step_name, "approvers": d.get("approvers") or [],
            "history": d.get("history") or [], "created_at": biz_store.iso(r.get("created_at"))}


async def records(user: dict[str, Any], app_id: int) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    doc = await _app(user, app_id)
    uid = int(user.get("user_id") or 0)
    rows = await biz_store.store().list(REC, user.get("enterprise_id"), ref=f"app{doc['id']}", limit=500)
    out = []
    for r in rows:
        d = r.get("data") or {}
        if _manager(user) or int(r.get("owner_uid") or -1) == uid or uid in (d.get("approvers") or []) \
                or any(h.get("by") == uid for h in d.get("history") or []):
            out.append(_rec_view(r, doc["data"]))
    return out


async def inbox(user: dict[str, Any]) -> list[dict[str, Any]]:
    """等我审批的记录（老板能看全部等待中的）。"""
    from poc_pharma.shared import biz_store
    uid = int(user.get("user_id") or 0)
    rows = await biz_store.store().list(REC, user.get("enterprise_id"), status=("pending",), limit=500)
    return [_rec_view(r) for r in rows if user.get("role") == "boss" or uid in (r["data"].get("approvers") or [])]


async def decide(user: dict[str, Any], rec_id: int, action: str, comment: str = "") -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    eid, uid = user.get("enterprise_id"), int(user.get("user_id") or 0)
    r = await biz_store.store().get(REC, eid, int(rec_id))
    if not r:
        raise MiniAppError(MSG["rec_nf"])
    if r.get("status") != "pending":
        raise MiniAppError(MSG["done"])
    d = dict(r["data"])
    if user.get("role") != "boss" and uid not in (d.get("approvers") or []):
        raise MiniAppError(MSG["not_yours"])
    if user.get("role") != "boss" and uid == int(r.get("owner_uid") or 0):
        raise MiniAppError(MSG["not_yours"])   # 自己提交的不能自己批（老板除外·老板本来就能批任何一条）
    app = await biz_store.store().get(KIND, eid, int(d.get("app_id") or 0))
    steps = (app or {}).get("data", {}).get("steps") or []
    now = datetime.now(UTC).isoformat()
    step = int(d.get("step") or 0)
    d["history"] = list(d.get("history") or []) + [{"at": now, "by": uid, "action": "approve" if action == "approve" else "reject",
                                                     "step": step, "comment": _clip(comment, 300)}]
    # 只在「还是待审批、还停在我看到的这一步」时才改（两个人同时点 → 后到的改不动·不再互相覆盖）
    expect = {"expect_status": "pending", "expect_data": {"step": step}}
    if action != "approve":
        if not await biz_store.store().update(REC, eid, r["id"], {"status": "rejected", "data": {**d, "approvers": []}},
                                              **expect):
            raise MiniAppError(MSG["done"])
        await _tell(eid, [int(r.get("owner_uid") or 0)], f"你提交的「{d.get('app_name')}」被驳回"
                                                          + (f"：{_clip(comment, 100)}" if comment else ""))
        return {"status": "rejected"}
    if step + 1 < len(steps):
        d["step"] = step + 1
        d["approvers"] = await _approvers(eid, steps[step + 1], int(r.get("owner_uid") or 0))
        if not await biz_store.store().update(REC, eid, r["id"], {"data": d}, **expect):
            raise MiniAppError(MSG["done"])
        await _tell(eid, d["approvers"], f"「{d.get('app_name')}」有一条待你审批（{steps[step + 1]['name']}）："
                                         f"{d.get('by_name', '')} 提交。请到「助手与自动化 › 小应用」处理")
        return {"status": "pending", "step": d["step"]}
    if not await biz_store.store().update(REC, eid, r["id"], {"status": "approved", "data": {**d, "approvers": []}},
                                          **expect):
        raise MiniAppError(MSG["done"])
    await _tell(eid, [int(r.get("owner_uid") or 0)], f"你提交的「{d.get('app_name')}」已审批通过")
    return {"status": "approved"}


async def _tell(eid: Any, uids: list[int], text: str) -> None:
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        for u in [x for x in dict.fromkeys(uids) if x][:10]:
            await notify_secretary(text, from_agent="orchestrator", eid=eid, to_uid=int(u))
    except Exception:  # noqa: BLE001
        pass


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user.get("user_id"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass
