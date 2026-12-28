"""AI 同事的「单据 / 表格识别」工具。

本模块自己不读任何文件、不做任何识别：只把「本会话的 chat_id（来自上下文·不是模型填的参数）+ 要做什么 + 用哪份上传原件」
经内部服务令牌交给 main 的 `/api/internal/doc/run`（doc_api.py）；认人、开关、取原件、识别、价格红线、注入清洗全在
main。main 回来的文件写进本进程输出目录 → output_files.record（随回复带回 → 对话中枢存进「同事生成的文件」→ 计算环境可
接着用）。

入参只有固定枚举与「upload:latest / upload:编号」引用，没有任何自由文本能当命令（test_agent_tool_whitelist 锁）。
"""
from __future__ import annotations

import base64
import os
import re
import time
from pathlib import Path
from typing import Any

_MAIN = os.getenv("MAIN_URL", "http://main:8000").rstrip("/")
_HUB_RE = re.compile(r"^dash:(\d+):(\d+):([A-Za-z0-9]{1,32})$")
_PRE_TTL = 30.0
_PRE: dict[str, tuple[float, bool]] = {}
_UPLOAD_PROP: dict[str, Any] = {
    "type": "string", "pattern": "^upload:([0-9a-f]{32}|latest)$",
    "description": "用哪份上传原件：upload:latest（这段对话里最近上传的图片或 PDF，默认）或 upload:编号",
}

TABLE_EXCEL = "restore_table_excel"
FIELDS = "extract_document_fields"
MARKS = "check_seal_signature"
HAND = "read_handwriting"
CHART = "chart_to_table"
TOOL_NAMES = (TABLE_EXCEL, FIELDS, MARKS, HAND, CHART)
_DOC_TYPES = ("invoice", "delivery_note", "express", "statement", "business_card", "business_license")

TABLE_EXCEL_SCHEMA: dict[str, Any] = {
    "name": TABLE_EXCEL,
    "description": (
        "把用户在这段对话里上传的表格照片 / 扫描件 / PDF 还原成 Excel（xlsx）：按原表的行列还原文字、合并单元格照合并，"
        "数字列转成真数字可以直接算；**原表里的图片会保留**并嵌进对应的格子（找不准位置的放在表格右边并写明约在第几行）；"
        "识别没把握的格子标黄并写批注，提醒用户核对。生成的 Excel 会作为附件直接发给用户，之后也能交给 compute_sandbox 接着算。\n"
        "用户说「把这张表转成 Excel」「这个表格照片变成表格」「把扫描的报价表还原」时用。"
        "不要用：只是要读出文字（直接看图回答即可）、票据要拆字段入台账（用 extract_document_fields）。"
        "没调成功之前不要答应用户会出 Excel。结果里标黄的格子数要如实告诉用户。"
    ),
    "input_schema": {"type": "object", "properties": {"upload": _UPLOAD_PROP}, "required": []},
}


FIELDS_SCHEMA: dict[str, Any] = {
    "name": FIELDS,
    "description": (
        "把用户在这段对话里上传的票据单据照片 / 扫描件拆成字段：invoice 发票 / delivery_note 送货单 / express 快递单 / "
        "statement 对账单 / business_card 名片 / business_license 营业执照（新客户建档读信用代码、名称、地址）。"
        "识别结果会存成一份「待确认」单据：拿不准的字段（校验不过、和原图对不上、金额加不平、手写）会标黄，"
        "**必须由用户本人在「单据识别」页核对确认后才会入台账**——你不能替用户确认，也不要说已经入台账。\n"
        "用户说「把这张发票录一下」「识别这张名片」「这张快递单记下来」「读一下营业执照建档」时用。"
        "返回里每个字段带 status（ok / check=标黄 / missing=图上没有）和原因：标黄的要逐个如实告诉用户。"
        "不要用：只是想看图上写了什么（直接看图回答）、表格整张变 Excel（用 restore_table_excel）。"
    ),
    "input_schema": {"type": "object", "properties": {
        "doc_type": {"type": "string", "enum": list(_DOC_TYPES), "description": "单据类型"},
        "upload": _UPLOAD_PROP}, "required": ["doc_type"]},
}


MARKS_SCHEMA: dict[str, Any] = {
    "name": MARKS,
    "description": (
        "检查用户在这段对话里上传的合同 / 单据（照片、扫描件或 PDF）每一页有没有盖章、有没有手写签字。"
        "**只判断有没有，不判断真假**——回复里绝不说章或签名是真的、有效的。印章用颜色检测加看图，签字靠看图；"
        "看图模型不可用时签字一栏会写「没检查」，要如实转告。\n"
        "用户说「这份合同盖章了吗」「对方签字了没有」「帮我看看哪几页没盖章」时用。"
    ),
    "input_schema": {"type": "object", "properties": {"upload": _UPLOAD_PROP}, "required": []},
}
HAND_SCHEMA: dict[str, Any] = {
    "name": HAND,
    "description": (
        "认出用户在这段对话里上传的手写笔记 / 白板照片上的字（白板照片会先自动拉平阴影和反光）。"
        "没认准的行会带「【待核对】」，要如实告诉用户这些行需要对照原图核对。\n"
        "用户说「把白板上写的整理出来」「这张手写的单子写了什么」时用。手写的发票 / 送货单要入台账请用 extract_document_fields。"
    ),
    "input_schema": {"type": "object", "properties": {"upload": _UPLOAD_PROP}, "required": []},
}


CHART_SCHEMA: dict[str, Any] = {
    "name": CHART,
    "description": (
        "把用户在这段对话里上传的柱状图 / 折线图截图还原成数据表（Excel 附件）：横轴每个类别 × 每个系列的数值。"
        "图上标了数字就照抄并核对，没标就按坐标轴估读——估读的要告诉用户只能看趋势。只支持柱状图和折线图（饼图、3D 图等不支持），"
        "只还原数据，不画任何图、不做 3D。\n"
        "用户说「把这张图的数据弄出来」「这个柱状图变成表格」时用。"
    ),
    "input_schema": {"type": "object", "properties": {"upload": _UPLOAD_PROP}, "required": []},
}


def _chat_id() -> str:
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        return current_chat_id.get() or ""
    except Exception:  # noqa: BLE001
        return ""


async def _post(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any] | None:
    try:
        from poc_pharma.shared import internal_auth
        from poc_pharma.shared.http_client import get_client
        resp = await get_client().post(f"{_MAIN}{path}", json=payload, headers=await internal_auth.headers(),
                                       timeout=timeout)
        if resp.status_code != 200:
            return None
        d = resp.json()
        return d if isinstance(d, dict) else None
    except Exception:  # noqa: BLE001
        return None


async def usable() -> bool:
    """这个人这一轮能不能用（main 说了算·30 秒缓存）。不是对话中枢个人会话 → 直接 False（零 IO）。"""
    chat_id = _chat_id()
    if not _HUB_RE.match(chat_id):
        return False
    now = time.monotonic()
    hit = _PRE.get(chat_id)
    if hit and now - hit[0] < _PRE_TTL:
        return hit[1]
    d = await _post("/api/internal/doc/precheck", {"chat_id": chat_id}, 3.0)
    ok = bool(d and d.get("available"))
    if len(_PRE) > 2000:
        _PRE.clear()
    _PRE[chat_id] = (now, ok)
    return ok


async def tools_for_turn(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """本轮工具表：能用 → 原样；不能用 → 去掉本模块的工具（其余逐字节不变）。"""
    if not any(t.get("name") in TOOL_NAMES for t in tools):
        return tools
    if await usable():
        return tools
    return [t for t in tools if t.get("name") not in TOOL_NAMES]


def _safe_name(name: str) -> str:
    base = os.path.basename(str(name or "")).strip()
    base = re.sub(r"[^\w一-鿿.\-]", "_", base)[:100].lstrip(".")
    return base or "result"


def _save_files(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from poc_pharma.shared import output_files
    out: list[dict[str, Any]] = []
    root = Path(output_files.writable_output_dir()) / f"doc_{int(time.time() * 1000)}"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return out
    for f in files[:4]:
        try:
            data = base64.b64decode(str(f.get("b64") or ""), validate=True)
        except (ValueError, TypeError):
            continue
        p = root / _safe_name(str(f.get("name") or ""))
        try:
            p.write_bytes(data)
        except OSError:
            continue
        output_files.record(str(p))
        out.append({k: f[k] for k in ("name", "kind", "size", "unsure", "pictures") if k in f})
    return out


async def _run(action: str, agent: str, upload: str | None, timeout: float, **extra: Any) -> dict[str, Any]:
    payload = {"chat_id": _chat_id(), "agent": agent, "action": action,
               "upload": str(upload or "upload:latest"), **extra}
    try:   # 识别可能要几分钟（首次加载本机模型）：外面的作答上限一并往后推（只推后·有封顶）
        from poc_pharma.shared import llm_retry
        llm_retry.extend_deadline(timeout + 60)
    except Exception:  # noqa: BLE001
        pass
    d = await _post("/api/internal/doc/run", payload, timeout)
    if d is None:
        return {"ok": False, "message": "识别服务这会儿没连上，请稍后再试。"}
    if not d.get("ok"):
        return {k: d[k] for k in ("ok", "code", "message", "notes") if k in d}
    try:
        from poc_pharma.shared import llm_retry
        llm_retry.mark_side_effect()
    except Exception:  # noqa: BLE001
        pass
    saved = _save_files(list(d.get("files") or []))
    out = {k: d[k] for k in ("ok", "untrusted_content", "note", "summary", "notes", "stats", "fields",
                             "record_id", "confirm_hint", "result", "injection_neutralized") if k in d}
    out["attached_files"] = saved
    if d.get("files") and not saved:
        out.setdefault("notes", []).append("文件没能附上（写盘失败），请告诉用户稍后再试。")
    return out


def make_extract_document_fields(agent: str) -> Any:
    async def extract_document_fields(doc_type: str = "", upload: str | None = None, **_: Any) -> dict[str, Any]:
        if doc_type not in _DOC_TYPES:
            return {"ok": False, "message": "单据类型只能是：发票 / 送货单 / 快递单 / 对账单 / 名片 / 营业执照"}
        return await _run("fields", agent, upload, 600.0, doc_type=doc_type)
    return extract_document_fields


def make_check_seal_signature(agent: str) -> Any:
    async def check_seal_signature(upload: str | None = None, **_: Any) -> dict[str, Any]:
        return await _run("marks", agent, upload, 900.0)
    return check_seal_signature


def make_read_handwriting(agent: str) -> Any:
    async def read_handwriting(upload: str | None = None, **_: Any) -> dict[str, Any]:
        return await _run("handwriting", agent, upload, 600.0)
    return read_handwriting


def make_chart_to_table(agent: str) -> Any:
    async def chart_to_table(upload: str | None = None, **_: Any) -> dict[str, Any]:
        return await _run("chart", agent, upload, 600.0)
    return chart_to_table


def make_restore_table_excel(agent: str) -> Any:
    async def restore_table_excel(upload: str | None = None, **_: Any) -> dict[str, Any]:
        return await _run("table_excel", agent, upload, 900.0)
    return restore_table_excel


# ── 各同事挂哪些（schemas_for / dispatch_for）──────────────────────────────────
_SCHEMAS: dict[str, dict[str, Any]] = {TABLE_EXCEL: TABLE_EXCEL_SCHEMA, FIELDS: FIELDS_SCHEMA, MARKS: MARKS_SCHEMA,
                                       HAND: HAND_SCHEMA, CHART: CHART_SCHEMA}
_MAKERS: dict[str, Any] = {TABLE_EXCEL: make_restore_table_excel, FIELDS: make_extract_document_fields,
                           MARKS: make_check_seal_signature, HAND: make_read_handwriting, CHART: make_chart_to_table}
AGENT_TOOLS: dict[str, tuple[str, ...]] = {"cockpit": (TABLE_EXCEL, FIELDS, MARKS, HAND, CHART), "client": (FIELDS,)}


def schemas_for(agent: str) -> list[dict[str, Any]]:
    return [_SCHEMAS[n] for n in AGENT_TOOLS.get(agent, ())]


def dispatch_for(agent: str) -> dict[str, Any]:
    return {n: _MAKERS[n](agent) for n in AGENT_TOOLS.get(agent, ())}
