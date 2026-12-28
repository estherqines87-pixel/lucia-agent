"""CAD 图纸（DWG / DXF）摘要 → 给 AI 读的中文文字块（工程文件读取框架里 CAD 这一类的渲染函数·主服务侧）。

解析不在主服务里做：图纸字节由 eng_reader 经内网交给识别隔离容器 kbvision 的 `/v1/eng/summarize`（GNU LibreDWG 把 DWG
转成 DXF + ezdxf 统计·一次性子进程·见 cad_reader.py），这里只把外壳里的 summary 渲染成文字。
总长上限、失败话术、截断提示由 eng_reader 统一管（eng_files.CAD 登记了这一类的导出指引）。

数字全是程序逐个数出来的确数；「按图分开」与「图例对照」是按版面推断——文字块里写明口径，AI 回答时照着说。
只做「进」：产出的文字照旧过注入防护与价格红线输出过滤（图纸里的块名 / 文字是不可信数据）。
"""
from __future__ import annotations

from typing import Any


# ════════════════ 渲染 ════════════════
def _san(s: Any, n: int = 40) -> str:
    """图纸里来的字（块名 / 图名 / 说明）→ 一行、去掉可能冒充本块结构的符号。"""
    t = " ".join(str(s or "").split())
    for a, b in (("【", "["), ("】", "]"), ("<", "‹"), (">", "›")):
        t = t.replace(a, b)
    return t[:n]


def _blocks_line(rows: list[dict[str, Any]], limit: int, *, legend: bool = True) -> str:
    parts = []
    for r in rows[:limit]:
        nm, c, nest = _san(r.get("name")), int(r.get("count") or 0), int(r.get("nested") or 0)
        if c == 0 and nest:
            s = f"{nm} 仅嵌套 {nest}"
        else:
            s = f"{nm} {c}" + (f"（含嵌套 {nest}）" if nest and nest != c else "")
        if r.get("how") == "dyn":
            s += "〔动态块〕"
        if legend and r.get("legend"):
            s += f"〔其中图例示意 {int(r['legend'])}〕"
        parts.append(s)
    return "、".join(parts)


def _pairs_line(rows: list[list[Any]], limit: int) -> str:
    return "、".join(f"{_san(k, 30)} {int(v)}" for k, v in rows[:limit])


def _attrs_lines(rows: list[dict[str, Any]], limit: int, vals: int) -> list[str]:
    out: list[str] = []
    for a in rows:
        if len(out) >= limit:
            break
        vs = a.get("values") or []
        if vs and int(vs[0][1]) < 3 and int(a.get("distinct") or len(vs)) > 5:
            continue          # 每个值只出现一两次的（轴号 / 流水号）是编号表，不是分类，列出来只是噪音
        more = int(a.get("distinct") or len(vs)) - min(len(vs), vals)
        line = f"「{_san(a.get('block'))}」的属性「{_san(a.get('tag'), 20)}」：{_pairs_line(vs, vals)}"
        if more > 0:
            line += f"（另有 {more} 种值未列出）"
        out.append(line)
    return out


def _space_lines(sm: dict[str, Any], indent: str, *, blocks: int, labels: int, attrs: int = 3) -> list[str]:
    out = []
    bl = sm.get("blocks") or []
    if bl:
        more = int(sm.get("blocks_more") or 0) + max(0, len(bl) - blocks)
        out.append(f"{indent}图块（共 {int(sm.get('inserts') or 0)} 个）：{_blocks_line(bl, blocks)}"
                   + (f"（另有 {more} 种图块未列出）" if more > 0 else ""))
    else:
        out.append(f"{indent}图块：无")
    if int(sm.get("anon_unresolved") or 0):
        out.append(f"{indent}其中 {int(sm['anon_unresolved'])} 个是认不出原名的匿名图块（名字以 *U 开头）")
    for ln in _attrs_lines(sm.get("attrs") or [], attrs, 15):
        out.append(f"{indent}按属性值：{ln}")
    lb = sm.get("labels") or []
    if lb:
        more = int(sm.get("labels_more") or 0) + max(0, len(lb) - labels)
        out.append(f"{indent}文字标注（按出现处数）：{_pairs_line(lb, labels)}"
                   + (f"（另有 {more} 种未列出）" if more > 0 else ""))
    if sm.get("legend_samples"):
        out.append(f"{indent}图例里另有（示意，未计入上面的数）：{_pairs_line(sm['legend_samples'], 20)}")
    return out


def render(s: dict[str, Any], name: str, env: dict[str, Any] | None = None) -> str:
    fmt = str(s.get("format") or "")
    rel = str(s.get("release") or "")
    head = (f"{rel} 格式的 DWG 图纸（已在本机转换后读取）" if fmt == "dwg" else
            (f"DXF 图纸（{rel}）" if rel else "DXF 图纸"))
    info = [f"文件：{_san(name, 80)}；{head}"]
    if s.get("units"):
        info.append(f"单位：{s['units']}")
    info.append(f"图层 {int(s.get('layers') or 0)} 个")
    lays = [("模型" if str(n).lower() == "model" else _san(n)) for n in (s.get("layouts") or [])]
    if lays:
        info.append("布局：" + "、".join(lays))
    lines: list[str] = [
        "【CAD 图纸读取结果】下面的数字都是程序逐个数出来的确数，不是看图估计。",
        "；".join(info) + "。",
        "口径：「图块」按块名数（动态块已还原成原始块名）；「含嵌套」= 把图块里面套着的图块也展开算进去；"
        "「文字标注」= 单独写在图上的「字母+数字」短编号（如 R1），按出现处数——一处标注不一定等于一个设备，"
        "回答时要说明是按图块还是按标注文字数的，按标注文字数的请提醒对方核对。"
        "尺寸与面积：只报图上已经标出的尺寸和闭合线条围出的面积（区域名字按区域里面的文字推断）；"
        "边界：本结果只有按程序数出的计数，没有每个标注的坐标、也没有它属于哪个房间；同一份图纸重新上传读出来也一样"
        "（别让对方重传、也别答应「换个口径再读」）；要逐点位置、按房间归类、标红点、出坐标表这类需要另算的，"
        "交给 Atlas 用「写程序算」直接读原件来算（系统没开这个功能时，才是在 CAD 里导出坐标表）。",
    ]
    sec = 0
    cn = "一二三四五六七八九十"

    def title(t: str) -> None:
        nonlocal sec
        lines.append("")
        lines.append(f"{cn[sec] if sec < len(cn) else sec + 1}、{t}")
        sec += 1
    views = s.get("views") or []
    if views:
        lays_v = sorted({_san(v.get("layout")) for v in views})
        title(f"按图分开统计（布局「{'、'.join(lays_v)}」里的 {len(views)} 个视口，一个视口 = 一张图）")
        lines.append("每张图只数这个视口显示范围内、而且图层没被这个视口冻结的模型内容；同一份模型内容常在好几张图里重复出现，"
                 "各张图分别计数，不能相加。图名取的是视口旁边的图名文字，请核对。")
        for v in views:
            t = _san(v.get("title")) or f"（没找到图名·布局「{_san(v.get('layout'))}」第 {int(v.get('index') or 0)} 个视口）"
            extra = {"3d": "（三维视角，显示范围按近似算）", "clip": "（异形裁剪视口，按外接矩形算）",
                     "twist": "（扭转视图，按扭转角换算）"}.get(str(v.get("approx") or ""), "")
            lines.append(f"{int(v.get('index') or 0)}. {t}{extra}")
            lines.extend(_space_lines(v, "   ", blocks=15, labels=40, attrs=2))
    sheets = s.get("sheets") or []
    if sheets:
        title(f"按图框分开统计（模型空间里找到 {len(sheets)} 个图框；图框与图名是按版面推断的，请核对）")
        for i, sh in enumerate(sheets, 1):
            lines.append(f"{i}. {_san(sh.get('title')) or '（这个图框里没认出图名）'}")
            lines.extend(_space_lines(sh, "   ", blocks=25, labels=40))
        out = s.get("outside") or {}
        if out.get("blocks") or out.get("labels"):
            lines.append("图框外面的内容：")
            lines.extend(_space_lines(out, "   ", blocks=15, labels=20, attrs=1))
    model = s.get("model") or {}
    title("全图合计（模型空间·不分图）")
    lines.extend(_space_lines(model, "", blocks=40, labels=50, attrs=8))
    near = s.get("near") or []
    if near:
        lines.append("编号旁边最近的图块（只作参考，帮助判断编号标的是哪种图块）："
                 + "；".join(f"{_san(n.get('code'), 20)} → {_san(n.get('block'))}"
                            f"（{int(n.get('labels') or 0)} 处标注里 {int(n.get('near') or 0)} 处）" for n in near[:15]))
    paper = s.get("paper") or []
    if paper:
        title("图纸空间（布局）里直接画的内容（图框、图签、图纸说明等，不含视口里显示的模型内容）")
        for p in paper[:10]:
            lines.append(f"布局「{_san(p.get('name'))}」：")
            lines.extend(_space_lines(p, "   ", blocks=10, labels=15, attrs=2))
    mea = s.get("measure") or {}
    if (mea.get("dims") or {}).get("total") or mea.get("areas"):
        from poc_pharma.shared import cad_measure
        title("尺寸与面积（图上已有的尺寸标注 + 闭合线条围出的面积·程序算出）")
        lines.extend(cad_measure.render_lines(mea, str(s.get("units") or "")))
    legend = s.get("legend") or []
    if legend:
        title("图例对照（从图上「图例」区读出的编号与说明）")
        lines.append("；".join(f"{_san(r.get('code'), 20)} = {_san(r.get('desc'), 60)}" for r in legend[:40]))
    notes: list[str] = []
    if not views and not sheets:
        notes.append("没能把图纸分成一张张的图（没找到带图名的图框，也没有带视口的布局），上面只给了全图合计")
    if s.get("xrefs"):
        notes.append("引用的外部参照（xref）「" + "、".join(_san(x) for x in s["xrefs"][:8])
                     + "」的内容不在这个文件里，数不到")
    if int(s.get("hidden_layers") or 0):
        notes.append(f"有 {int(s['hidden_layers'])} 个图层是关闭或冻结的："
                     "全图合计与图框统计里算上了这些图层的内容，视口统计里没算")
    if s.get("truncated"):
        notes.append("图纸内容太多，只统计了前一部分，数字可能偏少")
    if s.get("convert_warn"):
        notes.append("DWG 转换时有个别对象没能转出来，相关的数可能略少")
    if int(s.get("repaired") or 0):
        notes.append(f"转换出来的数据里有 {int(s['repaired'])} 处格式小问题已自动修正，计数照常")
    if notes:
        title("说明")
        lines.extend(f"· {n}" for n in notes)
    from poc_pharma.shared.eng_reader import cap
    return cap("\n".join(lines).strip())


__all__ = ["render"]
