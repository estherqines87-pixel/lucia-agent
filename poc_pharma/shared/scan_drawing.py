"""扫描版图纸（效果有限、如实标注）：只有图片 / 扫描 PDF、没有 DWG 原文件时，从**认出来的字**里整理图纸信息。

能做的（全靠本机认字的结果·纯文本整理·不调云端）：
- 编号标注：「字母 + 数字」的短编号（R1 / KD-3 / A12b）各出现几处；
- 尺寸数字：图上的三到五位整数（毫米图纸的尺寸标注常见形状）按出现次数排；面积写法（23.5㎡ / 23.5m2 / 23.5 平方米）单列；
- 房间 / 区域名：以「室 / 房 / 厅 / 间 / 区 / 库 / 廊 / 梯 / 卫 / 厨 / 台」等结尾的短词；
- 图签：图名 / 图号 / 比例 / 日期 这几栏后面跟着的字。
做不到的（照实写进结果）：数不了图块、量不了线条长度与面积、分不清哪个编号属于哪个房间；数字是认字认出来的，可能认错（尤其 1 / 7、0 / 8）。
要准确计数请拿 DWG / DXF 原文件。入口：识别流程认出「这是一张图纸」后调 `summarize(text)` / `render(...)`（接线归识别那一批·见交接）。
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any

TOP_N = 40
_CODE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,3}-?\d{1,4}[a-z]?)(?![A-Za-z0-9])")
_DIM = re.compile(r"(?<![\d.])(\d{3,5})(?![\d.])")
_AREA = re.compile(r"(\d+(?:\.\d+)?)\s*(?:㎡|m2|m²|平方米|平米)", re.I)
_ROOM = re.compile(r"([一-鿿]{1,6}(?:室|房|厅|间|区|库|廊|梯|卫|厨|台|井|道|阳台))")
_TITLE = re.compile(r"(图名|图号|比例|日期|工程名称|设计|审核)\s*[:：]?\s*([^\s:：]{1,30})")
_NOT_ROOM = {"卫生间", "楼梯间"}       # 这两个也算房间——留着；占位：以后要排除的常见误认写这里


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "")


def summarize(text: str) -> dict[str, Any]:
    t = _norm(text)
    codes = Counter(m.group(1) for m in _CODE.finditer(t))
    dims = Counter(int(m.group(1)) for m in _DIM.finditer(_AREA.sub(" ", t)) if 100 <= int(m.group(1)) <= 99999)
    areas = [float(m.group(1)) for m in _AREA.finditer(t)]
    rooms = Counter(m.group(1) for m in _ROOM.finditer(t))
    title: dict[str, str] = {}
    for m in _TITLE.finditer(t):
        title.setdefault(m.group(1), m.group(2))
    return {"codes": codes.most_common(TOP_N), "dims": dims.most_common(TOP_N), "areas": areas[:TOP_N],
            "rooms": rooms.most_common(TOP_N), "title": title, "chars": len(t.strip())}


def looks_like_drawing(name: str, text: str) -> bool:
    """文件名或认出的字像图纸（平面图 / 施工图 / 图号 / 比例 1:100 …）。只作提示用。"""
    n = _norm(name).lower()
    if any(k in n for k in ("图纸", "平面图", "施工图", "立面图", "剖面图", "drawing", "floorplan", "floor plan", "dwg")):
        return True
    t = _norm(text)
    return bool(re.search(r"比例\s*[:：]?\s*1\s*[:：/]\s*\d{2,4}|图号|图名", t))


def render(s: dict[str, Any], name: str) -> str:
    lines = ["【扫描版图纸读取结果】这是从图片上认出来的字整理的，不是 CAD 原文件里的确数——效果有限，请核对。",
             f"文件：{str(name)[:80]}；认出文字约 {int(s.get('chars') or 0)} 字。"]
    if s.get("title"):
        lines.append("图签：" + "；".join(f"{k} {v}" for k, v in s["title"].items()))
    if s.get("codes"):
        lines.append("编号标注（按认出的文字数·一处标注不一定等于一个设备）：" + "；".join(f"{c} ×{n}" for c, n in s["codes"]))
    if s.get("rooms"):
        lines.append("房间 / 区域名：" + "、".join(f"{r}" + (f"×{n}" if n > 1 else "") for r, n in s["rooms"]))
    if s.get("areas"):
        lines.append("图上写着的面积：" + "、".join(f"{a:g} 平方米" for a in s["areas"]))
    if s.get("dims"):
        lines.append("尺寸数字（图上认出的三到五位数·多半是毫米）：" + "；".join(f"{d}" + (f"×{n}" if n > 1 else "") for d, n in s["dims"]))
    lines.append("边界：扫描图只认得出字——数不了图块、量不了线条长度和面积、分不清编号属于哪个房间；认字可能认错（1 / 7、0 / 8 常混）。"
                 "要准确计数、按房间归类，请拿 DWG / DXF 原文件。")
    return "\n".join(lines)


__all__ = ["looks_like_drawing", "render", "summarize"]
