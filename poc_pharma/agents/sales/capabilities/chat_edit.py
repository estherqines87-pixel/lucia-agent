"""Aria 的对话剪辑工具（专业视频·对话剪辑路 A v1）。

员工一句话（「第二个镜头剪掉前 3 秒，字幕改成 XX，整体换成 4:5」）→ Aria 调这几个**固定编辑工具**改草稿的剪辑描述
（shared.video_edit·OPS 枚举·不写脚本、不跑任何命令）→ 先出低清草稿预览 → 员工看过说可以 → 出终版。

边界（铁律）：
- 谁在让 Aria 干活 = 对话上下文里的网页账号 / 飞书身份（content_store.actor_from_context）；员工只能动自己的草稿，
  老板/经理可以动全企业的；认不出企业 → 拒绝（绝不猜）。
- 改动 = 内容指纹变 = 回草稿、审批中的单撤回、老板要重新在预览里确认；这里**不提交、不发布**（提交走 submit_for_publish）。
- 稿子正在等老板确认（审批中）时，edit_video / undo_video_edit 第一次调用**不改、不撤单**，回 needs_confirm +question
  （原话问员工）；员工明确说确定后，Aria 带 confirm_withdraw=true 再调一次才改并撤单（不能替员工确认）。
- 终版只给「员工看过预览的那一版」（rev 对得上 + 有当前这一版的草稿预览）。
- 返回给模型的只有剪辑描述的数字与字幕原文（不含存储路径 / 文件地址）。
- 帧率（set_fps）：取值与成片面板同一个校验；改完带回 fps_plan——各平台那一版按平台帧率范围怎么换算、要不要另出成片原版
  （video_presets.plan_outputs 同一份算法·成片时照它出），让 Aria 如实告诉员工，不用员工自己去成片面板看。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_shots as _ms
from poc_pharma.shared import video_edit as ve
from poc_pharma.shared import video_presets as vp

_GUIDE = "到「内容中心」这条视频的「成片」里看草稿预览"


async def _actor() -> tuple[dict[str, Any], int]:
    actor = await cs.actor_from_context()
    eid = actor.get("enterprise_id")
    if eid is None:
        raise cs.ContentError("无法确定所属企业")
    return actor, int(eid)


def _brief(v: dict[str, Any]) -> dict[str, Any]:
    """剪辑描述给模型看的精简形状（镜头编号从 1 起·秒数保留两位）。"""
    shots = []
    for s in v.get("shots") or []:
        it: dict[str, Any] = {"shot": s["n"], "kind": s.get("kind"), "media": s.get("label"), "media_id": s.get("media_id"),
                              "dur": s.get("dur"), "captions": s.get("lines") or []}
        if s.get("kind") == "video":
            it.update({"in": s.get("in"), "out": s.get("out"), "speed": s.get("speed"), "media_dur": s.get("src_dur")})
        if s.get("transition"):
            it["transition"] = s["transition"]
        shots.append(it)
    return {"draft_id": v["draft_id"], "rev": v["rev"], "status": v["status"], "shots": shots, "total_sec": v["total"],
            "aspect": v["aspect"], "res": v["res"], "quality": v["quality"], "mbps": v.get("mbps"), "fps": v["fps"],
            "preview": v["preview"]["state"], "final": v["final"]["state"], "can_final": v["can_final"],
            **({"preview_note": ve.MSG["preview_media_stale"]} if v["preview"].get("stale_reason") == "media" else {}),
            "history": [{"rev": h["rev"], "ops": h["ops"]} for h in (v.get("history") or [])[:5]],
            "unused_media": [{"media_id": m["media_id"], "kind": m["kind"], "media": m["label"]}
                             for m in v.get("unused_media") or []][:10],
            # 素材整理：每个视频素材自动切好的段（「素材 X 的第 N 段」→ edit_video 的 segment）；废镜头写明原因
            "segments": {mid: [{"segment": x["n"], "in": x["in"], "out": x["out"],
                                **({"waste": "、".join(_ms.WASTE_LABELS.get(f, f) for f in x["flags"])} if x["flags"] else {})}
                               for x in segs[:12]]
                         for mid, segs in list((v.get("segments") or {}).items())[:12]}}


def _n(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(x)


def fps_plan(spec: dict[str, Any], channels: list[str]) -> dict[str, Any]:
    """改完帧率后给模型的话：各平台那一版拿到几帧、要不要另出成片原版（与成片时 / 成片面板同一个 plan_outputs）。"""
    fv = str(spec.get("fps") or "auto")
    if fv in vp.FPS_MODES:
        return {"fps": fv, "note": "成片时先按素材定帧率（auto = 跟原片同一制式的基础帧率、不自动升 60；source = 跟随原片、"
                                   f"最高 {vp.FPS_SOURCE_MAX} 帧），再按各平台的帧率范围各出一版。"}
    try:
        key = vp.parse_fps(spec.get("fps"))
    except vp.PresetError:
        return {"fps": fv}
    chans = [str(c) for c in channels if c]
    plan = vp.plan_outputs(spec, chans)
    by_name = {e["name"]: e for e in plan["encodes"]}
    label = vp.fps_label(key)
    out: dict[str, Any] = {"fps": key}
    by_p = {vp.platform_preset(p)["label"]: vp.fps_label(str(by_name[n]["fps"] or key))
            for p, n in plan["per_platform"].items() if p != vp.DEFAULT_KEY}
    if by_p:
        out["by_platform"] = by_p
    notes: list[str] = []
    for nt in plan["notes"]:
        p, kind = str(nt.get("platform") or ""), nt.get("kind")
        pl = vp.platform_preset(p)["label"] if p in vp.PLATFORMS else ""
        lo, hi = vp.fps_window(p)
        x = str(nt.get("value") or "")
        if kind in ("fps_cap", "fps_up"):
            g = vp.fps_fraction(x)
            k = vp.fps_fraction(key) / g if kind == "fps_cap" else g / vp.fps_fraction(key)
            how = ("整除抽帧、不插帧" if kind == "fps_cap" else "每帧重复、画面和时长不变") if k.denominator == 1 else "非整倍换算"
            x = vp.fps_label(x)
            notes.append(f"{pl} 最高 {_n(hi)} 帧：{pl} 那一版自动降到 {x} 帧（{how}），其它平台不受影响" if kind == "fps_cap"
                         else f"{pl} 最低 {_n(lo)} 帧：{pl} 那一版按 {x} 帧出（{how}），其它平台不受影响")
        elif kind == "fps_play":
            play = vp.platform_preset(p).get("fps_play") or [1440, 30]
            notes.append(f"{pl} 在 {x} 以下最高按 {play[1]} 帧播放；想按高帧率播放，清晰度要到 {x} 或以上")
        elif kind == "h264_l6":
            notes.append("4K 超过 60 帧的 H.264 不少手机和电视解不了，建议在成片设置里改选 HEVC")
    if any(e.get("master") for e in plan["encodes"]):
        notes.append(f"所选 {label} 帧没有平台能直接用：另出一版 {label} 帧的成片原版（下载和剪辑工程包用它），各平台照上面换算")
    if notes:
        out["notes"] = notes
    return out


def _ask(draft_id: int | str, exc: ve.NeedsConfirmError) -> dict[str, Any]:
    """审批中的稿子：什么都没改、审批单也没撤——把 question 原话问员工，员工确认后带 confirm_withdraw=true 再调。"""
    try:
        did: int | str = int(draft_id)
    except (TypeError, ValueError):
        did = str(draft_id)
    return {"ok": False, "needs_confirm": True, "draft_id": did, "question": str(exc),
            "note": "还没有改任何东西，审批单也没撤。请把 question 原话问员工；员工明确说确定改之后，"
                    "带同样的参数再加 confirm_withdraw=true 调一次。员工没明确同意不要传 confirm_withdraw，也不能替员工确认。"}


async def get_video_edit(draft_id: int | str | None = None) -> dict[str, Any]:
    """读一条短视频的剪辑描述（不给编号 = 自己最近改过的那条短视频）。只读。"""
    try:
        actor, eid = await _actor()
        if draft_id in (None, "", 0, "0"):
            d = await ve.latest_video(actor, eid)
            draft_id = int(d["id"])
        v = await ve.current(actor, eid, draft_id, for_ai=True)
    except cs.ContentError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **_brief(v)}


async def edit_video(draft_id: int | str, ops: list[dict[str, Any]] | None = None, base_rev: int | None = None,
                     preview: bool = True, confirm_withdraw: bool = False) -> dict[str, Any]:
    """按一组固定编辑操作改剪辑描述（= 一版）；默认改完接着出草稿预览。审批中的稿子先回 needs_confirm（见 _ask）。"""
    try:
        actor, eid = await _actor()
        clean = [{k: v for k, v in o.items() if v is not None} for o in (ops or []) if isinstance(o, dict)]
        for o in clean:
            if o.get("op") == "set_format":      # 整组成片设置只给界面用（模型用 set_aspect / set_output）
                return {"ok": False, "error": ve.MSG["bad_op"]}
        res = await ve.edit(actor, eid, draft_id, clean, base_rev=base_rev, preview=bool(preview),
                            confirm_withdraw=confirm_withdraw is True)
        v = await ve.current(actor, eid, res["draft"]["id"], for_ai=True)
        spec_now = (await ve.base_of(res["draft"]))[0] if "set_fps" in res["ops"] else None
    except ve.NeedsConfirmError as exc:
        return _ask(draft_id, exc)
    except cs.ContentError as exc:
        return {"ok": False, "error": str(exc)}
    out: dict[str, Any] = {"ok": True, "changed": res["changed"], **_brief(v),
                           "done": [ve.OP_LABELS.get(o, o) for o in res["ops"]]}
    if spec_now is not None:
        out["fps_plan"] = fps_plan(spec_now, list(res["draft"].get("channels") or []))
    if res["hints"]:
        out["caption_warnings"] = [f"第 {h['shot']} 个镜头的字幕：{h['label']}（{h['snippet']}）".replace("（）", "")
                                   for h in res["hints"]][:8]
    if not res["changed"]:
        out["note"] = "剪辑描述没有变化（改成的和原来一样）。"
    elif res["preview_queued"]:
        out["note"] = (f"已改好（第 {res['rev']} 版），草稿预览正在生成，一般几十秒；请员工{_GUIDE}，"
                       "看过没问题再说「出终版」。这条内容已回到草稿，原来的审批（如有）已撤回，发布前要重新提交、老板重新确认。")
    else:
        out["note"] = (f"已改好（第 {res['rev']} 版）。" + (f"草稿预览没排上：{res['preview_error']}。" if res.get("preview_error") else "")
                       + "这条内容已回到草稿，发布前要重新提交、老板重新确认。")
    return out


async def render_video_edit(draft_id: int | str, mode: str = "preview", rev: int | None = None) -> dict[str, Any]:
    """出片：preview 草稿预览 / final 终版（rev 必须是员工看过预览的那一版）。"""
    try:
        actor, eid = await _actor()
        res = await ve.render(actor, eid, draft_id, str(mode or ""), rev)
        v = await ve.current(actor, eid, res["draft"]["id"], for_ai=True)
    except cs.ContentError as exc:
        return {"ok": False, "error": str(exc)}
    note = (f"草稿预览正在生成（第 {v['rev']} 版），一般几十秒；请员工{_GUIDE}。" if mode == "preview" else
            f"终版正在后台制作（第 {v['rev']} 版），一般一两分钟；做好后到「内容中心」看成片，"
            "通过发布检查后提交老板确认。这一步不会发布。")
    return {"ok": True, "mode": mode, "draft_id": v["draft_id"], "rev": v["rev"], "note": note}


async def undo_video_edit(draft_id: int | str, to_rev: int | None = None,
                          confirm_withdraw: bool = False) -> dict[str, Any]:
    """撤回上一步（to_rev = 回到某一版）。不会自动出预览。审批中的稿子先回 needs_confirm（见 _ask）。"""
    try:
        actor, eid = await _actor()
        res = await ve.undo(actor, eid, draft_id, to_rev=to_rev, confirm_withdraw=confirm_withdraw is True)
        v = await ve.current(actor, eid, res["draft"]["id"], for_ai=True)
    except ve.NeedsConfirmError as exc:
        return _ask(draft_id, exc)
    except cs.ContentError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **_brief(v), "back_to": res["back_to"],
            "note": f"已回到第 {res['back_to']} 版的内容（记为第 {res['rev']} 版）。要看效果可以再出一次草稿预览。"}
