"""内容中心·大文件素材进来的端点（专业视频全做）。

三条路共用一套「上传」记录（shared.content_upload）：
- 网页 / 桌面端分片断点续传：建上传 → 按片号 POST 原始字节（每片 ≤ 90MB·过 Cloudflare 单请求上限）→ 收尾带整文件 sha256
  → 后台核对与入库 → 轮询到 done（带回草稿）/ failed（带人话原因）。断网后同一个文件再选一次就从缺的片接着传。
- 服务器 / NAS 文件夹导入：只在客户机配了 LUCIA_IMPORT_DIR（只读挂到 /import）时开；只许选这个目录里的文件；**只有老板、
  经理能用**（公司文件服务器上是全公司的素材，员工一律 403 人话·入口也不显示）。

挂法与 content_api 同款（main.py `app.router.routes.extend`）；鉴权与「谁能看这条内容」复用 content_api._load：
每次上传只属于发起它的那个人（别人的上传一律 404·不暴露存在）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict

from poc_pharma import content_api as ca
from poc_pharma.dashboard_api import current_user
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import content_upload as cu

router = APIRouter()

IMPORT_FORBIDDEN = "从公司文件服务器导入素材只有老板或经理可以操作；你可以直接从电脑上传素材。"


class UploadCreateBody(BaseModel):
    """name=原文件名（只当展示标签与判型辅助）·size=字节数·fp=前端给的文件指纹（名字+大小+修改时间·接着传时用来认回原来那次）·
    source=web|desktop（只记来源·两种走同一个协议）。"""
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    size: int = 0
    fp: str = ""
    source: str = "web"


class UploadCompleteBody(BaseModel):
    """sha256=整个文件的 sha256（十六进制·前端边读边算；服务端拼好后重算核对·对不上=失败要重传）。"""
    model_config = ConfigDict(extra="ignore")
    sha256: str = ""


class ImportBody(BaseModel):
    """paths=导入目录里的相对路径（来自 /api/content/import/browse 列出的 path）。"""
    model_config = ConfigDict(extra="ignore")
    paths: list[str] | None = None


async def _rate_limit(key: str, per_min: int, msg: str) -> None:
    """走 content_api 的同一个限流（测试替身换的是 content_api._rate_limit，这里按名字现取）。"""
    fn = getattr(ca, "_rate_limit")  # noqa: B009
    await fn(key, per_min, msg)


def _err(exc: cs.ContentError) -> HTTPException:
    return HTTPException(status_code=getattr(exc, "status", 400), detail=str(exc))


def _import_allowed(user: dict[str, Any]) -> None:
    """服务器文件夹导入只给老板、经理（content_api 的「导入开没开」也按这个给界面）。"""
    if not cs.is_manager(user):
        raise HTTPException(status_code=403, detail=IMPORT_FORBIDDEN)


async def _editable(user: dict[str, Any], draft_id: int) -> tuple[int, dict[str, Any]]:
    eid, d = await ca._load(user, draft_id)
    if d["status"] not in cs.EDITABLE or (d.get("results") or {}).get("publishing"):
        raise HTTPException(status_code=409, detail=ca.MSG["locked"])
    return eid, d


@router.post("/api/content/drafts/{draft_id}/uploads")
async def create_upload(draft_id: int, body: UploadCreateBody,
                        user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """建一次分片上传（同一个人 + 同一条内容 + 同一个文件指纹且还没传完 → 返回原来那次，接着传）。"""
    eid, d = await _editable(user, draft_id)
    await _rate_limit(f"content:upnew:{eid}:{cs.actor_key(user)}", 60, ca.MSG["too_fast"])
    try:
        return await cu.create(eid, d, cs.actor_key(user), name=body.name, size=body.size, fp=body.fp, source=body.source)
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.get("/api/content/drafts/{draft_id}/uploads")
async def list_uploads(draft_id: int, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """这条内容里我的上传（进行中 / 没传完可以接着传 / 刚结束的）。"""
    eid, _d = await ca._load(user, draft_id)
    try:
        return {"items": cu.list_for(eid, draft_id, cs.actor_key(user))}
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.get("/api/content/drafts/{draft_id}/uploads/{upload_id}")
async def get_upload(draft_id: int, upload_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """一次上传的进度（已到的片号区间、核对进度、结果）。done 时带回最新草稿。"""
    eid, _d = await ca._load(user, draft_id)
    try:
        d, m = cu.load(eid, upload_id, cs.actor_key(user), draft_id)
    except cs.ContentError as exc:
        raise _err(exc) from None
    cu.kick_orphan(eid, d, m)
    out: dict[str, Any] = {"upload": cu.view(m, d)}
    if m.get("state") == "done":
        try:
            out["draft"] = await ca._view(await cs.get(eid, draft_id), user, eid)
        except cs.ContentError:
            pass
    return out


@router.post("/api/content/drafts/{draft_id}/uploads/{upload_id}/chunks/{index}")
async def put_chunk(draft_id: int, upload_id: str, index: int, request: Request,
                    user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """收一片：请求体就是这一片的原始字节（Content-Type: application/octet-stream）；可带 X-Chunk-Sha256 逐片核对。"""
    eid, _d = await ca._load(user, draft_id)
    try:
        return await cu.put_chunk(eid, upload_id, cs.actor_key(user), draft_id, index, request.stream(),
                                  str(request.headers.get("x-chunk-sha256") or "").strip())
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post("/api/content/drafts/{draft_id}/uploads/{upload_id}/complete")
async def complete_upload(draft_id: int, upload_id: str, body: UploadCompleteBody,
                          user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """全部片到齐 → 后台核对整文件 sha256 并入库（轮询 GET 这次上传看结果）。缺片 409（人话带缺几片）。"""
    eid, _d = await _editable(user, draft_id)
    try:
        return {"upload": await cu.complete(eid, upload_id, cs.actor_key(user), draft_id, body.sha256,
                                            uid=user.get("user_id"))}
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.delete("/api/content/drafts/{draft_id}/uploads/{upload_id}")
async def cancel_upload(draft_id: int, upload_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """放弃这次上传（已传的片立刻删掉）。"""
    eid, _d = await ca._load(user, draft_id)
    try:
        await cu.cancel(eid, upload_id, cs.actor_key(user), draft_id)
    except cs.ContentError as exc:
        raise _err(exc) from None
    return {"ok": True}


@router.get("/api/content/import/browse")
async def import_browse(path: str = Query(default="", max_length=1024),
                        user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """服务器素材文件夹的一层（没开启 → enabled=false）。只列子目录与像素材的文件，指到目录外的链接不列。
    只有老板、经理能看（其他人 403）。"""
    eid = await ca._ctx(user)
    _import_allowed(user)
    await _rate_limit(f"content:impls:{eid}:{cs.actor_key(user)}", 120, ca.MSG["too_fast"])
    try:
        return cu.browse(path)
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post("/api/content/drafts/{draft_id}/import")
async def import_files(draft_id: int, body: ImportBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """把服务器文件夹里选中的文件导入这条内容（后台拷贝 + 入库·进度同上传一样轮询）。返回 {sessions, errors}。
    只有老板、经理能导（其他人 403·先于读草稿判，不暴露草稿在不在）。"""
    await ca._ctx(user)
    _import_allowed(user)
    eid, d = await _editable(user, draft_id)
    await _rate_limit(f"content:impgo:{eid}:{cs.actor_key(user)}", 20, ca.MSG["too_fast"])
    try:
        return await cu.start_import(eid, d, cs.actor_key(user), list(body.paths or []), uid=user.get("user_id"))
    except cs.ContentError as exc:
        raise _err(exc) from None
