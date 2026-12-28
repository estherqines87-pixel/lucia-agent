"""Aria 的内容中心能力：出稿落草稿库 / 做短视频 / 提交对外发布审批。

边界（铁律）：
- **只提交审批，绝不直接发布**：submit_for_publish 落一张审批单就结束，老板在内容中心预览里确认后才算批准；所有平台都
  是人在 App 里发布后手动标记，没有任何自动发帖。
- 成片在 main 进程里做（销售容器只读根、没有素材持久卷）：这里只把「排队」写进库，main 的队列认领执行。
- 谁在让 Aria 干活 = 对话上下文里的网页账号 / 飞书身份（content_store.actor_from_context）；
  员工只能动自己的草稿，老板/经理可以动全企业的；认不出企业 → 拒绝（绝不猜）。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.shared import content_store as cs

# 内容工厂渠道 → 内容中心发布平台（海报文案不对应任何平台，先不预选）
_FACTORY_CHANNELS: dict[str, list[str]] = {"公众号": ["wechat_mp"], "朋友圈": ["moments"], "海报": []}
_GUIDE = "到「内容中心」预览、修改，通过发布检查后提交老板确认"


async def save_factory_drafts(pieces: list[dict[str, Any]]) -> dict[str, Any]:
    """内容工厂出的每一篇落成一条草稿。返回 {ids: [...], note}；存不进去如实说（不影响出稿本身）。"""
    try:
        actor = await cs.actor_from_context()
        eid = actor.get("enterprise_id")
        if eid is None:
            return {"ids": [], "note": "草稿库暂时没存上（认不出所属企业），文稿请从这里复制"}
        ids: list[int] = []
        for p in pieces:
            d = await cs.create(eid, created_by=cs.actor_key(actor), created_by_name=str(actor.get("name") or ""),
                                kind="post", title=str(p.get("topic") or "")[:cs.MAX_TITLE],
                                body=str(p.get("text") or ""), lang="zh",
                                channels=_FACTORY_CHANNELS.get(str(p.get("channel") or ""), []))
            ids.append(int(d["id"]))
            p["draft_id"] = int(d["id"])
        nums = "、".join(f"#{i}" for i in ids[:10]) + ("…" if len(ids) > 10 else "")
        return {"ids": ids, "note": f"已存进内容中心草稿库（{nums}），{_GUIDE}"}
    except Exception:  # noqa: BLE001 草稿库挂了不拖累出稿
        return {"ids": [], "note": "草稿库暂时没存上，文稿请从这里复制"}


async def _actor() -> tuple[dict[str, Any], int]:
    actor = await cs.actor_from_context()
    eid = actor.get("enterprise_id")
    if eid is None:
        raise cs.ContentError("无法确定所属企业")
    return actor, int(eid)


async def create_short_video(draft_id: int | str | None = None, topic: str = "",
                             media_ids: list[str] | None = None, aspect: str = "",
                             lang: str = "") -> dict[str, Any]:
    """把一条草稿（或 选题+素材）做成竖版/横版短视频：后台成片，回草稿编号。aspect 不给：新草稿按 9:16；已有草稿沿用它现在的
    画幅（对话剪辑里改过的画幅不被默认值盖掉）。"""
    try:
        actor, eid = await _actor()
        from poc_pharma.shared import content_jobs as cj
        if not cj.render_available():
            return {"ok": False, "error": "成片模块未就绪，暂时做不了短视频"}
        lg = (lang or "").strip().lower() or None
        if draft_id not in (None, "", 0, "0"):
            d = await cs.get(eid, draft_id)
            if not cs.can_edit(actor, d):
                return {"ok": False, "error": "草稿不存在"}
        else:
            ids = [str(x).strip() for x in (media_ids or []) if str(x).strip()][:cs.MAX_MEDIA]
            if not ids:
                return {"ok": False, "error": "请给草稿编号，或者给选题加素材编号（素材要先在内容中心上传）"}
            found = await cs._backend.find_media(eid, ids)
            by_id: dict[str, dict[str, Any]] = {}
            for row in found:
                if cs.is_manager(actor) or str(row.get("created_by") or "") in cs.owner_keys(actor):
                    by_id.setdefault(str(row["media"].get("id")), {**row["media"], "adopt_from": int(row["draft_id"])})
            missing = [i for i in ids if i not in by_id]
            if missing:
                return {"ok": False, "error": f"这些素材找不到：{'、'.join(missing[:5])}"}
            d = await cs.create(eid, created_by=cs.actor_key(actor), created_by_name=str(actor.get("name") or ""),
                                kind="video", title=(topic or "").strip()[:cs.MAX_TITLE], lang=lg or "zh",
                                media=[by_id[i] for i in ids])
        patch = {"aspect": aspect} if aspect else ({} if draft_id not in (None, "", 0, "0") else {"aspect": "9:16"})
        out = await cj.queue_render(eid, d["id"], patch, lang=lg)
        return {"ok": True, "draft_id": int(out["id"]), "render": "queued",
                "note": f"短视频已在后台制作（草稿 #{int(out['id'])}），一般一两分钟；做好后{_GUIDE}。"}
    except cs.ContentError as exc:
        return {"ok": False, "error": str(exc)}


async def submit_for_publish(draft_id: int | str, channels: list[str] | None = None) -> dict[str, Any]:
    """提交对外发布审批（只落审批单·绝不直接发布）。"""
    try:
        actor, eid = await _actor()
        from poc_pharma.shared import publish_approval as pa
        res = await pa.submit({**actor, "enterprise_id": eid}, draft_id, channels=channels)
    except cs.ContentError as exc:
        return {"ok": False, "error": str(exc)}
    if res.get("ok"):
        return {"ok": True, "submitted": True, "ticket_id": res.get("ticket_id"),
                "note": f"{res.get('message')}。这一步只是提交审批，还没有发布。"}
    rep = res.get("blocked") or {}
    items = [f"{b.get('label')}：{b.get('snippet') or ''}".rstrip("：") for b in rep.get("blocked") or []][:8]
    return {"ok": False, "submitted": False, "blocked": items,
            "note": "没通过发布检查，请把上面这些地方改掉后再提交（可以在内容中心直接改）。"}
