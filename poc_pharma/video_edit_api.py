"""对话剪辑路 A v1 的端点（专业视频）：内容中心成片区「剪辑描述」直接点改 = 与对话里让 Aria 改同一份数据。

GET  /api/content/drafts/{id}/edit           剪辑描述（镜头 / 入出点 / 字幕 / 速度 / 转场 / 画幅 / 清晰度与码率 / 帧率 / 版本 / 预览与终版状态）
POST /api/content/drafts/{id}/edit           一组固定编辑操作（shared.video_edit.OPS）= 一版；preview=true 改完接着出草稿预览
POST /api/content/drafts/{id}/edit/undo      撤回上一步 / 回到某一版
POST /api/content/drafts/{id}/edit/render    出片：preview 低清草稿预览 / final 终版（要有当前这一版的预览、带看过的版本号）

正在等老板确认（审批中）的稿子，改 / 撤回要带 confirm_withdraw=true（界面先弹确认框·确认后才带）；没带 → 409「这条正在
等老板确认，改了要重新确认，确定改吗？」（不写库、不撤单）。预览是否过期按当前素材识别结果核对（
content_jobs.render_key）。

挂法与 media_library_api 同款（main.py `app.router.routes.extend`）；鉴权复用 dashboard_api.current_user，可见范围与企业
沿用 content_api._ctx（员工只能动自己的草稿·老板/经理全企业·别人的一律 404）。返回都带 {edit, draft}（draft=content_api.view）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from poc_pharma import content_api, dashboard_api
from poc_pharma.dashboard_api import current_user
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import video_edit as ve

router = APIRouter()

MSG: dict[str, str] = {"too_fast": "操作太频繁了，请稍后再试"}


class EditOpBody(BaseModel):
    """一个固定编辑操作（op 只认 shared.video_edit.OPS）。shot = 第几个镜头（按这组操作开始前的编号·从 1 起·0 = 全部）；
    秒数一律是浮点：head_sec / tail_sec = 按成片里看到的剪掉前后几秒；in_sec / out_sec = 素材视频里的第几秒；seconds = 镜头时长。
    text = 字幕（一行一条·按镜头时长依次出现·空串 = 去掉）；transition = dissolve | cut | fade_black；
    aspect = 9:16 | 4:5 | 3:4 | 1:1 | 16:9 | 17:9 | 2.39:1 | 3:2 | 4:3 | 6:5 | source；res = 720p | 1080p | 1440p | 2160p；
    quality = auto | standard | high | max；mbps = 指定码率；fps = set_fps 的帧率（取值同 RenderBody.fps：auto | source |
    预设 12～120 | 自定义 1～240 的整数或 1001 制式·校验是同一个 video_presets.check_fps）；
    format = 成片设置面板的整组设置（set_format·同 RenderBody 的输出键）。"""
    model_config = ConfigDict(extra="ignore")
    op: str = ""
    shot: int | None = None
    to: int | None = None
    media_id: str | None = None
    head_sec: float | None = None
    tail_sec: float | None = None
    in_sec: float | None = None
    out_sec: float | None = None
    seconds: float | None = None
    text: str | None = None
    speed: float | None = None
    transition: str | None = None
    aspect: str | None = None
    res: str | None = None
    quality: str | None = None
    mbps: float | None = None
    fps: int | float | str | None = None
    format: dict[str, Any] | None = None
    segment: int | None = None          # add_shot / replace_media：用素材的第几段（素材库按镜头自动切好的段·从 1 起）


class EditBody(BaseModel):
    """base_rev = 界面读到的版本号（期间别人改过 → 409，不拿旧编号改错镜头）；preview = 改完接着出草稿预览；
    confirm_withdraw = 稿子正在等老板确认时，员工已在确认框里点了「确定」（改了会撤回审批、要重新确认）。"""
    model_config = ConfigDict(extra="ignore")
    ops: list[EditOpBody] = []
    base_rev: int | None = None
    preview: bool = False
    confirm_withdraw: bool = False


class EditUndoBody(BaseModel):
    """to_rev 不给 = 撤回上一步；给 = 回到历史里的那一版。confirm_withdraw 同 EditBody。"""
    model_config = ConfigDict(extra="ignore")
    to_rev: int | None = None
    base_rev: int | None = None
    confirm_withdraw: bool = False


class EditRenderBody(BaseModel):
    """mode = preview（低清草稿预览）| final（终版·rev 必带 = 看过预览的那一版）。"""
    model_config = ConfigDict(extra="ignore")
    mode: str = "preview"
    rev: int | None = None


async def _rate_limit(key: str, per_min: int, msg: str) -> None:
    """与内容中心同一个限流（测试把 content_api._rate_limit 换成空函数时这里一起生效）。"""
    fn = getattr(content_api, "_rate_limit", dashboard_api._rate_limit)
    await fn(key, per_min, msg)


def _url(did: int) -> Any:
    return lambda name: content_api._url(did, name)


async def _out(user: dict[str, Any], eid: int, d: dict[str, Any]) -> dict[str, Any]:
    spec, mat = await ve.base_of(d)
    eff = await cj.effective_media(eid, d)     # 素材识别合并结果只读一次：剪辑视图与草稿视图同一份（预览过期判定一致）
    return {"edit": ve.view(d, spec, mat, url=_url(int(d["id"])), eff=eff),
            "draft": await content_api._view(d, user, eid, eff=eff)}


def _ops(body: EditBody) -> list[dict[str, Any]]:
    return [{k: v for k, v in o.model_dump().items() if v is not None} for o in body.ops]


@router.get("/api/content/drafts/{draft_id}/edit")
async def get_edit(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """剪辑描述（只读·还没剪过的草稿给按默认值现算的起始剪辑描述·不写库）。"""
    eid = await content_api._ctx(user)
    try:
        d = await ve.load(content_api._with_eid(user, eid), eid, draft_id)
        return await _out(user, eid, d)
    except cs.ContentError as exc:
        raise content_api._err(exc) from None


@router.post("/api/content/drafts/{draft_id}/edit")
async def post_edit(draft_id: int, body: EditBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """一组固定编辑操作（= 一版·改了就回草稿·审批中的单自动撤回）。返回 {edit, draft, changed, rev, hints, preview_queued}。"""
    eid = await content_api._ctx(user)
    await _rate_limit(f"content:edit:{eid}:{cs.actor_key(user)}", 60, MSG["too_fast"])
    try:
        res = await ve.edit(content_api._with_eid(user, eid), eid, draft_id, _ops(body), base_rev=body.base_rev,
                            preview=body.preview, confirm_withdraw=body.confirm_withdraw)
        out = await _out(user, eid, res["draft"])
    except cs.ContentError as exc:
        raise content_api._err(exc) from None
    return {**out, "changed": res["changed"], "rev": res["rev"], "hints": res["hints"],
            "preview_queued": res["preview_queued"], "preview_error": res.get("preview_error") or ""}


@router.post("/api/content/drafts/{draft_id}/edit/undo")
async def post_undo(draft_id: int, body: EditUndoBody | None = None,
                    user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid = await content_api._ctx(user)
    await _rate_limit(f"content:edit:{eid}:{cs.actor_key(user)}", 60, MSG["too_fast"])
    b = body or EditUndoBody()
    try:
        res = await ve.undo(content_api._with_eid(user, eid), eid, draft_id, to_rev=b.to_rev, base_rev=b.base_rev,
                            confirm_withdraw=b.confirm_withdraw)
        out = await _out(user, eid, res["draft"])
    except cs.ContentError as exc:
        raise content_api._err(exc) from None
    return {**out, "rev": res["rev"], "back_to": res["back_to"]}


@router.post("/api/content/drafts/{draft_id}/edit/render")
async def post_render(draft_id: int, body: EditRenderBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid = await content_api._ctx(user)
    await _rate_limit(f"content:editrender:{eid}:{cs.actor_key(user)}", 20, MSG["too_fast"])
    if body.mode not in ve.MODES:
        raise HTTPException(status_code=400, detail=ve.MSG["bad_mode"])
    try:
        res = await ve.render(content_api._with_eid(user, eid), eid, draft_id, body.mode, body.rev)
        out = await _out(user, eid, res["draft"])
    except cs.ContentError as exc:
        raise content_api._err(exc) from None
    return {**out, "mode": res["mode"], "queued": res["queued"]}
