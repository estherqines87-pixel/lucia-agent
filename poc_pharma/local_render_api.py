"""本机出片 + 素材本地优先的端点。

全部端点要网页会话（与网页同一个登录·dashboard_api.current_user）；应用端专属的再要请求头
`X-Agent-Id` + `X-Agent-Key`（登记时发一次的电脑密钥·服务器只存 sha256）。会话用户必须就是登记这台电脑的人；
任务必须派给这台电脑；全部按企业隔离（别家的一律 404·不暴露存在）。

应用端（Electron·下一步）在测试里由假客户端模拟：登记 → 心跳 → 领单 → 心跳 → 分片回传 → 交卷。
挂法与 content_api 同款（main.py `app.router.routes.extend`）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict

from poc_pharma import content_api as ca
from poc_pharma.dashboard_api import current_user
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import local_media as lm
from poc_pharma.shared import local_render as lr

router = APIRouter()


class AgentRegisterBody(BaseModel):
    """登记 / 更新这台电脑。agent_id + key 都给且对 = 更新（不换密钥）；否则新登记一台（密钥只在这一次返回）。
    engine = 本机出片组件能力：{version, encoders: [...], hw, max_short, codecs: {h264: [8], hevc: [8, 10]}, hdr}。"""
    model_config = ConfigDict(extra="ignore")
    agent_id: str = ""
    key: str = ""
    label: str = ""
    platform: str = ""
    app_version: str = ""
    engine: dict[str, Any] | None = None


class AgentBeatBody(BaseModel):
    """在线心跳：插着电没有 / 用户最后一次操作的时间（epoch 秒）/ 用户暂停了本机出片 / 本机索引里找不到了的原片指纹。"""
    model_config = ConfigDict(extra="ignore")
    on_battery: bool = False
    paused: bool = False
    active_at: float | None = None
    missing: list[str] | None = None


class JobBeatBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    progress: float | None = None


class JobDeclineBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: str = "failed"


class BlobStartBody(BaseModel):
    """size = 字节数；sha256 = 整个文件的 sha256（交卷时服务器重算核对）。"""
    model_config = ConfigDict(extra="ignore")
    size: int = 0
    sha256: str = ""


class JobCompleteBody(BaseModel):
    """encoder = 应用端实际用的编码器名（只认白名单·展示用·不参与核对）。"""
    model_config = ConfigDict(extra="ignore")
    encoder: str = ""


class LocalMediaBody(BaseModel):
    """登记员工电脑上的一段原片：label = 原文件名（只当展示）；size / sha256 = 本机算的；head_b64 = 文件头 64KB（判型）；
    ffprobe = 本机 ffprobe -show_format -show_streams 的 JSON（识别机型 / 帧率 / 色彩·可不给）。"""
    model_config = ConfigDict(extra="ignore")
    label: str = ""
    size: int = 0
    sha256: str = ""
    head_b64: str = ""
    ffprobe: dict[str, Any] | None = None


class RelinkBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sha256: str = ""


async def _rate_limit(key: str, per_min: int, msg: str) -> None:
    """走 content_api 的同一个限流（测试替身换的是 content_api._rate_limit，这里按名字现取）。"""
    fn = getattr(ca, "_rate_limit")  # noqa: B009
    await fn(key, per_min, msg)


def _err(exc: cs.ContentError) -> HTTPException:
    return HTTPException(status_code=getattr(exc, "status", 400), detail=str(exc))


async def _agent(user: dict[str, Any], agent_id: str | None, key: str | None) -> tuple[int, dict[str, Any]]:
    eid = await ca._ctx(user)
    try:
        return eid, await lr.auth_agent(user, eid, str(agent_id or ""), str(key or ""))
    except cs.ContentError as exc:
        raise _err(exc) from None


# ── 电脑登记 ──────────────────────────────────────────────────────────────
@router.post("/api/local-render/agents")
async def register_agent(body: AgentRegisterBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid = await ca._ctx(user)
    await _rate_limit(f"lrender:reg:{eid}:{cs.actor_key(user)}", 20, ca.MSG["too_fast"])
    try:
        return await lr.register(user, eid, body.model_dump())
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.get("/api/local-render/agents")
async def my_agents(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """本人登记的电脑（不含密钥）。"""
    eid = await ca._ctx(user)
    uid = int(user.get("user_id") or 0)
    return {"items": [lr.agent_view(a) for a in await lr._backend.agents(eid, user_id=uid)] if uid > 0 else []}


@router.post("/api/local-render/agents/{agent_id}/beat")
async def agent_beat(agent_id: str, body: AgentBeatBody, user: dict[str, Any] = Depends(current_user),
                     x_agent_key: str | None = Header(default=None)) -> dict[str, Any]:
    _eid, a = await _agent(user, agent_id, x_agent_key)
    return await lr.beat(user, a, body.model_dump())


@router.delete("/api/local-render/agents/{agent_id}")
async def remove_agent(agent_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """本人注销一台电脑（电脑丢了也能在网页上注销·不要密钥·只认会话本人）。"""
    eid = await ca._ctx(user)
    a = await lr._backend.get_agent(agent_id)
    if a is None or int(a["eid"]) != eid or int(a["user_id"]) != int(user.get("user_id") or 0):
        raise HTTPException(status_code=404, detail=lr.MSG["agent_gone"])
    await lr.revoke(a)
    return {"ok": True}


# ── 任务 ──────────────────────────────────────────────────────────────────
_JOB = "/api/local-render/drafts/{draft_id}/jobs/{job}"


@router.get(_JOB)
async def get_job(draft_id: int, job: str, user: dict[str, Any] = Depends(current_user),
                  x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                  ) -> dict[str, Any]:
    _eid, a = await _agent(user, x_agent_id, x_agent_key)
    try:
        return await lr.job_payload(a, draft_id, job)
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_JOB + "/accept")
async def accept_job(draft_id: int, job: str, user: dict[str, Any] = Depends(current_user),
                     x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                     ) -> dict[str, Any]:
    _eid, a = await _agent(user, x_agent_id, x_agent_key)
    try:
        return await lr.accept(a, draft_id, job)
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_JOB + "/beat")
async def beat_job(draft_id: int, job: str, body: JobBeatBody, user: dict[str, Any] = Depends(current_user),
                   x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                   ) -> dict[str, Any]:
    _eid, a = await _agent(user, x_agent_id, x_agent_key)
    try:
        return await lr.job_beat(a, draft_id, job, body.progress)
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_JOB + "/decline")
async def decline_job(draft_id: int, job: str, body: JobDeclineBody, user: dict[str, Any] = Depends(current_user),
                      x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                      ) -> dict[str, Any]:
    _eid, a = await _agent(user, x_agent_id, x_agent_key)
    try:
        return await lr.decline(a, draft_id, job, body.reason)
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.get(_JOB + "/media/{media_id}")
async def job_media(draft_id: int, job: str, media_id: str, user: dict[str, Any] = Depends(current_user),
                    x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                    ) -> FileResponse:
    """这条任务用到的、服务器上的素材（图片 / 配乐 / 网页传的视频）。本地优先素材 / 别的素材 → 404。"""
    eid, a = await _agent(user, x_agent_id, x_agent_key)
    try:
        d = await lr.job_for(a, draft_id, job)
    except cs.ContentError as exc:
        raise _err(exc) from None
    m = next((x for x in lr._used_media(d) if str(x.get("id")) == media_id), None)
    p = cs.safe_file(eid, draft_id, str((m or {}).get("name") or ""), d) if m is not None and not lm.is_local(m) else None
    if p is None:
        raise HTTPException(status_code=404, detail=ca.MSG["media_missing"])
    return ca._file(p, p.name)


@router.get(_JOB + "/lut")
async def job_lut(draft_id: int, job: str, user: dict[str, Any] = Depends(current_user),
                  x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                  ) -> FileResponse:
    eid, a = await _agent(user, x_agent_id, x_agent_key)
    try:
        d = await lr.job_for(a, draft_id, job)
    except cs.ContentError as exc:
        raise _err(exc) from None
    lut = ((d.get("video") or {}).get("spec") or {}).get("lut")
    p = cs.safe_file(eid, draft_id, str(lut.get("name") or ""), d) if isinstance(lut, dict) else None
    if p is None:
        raise HTTPException(status_code=404, detail=ca.MSG["file_missing"])
    return ca._file(p, "lut.cube")


@router.post(_JOB + "/out/{name}")
async def out_start(draft_id: int, job: str, name: str, body: BlobStartBody, user: dict[str, Any] = Depends(current_user),
                    x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                    ) -> dict[str, Any]:
    _eid, a = await _agent(user, x_agent_id, x_agent_key)
    try:
        return await lr.out_start(a, draft_id, job, name, body.size, body.sha256)
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_JOB + "/out/{name}/{index}")
async def out_chunk(draft_id: int, job: str, name: str, index: int, request: Request,
                    user: dict[str, Any] = Depends(current_user), x_agent_id: str | None = Header(default=None),
                    x_agent_key: str | None = Header(default=None)) -> dict[str, Any]:
    """一片原始字节（≤ 90MB·可带 X-Chunk-Sha256 逐片核对）。"""
    _eid, a = await _agent(user, x_agent_id, x_agent_key)
    try:
        return await lr.out_put(a, draft_id, job, name, index, request.stream(),
                                str(request.headers.get("x-chunk-sha256") or "").strip())
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_JOB + "/complete")
async def complete_job(draft_id: int, job: str, body: JobCompleteBody, user: dict[str, Any] = Depends(current_user),
                       x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                       ) -> dict[str, Any]:
    _eid, a = await _agent(user, x_agent_id, x_agent_key)
    try:
        return await lr.complete(a, draft_id, job, body.model_dump())
    except cs.ContentError as exc:
        raise _err(exc) from None


# ── 素材本地优先 ──────────────────────────────────────────────────────────
_LM = "/api/content/drafts/{draft_id}/local-media"


@router.post(_LM)
async def register_local_media(draft_id: int, body: LocalMediaBody, user: dict[str, Any] = Depends(current_user),
                               x_agent_id: str | None = Header(default=None),
                               x_agent_key: str | None = Header(default=None)) -> dict[str, Any]:
    eid, a = await _agent(user, x_agent_id, x_agent_key)
    _eid, d = await ca._load(user, draft_id)
    if d["status"] not in cs.EDITABLE or (d.get("results") or {}).get("publishing"):
        raise HTTPException(status_code=409, detail=ca.MSG["locked"])
    await _rate_limit(f"lrender:lm:{eid}:{cs.actor_key(user)}", 120, ca.MSG["too_fast"])
    try:
        out = await lm.register(user, eid, d, a, body.model_dump())
        return {**out, "draft": await ca._view(await cs.get(eid, draft_id), user, eid)}
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_LM + "/{media_id}/proxy")
async def proxy_start(draft_id: int, media_id: str, body: BlobStartBody, user: dict[str, Any] = Depends(current_user),
                      x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                      ) -> dict[str, Any]:
    eid, a = await _agent(user, x_agent_id, x_agent_key)
    _eid, d = await ca._load(user, draft_id)
    try:
        return await lm.proxy_start(eid, d, media_id, a, body.size, body.sha256)
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_LM + "/{media_id}/proxy/complete", response_model=None)
async def proxy_complete(draft_id: int, media_id: str, user: dict[str, Any] = Depends(current_user),
                         x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                         ) -> dict[str, Any] | JSONResponse:
    """代理传完 → 核对归位。还没传完→ 409 带 missing / received / chunks，已传的分片留着、应用端接着传。"""
    eid, a = await _agent(user, x_agent_id, x_agent_key)
    _eid, d = await ca._load(user, draft_id)
    try:
        return {"local": await lm.proxy_complete(eid, d, media_id, a)}
    except lm.ProxyIncomplete as exc:
        return JSONResponse(status_code=409, content=exc.body())
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_LM + "/{media_id}/proxy/{index}")
async def proxy_chunk(draft_id: int, media_id: str, index: int, request: Request,
                      user: dict[str, Any] = Depends(current_user), x_agent_id: str | None = Header(default=None),
                      x_agent_key: str | None = Header(default=None)) -> dict[str, Any]:
    eid, a = await _agent(user, x_agent_id, x_agent_key)
    _eid, d = await ca._load(user, draft_id)
    try:
        return await lm.proxy_put(eid, d, media_id, a, index, request.stream(),
                                  str(request.headers.get("x-chunk-sha256") or "").strip())
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_LM + "/{media_id}/thumb")
async def upload_thumb(draft_id: int, media_id: str, request: Request, user: dict[str, Any] = Depends(current_user),
                       x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                       ) -> dict[str, Any]:
    """截图：请求体就是 JPEG 原始字节（≤ 2MB·服务器从像素重建、去掉元数据）。"""
    eid, a = await _agent(user, x_agent_id, x_agent_key)
    _eid, d = await ca._load(user, draft_id)
    raw = bytearray()
    async for piece in request.stream():
        raw += piece
        if len(raw) > lm.THUMB_MAX:
            raise HTTPException(status_code=413, detail=lm.MSG["thumb_bad"])
    try:
        return {"local": await lm.thumb(eid, d, media_id, a, bytes(raw))}
    except cs.ContentError as exc:
        raise _err(exc) from None


@router.post(_LM + "/{media_id}/relink")
async def relink(draft_id: int, media_id: str, body: RelinkBody, user: dict[str, Any] = Depends(current_user),
                 x_agent_id: str | None = Header(default=None), x_agent_key: str | None = Header(default=None)
                 ) -> dict[str, Any]:
    """换电脑 / 原片挪了位置：这台电脑证明自己有同一个文件（本机算的整文件 sha256 与登记时一致）。"""
    eid, a = await _agent(user, x_agent_id, x_agent_key)
    _eid, d = await ca._load(user, draft_id)
    try:
        return {"local": await lm.relink(eid, d, media_id, a, body.sha256)}
    except cs.ContentError as exc:
        raise _err(exc) from None
