"""飞书富卡片渲染：把 Agent 最终文本确定性转成卡片 JSON 2.0。

纯转换层：不增删一字业务内容（价格红线正交——输入已是 filter_rx_price 过滤后的安全文本，
这里只决定「长什么样」，永不决定「说什么」）。任何解析异常 → 整体回退单 markdown 元素，
回复永不丢。流式快照与终稿走同一函数：打字机过程中表格逐行长出来。

识别四类结构（其余照走 markdown 元素，**加粗**/列表/链接/emoji 正常渲染）：
- GFM 表格（| 表头 | + |---| 分隔行）→ table 组件
- 高亮段（段首 /🚨→红、⚠️/→黄、✅/→绿、💡/📌→蓝）→ 浅色背景提示块
- 署名行（「——」开头）→ 灰字脚注
- 整行 --- → 分割线

依赖飞书卡片 JSON 2.0（table 组件、column background_style 需客户端 ≥7.9）。
"""

from __future__ import annotations

import json
import re
from typing import Any

# 英文 / 马来语落款「— Aria, Sales Assistant」同样是灰字脚注（单个长破折号 + 同事名 + 逗号）
_LATIN_SIGN_RE = re.compile(r"—\s*(?:Nova|Aria|Iris|Atlas|Ann|Esther|Argus)\s*,")

# 段首 emoji → 提示块底色（浅色 50 阶；顺序即优先级）
_CALLOUT_COLORS: tuple[tuple[str, str], ...] = (
    ("🔴", "red-50"),
    ("🚨", "red-50"),
    ("⚠", "yellow-50"),  # 兼容带/不带变体选择符的 ⚠️
    ("🟡", "yellow-50"),
    ("✅", "green-50"),
    ("🟢", "green-50"),
    ("💡", "wathet-50"),
    ("📌", "wathet-50"),
)

_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
_HR_RE = re.compile(r"^\s*-{3,}\s*$")


def _is_table_line(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.count("|") >= 2


def _split_cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _callout_color(paragraph: str) -> str | None:
    head = paragraph.lstrip()
    for mark, color in _CALLOUT_COLORS:
        if head.startswith(mark):
            return color
    return None


def _md_element(content: str) -> dict[str, Any]:
    # 提示词不该产出 #/>，这里兜底剥掉标记保留文字（与旧 tidy 同口径；*/| 保留给加粗与表格）
    content = re.sub(r"(?m)^[ \t]*#{1,6}[ \t]*", "", content)
    content = re.sub(r"(?m)^[ \t]*>[ \t]?", "", content)
    content = re.sub(r"\n{3,}", "\n\n", content)
    return {"tag": "markdown", "content": content.strip()}


def _table_element(header: list[str], rows: list[list[str]]) -> dict[str, Any]:
    columns = [
        {
            "name": f"c{i}",
            "display_name": h,
            "data_type": "lark_md",
            "horizontal_align": "left",
            "width": "auto",
        }
        for i, h in enumerate(header)
    ]
    return {
        "tag": "table",
        "page_size": min(max(len(rows), 1), 10),
        "row_height": "low",
        "header_style": {"bold": True, "text_color": "grey", "text_align": "left"},
        "columns": columns,
        "rows": [
            {f"c{i}": (r[i] if i < len(r) else "") for i in range(len(header))} for r in rows
        ],
    }


def _callout_element(text: str, color: str) -> dict[str, Any]:
    return {
        "tag": "column_set",
        "columns": [
            {
                "tag": "column",
                "padding": "8px 12px 8px 12px",
                "background_style": color,
                "elements": [_md_element(text)],
            }
        ],
    }


def _footer_element(line: str) -> dict[str, Any]:
    return {"tag": "markdown", "content": f"<font color='grey'>{line.strip()}</font>"}


def _flush_md(buf: list[str], elements: list[dict[str, Any]]) -> None:
    chunk = "\n".join(buf).strip()
    buf.clear()
    if chunk:
        elements.append(_md_element(chunk))


def _build_elements(text: str) -> list[dict[str, Any]]:
    lines = (text or "").strip().splitlines()
    elements: list[dict[str, Any]] = []
    md_buf: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        # 表格：表头行 + 紧跟分隔行才算（流式半截表格自然回退为普通文本，下一帧成表）
        if (
            _is_table_line(line)
            and i + 1 < n
            and _TABLE_SEP_RE.match(lines[i + 1])
        ):
            _flush_md(md_buf, elements)
            header = _split_cells(line)
            i += 2
            rows: list[list[str]] = []
            while i < n and _is_table_line(lines[i]):
                rows.append(_split_cells(lines[i]))
                i += 1
            elements.append(_table_element(header, rows))
            continue
        if _HR_RE.match(line):
            _flush_md(md_buf, elements)
            elements.append({"tag": "hr"})
            i += 1
            continue
        # 段落（到空行为止）整体判定：高亮块 / 署名脚注 / 普通 markdown
        if line.strip():
            par_lines = [line]
            j = i + 1
            while j < n and lines[j].strip() and not _is_table_line(lines[j]) \
                    and not _HR_RE.match(lines[j]):
                par_lines.append(lines[j])
                j += 1
            paragraph = "\n".join(par_lines)
            color = _callout_color(paragraph)
            if color:
                _flush_md(md_buf, elements)
                elements.append(_callout_element(paragraph, color))
            elif paragraph.strip().startswith("——") or _LATIN_SIGN_RE.match(paragraph.strip()):
                _flush_md(md_buf, elements)
                elements.append(_footer_element(paragraph))
            else:
                md_buf.extend(par_lines)
                md_buf.append("")  # 段间空行保留
            i = j
            continue
        md_buf.append("")
        i += 1
    _flush_md(md_buf, elements)
    return elements


def rich_card_content(text: str) -> str:
    """飞书富卡片(JSON 2.0)的 content 串。解析失败整体回退单 markdown 元素，永不抛。"""
    try:
        elements = _build_elements(text)
        if not elements:
            raise ValueError("no elements")
    except Exception:
        elements = [{"tag": "markdown", "content": str(text)}]
    card = {"schema": "2.0", "body": {"elements": elements}}
    return json.dumps(card, ensure_ascii=False)
