"""电路板（Gerber / KiCad / Eagle / IPC-2581 / ODB++ / Altium）与固件摘要 → 给 AI 读的中文文字块（主服务侧）。

解析不在主服务里做：文件字节由 eng_reader 经内网交给识别隔离容器 kbvision 的 `/v1/eng/summarize`（一次性子进程），
这里只把外壳里的 summary 渲染成文字。总长上限、失败话术、截断提示由 eng_reader 统一管。
数字全是程序数 / 算出来的；推断的部分（按文件名认的层用途、按位号前缀猜的元件类别）文字里如实写明口径。
文件里来的字（位号 / 值 / 封装 / 文件名）是不可信数据：一律压成一行、去掉能冒充本块结构的符号。
"""
from __future__ import annotations

from typing import Any

_PREFIX_HINT = {
    "R": "电阻", "C": "电容", "L": "电感", "D": "二极管", "LED": "发光二极管", "Q": "三极管 / 场效应管", "U": "芯片",
    "IC": "芯片", "J": "连接器", "P": "连接器 / 插针", "CN": "连接器", "CON": "连接器", "SW": "开关 / 按键", "S": "开关 / 按键",
    "Y": "晶振", "X": "晶振 / 连接器", "XTAL": "晶振", "F": "保险丝", "FB": "磁珠", "T": "变压器", "K": "继电器",
    "RL": "继电器", "BT": "电池", "BAT": "电池", "TP": "测试点", "H": "安装孔", "MH": "安装孔", "LS": "喇叭", "BZ": "蜂鸣器",
    "SP": "喇叭", "RN": "排阻", "RP": "排阻 / 电位器", "RA": "排阻", "VR": "可调电阻", "RV": "可调电阻 / 压敏电阻",
    "FID": "基准点", "JP": "跳线", "SJ": "焊盘跳线", "M": "电机 / 模块", "MK": "麦克风", "MIC": "麦克风", "DS": "显示 / 指示灯",
    "ANT": "天线", "E": "天线", "VD": "二极管", "VT": "三极管", "Z": "稳压管",
}
_FMT = {
    "kicad_pcb": "KiCad 电路板（.kicad_pcb）", "kicad_sch": "KiCad 原理图（.kicad_sch）",
    "kicad_sch_legacy": "KiCad 老版原理图（.sch）", "eagle_brd": "Eagle 电路板（.brd）", "eagle_sch": "Eagle 原理图（.sch）",
    "ipc2581": "IPC-2581 电路板制造资料", "odb": "ODB++ 电路板制造资料", "altium_pcb": "Altium 电路板（.PcbDoc）",
    "altium_sch": "Altium 原理图（.SchDoc）",
}
_ROLE = {"copper": "铜层", "mask": "阻焊", "silk": "丝印", "paste": "钢网（锡膏）", "outline": "板框（外形）", "drill": "钻孔",
         "drill_map": "钻孔图", "mechanical": "机械层", "assembly": "装配图", "fab": "制造说明图", "keepout": "禁止布线层",
         "glue": "点胶层", "component": "元件层", "pads": "焊盘层", "other": "其他层", "rout": "铣外形 / 铣槽", "": "用途没认出"}
_SIDE = {"top": "顶层", "bottom": "底层", "inner": "内层", "": ""}
_HOLE_KIND = {"pth": "金属化", "npth": "非金属化", "via": "过孔", "": ""}
_SRC = {"x2": "文件自带的层用途标记", "job": "制板作业文件（.gbrjob）", "name": "按文件名推断", "name_mech1": "按文件名推断",
        "content": "按文件内容", "": "按文件名推断"}


def _san(s: Any, n: int = 50) -> str:
    t = " ".join(str(s if s is not None else "").split())
    for a, b in (("【", "["), ("】", "]"), ("<", "‹"), (">", "›")):
        t = t.replace(a, b)
    return t[:n]


def _mm(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "?"
    s = f"{f:.3f}".rstrip("0").rstrip(".")
    return s or "0"


def _holes_line(groups: list[list[Any]], limit: int = 30) -> str:
    parts = []
    for g in groups[:limit]:
        d, n = g[0], int(g[1])
        kind = _HOLE_KIND.get(str(g[2]) if len(g) > 2 else "", "")
        parts.append(f"{_mm(d)} 毫米 {n} 个" + (f"（{kind}）" if kind else ""))
    return "、".join(parts)


def _title(lines: list[str], counter: list[int], t: str) -> None:
    cn = "一二三四五六七八九十"
    i = counter[0]
    lines.append("")
    lines.append(f"{cn[i] if i < len(cn) else i + 1}、{t}")
    counter[0] += 1


# 边界句（读取结果写明有什么、没什么——同事曾答应「重新上传并注明要坐标，我按该口径再读」，读取程序根本没有坐标模式）
_RE_UPLOAD = "同一份文件重新上传读出来也一样（别让对方重传、也别答应「换个口径再读」）"
_BOARD_EDGE = ("边界：本结果只有按程序数出的统计（元件、层、外形、网络、孔），没有每个元件的坐标、也没有它在板上的具体位置；"
               f"{_RE_UPLOAD}；要逐个元件的位置得在设计软件里导出坐标文件（贴片坐标 / Pick and Place）。")
_SCH_EDGE = ("边界：本结果只有按程序数出的统计（元件、网络），没有每个符号在图上的位置；"
             f"{_RE_UPLOAD}；要逐个位置得在设计软件里查看或导出。")
_GERBER_EDGE = ("边界：本结果只有按程序数出的统计（层、外形、孔按孔径分组），没有每个孔 / 焊盘的坐标；"
                f"{_RE_UPLOAD}；要逐个坐标得在 CAM 软件里导出（钻孔表 / 坐标文件）。")


# ════════════════ 电路设计 / 制造资料（KiCad / Eagle / IPC-2581 / ODB++ / Altium）════════════════
def render_board(s: dict[str, Any], name: str, env: dict[str, Any] | None = None) -> str:
    fmt = str(s.get("format") or "")
    doc = str(s.get("doc") or "board")
    sch = doc == "schematic"
    head = "【原理图读取结果】" if sch else "【电路板读取结果】"
    lines = [head + "下面的数字都是程序从文件里逐项数出来的确数；标「约」的是估算，后面写了口径。"]
    info = [f"文件：{_san(name, 80)}；{_FMT.get(fmt, '电路设计文件')}"]
    if s.get("tool"):
        info.append(f"来自 {_san(s['tool'], 40)}")
    if s.get("saved_by"):
        info.append(f"保存软件 {_san(s['saved_by'], 40)}")
    if s.get("title"):
        info.append(f"标题「{_san(s['title'], 60)}」")
    lines.append("；".join(info) + "。")
    lines.append(_SCH_EDGE if sch else _BOARD_EDGE)
    sec = [0]
    b = s.get("board") or {}
    if not sch:
        _title(lines, sec, "板子")
        if b.get("w") and b.get("h"):
            src = {"edge_cuts": "外形层 Edge.Cuts 上的线条", "dimension": "外形层（Dimension）上的线条",
                   "profile": "文件里的板框轮廓", "board_shape": "文件里的板子形状"}.get(str(b.get("source")), "外形线条")
            lines.append(f"板子外形：{'约 ' if b.get('approx') else ''}{_mm(b['w'])} × {_mm(b['h'])} 毫米（按{src}的外接范围算"
                         + ("；外形里有曲线，按取点近似" if b.get("approx") else "") + "）")
        elif s.get("unit_missing"):
            lines.append("板子外形：文件没写单位，量不出尺寸")
        else:
            lines.append("板子外形：文件里没找到板框，量不出尺寸")
        if s.get("copper"):
            nm = "、".join(_san(x, 20) for x in (s.get("copper_names") or [])[:20])
            lines.append(f"铜层：{int(s['copper'])} 层" + (f"（{nm}）" if nm else ""))
        if s.get("thickness"):
            lines.append(f"板厚：{_mm(s['thickness'])} 毫米")
    p = s.get("parts") or {}
    _title(lines, sec, "元件")
    total = int(p.get("total") or 0)
    ln = f"元件：共 {total} 个"
    if not sch and (p.get("top") or p.get("bottom")):
        ln += f"（顶面 {int(p.get('top') or 0)}、底面 {int(p.get('bottom') or 0)}）"
    extra = []
    if sch and int(p.get("power") or 0):
        extra.append(f"另有电源 / 接地等符号 {int(p['power'])} 个不算元件")
    if int(p.get("no_bom") or 0):
        extra.append(f"其中 {int(p['no_bom'])} 个标了不进物料清单（安装孔 / 标识 / 基准点这类）")
    if int(p.get("dnp") or 0):
        extra.append(f"其中 {int(p['dnp'])} 个标了不贴（DNP）")
    if int(p.get("no_ref") or 0):
        extra.append(f"另有 {int(p['no_ref'])} 个没有位号或位号没编（如 R?）的没算进来")
    lines.append(ln + ("；" + "；".join(extra) if extra else "") + "。")
    if s.get("whole_design"):
        lines.append("（这是层次原理图的根图，按文件里记的整套设计实例统计——子图里的元件也算在内）")
    pre = s.get("prefix") or []
    if pre:
        bits = []
        for k, v in pre[:30]:
            hint = _PREFIX_HINT.get(str(k).upper(), "")
            bits.append(f"{_san(k, 12)} {int(v)}" + (f"（一般是{hint}）" if hint else ""))
        more = int(s.get("prefix_more") or 0)
        lines.append("按位号前缀：" + "、".join(bits) + (f"（另有 {more} 种前缀未列出）" if more else ""))
        lines.append("位号前缀代表的元件类别是行业惯例，不是文件里写的，个别设计可能不同。")
    bom = s.get("bom") or []
    if bom:
        basis = ("按「库元件名 + 封装」汇总（这种电路板文件里不存阻值、容值；要准确的物料清单请发原理图，或在设计软件里导出 BOM）"
                 if s.get("bom_basis") == "libref_pattern" else "按「值 / 料号 + 封装」汇总")
        lines.append(f"物料清单（{basis}，共 {int(s.get('bom_kinds') or len(bom))} 种，按数量从多到少）：")
        for i, r in enumerate(bom, 1):
            val = _san(r.get("value"), 50) or "（没写值）"
            fp = _san(r.get("footprint"), 50)
            refs = _san(r.get("refs"), 300)
            more = int(r.get("refs_more") or 0)
            lines.append(f"{i}. {val} × {int(r.get('qty') or 0)}" + (f" · 封装 {fp}" if fp else "")
                         + (f" · 位号 {refs}" + (f" 等（另有 {more} 个）" if more else "") if refs else ""))
        if int(s.get("bom_more") or 0):
            lines.append(f"（另有 {int(s['bom_more'])} 种没列出）")
    if not sch:
        conn = []
        if s.get("nets") is not None:
            un = int(s.get("nets_unconnected") or 0)
            conn.append(f"网络 {int(s['nets'])} 个" + (f"（另有 {un} 个没连线的引脚各自单独算一个网络，没算进来）" if un else ""))
        if s.get("via_total"):
            conn.append(f"过孔 {int(s['via_total'])} 个（按孔径：" + _holes_line([[d, n, ""] for d, n in s.get("vias") or []])
                        + "）")
        if s.get("hole_total"):
            conn.append(f"钻孔 {int(s['hole_total'])} 个（按孔径：{_holes_line(s.get('holes') or [])}）")
        if int(s.get("slots") or 0):
            conn.append(f"椭圆孔 / 槽孔 {int(s['slots'])} 个")
        if conn:
            _title(lines, sec, "连接与钻孔")
            lines.extend(conn)
    else:
        if s.get("nets") is not None:
            lines.append(f"网络：{int(s['nets'])} 个")
        elif s.get("net_labels") is not None:
            lines.append(f"带名字的网络：{int(s['net_labels'])} 个（按网络标签和电源符号的名字数，没按连线推算，没名字的网络不在内）")
        if s.get("pages"):
            lines.append(f"图纸页数：{int(s['pages'])} 页")
    notes: list[str] = []
    sheets = s.get("sheets") or []
    if sheets and not s.get("whole_design"):
        nm = "、".join(_san(x.get("file") or x.get("name"), 40) for x in sheets[:10])
        notes.append(f"这个原理图引用了 {len(sheets)} 张子图（{nm}）——子图里的元件在那些文件里，没算进上面的数")
    if s.get("has_modules"):
        notes.append("这个原理图用了设计模块（module），模块里的元件没展开统计")
    if fmt == "odb" and s.get("no_components"):
        notes.append("这份资料包里没有元件数据（多半是由 Gerber 转出来的），只能给层、外形和钻孔")
    if fmt == "odb" and len(s.get("steps") or []) > 1:
        notes.append(f"资料包里有 {len(s['steps'])} 个步骤（{'、'.join(_san(x, 20) for x in s['steps'][:6])}），"
                     f"上面统计的是「{_san(s.get('step'), 20)}」")
    if fmt == "altium_pcb":
        notes.append("这种电路板文件里的过孔与焊盘钻孔存在二进制对象里，没有读取；要钻孔统计请导出 Gerber + 钻孔文件")
    if fmt == "kicad_sch_legacy":
        notes.append("这是 KiCad 5 以前的老格式原理图，元件按 $Comp 元件块统计")
    if notes:
        _title(lines, sec, "说明")
        lines.extend(f"· {n}" for n in notes)
    from poc_pharma.shared.eng_reader import cap
    return cap("\n".join(lines).strip())


# ════════════════ Gerber / 钻孔 ════════════════
def render_gerber(s: dict[str, Any], name: str, env: dict[str, Any] | None = None) -> str:
    lines = ["【电路板 Gerber / 钻孔读取结果】下面的数字都是程序从文件里逐条数 / 算出来的；每一层的用途写明了是"
             "「文件自带的层用途标记」还是「按文件名推断」。"]
    files = s.get("files") or []
    n_g = sum(1 for f in files if f.get("kind") == "gerber")
    n_d = sum(1 for f in files if f.get("kind") == "drill")
    bundle = s.get("format") == "gerber_bundle"
    info = f"文件：{_san(name, 80)}"
    if bundle:
        info += f"（压缩包里认出 Gerber {n_g} 个、钻孔 {n_d} 个"
        if int(s.get("skipped_files") or 0):
            info += f"；另有 {int(s['skipped_files'])} 个文件不是 Gerber / 钻孔，没读"
        info += "）"
    if s.get("software"):
        info += f"；生成软件 {_san(s['software'], 50)}"
    lines.append(info + "。单位已统一换算成毫米。")
    lines.append(_GERBER_EDGE)
    sec = [0]
    _title(lines, sec, "板子")
    b = s.get("board") or {}
    if b.get("w"):
        src = _SRC.get(str(b.get("source")), "按文件名推断")
        lines.append(f"板子外形：{_mm(b['w'])} × {_mm(b['h'])} 毫米（板框层「{_san(b.get('note'), 60)}」上全部线条的外接范围，"
                     f"按线条中心线算；这一层是{src}认出的）")
        if s.get("boards"):
            lines.append("压缩包里有几个板框文件，大小不一样（可能是几块板或拼板）：" + "、".join(
                f"{_san(x.get('note'), 40)} {_mm(x['w'])}×{_mm(x['h'])}" for x in s["boards"][:6]))
    else:
        bs = s.get("board_suspect") or {}
        if bs.get("w"):
            lines.append(f"板子外形：没法确定——按文件名像板框的那一层「{_san(bs.get('note'), 60)}」范围是 "
                         f"{_mm(bs['w'])} × {_mm(bs['h'])} 毫米，比铜层图形大很多，这一层上多半还画了图框或尺寸标注，不能当板子尺寸")
        elif s.get("board_unit_missing"):
            lines.append("板子外形：板框文件没写单位，量不出尺寸")
        else:
            lines.append("板子外形：没找到板框层")
        ce = s.get("copper_extent") or {}
        if ce.get("w"):
            lines.append(f"铜层图形的范围约 {_mm(ce['w'])} × {_mm(ce['h'])} 毫米（只作参考，不是板子外形尺寸：铜层上有时还画了"
                         "工艺边、测试条或说明，可能比板子大；要板子尺寸请把板框层一起发）")
    if s.get("job_size"):
        js = s["job_size"]
        lines.append(f"制板作业文件里写的板子尺寸：{_mm(js[0])} × {_mm(js[1])} 毫米")
    if s.get("copper"):
        lines.append(f"铜层：{int(s['copper'])} 层（{_SRC.get(str(s.get('copper_source')), '按文件名推断')}）")
    elif files:
        lines.append("铜层：没认出铜层文件")
    if s.get("thickness"):
        lines.append(f"板厚：{_mm(s['thickness'])} 毫米（制板作业文件里写的）")
    if files:
        _title(lines, sec, "各层文件")
        for f in files:
            role = str(f.get("role") or "")
            label = (_SIDE.get(str(f.get("side") or ""), "") + _ROLE.get(role, "其他层")).strip()
            if role == "copper" and f.get("side") == "inner" and f.get("layer"):
                label = f"内层铜（第 {int(f['layer'])} 层）"
            src = "" if role in ("drill", "rout") else ("·文件自带" if f.get("source") == "x2" else
                                                        ("·按文件名推断" if role else ""))
            extra = ""
            if f.get("holes") is not None and role == "drill":
                extra = f"·{int(f['holes'])} 个孔"
            if f.get("duplicate"):
                extra += "·和另一个钻孔文件内容一样，没重复计数"
            lines.append(f"{label}{src}：{_san(f.get('name'), 80)}{extra}")
        if int(s.get("files_more") or 0):
            lines.append(f"（另有 {int(s['files_more'])} 个文件没列出）")
    d = s.get("drill") or {}
    if d:
        _title(lines, sec, "钻孔")
        lines.append(f"钻孔共 {int(d.get('holes') or 0)} 个（{int(d.get('files') or 0)} 个钻孔文件合计）"
                     + (f"，另有铣槽 / 槽孔 {int(d['slots'])} 个" if int(d.get("slots") or 0) else ""))
        if d.get("groups"):
            lines.append("按孔径：" + _holes_line(d["groups"]) + (f"（另有 {int(d['groups_more'])} 种孔径未列出）"
                                                                if int(d.get("groups_more") or 0) else ""))
        if d.get("slot_groups"):
            lines.append("槽孔按刀具直径：" + _holes_line(d["slot_groups"]))
        if d.get("units_guessed"):
            lines.append("钻孔文件没写单位，按孔径的大小推断是英寸还是毫米——请核对")
        if int(d.get("unknown_size_tools") or 0):
            lines.append(f"有 {int(d['unknown_size_tools'])} 把刀具文件里没写直径，那些孔的孔径记作 0")
    notes = []
    if int(s.get("unknown_gerbers") or 0):
        notes.append(f"有 {int(s['unknown_gerbers'])} 个 Gerber 文件认不出是哪一层（文件里没带层用途标记，文件名也不是常见写法）")
    if int(s.get("unreadable_gerbers") or 0):
        notes.append(f"有 {int(s['unreadable_gerbers'])} 个文件像 Gerber 但量不了（光圈库或不带光圈定义的老式格式）")
    if int(s.get("drill_duplicates") or 0):
        notes.append("压缩包里同一份钻孔数据有两种格式，只算了一次")
    for code, text in (("step_repeat", "有的文件用了「重复排版」（拼板），尺寸按排版后的整体范围算"),
                       ("scaled", "有的文件设了缩放比例，尺寸已按比例换算"),
                       ("quadrant_assumed", "有的文件没写圆弧模式，按多象限圆弧算"),
                       ("incremental", "有的文件用增量坐标，已按增量换算"),
                       ("unit_missing", "有的文件没写单位，按毫米算——这些层的尺寸请核对")):
        if code in (s.get("notes") or []):
            notes.append(text)
    for code, text in (("nested_archive", "压缩包里还套着压缩包，里面的文件没读"),
                       ("too_many_files", "压缩包里文件太多，只读了前一部分"),
                       ("member_unreadable", "压缩包里有个别文件解不开，没读")):
        if code in (s.get("archive_notes") or []):
            notes.append(text)
    if s.get("truncated"):
        notes.append("文件内容太多，只统计了前一部分，数字可能偏少")
    if not bundle and s.get("format") == "gerber":
        notes.append("这是单独一个 Gerber 文件，看不出板子一共几层——要整块板的信息请把整套 Gerber 和钻孔文件打成 zip 一起发")
    if notes:
        _title(lines, sec, "说明")
        lines.extend(f"· {n}" for n in notes)
    from poc_pharma.shared.eng_reader import cap
    return cap("\n".join(lines).strip())


# ════════════════ 固件 ════════════════
def render_firmware(s: dict[str, Any], name: str, env: dict[str, Any] | None = None) -> str:
    fmt = {"ihex": "Intel HEX", "srec": "Motorola S 记录（S19 / SREC）"}.get(str(s.get("format")), "固件")
    lines = [f"【固件文件读取结果】这是单片机 / 芯片的固件（{fmt} 格式的机器码），没有可读的文字内容；"
             "下面是程序从文件里统计出来的大小和地址范围。",
             f"文件：{_san(name, 80)}；有效数据共 {int(s.get('bytes') or 0)} 字节（约 {_mm(round(int(s.get('bytes') or 0) / 1024, 2))} KB）。"]
    rs = s.get("ranges") or []
    if rs:
        lines.append(f"地址范围（{len(rs)} 段" + (f"，只列前 {len(rs)} 段" if int(s.get("ranges_more") or 0) else "") + "）："
                     + "、".join(f"0x{int(a):08X}–0x{int(b):08X}" for a, b in rs[:20])
                     + (f"（另有 {int(s['ranges_more'])} 段）" if int(s.get("ranges_more") or 0) else ""))
    if s.get("start") is not None:
        lines.append(f"程序入口地址：0x{int(s['start']):08X}")
    if s.get("header_text"):
        lines.append(f"文件头里的标识文字：{_san(s['header_text'], 60)}")
    if int(s.get("bad_checksum") or 0):
        lines.append(f"注意：有 {int(s['bad_checksum'])} 条记录校验和不对，文件可能已损坏")
    if int(s.get("bad_lines") or 0):
        lines.append(f"注意：有 {int(s['bad_lines'])} 行格式不对，已跳过")
    from poc_pharma.shared.eng_reader import cap
    return cap("\n".join(lines).strip())


__all__ = ["render_board", "render_firmware", "render_gerber"]
