"""计算沙箱原型·造测试输入（宿主机上用项目虚拟环境跑·受信代码）：

  plan.dxf   假的楼层平面：12 个房间（ROOM 图层闭合多段线 + ROOM_NAME 图层房间名文字），
             R1 标注 3 种写法混着放（单行文字 "R1"、多行文字 "R1"、名为 R1 的图块插入），每间 0~9 个；
             另放几个干扰项（"R10"、"R1A"、别的图层上的 "R1"）——检验的是代码能不能按规则精确计数。
  sales.csv  5 万行销售明细（日期 / 区域 / 产品 / 品类 / 数量 / 单价），其中「管制品A」属于受管制品类——
             检验表格逐格扫价格红线（guard_demo.py）。
  truth.json 正确答案（每个房间 R1 数），给 job_cad 的结果对账。

用法：.venv/bin/python scripts/sandbox_poc/make_fixtures.py <输出目录>
"""
from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

import ezdxf


def make_plan(out: Path) -> dict[str, int]:
    rnd = random.Random(1107)
    doc = ezdxf.new("R2018")
    for layer in ("ROOM", "ROOM_NAME", "ANNO", "FURN"):
        doc.layers.add(layer)
    blk = doc.blocks.new("R1")
    blk.add_circle((0, 0), 0.15, dxfattribs={"layer": "0"})
    msp = doc.modelspace()
    truth: dict[str, int] = {}
    names = ["会议室", "前台", "财务室", "总经理室", "茶水间", "仓库", "机房", "档案室", "培训室", "接待室", "研发一室",
             "研发二室"]
    for i, nm in enumerate(names):
        x0, y0 = (i % 4) * 10.0, (i // 4) * 8.0
        msp.add_lwpolyline([(x0, y0), (x0 + 9.6, y0), (x0 + 9.6, y0 + 7.6), (x0, y0 + 7.6)], close=True,
                           dxfattribs={"layer": "ROOM"})
        msp.add_text(nm, height=0.5, dxfattribs={"layer": "ROOM_NAME"}).set_placement((x0 + 4.0, y0 + 3.6))
        n = rnd.randint(0, 9)
        truth[nm] = n
        for k in range(n):
            px, py = x0 + rnd.uniform(0.5, 9.0), y0 + rnd.uniform(0.5, 7.0)
            kind = k % 3
            if kind == 0:
                msp.add_text("R1", height=0.3, dxfattribs={"layer": "ANNO"}).set_placement((px, py))
            elif kind == 1:
                msp.add_mtext("R1", dxfattribs={"layer": "ANNO", "char_height": 0.3, "insert": (px, py)})
            else:
                msp.add_blockref("R1", (px, py), dxfattribs={"layer": "ANNO"})
        # 干扰项：不该算进去
        msp.add_text("R10", height=0.3, dxfattribs={"layer": "ANNO"}).set_placement((x0 + 1, y0 + 1))
        msp.add_text("R1A", height=0.3, dxfattribs={"layer": "ANNO"}).set_placement((x0 + 2, y0 + 1))
        msp.add_text("R1", height=0.3, dxfattribs={"layer": "FURN"}).set_placement((x0 + 3, y0 + 1))
    doc.saveas(out / "plan.dxf")
    return truth


def make_sales(out: Path, n: int = 50_000) -> None:
    rnd = random.Random(7)
    prods = [("维C泡腾片", "保健品", 39.0), ("护手霜", "日化", 25.0), ("管制品A", "受管制品类", 128.0),
             ("退热贴", "家庭常备", 18.0), ("口罩", "家庭常备", 2.5)]
    with open(out / "sales.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["日期", "区域", "产品", "品类", "数量", "单价"])
        for i in range(n):
            p = rnd.choice(prods)
            w.writerow([f"2026-{1 + i % 10:02d}-{1 + i % 28:02d}", rnd.choice(["华东", "华南", "华北", "西南"]), p[0], p[1],
                        rnd.randint(1, 50), p[2]])


if __name__ == "__main__":
    d = Path(sys.argv[1])
    d.mkdir(parents=True, exist_ok=True)
    t = make_plan(d)
    make_sales(d)
    (d / "truth.json").write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
    print("fixtures ok", d, "R1 total", sum(t.values()))
