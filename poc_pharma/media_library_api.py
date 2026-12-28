"""素材库 + 素材自动识别的端点（专业视频全做）。

挂法与 content_api 同款（main.py `app.router.routes.extend`）；鉴权与可见范围**完全沿用内容中心**（content_api._ctx / _load）：
厂商账号 403、没有企业 403；老板/经理看全企业，员工只看自己的草稿（别人的草稿一律 404·不暴露存在）。

- GET  /api/content/library                         素材库：按 日期/机型/项目/横竖/色彩/帧率 分组 + 筛选（带数量）
- GET  /api/content/library/meta                    点选用的取值表（品牌→型号 / 色彩 / 帧率意图 / 镜头）+ 依据说明
- GET  /api/content/library/presets                 本企业「同机型同设置」记忆清单
- DELETE /api/content/library/presets/{key} 忘掉一条记忆（只有老板、经理）
- GET  /api/content/drafts/{id}/media/{mid}/probe   单个素材：识别结果全文 + 合并后的结果 + 人工选择 / 记忆
- PUT  /api/content/drafts/{id}/media/{mid}/probe   改单个素材的识别结果（人工点选·可选「同机型同设置以后自动套用」）
- GET  /api/content/drafts/{id}/media/{mid}/thumb   缩略图（只认素材条目里登记的名字）
- GET /api/content/drafts/{id}/media/{mid}/proxy 代理文件（大素材的低码率 H.264 版·素材库播放用·支持分段读取）

人工点选不改草稿内容（不回草稿状态、不动内容指纹·审批照旧有效）：存在 media_probe_choices 表里，成片时才用到。

素材整理 P1 + P2（shared.media_organize·镜头切分 / 废片 / 重复 / 画面标签 / 讲话转写）：
- GET  /api/content/library 加参数：waste=1 只看废片 / dup=1 只看重复（同时返回 dup_groups 分组）/ tag=画面标签 /
       speech=1 只看有讲话的 / q=搜索词 + mode=all|visual|speech
- GET  /api/content/drafts/{id}/media/{mid}/sift              单个素材的整理结果：镜头分段 / 废片依据 / 画面标签与描述 / 讲话转写
- GET  /api/content/drafts/{id}/media/{mid}/shots/{n}/thumb   第 n 段的代表帧
- GET  /api/content/drafts/{id}/media/{mid}/frame?t=秒          某一时刻的画面（讲话命中「跳到时间点」用·一次一张·有限流）
- PUT  /api/content/drafts/{id}/media/{mid}/sift/mark         人改判：不是废片 / 保留这个 / 不是重复 / 恢复自动（能看这条草稿的人都能改·
                                                                不改草稿内容；按文件指纹生效，文件换了自动失效）

谁能改什么：单个素材的手动点选（file 级）= 能看这条草稿的人都能改；「同机型同设置以后自动套用」是企业级记忆（preset 级
·会套到全企业同机型同设置的素材上）= 只有老板、经理能记、能删，其他人要记回 403 人话（不做半截：这一次的单个点选也不存）。
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict

from poc_pharma import content_api, dashboard_api
from poc_pharma.dashboard_api import current_user
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_library as ml
from poc_pharma.shared import media_organize as mo
from poc_pharma.shared import media_probe as mp
from poc_pharma.shared import media_proxy
from poc_pharma.shared import media_shots as ms
from poc_pharma.shared import media_tags as mt
from poc_pharma.shared import media_understand as mu

router = APIRouter()

MSG: dict[str, str] = {
    "media_missing": "素材不存在",
    "bad_choice": "这个选项不认识，请刷新后重新选择",
    "not_probed": "素材还在识别中，请稍后再看",
    "thumb_missing": "缩略图还没生成",
    "proxy_missing": "代理文件还没生成",
    "preset_missing": "这条记忆不存在",
    "preset_forbidden": "只有老板或经理可以删除这条记忆",
    "preset_need_manager": "「同机型同设置以后自动套用」只能由老板或经理设置。只改这一个素材的话，取消这个勾选再保存即可。",
    "saved": "已保存",
    "forgot": "已忘掉这条记忆",
    "shot_missing": "没有这一段",
    "frame_missing": "这个时间点取不到画面",
    "bad_mark": "这个改判不认识，请刷新后再试",
    "marked": "已改好",
    "too_fast": "操作太频繁了，请稍后再试",
}
PLAY_MAX = 150 * 1024 * 1024          # 这么大以内的视频 / 音频界面可以直接放（跳到讲话的时间点）；更大的只给那一刻的画面
_FRAME_SEM = asyncio.Semaphore(1)


class SiftMarkBody(BaseModel):
    """人改判（不改草稿内容）。kind=waste：value=not_waste（不是废片）/ auto（恢复自动判断）；
    kind=dup：value=keep（保留这个）/ not_dup（不是重复）/ auto。shot=第几段（视频里的一段·不给=整个素材）。"""
    model_config = ConfigDict(extra="ignore")
    kind: str = ""
    value: str = ""
    shot: int | None = None


class CameraPick(BaseModel):
    model_config = ConfigDict(extra="ignore")
    brand: str = ""                 # media_probe.BRANDS 的键（sony / canon / … / other）
    model: str = ""                 # 型号（可从建议列表选，也可以手填）


class ProbeChoiceBody(BaseModel):
    """人工点选（只给要改的轴；某一轴给 "auto" = 恢复自动识别）。
    camera={brand, model} | "auto"；color=色彩键（media_probe.COLOR_OPTS）；speed=normal|slowmo|already|timelapse；
    lens=1 / 1.33 / 1.5 / 1.6 / 1.8 / 2（变形倍率）；remember=同机型同设置的素材以后自动套用（只对视频生效·
    只有老板、经理能设：其他人传 true 回 403；不传时老板/经理默认记、其他人默认不记）。"""
    model_config = ConfigDict(extra="ignore")
    camera: CameraPick | str | None = None
    color: str | None = None
    speed: str | None = None
    lens: float | str | None = None
    remember: bool | None = None


async def _rate_limit(key: str, per_min: int, msg: str) -> None:
    """与内容中心同一个限流（测试把 content_api._rate_limit 换成空函数时这里一起生效·同 video_edit_api）。"""
    fn = getattr(content_api, "_rate_limit", dashboard_api._rate_limit)
    await fn(key, per_min, msg)


def _owners(user: dict[str, Any]) -> list[str] | None:
    return None if cs.is_manager(user) else cs.owner_keys(user)


def _media(d: dict[str, Any], media_id: str) -> dict[str, Any]:
    m = next((x for x in d.get("media") or [] if isinstance(x, dict) and str(x.get("id")) == media_id), None)
    if m is None:
        raise HTTPException(status_code=404, detail=MSG["media_missing"])
    return m


def _probe_public(p: dict[str, Any] | None) -> dict[str, Any] | None:
    """识别结果全文给界面（只含派生字段：地点本来就只存粗化坐标；不含任何存储路径）。"""
    if not isinstance(p, dict):
        return None
    return {k: v for k, v in p.items() if k not in ("tries",)}


async def _detail(eid: int, d: dict[str, Any], m: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    ch = await ml.load_choices(eid)
    p = m.get("probe") if isinstance(m.get("probe"), dict) else None
    sig = str((p or {}).get("signature") or "")
    pre_row = ch.preset_rows.get(sig) if sig and (p or {}).get("kind") == "video" else None
    return {
        "item": ml.item_view(d, m, ch),
        "probe": _probe_public(p),
        "choice": ch.file.get(ml.file_key(int(d["id"]), str(m.get("id")))) or {},
        "preset": ({"choice": pre_row.get("choice") or {}, "label": str(pre_row.get("label") or ""),
                    "set_by_name": str(pre_row.get("set_by_name") or ""),
                    "updated_at": cs.ts(pre_row.get("updated_at"))} if pre_row else None),
        "settings_label": mp.settings_label(p) if p and p.get("kind") == "video" else "",
        # 「同机型同设置以后自动套用」只有老板、经理能设（界面据此把勾选框置灰并写「由老板或经理设置」）
        "can_set_preset": cs.is_manager(user),
    }


@router.get("/api/content/library/meta")
async def library_meta(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    await content_api._ctx(user)
    return {**mp.choice_meta(), "groups": [{"key": k, "label": lb} for k, lb in ml.GROUP_LABELS.items()],
            "probe_version": mp.PROBE_VERSION,
            "tags": [{"key": k, "label": zh} for k, zh, _h, _s in mt.TAGS],
            "sift_rules": {**ms.RULES, **mu.VIS_RULES, **mo.DUP_RULES}, "waste_labels": ms.WASTE_LABELS}


async def _ai_state(eid: int) -> dict[str, Any]:
    """画面与讲话识别现在的档位（给界面一句话：正常 / 降档 / 只做镜头与废片 / 没启用）。全机档位够、但**这家企业**关了本机识
    图 / hosted 积分用完时，整理循环对这家一条也不做（run_once 同一判定），原来界面却只会说「还在识别中」——这里把那两
    种情况也说出来（flag_off / no_points），充值 / 开回来后自动接着做。"""
    try:
        p = await mo.current_plan()
    except Exception:  # noqa: BLE001
        return {"tier": "p1", "reason": "no_service"}
    tier, reason = str(p.get("tier") or ""), str(p.get("reason") or "")
    if tier in ("full", "lite"):
        if not mo._local_ok(eid):
            return {"tier": "p1", "reason": "flag_off"}
        try:
            from poc_pharma.shared import compute_billing
            if not await compute_billing.allowed(eid):
                return {"tier": "p1", "reason": "no_points"}
        except Exception:  # noqa: BLE001 判不了按原档位说
            pass
    return {"tier": tier, "reason": reason}


@router.get("/api/content/library")
async def library(group: str = Query(default="date"), date: str | None = None, camera: str | None = None,
                  draft: str | None = None, orientation: str | None = None, color: str | None = None,
                  fps: str | None = None, kind: str | None = None, pending: int = 0,
                  draft_id: int | None = Query(default=None, ge=1), waste: int = 0, dup: int = 0,
                  tag: str | None = None, speech: int = 0, q: str = Query(default="", max_length=60),
                  mode: str = Query(default="all"),
                  user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """素材库。筛选值 = 各条素材 keys 里的值（facets 给出可选值与数量）；pending=1 只看待确认 / 识别中的。
    waste / dup / tag / speech / q + mode 见文件头（素材整理）。"""
    eid = await content_api._ctx(user)
    flt = {"date": date, "camera": camera, "draft": draft, "orientation": orientation, "color": color, "fps": fps,
           "kind": kind}
    out = await ml.library(eid, owners=_owners(user), group=group, filters={k: v for k, v in flt.items()
                                                                             if v is not None},
                           only_pending=bool(pending), draft_id=draft_id, waste=bool(waste), dup=bool(dup),
                           tag=tag if tag in mt.TAG_KEYS else None, speech=bool(speech), q=q, mode=mode)
    if draft_id is None:
        out["ai"] = await _ai_state(eid)
    return out


@router.get("/api/content/library/presets")
async def library_presets(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid = await content_api._ctx(user)
    rows = await ml.presets(eid)
    mgr = cs.is_manager(user)
    for r in rows:
        r.pop("set_by", "")               # 账号不给界面（只给「谁记下的」姓名与能不能删）
        r["can_delete"] = mgr             # 企业级记忆只有老板、经理能删（原来记下的人也能删）
    return {"items": rows, "can_manage": mgr}


@router.delete("/api/content/library/presets/{key}")
async def library_preset_delete(key: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid = await content_api._ctx(user)
    rows = {r["key"]: r for r in await ml.presets(eid)}
    row = rows.get(key)
    if row is None:
        raise HTTPException(status_code=404, detail=MSG["preset_missing"])
    if not cs.is_manager(user):
        raise HTTPException(status_code=403, detail=MSG["preset_forbidden"])
    await ml._backend.delete_choice(eid, "preset", key)
    return {"ok": True, "message": MSG["forgot"]}


@router.get("/api/content/drafts/{draft_id}/media/{media_id}/probe")
async def media_probe_get(draft_id: int, media_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, d = await content_api._load(user, draft_id)
    return await _detail(eid, d, _media(d, media_id), user)


@router.put("/api/content/drafts/{draft_id}/media/{media_id}/probe")
async def media_probe_put(draft_id: int, media_id: str, body: ProbeChoiceBody,
                          user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """人工点选（能看这条草稿的人才能改·企业隔离）。不改草稿内容与状态。
    remember（企业级「同机型同设置」记忆）只有老板、经理能设：其他人传 true → 403（这一次什么都不存）。"""
    eid, d = await content_api._load(user, draft_id)
    _media(d, media_id)
    mgr = cs.is_manager(user)
    remember = mgr if body.remember is None else bool(body.remember)
    if remember and not mgr:
        raise HTTPException(status_code=403, detail=MSG["preset_need_manager"])
    raw: dict[str, Any] = {}
    for k in body.model_fields_set & {"camera", "color", "speed", "lens"}:
        v = getattr(body, k)
        raw[k] = v.model_dump() if isinstance(v, CameraPick) else v
    try:
        await ml.save_choice(eid, d, media_id, raw, remember=remember, by=cs.actor_key(user),
                             by_name=str(user.get("name") or user.get("account") or "")[:80])
    except KeyError:
        raise HTTPException(status_code=404, detail=MSG["media_missing"]) from None
    except ValueError:
        raise HTTPException(status_code=400, detail=MSG["bad_choice"]) from None
    d2 = await cs.get(eid, draft_id)
    out = await _detail(eid, d2, _media(d2, media_id), user)
    return {**out, "ok": True, "message": MSG["saved"]}


@router.get("/api/content/drafts/{draft_id}/media/{media_id}/sift")
async def media_sift_get(draft_id: int, media_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """单个素材的整理结果（能看这条草稿的人才能看·别家企业 / 别人的草稿一律 404）：镜头分段（入出点 / 代表帧 / 废片依据）、
    整个素材的废片结论（自动的 + 人改判后的）、画面标签与描述（带依据与置信度）、讲话转写（带时间点）。"""
    eid, d = await content_api._load(user, draft_id)
    m = _media(d, media_id)
    did = int(d["id"])
    marks = await mo.load_marks(eid)
    ch = await ml.load_choices(eid)
    sift = mo._sift(m)
    vis = mo._ok_stage(sift, "vis")
    asr = mo._ok_stage(sift, "asr")
    auto = (mo._ok_stage(sift, "p1") or {}).get("waste") or []
    eff, cleared = mo.effective_waste(did, m, marks)
    segs = await mo.transcript(eid, did, m) if asr and asr.get("state") == "done" else []
    own = str(m.get("rel_path") or "").startswith(f"{eid}/{did}/")
    play = content_api._url(did, str(m["name"])) if (m.get("kind") in ("video", "audio") and m.get("name") and own
                                                    and int(m.get("size") or 0) <= PLAY_MAX) else None
    errs = {s: str((sift.get(s) or {}).get("error") or "") for s in mo.stages_for(m)
            if isinstance(sift.get(s), dict) and not (sift.get(s) or {}).get("ok")}
    me = mo.unit_key(did, media_id)
    sha = str(m.get("sha256") or "")
    return {
        "item": ml.item_view(d, m, ch, marks),
        "shots": mo.shots_view(did, m, marks) if m.get("kind") == "video" else [],
        "waste": {"auto": [w for w in auto if isinstance(w, dict)], "effective": eff, "cleared": cleared},
        "vis": ({"tags": [t for t in vis.get("tags") or [] if isinstance(t, dict)], "desc": str(vis.get("desc") or ""),
                 "desc_en": str(vis.get("desc_en") or ""), "via": list(vis.get("via") or []),
                 "frames": int(vis.get("frames") or 0), "tainted": bool(vis.get("tainted"))} if vis else None),
        "speech": ({"state": str(asr.get("state") or ""), "lang": str(asr.get("lang") or ""),
                    "engines": list(asr.get("engines") or []), "segs": segs[:2000],
                    "tainted": bool(asr.get("tainted"))} if asr else None),
        "stages": {s: mo.stage_state(sift, s) for s in mo.stages_for(m)}, "errors": errs,
        "dup_marks": {k[1]: r.get("value") for k, r in marks.rows.items()
                      if k[0] == "dup" and str(k[1]).split("#")[0] == me and str(r.get("sha256") or "") == sha},
        "play_url": play, "duration": m.get("dur"),
        "ai": await _ai_state(eid),
    }


@router.get("/api/content/drafts/{draft_id}/media/{media_id}/shots/{n}/thumb")
async def media_shot_thumb(draft_id: int, media_id: str, n: int,
                           user: dict[str, Any] = Depends(current_user)) -> FileResponse:
    eid, d = await content_api._load(user, draft_id)
    m = _media(d, media_id)
    p1 = mo._ok_stage(mo._sift(m), "p1") or {}
    s = next((x for x in p1.get("shots") or [] if isinstance(x, dict) and int(x.get("n") or 0) == n), None)
    name = str((s or {}).get("thumb") or "")
    p = cs.safe_file(eid, draft_id, name) if mo._SHOT_THUMB.match(name) else None
    if p is None:
        raise HTTPException(status_code=404, detail=MSG["shot_missing"])
    return FileResponse(p, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


@router.get("/api/content/drafts/{draft_id}/media/{media_id}/frame")
async def media_frame(draft_id: int, media_id: str, t: float = Query(default=0.0, ge=0.0, le=86400.0),
                      user: dict[str, Any] = Depends(current_user)) -> Response:
    """视频某一时刻的画面（JPEG·长边 640）：讲话检索命中后「跳到这个时间点」看一眼。一次只解一张（全机同时一个）·有限流。"""
    eid, d = await content_api._load(user, draft_id)
    m = _media(d, media_id)
    await _rate_limit(f"content:frame:{eid}:{cs.actor_key(user)}", 60, MSG["too_fast"])
    # 有代理就从代理取（时间轴与原片对齐·4K / 高码率 / 本机解不了的素材都快）；没代理再读原片。代理优先、不以原片存在为前提
    # ——本地优先素材原片在员工电脑上（服务器只有代理），原来先找原片找不到就 404「取不到画面」，讲话检索「跳到时间点」对这
    # 类素材一律失效。
    path = ((media_proxy.ready_path(eid, draft_id, m) or mo.media_file(eid, draft_id, m))
            if m.get("kind") == "video" else None)
    probe = m.get("probe") if isinstance(m.get("probe"), dict) else {}
    if path is None:
        raise HTTPException(status_code=404, detail=MSG["frame_missing"])
    async with _FRAME_SEM:
        jpg = await mu.grab_frame(path, float(t), probe or {}, side=640)
    if not jpg:
        raise HTTPException(status_code=404, detail=MSG["frame_missing"])
    return Response(content=jpg, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=600", "X-Content-Type-Options": "nosniff"})


@router.put("/api/content/drafts/{draft_id}/media/{media_id}/sift/mark")
async def media_sift_mark(draft_id: int, media_id: str, body: SiftMarkBody,
                          user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """人改判（不改草稿内容·不动内容指纹）：不是废片 / 保留这个 / 不是重复 / 恢复自动。能看这条草稿的人都能改。"""
    eid, d = await content_api._load(user, draft_id)
    m = _media(d, media_id)
    kind, value = str(body.kind or ""), str(body.value or "")
    if kind not in mo.MARK_VALUES or (value not in mo.MARK_VALUES[kind] and value != "auto"):
        raise HTTPException(status_code=400, detail=MSG["bad_mark"])
    if body.shot is not None:
        p1 = mo._ok_stage(mo._sift(m), "p1") or {}
        if not any(isinstance(x, dict) and int(x.get("n") or 0) == int(body.shot) for x in p1.get("shots") or []):
            raise HTTPException(status_code=404, detail=MSG["shot_missing"])
    await _rate_limit(f"content:mark:{eid}:{cs.actor_key(user)}", 60, MSG["too_fast"])
    key = mo.unit_key(int(d["id"]), media_id, body.shot)
    if value == "auto":
        await mo._backend.del_mark(eid, kind, key)
    else:
        await mo._backend.set_mark(eid, kind, key, str(m.get("sha256") or ""), value, cs.actor_key(user),
                                   str(user.get("name") or user.get("account") or "")[:80])
    return {"ok": True, "message": MSG["marked"]}


@router.get("/api/content/drafts/{draft_id}/media/{media_id}/proxy")
async def media_proxy_file(draft_id: int, media_id: str, user: dict[str, Any] = Depends(current_user)) -> FileResponse:
    """素材的代理文件（素材库里播放·只给已经生成好的；终版成片照旧用原片）。"""
    eid, d = await content_api._load(user, draft_id)
    m = _media(d, media_id)
    p = media_proxy.ready_path(eid, draft_id, m)
    if p is None:
        raise HTTPException(status_code=404, detail=MSG["proxy_missing"])
    return FileResponse(p, media_type="video/mp4",
                        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


@router.get("/api/content/drafts/{draft_id}/media/{media_id}/thumb")
async def media_thumb(draft_id: int, media_id: str, user: dict[str, Any] = Depends(current_user)) -> FileResponse:
    eid, d = await content_api._load(user, draft_id)
    m = _media(d, media_id)
    name = str(m.get("thumb") or "")
    p = cs.safe_file(eid, draft_id, name) if ml._THUMB.match(name) else None
    if p is None:
        raise HTTPException(status_code=404, detail=MSG["thumb_missing"])
    return FileResponse(p, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})
