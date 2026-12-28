"""计算沙箱·结果解读（main 侧受信代码·只做纯计算、不碰网络与数据库）。

- `parse_protocol`：把程序打印的协议行（LUCIA_ERR / WARN / CHECK / USED·模板与算法都可以打）从给同事看的文字里拿出来，
  变成结构化信息；协议行之外的文字原样留下。协议行是**数据**：任何程序都能打印，所以只有出厂模板（程序指纹对得上）
  打的 CHECK 才算「模板自检」，其余一律只当参考。
后续各项在这里继续加：怎么算的（20）/ 合计自检（21）/ 和上次比（22）/ 算错说人话（42）。
"""
from __future__ import annotations

import json
import re
from typing import Any

_PROTO = re.compile(r"^(LUCIA_(?:ERR|WARN|CHECK|USED)) (\{.*\})\s*$")
_KINDS = ("ERR", "WARN", "CHECK", "USED")
MAX_PER_KIND = 20


def parse_protocol(stdout: str) -> tuple[str, dict[str, list[dict[str, Any]]]]:
    """→ (去掉协议行之后的文字, {ERR/WARN/CHECK/USED: [对象…]})。解析不了的行原样留在文字里。"""
    keep: list[str] = []
    got: dict[str, list[dict[str, Any]]] = {k: [] for k in _KINDS}
    for line in (stdout or "").splitlines():
        m = _PROTO.match(line)
        if m:
            try:
                obj = json.loads(m.group(2))
            except ValueError:
                obj = None
            kind = m.group(1)[len("LUCIA_"):]
            if isinstance(obj, dict) and len(got[kind]) < MAX_PER_KIND:
                got[kind].append(obj)
                continue
        keep.append(line)
    return "\n".join(keep), got


def used_cols(proto: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """模板打的 LUCIA_USED（实际认到的列 / 参数）；没有 → {}。值只留短文字 / 数字 / 短列表。"""
    for u in proto.get("USED") or []:
        cols = u.get("cols")
        if isinstance(cols, dict):
            out: dict[str, Any] = {}
            for k, v in list(cols.items())[:20]:
                if isinstance(v, (str, int, float, bool)) or v is None:
                    out[str(k)[:40]] = v if not isinstance(v, str) else v[:120]
                elif isinstance(v, list):
                    out[str(k)[:40]] = [str(x)[:60] for x in v[:12]]
            return out
    return {}


# ── 模板 / 算法自己报的错（LUCIA_ERR）→ 人话（扩到程序报错）────────────────────
ROLE_CN = {"customer": "客户", "date": "日期", "amount": "金额", "item": "项目", "value": "数值", "qty": "数量",
           "unit_value": "单价", "stock": "当前库存", "group": "分组", "revenue": "销售额", "cost": "成本",
           "unit_price": "单价", "unit_cost": "单位成本", "stage": "阶段", "count": "数量", "paid": "已收金额"}


def _cols_text(have: Any) -> str:
    if not isinstance(have, list) or not have:
        return "（没读到列名）"
    return "、".join(f"「{str(c)[:40]}」" for c in have[:30])


def err_text(proto: dict[str, list[dict[str, Any]]], lang: str = "zh") -> str:
    """模板报的第一条错 → 一段人话（中文·给同事转述；同事按用户的语言回）。认不出 → 空串。"""
    errs = proto.get("ERR") or []
    if not errs:
        return ""
    e = errs[0]
    kind = str(e.get("kind") or "")
    f = str(e.get("file") or "")[:80]
    role = str(e.get("role") or "")
    role_cn = ROLE_CN.get(role, role)
    if kind == "col_missing":
        return (f"表里没有「{str(e.get('col') or '')[:40]}」这一列。现有的列：{_cols_text(e.get('have'))}。"
                f"请问{role_cn}对应的是哪一列？（列名要和表头一字不差）")
    if kind == "col_unknown":
        return (f"认不出哪一列是{role_cn}。现有的列：{_cols_text(e.get('have'))}。"
                f"请在 params 里指定，例如 {role}=列名；或者请用户告诉你哪一列是{role_cn}。")
    if kind == "no_input":
        return "没有拿到数据文件：请在 inputs 里给 upload:latest（上传的表格）或 data:序号。"
    if kind == "bad_excel":
        return (f"「{f}」打不开：可能不是真正的 xlsx（比如老版 .xls 改了后缀，或文件损坏）。"
                "请用户在 Excel 里「另存为」.xlsx 或 CSV 再传一次。")
    if kind == "bad_type":
        return f"预置模板只认表格（csv / xlsx）或本轮查出的数据；「{f}」不是表格。"
    if kind == "encoding":
        return f"「{f}」的文字编码认不出来。请用户在 Excel 里「另存为 → CSV UTF-8」再传一次。"
    if kind == "no_rows":
        return "表里没有一行能用的数据（要用的那几列全是空的，或者不是数字 / 日期）。请核对列选得对不对。"
    if kind == "bad_param":
        return (f"参数 {str(e.get('name') or '')[:30]} 的值「{str(e.get('value') or '')[:30]}」不对"
                "（日期写成 2026-11-01 这种格式）。")
    return ""


# ── 合计自检（只对能和系统数据对上的做）────────────────────────────────────
import math  # noqa: E402

_SUFFIX = re.compile(r"(合计|总计|总额|求和|之和|小计|汇总|sum|total|subtotal|jumlah)", re.I)
_TOTAL_ROW = re.compile(r"^\s*(合计|总计|小计|总额|汇总|total|grand total|subtotal|sum|jumlah|jumlah besar)\s*[:：]?\s*$", re.I)
_NUMSTR = re.compile(r"^\s*[-+]?[¥￥$€]?\s*\d[\d,]*(?:\.\d+)?\s*$")
TOL = 0.005


def _norm_col(s: Any) -> str:
    return _SUFFIX.sub("", re.sub(r"[\s_\-（）()]", "", str(s or "").lower()))


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return None if isinstance(v, float) and (math.isnan(v) or math.isinf(v)) else float(v)
    if isinstance(v, str) and _NUMSTR.match(v):
        try:
            return float(re.sub(r"[,¥￥$€\s]", "", v))
        except ValueError:
            return None
    return None


def json_rows(obj: Any, depth: int = 0) -> list[dict[str, Any]]:
    """工具结果里第一张「一列表的字典」= 系统数据行（与模板读 data:n 同口径）。"""
    if depth > 4:
        return []
    if isinstance(obj, list):
        return obj if obj and all(isinstance(x, dict) for x in obj[:50]) else []
    if isinstance(obj, dict):
        for v in obj.values():
            got = json_rows(v, depth + 1)
            if got:
                return got
    return []


def data_totals(raw: bytes) -> tuple[dict[str, float], int]:
    """系统数据（data:n 的 JSON）→ ({数字列: 合计}, 行数)。一列里过半是数字才算数字列。"""
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}, 0
    rows = json_rows(obj.get("result") if isinstance(obj, dict) and "result" in obj else obj)
    sums: dict[str, float] = {}
    hits: dict[str, int] = {}
    for r in rows:
        for k, v in r.items():
            x = _num(v)
            if x is not None:
                sums[str(k)] = sums.get(str(k), 0.0) + x
                hits[str(k)] = hits.get(str(k), 0) + 1
    n = len(rows)
    return {k: v for k, v in sums.items() if n and hits[k] * 2 > n}, n


def table_totals(t: dict[str, Any]) -> dict[str, tuple[float, bool]]:
    """结果表 → {列名: (合计, 这一列有没有被置空的格)}；合计 / 小计行不算进去。"""
    cols = list(t.get("columns") or [])
    out: dict[str, tuple[float, bool]] = {}
    for j, c in enumerate(cols):
        tot, nums, hidden, n = 0.0, 0, False, 0
        for r in t.get("rows") or []:
            if r and isinstance(r[0], str) and _TOTAL_ROW.match(r[0]):
                continue
            v = r[j] if j < len(r) else None
            n += 1
            if v is None:
                hidden = True
                continue
            x = _num(v)
            if x is not None:
                tot += x
                nums += 1
        if nums and nums * 2 >= n:
            out[str(c)] = (tot, hidden)
    return out


def _fmt(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".") if abs(x) < 1e15 else str(x)


def self_check(datas: list[dict[str, Any]], tables: list[tuple[str, dict[str, Any]]],
               proto: dict[str, list[dict[str, Any]]], *, trusted_template: bool, filtered: bool,
               rx: bool) -> list[dict[str, Any]]:
    """→ 核对结果列表 {kind, ok, text, diff_pct}：
    - template：出厂模板自己报的核对（程序指纹对得上才算）；
    - system：结果表某一列合计 vs 本轮系统数据（data:n）里同名列合计——程序有筛选 / 取前几 / 去重时不比（本来就该不一样）；
      这一列有受管制品被置空的格时不比（合计本来就不全）；
    - 受管制品类涉及时只说「对得上 / 差百分之几」，不写金额数字。"""
    out: list[dict[str, Any]] = []
    for c in (proto.get("CHECK") or [])[:6]:
        if not trusted_template:
            continue
        ok = bool(c.get("ok"))
        what = str(c.get("what") or "")[:40]
        out.append({"kind": "template", "ok": ok, "what": what,
                    "text": ("模板自检：各部分加起来等于输入合计，对得上。" if ok else
                             "模板自检没对上：各部分加起来和输入合计不一样，结果可能有问题，请核对输入数据。")})
    if filtered or not datas or not tables:
        return out
    for d in datas:
        totals, n_in = data_totals(d["raw"])
        if not totals:
            continue
        for stem, t in tables:
            tt = table_totals(t)
            for col, (tot, hidden) in tt.items():
                if hidden:
                    continue
                key = _norm_col(col)
                src = next((k for k in totals if _norm_col(k) == key and key), None)
                if src is None:
                    continue
                exp = totals[src]
                diff = tot - exp
                ok = abs(diff) <= max(0.01, abs(exp) * TOL)
                pct = (diff / abs(exp) * 100) if exp else 0.0
                label = str(d.get("label") or f"data:{d.get('n')}")
                if ok:
                    text = f"合计自检：结果表「{stem}」的「{col}」合计和系统数据（{label}）里「{src}」合计对得上。"
                elif rx:
                    text = (f"合计自检没对上：结果表「{stem}」的「{col}」合计和系统数据（{label}）里「{src}」合计差 {pct:+.1f}%"
                            "——可能有行被漏掉或重复计算，请核对。")
                else:
                    text = (f"合计自检没对上：结果表「{stem}」的「{col}」合计 {_fmt(tot)}，系统数据（{label}）里「{src}」合计 "
                            f"{_fmt(exp)}，差 {_fmt(diff)}（{pct:+.1f}%）——可能有行被漏掉或重复计算，请核对。")
                out.append({"kind": "system", "ok": ok, "what": f"{stem}/{col}"[:60], "text": text,
                            "diff_pct": round(pct, 2), "rows_in": n_in})
                if len(out) >= 8:
                    return out
    return out


# ── 模板 / 算法记工具版本 ───────────────────────────────────────────────────
def tool_versions(info: dict[str, Any] | None) -> dict[str, str]:
    """计算环境代理报的能力摘要 → {工具: 版本}（代理自己的版本记作 agent）。拿不到 → {}。"""
    if not isinstance(info, dict):
        return {}
    out = {str(k)[:30]: str(v)[:30] for k, v in (info.get("libs") or {}).items() if v}
    if info.get("agent"):
        out["agent"] = str(info["agent"])[:30]
    if info.get("dwg2dxf"):
        out["dwg2dxf"] = str(info["dwg2dxf"])[:40]
    return out


def version_diff(before: dict[str, Any] | None, after: dict[str, Any] | None) -> list[str]:
    """两份工具版本的差别 → ["pandas 2.2.3 → 2.3.0", …]（只列两边都有且不同的、和新出现 / 不见了的）。"""
    b, a = dict(before or {}), dict(after or {})
    out: list[str] = []
    for k in sorted(set(b) | set(a)):
        if k in b and k in a and str(b[k]) != str(a[k]):
            out.append(f"{k} {b[k]} → {a[k]}")
        elif k in a and k not in b and b:
            out.append(f"{k}（新）{a[k]}")
        elif k in b and k not in a and a:
            out.append(f"{k} {b[k]} → （没有了）")
    return out[:8]


def version_note(saved: dict[str, Any] | None, now: dict[str, Any] | None, *, what: str) -> str:
    """算法存的时候 / 上次跑的时候的工具版本和现在不同 → 一句人话；相同或任一边不知道 → ""。"""
    if not saved or not now:
        return ""
    diff = version_diff(saved, now)
    if not diff:
        return ""
    return (f"计算环境的工具和{what}不一样了：{'；'.join(diff)}。结果如果和那时不同，可能和工具升级有关"
            "（比如取整、日期解析、排序的细节变了）。")


# ── 和上次比 ───────────────────────────────────────────────────────────
def digest(tables: list[tuple[str, dict[str, Any]]], in_meta: list[dict[str, Any]], meta: dict[str, Any],
           code_sha: str) -> dict[str, Any]:
    """这次结果的摘要（加密存进运行记录·下次比用）：每张表的行数与各数字列合计（有置空格的列不记）+ 输入指纹 + 程序 / 工具 / 口径版本。"""
    tabs: dict[str, Any] = {}
    for stem, t in tables[:8]:
        tt = table_totals(t)
        tabs[stem[:60]] = {"rows": len(t.get("rows") or []),
                           "totals": {c[:60]: round(v, 6) for c, (v, hidden) in list(tt.items())[:30] if not hidden}}
    ins = []
    for x in in_meta[:12]:
        ins.append({k: x[k] for k in ("kind", "ref", "tool", "n", "rows", "size", "mac", "id") if k in x})
    return {"tables": tabs, "inputs": ins, "code_sha": code_sha[:64], "source_version": str(meta.get("source_version") or ""),
            "tool_versions": dict(meta.get("tool_versions") or {}), "metrics": dict(meta.get("metrics") or {}),
            "params": dict(meta.get("params") or {})}


def _in_label(x: dict[str, Any]) -> str:
    if x.get("kind") == "dataset":
        return f"数据集 {x.get('ref')}"
    if x.get("kind") == "data":
        return f"本轮数据 {x.get('tool') or ''}".strip()
    return "上传的文件"


def _input_reasons(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    if [x.get("kind") for x in a] != [x.get("kind") for x in b]:
        return ["这次用的输入和上次不是同一组"]
    for x, y in zip(a, b, strict=False):
        if x.get("kind") == "dataset" or x.get("kind") == "data":
            if x.get("rows") is not None and y.get("rows") is not None and x.get("rows") != y.get("rows"):
                out.append(f"{_in_label(y)}从 {x.get('rows')} 行变成 {y.get('rows')} 行")
            elif x.get("size") != y.get("size"):
                out.append(f"{_in_label(y)}的内容变了")
        elif x.get("mac") and y.get("mac") and x.get("mac") != y.get("mac") or x.get("size") != y.get("size"):
            out.append("上传的文件换了（内容和上次不同）")
    return out[:3]


def compare_runs(prev: dict[str, Any], cur: dict[str, Any], *, prev_label: str, rx: bool) -> tuple[list[str], bool]:
    """→ (几句人话, 有没有变化)。prev / cur 都是 digest()。受管制品涉及时只说百分比、不写合计数字。"""
    lines: list[str] = []
    changed = False
    pt, ct = prev.get("tables") or {}, cur.get("tables") or {}
    for stem in list(ct)[:6]:
        if stem not in pt:
            lines.append(f"这次多了表「{stem}」")
            changed = True
            continue
        a, b = pt[stem], ct[stem]
        bits: list[str] = []
        if a.get("rows") != b.get("rows"):
            bits.append(f"行数 {a.get('rows')} → {b.get('rows')}")
        for col, v in list((b.get("totals") or {}).items())[:6]:
            if col not in (a.get("totals") or {}):
                continue
            u = float(a["totals"][col])
            if abs(v - u) <= max(0.01, abs(u) * 1e-9):
                continue
            pct = f"{(v - u) / abs(u) * 100:+.1f}%" if u else "新出现"
            bits.append(f"「{col}」合计 {pct}" if rx else f"「{col}」合计 {_fmt(u)} → {_fmt(v)}（{pct}）")
        if bits:
            changed = True
            lines.append(f"表「{stem}」：" + "，".join(bits))
    for stem in pt:
        if stem not in ct:
            lines.append(f"这次少了表「{stem}」")
            changed = True
    if not changed:
        return [f"和上次（{prev_label}）算出来一样。"], False
    why = _input_reasons(prev.get("inputs") or [], cur.get("inputs") or [])
    if prev.get("code_sha") and cur.get("code_sha") and prev["code_sha"] != cur["code_sha"]:
        why.append("程序变了")
    if prev.get("source_version") and cur.get("source_version") and prev["source_version"] != cur["source_version"]:
        why.append(f"模板升级了（{prev['source_version']} → {cur['source_version']}）")
    tv = version_diff(prev.get("tool_versions"), cur.get("tool_versions"))
    if tv:
        why.append("计算环境的工具升级了（" + "；".join(tv[:3]) + "）")
    mv = [k for k in (cur.get("metrics") or {}) if (prev.get("metrics") or {}).get(k) not in (None, (cur.get("metrics") or {})[k])]
    if mv:
        why.append("公司口径改过（" + "、".join(mv[:3]) + "）")
    head = f"和上次（{prev_label}）比：" + "；".join(lines[:5]) + "。"
    tail = ("可能的原因：" + "；".join(why[:4]) + "。") if why else \
        "输入、程序和工具都没变；差别可能来自数据里跟日期有关的部分（比如「今天」「本月」）。"
    return [head, tail], True


# ── 算错说人话（哪一列格式不对、怎么改）──────────────────────────────────────
_RX_KEY = re.compile(r"KeyError: ['\"](.{1,60}?)['\"]\s*$", re.M)
_RX_NOT_IN = re.compile(r"\[(?:Index\()?\[?((?:'[^']{1,60}'(?:, )?)+)\]?.{0,40}(?:not in index|are in the \[columns\])")
_RX_FLOAT = re.compile(r"could not convert string to float: ['\"](.{0,40}?)['\"]")
_RX_INT = re.compile(r"invalid literal for int\(\) with base 10: ['\"](.{0,40}?)['\"]")
_RX_TOKEN = re.compile(r"Expected (\d+) fields in line (\d+), saw (\d+)")
_RX_FNF = re.compile(r"No such file or directory: ['\"](.{1,120}?)['\"]")
_RX_DATE = re.compile(r"(Unknown (?:datetime )?string format|does not match format|OutOfBoundsDatetime|time data ['\"](.{0,40}?)['\"])")
_RX_NAME = re.compile(r"NameError: name ['\"](\w{1,40})['\"] is not defined")


def _input_columns(extracted: list[str] | None, datas: list[dict[str, Any]]) -> list[str]:
    """能拿到的现有列名：本轮数据 / 数据集的字段名 + 受信提取出的 CSV 第一行。"""
    cols: list[str] = []
    for d in datas[:4]:
        try:
            obj = json.loads(d["raw"].decode("utf-8"))
        except (UnicodeDecodeError, ValueError, KeyError):
            continue
        rows = json_rows(obj.get("result") if isinstance(obj, dict) and "result" in obj else obj)
        if rows:
            cols += [str(k) for k in rows[0]]
    ex = list(extracted or [])
    for i in range(0, len(ex) - 1, 2):
        name, txt = str(ex[i]), str(ex[i + 1])
        if name.lower().endswith((".csv", ".tsv", ".txt")):
            first = txt.split("\n", 1)[0]
            sep = "\t" if first.count("\t") > first.count(",") else ","
            cols += [c.strip().strip('"') for c in first.split(sep) if c.strip()]
    return list(dict.fromkeys(c for c in cols if c))[:40]


def error_hint(output: str, extracted: list[str] | None = None, datas: list[dict[str, Any]] | None = None) -> str:
    """程序报错的输出 → 一段给用户的人话（哪一列、什么格式不对、怎么改）。认不出 → ""。"""
    s = output or ""
    datas = datas or []
    m = _RX_TOKEN.search(s)
    if m:
        return (f"表格第 {m.group(2)} 行多出了格子（应该是 {m.group(1)} 列，这一行有 {m.group(3)} 列）——常见原因是某个数字里"
                "带了逗号（比如 1,234）或文字里有逗号。可以请用户在 Excel 里另存为 CSV 再传，或把这一行改一下。")
    if "UnicodeDecodeError" in s:
        return ("文件不是 UTF-8 编码（多半是 Excel 另存的中文 CSV，编码是 GBK）。程序读的时候加 encoding=\"gb18030\" 就能读；"
                "也可以请用户另存为「CSV UTF-8」再传。")
    if "EmptyDataError" in s or "No columns to parse" in s:
        return "文件是空的（读不到任何列），请用户看看是不是传错了文件。"
    if any(k in s for k in ("BadZipFile", "InvalidFileException", "Excel file format cannot be determined",
                            "File is not a zip file", "xlrd")):
        return "这个文件不是真正的 xlsx（可能是老版 .xls，或者是改了后缀的 CSV）。请用户在 Excel 里「另存为」.xlsx 再传一次。"
    if "DXFStructureError" in s or "DWG 转换失败" in s:
        return "图纸文件读不了（可能损坏或版本太新）。请用户在 CAD 里另存为 DXF（2013 版或更早）再传。"
    m = _RX_KEY.search(s) or _RX_NOT_IN.search(s)
    if m:
        miss = [x.strip("' ") for x in m.group(1).split(",")][:3]
        have = _input_columns(extracted, datas)
        tail = f"现有的列：{'、'.join('「' + c + '」' for c in have)}。" if have else ""
        return (f"表里没有「{'、'.join(miss)}」这一列。{tail}列名要和表头一字不差（注意空格、全角半角、大小写）；"
                "如果只是叫法不同，请用户说一下对应的是哪一列。")
    m = _RX_FLOAT.search(s) or _RX_INT.search(s)
    if m:
        return (f"有一列里有不是纯数字的格子（比如「{m.group(1)}」）——可能带了千分位逗号、货币符号、单位或文字。"
                "要先把这一列清理成纯数字再算（例如去掉逗号和「元」）；如果这一格本来就该是空的，请用户改成空。")
    if "unsupported operand type" in s or "can only concatenate str" in s or "not supported between instances of" in s:
        return "有一列数字里混了文字（或文字列里混了数字），加减、比大小时对不上。要先把这一列统一转成数字（认不出的当空）再算。"
    m = _RX_DATE.search(s)
    if m:
        bad = m.group(2) or ""
        return (f"日期格式认不出{('（比如「' + bad + '」）') if bad else ''}。请用户把日期统一写成 2026-11-01 这种格式，"
                "或者程序里指定日期格式、认不出的当空。")
    m = _RX_FNF.search(s)
    if m:
        return f"程序要读的文件「{m.group(1)[-60:]}」不在这次输入里：上传的文件要用 lucia.uploads() 取路径，别自己写文件名。"
    if "ZeroDivisionError" in s or "division by zero" in s:
        return "有一组的分母是 0（比如某个分组合计是 0 却要算占比），要先跳过分母为 0 的再除。"
    if "IndexError" in s:
        return "程序按位置取的那一行 / 那一列不存在（表的行数或列数比程序以为的少）。"
    if "'NoneType' object has no attribute" in s:
        return "有一步什么都没拿到（得到的是空）——通常是筛选后一行都没剩，或者某一列全是空的。"
    m = _RX_NAME.search(s)
    if m:
        return f"程序里用了没定义的名字「{m.group(1)}」（程序自己写错了，改一下再算）。"
    return ""


def warn_text(proto: dict[str, list[dict[str, Any]]]) -> list[str]:
    """模板 / 算法报的数据问题（算成功了，但跳过了一些格子 / 行）→ 给用户的人话。"""
    out: list[str] = []
    for w in (proto.get("WARN") or [])[:6]:
        kind = str(w.get("kind") or "")
        if kind == "bad_values" and isinstance(w.get("cols"), dict):
            for col, info in list(w["cols"].items())[:4]:
                n = int((info or {}).get("n") or 0)
                samples = (info or {}).get("samples") or []
                eg = "、".join(f"第 {s[0]} 行「{str(s[1])[:20]}」" for s in samples[:3] if isinstance(s, list) and len(s) == 2)
                out.append(f"「{str(col)[:40]}」这一列有 {n} 个格子认不出（{eg}），这些行已跳过；改成纯数字 / 标准日期后再算会更准。")
        elif kind == "extra_fields":
            rows = "、".join(str(x) for x in (w.get("rows") or [])[:5])
            out.append(f"表格第 {rows} 行比表头多出格子（常见是数字里带逗号），多出的部分已忽略，请核对这几行。")
        elif kind == "skipped_rows":
            out.append(f"有 {int(w.get('n') or 0)} 行缺了要用的列（空着或认不出），没算进去。")
    return out[:6]
