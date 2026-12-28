"""云端识别先估成本（和合并做）：老板打开「资料云端看图」之前，先看一眼大概每月多花多少积分。

估算本身是 的 `shared/cost_estimate.estimate_monthly_points(feature, *, enterprise_id, params) -> dict`（返回
{points_low, points_high, basis, known}）——本模块**只调用、不实现**它：把本企业近 30 天上传的、会交云端看图的资料量（
图片 / 扫描件 / 带图的文档份数与大小）作为参数交过去。的模块还没合进来 / 估不出 → 如实回「暂时估不出」，绝不编数。只按
积分口径（不出现模型名、美元、tokens）。
"""
from __future__ import annotations

from typing import Any

FEATURE = "kb_vision_cloud"
UNKNOWN = {"points_low": 0, "points_high": 0, "basis": "暂时估不出（估算功能还没装好，或近 30 天没有可参考的资料量）",
           "known": False}
_VISION_EXT = (".png", ".jpg", ".jpeg", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".pdf", ".pptx",
               ".docx", ".avif", ".dng", ".cr2", ".nef", ".arw")


async def recent_volume(eid: int | None, days: int = 30) -> dict[str, int]:
    """近 N 天本企业上传进知识库、会走看图精读的资料：{docs, bytes}。读不到 → {}。"""
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT name, size_bytes FROM kb_upload_files WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                "AND created_at > NOW() - make_interval(days => $2) LIMIT 5000", eid, int(days))
    except Exception:  # noqa: BLE001
        return {}
    docs = [r for r in rows if str(r["name"] or "").lower().endswith(_VISION_EXT)]
    return {"docs": len(docs), "bytes": int(sum(int(r["size_bytes"] or 0) for r in docs)), "days": int(days)}


def _clean(d: Any) -> dict[str, Any]:
    if not isinstance(d, dict):
        return dict(UNKNOWN)
    try:
        lo, hi = int(d.get("points_low") or 0), int(d.get("points_high") or 0)
    except (TypeError, ValueError):
        return dict(UNKNOWN)
    known = bool(d.get("known")) and hi >= lo >= 0
    return {"points_low": lo, "points_high": hi, "basis": str(d.get("basis") or "")[:300] or UNKNOWN["basis"],
            "known": known} if known else dict(UNKNOWN)


async def estimate(eid: int | None) -> dict[str, Any]:
    """→ {points_low, points_high, basis, known, volume}。估算模块不在 / 出错 → known=False。"""
    vol = await recent_volume(eid)
    try:
        from poc_pharma.shared import cost_estimate  # 实现（本批只调用）
        raw = cost_estimate.estimate_monthly_points(FEATURE, enterprise_id=int(eid or 0), params=dict(vol))
    except Exception:  # noqa: BLE001 - 没合进来 / 抛错：如实说估不出
        raw = None
    out = _clean(raw)
    out["volume"] = vol
    return out
