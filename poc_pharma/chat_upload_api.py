"""对话中枢·大文件分片续传的端点。

协议与存放见 shared/chat_upload.py。这里只做三件事：鉴权与限流、把错误翻成 HTTP、给「读文件」那一步接上与单请求上传
**同一条读法**（dashboard_api._ingest_one / 注入防护 / 原件加密留存 7 天 / 对话连续性登记 / 总块数护栏），
只是大视频与录音按路径读、不把整个文件读进内存。

- 每次上传只属于发起它的那个人（企业 + 账号）；别人的编号一律 404（不区分「不是你的」与「不存在」）。
- 价格红线正交：这里只做「进」（读出关键帧 / 文字随消息带走），输出侧 filter_rx_price / rx_scrub 在各同事照过。
- 挂法与 content_upload_api 同款（main.py `app.router.routes.extend`）。
"""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import current_user
from poc_pharma.shared import chat_upload as cu

router = APIRouter()

TOO_FAST = "操作太频繁了，请稍等一分钟再发"
_BLOCK_CAP = 100   # 与单请求上传同一条总块数护栏（AskRequest ≤120）


class ChatUploadCreateBody(BaseModel):
    """name=原文件名（只当展示与判型辅助）·size=字节数·fp=前端文件指纹（名字+大小+修改时间·接着传时认回原来那次）·
    source=web|desktop（只记来源）·mime=浏览器报的类型（只作判型参考）·conv=当前会话号（只做原件留存登记·可空）。"""
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    size: int = 0
    fp: str = ""
    source: str = "web"
    mime: str = ""
    conv: str = ""


class ChatUploadCompleteBody(BaseModel):
    """sha256=整个文件的 sha256（十六进制·前端边读边算 / 桌面端主进程算；服务端拼好后重算核对）。"""
    model_config = ConfigDict(extra="ignore")
    sha256: str = ""


def _err(exc: cu.ChatUploadError) -> HTTPException:
    return HTTPException(status_code=getattr(exc, "status", 400), detail=str(exc))


async def _rate_limit(key: str, per_min: int) -> None:
    from poc_pharma import dashboard_api
    await dashboard_api._rate_limit(key, per_min, TOO_FAST)


def _who_key(user: dict[str, Any]) -> str:
    who = cu.owner_of(user)
    return f"{who[0]}:{who[1]}" if who else "anon"


def _cap_blocks(item: dict[str, Any]) -> dict[str, Any]:
    if len(item.get("blocks") or []) > _BLOCK_CAP:
        item["blocks"] = []
        item["note"] = (item.get("note") or "") + "（本批附件较多，该文件未随消息内联，请分批发送）"
    return item


async def _note(user: dict[str, Any], item: dict[str, Any], vault_id: str | None) -> None:
    """对话连续性：记一笔（之后那条消息带着它来时据此挂到那一轮）。永不抛。"""
    with contextlib.suppress(Exception):
        from poc_pharma.shared import hub_transcript
        await hub_transcript.note_upload(user.get("enterprise_id"), user.get("user_id"), item, vault_id)


async def _read_big(user: dict[str, Any], name: str, mime: str, kind: str, path: Path, conv: str) -> dict[str, Any]:
    """大视频 / 录音：按路径读（关键帧 + 转写）→ 注入防护 → 原件边读边加密留存 → 登记。"""
    from poc_pharma import dashboard_api
    from poc_pharma.shared import dashboard_ingest, upload_vault
    item = await dashboard_ingest.ingest_path(name, str(path), mime, kind)
    if item is None:
        raise cu.ChatUploadError(cu.MSG["process_failed"])
    item = await dashboard_api._guard_item(item, name)
    kept = await upload_vault.store_path(user, name, mime, path, conv)
    if kept:
        item["vault"] = {"id": kept["id"], "days": kept["days"]}
    await _note(user, item, kept["id"] if kept else None)
    return _cap_blocks(item)


async def process(meta: dict[str, Any], path: Path) -> dict[str, Any]:
    """chat_upload 收齐、核对完以后调：读成与单请求上传同一形状的附件。≤ 单请求上限的任何文件照单请求那条读法读
    （字节·上限内）；更大的只可能是视频 / 录音（收第一片时已按文件内容判过型）→ 按路径读。"""
    from poc_pharma import dashboard_api
    from poc_pharma.shared import upload_vault
    user = dict(meta.get("user") or {})
    name, mime, conv = str(meta.get("label") or "file"), str(meta.get("mime") or ""), str(meta.get("conv") or "")
    # 先查毒再识别——与单请求上传同一个口子（dashboard_api._universal_scan），按路径查（几 GB 也不整份读进内存·指纹与结构检
    # 查在线程里）。拦下的：这次上传标失败（chat_upload 当场删数据）、不识别、不留存原件，失败原因就是告诉发件人的那句话。
    scan = await dashboard_api._universal_scan(name, None, "chat", user, path=str(path))
    if scan.get("blocked"):
        raise cu.ChatUploadError(str(scan.get("message") or cu.MSG["process_failed"]))
    if meta.get("big"):
        item = await _read_big(user, name, mime, str((meta.get("det") or {}).get("kind") or ""), path, conv)
    else:
        raw = await asyncio.to_thread(path.read_bytes)
        item = await dashboard_api._ingest_one(name, raw, mime)
        kept = await upload_vault.store(user, name, mime, raw, conv)
        del raw
        if kept:
            item["vault"] = {"id": kept["id"], "days": kept["days"]}
        await _note(user, item, kept["id"] if kept else None)
        item = _cap_blocks(item)
    item["scan"] = scan
    with contextlib.suppress(Exception):
        from poc_pharma.shared.observability import log_decision
        log_decision("dashboard_upload_chunked", operator=str(user.get("open_id", "") or ""),
                     size=int(meta.get("size") or 0), big=bool(meta.get("big")))
    return item


cu.set_processor(process)


async def reread_big(user: dict[str, Any], vault_id: str) -> dict[str, Any]:
    """「最近 7 天上传的文件」重读一份大原件（超过整份读进内存的上限）：按块解密到暂存盘 → 按路径读 → 删掉临时文件。
    只有视频 / 录音会这么大（对话里只收这两种大文件）；判不出是这两种 → 照实说读不了。"""
    from poc_pharma import dashboard_api
    from poc_pharma.shared import dashboard_ingest, media_sniff, upload_vault
    dest = cu.root()
    try:
        dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        raise HTTPException(status_code=507, detail=cu.MSG["disk_unknown"]) from None
    try:
        name, mime, path = await upload_vault.read_to_path(user, vault_id, dest)
    except upload_vault.VaultError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    try:
        with path.open("rb") as fh:
            head = fh.read(cu.HEAD_BYTES)
        det = media_sniff.classify(head, name)
        kind = str((det or {}).get("kind") or "")
        if kind not in cu.BIG_KINDS:
            raise HTTPException(status_code=422, detail=upload_vault.MSG["too_big"])
        item = await dashboard_ingest.ingest_path(name, str(path), mime, kind)
        if item is None:
            raise HTTPException(status_code=422, detail=cu.MSG["process_failed"])
        item = _cap_blocks(await dashboard_api._guard_item(item, name))
    finally:
        with contextlib.suppress(OSError):
            path.unlink()
    item["vault"] = {"id": vault_id, "days": upload_vault.RETENTION_DAYS}
    await _note(user, item, vault_id)
    return item


@router.get("/api/dashboard/chat-uploads/limits")
async def chat_upload_limits(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """开没开、超过多大走分片、一片多大、现在最多能发多大（按服务器暂存盘余量与本企业配额现算）。"""
    return cu.limits(user)


@router.post("/api/dashboard/chat-uploads")
async def chat_upload_create(body: ChatUploadCreateBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """建一次分片上传（同一个人 + 同一个文件指纹且还没结束 → 返回原来那次，接着传）。"""
    await _rate_limit(f"chatup:new:{_who_key(user)}", 60)
    try:
        return await cu.create(user, name=body.name, size=body.size, fp=body.fp, source=body.source, mime=body.mime,
                               conv=body.conv)
    except cu.ChatUploadError as exc:
        raise _err(exc) from None


@router.get("/api/dashboard/chat-uploads/{upload_id}")
async def chat_upload_get(upload_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """一次上传的进度（已到的片号区间 / 核对与读取进度）；读完带回附件 item（与单请求上传的单个文件同形状）。"""
    try:
        return cu.get(user, upload_id)
    except cu.ChatUploadError as exc:
        raise _err(exc) from None


@router.post("/api/dashboard/chat-uploads/{upload_id}/chunks/{index}")
async def chat_upload_chunk(upload_id: str, index: int, request: Request,
                            user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """收一片：请求体就是这一片的原始字节（application/octet-stream）；可带 X-Chunk-Sha256 逐片核对。"""
    try:
        return await cu.put_chunk(user, upload_id, index, request.stream(),
                                  str(request.headers.get("x-chunk-sha256") or "").strip())
    except cu.ChatUploadError as exc:
        raise _err(exc) from None


@router.post("/api/dashboard/chat-uploads/{upload_id}/complete")
async def chat_upload_complete(upload_id: str, body: ChatUploadCompleteBody,
                               user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """全部片到齐 → 后台核对整文件 sha256 并读取（轮询 GET 看结果）。缺片 409（人话带缺几片）。"""
    try:
        return {"upload": await cu.complete(user, upload_id, body.sha256)}
    except cu.ChatUploadError as exc:
        raise _err(exc) from None


@router.delete("/api/dashboard/chat-uploads/{upload_id}")
async def chat_upload_cancel(upload_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """放弃这次上传：传了一半的立刻删；读取中的停下、结果不要。"""
    try:
        await cu.cancel(user, upload_id)
    except cu.ChatUploadError as exc:
        raise _err(exc) from None
    return {"ok": True}
