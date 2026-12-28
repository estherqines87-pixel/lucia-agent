"""对话里说一句话建东西（118 专项小助手 / 120 小应用）——接在「对话里控制系统」的确认卡上。

同事（Nova / Esther）听懂要建什么、把结构化参数交给 main 的 `/api/internal/sys-action`；这里只做两件事：
  · propose：把参数规范化成「要建的样子」，返回确认卡的标题与几行说明（认不出 / 不合规 → 人话错误·不出卡）；
  · execute：老板点「确认」后，调用界面按钮背后的**同一个函数**真去建（权限、上限、规范化与界面完全相同）。
认人、角色闸、外来内容升档、一卡只执行一次、10 分钟过期全在 sys_actions_api，这里不重复。
"""
from __future__ import annotations

from typing import Any

ACTIONS: frozenset[str] = frozenset({"create_assistant", "create_mini_app"})
# 只由页面按钮发起的确认卡（同事提议不了）：面谈纪要「更新客户资料」
PAGE_ACTIONS: frozenset[str] = frozenset({"face_meeting_apply"})


def _as_list(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    if isinstance(v, str):
        import re
        return [x.strip() for x in re.split(r"[、，,；;\n]+", v) if x.strip()]
    return []


async def _assistant_body(user: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    """对话参数 → 界面同形的助手设置（能力名按中文名认、资料名按本企业资料认）。"""
    from poc_pharma.shared import custom_assistants as ca
    caps = _as_list(p.get("assistant_capabilities"))
    groups = ca.match_groups(caps) if caps else []
    kb = _as_list(p.get("assistant_kb"))
    if kb and any(k in ("全部", "全部资料", "所有资料", "all") for k in kb):
        kb_mode, sources = "all", []
    elif kb:
        names = await ca.kb_source_names(user.get("enterprise_id"))
        sources = []
        for k in kb:
            hit = [n for n in names if k == n] or [n for n in names if k in n]
            if not hit:
                raise ca.AssistantError(f"知识库里没找到资料「{k}」。")
            sources.extend(hit[:5])
        kb_mode = "selected"
    else:
        kb_mode, sources = ("all" if ca.GROUP_KB in groups else "none"), []
    return {"name": p.get("assistant_name"), "purpose": p.get("assistant_purpose"), "groups": groups,
            "kb_mode": kb_mode, "kb_sources": sources, "roles": _as_list(p.get("assistant_roles"))}


async def propose(user: dict[str, Any], action: str, p: dict[str, Any]) -> dict[str, Any]:
    """→ {"card": {params, title, lines}} 或 {"error": 人话}。"""
    from poc_pharma.shared import runtime_flags
    if action == "create_assistant":
        from poc_pharma.shared import capability_policy as cp
        from poc_pharma.shared import custom_assistants as ca
        if not runtime_flags.is_on_for(user.get("enterprise_id"), ca.FLAG):
            return {"error": ca.MSG["off"]}
        try:
            body = await _assistant_body(user, p)
            spec = await ca.normalize(body, kb_names=await ca.kb_source_names(user.get("enterprise_id")))
        except ca.AssistantError as exc:
            return {"error": str(exc)}
        names = ["查公司资料" if g == ca.GROUP_KB else cp.GROUPS.get(g, (g,))[0] for g in spec["groups"]]
        kb_line = {"all": "全部公司资料", "none": "不挂资料"}.get(spec["kb_mode"]) or "、".join(spec["kb_sources"][:8])
        who = "、".join(ca.ROLE_CN[r] for r in spec["roles"]) or "只有老板"
        lines = [f"名字：{spec['name']}", f"能做：{'、'.join(names)}", f"资料：{kb_line}",
                 f"谁能用：老板{('、' + who) if spec['roles'] else '（只有老板）'}",
                 f"由 {ca.HOSTS[spec['host']]} 托管（权限、价格红线、审批照旧）"]
        if spec["purpose"]:
            # 原来只显示前 160 字、不带省略号，确认后却是全文（≤1500 字）进助手的系统提示——老板点确认前看到的必须就是生效的全文
            lines.append(f"职责（全文·确认后原样生效·共 {len(spec['purpose'])} 字）：{spec['purpose']}")
        return {"card": {"params": body, "title": f"新建专项助手「{spec['name']}」", "lines": lines}}
    if action == "create_mini_app":
        from poc_pharma.shared import mini_apps as ma
        if not runtime_flags.is_on_for(user.get("enterprise_id"), ma.FLAG):
            return {"error": ma.MSG["off"]}
        try:
            body = ma.body_from_chat(p)
            spec = ma.normalize(body)
        except ma.MiniAppError as exc:
            return {"error": str(exc)}
        lines = [f"名字：{spec['name']}（{ma.KIND_CN[spec['kind']]}）",
                 "要填：" + "、".join(f"{f['label']}（{ma.TYPE_CN[f['type']]}）" for f in spec["fields"][:12])
                 + (f" 等 {len(spec['fields'])} 项" if len(spec["fields"]) > 12 else "")]
        if spec["steps"]:
            lines.append("审批：" + " → ".join(s["name"] for s in spec["steps"]))
        lines.append("谁能填：" + ("、".join(ma.ROLE_CN[r] for r in spec["roles"]) if spec["roles"] else "全员"))
        lines.append("只在 Lucia 里打开和填写，数据存在本公司，不能导出成单独的应用")
        return {"card": {"params": body, "title": f"新建小应用「{spec['name']}」", "lines": lines}}
    return {"error": "这个操作暂不支持"}


async def execute(user: dict[str, Any], action: str, params: dict[str, Any]) -> dict[str, Any]:
    """确认后真建（与界面按钮同一个函数）。业务拒绝 → HTTPException 400（确认卡可改正后再点）。"""
    from fastapi import HTTPException
    if action == "create_assistant":
        from poc_pharma.shared import custom_assistants as ca
        try:
            return {"ok": True, "assistant": await ca.create(user, params)}
        except ca.AssistantError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    if action == "create_mini_app":
        from poc_pharma.shared import mini_apps as ma
        try:
            return {"ok": True, "app": await ma.create(user, params)}
        except ma.MiniAppError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    if action == "face_meeting_apply":
        from poc_pharma.shared import face_meeting as fm
        try:
            return await fm.apply_profile(user, params)
        except fm.MeetingError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    raise HTTPException(status_code=400, detail="这个操作不能执行")
