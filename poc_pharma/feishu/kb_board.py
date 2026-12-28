"""知识库台账（飞书多维表格镜像，best-effort）——。

权威源是本地 kb_sources/kb_chunks（shared/knowledge_base.py，Agent 检索走本地）；这张飞书台账是
给老板在飞书里**看知识库有什么**的可视化镜像：按「资料名+分类」upsert，删除标记状态不删行（留痕）。
写失败/无凭据/mock 一律静默吞掉，绝不阻断本地入库（照 profile_board 口径）。

⚠️ token 现读不固化：ledger token 在**函数时**取（import 时固化 = 先启动后配飞书的场景恒空，12 个写入器批量踩过）。
价格红线正交：只镜像元数据（资料名/分类/密级/片段数/状态/时间），绝不写正文与价格。
机密资料照样列名（老板本就该在台账看到它存在），但正文永远只在本地。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from poc_pharma.feishu import workspace as _ws

# #3：镜像 upsert 串行化——删除+重新上传的两个 fire-and-forget task 排队执行，
# 第二个能看到第一个的结果，不会并发各建一行（配合自愈去重=双保险）。
_upsert_lock = asyncio.Lock()

_TABLE_NAME = "知识库台账"
_FIELDS = [
    {"field_name": "资料名", "type": 1},
    {"field_name": "分类", "type": 1},       # scope：公司库 internal / 对客库 concierge_kb / 群
    {"field_name": "类型", "type": 1},       # file/text/…
    {"field_name": "密级", "type": 1},
    {"field_name": "片段数", "type": 2},
    {"field_name": "状态", "type": 1},       # 已入库 / 已删除
    {"field_name": "上传人", "type": 1},
    {"field_name": "更新时间", "type": 5},
]

_table_id_box: dict[str, str] = {}


def _enabled() -> bool:
    return os.getenv("FF_KB_MIRROR", "1").strip().lower() not in ("0", "false", "off")


def _client() -> Any:
    from poc_pharma.feishu.client import FeishuClient

    return FeishuClient(app_id=os.getenv("FEISHU_APP_ID"),
                        app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)


async def _ensure_table(fc: Any, app_token: str) -> str:
    if "tid" in _table_id_box:
        return _table_id_box["tid"]
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = await get_client().get(
        f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables?page_size=100",
        headers=headers, timeout=15.0)
    for t_ in resp.json().get("data", {}).get("items", []):
        if t_.get("name") == _TABLE_NAME:
            _table_id_box["tid"] = t_["table_id"]
            return t_["table_id"]
    resp = await get_client().post(
        f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables",
        headers=headers, json={"table": {"name": _TABLE_NAME, "fields": _FIELDS}}, timeout=15.0)
    tid = resp.json()["data"]["table_id"]
    _table_id_box["tid"] = tid
    print(f"[kb_board] 已自动创建台账表 {_TABLE_NAME} → {tid}")
    return tid


async def _find_records(fc: Any, app_token: str, tid: str,
                        source_name: str, scope: str) -> list[str]:
    """按「资料名 + 分类」找**全部**匹配行（拿前 500 行内存匹配——知识库量级足够）。

    #3 根治：返回全部而非第一个——历史/竞态可能已产生同名多行，_upsert 据此自愈去重。
    查询失败**抛异常**（绝不静默返回空→那会让 _upsert 盲目新建又叠一条重复）。"""
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}"}
    out: list[str] = []
    page_token = ""
    for _ in range(20):   # 翻页——台账破 500 行后不翻页会漏查同名旧行→每次重传都新建
        url = (f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{tid}/records"
               f"?page_size=500" + (f"&page_token={page_token}" if page_token else ""))
        resp = await get_client().get(url, headers=headers, timeout=15.0)
        resp.raise_for_status()   # HTTP 层失败→抛（宁可这次不镜像,也不新建重复）
        body = resp.json()
        # 飞书惯例是 200 + body code≠0（token 过期/限流等）——不能当"查到空"→盲新建重复行
        if body.get("code") not in (0, None):
            raise RuntimeError(f"feishu bitable list code={body.get('code')}")
        data = body.get("data", {}) or {}
        for item in data.get("items", []) or []:
            f = item.get("fields", {})
            if str(f.get("资料名", "")) == source_name and str(f.get("分类", "")) == scope:
                rid = item.get("record_id")
                if rid:
                    out.append(rid)
        page_token = data.get("page_token") or ""
        if not data.get("has_more") or not page_token:
            break
    return out


async def _upsert(fields: dict[str, Any], source_name: str, scope: str) -> bool:
    async with _upsert_lock:
        return await _upsert_locked(fields, source_name, scope)


async def _upsert_locked(fields: dict[str, Any], source_name: str, scope: str) -> bool:
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    app_token = _ws.ledger_app_token()
    if not app_token:
        return False
    fc = _client()
    tid = await _ensure_table(fc, app_token)
    rids = await _find_records(fc, app_token, tid, source_name, scope)
    if rids:
        token = await fc.get_tenant_access_token()
        hdr = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        # 更新第一行为准
        await get_client().put(
            f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{tid}/records/{rids[0]}",
            headers=hdr, json={"fields": fields}, timeout=15.0)
        # #3 自愈去重：同名多余行（历史/竞态遗留）一并删掉，台账每份资料恒一行
        for extra in rids[1:]:
            try:
                await get_client().delete(
                    f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{tid}/records/{extra}",
                    headers=hdr, timeout=15.0)
            except Exception:  # noqa: BLE001 删重复失败不影响主行已更新
                pass
    else:
        await fc.write_bitable_records(app_token, tid, [fields])
    return True


def _scope_label(scope: str) -> str:
    internal = os.getenv("KB_INTERNAL_SCOPE", "internal")
    if scope == internal:
        return "公司知识库"
    if scope == os.getenv("CONCIERGE_KB_CHAT_ID", "concierge_kb"):
        return "对客知识库"
    return scope or "-"


async def mirror_ingest(scope: str, source_name: str, *, kind: str = "file",
                        sensitivity: str = "internal", chunks: int = 0,
                        uploaded_by: str = "") -> bool:
    """入库后镜像一行（upsert）。失败静默 False。"""
    if not _enabled():
        return False
    try:
        from poc_pharma.feishu.bitable_values import now_ms
        return await _upsert(
            {"资料名": source_name, "分类": _scope_label(scope), "类型": kind,
             "密级": sensitivity, "片段数": chunks, "状态": "已入库",
             "上传人": uploaded_by or "-", "更新时间": now_ms()},
            source_name, _scope_label(scope))
    except Exception:  # noqa: BLE001 - 镜像绝不阻断入库
        return False


async def mirror_delete(scope: str, source_name: str) -> bool:
    """删除后把状态改「已删除」（留痕不删行）。"""
    if not _enabled():
        return False
    try:
        from poc_pharma.feishu.bitable_values import now_ms
        return await _upsert(
            {"资料名": source_name, "分类": _scope_label(scope),
             "状态": "已删除", "更新时间": now_ms()},
            source_name, _scope_label(scope))
    except Exception:  # noqa: BLE001
        return False


async def mirror_status(scope: str, source_name: str, status: str) -> bool:
    """取代链等状态变化的镜像（已作废/捞回后回「已入库」）。留痕不删行，失败静默。"""
    if not _enabled():
        return False
    try:
        from poc_pharma.feishu.bitable_values import now_ms
        return await _upsert(
            {"资料名": source_name, "分类": _scope_label(scope),
             "状态": status, "更新时间": now_ms()},
            source_name, _scope_label(scope))
    except Exception:  # noqa: BLE001
        return False


async def mirror_sensitivity(scope: str, source_name: str, sensitivity: str) -> bool:
    if not _enabled():
        return False
    try:
        from poc_pharma.feishu.bitable_values import now_ms
        return await _upsert(
            {"资料名": source_name, "分类": _scope_label(scope),
             "密级": sensitivity, "更新时间": now_ms()},
            source_name, _scope_label(scope))
    except Exception:  # noqa: BLE001
        return False
