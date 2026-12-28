"""计算沙箱·受信提取（固定代码·不是 AI 写的·在上锁的子进程里跑·先于用户代码）。

把本次输入里的文字抽出来交给 main 扫受管制名（设计文档 6.1）——这样「输入里有受管制名」这件事不依赖用户代码有没有把它打印出来。
认：表格 / 文本（csv tsv txt json md·编码自动认：UTF-8 / UTF-16 / GBK / Big5）、Excel（xlsx xlsm·全部单元格与表名；
老版 xls、xlsb、ods 经 python_calamine）、Office 文档（docx pptx·XML 里的文字·含表格）、
CAD（DXF·DWG 先转 DXF：单行 / 多行文字、属性、图层名、图块名）、PDF（每页文字）。其它（图片等）不提取。
输出（stdout·一行 JSON）：{"texts": [...], "failed": [读失败的文件名], "truncated": [只读了一部分的文件名]}·总量封顶 2MB。
「只读了一部分」= 撞到单份 / 总量上限、PDF 超过 200 页、压缩包条目太多或太大被跳过、个别页 / 实体读出错：
main 拿到它就按「失败即拦」处理（没读全就不能断定里面没有受管制名）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import zipfile

CAP_ONE = 200_000
CAP_ALL = 1_800_000
DWG2DXF = os.environ.get("LUCIA_DWG2DXF", "/opt/libredwg/bin/dwg2dxf")
WORK = os.environ.get("LUCIA_WORK", "/work")
_TAG = re.compile(r"<[^>]+>")


class _Partial:
    """当前文件只读了一部分（各读取函数遇到上限 / 跳过 / 局部出错时置位）。"""

    def __init__(self) -> None:
        self.hit = False

    def mark(self) -> None:
        self.hit = True


_P = _Partial()


def _cap(text: str) -> str:
    if len(text) > CAP_ONE:
        _P.mark()
    return text[:CAP_ONE]


def _text_file(p: str) -> str:
    with open(p, "rb") as fh:
        raw = fh.read(CAP_ONE * 4)
        if fh.read(1):
            _P.mark()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _cap(raw.decode("utf-16", "replace"))
    try:
        return _cap(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        pass
    # 不是 UTF-8：GB18030（GBK 的超集）几乎什么字节都解得开，Big5 文件也会被它「解」成乱码——这里是给受管制名扫描用的，
    # 宁可多扫：GB18030 一份 + charset_normalizer 认出的另一种编码（如 Big5）一份，两份都交出去
    outs: list[str] = []
    try:
        outs.append(raw.decode("gb18030"))
    except UnicodeDecodeError:
        pass
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(raw[:400_000]).best()
        enc = str(best.encoding).lower() if best is not None and best.encoding else ""
        if enc and enc.replace("_", "") not in ("gb18030", "gbk", "gb2312"):
            outs.append(raw.decode(enc, "replace"))
    except (ImportError, LookupError):
        pass
    return _cap("\n".join(outs) if outs else raw.decode("utf-8", "replace"))


def _xlsx(p: str) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
    out: list[str] = []
    n = 0
    for ws in wb.worksheets:
        out.append(str(ws.title))
        for row in ws.iter_rows(values_only=True):
            for v in row:
                if v is not None:
                    out.append(str(v))
                    n += len(out[-1])
            if n > CAP_ONE:
                _P.mark()
                break
    return _cap("\n".join(out))


def _calamine(p: str) -> str:
    """老版 xls / xlsb / ods：全部工作表名与单元格文字。"""
    from python_calamine import CalamineWorkbook
    wb = CalamineWorkbook.from_path(p)
    out: list[str] = []
    n = 0
    for name in wb.sheet_names:
        out.append(str(name))
        try:
            rows = wb.get_sheet_by_name(name).to_python()
        except Exception:  # noqa: BLE001
            _P.mark()
            continue
        for row in rows:
            for v in row:
                if v not in (None, ""):
                    out.append(str(v))
                    n += len(out[-1])
            if n > CAP_ONE:
                _P.mark()
                break
        if n > CAP_ONE:
            break
    return _cap("\n".join(out))


def _ooxml(p: str) -> str:
    out: list[str] = []
    with zipfile.ZipFile(p) as z:
        infos = z.infolist()
        if len(infos) > 2000:
            _P.mark()
        for info in infos[:2000]:
            if not info.filename.endswith(".xml"):
                continue
            if info.file_size > 20 * 1024 * 1024:
                _P.mark()
                continue
            out.append(_TAG.sub(" ", z.read(info).decode("utf-8", "replace")))
            if sum(len(x) for x in out) > CAP_ONE:
                _P.mark()
                break
    return _cap(" ".join(" ".join(out).split()))


def _dxf(p: str) -> str:
    from ezdxf import recover
    doc, _aud = recover.readfile(p)
    out: list[str] = [str(x.dxf.name) for x in doc.layers]
    out += [str(b.name) for b in doc.blocks]
    layouts = [doc.modelspace(), *[lay for lay in doc.layouts if lay.name != "Model"], *doc.blocks]
    for lay in layouts:
        for e in lay:
            t = e.dxftype()
            try:
                if t in ("TEXT", "ATTRIB", "ATTDEF"):
                    out.append(str(e.dxf.text))
                elif t == "MTEXT":
                    out.append(str(e.plain_text()))
                elif t == "INSERT":
                    out += [str(a.dxf.text) for a in e.attribs]
                elif t == "DIMENSION" and e.dxf.hasattr("text"):
                    out.append(str(e.dxf.text))
            except Exception:  # noqa: BLE001
                _P.mark()
                continue
        if sum(len(x) for x in out) > CAP_ONE:
            _P.mark()
            break
    return _cap("\n".join(out))


def _dwg(p: str) -> str:
    os.makedirs(os.path.join(WORK, "tmp"), exist_ok=True)
    out = os.path.join(WORK, "tmp", "extract_" + os.path.basename(p) + ".dxf")
    r = subprocess.run([DWG2DXF, "-y", "-o", out, p], stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=25, check=False)
    if r.returncode != 0 or not os.path.isfile(out):
        raise RuntimeError("dwg2dxf failed")
    try:
        return _dxf(out)
    finally:
        try:
            os.unlink(out)
        except OSError:
            pass


def _pdf(p: str) -> str:
    from pypdf import PdfReader
    rd = PdfReader(p)
    out: list[str] = []
    if len(rd.pages) > 200:
        _P.mark()
    for page in rd.pages[:200]:
        try:
            out.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001
            _P.mark()
            continue
        if sum(len(x) for x in out) > CAP_ONE:
            _P.mark()
            break
    return _cap("\n".join(out))


HANDLERS = {".csv": _text_file, ".tsv": _text_file, ".txt": _text_file, ".json": _text_file, ".md": _text_file,
            ".xlsx": _xlsx, ".xlsm": _xlsx, ".xls": _calamine, ".xlsb": _calamine, ".ods": _calamine,
            ".docx": _ooxml, ".pptx": _ooxml, ".dxf": _dxf, ".dwg": _dwg, ".pdf": _pdf}


def main() -> int:
    d = sys.argv[1] if len(sys.argv) > 1 else os.path.join(WORK, "in")
    texts: list[str] = []
    failed: list[str] = []
    truncated: list[str] = []
    total = 0
    for name in sorted(os.listdir(d)):
        fn = HANDLERS.get(os.path.splitext(name)[1].lower())
        texts.append(name)                   # 文件名本身也扫
        if fn is None:
            continue
        _P.hit = False
        try:
            t = fn(os.path.join(d, name))
        except Exception:  # noqa: BLE001
            failed.append(name)
            continue
        if len(t) > max(0, CAP_ALL - total):
            _P.mark()
        t = t[: max(0, CAP_ALL - total)]
        total += len(t)
        texts.append(t)
        if _P.hit:
            truncated.append(name)
    sys.stdout.write(json.dumps({"texts": texts, "failed": failed, "truncated": truncated}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
