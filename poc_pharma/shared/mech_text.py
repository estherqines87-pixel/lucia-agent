"""机械三维模型（STEP / IGES / STL·OBJ·3MF）摘要 → 给 AI 读的中文文字块（主服务侧）。

解析不在主服务里做：文件字节由 eng_reader 经内网交给识别隔离容器 kbvision 的 `/v1/eng/summarize`（一次性子进程），
这里只把外壳里的 summary 渲染成文字。总长上限、失败话术、截断提示由 eng_reader 统一管。
数字全是程序算出来的；STEP / IGES 的外形尺寸是近似值（不引几何内核·按棱边 / 曲线算），一律标「约」并写口径。
文件里来的字（零件名 / 软件名）是不可信数据：一律压成一行、去掉能冒充本块结构的符号。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.shared.pcb_text import _RE_UPLOAD, _mm, _san, _title

# 边界句（同 pcb_text：读取结果写明有什么、没什么，同事不许空头许诺「换个口径再读」）
_STEP_EDGE = ("边界：本结果只有按程序数出的统计（零件清单与个数、近似外形），没有每个零件实例的摆放坐标；"
              f"{_RE_UPLOAD}；要逐个位置得在原三维软件里查看或导出。")
_IGES_EDGE = ("边界：本结果只有按程序数出的统计（实体个数与类型、近似外形），没有每个实体的坐标；"
              f"{_RE_UPLOAD}；要逐个位置得在原三维软件里查看或导出。")
_MESH_EDGE = ("边界：本结果只有按程序算出的统计（面数、尺寸、面积、体积），没有每个物体的摆放坐标；"
              f"{_RE_UPLOAD}；要逐个位置得在三维软件里查看。")


def _size(sz: list[Any] | None) -> str:
    if not sz or len(sz) < 3:
        return ""
    return f"{_mm(sz[0])} × {_mm(sz[1])} × {_mm(sz[2])} 毫米"


def _num(v: Any, unit: str) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "?"
    if f >= 1e6 or (abs(f - round(f)) < 1e-9 and f >= 1):
        return f"{round(f):,} {unit}"
    return f"{f:.4g} {unit}" if f < 1000 else f"{f:,.1f} {unit}"


def render_step(s: dict[str, Any], name: str, env: dict[str, Any] | None = None) -> str:
    lines = ["【三维模型（STEP）读取结果】零件个数、装配结构、实体与面的个数都是程序逐项数出来的确数；"
             "外形尺寸是近似值（标「约」，口径见下）。"]
    info = [f"文件：{_san(name, 80)}；STEP 格式" + (f"（{s['schema']}）" if s.get("schema") else "")]
    if s.get("origin"):
        info.append(f"来源软件 {_san(s['origin'], 60)}")
    info.append(f"长度单位：{s['unit']}" if s.get("unit") else "文件里没写长度单位")
    lines.append("；".join(info) + "。")
    lines.append(_STEP_EDGE)
    sec = [0]
    _title(lines, sec, "零件与装配")
    if s.get("assembly"):
        top = "、".join(_san(t, 40) for t in (s.get("top") or [])[:5])
        lines.append("这是一个装配体" + (f"「{top}」" if top else "") + f"：共 {int(s.get('part_kinds') or 0)} 种零件、"
                     f"{int(s.get('part_instances') or 0)} 个零件实例"
                     + (f"，另有 {int(s['subassemblies'])} 个子装配" if int(s.get("subassemblies") or 0) else "") + "。")
    else:
        top = "、".join(_san(t, 40) for t in (s.get("top") or [])[:5])
        lines.append("这是单个零件" + (f"「{top}」" if top else "") + "（文件里没有装配关系）。"
                     if int(s.get("part_kinds") or 0) <= 1 else
                     f"文件里有 {int(s.get('part_kinds') or 0)} 个零件，彼此没有装配关系。")
    parts = s.get("parts") or []
    if parts and (s.get("assembly") or len(parts) > 1):
        lines.append("零件清单（每种零件在整个装配里一共用了几个，按装配层级逐层相乘算出）：")
        for i, (nm, n) in enumerate(parts, 1):
            lines.append(f"{i}. {_san(nm, 60) or '（未命名零件）'} × {int(n)}")
        if int(s.get("parts_more") or 0):
            lines.append(f"（另有 {int(s['parts_more'])} 种零件没列出）")
    lines.append(f"实体 {int(s.get('solids') or 0)} 个，面 {int(s.get('faces') or 0)} 个，文件里共 {int(s.get('entities') or 0)} 条数据记录。")
    _title(lines, sec, "外形尺寸")
    if s.get("size"):
        lines.append(f"约 {_size(s['size'])}（长 × 宽 × 高，按坐标轴方向的外接范围）")
        lines.append("口径：按模型所有棱边算——顶点、圆弧 / 椭圆弧按真实弧段外扩、样条曲线按控制点、装配按各零件的摆放位置换算；"
                     "曲面在棱边之外鼓出来的部分（球面顶、自由曲面中部）算不进去，所以是近似值。要精确尺寸请看原软件或 PDF 工程图。")
        if int(s.get("size_unplaced") or 0):
            lines.append(f"有 {int(s['size_unplaced'])} 处零件摆放位置没读出来，按原点放置计入——总尺寸可能不准")
        if s.get("size_capped"):
            lines.append("装配里的零件实例太多，只按前一部分算了外形")
    elif not s.get("unit_known"):
        lines.append("文件里没写长度单位，量不出尺寸")
    else:
        lines.append("没能从棱边算出外形尺寸")
    notes = []
    if int(s.get("mapped_items") or 0):
        notes.append("文件里用了「映射实例」方式的重复零件，这一部分没展开，零件个数与尺寸可能偏少")
    if s.get("truncated"):
        notes.append("文件太大，只统计了前一部分，数字可能偏少")
    if notes:
        _title(lines, sec, "说明")
        lines.extend(f"· {n}" for n in notes)
    from poc_pharma.shared.eng_reader import cap
    return cap("\n".join(lines).strip())


def render_iges(s: dict[str, Any], name: str, env: dict[str, Any] | None = None) -> str:
    lines = ["【三维模型（IGES）读取结果】实体个数与类型是程序逐条数出来的确数；外形尺寸是近似值（标「约」，口径见下）。"]
    info = [f"文件：{_san(name, 80)}；IGES 格式"]
    if s.get("origin"):
        info.append(f"来源软件 {_san(s['origin'], 60)}")
    info.append(f"单位：{s['unit']}" if s.get("unit") else "文件里没写单位")
    lines.append("；".join(info) + "。")
    lines.append(_IGES_EDGE)
    sec = [0]
    _title(lines, sec, "内容")
    lines.append(f"共 {int(s.get('entities') or 0)} 个实体：实体（B-rep）{int(s.get('solids') or 0)} 个、曲面 "
                 f"{int(s.get('surfaces') or 0)} 个、参与量尺寸的曲线 / 点 {int(s.get('curves') or 0)} 个"
                 + (f"、标注 / 注释 {int(s['annotations'])} 个" if int(s.get("annotations") or 0) else "") + "。")
    ty = s.get("types") or []
    if ty:
        lines.append("按类型：" + "、".join(f"{_san(t[0], 20)} {int(t[1])}" for t in ty[:30])
                     + (f"（另有 {int(s['types_more'])} 种）" if int(s.get("types_more") or 0) else ""))
    _title(lines, sec, "外形尺寸")
    if s.get("size"):
        lines.append(f"约 {_size(s['size'])}（长 × 宽 × 高，按坐标轴方向的外接范围）")
        if s.get("size_basis") == "surface_cp":
            lines.append("口径：文件里没有边界曲线，只能按曲面控制点估算——可能比实际偏大")
        else:
            lines.append("口径：按模型的边界曲线和点算（圆弧按真实弧段外扩、样条曲线按控制点、套上各自的变换矩阵）；"
                         "参数空间里的曲线、注释和隐藏的实体不算；曲面在边界曲线之外鼓出的部分算不进去，所以是近似值。")
        if s.get("scale") not in (None, 1, 1.0):
            lines.append(f"文件设了模型比例 {_mm(s['scale'])}，尺寸已按比例换算")
    elif not s.get("unit_known"):
        lines.append("文件里没写单位，量不出尺寸")
    else:
        lines.append("没能从曲线算出外形尺寸")
    if int(s.get("subfigures") or 0):
        _title(lines, sec, "说明")
        lines.append(f"· 文件里用了 {int(s['subfigures'])} 个子图实例（重复引用的图形），没展开——尺寸可能不准")
    from poc_pharma.shared.eng_reader import cap
    return cap("\n".join(lines).strip())


def render_mesh(s: dict[str, Any], name: str, env: dict[str, Any] | None = None) -> str:
    fmt = {"stl_binary": "STL（二进制）", "stl_ascii": "STL（文本）", "obj": "OBJ", "3mf": "3MF"}.get(str(s.get("format")), "网格")
    lines = ["【三维网格模型读取结果】下面的数字都是程序按三角面直接算出来的（尺寸就是网格本身的范围，不是估算）。",
             f"文件：{_san(name, 80)}；{fmt} 格式。", _MESH_EDGE]
    unit = "毫米" if s.get("unit_known") else ""
    if not unit:
        lines.append("这种格式的文件不记单位：下面的长度按文件里的原始数值给出（多数软件按毫米导出，请核对）。")
    u = unit or "单位"
    u2 = "平方毫米" if unit else "单位²"
    u3 = "立方毫米" if unit else "单位³"
    sec = [0]
    _title(lines, sec, "网格")
    lines.append(f"三角面：{int(s.get('faces') or 0)} 个" + (f"（另有 {int(s['degenerate'])} 个退化的三角面没算）"
                                                         if int(s.get("degenerate") or 0) else ""))
    sz = s.get("size") or []
    if len(sz) >= 3:
        lines.append(f"外接尺寸（长 × 宽 × 高，按坐标轴方向）：{_mm(sz[0])} × {_mm(sz[1])} × {_mm(sz[2])} {u}")
    lines.append(f"表面积：{_num(s.get('area'), u2)}")
    if s.get("volume") is not None:
        lines.append(f"体积：{_num(s.get('volume'), u3)}（网格封闭、朝向一致，按有向体积算）")
    else:
        lines.append("体积：算不了——网格不封闭或面的朝向不一致（有破洞 / 缺面 / 法向反了），算出来的数没有意义")
    bodies = s.get("bodies") or []
    if len(bodies) > 1 or s.get("format") == "3mf":
        _title(lines, sec, f"各物体（共 {int(s.get('bodies_total') or len(bodies))} 个）")
        for i, b in enumerate(bodies, 1):
            st = "封闭" if b.get("closed") and b.get("consistent") else (
                "不封闭" + (f"（{int(b['open_edges'])} 条开口边）" if int(b.get("open_edges") or 0) else ""))
            vol = f"·体积 {_num(b['volume'], u3)}" if b.get("volume") is not None else ""
            lines.append(f"{i}. {_san(b.get('name'), 40) or '（未命名）'}：{int(b.get('faces') or 0)} 个三角面·"
                         f"{_size(b.get('size')).replace('毫米', u)}·{st}{vol}")
    info = s.get("info") or {}
    notes = []
    if int(info.get("missing_refs") or 0):
        notes.append(f"有 {int(info['missing_refs'])} 处引用的物体在文件里没找到，没算进来")
    if info.get("freeform"):
        notes.append("文件里有自由曲面（curv / surf），这部分不是三角面，没算进来")
    if int(info.get("bad_lines") or 0):
        notes.append(f"有 {int(info['bad_lines'])} 行格式不对，已跳过")
    if notes:
        _title(lines, sec, "说明")
        lines.extend(f"· {n}" for n in notes)
    from poc_pharma.shared.eng_reader import cap
    return cap("\n".join(lines).strip())


__all__ = ["render_iges", "render_mesh", "render_step"]
