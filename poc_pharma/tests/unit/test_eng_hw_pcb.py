# ruff: noqa: N802
"""硬件类工程文件读取·电路板：Gerber / Excellon / 整包 zip、KiCad、Eagle、IPC-2581、ODB++、Altium。

全部用程序现场生成的文件（eng_hw_fixtures·每个生成函数旁写着期望值），每种格式至少一份「期望 vs 实际」计数核对；外加坏
文件 / 超时 / 超大 / zip 炸弹 / 路径穿越 / 链接 / 加密 / 文件数上限都要明确失败、不崩。真实样本（KiCad 官方测试数据、
gerbonara 各家 CAD 的 Gerber 集）在开发机与临时识别镜像里另跑过，不进仓库。
"""
from __future__ import annotations

import dataclasses
import io
import os
import re
import zipfile
from pathlib import Path

import pytest

from poc_pharma.shared import eng_archive as ea
from poc_pharma.shared import eng_files as ef
from poc_pharma.shared import eng_reader
from poc_pharma.shared import eng_runner as er
from poc_pharma.shared import pcb_gerber as pg
from poc_pharma.shared import pcb_text as pt
from poc_pharma.tests.unit import eng_hw_fixtures as fx

ROOT = Path(__file__).resolve().parents[3]


def run(t: ef.EngType, name: str, raw: bytes) -> dict:
    res = er.run_isolated(t, name, raw)
    assert set(res) >= {"ok", "type"}
    return res


def ok(t: ef.EngType, name: str, raw: bytes) -> dict:
    res = run(t, name, raw)
    assert res["ok"] is True, res
    assert res["type"] == t.key and res["schema"] == ef.SCHEMA
    return res["summary"]


# ════════════════ Gerber / Excellon ════════════════
def test_Gerber整包_板框尺寸_层数_孔按孔径分组_期望对实际():
    s = ok(ef.GERBER, "板子.zip", fx.gerber_zip())
    assert s["format"] == "gerber_bundle"
    assert (s["board"]["w"], s["board"]["h"], s["board"]["source"]) == (100.0, 80.0, "x2")     # 圆角矩形·圆弧外扩贴边
    assert (s["copper"], s["copper_source"]) == (4, "x2")
    d = s["drill"]
    assert d["holes"] == 54 and d["files"] == 2 and d["slots"] == 0
    assert d["groups"] == [[0.8, 30, "pth"], [0.3, 20, "via"], [3.2, 4, "npth"]]
    roles = {f["name"]: (f["role"], f["side"]) for f in s["files"]}
    assert roles["board-F_Cu.gbr"] == ("copper", "top") and roles["board-B_SilkS.gbr"] == ("silk", "bottom")
    assert roles["board-Edge_Cuts.gbr"] == ("outline", "") and s["skipped_files"] == 1          # readme.txt 没读


def test_Gerber整包_没有X2属性按文件名推断_作业文件给层数和板厚():
    s = ok(ef.GERBER, "b.zip", fx.gerber_zip(x2=False, with_job=True))
    assert s["board"]["w"] == 100.0 and s["board"]["source"] == "name"
    assert (s["copper"], s["copper_source"], s["thickness"], s["job_size"]) == (4, "job", 1.6, [100.0, 80.0])
    text = pt.render_gerber(s, "b.zip")
    assert "按文件名推断" in text and "制板作业文件" in text


def test_Gerber_英寸单位与省略尾零换算成毫米():
    # FSTAX24Y24：省略尾零 = 只写前面的位、右边补零 → X04 = 04.0000 英寸（X4 会是 40 英寸）
    body = "D10*\nX0Y0D02*\nX04Y0D01*\nX04Y03D01*\nX0Y03D01*\nX0Y0D01*\n"
    raw = b"%FSTAX24Y24*%\n%MOIN*%\n%TF.FileFunction,Profile,NP*%\n%ADD10C,0.01*%\n" + body.encode() + b"M02*\n"
    s = ok(ef.GERBER, "edge.gbr", raw)
    assert (s["board"]["w"], s["board"]["h"]) == (101.6, 76.2)
    assert s["format"] == "gerber" and "单独一个 Gerber 文件" in pt.render_gerber(s, "edge.gbr")


def test_Gerber_板框层画了图框标注_明显比铜层大就不当板子尺寸():
    big = fx.gerber("", body=fx.rounded_rect(-100, -100, 400, 300, 1), x2=False)
    files = {"x.GTL": fx.gerber("", body=fx.copper_body(5, 5, 95, 75), x2=False), "x.GM1": big}
    s = ok(ef.GERBER, "x.zip", fx.zip_bytes(files))
    assert "board" not in s and s["board_suspect"]["w"] == 400.0
    assert s["copper_extent"]["approx"] is True
    assert "不能当板子尺寸" in pt.render_gerber(s, "x.zip")


def test_Excellon_单独钻孔文件_英寸换算_槽孔另计():
    raw = fx.excellon({1: 0.0315, 2: 0.125}, {1: 7, 2: 2}, unit="INCH", slots={1: 3})
    s = ok(ef.GERBER, "board.drl", raw)
    assert s["format"] == "excellon"
    assert s["drill"]["groups"] == [[0.8, 7, ""], [3.175, 2, ""]] and s["drill"]["slot_groups"] == [[0.8, 3, ""]]


def test_Excellon_Allegro刀具只写在注释里也认得():
    raw = (b";LEADER: 12\n;T01 Holesize 1. = 12.000000 Tolerance = +0/-0 PLATED MILS Quantity = 3\n"
           b";T02 Holesize 2. = 125.000000 Tolerance = +0/-0 NON_PLATED MILS Quantity = 1\n%\nG90\nT01\n"
           b"X1000Y1000\nX2000Y1000\nX3000Y1000\nT02\nX5000Y5000\nM30\n")
    s = ok(ef.GERBER, "ncdrill-1-4.drl", raw)
    assert s["drill"]["groups"] == [[0.305, 3, "pth"], [3.175, 1, "npth"]]


def test_同一份钻孔数据两种格式只算一次():
    gerber_drill = fx.gerber("Plated,1,2,PTH", body="D11*\n" + "".join(f"X{fx.c(i)}Y0D03*\n" for i in range(5)))
    files = {"a.drl": fx.excellon({1: 1.0}, {1: 5}), "a.xln": gerber_drill}
    s = ok(ef.GERBER, "dup.zip", fx.zip_bytes(files))
    assert s["drill"]["holes"] == 5 and s["drill_duplicates"] == 1


def test_各家CAD的文件名约定_层用途与面():
    cases = {"x.GTL": ("copper", "top"), "x.GBS": ("mask", "bottom"), "copper_inner_l2.gbr": ("copper", "inner"),
             "IRNASIoTbank1.2.StopBot": ("mask", "bottom"), "IRNASIoTbank1.2.PosiTop": ("silk", "top"),
             "MinnowMax_smc_GAF.art": ("mask", "top"), "paste_sec.art": ("paste", "bottom"),
             "Gerber_BoardOutline.GKO": ("outline", ""), "Symbol-B.fph": ("silk", "bottom"),
             "EtchLayerTop.gdo": ("copper", "top"), "80101_L12_Bottom.gdo": ("copper", "bottom"),
             "board-Edge_Cuts.gbr": ("outline", ""), "board-B.SilkS.gbr": ("silk", "bottom")}
    for nm, want in cases.items():
        r, s, _ly = pg.role_from_name(nm)
        assert (r, s) == want, (nm, r, s)
    assert pg.role_from_x2("Copper,L3,Inr") == ("copper", "inner", 3)
    assert pg.role_from_x2("Soldermask,Bot") == ("mask", "bottom", None)


def test_RS274D老格式与不是Gerber的文件给明确原因():
    assert run(ef.GERBER, "x.gbr", b"X100Y100D01*\nX200Y200D01*\nM02*\n")["reason"] in ("gerber_274d", "not_recognized")
    assert run(ef.GERBER, "x.gbr", b"\x00\x01\x02 not a gerber" * 50)["reason"] == "not_recognized"
    assert run(ef.GERBER, "x.zip", fx.zip_bytes({"a.gbr": b"hello"}))["reason"] == "no_board_files"


# ════════════════ 压缩包安全：炸弹 / 穿越 / 链接 / 加密 / 文件数 ════════════════
def _bomb() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf, zf.open("x.gbr", "w") as fh:
        for _ in range(12):
            fh.write(b"\x00" * (1 << 20))                     # 12MB 零 → 压完约 12KB（压缩比 > 400）
    return buf.getvalue()


def test_zip炸弹_压缩比异常直接拒():
    raw = _bomb()
    assert len(raw) < 100_000
    assert run(ef.GERBER, "bomb.zip", raw)["reason"] == "archive_too_big"


@pytest.mark.parametrize("member", ["../evil.gbr", "/etc/evil.gbr", "C:/evil.gbr", "a/../../evil.gbr"])
def test_zip路径穿越_整包拒读(member):
    raw = fx.zip_bytes({"ok.gbr": fx.gerber("Copper,L1,Top"), member: fx.gerber("Copper,L2,Bot")})
    assert ef.match("x.zip", raw) is ef.GERBER
    assert run(ef.GERBER, "x.zip", raw)["reason"] == "archive_unsafe"


def test_zip符号链接_整包拒读(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.gbr", fx.gerber("Copper,L1,Top"))
        info = zipfile.ZipInfo("link.gbr")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
    assert run(ef.GERBER, "x.zip", buf.getvalue())["reason"] == "archive_unsafe"


def test_zip加了密码_说打不开():
    raw = bytearray(fx.zip_bytes({"a.gbr": fx.gerber("Copper,L1,Top")}, deflate=False))
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):          # 把通用标志位的「加密」位打开
        i = raw.find(sig)
        raw[i + off] |= 0x01
    assert run(ef.GERBER, "x.zip", bytes(raw))["reason"] == "archive_encrypted"


def test_zip文件数上限与中央目录条数上限(monkeypatch, tmp_path):
    files = {f"f{i}.gbr": fx.gerber("Copper,L1,Top") for i in range(30)}
    p = tmp_path / "many.zip"
    p.write_bytes(fx.zip_bytes(files))
    monkeypatch.setattr(ea, "MAX_FILES", 10)
    with pytest.raises(ea.ArchiveError) as e:
        ea.open_zip(str(p))
    assert e.value.reason == "archive_too_many"
    from poc_pharma.shared import eng_sniff as sn
    monkeypatch.setattr(sn, "ZIP_LIST_MAX", 10)
    assert sn.zip_names(p.read_bytes()) == [] and ef.match("many.zip", p.read_bytes()) is None


def test_tar里的链接与包外路径_整包拒读():
    raw = fx.tgz_bytes(fx.odb_files(), symlink="job1/steps/pcb/evil")
    assert run(ef.ODB, "x.tgz", raw)["reason"] == "archive_unsafe"
    raw2 = fx.tgz_bytes({**fx.odb_files(), "../../outside": b"x"})
    assert run(ef.ODB, "x.tgz", raw2)["reason"] == "archive_unsafe"


def test_老式compress的LZW解压_与限量():
    data = b"CMP 0 0.1 0.5 0 N R1 RES10K\n" * 3000 + os.urandom(3000)
    assert ea.unlzw(fx.lzw_compress(data)) == data
    with pytest.raises(ea.ArchiveError):
        ea.unlzw(fx.lzw_compress(data), cap=1000)
    with pytest.raises(ea.ArchiveError):
        ea.unlzw(b"\x1f\x9d\x90" + os.urandom(64))


def test_超时_超大_内存上限都明确失败():
    raw = fx.gerber_zip()
    assert er.run_isolated(ef.GERBER, "b.zip", raw, timeout=0.001)["reason"] == "timeout"
    assert er.run_isolated(dataclasses.replace(ef.GERBER, max_mb=0.001), "b.zip", raw)["reason"] == "too_large"
    fp = b'(footprint "R:R_0603" (layer "F.Cu") (at 1 1) (property "Reference" "R1") (property "Value" "10k"))'
    big = b'(kicad_pcb (version 20221018) ' + fp * 60000 + b")"                 # 约 6MB·展开成嵌套列表要上百 MB
    res = er.run_isolated(dataclasses.replace(ef.KICAD, mem_mb=48), "big.kicad_pcb", big)
    assert res["ok"] is False and res["reason"] in ("too_complex", "parse_failed", "crashed")


# ════════════════ KiCad ════════════════
@pytest.mark.parametrize("v10", [False, True])
def test_KiCad电路板_元件_BOM_层数_外形_网络_孔(v10):
    s = ok(ef.KICAD, "板.kicad_pcb", fx.kicad_pcb(v10=v10))
    assert s["format"] == "kicad_pcb" and s["tool"] == ("KiCad 10.0" if v10 else "KiCad 7.0")
    assert (s["board"]["w"], s["board"]["h"]) == (85.0, 80.0)          # 含转了 90° 的封装里画的外形线
    assert s["copper"] == 4 and s["thickness"] == 1.6
    p = s["parts"]
    assert (p["total"], p["top"], p["bottom"], p["no_bom"], p["no_ref"]) == (17, 16, 1, 1, 1)
    assert s["prefix"] == [["R", 10], ["C", 5], ["U", 1], ["H", 1]]
    assert [(b["value"], b["footprint"], b["qty"], b["refs"]) for b in s["bom"]] == [
        ("10k", "R_0603", 10, "R1~R10"), ("100nF", "C_0402", 5, "C1~C5"), ("STM32", "LQFP-48", 1, "U1")]
    assert (s["nets"], s["nets_unconnected"]) == (3, 1)
    assert s["vias"] == [[0.4, 6]] and s["holes"] == [[0.8, 4, "pth"], [3.2, 1, "npth"]]


def test_KiCad原理图_电源符号不算_多单元只算一个_DNP与不进BOM_子图点名():
    s = ok(ef.KICAD, "主图.kicad_sch", fx.kicad_sch())
    p = s["parts"]
    assert (p["total"], p["bom"], p["no_bom"], p["dnp"], p["power"]) == (7, 5, 1, 1, 2)
    assert s["bom"][0] == {"value": "10k", "footprint": "R_0603", "qty": 3, "refs": "R1~R3", "refs_more": 0}
    assert s["sheets"] == [{"name": "power", "file": "power.kicad_sch"}] and s["net_labels"] == 4
    text = pt.render_board(s, "主图.kicad_sch")
    assert text.startswith("【原理图读取结果】") and "子图" in text and "power.kicad_sch" in text


def test_KiCad5老版原理图_能读():
    raw = fx.kicad_legacy_sch()
    assert ef.match("old.sch", raw) is ef.KICAD
    s = ok(ef.KICAD, "old.sch", raw)
    assert s["format"] == "kicad_sch_legacy"
    assert (s["parts"]["total"], s["parts"]["power"], s["net_labels"]) == (5, 1, 3)
    assert {k for k, _v in s["prefix"]} == {"R", "U", "C"} and s["sheets"][0]["file"] == "sub.sch"


def test_KiCad坏文件不崩():
    assert run(ef.KICAD, "x.kicad_pcb", b"(kicad_pcb (version 2023")["ok"] in (True, False)
    assert run(ef.KICAD, "x.kicad_pcb", b"garbage")["reason"] == "not_recognized"


# ════════════════ Eagle ════════════════
def test_Eagle电路板_层设置_外形圆弧_元件底面_过孔():
    raw = fx.eagle_brd()
    assert ef.match("x.brd", raw) is ef.EAGLE
    s = ok(ef.EAGLE, "x.brd", raw)
    assert (s["board"]["w"], s["board"]["h"], s["copper"]) == (65.0, 30.0, 4)
    p = s["parts"]
    assert (p["total"], p["top"], p["bottom"], p["no_bom"]) == (4, 3, 1, 1)
    assert s["nets"] == 3 and s["vias"] == [[0.4, 5]] and s["holes"] == [[0.9, 2, "pth"], [3.0, 1, "npth"]]


def test_Eagle原理图_没有封装的电源符号不算元件():
    s = ok(ef.EAGLE, "x.sch", fx.eagle_sch())
    assert (s["parts"]["total"], s["parts"]["power"], s["nets"], s["pages"]) == (3, 2, 2, 1)
    assert s["bom"][0]["value"] == "10k" and s["bom"][0]["qty"] == 2


def test_Eagle老二进制格式与KiCad老板_只给导出指引():
    old_eagle = b"\x10\x80\x00\x00" + os.urandom(200)
    for nm, raw in (("x.brd", old_eagle), ("x.sch", old_eagle), ("v.brd", b"PCBNEW-BOARD Version 1 date 2010\n")):
        assert ef.match(nm, raw) is ef.PCB_PRIVATE
        text, notes = eng_reader.read_eng(nm, raw)
        assert text == "" and "读不了" in notes[0] and "Eagle" in notes[0]


# ════════════════ IPC-2581 ════════════════
def test_IPC2581_层叠_外形_元件与BOM_孔():
    raw = fx.ipc2581()
    assert ef.match("制造数据.xml", raw) is ef.IPC2581
    assert ef.match("普通.xml", b"<?xml version='1.0'?><root/>") is None
    s = ok(ef.IPC2581, "制造数据.xml", raw)
    assert (s["board"]["w"], s["board"]["h"], s["copper"], s["thickness"]) == (130.0, 60.0, 6, 1.6)
    assert (s["parts"]["total"], s["parts"]["top"], s["parts"]["bottom"], s["bom_kinds"], s["nets"]) == (5, 4, 1, 3, 4)
    assert s["bom"][0] == {"value": "10k", "footprint": "R0603", "qty": 3, "refs": "R1~R3", "refs_more": 0}
    assert s["holes"] == [[0.3, 3, "via"], [0.9, 2, "pth"], [3.2, 1, "npth"]]


def test_IPC2581_带实体声明的XML直接拒():
    assert run(ef.IPC2581, "x.xml", fx.ipc2581(entity=True))["reason"] == "parse_failed"


# ════════════════ ODB++ ════════════════
@pytest.mark.parametrize("kind", ["tgz", "zip"])
def test_ODB_资料包_元件_层_外形_网络_钻孔(kind):
    raw = fx.tgz_bytes(fx.odb_files()) if kind == "tgz" else fx.zip_bytes(fx.odb_files(compress_bottom=False))
    assert ef.match(f"job.{kind}", raw) is ef.ODB
    s = ok(ef.ODB, f"job.{kind}", raw)
    assert (s["board"]["w"], s["board"]["h"], s["copper"], s["step"]) == (50.8, 38.1, 4, "pcb")   # 不选拼板 panel
    assert (s["parts"]["total"], s["parts"]["top"], s["parts"]["bottom"], s["bom_kinds"], s["nets"]) == (7, 5, 2, 3, 5)
    assert s["bom"][0]["value"] == "10k" and s["bom"][0]["qty"] == 4 and s["bom"][0]["footprint"] == "R0603"
    assert s["holes"] == [[0.508, 6, ""], [3.175, 2, ""]] and s["slots"] == 1
    assert "2 个步骤" in pt.render_board(s, f"job.{kind}")


def test_ODB_zip先给ODB认_不当成Gerber资料包():
    raw = fx.zip_bytes({**fx.odb_files(compress_bottom=False), "job1/x.gbr": fx.gerber("Copper,L1,Top")})
    assert ef.match("job.zip", raw) is ef.ODB


def test_文件名不是常见写法的Gerber资料包_按内容认出来():
    files = {"IRNAS.Top": fx.gerber("", body=fx.copper_body(5, 5, 95, 75), x2=False),          # Target3001：没扩展名
             "IRNAS.Outline": fx.gerber("", body=fx.rounded_rect(0, 0, 100, 80, 5), x2=False),
             "board_L01_Top.gdo": fx.gerber("", body=fx.copper_body(5, 5, 95, 75), x2=False),   # Siemens 后缀
             "ThruHolePlated.ncd": fx.excellon({1: 0.8}, {1: 12})}
    raw = fx.zip_bytes(files)
    assert ef.match("资料.zip", raw) is ef.GERBER
    s = ok(ef.GERBER, "资料.zip", raw)
    assert s["board"]["w"] == 100.0 and s["drill"]["holes"] == 12
    only_odd = fx.zip_bytes({k: v for k, v in files.items() if "." not in k.split(".", 1)[1]})
    assert ef.match("x.zip", only_odd) is ef.GERBER                                         # 只靠内容


def test_普通压缩包不当成工程文件():
    web = fx.zip_bytes({"index.html": b"<html></html>", "a.js": b"1"})
    docs = fx.zip_bytes({"a.docx": b"x", "b.pdf": b"y"})
    assert ef.match("site.zip", web) is None and ef.match("docs.zip", docs) is None
    assert ef.match("x.tgz", fx.tgz_bytes({"a/b.txt": b"hi"})) is None


# ════════════════ Altium ════════════════
def test_Altium电路板_元件_层叠链表_板框圆弧_网络():
    pytest.importorskip("olefile")
    s = ok(ef.ALTIUM, "板.PcbDoc", fx.altium_pcbdoc())
    assert (s["board"]["w"], s["board"]["h"]) == (52.5, 25.0)
    assert (s["copper"], s["copper_names"]) == (3, ["Top Layer", "Internal Plane 1", "Bottom Layer"])
    p = s["parts"]
    assert (p["total"], p["top"], p["bottom"], p["no_bom"], s["bom_kinds"], s["nets"]) == (11, 8, 3, 1, 3, 4)
    text = pt.render_board(s, "板.PcbDoc")
    assert "不存阻值、容值" in text and "过孔与焊盘钻孔存在二进制对象里" in text


def test_Altium原理图_位号归属_值引用参数_封装_多部件只算一个():
    pytest.importorskip("olefile")
    s = ok(ef.ALTIUM, "图.SchDoc", fx.altium_schdoc())
    assert (s["parts"]["total"], s["parts"]["bom"], s["parts"]["no_bom"]) == (5, 4, 1)
    assert [(b["value"], b["footprint"], b["qty"], b["refs"]) for b in s["bom"]] == [
        ("4.7k", "RESC1005", 2, "R1、R2"), ("1k", "RESC1005", 1, "R3"), ("LM358", "SOIC8", 1, "U1")]
    assert (s["net_labels"], s["power_ports"]) == (4, 2)


def test_Altium_不是OLE或没有元件数据_工程文件与库只给指引():
    pytest.importorskip("olefile")
    assert run(ef.ALTIUM, "x.PcbDoc", b"not ole at all" * 10)["reason"] == "not_recognized"
    empty = fx.ole_file({"Other/Data": b"\x00" * 5000})
    assert run(ef.ALTIUM, "x.PcbDoc", empty)["reason"] == "altium_no_data"
    for nm in ("x.PrjPcb", "x.SchLib", "x.CSPcbDoc"):
        assert ef.match(nm) is ef.PCB_PRIVATE
        _t, notes = eng_reader.read_eng(nm, b"[Design]\n")
        assert "读不了" in notes[0]


# ════════════════ 主服务侧：渲染 / 话术 / 入口 ════════════════
def test_渲染_文件里的字不能冒充摘要结构():
    s = ok(ef.KICAD, "a.kicad_pcb", fx.kicad_pcb())
    text = pt.render_board(s, "a.kicad_pcb")
    assert "【系统】" not in text and "[系统]" in text and "<b>" not in text
    assert text.startswith("【电路板读取结果】") and "85 × 80 毫米" in text and "R 10（一般是电阻）" in text


@pytest.mark.parametrize("t", [ef.GERBER, ef.KICAD, ef.EAGLE, ef.IPC2581, ef.ODB, ef.ALTIUM, ef.PCB_PRIVATE])
@pytest.mark.parametrize("reason", sorted(ef.REASONS))
def test_失败话术_客户可见面不露技术词(t, reason):
    note = eng_reader.failure_note(t, "x.zip", reason, "60")
    assert "读不了" in note and "再发" in note
    assert not re.search(r"(?i)olefile|numpy|python|kbvision|token|claude|anthropic|exception|traceback|subprocess", note)


def test_渲染文字不点名开源组件与内部服务():
    texts = [pt.render_gerber(ok(ef.GERBER, "b.zip", fx.gerber_zip()), "b.zip"),
             pt.render_board(ok(ef.IPC2581, "i.xml", fx.ipc2581()), "i.xml"),
             pt.render_board(ok(ef.ODB, "o.tgz", fx.tgz_bytes(fx.odb_files())), "o.tgz")]
    for text in texts:
        assert not re.search(r"(?i)olefile|numpy|kbvision|token|python|claude|subprocess", text)


def _fake_fetch(monkeypatch):
    monkeypatch.setattr(eng_reader, "fetch", lambda t, n, r, timeout=None: er.run_isolated(t, n, r))


def test_统一读取层_五入口同一套_zip资料包整体读(monkeypatch):
    from poc_pharma.feishu.ingest import extract_document_text
    _fake_fetch(monkeypatch)
    text, notes = extract_document_text("发板资料.zip", fx.gerber_zip())
    assert "【电路板 Gerber / 钻孔读取结果】" in text and "100 × 80 毫米" in text and notes == []
    text, _n = extract_document_text("板.kicad_pcb", fx.kicad_pcb())
    assert "元件：共 17 个" in text
    text, _n = extract_document_text("普通.xml", b"<?xml version='1.0'?><a>hello</a>")
    assert "hello" in text                                            # 普通 XML 照旧按文本读


def test_对话中枢_mime报成图片的Gerber也按工程文件读(monkeypatch):
    import asyncio

    from poc_pharma.shared import dashboard_ingest as di
    _fake_fetch(monkeypatch)
    item = asyncio.run(di._ingest_upload_inner("top.gbr", fx.gerber("Copper,L1,Top"), "image/x-gerber"))
    assert item["kind"] == "file" and "Gerber" in item["derived"]


def test_格式表_知识库收件_共用扩展名也放行():
    import poc_pharma.dashboard_api as da
    from poc_pharma.shared import media_reader as mr
    for e in (".gbr", ".gtl", ".drl", ".kicad_pcb", ".kicad_sch", ".pcbdoc", ".schdoc", ".cvg"):
        assert e in mr.ENG_EXTS and mr.kind_of("x" + e) == "eng", e
    for e in (".sch", ".brd", ".xml", ".zip", ".tgz", ".hex", ".obj", ".asm"):
        assert e in da._KB_UPLOAD_EXTS, e
        assert e not in mr.ENG_EXTS, e                                # 共用扩展名：读的时候看文件头


def test_知识库上传_电路板资料包当一份资料不拆开():
    src = (ROOT / "poc_pharma/dashboard_api.py").read_text(encoding="utf-8")
    body = src.split("async def kb_upload(", 1)[1].split("\n@router", 1)[0]
    assert "_er.is_eng(name, raw)" in body and body.index("_er.is_eng(name, raw)") < body.index("_expand_zip(name, raw, cap)")


def test_电路板资料包读不了时_不进后台渲染看图():
    from poc_pharma.shared import kb_vision
    assert kb_vision.plan("发板.zip", fx.gerber_zip(), "") == ""
    assert kb_vision.plan("job.zip", fx.zip_bytes(fx.odb_files(compress_bottom=False)), "") == ""
    web = fx.zip_bytes({"index.html": b"<html><canvas></canvas></html>", "a.js": b"draw()"})
    assert kb_vision.plan("site.zip", web, "") == "render"              # 网页项目照旧


def test_两个壳的知识库上传框_同一行都收电路板扩展名():
    lines = []
    for f in ("frontend/src/ModuleDetail.tsx", "frontend/src/LiquidModules.tsx"):
        src = (ROOT / f).read_text(encoding="utf-8")
        line = next(ln for ln in src.splitlines() if "ref={kbFileRef}" in ln)
        lines.append(line.strip())
        for e in (".gbr", ".drl", ".kicad_pcb", ".kicad_sch", ".brd", ".pcbdoc", ".schdoc", ".tgz", ".xml"):
            assert e + "," in line, (f, e)
    assert lines[0] == lines[1]


# ════════════════ 安全与供应链锁 ════════════════
_WORKERS = ("pcb_gerber", "pcb_kicad", "pcb_eagle", "pcb_ipc2581", "pcb_odb", "pcb_altium", "pcb_common", "eng_archive",
            "fw_hex", "mech_step", "mech_iges", "mech_mesh")


def test_解析器只在识别容器里_主服务侧不import():
    imp = re.compile(r"^\s*(?:from\s+[\w.]+\s+import\s+[^\n]*\b(?:" + "|".join(_WORKERS) + r")\b|import\s+[\w.]*(?:"
                     + "|".join(_WORKERS) + r")\b)", re.M)
    for f in ("poc_pharma/shared/pcb_text.py", "poc_pharma/shared/mech_text.py", "poc_pharma/shared/eng_reader.py",
              "poc_pharma/shared/eng_files.py", "poc_pharma/shared/eng_sniff.py", "poc_pharma/feishu/ingest.py",
              "poc_pharma/shared/dashboard_ingest.py", "poc_pharma/shared/media_reader.py", "poc_pharma/main.py",
              "poc_pharma/dashboard_api.py"):
        assert not imp.search((ROOT / f).read_text(encoding="utf-8")), f
    for m in ("pcb_gerber", "pcb_kicad", "pcb_eagle", "pcb_ipc2581", "pcb_odb", "pcb_altium", "fw_hex", "mech_step",
              "mech_iges", "mech_mesh"):
        src = (ROOT / f"poc_pharma/shared/{m}.py").read_text(encoding="utf-8")
        assert "eng_runner.child_main(sys.argv[1:], process_file)" in src and "def available()" in src, m
        assert re.findall(r'fail\("(\w+)"', src) == [c for c in re.findall(r'fail\("(\w+)"', src) if c in ef.REASONS], m


def test_olefile只在pcb_altium里懒加载():
    pat = re.compile(r"^\s*(?:import|from)\s+olefile\b", re.M)
    hits = [str(p.relative_to(ROOT)) for p in (ROOT / "poc_pharma").rglob("*.py")
            if "tests" not in p.parts and pat.search(p.read_text(encoding="utf-8", errors="ignore"))]
    assert hits == ["poc_pharma/shared/pcb_altium.py"]
    top = (ROOT / "poc_pharma/shared/pcb_altium.py").read_text(encoding="utf-8").split("\nVERSION = ", 1)[0]
    assert not pat.search(top)


def test_识别函数与登记表只许标准库():
    for f in ("poc_pharma/shared/eng_sniff.py", "poc_pharma/shared/eng_archive.py", "poc_pharma/shared/pcb_common.py"):
        src = (ROOT / f).read_text(encoding="utf-8")
        mods = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", src, re.M)
        assert all(m.split(".")[0] in {"__future__", "io", "re", "struct", "zipfile", "zlib", "gzip", "os", "tarfile",
                                       "collections", "math", "xml", "typing", "poc_pharma"} for m in mods), (f, mods)


def test_依赖锁_olefile只进识别镜像_开发与CI同版本():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import pin_requirements as pr
    eng = {p.name: p.version for p in pr.parse_pins(ROOT / "deps/eng.txt")}
    assert eng == {"olefile": "0.47"}
    for f in ("requirements-dev.txt", "poc_pharma/requirements.txt"):
        pins = {p.name: p.version for p in pr.parse_pins(ROOT / f, allow_includes=True)}
        assert pins.get("olefile") == "0.47", f
    assert "olefile" not in {p.name for p in pr.parse_pins(ROOT / "requirements.txt")}      # 主镜像不带
    assert any(s.out == "deps/eng.lock" for s in pr.LOCKS)
    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert df.count("source=deps/eng.lock") == 1 and "-r /tmp/deps/eng.lock" in df
    stage = [s.split("\n", 1)[0] for s in re.split(r"\nFROM ", df) if "source=deps/eng.lock" in s]
    assert stage == ["rtdeps AS kbvision_deps"]


def test_识别服务接口_硬件类走同一个端点(monkeypatch):
    import base64

    from fastapi.testclient import TestClient

    from poc_pharma.shared import kb_vision_server as srv
    c = TestClient(srv.app)
    b64 = base64.b64encode(fx.gerber_zip()).decode()
    r = c.post("/v1/eng/summarize", json={"type": "pcb_gerber", "name": "b.zip", "data_b64": b64})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["summary"]["board"]["w"] == 100.0
    h = c.get("/health").json()["eng"]
    assert h["pcb_gerber"] is True and h["pcb_kicad"] is True and "pcb_private" not in h
