"""改过就越用越准——界面接口（逻辑在 shared/recognition_corrections.py）。

  POST /api/dashboard/recognition/corrections 记一条纠正（在职账号都能提·老板 / 经理提的当场生效，其他人的两人都改过才
  生效）GET /api/dashboard/recognition/corrections 看本企业记下的纠正（老板 / 经理）DELETE
  /api/dashboard/recognition/corrections/{kind}/{id} 删一条（老板 / 经理）以及（逻辑在 shared/visual_search.py）：POST
  /api/dashboard/visual/similar 以图搜图（素材库 + 知识库图片·按原有口径过滤）POST /api/dashboard/visual/product 拍照
  认商品（结果永远没有价格）GET /api/dashboard/visual/site-packs 现场照片检查的规则包（出厂示例 + 本企业自己的）POST
  /api/dashboard/visual/site-packs/{key} 存本企业规则包（老板 / 经理）POST /api/dashboard/visual/site-check 一张现场照
  片 × 规则包以及销售通话质检（整个功能由 FF_CALL_QA 控制·出厂关·逻辑在 shared/call_qa.py）：GET
  /api/dashboard/callqa/info 开没开、默认必说清单、录音上限（老板 / 经理）POST /api/dashboard/callqa/analyze 贴文字 /
  分段转写做质检POST /api/dashboard/callqa/upload C10-3：上传一通录音（必须勾「客户已同意录音」）→ 查毒 → 本机转写分人
  → 质检；录音临时文件做完当场删、转写不落库、回包只有计数与规则命中（不带原话）认人只认登录会话；按企业隔离。
"""
from __future__ import annotations

import os
import tempfile
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import _biz_viewer, _rate_limit, _scan_or_422, current_user

router = APIRouter()


class CorrectionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str = ""
    original: str = ""
    corrected: str = ""


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None or str(user.get("role") or "") == "vendor" or user.get("user_id") is None:
        raise HTTPException(status_code=403, detail="这个账号不能记识别纠正。")
    return int(eid)


@router.post("/api/dashboard/recognition/corrections")
async def add_correction(body: CorrectionBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import recognition_corrections as rc
    eid = _eid(user)
    if not rc.flag_on(eid):
        raise HTTPException(status_code=403, detail="「识别越用越准」没有打开（老板可以在「功能开关」里打开）。")
    await _rate_limit(f"recog:{eid}:{user.get('user_id')}", 60, "提交得太快了，请稍后再试。")
    try:
        res = await rc.remember(eid, body.kind, body.original, body.corrected,
                                by_uid=int(user["user_id"]), role=str(user.get("role") or ""))
    except rc.CorrectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("recognition_correction", uid=user.get("user_id"), kind=body.kind, state=res.get("state"))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, **res}


@router.get("/api/dashboard/recognition/corrections")
async def list_corrections(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import recognition_corrections as rc
    return {"items": await rc.list_for(_eid(user))}


@router.delete("/api/dashboard/recognition/corrections/{kind}/{cid}")
async def delete_correction(kind: str, cid: str, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import recognition_corrections as rc
    if kind not in rc.KINDS or not cid.isalnum() or len(cid) > 64:
        raise HTTPException(status_code=404, detail="这条纠正不在了")
    if not await rc.forget(_eid(user), kind, cid):
        raise HTTPException(status_code=404, detail="这条纠正不在了")
    return {"ok": True}


# ═══════════════ 以图搜图 / 拍照认商品 / 现场照片检查（逻辑在 shared/visual_search.py）═══════════════
MAX_IMG = 20 * 1024 * 1024


async def _img(file: UploadFile) -> tuple[bytes, str]:
    raw = await file.read(MAX_IMG + 1)
    if not raw:
        raise HTTPException(status_code=400, detail="没收到图片")
    if len(raw) > MAX_IMG:
        raise HTTPException(status_code=413, detail="图片太大（上限 20MB）")
    return raw, str(file.filename or "photo.jpg")[:120]


def _visual_gate(user: dict[str, Any]) -> int:
    from poc_pharma.shared import visual_search as vs
    eid = _eid(user)
    if not vs.flag_on(eid):
        raise HTTPException(status_code=403, detail="「以图搜图 / 拍照认商品 / 现场照片检查」没有打开（老板可以在「功能开关」里打开）。")
    return eid


@router.post("/api/dashboard/visual/similar")
async def visual_similar(file: UploadFile = File(...), user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import visual_search as vs
    eid = _visual_gate(user)
    await _rate_limit(f"visual:{eid}:{user.get('user_id')}", 20, "操作得太快了，请稍后再试。")
    raw, name = await _img(file)
    await _scan_or_422(name, raw, "img_search", user)          # 识别之前先查毒（拦下 422）
    return await vs.search_similar(user, raw, name)


@router.post("/api/dashboard/visual/product")
async def visual_product(file: UploadFile = File(...), user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import visual_search as vs
    eid = _visual_gate(user)
    await _rate_limit(f"visual:{eid}:{user.get('user_id')}", 20, "操作得太快了，请稍后再试。")
    raw, name = await _img(file)
    await _scan_or_422(name, raw, "photo_item", user)
    return await vs.recognize_product(user, raw, name)


@router.get("/api/dashboard/visual/site-packs")
async def visual_site_packs(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import visual_search as vs
    eid = _visual_gate(user)
    own: dict[str, Any] = {}
    try:
        import json as _json

        from poc_pharma.shared.webauth import _get_redis
        raw = await (await _get_redis()).hgetall(f"site_check:packs:{eid}")
        for k, v in (raw or {}).items():
            k = k.decode() if isinstance(k, (bytes, bytearray)) else str(k)
            own[k] = _json.loads(v)
    except Exception:  # noqa: BLE001 读不到企业自己的规则包：只给出厂示例（如实标注）
        return {"builtin": vs.BUILTIN_PACKS, "own": {}, "own_unavailable": True}
    return {"builtin": vs.BUILTIN_PACKS, "own": own}


class SitePackBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    rules: list[dict[str, Any]] = []


@router.post("/api/dashboard/visual/site-packs/{key}")
async def visual_site_pack_save(key: str, body: SitePackBody,
                                user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import visual_search as vs
    eid = _visual_gate(user)
    try:
        pack = await vs.save_pack(eid, key, {"name": body.name, "rules": body.rules})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "pack": pack}


@router.post("/api/dashboard/visual/site-check")
async def visual_site_check(pack: str = Form(...), file: UploadFile = File(...),
                            user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import visual_search as vs
    eid = _visual_gate(user)
    await _rate_limit(f"visual:{eid}:{user.get('user_id')}", 20, "操作得太快了，请稍后再试。")
    p = await vs.load_pack(eid, pack)
    if not p:
        raise HTTPException(status_code=404, detail="没有这个规则包")
    raw, name = await _img(file)
    await _scan_or_422(name, raw, "site_check", user)
    return await vs.check_photo(user, raw, p, name)


# ═══════════════ 更多方言（逻辑在 shared/dialect_asr.py）═══════════════
class DialectBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    dialects: list[str] = []


@router.get("/api/dashboard/asr/dialects")
async def asr_dialects(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import dialect_asr as da
    eid = _eid(user)
    return {"options": [{"code": k, "name": v["name"]} for k, v in da.DIALECTS.items()],
            "selected": await da.get_dialects(eid)}


@router.post("/api/dashboard/asr/dialects")
async def asr_dialects_set(body: DialectBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import dialect_asr as da
    return {"ok": True, "selected": await da.set_dialects(_eid(user), body.dialects)}


# ═══════════════ 接进销存 / 财务软件·只读（逻辑在 shared/erp_import.py）═══════════════
@router.get("/api/dashboard/erp/connectors")
async def erp_connectors(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import erp_import
    _eid(user)
    return {"connectors": erp_import.connectors_view()}


ERP_MAX_UPLOAD = 95 * 1024 * 1024   # = erp_import.MAX_UPLOAD（原 30MB → 95MB·边收边写盘·不整份进内存）


@router.post("/api/dashboard/erp/preview")
async def erp_preview(file: UploadFile = File(...), user: dict[str, Any] = Depends(_biz_viewer),
                      kind: Annotated[str, Form()] = "", vendor: Annotated[str, Form()] = "",
                      date_format: Annotated[str, Form()] = "auto") -> dict[str, Any]:
    """导出文件只读预览（老板 / 经理）：认出是哪家哪种表、列怎么对、几行样本；受管制品那几行的钱类字段隐藏。上传边收边写盘（
    上限 95MB·几十万行的大文件也只读开头 + 数行数）→ 按落盘路径查毒 → 预览 → 登记暂存（回 token·改列对应走 /erp/remap、
    确认导入走 /erp/import，不用再传一次文件）。可带人选的表种类 / 是哪家。暂存不了（超行数 / 缓存库不可用）→ token 为
    空，界面照实说。查毒拦下 / 认不出 → 落盘文件当场删。"""
    from poc_pharma.shared import erp_import, runtime_flags
    eid = _eid(user)
    if not runtime_flags.is_on_for(eid, "FF_ERP_IMPORT", default=True):
        raise HTTPException(status_code=403, detail="进销存 / 财务软件导入没有打开（老板可以在「功能开关」里打开）。")
    if not erp_import.encryption_ready():
        # D2-3（B13=A）：没配加密钥匙就拒收——在落盘之前拒（导出文件一个字节都不写到暂存盘），与官方接口令牌「没钥匙拒存」同口径
        raise HTTPException(status_code=409, detail=erp_import.NO_KEY_MSG, headers={"X-QK-Need": "enc_key"})
    await _rate_limit(f"erp:{eid}:{user.get('user_id')}", 10, "操作得太快了，请稍后再试。")
    name = str(file.filename or "export.xlsx")[:120]
    try:
        path, sha, size = await erp_import.spool_upload(file, ERP_MAX_UPLOAD)
    except ValueError:
        raise HTTPException(status_code=413, detail="文件太大（上限 95MB）：请在软件里按时间段分批导出。") from None
    except OSError:
        raise HTTPException(status_code=503, detail="服务器暂存盘写不进去，请联系服务商检查。") from None
    keep = False
    try:
        if size:
            await _scan_or_422(name, None, "erp", user, path=path)   # 识别之前先查毒（按落盘路径·不整份读进内存）
        try:
            out = await erp_import.preview(name, b"", kind=kind[:20], vendor=vendor[:40], path=path,
                                           date_format=date_format[:8])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        total = out.pop("_rows_total", None) if isinstance(out, dict) else None
        if isinstance(total, int):
            out["too_many_rows"] = total > erp_import.import_max_rows()
            out["max_rows"] = erp_import.import_max_rows()
            out["token"] = await erp_import.stage(eid, user.get("user_id"), name, path, sha, total)
            keep = bool(out["token"])
        return out
    finally:
        if not keep:
            erp_import.drop_file(path)


# ═══════════════ 销售通话质检（整个功能出厂关·逻辑在 shared/call_qa.py）═══════════════
class CallQaBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = ""
    segments: list[dict[str, Any]] = []
    checklist: list[str] = []
    consent_confirmed: bool = False


@router.post("/api/dashboard/callqa/analyze")
async def callqa_analyze(body: CallQaBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """一通电话的转写（分段或整段文字）→ 质检结果（老板 / 经理）。要先在功能开关里开、每一通都要勾「客户已同意录音」。"""
    from poc_pharma.shared import call_qa
    eid = _eid(user)
    if not call_qa.flag_on(eid):
        raise HTTPException(status_code=403, detail="销售通话质检没有打开（涉及录音合规：老板确认后在「功能开关」里开）。")
    if not body.consent_confirmed:
        raise HTTPException(status_code=400, detail="请先确认这通电话的客户已同意录音，再做质检。")
    segs = body.segments or call_qa.segments_from_text(body.text)
    if not segs:
        raise HTTPException(status_code=400, detail="没有可质检的内容")
    res = await call_qa.analyze(segs, checklist=body.checklist or None)
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("call_qa", uid=user.get("user_id"), consent=True, **res["counts"])
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "consent_by": user.get("user_id"), **res}


# ── 通话质检界面 + 录音上传入口 ─────────────────────────────────────────────
CALLQA_OFF = "销售通话质检没有打开（涉及录音合规：老板确认后在「功能开关」里开）。"
CALLQA_NO_CONSENT = "请先确认这通电话的客户已同意录音，再做质检。"
CALLQA_NOTHING = "这段录音没听出内容（或本机转写服务这会儿不在），请换一段清楚的录音再试。"
CALLQA_TOO_BIG = "录音太大（上限 200MB），请截短后再传。"
CALLQA_EMPTY = "录音是空的"
CALLQA_NO_POINTS = "本企业积分不足，暂时没法转写录音，请联系管理员充值后再试。"
_CALLQA_EXT = (".m4a", ".mp3", ".wav", ".webm", ".ogg", ".oga", ".aac", ".amr", ".mp4", ".mov", ".3gp", ".flac", ".opus")


def _callqa_public(res: dict[str, Any]) -> dict[str, Any]:
    """回给界面的只有计数与规则命中（谁、第几秒、哪条规则、高 / 中）——不带原话片段（原始转写不出这次请求、也不落库）。"""
    return {"findings": [{"speaker": f.get("speaker"), "start": f.get("start"), "kind": f.get("kind"),
                          "severity": f.get("severity")} for f in res.get("findings") or []],
            "missing": list(res.get("missing") or []), "counts": dict(res.get("counts") or {})}


def _checklist(raw: str) -> list[str] | None:
    import re as _re
    items = [x.strip() for x in _re.split(r"[\n,，;；、]+", str(raw or "")) if x.strip()]
    return [x[:20] for x in items[:30]] or None


@router.get("/api/dashboard/callqa/info")
async def callqa_info(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """通话质检页要的：开没开（FF_CALL_QA·出厂关）、默认必说清单、录音上限。只读。"""
    from poc_pharma.shared import call_qa
    eid = _eid(user)
    return {"enabled": call_qa.flag_on(eid), "checklist": list(call_qa.DEFAULT_CHECKLIST),
            "max_mb": call_qa.MAX_BYTES // (1024 * 1024), "keeps_transcript": False}


@router.post("/api/dashboard/callqa/upload")
async def callqa_upload(file: UploadFile = File(...), consent_confirmed: bool = Form(False), checklist: str = Form(""),
                        user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """一通录音 → 质检（老板 / 经理）。没开 403、没勾「客户已同意录音」400（录音一个字节都不落盘）；
    查毒拦下 422；转写在本机（分人接口 shared/diarize·没有就本机分段转写当一个人）；临时文件做完当场删。"""
    from poc_pharma.shared import call_qa
    from poc_pharma.shared import doc_vision as dv
    eid = _eid(user)
    if not call_qa.flag_on(eid):
        raise HTTPException(status_code=403, detail=CALLQA_OFF)
    if not consent_confirmed:
        raise HTTPException(status_code=400, detail=CALLQA_NO_CONSENT)
    await _rate_limit(f"callqa:{eid}:{user.get('user_id')}", 6, "操作得太快了，请稍后再试。")
    if not await dv.billing_ok(eid):        # 服务端在我们这里的企业：转写按「资料识别」扣积分（私有化恒放行）
        raise HTTPException(status_code=402, detail=CALLQA_NO_POINTS, headers={"X-QK-402": "points"})
    name = str(file.filename or "录音")
    ext = os.path.splitext(name)[1].lower()
    if ext not in _CALLQA_EXT:
        ext = ".m4a"
    fd, path = tempfile.mkstemp(prefix="qkcq_", suffix=ext)     # 0600·做完当场删
    try:
        size = 0
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > call_qa.MAX_BYTES:
                    raise HTTPException(status_code=413, detail=CALLQA_TOO_BIG)
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail=CALLQA_EMPTY)
        await _scan_or_422(name, None, "call_qa", user, path=path)     # 转写之前先查毒（按落盘路径扫）
        async with dv.Metered(eid):
            segs = await call_qa.diarized_segments(path, enterprise_id=eid)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if not segs:
        raise HTTPException(status_code=422, detail=CALLQA_NOTHING)
    n_seg = len(segs)
    speakers = len({str(x.get("speaker") or "") for x in segs if isinstance(x, dict)})
    res = await call_qa.analyze(segs, checklist=_checklist(checklist))
    del segs
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("call_qa", uid=user.get("user_id"), consent=True, source="upload", **res["counts"])
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "consent_by": user.get("user_id"), "segments": n_seg, "speakers": speakers,
            **_callqa_public(res)}
