"""线下面谈记录接口（逻辑在 shared/face_meeting）。

  POST /api/dashboard/face-meetings/upload            上传录音（multipart：file / customer / title）→ 后台整理
  GET  /api/dashboard/face-meetings                   列表（本人的；老板看全部）
  GET  /api/dashboard/face-meetings/{id}              详情（纪要 + 分人转写）
  POST /api/dashboard/face-meetings/{id}/speakers     改说话人名（「说话人1」→「我」）
  POST /api/dashboard/face-meetings/{id}/resummarize  按改过的名字重新整理（扣积分）
  POST /api/dashboard/face-meetings/{id}/propose-profile  更新客户资料 → 返回确认卡（确认走 /api/dashboard/sys-actions/{id}/confirm）
  POST /api/dashboard/face-meetings/{id}/delete
  GET  /api/dashboard/todos  ·  POST /api/dashboard/todos/{id}/done      本人的跟进待办
"""
from __future__ import annotations

import os
import tempfile
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()
_AUDIO_EXT = (".m4a", ".mp3", ".wav", ".webm", ".ogg", ".oga", ".aac", ".amr", ".mp4", ".mov", ".3gp", ".flac", ".opus")


def _cu() -> Any:
    from poc_pharma.dashboard_api import current_user
    return current_user


class SpeakersBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    names: dict[str, str] = Field(default_factory=dict)


class ProfileBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    customer: str = Field(default="", max_length=200)
    fields: dict[str, str] = Field(default_factory=dict)


class DoneBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    done: bool = True


def _gate(user: dict[str, Any]) -> None:
    from poc_pharma.shared import face_meeting as fm
    from poc_pharma.shared import runtime_flags
    if not runtime_flags.is_on_for(user.get("enterprise_id"), fm.FLAG):
        raise HTTPException(status_code=403, detail=fm.MSG["off"])


def _bad(exc: Exception) -> HTTPException:
    from poc_pharma.shared import face_meeting as fm
    return HTTPException(status_code=404 if str(exc) == fm.MSG["not_found"] else 400, detail=str(exc))


@router.post("/api/dashboard/face-meetings/upload")
async def upload_meeting(file: UploadFile = File(...), customer: str = Form(""), title: str = Form(""),
                         user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import face_meeting as fm
    _gate(user)
    await d._points_gate(user)          # 整理纪要要调模型：先过积分闸，再钉计费（后台任务继承这个上下文）
    d._set_billing_ctx(user)
    ext = os.path.splitext(str(file.filename or ""))[1].lower()
    if ext not in _AUDIO_EXT:
        ext = ".m4a"
    cap = fm.max_bytes()
    fd, path = tempfile.mkstemp(prefix="qkfm_", suffix=ext)     # 0600·处理完立刻删
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > cap:
                    raise HTTPException(status_code=413, detail=fm.MSG["too_big"])
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail=fm.MSG["empty"])
        # 整理之前先查毒（录音可能很大 → 按落盘路径扫）；拦下 → 422 + 那句话，临时文件当场删、不转写不留存
        await d._scan_or_422(str(file.filename or "录音"), None, "meeting", user, path=path)
    except BaseException:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    did = await fm.start(user, path, title=title, customer=customer)
    return {"ok": True, "id": did, "status": "processing"}


@router.get("/api/dashboard/face-meetings")
async def list_meetings(user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import biz_store, runtime_flags
    from poc_pharma.shared import face_meeting as fm
    eid = user.get("enterprise_id")
    owner = None if user.get("role") == "boss" else int(user.get("user_id") or 0)
    rows = await biz_store.store().list(fm.KIND, eid, owner_uid=owner, limit=200)
    from poc_pharma.shared import compute_guard
    names = await compute_guard.restricted_names()      # 读出时按此刻名单再过价格红线（一次读名单）
    return {"enabled": runtime_flags.is_on_for(eid, fm.FLAG), "items": [await fm.view_now(r, names=names) for r in rows],
            "keep_days": fm.keep_days()}


@router.get("/api/dashboard/face-meetings/{did}")
async def get_meeting(did: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import face_meeting as fm
    try:
        return await fm.view_now(await fm.get_for(user, did), full=True)
    except fm.MeetingError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/face-meetings/{did}/speakers")
async def rename_speakers(did: int, body: SpeakersBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import face_meeting as fm
    try:
        return await fm.rename_speakers(user, did, body.names)
    except fm.MeetingError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/face-meetings/{did}/resummarize")
async def resummarize(did: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import face_meeting as fm
    _gate(user)
    try:
        doc = await fm.get_for(user, did)
    except fm.MeetingError as exc:
        raise _bad(exc) from None
    if doc.get("status") == "processing":
        raise HTTPException(status_code=409, detail=fm.MSG["busy"])
    await d._points_gate(user)
    d._set_billing_ctx(user)
    ok = await fm.summarize(user.get("enterprise_id"), int(doc.get("owner_uid") or 0), int(did))
    return {"ok": ok, **(await fm.view_now(await fm.get_for(user, did), full=True))}


@router.post("/api/dashboard/face-meetings/{did}/propose-profile")
async def propose_profile(did: int, body: ProfileBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import face_meeting as fm
    _gate(user)
    try:
        return {"ok": True, "card": await fm.propose_profile(user, did, body.customer, body.fields)}
    except fm.MeetingError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/face-meetings/{did}/delete")
async def delete_meeting(did: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import face_meeting as fm
    try:
        await fm.remove(user, did)
    except fm.MeetingError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.get("/api/dashboard/todos")
async def list_todos(done: int = 0, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import face_meeting as fm
    return {"items": await fm.my_todos(user, include_done=bool(done))}


@router.post("/api/dashboard/todos/{tid}/done")
async def todo_done(tid: int, body: DoneBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import face_meeting as fm
    try:
        await fm.todo_done(user, tid, body.done)
    except fm.MeetingError as exc:
        raise _bad(exc) from None
    return {"ok": True}
