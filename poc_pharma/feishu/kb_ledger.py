"""知识库资料台账 + 价格红线台账（「上传的知识库也要落库到多维表格」）。

两张表，走和其它业务台账同一套「按名找不到就自动建」：
- **知识库资料台账**：每份上传的资料一行——名称/状态/切片数/大小/密级/上传人/时间/说明。
  老板在飞书里就能看到"传了什么、有没有成功、有没有一份漏掉"。
- **价格红线台账**：每次红线变动一行——品类/级别/加还是移除/来源/操作人/时间。
  以后能追"这条红线当初怎么来的"。

**两条硬约束**：
1. **价格红线**——台账里绝不写任何价格（只写品类名和级别）；
2. **绝不阻断主链路**——没配飞书 / 建表失败 / 网络挂，一律静默跳过，上传和红线操作照常成功
   （本地已有 `kb_upload_files` 表与 `audit_log` 留痕，台账只是给老板看的镜像）。
"""
from __future__ import annotations

import asyncio
from typing import Any

_SLUG_UPLOADS = "kb_uploads"
_SLUG_REDLINE = "redline_changes"
_BG: set[Any] = set()

_STATUS_ZH = {"ok": "已入库", "failed": "未成功", "queued": "转写中",
              "ignored": "已忽略", "ocr": "已入库(识别件)"}


def _register_names() -> None:
    """把两张新表登记进 ledger_tables 的名字表（自动建表要靠它找中文表名）。"""
    try:
        from poc_pharma.feishu import ledger_tables
        ledger_tables._NAMES.setdefault(_SLUG_UPLOADS, "知识库资料台账")
        ledger_tables._NAMES.setdefault(_SLUG_REDLINE, "价格红线台账")
    except Exception:  # noqa: BLE001
        pass


async def _write(slug: str, records: list[dict[str, Any]]) -> int:
    if not records:
        return 0
    _register_names()
    try:
        from poc_pharma.feishu import ledger_tables
        from poc_pharma.feishu import workspace as _ws
        from poc_pharma.feishu.client import FeishuClient
        app_token = _ws.ledger_app_token()
        if not app_token:
            return 0                                   # 没接飞书 → 静默跳过
        fc = FeishuClient()
        tid = await ledger_tables.ensure_table(fc, slug, sample=records[0])
        if not tid:
            return 0
        await fc.write_bitable_records(app_token, tid, records)
        return len(records)
    except Exception:  # noqa: BLE001 台账是附加镜像，永不反噬主链路
        return 0


def _upload_rows(items: list[dict[str, Any]], scope: str, by: str) -> list[dict[str, Any]]:
    rows = []
    for it in items[:200]:
        name = str(it.get("name") or "")
        if not name:
            continue
        rows.append({
            "资料名称": name,
            "状态": _STATUS_ZH.get(str(it.get("status") or ""), str(it.get("status") or "")),
            "切片数": int(it.get("chunks") or 0),
            "说明": str(it.get("note") or "")[:500],
            "知识库": str(scope or ""),
            "上传人": str(by or ""),
        })
    return rows


async def record_uploads(items: list[dict[str, Any]], *, scope: str = "", by: str = "") -> int:
    return await _write(_SLUG_UPLOADS, _upload_rows(items, scope, by))


def fire_and_forget_uploads(items: list[dict[str, Any]], *, scope: str = "", by: str = "") -> None:
    """上传端点用：丢后台，不让台账写入拖慢上传响应（保强引用防 GC）。"""
    try:
        t = asyncio.get_running_loop().create_task(record_uploads(items, scope=scope, by=by))
        _BG.add(t)
        t.add_done_callback(_BG.discard)
    except Exception:  # noqa: BLE001
        pass


async def record_redline(term: str, action: str, *, level: str = "", source: str = "",
                         by: str = "") -> int:
    """红线变动记一行。**只写品类名与级别，绝不写价格**（价格红线）。"""
    if not str(term or "").strip():
        return 0
    try:
        from poc_pharma.shared import redline_levels
        lv = level or redline_levels.level_of(term)
        lv_zh = redline_levels.label(lv)
    except Exception:  # noqa: BLE001
        lv_zh = "价格保密"
    return await _write(_SLUG_REDLINE, [{
        "品类": str(term)[:120],
        "操作": {"add": "加入红线", "remove": "移出红线", "level": "改级别",
               "review": "复核确认"}.get(action, action),
        "级别": lv_zh,
        "来源": str(source or "手动输入")[:200],
        "操作人": str(by or "")[:120],
    }])


def fire_and_forget_redline(term: str, action: str, *, level: str = "", source: str = "",
                            by: str = "") -> None:
    try:
        t = asyncio.get_running_loop().create_task(
            record_redline(term, action, level=level, source=source, by=by))
        _BG.add(t)
        t.add_done_callback(_BG.discard)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["record_uploads", "fire_and_forget_uploads", "record_redline",
           "fire_and_forget_redline"]
