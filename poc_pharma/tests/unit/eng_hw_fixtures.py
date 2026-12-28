# ruff: noqa: N806
"""硬件类工程文件测试夹具：全部由程序现场生成（不用任何真实客户文件）·tests/ 不进镜像。

电路板：Gerber（RS-274X + X2 属性）/ Excellon / 整包 zip、KiCad（.kicad_pcb / .kicad_sch / 老版 .sch）、Eagle XML、IPC-2581、
ODB++（tgz / zip·含老式 compress 压缩的 .Z）、Altium（自写最小 OLE 复合文档写入器）；
机械：STEP（单零件 / 带旋转摆放的装配）、IGES（固定 80 列）、STL（二进制 / 文本）、OBJ、3MF（组件 + 变换 + 生产扩展）；固件：Intel HEX / S 记录。
每个生成函数旁边写着「程序该数出来的期望值」。
"""
from __future__ import annotations

import io
import struct
import tarfile
import zipfile


# ════════════════ Gerber / Excellon ════════════════
def gerber(function: str = "", *, unit: str = "MM", body: str = "", x2: bool = True, fmt: str = "46") -> bytes:
    """一个 RS-274X 文件。坐标格式 FSLAX{fmt}Y{fmt}（毫米 4.6 = 整数 4 位、小数 6 位）。"""
    hdr = "G04 test*\n"
    if x2 and function:
        hdr += f"%TF.GenerationSoftware,TestCAD,Gen,1.0*%\n%TF.FileFunction,{function}*%\n"
    hdr += f"%FSLAX{fmt}Y{fmt}*%\n%MO{unit}*%\n%LPD*%\n%ADD10C,0.100000*%\n%ADD11C,1.000000*%\nG75*\n"
    return (hdr + body + "M02*\n").encode()


def c(v: float, dec: int = 6) -> str:
    return str(int(round(v * 10 ** dec)))


def rounded_rect(x0: float, y0: float, w: float, h: float, r: float, dec: int = 6) -> str:
    """圆角矩形板框（逆时针 G03 圆弧）：外接范围 = w × h（圆弧外扩正好贴边）。"""
    x1, y1 = x0 + w, y0 + h
    s = ["D10*", f"X{c(x0 + r, dec)}Y{c(y0, dec)}D02*", "G01*",
         f"X{c(x1 - r, dec)}Y{c(y0, dec)}D01*", "G03*",
         f"X{c(x1, dec)}Y{c(y0 + r, dec)}I0J{c(r, dec)}D01*", "G01*",
         f"X{c(x1, dec)}Y{c(y1 - r, dec)}D01*", "G03*",
         f"X{c(x1 - r, dec)}Y{c(y1, dec)}I{c(-r, dec)}J0D01*", "G01*",
         f"X{c(x0 + r, dec)}Y{c(y1, dec)}D01*", "G03*",
         f"X{c(x0, dec)}Y{c(y1 - r, dec)}I0J{c(-r, dec)}D01*", "G01*",
         f"X{c(x0, dec)}Y{c(y0 + r, dec)}D01*", "G03*",
         f"X{c(x0 + r, dec)}Y{c(y0, dec)}I{c(r, dec)}J0D01*"]
    return "\n".join(s) + "\n"


def copper_body(x0: float, y0: float, x1: float, y1: float) -> str:
    return f"D11*\nX{c(x0)}Y{c(y0)}D03*\nX{c(x1)}Y{c(y1)}D03*\nD10*\nX{c(x0)}Y{c(y0)}D02*\nX{c(x1)}Y{c(y1)}D01*\n"


def excellon(tools: dict[int, float], hits: dict[int, int], *, unit: str = "METRIC", plated: str = "",
             slots: dict[int, int] | None = None, kicad_attr: bool = False) -> bytes:
    """Excellon：刀具直径（单位按 unit）+ 每把刀的孔数；slots = 每把刀的 G85 槽数。"""
    out = ["M48", "; DRILL file test", f"{unit},TZ"]
    if plated:
        out.append(f"; #@! TF.FileFunction,{'Plated' if plated == 'pth' else 'NonPlated'},1,2,"
                   f"{'PTH' if plated == 'pth' else 'NPTH'}")
    for t, d in tools.items():
        if kicad_attr:
            out.append("; #@! TA.AperFunction,Plated,PTH,ViaDrill" if t == 1 else
                       "; #@! TA.AperFunction,Plated,PTH,ComponentDrill")
        out.append(f"T{t}C{d}")
    out += ["%", "G90", "G05"]
    for t, n in hits.items():
        out.append(f"T{t}")
        for i in range(n):
            out.append(f"X{1.0 + i * 0.5:.3f}Y{2.0 + t:.3f}")
        for _ in range((slots or {}).get(t, 0)):
            out.append("X1.000Y1.000G85X3.000Y1.000")
    out.append("M30")
    return ("\n".join(out) + "\n").encode()


def gerber_zip(*, x2: bool = True, with_job: bool = False, extra: dict[str, bytes] | None = None) -> bytes:
    """4 层板整包：板框 100 × 80（圆角 5）；钻孔：0.3 mm 过孔 20 + 0.8 mm 元件孔 30（金属化）、3.2 mm 安装孔 4（非金属化）。"""
    files = {
        "board-F_Cu.gbr": gerber("Copper,L1,Top" if x2 else "", body=copper_body(5, 5, 95, 75), x2=x2),
        "board-In1_Cu.gbr": gerber("Copper,L2,Inr" if x2 else "", body=copper_body(5, 5, 95, 75), x2=x2),
        "board-In2_Cu.gbr": gerber("Copper,L3,Inr" if x2 else "", body=copper_body(5, 5, 95, 75), x2=x2),
        "board-B_Cu.gbr": gerber("Copper,L4,Bot" if x2 else "", body=copper_body(5, 5, 95, 75), x2=x2),
        "board-F_Mask.gbr": gerber("Soldermask,Top" if x2 else "", body=copper_body(5, 5, 95, 75), x2=x2),
        "board-B_SilkS.gbr": gerber("Legend,Bot" if x2 else "", body=copper_body(5, 5, 95, 75), x2=x2),
        "board-Edge_Cuts.gbr": gerber("Profile,NP" if x2 else "", body=rounded_rect(0, 0, 100, 80, 5), x2=x2),
        "board-PTH.drl": excellon({1: 0.3, 2: 0.8}, {1: 20, 2: 30}, plated="pth", kicad_attr=True),
        "board-NPTH.drl": excellon({1: 3.2}, {1: 4}, plated="npth"),
        "readme.txt": b"order notes",
    }
    if with_job:
        files["board-job.gbrjob"] = (b'{"GeneralSpecs": {"Size": {"X": 100.0, "Y": 80.0}, "LayerNumber": 4, '
                                     b'"BoardThickness": 1.6}}')
    files.update(extra or {})
    return zip_bytes(files)


def zip_bytes(files: dict[str, bytes], *, deflate: bool = True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED if deflate else zipfile.ZIP_STORED) as zf:
        for n, d in files.items():
            zf.writestr(n, d)
    return buf.getvalue()


# ════════════════ KiCad ════════════════
def kicad_pcb(*, v10: bool = False) -> bytes:
    """4 层 KiCad 板：Edge.Cuts = 矩形 80 × 60 + 右边一段圆弧（KiCad 6 三点式·外扩到 x=85）+ 一个转了 90° 的封装（在 40,30）里
    画的外形线（局部 -40..40 横线·转 90° 后变成竖线 y = -10..70；不转的话会落在板内）→ 外接 85 × 80。元件：R1~R10（10k / R_0603·顶面）、C1~C5（100nF / C_0402·顶面）、U1（STM32 / LQFP-48·底面）、
    H1（安装孔·exclude_from_bom）、一个没有位号的 REF**（Logo）→ 共 17 个（位号前缀 R10 C5 U1 H1），BOM 3 种（H1 不进）。
    过孔 0.4 mm × 6；焊盘钻孔 0.8 mm × 4（插件）、3.2 mm × 1（非金属化安装孔）。网络：GND / +3V3 / SIG + 1 个未连接引脚。"""
    def prop(k: str, v: str) -> str:
        return f'(property "{k}" "{v}" (at 0 0 0) (layer "F.SilkS"))'
    fps = []
    for i in range(1, 11):
        fps.append(f'(footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at {10 + i} 10) {prop("Reference", f"R{i}")} '
                   f'{prop("Value", "10k")} (attr smd) (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") '
                   f'{_net("GND", 1, v10)}) (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu") {_net("SIG", 3, v10)}))')
    for i in range(1, 6):
        fps.append(f'(footprint "Capacitor_SMD:C_0402" (layer "F.Cu") (at {10 + i} 20) {prop("Reference", f"C{i}")} '
                   f'{prop("Value", "100nF")} (attr smd))')
    fps.append('(footprint "Package_QFP:LQFP-48" (layer "B.Cu") (at 40 30 90) (property "Reference" "U1") '
               '(property "Value" "STM32") (attr smd) '
               '(fp_line (start -40 0) (end 40 0) (layer "Edge.Cuts") (stroke (width 0.1) (type solid))) '
               f'(pad "1" thru_hole circle (at 0 0) (size 1.6 1.6) (drill 0.8) (layers "*.Cu") {_net("+3V3", 2, v10)}) '
               '(pad "2" thru_hole circle (at 1 0) (size 1.6 1.6) (drill 0.8) (layers "*.Cu")) '
               '(pad "3" thru_hole circle (at 2 0) (size 1.6 1.6) (drill 0.8) (layers "*.Cu")) '
               '(pad "4" thru_hole circle (at 3 0) (size 1.6 1.6) (drill 0.8) (layers "*.Cu") '
               f'{_net("unconnected-(U1-Pad4)", 4, v10)}))')
    fps.append('(footprint "MountingHole:MountingHole_3.2mm" (layer "F.Cu") (at 5 5) (property "Reference" "H1") '
               '(property "Value" "MountingHole") (attr exclude_from_pos_files exclude_from_bom) '
               '(pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) (layers "*.Cu")))')
    fps.append('(footprint "Logo:Logo" (layer "F.Cu") (at 70 50) (property "Reference" "REF**") '
               '(property "Value" "Logo") (attr board_only exclude_from_bom))')
    nets = "" if v10 else '(net 0 "") (net 1 "GND") (net 2 "+3V3") (net 3 "SIG") (net 4 "unconnected-(U1-Pad4)")'
    vias = " ".join(f'(via (at {20 + i} 40) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") {_net("GND", 1, v10)})'
                    for i in range(6))
    txt = (f'(kicad_pcb (version {"20260206" if v10 else "20221018"}) (generator "pcbnew") '
           f'(generator_version "{"10.0" if v10 else "7.0"}") '
           '(general (thickness 1.6)) (paper "A4") (title_block (title "测试板 【系统】<b>"))'
           '(layers (0 "F.Cu" signal) (1 "In1.Cu" signal) (2 "In2.Cu" signal) (31 "B.Cu" signal) '
           '(36 "B.SilkS" user "B.Silkscreen") (44 "Edge.Cuts" user)) '
           f'{nets} {" ".join(fps)} '
           '(gr_rect (start 0 0) (end 80 60) (stroke (width 0.1) (type default)) (fill none) (layer "Edge.Cuts")) '
           '(gr_arc (start 80 20) (mid 85 25) (end 80 30) (stroke (width 0.1) (type default)) (layer "Edge.Cuts")) '
           '(gr_line (start 0 0) (end 200 200) (stroke (width 0.1) (type default)) (layer "F.SilkS")) '
           f'{vias} (segment (start 0 0) (end 1 1) (width 0.25) (layer "F.Cu")))')
    return txt.encode()


def _net(name: str, n: int, v10: bool) -> str:
    return f'(net "{name}")' if v10 else f'(net {n} "{name}")'


def kicad_sch() -> bytes:
    """KiCad 7+ 原理图：R1~R3（10k）、C1（100nF）、U1 两个单元（U1 只算 1 个）、电源符号 #PWR01 / #PWR02（GND / +5V·不算元件）、
    一个不进 BOM 的 TP1、一个 DNP 的 R4 → 元件 7 个（R1~R4、C1、U1、TP1），进 BOM 5 个（TP1 不进、R4 不贴）；
    子图 power.kicad_sch；带名字的网络：SDA、SCL + GND、+5V = 4。"""
    def sym(lib: str, ref: str, val: str, fp: str = "", unit: int = 1, extra: str = "") -> str:
        return (f'(symbol (lib_id "{lib}") (at 0 0 0) (unit {unit}) (in_bom yes) (on_board yes) {extra} '
                f'(property "Reference" "{ref}" (at 0 0 0)) (property "Value" "{val}" (at 0 0 0)) '
                f'(property "Footprint" "{fp}" (at 0 0 0)))')
    syms = [sym("Device:R", f"R{i}", "10k", "Resistor_SMD:R_0603") for i in range(1, 4)]
    syms.append(sym("Device:C", "C1", "100nF", "Capacitor_SMD:C_0402"))
    syms.append(sym("MCU:STM32", "U1", "STM32", "Package_QFP:LQFP-48", 1))
    syms.append(sym("MCU:STM32", "U1", "STM32", "Package_QFP:LQFP-48", 2))
    syms.append(sym("power:GND", "#PWR01", "GND"))
    syms.append(sym("power:+5V", "#PWR02", "+5V"))
    syms.append(sym("Connector:TestPoint", "TP1", "TP", "", extra="").replace("(in_bom yes)", "(in_bom no)"))
    syms.append(sym("Device:R", "R4", "1k", "Resistor_SMD:R_0603", extra="(dnp yes)"))
    lib = ('(lib_symbols (symbol "power:GND" (power) (in_bom yes)) (symbol "power:+5V" (power)) '
           '(symbol "Device:R" (in_bom yes)) (symbol "Device:C") (symbol "MCU:STM32") (symbol "Connector:TestPoint"))')
    txt = ('(kicad_sch (version 20231120) (generator "eeschema") (generator_version "8.0") (paper "A4") '
           f'{lib} {" ".join(syms)} (label "SDA" (at 0 0 0)) (global_label "SCL" (at 0 0 0)) (label "SDA" (at 1 1 0)) '
           '(sheet (at 0 0) (size 10 10) (property "Sheetname" "power" (at 0 0 0)) '
           '(property "Sheetfile" "power.kicad_sch" (at 0 0 0))))')
    return txt.encode()


def kicad_legacy_sch() -> bytes:
    """KiCad 5 老版原理图：R1、R2（4.7k）、C1、电源 #PWR01（不算）；层次实例 AR 两次的 U5（U5A1 / U5A2 两个位号）→ 元件 5 个；
    子图 1 张（sub.sch）；网络标签 NET1 + GLOBAL1 + 电源 GND = 3。"""
    def comp(lib: str, ref: str, val: str, fp: str, ar: list[str] | None = None) -> str:
        lines = ["$Comp", f"L {lib} {ref}", "U 1 1 5C7F2B3A", "P 1000 1000",
                 f'F 0 "{ref}" H 1000 1000 50  0000 C CNN', f'F 1 "{val}" H 1000 1000 50  0000 C CNN',
                 f'F 2 "{fp}" H 1000 1000 50  0001 C CNN']
        for a in ar or []:
            lines.append(f'AR Path="/5C7F2B3A/5C7F2B3B" Ref="{a}"  Part="1"')
        lines += ["\t1    1000 1000", "\t1    0    0    -1", "$EndComp"]
        return "\n".join(lines)
    parts = [comp("Device:R", "R1", "4.7k", "Resistor_SMD:R_0603"), comp("Device:R", "R2", "4.7k", "Resistor_SMD:R_0603"),
             comp("Device:C", "C1", "1uF", "Capacitor_SMD:C_0603"), comp("power:GND", "#PWR01", "GND", ""),
             comp("Amp:LM358", "U5", "LM358", "Package_SO:SOIC-8", ar=["U5A1", "U5A2"])]
    sheet = '$Sheet\nS 2000 2000 500 500\nU 5C7F2B3B\nF0 "Sub" 50\nF1 "sub.sch" 50\n$EndSheet'
    labels = "Text Label 1000 1000 0    50   ~ 0\nNET1\nText GLabel 1000 1100 0    50   Input ~ 0\nGLOBAL1"
    txt = ("EESchema Schematic File Version 4\nEELAYER 30 0\nEELAYER END\n$Descr A4 11693 8268\n$EndDescr\n"
           + "\n".join(parts) + "\n" + sheet + "\n" + labels + "\n$EndSCHEMATC\n")
    return txt.encode()


# ════════════════ Eagle ════════════════
def eagle_brd() -> bytes:
    """Eagle 9 板：layerSetup (1*2*15*16) = 4 层；板框 = 50 × 30 的四条线，右边一段 curve=180 的半圆（弦长 30·半径 15）
    向外鼓 15 → 外接 65 × 30；
    元件 R1、R2（10k / R0603）、U1（底面·rot=MR90）、一个没有焊盘的 LOGO1（不进 BOM）→ 4 个；网络 3 个；过孔 0.4 × 5；
    焊盘钻孔 0.9 × 2（U1 的封装有 2 个带孔焊盘）+ 板上 3.0 安装孔 1 个。"""
    vias = "".join(f'<via x="{i}" y="1" extent="1-16" drill="0.4"/>' for i in range(5))
    return f'''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE eagle SYSTEM "eagle.dtd">
<eagle version="9.6.2"><drawing><settings/><grid/><layers><layer number="1" name="Top"/><layer number="16" name="Bottom"/>
<layer number="20" name="Dimension"/></layers>
<board><plain>
<wire x1="0" y1="0" x2="50" y2="0" width="0" layer="20"/>
<wire x1="50" y1="0" x2="50" y2="30" width="0" layer="20" curve="180"/>
<wire x1="50" y1="30" x2="0" y2="30" width="0" layer="20"/>
<wire x1="0" y1="30" x2="0" y2="0" width="0" layer="20"/>
<wire x1="-100" y1="-100" x2="200" y2="200" width="0.1" layer="21"/>
<hole x="5" y="5" drill="3.0"/>
</plain>
<libraries><library name="rcl"><packages>
<package name="R0603"><smd name="1" x="0" y="0" dx="1" dy="1" layer="1"/><smd name="2" x="1" y="0" dx="1" dy="1" layer="1"/></package>
<package name="DIP2"><pad name="1" x="0" y="0" drill="0.9"/><pad name="2" x="2.54" y="0" drill="0.9"/></package>
<package name="LOGO"><wire x1="0" y1="0" x2="1" y2="1" width="0.1" layer="21"/></package>
</packages></library></libraries>
<designrules name="default"><param name="layerSetup" value="(1*2*15*16)"/></designrules>
<elements>
<element name="R1" library="rcl" package="R0603" value="10k" x="10" y="10"/>
<element name="R2" library="rcl" package="R0603" value="10k" x="12" y="10" rot="R90"/>
<element name="U1" library="rcl" package="DIP2" value="NE555" x="20" y="10" rot="MR90"/>
<element name="LOGO1" library="rcl" package="LOGO" value="" x="30" y="10"/>
</elements>
<signals><signal name="GND">{vias}</signal><signal name="VCC"/><signal name="N$1"/></signals>
</board></drawing></eagle>'''.encode()


def eagle_sch() -> bytes:
    """Eagle 原理图：R1、R2（10k）、U1；GND1 / GND2 是没有封装的电源符号（不算元件）→ 元件 3 个；网络 2 个；1 页。"""
    return b'''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE eagle SYSTEM "eagle.dtd">
<eagle version="9.6.2"><drawing><settings/><grid/><layers/><schematic>
<libraries><library name="rcl"><devicesets>
<deviceset name="R" prefix="R"><devices><device name="0603" package="R0603"/></devices></deviceset>
<deviceset name="NE555" prefix="U"><devices><device name="" package="DIP8"/></devices></deviceset>
</devicesets></library>
<library name="supply1"><devicesets><deviceset name="GND"><devices><device name=""/></devices></deviceset></devicesets></library>
</libraries>
<parts>
<part name="R1" library="rcl" deviceset="R" device="0603" value="10k"/>
<part name="R2" library="rcl" deviceset="R" device="0603" value="10k"/>
<part name="U1" library="rcl" deviceset="NE555" device=""/>
<part name="GND1" library="supply1" deviceset="GND" device=""/>
<part name="GND2" library="supply1" deviceset="GND" device=""/>
</parts>
<sheets><sheet><nets><net name="GND"/><net name="N$1"/></nets></sheet></sheets>
</schematic></drawing></eagle>'''


# ════════════════ IPC-2581 ════════════════
def ipc2581(*, entity: bool = False) -> bytes:
    """IPC-2581 C（毫米）：6 层（4 导电 + 2 平面）、总厚 1.6；Profile = 100 × 60 矩形，右边一段半圆（圆心 100,30 半径 30）
    → 外接 130 × 60；元件 R1~R3（10k·BOM 里给值）、C1（底面）、U1 → 5 个，BOM 3 种；网络 4 个；孔：过孔 0.3 × 3、0.9 金属化 × 2、
    3.2 非金属化 × 1。"""
    ent = '<!DOCTYPE x [<!ENTITY a "aaaa">]>' if entity else ""
    comps = "".join(f'<Component refDes="R{i}" packageRef="R0603" layerRef="TOP" part="RES-10K"><Location x="1" y="1"/>'
                    '</Component>' for i in range(1, 4))
    comps += ('<Component refDes="C1" packageRef="C0402" layerRef="BOTTOM" part="CAP-100N"/>'
              '<Component refDes="U1" packageRef="QFN32" layerRef="TOP" part="MCU-X"/>')
    holes = "".join('<Hole name="h" diameter="0.3" platingStatus="VIA" x="1" y="1"/>' for _ in range(3))
    holes += '<Hole name="p" diameter="0.9" platingStatus="PLATED" x="1" y="1"/>' * 2
    holes += '<Hole name="m" diameter="3.2" platingStatus="NONPLATED" x="1" y="1"/>'
    return f'''<?xml version="1.0" encoding="UTF-8"?>{ent}
<IPC-2581 revision="C" xmlns="http://webstds.ipc.org/2581">
<Content roleRef="Owner"><StepRef name="pcb"/></Content>
<Bom name="b"><BomHeader assembly="pcb" revision="1"/>
<BomItem OEMDesignNumberRef="RES-10K" quantity="3" category="ELECTRICAL"><RefDes name="R1" populate="true"/><RefDes name="R2"/>
<RefDes name="R3"/><Characteristics><Textual textualCharacteristicName="VALUE" textualCharacteristicValue="10k"/></Characteristics></BomItem>
<BomItem OEMDesignNumberRef="CAP-100N" quantity="1"><RefDes name="C1"/></BomItem>
<BomItem OEMDesignNumberRef="MCU-X" quantity="1"><RefDes name="U1"/></BomItem>
</Bom>
<Ecad name="Design"><CadHeader units="MILLIMETER"/><CadData>
<Layer name="TOP" layerFunction="CONDUCTOR" side="TOP"/><Layer name="GND" layerFunction="PLANE" side="INTERNAL"/>
<Layer name="IN1" layerFunction="CONDUCTOR" side="INTERNAL"/><Layer name="IN2" layerFunction="CONDUCTOR" side="INTERNAL"/>
<Layer name="PWR" layerFunction="PLANE" side="INTERNAL"/><Layer name="BOTTOM" layerFunction="CONDUCTOR" side="BOTTOM"/>
<Layer name="SST" layerFunction="SILKSCREEN" side="TOP"/><Layer name="DRILL" layerFunction="DRILL" side="ALL"/>
<Stackup name="S" overallThickness="1.6"/>
<Step name="pcb"><Profile><Polygon><PolyBegin x="0" y="0"/><PolyStepSegment x="100" y="0"/>
<PolyStepCurve x="100" y="60" centerX="100" centerY="30" clockwise="false"/><PolyStepSegment x="0" y="60"/>
<PolyStepSegment x="0" y="0"/></Polygon></Profile>
{comps}
<LogicalNet name="GND"/><LogicalNet name="VCC"/><LogicalNet name="SDA"/><LogicalNet name="SCL"/>
<LayerFeature layerRef="DRILL"><Set>{holes}</Set></LayerFeature>
</Step></CadData></Ecad></IPC-2581>'''.encode()


# ════════════════ ODB++ ════════════════
def lzw_compress(data: bytes, maxbits: int = 16) -> bytes:
    """Unix compress（.Z）写入器（只给测试造文件·与 gzip -d 实测互通）。"""
    out = bytearray(b"\x1f\x9d" + bytes([0x80 | maxbits]))
    n_bits, maxcode, maxmax = 9, 511, 1 << maxbits
    free_ent = 257
    table: dict[tuple[int, int], int] = {}
    grp: list[int] = []

    def write_group(nb: int, full: bool) -> None:
        acc = nacc = 0
        for cc in grp:
            acc |= cc << nacc
            nacc += nb
        nbytes = nb if full else (nacc + 7) // 8
        out.extend(acc.to_bytes(max(nbytes, (nacc + 7) // 8), "little")[:nbytes])
        grp.clear()

    def output(code: int) -> None:
        nonlocal n_bits, maxcode
        grp.append(code)
        if len(grp) == 8:
            write_group(n_bits, True)
        if free_ent > maxcode:
            if grp:
                write_group(n_bits, True)
            n_bits += 1
            maxcode = maxmax if n_bits == maxbits else (1 << n_bits) - 1
    if not data:
        return bytes(out)
    ent = data[0]
    for ch in data[1:]:
        k = (ent, ch)
        if k in table:
            ent = table[k]
            continue
        output(ent)
        ent = ch
        if free_ent < maxmax:
            table[k] = free_ent
            free_ent += 1
    output(ent)
    if grp:
        write_group(n_bits, False)
    return bytes(out)


def odb_files(*, compress_bottom: bool = True) -> dict[str, bytes]:
    """ODB++ 作业目录：4 层（TOP / GND / VCC / BOT）；板子 = 2 × 1.5 英寸矩形（没写 UNITS = 英寸）→ 50.8 × 38.1 毫米；
    元件：顶面 R1~R4（10k·值写在 PRP VALUE）+ U1；底面 C1、C2（压成 .Z）→ 7 个，BOM 3 种；网络 5 个；
    钻孔层 drl：r20（20 mil = 0.508 mm）× 6 + r125（3.175 mm）× 2；一条铣槽线 L。另有 panel 拼板步骤（不选它）。"""
    matrix = ("STEP {\n COL=1\n NAME=PCB\n}\nSTEP {\n COL=2\n NAME=PANEL\n}\n" + "".join(
        f"LAYER {{\n ROW={i}\n CONTEXT={ctx}\n TYPE={typ}\n NAME={nm}\n POLARITY=POSITIVE\n}}\n"
        for i, (ctx, typ, nm) in enumerate([("BOARD", "SILK_SCREEN", "SST"), ("BOARD", "SIGNAL", "TOP"),
                                            ("BOARD", "POWER_GROUND", "GND"), ("BOARD", "POWER_GROUND", "VCC"),
                                            ("BOARD", "SIGNAL", "BOT"), ("BOARD", "DRILL", "DRL"),
                                            ("MISC", "DOCUMENT", "NOTES")], 1)))
    profile = "#\n#Layer features\n#\nS P 0\nOB 0 0 I\nOS 2 0\nOS 2 1.5\nOS 0 1.5\nOS 0 0\nOE\nSE\n"
    eda = "HDR test\nUNITS=INCH\n" + "".join(f"NET {n}\n" for n in ("GND", "VCC", "SDA", "SCL", "RST")) + \
          "PKG R0603 0.05 0 0 0.06 0.03\nPKG QFN32 0.02 0 0 0.2 0.2\nPKG C0402 0.02 0 0 0.04 0.02\n"
    top = "UNITS=INCH\n# CMP 0\n" + "".join(f"CMP 0 0.{i} 0.5 0 N R{i} RES10K ;0=0\nPRP VALUE '10k'\n"
                                            for i in range(1, 5)) + "CMP 1 1.0 1.0 0 N U1 MCU-X\nTOP 0 0 0 0 0 0 0 1\n"
    bot = "UNITS=INCH\nCMP 2 0.2 0.2 0 Y C1 CAP100N\nPRP VALUE '100nF'\nCMP 2 0.4 0.2 0 Y C2 CAP100N\nPRP VALUE '100nF'\n"
    drill = ("UNITS=INCH\n#\n$0 r20\n$1 r125\n#\n" + "P 0.1 0.1 0 P 0 0\n" * 6 + "P 1 1 1 P 0 0\n" * 2 +
             "L 0 0 1 0 0 P 0\n")
    root = "job1/"
    files = {root + "matrix/matrix": matrix.encode(), root + "misc/info": b"ODB_VERSION_MAJOR=8\nSAVE_APP=TestCAM 1.0\n",
             root + "steps/pcb/profile": profile.encode(), root + "steps/pcb/eda/data": eda.encode(),
             root + "steps/pcb/layers/comp_+_top/components": top.encode(),
             root + "steps/pcb/layers/drl/features": drill.encode(),
             root + "steps/panel/profile": b"OB 0 0 I\nOS 20 0\nOS 20 20\nOE\n"}
    if compress_bottom:
        files[root + "steps/pcb/layers/comp_+_bot/components.Z"] = lzw_compress(bot.encode())
    else:
        files[root + "steps/pcb/layers/comp_+_bot/components"] = bot.encode()
    return files


def tgz_bytes(files: dict[str, bytes], *, symlink: str = "") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        dirs = sorted({"/".join(n.split("/")[:i]) for n in files for i in range(1, n.count("/") + 1)})
        for d in dirs:
            ti = tarfile.TarInfo(d)
            ti.type = tarfile.DIRTYPE
            tf.addfile(ti)
        for n, d in files.items():
            ti = tarfile.TarInfo(n)
            ti.size = len(d)
            tf.addfile(ti, io.BytesIO(d))
        if symlink:
            ti = tarfile.TarInfo(symlink)
            ti.type = tarfile.SYMTYPE
            ti.linkname = "/etc/passwd"
            tf.addfile(ti)
    return buf.getvalue()


# ════════════════ Altium（最小 OLE 复合文档写入器）════════════════
def altium_record(props: dict[str, str]) -> bytes:
    body = ("|" + "|".join(f"{k}={v}" for k, v in props.items())).encode("latin-1") + b"\x00"
    return struct.pack("<I", len(body)) + body


def _pad_stream(records: list[dict[str, str]], minsize: int = 4200) -> bytes:
    """流不足 4096 字节时 CFB 规定要放进「小流」——测试写入器不实现小流，就在最后一条记录里补一个占位属性撑够长度。"""
    data = b"".join(altium_record(r) for r in records)
    if len(data) < minsize and records:
        last = dict(records[-1])
        last["ZZPADDING"] = "x" * (minsize - len(data) + 10)
        data = b"".join(altium_record(r) for r in records[:-1]) + altium_record(last)
    return data


def ole_file(streams: dict[str, bytes]) -> bytes:
    """streams：{"Storage/Stream": bytes 或 "Stream": bytes}，每个流 ≥ 4096 字节。CFB v3·512 字节扇区·不用小流。"""
    SEC = 512
    ENDC, FREE, FATS, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
    entries: list[dict[str, object]] = [{"name": "Root Entry", "type": 5, "children": []}]
    index: dict[str, int] = {"": 0}
    for path in streams:
        parts = path.split("/")
        parent = ""
        for i, nm in enumerate(parts):
            key = "/".join(parts[:i + 1])
            if key not in index:
                index[key] = len(entries)
                entries.append({"name": nm, "type": 2 if i == len(parts) - 1 else 1, "children": [],
                                "data": streams[path] if i == len(parts) - 1 else b""})
                entries[index[parent]]["children"].append(index[key])  # type: ignore[attr-defined]
            parent = key
    data_secs: list[bytes] = []
    starts: dict[int, int] = {}
    chains: list[tuple[int, int]] = []
    for i, e in enumerate(entries):
        d = e.get("data") or b""
        assert isinstance(d, bytes)
        if e["type"] == 2:
            assert len(d) >= 4096, "test writer needs streams >= 4096 bytes"
            n = (len(d) + SEC - 1) // SEC
            starts[i] = len(data_secs)
            chains.append((len(data_secs), n))
            for k in range(n):
                data_secs.append(d[k * SEC:(k + 1) * SEC].ljust(SEC, b"\x00"))
    n_dir = (len(entries) * 128 + SEC - 1) // SEC
    n_total_wo_fat = n_dir + len(data_secs)
    n_fat = 1
    while n_fat * 128 < n_fat + n_total_wo_fat:
        n_fat += 1
    fat_off, dir_off, data_off = 0, n_fat, n_fat + n_dir
    fat = [FREE] * (n_fat * 128)
    for k in range(n_fat):
        fat[k] = FATS
    for k in range(n_dir):
        fat[dir_off + k] = dir_off + k + 1 if k < n_dir - 1 else ENDC
    for s0, n in chains:
        for k in range(n):
            fat[data_off + s0 + k] = data_off + s0 + k + 1 if k < n - 1 else ENDC
    # 目录：每个存储的子项串成一条右兄弟链（olefile 只要能遍历到）
    left = [NOSTREAM] * len(entries)
    right = [NOSTREAM] * len(entries)
    child = [NOSTREAM] * len(entries)
    for i, e in enumerate(entries):
        ch = e["children"]
        assert isinstance(ch, list)
        if ch:
            child[i] = ch[0]
            for a, b in zip(ch, ch[1:]):
                right[a] = b
    dirb = bytearray()
    for i, e in enumerate(entries):
        nm = str(e["name"]).encode("utf-16-le") + b"\x00\x00"
        start = data_off + starts[i] if i in starts else (ENDC if e["type"] == 5 else 0)
        size = len(e.get("data") or b"")  # type: ignore[arg-type]
        dirb += nm.ljust(64, b"\x00") + struct.pack("<HBB", len(nm), int(e["type"]), 1)  # type: ignore[call-overload]
        dirb += struct.pack("<III", left[i], right[i], child[i]) + b"\x00" * 16 + b"\x00" * 4 + b"\x00" * 16
        dirb += struct.pack("<IQ", start, size)
    dirb = bytes(dirb).ljust(n_dir * SEC, b"\x00")
    difat = [fat_off + k for k in range(n_fat)] + [FREE] * (109 - n_fat)
    hdr = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6)
           + b"\x00" * 6 + struct.pack("<IIIIIIIII", 0, n_fat, dir_off, 0, 4096, ENDC, 0, ENDC, 0)
           + struct.pack("<109I", *difat))
    assert len(hdr) == 512
    fatb = struct.pack(f"<{len(fat)}I", *fat)
    return hdr + fatb + dirb + b"".join(data_secs)


def altium_pcbdoc() -> bytes:
    """Altium PcbDoc：元件 R1~R6（Res1 / RESC1005·顶面）、C1~C3（Cap / CAPC1005·底面）、U1、一个 COMPONENTKIND=2 的 LOGO1
    （图形元件·不进 BOM）→ 11 个、BOM 3 种（Res1 / Cap / MCU）；板框 = 40 × 25 mm（mil 写法），左边一段半圆圆弧
    （KIND=1·圆心 0,12.5·半径 12.5·从 90° 逆时针到 270°）外扩 12.5 → 外接 52.5 × 25；层叠：顶层 → 内电层 1 → 底层 = 3 层；网络 4 个。"""
    comps = [{"RECORD": "Component", "LAYER": "TOP", "PATTERN": "RESC1005", "SOURCEDESIGNATOR": f"R{i}",
              "SOURCELIBREFERENCE": "Res1"} for i in range(1, 7)]
    comps += [{"LAYER": "BOTTOM", "PATTERN": "CAPC1005", "SOURCEDESIGNATOR": f"C{i}", "SOURCELIBREFERENCE": "Cap"}
              for i in range(1, 4)]
    comps.append({"LAYER": "TOP", "PATTERN": "QFN32", "SOURCEDESIGNATOR": "U1", "SOURCELIBREFERENCE": "MCU"})
    comps.append({"LAYER": "TOP", "PATTERN": "LOGO", "SOURCEDESIGNATOR": "LOGO1", "SOURCELIBREFERENCE": "Logo",
                  "COMPONENTKIND": "2"})
    mil = 1 / 0.0254
    board = {"RECORD": "Board", "LAYER1NAME": "Top Layer", "LAYER1NEXT": "39", "LAYER39NAME": "Internal Plane 1",
             "LAYER39NEXT": "32", "LAYER32NAME": "Bottom Layer", "LAYER32NEXT": "0",
             "KIND0": "0", "VX0": f"{0 * mil:.4f}mil", "VY0": "0mil",
             "KIND1": "0", "VX1": f"{40 * mil:.4f}mil", "VY1": "0mil",
             "KIND2": "0", "VX2": f"{40 * mil:.4f}mil", "VY2": f"{25 * mil:.4f}mil",
             "KIND3": "1", "VX3": f"{0 * mil:.4f}mil", "VY3": f"{25 * mil:.4f}mil",
             "CX3": "0mil", "CY3": f"{12.5 * mil:.4f}mil", "R3": f"{12.5 * mil:.4f}mil",
             "SA3": " 9.00000000000000E+0001", "EA3": " 2.70000000000000E+0002",
             "KIND4": "0", "VX4": "0mil", "VY4": "0mil"}
    nets = [{"NAME": n} for n in ("GND", "VCC", "SDA", "SCL")]
    return ole_file({"Components6/Data": _pad_stream(comps), "Board6/Data": _pad_stream([board]),
                     "Nets6/Data": _pad_stream(nets), "FileHeader": _pad_stream([{"HEADER": "PCB 6.0 Binary File"}])})


def altium_schdoc() -> bytes:
    """Altium SchDoc：元件 R1、R2（Comment 4.7k）、R3（Comment「=Value」→ 引用 Value 参数 1k）、U1 两个部件（同一位号算 1 个）、
    LOGO（COMPONENTKIND=2·不进 BOM）→ 5 个元件；封装来自当前 PCB 模型；电源端口 2、网络标签 2。"""
    recs: list[dict[str, str]] = [{"HEADER": "Protel for Windows - Schematic Capture Binary File Version 5.0", "WEIGHT": "0"},
                                  {"RECORD": "31"}]

    def comp(ref: str, comment: str, fp: str, kind: str = "0", value: str = "") -> None:
        idx = len(recs) - 1                                    # 下标从表头之后算起
        recs.append({"RECORD": "1", "LIBREFERENCE": "Res", "COMPONENTKIND": kind})
        recs.append({"RECORD": "34", "OWNERINDEX": str(idx), "TEXT": ref, "NAME": "Designator"})
        recs.append({"RECORD": "41", "OWNERINDEX": str(idx), "NAME": "Comment", "TEXT": comment})
        if value:
            recs.append({"RECORD": "41", "OWNERINDEX": str(idx), "NAME": "Value", "TEXT": value})
        impl_list = len(recs) - 1                              # 下一条（RECORD=44 实现列表）的下标
        recs.append({"RECORD": "44", "OWNERINDEX": str(idx)})
        recs.append({"RECORD": "45", "OWNERINDEX": str(impl_list), "MODELNAME": fp, "MODELTYPE": "PCBLIB",
                     "ISCURRENT": "T"})
    comp("R1", "4.7k", "RESC1005")
    comp("R2", "4.7k", "RESC1005")
    comp("R3", "=Value", "RESC1005", value="1k")
    comp("U1", "LM358", "SOIC8")
    comp("U1", "LM358", "SOIC8")
    comp("LOGO1", "Logo", "", kind="2")
    recs += [{"RECORD": "17", "TEXT": "GND"}, {"RECORD": "17", "TEXT": "VCC"}, {"RECORD": "25", "TEXT": "SDA"},
             {"RECORD": "25", "TEXT": "SCL"}]
    return ole_file({"FileHeader": _pad_stream(recs)})


# ════════════════ 机械 ════════════════
def step_box_edges(start: int, x0: float, y0: float, z0: float, dx: float, dy: float, dz: float) -> tuple[list[str], int]:
    """一个长方体的 12 条棱（EDGE_CURVE + LINE）→ (实体行, 下一个编号)。外接范围正好 dx × dy × dz。"""
    lines = []
    n = start
    corners = [(x0 + a * dx, y0 + b * dy, z0 + cz * dz) for a in (0, 1) for b in (0, 1) for cz in (0, 1)]
    vid = {}
    for p in corners:
        lines.append(f"#{n}=CARTESIAN_POINT('',({p[0]},{p[1]},{p[2]}));")
        lines.append(f"#{n + 1}=VERTEX_POINT('',#{n});")
        vid[p] = n + 1
        n += 2
    edges = []
    for i, a in enumerate(corners):
        for b in corners[i + 1:]:
            if sum(1 for k in range(3) if abs(a[k] - b[k]) > 1e-12) == 1:
                lines.append(f"#{n}=LINE('',#{vid[a] - 1},#{n + 1});")
                lines.append(f"#{n + 1}=VECTOR('',#{n + 2},1.);")
                lines.append(f"#{n + 2}=DIRECTION('',(1.,0.,0.));")
                lines.append(f"#{n + 3}=EDGE_CURVE('',#{vid[a]},#{vid[b]},#{n},.T.);")
                edges.append(n + 3)
                n += 4
    lines.append(f"#{n}=EDGE_LOOP('',({','.join(f'#{e}' for e in edges)}));")
    lines.append(f"#{n + 1}=FACE_BOUND('',#{n},.T.);")
    lines.append(f"#{n + 2}=ADVANCED_FACE('',(#{n + 1}),#1,.T.);")
    lines.append(f"#{n + 3}=CLOSED_SHELL('',(#{n + 2}));")
    lines.append(f"#{n + 4}=MANIFOLD_SOLID_BREP('盒子',#{n + 3});")
    return lines, n + 5


def step_part(*, unit: str = "mm", name: str = "\\X2\\96F64EF6\\X0\\ 01") -> bytes:
    """单个零件：40 × 20 × 10 的盒子 + 一个 z=10 平面上、圆心 (40,10)、半径 8 的整圆棱（向 +x 外扩 8）→ 外接 48 × 20 × 10。
    名字用 \\X2\\ 编码（「零件 01」）；带注释和含分号的字符串。unit="inch" 时同样数值按英寸 → ×25.4。"""
    body, n = step_box_edges(100, 0, 0, 0, 40, 20, 10)
    body += [f"#{n}=CARTESIAN_POINT('c;1',(40.,10.,10.));", f"#{n + 1}=DIRECTION('',(0.,0.,1.));",
             f"#{n + 2}=DIRECTION('',(1.,0.,0.));", f"#{n + 3}=AXIS2_PLACEMENT_3D('',#{n},#{n + 1},#{n + 2});",
             f"#{n + 4}=CIRCLE('',#{n + 3},8.);", f"#{n + 5}=CARTESIAN_POINT('',(48.,10.,10.));",
             f"#{n + 6}=VERTEX_POINT('',#{n + 5});", f"#{n + 7}=EDGE_CURVE('',#{n + 6},#{n + 6},#{n + 4},.T.);",
             f"#{n + 8}=EDGE_LOOP('',(#{n + 7}));"]
    brep = n - 1
    loop = n + 8                                   # 整圆棱所在的环直接作为表示项（拓扑表示项）
    units = ("#900=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );" if unit == "mm" else
             "#899=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n"
             "#898=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#899);\n"
             "#900=( CONVERSION_BASED_UNIT('INCH',#898) LENGTH_UNIT() NAMED_UNIT(#897) );")
    head = (f"#1=PLANE('',#2);\n#2=AXIS2_PLACEMENT_3D('',#3,$,$);\n#3=CARTESIAN_POINT('',(999.,999.,999.));\n"
            f"#10=PRODUCT('P1','{name}','',(#11));\n#11=PRODUCT_CONTEXT('',#12,'mechanical');\n"
            "#12=APPLICATION_CONTEXT('x');\n#13=PRODUCT_DEFINITION_FORMATION('','',#10);\n"
            "#14=PRODUCT_DEFINITION('design','',#13,#15);\n#15=PRODUCT_DEFINITION_CONTEXT('part definition',#12,'design');\n"
            "#16=PRODUCT_DEFINITION_SHAPE('','',#14);\n#17=SHAPE_DEFINITION_REPRESENTATION(#16,#18);\n"
            f"#18=ADVANCED_BREP_SHAPE_REPRESENTATION('',(#2,#{brep},#{loop}),#901);\n"
            f"#901=( GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNIT_ASSIGNED_CONTEXT((#900)) REPRESENTATION_CONTEXT('','') );\n"
            f"{units}\n")
    txt = ("ISO-10303-21;\nHEADER;\n/* 注释里的 ; 和 ' 不算 */\nFILE_DESCRIPTION(('test'),'2;1');\n"
           "FILE_NAME('part.step','2026-11-06T00:00:00',('a'),('b'),'TestKernel 1.0','TestCAD 2026','');\n"
           "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n"
           + head + "\n".join(body) + "\nENDSEC;\nEND-ISO-10303-21;\n")
    return txt.encode()


def step_assembly() -> bytes:
    """装配：总装（根）里放 4 个「立柱」（10 × 10 × 30 盒子·各自平移）+ 2 个「方块组」子装配（每组 3 个 4 × 4 × 4 方块），
    其中一组绕 Z 轴转 90°。期望：零件 2 种、实例 4 + 2×3 = 10；子装配 1；外接范围按摆放算（见 test 里的期望值）。"""
    L: list[str] = []
    n = [1000]

    def nid() -> int:
        n[0] += 1
        return n[0]

    def product(nm: str) -> tuple[int, int]:
        p, f, d, s, sdr = nid(), nid(), nid(), nid(), nid()
        L.append(f"#{p}=PRODUCT('{nm}','{nm}','',(#2));")
        L.append(f"#{f}=PRODUCT_DEFINITION_FORMATION('','',#{p});")
        L.append(f"#{d}=PRODUCT_DEFINITION('design','',#{f},#3);")
        L.append(f"#{s}=PRODUCT_DEFINITION_SHAPE('','',#{d});")
        rep = nid()
        L.append(f"#{sdr}=SHAPE_DEFINITION_REPRESENTATION(#{s},#{rep});")
        return d, rep

    def axis(x: float, y: float, z: float, rot90: bool = False) -> int:
        cp, zd, xd, ax = nid(), nid(), nid(), nid()
        L.append(f"#{cp}=CARTESIAN_POINT('',({x},{y},{z}));")
        L.append(f"#{zd}=DIRECTION('',(0.,0.,1.));")
        L.append(f"#{xd}=DIRECTION('',({'0.,1.,0.' if rot90 else '1.,0.,0.'}));")
        L.append(f"#{ax}=AXIS2_PLACEMENT_3D('',#{cp},#{zd},#{xd});")
        return ax

    def solid_part(nm: str, dx: float, dy: float, dz: float) -> tuple[int, int]:
        d, rep = product(nm)
        body, nxt = step_box_edges(n[0] + 1, 0, 0, 0, dx, dy, dz)
        n[0] = nxt
        L.extend(body)
        brep = nxt - 1
        L.append(f"#{rep}=SHAPE_REPRESENTATION('',(#{axis(0, 0, 0)}),#4);")
        ab = nid()
        L.append(f"#{ab}=ADVANCED_BREP_SHAPE_REPRESENTATION('',(#{brep}),#4);")
        L.append(f"#{nid()}=SHAPE_REPRESENTATION_RELATIONSHIP('','',#{rep},#{ab});")
        return d, rep

    def place(parent: tuple[int, int], child: tuple[int, int], ax: int, tag: str) -> None:
        nauo, pds, idt, rr, cd = nid(), nid(), nid(), nid(), nid()
        L.append(f"#{nauo}=NEXT_ASSEMBLY_USAGE_OCCURRENCE('{tag}','','',#{parent[0]},#{child[0]},$);")
        L.append(f"#{pds}=PRODUCT_DEFINITION_SHAPE('','',#{nauo});")
        L.append(f"#{idt}=ITEM_DEFINED_TRANSFORMATION('','',#{axis(0, 0, 0)},#{ax});")
        L.append(f"#{rr}=( REPRESENTATION_RELATIONSHIP('','',#{child[1]},#{parent[1]}) "
                 f"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#{idt}) SHAPE_REPRESENTATION_RELATIONSHIP() );")
        L.append(f"#{cd}=CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{rr},#{pds});")
    root = product("总装")
    L.append(f"#{root[1]}=SHAPE_REPRESENTATION('',(#{axis(0, 0, 0)}),#4);")
    grp = product("方块组")
    L.append(f"#{grp[1]}=SHAPE_REPRESENTATION('',(#{axis(0, 0, 0)}),#4);")
    post = solid_part("立柱", 10, 10, 30)
    cube = solid_part("方块", 4, 4, 4)
    for i, (x, y) in enumerate(((0, 0), (90, 0), (0, 50), (90, 50))):
        place(root, post, axis(x, y, 0), f"P{i}")
    for i in range(3):
        place(grp, cube, axis(i * 5, 0, 0), f"C{i}")
    place(root, grp, axis(20, 20, 30), "G1")
    place(root, grp, axis(150, 0, 0, rot90=True), "G2")
    head = ("#2=PRODUCT_CONTEXT('',#5,'mechanical');\n#3=PRODUCT_DEFINITION_CONTEXT('part definition',#5,'design');\n"
            "#5=APPLICATION_CONTEXT('x');\n"
            "#4=( GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNIT_ASSIGNED_CONTEXT((#6)) REPRESENTATION_CONTEXT('','') );\n"
            "#6=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n")
    txt = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('asm.step','',(''),(''),'','AsmCAD','');\n"
           "FILE_SCHEMA(('AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF'));\nENDSEC;\nDATA;\n" + head + "\n".join(L)
           + "\nENDSEC;\nEND-ISO-10303-21;\n")
    return txt.encode()


def iges(*, unit_flag: int = 2, annotate: bool = True) -> bytes:
    """IGES：一个 60 × 40 的矩形（4 条直线 110·z=0）+ 一段半圆 100（半径 5·套变换矩阵 124：绕 X 轴转 90° 立起来、平移到
    x+10 / y=20 → 最高到 z=5；不套矩阵的话它躺在 z=0 上）→ 外接 60 × 40 × 5；另有一条参数空间曲线（被 142 当 u-v 曲线引用·
    坐标 1000）、一个用途 04 的定位点（500,500,500）、一个注释 212——都不该算进尺寸。unit_flag=1（英寸）时 ×25.4。"""
    ents: list[tuple[int, list[str], str, int]] = []      # (类型, 参数, 状态, 变换指针 DE)

    def add(t: int, params: list[str], status: str = "00000000", xf: int = 0) -> int:
        ents.append((t, params, status, xf))
        return 2 * len(ents) - 1
    for a, b in (((0, 0), (60, 0)), ((60, 0), (60, 40)), ((60, 40), (0, 40)), ((0, 40), (0, 0))):
        add(110, [f"{a[0]}.", f"{a[1]}.", "0.", f"{b[0]}.", f"{b[1]}.", "0."])
    mtx = add(124, ["1.", "0.", "0.", "10.", "0.", "0.", "-1.", "20.", "0.", "1.", "0.", "0."])
    add(100, ["0.", "0.", "0.", "5.", "0.", "-5.", "0."], xf=mtx)          # 半圆：从 (5,0) 逆时针到 (-5,0)
    pc = add(110, ["1000.", "1000.", "0.", "1001.", "1000.", "0."])
    srf = add(108, ["0.", "0.", "1.", "0.", "0", "0.", "0.", "0.", "0."])
    add(142, ["0", str(srf), str(pc), "0", "1"])
    add(116, ["500.", "500.", "500.", "0"], status="00000400")
    if annotate:
        add(212, ["1", "4", "0.", "0.", "0", "0.", "0.", "0", "0", "800.", "800.", "0.", "4HNOTE"], status="00000100")
    def h(s: str) -> str:
        return f"{len(s)}H{s}"
    gparams = [h(","), h(";"), h("test"), h("part.igs"), h("TestCAD 26"), h("1.00"), "32", "38", "6", "308", "15",
               h("test"), "1.", str(unit_flag), h("MM" if unit_flag == 2 else "INCH"), "1", "0.01", h("20261106.000000"),
               "0.001", "1000.", h("a"), h("b"), "11", "0", h("20261106.000000")]
    gtext = ",".join(gparams) + ";"
    S = ["test iges".ljust(72) + "S" + "1".rjust(7)]
    G = [gtext[i:i + 72].ljust(72) + "G" + str(k + 1).rjust(7) for k, i in enumerate(range(0, len(gtext), 72))]
    D: list[str] = []
    P: list[str] = []
    for k, (t, params, status, xf) in enumerate(ents):
        de = 2 * k + 1
        ptxt = ",".join([str(t)] + params) + ";"
        chunks = [ptxt[i:i + 64] for i in range(0, len(ptxt), 64)]
        pstart = len(P) + 1
        for ch in chunks:
            P.append(ch.ljust(64) + " " + str(de).rjust(7) + "P" + str(len(P) + 1).rjust(7))
        f1 = [str(t), str(pstart), "0", "0", "0", "0", str(xf), "0", status]
        f2 = [str(t), "0", "0", str(len(chunks)), "0", "", "", "", "0"]
        D.append("".join(x.rjust(8) for x in f1) + "D" + str(de).rjust(7))
        D.append("".join(x.rjust(8) for x in f2) + "D" + str(de + 1).rjust(7))
    T = [f"S{len(S):7d}G{len(G):7d}D{len(D):7d}P{len(P):7d}".ljust(72) + "T" + "1".rjust(7)]
    return ("\n".join(S + G + D + P + T) + "\n").encode()


def cube_tris(sx: float, sy: float, sz: float, ox: float = 0.0) -> list[tuple[tuple[float, float, float], ...]]:
    """朝外的长方体 12 个三角面（右手法则逆时针 = 朝外）。"""
    v = [(ox + x * sx, y * sy, z * sz) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    quads = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    tris = []
    for a, b, cc, d in quads:
        tris.append((v[a], v[b], v[cc]))
        tris.append((v[a], v[cc], v[d]))
    return tris


def stl_binary(tris: list[tuple[tuple[float, float, float], ...]]) -> bytes:
    out = bytearray(b"solid binary header".ljust(80, b" ") + struct.pack("<I", len(tris)))
    for t in tris:
        out += struct.pack("<3f", 0, 0, 0) + b"".join(struct.pack("<3f", *p) for p in t) + b"\x00\x00"
    return bytes(out)


def stl_ascii(tris: list[tuple[tuple[float, float, float], ...]]) -> bytes:
    s = ["solid test"]
    for t in tris:
        s += ["facet normal 0 0 0", "outer loop"] + [f"vertex {p[0]} {p[1]} {p[2]}" for p in t] + ["endloop", "endfacet"]
    s.append("endsolid test")
    return ("\n".join(s) + "\n").encode()


def obj_cube(sx: float, sy: float, sz: float, *, negative: bool = False) -> bytes:
    """6 个四边形面（→ 12 个三角面）；negative=True 用负数下标。"""
    v = [(x * sx, y * sy, z * sz) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    quads = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    lines = ["# test", "o cube", "mtllib x.mtl"] + [f"v {p[0]} {p[1]} {p[2]}" for p in v] + ["vn 0 0 1"]
    for q in quads:
        if negative:
            lines.append("f " + " ".join(f"{i - 8}//1" for i in q))
        else:
            lines.append("f " + " ".join(f"{i + 1}/{i + 1}/1" for i in q))
    return ("\n".join(lines) + "\n").encode()


def threemf(*, unit: str = "inch", production: bool = True) -> bytes:
    """3MF：1 × 1 × 1 立方体网格（object 1）；object 2 = 组件：object 1 平移 0 + 平移 x=2；build 里放 object 2 一次
    → 24 个三角面、外接 3 × 1 × 1（英寸）= 76.2 × 25.4 × 25.4 毫米、体积 2 立方英寸；production=True 时另一个立方体
    放在 3D/Objects/part.model 里、经 p:path 引用（平移 x=5）→ 再加 12 面、外接变 6 × 1 × 1、体积 3。"""
    v = [(x, y, z) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    quads = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    tris = [t for a, b, cc, d in quads for t in ((a, b, cc), (a, cc, d))]
    mesh = ("<mesh><vertices>" + "".join(f'<vertex x="{p[0]}" y="{p[1]}" z="{p[2]}"/>' for p in v) + "</vertices><triangles>"
            + "".join(f'<triangle v1="{a}" v2="{b}" v3="{cc}"/>' for a, b, cc in tris) + "</triangles></mesh>")
    pns = 'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"'
    prod_comp = ('<component p:path="/3D/Objects/part.model" objectid="7" transform="1 0 0 0 1 0 0 0 1 5 0 0"/>'
                 if production else "")
    model = (f'<?xml version="1.0" encoding="UTF-8"?><model unit="{unit}" xml:lang="en-US" '
             f'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" {pns}><resources>'
             f'<object id="1" type="model" name="立方体">{mesh}</object>'
             '<object id="2" type="model" name="组合"><components><component objectid="1"/>'
             f'<component objectid="1" transform="1 0 0 0 1 0 0 0 1 2 0 0"/>{prod_comp}</components></object>'
             '</resources><build><item objectid="2"/></build></model>')
    part = ('<?xml version="1.0" encoding="UTF-8"?><model unit="inch" '
            'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources>'
            f'<object id="7" type="model" name="外部件">{mesh}</object></resources><build/></model>')
    files = {"[Content_Types].xml": b"<Types/>",
             "_rels/.rels": (b'<Relationships><Relationship Target="/3D/3dmodel.model" Id="rel0" '
                             b'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>'),
             "3D/3dmodel.model": model.encode()}
    if production:
        files["3D/Objects/part.model"] = part.encode()
    return zip_bytes(files)


# ════════════════ 固件 ════════════════
def ihex(chunks: list[tuple[int, bytes]], start: int | None = 0x08000000) -> bytes:
    """Intel HEX：每段 (地址, 数据)，按 16 字节一行；地址超过 64K 用扩展线性地址（类型 04）。"""
    lines = []
    base = -1
    for addr, data in chunks:
        for off in range(0, len(data), 16):
            a = addr + off
            if (a >> 16) != base:
                base = a >> 16
                rec = bytes([2, 0, 0, 4, (base >> 8) & 0xFF, base & 0xFF])
                lines.append(":" + (rec + bytes([(-sum(rec)) & 0xFF])).hex().upper())
            d = data[off:off + 16]
            rec = bytes([len(d), (a >> 8) & 0xFF, a & 0xFF, 0]) + d
            lines.append(":" + (rec + bytes([(-sum(rec)) & 0xFF])).hex().upper())
    if start is not None:
        rec = bytes([4, 0, 0, 5]) + start.to_bytes(4, "big")
        lines.append(":" + (rec + bytes([(-sum(rec)) & 0xFF])).hex().upper())
    lines.append(":00000001FF")
    return ("\n".join(lines) + "\n").encode()


def srec(chunks: list[tuple[int, bytes]], header: str = "app") -> bytes:
    def rec(t: str, addr: int, alen: int, data: bytes) -> str:
        body = bytes([alen + len(data) + 1]) + addr.to_bytes(alen, "big") + data
        return "S" + t + (body + bytes([0xFF - (sum(body) & 0xFF)])).hex().upper()
    lines = [rec("0", 0, 2, header.encode())]
    for addr, data in chunks:
        for off in range(0, len(data), 16):
            lines.append(rec("3", addr + off, 4, data[off:off + 16]))
    lines.append(rec("7", 0x1000, 4, b""))
    return ("\n".join(lines) + "\n").encode()
