"""工程文件读取框架·类型登记表（先做 CAD 图纸，PCB / 机械 / 私有格式后面接同一套）。

一处登记、两边共用（主服务 main 与识别隔离容器 kbvision 都 import 本模块·只有数据和纯函数·不 import 任何解析库）：
- **类型 → 解析器**：每种工程文件一条 `EngType`——扩展名、文件头识别、kbvision 里跑解析的「一次性子进程入口模块」(worker)、
  main 里把摘要渲染成中文的函数 (renderer)、统一的大小 / 时长 / 内存上限、读不了时「怎么导出成能读的格式」；
- **统一外壳**：kbvision 的 `/v1/eng/summarize` 一律回 `envelope()` 这个形状——
  {ok, type, version, summary, counts, warnings, limits}（失败 {ok: false, type, reason, detail}），各解析器只填 summary / counts / warnings；
- **统一失败原因**：`REASONS` 的代码两边同一套，main 侧（eng_reader.failure_note）说成人话 + 这类文件的导出办法。
私有格式（不打算解析、只给导出指引）登记成 worker 为空的类型：main 直接回导出指引，不调识别服务。

新解析器怎么接（改这几处）：
  ① 本文件 `register(EngType(...))` 一条（扩展名 / 文件头 / 上限 / 导出指引 / worker / renderer）；
  ② 新写 kbvision 侧解析模块：`process_file(path, name) -> dict`（ok + summary/counts/warnings/truncated，或 fail(代码)），
     文件末尾 `if __name__ == "__main__": sys.exit(eng_runner.child_main(sys.argv[1:], process_file))`，再给 `available()`；
  ③ 新写 main 侧渲染函数 `render(summary, name, envelope) -> str`（只写这类文件特有的部分；总长上限 / 失败话术由 eng_reader 统一管）；
  ④ 依赖装进识别镜像（Python 包进 deps/cad.txt 同类锁·二进制程序在 Dockerfile 单独一个阶段编译并钉版本 + sha256）+ 开源清单登记；
  ⑤ 知识库上传框 accept 加扩展名（ModuleDetail.tsx 与 LiquidModules.tsx 同一行）+ 测试。
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = 1                 # 外壳版本（解析器自己的 summary 版本另记在 version）
TOP_N = int(os.getenv("ENG_TOP_N", "50"))                       # 摘要里每类最多列多少项（统一）
RENDER_MAX_CHARS = int(os.getenv("ENG_RENDER_MAX_CHARS", "24000"))   # 渲染成文字的总长上限（统一）

# 统一失败原因（两边同一套代码；main 侧 eng_reader.failure_note 说成人话）
REASONS: dict[str, str] = {
    "unavailable": "本机工程文件读取服务暂时不可用",
    "unsupported": "这种文件暂时还不能读",
    "too_large": "文件太大（超过 {mb}MB）",
    "empty_file": "文件是空的",
    "not_recognized": "文件内容和扩展名对不上，可能已损坏",
    "timeout": "处理超时，文件太大或太复杂",
    "too_complex": "文件太复杂，超出了本机处理上限",
    "crashed": "读取中途出错",
    "parse_failed": "文件里的数据读不出来",
    "no_converter": "本机缺少这类文件的转换组件",
    "convert_failed": "文件转换没有成功，里面可能有转换器还不认识的内容，或文件已损坏",
    "convert_crashed": "文件转换中途出错，里面可能有转换器还不认识的内容",
    "convert_timeout": "文件转换超时",
    "private": "这是设计软件自己的私有格式，本机不解析",
    # 压缩包（Gerber 资料包 / ODB++ / 3MF）
    "archive_bad": "压缩包损坏或不是常见的压缩格式",
    "archive_unsafe": "压缩包里有不正常的文件路径（指向包外），为安全起见没有打开",
    "archive_too_big": "压缩包解开后太大，或某个文件压缩比异常",
    "archive_too_many": "压缩包里的文件太多",
    "archive_encrypted": "压缩包设了密码，打不开",
    "no_board_files": "压缩包里没找到电路板 Gerber 或钻孔文件",
    # CAD 专用
    "not_cad": "文件不是有效的 DWG / DXF 图纸，可能已损坏，或扩展名和内容对不上",
    "dxb": "这是 DXB 二进制交换格式，暂不支持",
    # 硬件类专用
    "gerber_274d": "这是不带光圈定义的老式 Gerber（RS-274D），单凭这一个文件量不出尺寸",
    "eagle_binary": "这是 Eagle 6.0 以前的老式二进制文件",
    "eagle_library": "这是 Eagle 元件库，不是电路板或原理图",
    "kicad_legacy_pcb": "这是 KiCad 4 以前的老式电路板文件",
    "altium_ascii": "这是 Altium 的文本（ASCII）格式电路板文件，暂不支持",
    "altium_no_data": "文件里没有找到元件数据",
    "odb_no_step": "资料包里没找到电路板数据（steps 目录）",
    "step_no_data": "文件里没有找到零件或几何数据",
    "mesh_empty": "文件里没有三角面",
    "mesh_ext_unsupported": "这份 3MF 用了暂不支持的扩展（模型拆在多个文件里）",
    "fw_bad": "固件记录格式不对或校验不过，可能已损坏",
    "ifc_no_data": "文件里没有找到楼层、构件或房间数据",
}


@dataclass(frozen=True)
class EngType:
    key: str                                    # 类型键（接口里的 type）：cad / pcb_gerber / mech_step …
    label: str                                  # 给人看的名字：「CAD 图纸」
    exts: tuple[str, ...]                       # 认哪些扩展名（小写·带点）
    worker: str = ""                            # kbvision 里一次性子进程的入口模块；空 = 不解析、只给导出指引
    renderer: str = ""                          # main 侧渲染函数「模块:函数」
    sniff: Callable[[bytes], str] | None = None  # 文件头 → 子类型（'' = 不认）；None = 只看扩展名
    sniff_exts: tuple[str, ...] = ()            # 这些扩展名别的格式也在用（如 .xml）：文件头认得才算这一类
    max_mb: float = 60.0                        # 原文件上限
    timeout_s: float = 180.0                    # 整条流水线（含转换）限时
    mem_mb: int = 3072                          # 子进程地址空间上限
    export_hint: str = ""                       # 读不了时怎么导出成能读的格式（一句话）
    export_hints: dict[str, str] = field(default_factory=dict)   # 按扩展名细分的导出办法（覆盖 export_hint）
    guide: str = ""                             # 只给导出指引的私有格式：直接回这段话（空 = 统一话术 + export_hint）
    env_keys: tuple[str, ...] = ()              # 要透传给子进程的本类型参数（环境变量名）
    name_re: str = ""                           # 扩展名认不出时再按整个文件名认（如 Creo 的 part.prt.3）

    @property
    def max_bytes(self) -> int:
        return int(self.max_mb * 1024 * 1024)

    def hint_for(self, name: str) -> str:
        return self.export_hints.get(Path(name or "").suffix.lower(), self.export_hint)

    def limits(self) -> dict[str, Any]:
        return {"max_mb": self.max_mb, "timeout_s": self.timeout_s, "mem_mb": self.mem_mb, "top_n": TOP_N}


REGISTRY: dict[str, EngType] = {}


def register(t: EngType) -> EngType:
    REGISTRY[t.key] = t
    return t


def all_exts() -> tuple[str, ...]:
    return tuple(dict.fromkeys(e for t in REGISTRY.values() for e in t.exts))


def exclusive_exts() -> tuple[str, ...]:
    """只属于工程文件的扩展名（格式表据此把它们归成 eng；需要看文件头的共用扩展名不在内）。"""
    shared = {e for t in REGISTRY.values() for e in t.sniff_exts}
    return tuple(dict.fromkeys(e for t in REGISTRY.values() for e in t.exts if e not in shared))


def sniffed_exts() -> tuple[str, ...]:
    """要看文件头才认的共用扩展名（.zip / .xml / .sch / .hex …）：收件处放行，读的时候按内容决定。"""
    return tuple(dict.fromkeys(e for t in REGISTRY.values() for e in t.sniff_exts))


def match(name: str, head: bytes = b"") -> EngType | None:
    """按扩展名（共用扩展名再看文件头）认类型；扩展名认不出再按整个文件名的规则认（name_re）。认不出 → None。

    head 可以是整份文件的字节（压缩包要读结尾的中央目录）——各识别函数自己只看需要的那一段。"""
    ext = Path(name or "").suffix.lower()
    for t in REGISTRY.values():
        if ext not in t.exts:
            continue
        if ext in t.sniff_exts and not (t.sniff and head and t.sniff(head)):
            continue
        return t
    low = (name or "").lower()
    for t in REGISTRY.values():
        if t.name_re and re.search(t.name_re, low):
            return t
    return None


def fail(reason: str, detail: str = "") -> dict[str, Any]:
    return {"ok": False, "reason": reason, "detail": (detail or "")[:200]}


def envelope(t: EngType, res: dict[str, Any]) -> dict[str, Any]:
    """解析器结果 → 统一外壳。解析器返回 {ok, version, summary, counts, warnings, truncated} 或 fail(...)。"""
    if not res.get("ok"):
        return {"ok": False, "type": t.key, "reason": str(res.get("reason") or "parse_failed"),
                "detail": str(res.get("detail") or "")[:200]}
    warnings = [str(w) for w in (res.get("warnings") or [])][:20]
    limits = {**t.limits(), "truncated": bool(res.get("truncated"))}
    return {"ok": True, "type": t.key, "version": int(res.get("version") or 1), "schema": SCHEMA,
            "summary": res.get("summary") or {}, "counts": dict(res.get("counts") or {}),
            "warnings": warnings, "limits": limits}


# ════════════════ 第一个解析器：CAD 图纸（DWG / DXF）════════════════
_DWG_HEAD = re.compile(rb"(AC1\d{3}|AC[12]\.\d{1,2})")


def sniff_cad(raw: bytes) -> str:
    """CAD 文件头 → dwg / dxf / dxb / ''（不信扩展名）。DWG 版本号用 dwg_version()。"""
    head = raw[:32]
    if _DWG_HEAD.match(head):
        return "dwg"
    if head.startswith(b"AutoCAD Binary DXF"):
        return "dxf"
    if head.startswith(b"AutoCAD DXB"):
        return "dxb"
    txt = raw[:4096].decode("latin-1", "replace").lstrip("﻿\xef\xbb\xbf")
    lines = [ln.strip() for ln in txt.splitlines()[:12]]
    for i in range(len(lines) - 1):
        if lines[i] == "0" and lines[i + 1].upper() == "SECTION":
            return "dxf"
    return ""


def dwg_version(raw: bytes) -> str:
    m = _DWG_HEAD.match(raw[:32])
    return m.group(1).decode("ascii") if m else ""


CAD = register(EngType(
    key="cad", label="CAD 图纸", exts=(".dwg", ".dxf"),
    worker="poc_pharma.shared.cad_reader", renderer="poc_pharma.shared.cad_text:render",
    sniff=sniff_cad,
    max_mb=float(os.getenv("CAD_MAX_MB", "60")), timeout_s=float(os.getenv("CAD_TIMEOUT", "180")),
    mem_mb=int(os.getenv("CAD_MEM_MB", "3072")),
    export_hint="请在 CAD 里另存为 DXF，或导出 PDF / 块属性清单（数据提取表）再发",
    export_hints={".dxf": "请在 CAD 里导出 PDF 或块属性清单（数据提取表）再发"},
    env_keys=("KB_CAD_DWG2DXF", "CAD_CONVERT_TIMEOUT", "CAD_PARSE_BUDGET", "CAD_DXF_MAX_MB", "CAD_MAX_ENTITIES"),
))


# ════════════════ 硬件类：电路板 / 机械 / 固件 ════════════════
# 登记顺序有讲究：.zip 先给 ODB++ 认（里面有 matrix/matrix），认不出再给 Gerber 资料包；.sch / .brd 先 KiCad、Eagle 按文件头认，
# 都认不出的落到最后的「电路设计文件」（只给导出指引）。识别函数都在 eng_sniff（只许标准库·只看字节）。
from poc_pharma.shared import eng_sniff as _sn  # noqa: E402 纯标准库

_PCB_EXPORT = "请在设计软件里导出 Gerber（RS-274X）+ 钻孔文件 + BOM（物料清单），或导出 IPC-2581 / ODB++ 再发"
_MECH_EXPORT = "请在原软件里导出 STEP（.step·三维模型），或 DWG / DXF / PDF（二维工程图）再发"
_PCB_MB = float(os.getenv("PCB_MAX_MB", "100"))
_MECH_MB = float(os.getenv("MECH_MAX_MB", "150"))

ODB = register(EngType(
    key="pcb_odb", label="ODB++ 电路板资料", exts=(".tgz", ".zip", ".tar", ".gz"),
    sniff_exts=(".tgz", ".zip", ".tar", ".gz"), sniff=_sn.sniff_odb,
    worker="poc_pharma.shared.pcb_odb", renderer="poc_pharma.shared.pcb_text:render_board",
    max_mb=_PCB_MB, timeout_s=180, mem_mb=2048,
    export_hint="请在设计软件里重新导出 ODB++（打成 .tgz 或 .zip），或导出 Gerber + 钻孔 + BOM 再发",
))

GERBER = register(EngType(
    key="pcb_gerber", label="电路板 Gerber / 钻孔文件",
    exts=_sn.GERBER_EXTS + _sn.GERBER_SNIFF_EXTS + _sn.DRILL_EXTS + _sn.DRILL_SNIFF_EXTS + (".zip",),
    sniff_exts=_sn.GERBER_SNIFF_EXTS + _sn.DRILL_SNIFF_EXTS + (".zip",), sniff=_sn.sniff_gerber_any,
    worker="poc_pharma.shared.pcb_gerber", renderer="poc_pharma.shared.pcb_text:render_gerber",
    max_mb=_PCB_MB, timeout_s=150, mem_mb=2048,
    export_hint="请在设计软件里重新导出整套 Gerber（RS-274X）+ 钻孔文件（Excellon），打成一个 zip 再发",
))

KICAD = register(EngType(
    key="pcb_kicad", label="KiCad 电路设计文件", exts=(".kicad_pcb", ".kicad_sch", ".sch"),
    sniff_exts=(".sch",), sniff=_sn.sniff_kicad,
    worker="poc_pharma.shared.pcb_kicad", renderer="poc_pharma.shared.pcb_text:render_board",
    max_mb=_PCB_MB, timeout_s=150, mem_mb=3072,
    export_hint="请在 KiCad 里导出 Gerber + 钻孔 + BOM，或导出 IPC-2581 / ODB++ 再发",
))

EAGLE = register(EngType(
    key="pcb_eagle", label="Eagle 电路设计文件", exts=(".brd", ".sch"), sniff_exts=(".brd", ".sch"),
    sniff=_sn.sniff_eagle,
    worker="poc_pharma.shared.pcb_eagle", renderer="poc_pharma.shared.pcb_text:render_board",
    max_mb=_PCB_MB, timeout_s=150, mem_mb=3072,
    export_hint="请在 Eagle / Fusion 里导出 Gerber + 钻孔 + BOM 再发",
))

IPC2581 = register(EngType(
    key="pcb_ipc2581", label="IPC-2581 电路板资料", exts=(".xml", ".cvg"), sniff_exts=(".xml",),
    sniff=_sn.sniff_ipc2581,
    worker="poc_pharma.shared.pcb_ipc2581", renderer="poc_pharma.shared.pcb_text:render_board",
    max_mb=_PCB_MB, timeout_s=150, mem_mb=3072,
    export_hint="请在设计软件里重新导出 IPC-2581，或导出 Gerber + 钻孔 + BOM 再发",
))

ALTIUM = register(EngType(
    key="pcb_altium", label="Altium 电路设计文件", exts=(".pcbdoc", ".schdoc"),
    sniff=_sn.sniff_altium,
    worker="poc_pharma.shared.pcb_altium", renderer="poc_pharma.shared.pcb_text:render_board",
    max_mb=_PCB_MB, timeout_s=150, mem_mb=2048,
    export_hint="请在 Altium 里导出 Gerber + 钻孔 + BOM，或导出 IPC-2581 再发",
))

PCB_PRIVATE = register(EngType(
    key="pcb_private", label="电路设计文件",
    exts=(".prjpcb", ".schlib", ".pcblib", ".intlib", ".ddb", ".dsn", ".opj", ".olb", ".dra", ".pcb", ".kicad_pro",
          ".lbr", ".cspcbdoc", ".cmpcbdoc", ".swpcbdoc", ".sch", ".brd"),
    export_hint=_PCB_EXPORT,
    export_hints={
        ".prjpcb": "这是 Altium 工程文件，里面只记了工程有哪些文件——请发电路板 .PcbDoc / 原理图 .SchDoc，"
                   "或在 Altium 里导出 Gerber + 钻孔 + BOM（或 IPC-2581）再发",
        ".kicad_pro": "这是 KiCad 工程设置文件，里面没有元件数据——请发电路板 .kicad_pcb 或原理图 .kicad_sch 再发",
        ".schlib": "这是元件库，不是设计文件——请发电路板或原理图文件，或导出 BOM 再发",
        ".pcblib": "这是封装库，不是设计文件——请发电路板或原理图文件，或导出 BOM 再发",
        ".intlib": "这是集成元件库，不是设计文件——请发电路板或原理图文件，或导出 BOM 再发",
        ".lbr": "这是 Eagle 元件库，不是设计文件——请发电路板 .brd 或原理图 .sch，或导出 BOM 再发",
        ".brd": "Eagle 6.0 以前的老文件请用新版 Eagle / Fusion 打开后另存；KiCad 老版本请用新版 KiCad 打开另存为 .kicad_pcb；"
                "Allegro 等其他软件请导出 Gerber + 钻孔 + BOM（或 IPC-2581 / ODB++）再发",
        ".sch": "Eagle 6.0 以前的老文件请用新版 Eagle / Fusion 打开后另存；其他软件的原理图请导出 BOM（物料清单）或 PDF 再发",
    },
))

STEP = register(EngType(
    key="mech_step", label="STEP 三维模型", exts=(".step", ".stp", ".stpz", ".p21"), sniff=_sn.sniff_step,
    worker="poc_pharma.shared.mech_step", renderer="poc_pharma.shared.mech_text:render_step",
    max_mb=_MECH_MB, timeout_s=240, mem_mb=3072,
    export_hint="请在原软件里重新导出 STEP（AP214 / AP242），或导出 PDF 工程图再发",
))

IGES = register(EngType(
    key="mech_iges", label="IGES 三维模型", exts=(".igs", ".iges"), sniff=_sn.sniff_iges,
    worker="poc_pharma.shared.mech_iges", renderer="poc_pharma.shared.mech_text:render_iges",
    max_mb=_MECH_MB, timeout_s=240, mem_mb=3072,
    export_hint="请在原软件里导出 STEP（.step），或导出 PDF 工程图再发",
))

MESH = register(EngType(
    key="mech_mesh", label="三维网格模型", exts=(".stl", ".obj", ".3mf"), sniff_exts=(".obj",), sniff=_sn.sniff_obj,
    worker="poc_pharma.shared.mech_mesh", renderer="poc_pharma.shared.mech_text:render_mesh",
    max_mb=_MECH_MB, timeout_s=180, mem_mb=3072,
    export_hint="请在原软件里重新导出 STL（二进制）或 3MF 再发；要尺寸公差请导出 STEP 或 PDF 工程图",
))

MECH_PRIVATE = register(EngType(
    key="mech_private", label="三维设计文件",
    exts=(".sldprt", ".sldasm", ".slddrw", ".catpart", ".catproduct", ".catdrawing", ".cgr", ".ipt", ".iam", ".idw",
          ".ipn", ".x_t", ".x_b", ".xmt_txt", ".xmt_bin", ".prt", ".asm", ".drw", ".par", ".psm", ".3dm", ".f3d",
          ".skp", ".sat", ".sab", ".jt"),
    sniff_exts=(".asm", ".drw", ".par", ".psm"), sniff=_sn.sniff_creo_or_ole,
    name_re=r"\.(?:prt|asm|drw)\.\d{1,4}$",
    export_hint=_MECH_EXPORT,
    export_hints={e: "请在原软件里把工程图导出成 DWG / DXF 或 PDF 再发（要三维模型请导出 STEP）"
                  for e in (".slddrw", ".catdrawing", ".idw", ".drw")},
))

FIRMWARE = register(EngType(
    key="fw_hex", label="固件文件", exts=(".hex", ".ihex", ".ihx", ".s19", ".s28", ".s37", ".srec", ".mot"),
    sniff_exts=(".hex", ".mot"), sniff=_sn.sniff_firmware,
    worker="poc_pharma.shared.fw_hex", renderer="poc_pharma.shared.pcb_text:render_firmware",
    max_mb=float(os.getenv("FW_MAX_MB", "64")), timeout_s=60, mem_mb=1024,
    export_hint="固件本身是机器码、没有可读内容——要了解它请发设计说明或源代码",
))


# 建筑模型 IFC：IFC 就是 STEP 物理文件换了一套实体名——复用 STEP 的分词与参数解析（ifc_reader·只用标准库）
IFC = register(EngType(
    key="bim_ifc", label="建筑模型（IFC）", exts=(".ifc",),
    worker="poc_pharma.shared.ifc_reader", renderer="poc_pharma.shared.ifc_reader:render",
    max_mb=float(os.getenv("IFC_MAX_MB", "200")), timeout_s=240, mem_mb=3072,
    export_hint="请在建模软件里重新导出 IFC（IFC2x3 或 IFC4·不要压缩成 ifcZIP），或导出房间明细表 / PDF 再发",
))


__all__ = ["ALTIUM", "CAD", "EAGLE", "FIRMWARE", "GERBER", "IFC", "IGES", "IPC2581", "KICAD", "MECH_PRIVATE", "MESH", "ODB",
           "PCB_PRIVATE", "REASONS", "REGISTRY", "RENDER_MAX_CHARS", "SCHEMA", "STEP", "TOP_N", "EngType", "all_exts",
           "dwg_version", "envelope", "exclusive_exts", "fail", "match", "register", "sniff_cad", "sniffed_exts"]
