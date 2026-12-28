"""组织架构·表格导入：老板上传管理后台导出的 Excel / CSV → 对列 → 看差异 → 确认生效 → 可撤销。

**我们不连任何一家的接口**：表格是老板手动交给我们的一份文件；运行时也绝不调通讯录接口。

安全与隐私：
- 只读解析：`openpyxl` 只读模式、只取单元格的值（公式只取文件里存好的结果，不计算）、宏一律忽略；`.xls` 没有现成
  读库 → 请另存为 .xlsx；CSV 认 UTF-8 / GBK；≤ 5MB、≤ 5000 行；xlsx 解开前过压缩炸弹三闸（个数 / 单个大小 / 总量 + 压缩比）；
- 原文件不落盘（内存里解析）；**手机号 / 邮箱一进来就换成「HMAC + 打码」的记号**（不管在哪一列）——预览、快照、
  组织表里都没有明文；HMAC 用账号表同一把实例密钥（webauth._id_pepper·与身份证哈希同一把）再按企业分域；
- 预览（规范化后的行 + 差异）用 field_crypto 加密存 24 小时；生效前快照存 7 天给撤销用；
- **永远不做**：按表格自动建 / 停用 Lucia 账号、自动改角色——导入只动组织架构（「一并停用」是老板逐个勾的、
  走「停用员工」同一个函数）。
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import json
import os
import re
import unicodedata
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared import org

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 5000
HEADER_SCAN = 10
MAX_COLS = 200
CELL_MAX = 500
PREVIEW_TTL = timedelta(hours=24)
UNDO_TTL = timedelta(days=7)
ZIP_MAX_FILES = 1000
ZIP_MAX_MEMBER = 100 * 1024 * 1024
ZIP_MAX_TOTAL = 300 * 1024 * 1024
ZIP_MAX_RATIO = 200.0             # 解开 / 压缩（只查解开后 > 4MB 的成员）
PLATFORMS = ("feishu", "wecom", "dingtalk", "other")
FIELDS = ("name", "key", "mobile", "email", "dept", "main_dept", "manager", "dept_head", "title", "status")
ID_FIELDS = ("key", "mobile", "email")

# 同义词（第 11.3 节·按出现频率排）；来源预设优先
SYNONYMS: dict[str, tuple[str, ...]] = {
    "name": ("姓名", "名字", "成员姓名", "员工姓名", "Name"),
    "key": ("用户ID", "UserID", "User ID", "员工UserID", "账号", "帐号", "工号", "员工编号", "员工工号", "成员ID",
            "Employee ID"),
    "mobile": ("手机", "手机号", "联系手机", "手机号码", "移动电话", "Mobile", "Phone"),
    "email": ("邮箱", "工作邮箱", "企业邮箱", "个人邮箱", "电子邮箱", "Email", "E-mail"),
    "dept": ("部门", "所属部门", "部门路径", "Department"),
    "main_dept": ("主部门", "主属部门"),
    "manager": ("直属上级", "直接上级", "上级", "直属主管", "汇报对象", "Leader", "Manager", "Supervisor"),
    "dept_head": ("部门主管", "部门负责人", "主管"),
    "title": ("职务", "职位", "岗位", "Title", "Position"),
    "status": ("状态", "在职状态", "账号状态", "激活状态", "是否启用"),
}
PRESETS: dict[str, dict[str, tuple[str, ...]]] = {
    "feishu": {"key": ("用户ID", "UserID", "User ID")},
    "wecom": {"key": ("账号", "帐号")},
    "dingtalk": {"key": ("工号",)},
}
# 状态列里默认算「离开」的值（老板可在对列那一步改；「未激活」默认不算离开——人还在，只是还没开通）
LEFT_VALUES = ("离职", "已离职", "停用", "已停用", "禁用", "已禁用", "冻结", "已冻结", "resigned", "left",
               "disabled", "inactive", "deactivated")
DEPT_SEPS = ("/", ">", "＞", "\\")
PJ = "\x1f"                        # 部门路径在条目编号 / 内部引用里的连接符（部门名里可能有「/」）
_MULTI_SEP = re.compile(r"[;；,，、|\n]+")

MSG: dict[str, str] = {
    "too_big": "文件超过 5MB，请拆小一点再传",
    "empty": "文件是空的，没有读到任何内容",
    "xls": "这是老版 .xls 格式，请在 Excel 里另存为 .xlsx 后再上传",
    "bad_file": "这个文件打不开，请另存为 .xlsx 或 UTF-8 编码的 .csv 后重试",
    "bad_encoding": "文件编码认不出来，请用 Excel 另存为 .xlsx 后重试",
    "zip_bomb": "这个文件解开后太大或结构异常，已拒收",
    "too_many_rows": "一次最多导入 5000 人，请分批导入",
    "no_header": "前 10 行里没找到「姓名」这一列，请确认表格第一行附近有表头",
    "bad_platform": "来源只能是飞书、企业微信、钉钉或其他表格",
    "no_batch": "找不到这次导入，可能已过期，请重新上传",
    "expired": "预览已过期（24 小时），请重新上传",
    "not_preview": "这次导入已经处理过了",
    "not_mapped": "请先确认列对应",
    "need_name": "必须选「姓名」对应哪一列",
    "need_id": "至少要选一个能认人的列：用户ID / 账号 / 工号 / 邮箱 / 手机",
    "col_twice": "同一列不能对给两个字段",
    "bad_col": "选的列在表格里不存在",
    "unresolved": "还有需要处理的冲突，处理完才能确认",
    "changed_since": "组织架构或员工名单在预览之后有变动，请重新上传对比",
    "bad_item": "要排除的条目不在这次差异里",
    "bad_choice": "这个选项不在可选范围内",
    "bad_conflict": "这条冲突不存在或已经处理了",
    "disable_not_leaving": "只能停用这次标为离开、且有账号的人",
    "undo_expired": "超过 7 天，不能再一键撤销",
    "undo_changed": "导入之后组织架构又改过，不能一键撤销",
    "undo_not_applied": "只有已生效的导入可以撤销",
    "out_of_scope": "这次导入改到了你管理范围以外的人或部门，请让老板来导入",   # 与 org_grants.MSG["org_scope_import"] 同一句
    "final_cycle": "按这样生效会出现互为上级：{x}",
    "final_archived": "部门「{x}」要撤销，但里面还有人或下级部门，请先处理",
}

_TOKEN_RE = re.compile("([emp])([0-9a-f]{64})([^]*)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_CN_MOBILE_RE = re.compile(r"(?<![\d+])(?:(?:\+|00)?86[\s\-]?)?(1[3-9]\d)[\s\-]?(\d{4})[\s\-]?(\d{4})(?!\d)")
# 其余电话：9 位以上数字（可带 + 与空格 / 横线 / 括号）——国际号码、带区号的座机、马来西亚手机等；
# 8 位以内的不动（工号多在这个长度；不带区号的座机号不能拿来对账号）
_PHONE_RE = re.compile(r"(?<![\w+])\+?\d(?:[\s\-()]{0,2}\d){8,24}(?!\d)")
_BRACKET_RE = re.compile(r"^(.*?)\s*[（(<《\[【]\s*(.+?)\s*[）)>》\]】]\s*$")
_CTRL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-]")


class OrgImportError(Exception):
    """给人看的导入错误。"""

    def __init__(self, key: str, status: int = 400, **extra: Any) -> None:
        text = MSG.get(key, key)
        try:
            text = text.format(**{k: v for k, v in extra.items() if isinstance(v, (str, int))})
        except (KeyError, IndexError, ValueError):
            pass
        super().__init__(text)
        self.key = key
        self.status = status
        self.message = text
        self.extra = extra


# ── HMAC 与手机 / 邮箱记号 ────────────────────────────────────────────────────────────────
Hm = Callable[[str, str], str]


async def pepper() -> str:
    """账号表同一把实例密钥（webauth._id_pepper：身份证哈希用的那一把·每实例随机·不进镜像）。"""
    from poc_pharma.shared import webauth
    return await webauth._id_pepper()


def make_hm(pep: str, eid: int) -> Hm:
    key = pep.encode("utf-8")

    def hm(kind: str, canon: str) -> str:
        return hmac.new(key, f"org|{int(eid)}|{kind}|{canon}".encode(), hashlib.sha256).hexdigest()
    return hm


def _mask_digits(d: str) -> str:
    return (d[:3] + "****" + d[-4:]) if len(d) >= 8 else "****"


def _mask_email(e: str) -> str:
    local, _, dom = e.partition("@")
    return (local[:1] or "*") + "***@" + dom


def _tok(kind: str, h: str, mask: str) -> str:
    return f"{kind}{h}{mask}"


def _outside(text: str, rx: re.Pattern[str], fn: Callable[[re.Match[str]], str]) -> str:
    """只在记号之外替换（记号里有十六进制数字，别被电话正则再咬一口）。"""
    parts = re.split("([^]*)", text)
    return "".join(p if i % 2 else rx.sub(fn, p) for i, p in enumerate(parts))


def account_canon(account: str) -> tuple[str, str] | None:
    """账号表的账号（手机号或邮箱）→ (类别, 规范化值)。与表格里记号的规范化同一口径。"""
    a = (account or "").strip()
    if "@" in a:
        return ("e", a.lower())
    d = re.sub(r"\D", "", a)
    if len(d) == 13 and d.startswith("86"):
        d = d[2:]
    if re.fullmatch(r"1[3-9]\d{9}", d):
        return ("m", d)
    return None


def tokenize(text: str, hm: Hm) -> str:
    """单元格里的邮箱 / 手机 / 电话一律换成记号（HMAC + 打码），其余原样。"""
    s = _CTRL_RE.sub("", str(text or ""))[:CELL_MAX]
    if not s:
        return s
    s = _outside(s, _EMAIL_RE, lambda m: _tok("e", hm("e", m.group(0).lower()), _mask_email(m.group(0))))
    s = _outside(s, _CN_MOBILE_RE, lambda m: _tok("m", hm("m", m.group(1) + m.group(2) + m.group(3)),
                                                    _mask_digits(m.group(1) + m.group(2) + m.group(3))))

    def _p(m: re.Match[str]) -> str:
        d = re.sub(r"\D", "", m.group(0))
        canon = ("+" + d) if m.group(0).lstrip().startswith("+") else d
        return _tok("p", hm("p", canon), _mask_digits(d))
    s = _outside(s, _PHONE_RE, _p)
    return s


def display(text: str) -> str:
    """记号 → 打码后的样子（给人看）。"""
    return _TOKEN_RE.sub(lambda m: m.group(3), str(text or ""))


def tokens_of(text: str) -> list[tuple[str, str]]:
    return [(m.group(1), m.group(2)) for m in _TOKEN_RE.finditer(str(text or ""))]


def _plain(text: str) -> str:
    return _TOKEN_RE.sub("", str(text or "")).strip()


def norm_name(s: str) -> str:
    return "".join(unicodedata.normalize("NFKC", display(s)).split()).casefold()


def norm_header(s: str) -> str:
    t = unicodedata.normalize("NFKC", str(s or "")).casefold()
    for junk in ("(必填)", "必填", "*", ":", "："):
        t = t.replace(junk, "")
    return "".join(t.split())


# ── 解析文件 ─────────────────────────────────────────────────────────────────────────────
def sniff(raw: bytes, filename: str) -> str:
    if raw[:4] == b"PK\x03\x04":
        return "xlsx"
    if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" or (filename or "").lower().endswith(".xls"):
        return "xls"
    return "csv"


def _zip_gate(raw: bytes) -> list[str]:
    """xlsx 是 zip：解开前查成员个数 / 单个与总量大小 / 压缩比 / 包外路径 / 链接。返回提示（如带宏）。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
        infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError) as exc:
        raise OrgImportError("bad_file") from exc
    if len(infos) > ZIP_MAX_FILES:
        raise OrgImportError("zip_bomb")
    total = 0
    warns: list[str] = []
    for i in infos:
        nm = i.filename.replace("\\", "/")
        if (nm.startswith("/") or re.match(r"^[A-Za-z]:", nm) or "\x00" in nm or ".." in nm.split("/")
                or (i.external_attr >> 16) & 0o170000 == 0o120000):
            raise OrgImportError("zip_bomb")
        total += int(i.file_size)
        if int(i.file_size) > ZIP_MAX_MEMBER or total > ZIP_MAX_TOTAL:
            raise OrgImportError("zip_bomb")
        if i.file_size > 4 * 1024 * 1024 and i.file_size > ZIP_MAX_RATIO * max(1, i.compress_size):
            raise OrgImportError("zip_bomb")
        if nm.lower().endswith("vbaproject.bin") and "macro" not in warns:
            warns.append("macro")
    zf.close()
    return warns


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e16:
            return str(int(v))
        return format(v, "g")
    if hasattr(v, "isoformat"):
        s = str(v.isoformat())
        return s[:10] if s.endswith("T00:00:00") else s
    return str(v)


def read_rows(raw: bytes, filename: str) -> tuple[list[list[str]], list[str]]:
    """文件 → 原始行（全部是字符串·没做记号替换）+ 提示。最多读 表头扫描 + 5000 + 1 行（再多就拒）。"""
    if not raw:
        raise OrgImportError("empty")
    if len(raw) > MAX_BYTES:
        raise OrgImportError("too_big")
    kind = sniff(raw, filename)
    cap = HEADER_SCAN + MAX_ROWS + 1
    rows: list[list[str]] = []
    warns: list[str] = []
    if kind == "xls":
        raise OrgImportError("xls")
    if kind == "xlsx":
        warns += _zip_gate(raw)
        import openpyxl  # type: ignore[import-untyped]  # 懒加载（与 price_api / feishu ingest 同口径）
        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False,
                                        keep_vba=False)
        except Exception as exc:  # noqa: BLE001
            raise OrgImportError("bad_file") from exc
        try:
            ws = wb.active if wb.active is not None else wb.worksheets[0]
            for r in ws.iter_rows(values_only=True):
                rows.append([_cell(c) for c in list(r)[:MAX_COLS]])
                if len(rows) > cap:
                    break
        except Exception as exc:  # noqa: BLE001
            raise OrgImportError("bad_file") from exc
        finally:
            wb.close()
    else:
        text: str | None = None
        for enc in ("utf-8-sig", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None or "\x00" in text:
            raise OrgImportError("bad_encoding")
        sample = text[:8192]
        try:
            dialect: Any = csv.Sniffer().sniff(sample, delimiters=",\t;")
        except csv.Error:
            dialect = csv.excel
        try:
            for r in csv.reader(io.StringIO(text), dialect):
                rows.append([str(c) for c in r[:MAX_COLS]])
                if len(rows) > cap:
                    break
        except csv.Error as exc:
            raise OrgImportError("bad_file") from exc
    if not any(any(c.strip() for c in r) for r in rows):
        raise OrgImportError("empty")
    return rows, warns


def build_table(rows: list[list[str]], hm: Hm) -> dict[str, Any]:
    """找表头（前 10 行里含「姓名」那一行）→ 列名 + 数据行（每格已换记号）。"""
    names = {norm_header(x) for x in SYNONYMS["name"]}
    hdr_i = -1
    for i, r in enumerate(rows[:HEADER_SCAN]):
        if any(norm_header(c) in names for c in r):
            hdr_i = i
            break
    if hdr_i < 0:
        raise OrgImportError("no_header")
    width = min(MAX_COLS, max(len(r) for r in rows[hdr_i:]))
    cols: list[str] = []
    for j in range(width):
        h = " ".join(_CTRL_RE.sub("", rows[hdr_i][j] if j < len(rows[hdr_i]) else "").split())[:60]
        h = h or f"第{j + 1}列"
        base, k = h, 2
        while h in cols:
            h = f"{base} ({k})"
            k += 1
        cols.append(h)
    data: list[dict[str, Any]] = []
    for i in range(hdr_i + 1, len(rows)):
        r = rows[i]
        if not any(c.strip() for c in r):
            continue
        data.append({"n": i + 1, "c": [tokenize(r[j].strip(), hm) if j < len(r) else "" for j in range(width)]})
        if len(data) > MAX_ROWS:
            raise OrgImportError("too_many_rows")
    return {"header_row": hdr_i + 1, "columns": cols, "rows": data}


def guess_columns(columns: list[str], platform: str) -> dict[str, str]:
    """按来源预设 + 同义词猜列（同一列只对给一个字段）。猜不出的字段不放。"""
    normed = [norm_header(c) for c in columns]
    cands: list[tuple[float, int, str, int]] = []   # (分, 同义词次序, 字段, 列)
    preset = PRESETS.get(platform, {})
    for f in FIELDS:
        syns = list(preset.get(f, ())) + [s for s in SYNONYMS[f] if s not in preset.get(f, ())]
        for order, syn in enumerate(syns):
            ns = norm_header(syn)
            for j, h in enumerate(normed):
                if not h:
                    continue
                if h == ns:
                    score = 4.0 if syn in preset.get(f, ()) else 3.0
                elif len(ns) >= 2 and ns in h:
                    score = 1.0 + len(ns) / 100.0
                else:
                    continue
                cands.append((score, -order, f, j))
    cands.sort(key=lambda x: (-x[0], -x[1]))
    out: dict[str, str] = {}
    used: set[int] = set()
    for _score, _o, f, j in cands:
        if f in out or j in used:
            continue
        out[f] = columns[j]
        used.add(j)
    return out


def check_map(cmap: dict[str, str], columns: list[str]) -> dict[str, str]:
    clean = {k: v for k, v in cmap.items() if k in FIELDS and v}
    if "name" not in clean:
        raise OrgImportError("need_name")
    if not any(f in clean for f in ID_FIELDS):
        raise OrgImportError("need_id")
    if any(v not in columns for v in clean.values()):
        raise OrgImportError("bad_col")
    if len(set(clean.values())) != len(clean):
        raise OrgImportError("col_twice")
    return clean


def sample_rows(table: dict[str, Any], n: int = 5) -> list[dict[str, str]]:
    cols = table["columns"]
    return [{cols[j]: display(r["c"][j]) for j in range(len(cols))} for r in table["rows"][:n]]


# ── 规范化 ───────────────────────────────────────────────────────────────────────────────
def _split_multi(v: str) -> list[str]:
    return [x.strip() for x in _MULTI_SEP.split(v or "") if x.strip()]


def _detect_sep(values: list[str]) -> str:
    best, n = "/", 0
    for sep in DEPT_SEPS:
        c = sum(v.count(sep) for v in values)
        if c > n:
            best, n = sep, c
    return best


def _path(v: str, sep: str) -> tuple[str, ...]:
    segs = [" ".join(display(x).split())[:org.NAME_MAX] for x in (v or "").split(sep)]
    return tuple(s for s in segs if s)[:org.MAX_DEPTH]


def _key_id(cell: str) -> str:
    toks = tokens_of(cell)
    if toks and not _plain(cell):
        return "h:" + toks[0][1]
    s = norm_name(cell)
    return ("s:" + s) if s else ""


def normalize_rows(table: dict[str, Any], cmap: dict[str, str], opts: dict[str, Any], hm: Hm,
                   ent_name: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """数据行 → 规范化记录；返回 (记录, 实际用的选项)。"""
    idx = {c: i for i, c in enumerate(table["columns"])}

    def get(r: dict[str, Any], f: str) -> str:
        c = cmap.get(f)
        return str(r["c"][idx[c]]) if c and c in idx and idx[c] < len(r["c"]) else ""
    dept_vals = [get(r, "dept") for r in table["rows"]] + [get(r, "main_dept") for r in table["rows"]]
    sep = str(opts.get("dept_sep") or "") or _detect_sep(dept_vals)
    if sep not in DEPT_SEPS:
        sep = "/"
    left_vals = opts.get("left_values")
    left_set = {norm_name(x) for x in (left_vals if isinstance(left_vals, list) else LEFT_VALUES)}
    recs: list[dict[str, Any]] = []
    status_seen: dict[str, int] = {}
    skipped = 0
    for r in table["rows"]:
        name = " ".join(display(get(r, "name")).split())[:org.NAME_MAX]
        if not name:
            skipped += 1
            continue
        key_cell = get(r, "key")
        hashes: list[str] = []
        acct: list[str] = []
        masks: dict[str, str] = {}
        for f in ID_FIELDS:
            for m in _TOKEN_RE.finditer(get(r, f)):
                if m.group(2) not in hashes:
                    hashes.append(m.group(2))
                if m.group(1) in ("m", "e") and m.group(2) not in acct:
                    acct.append(m.group(2))
                masks.setdefault(f, m.group(3))
        kid = _key_id(key_cell) if key_cell else ""
        depts_raw = _split_multi(get(r, "dept")) if "dept" in cmap else []
        paths = [p for p in (_path(x, sep) for x in depts_raw)]
        main_cell = get(r, "main_dept")
        main = _path(_split_multi(main_cell)[0], sep) if ("main_dept" in cmap and _split_multi(main_cell)) else (
            paths[0] if paths else ())
        extras = [p for p in paths if p and p != main]
        st = " ".join(display(get(r, "status")).split())
        if "status" in cmap and st:
            status_seen[st] = status_seen.get(st, 0) + 1
        recs.append({
            "n": int(r["n"]), "name": name, "name_n": norm_name(name), "key_id": kid,
            "key_hash": hm("k", kid) if kid else "", "hashes": hashes, "acct": acct, "masks": masks,
            "main": list(main), "extras": [list(x) for x in extras],
            "mgr_raw": get(r, "manager"), "head_raw": get(r, "dept_head"),
            "title": " ".join(display(get(r, "title")).split())[:org.TITLE_MAX],
            "left": bool("status" in cmap and st and norm_name(st) in left_set),
        })
    # 第一段是公司名就去掉（所有人的主部门第一段相同，且等于公司名或老板勾了「第一段是公司名」）
    firsts = {r["main"][0] for r in recs if r["main"]}
    root = next(iter(firsts)) if len(firsts) == 1 else ""
    strip = opts.get("strip_root")
    do_strip = bool(root) and (strip is True or (strip is None and norm_name(root) == norm_name(ent_name or "")))
    if do_strip:
        for r in recs:
            if r["main"][:1] == [root]:
                r["main"] = r["main"][1:]
            r["extras"] = [x[1:] if x[:1] == [root] else x for x in r["extras"]]
            r["extras"] = [x for x in r["extras"] if x and x != r["main"]]
    used = {"dept_sep": sep, "strip_root": do_strip, "root_candidate": root,
            "infer_from_dept_head": bool(opts.get("infer_from_dept_head")),
            "left_values": sorted(left_vals) if isinstance(left_vals, list) else list(LEFT_VALUES),
            "status_values": [{"value": k, "count": v, "left": norm_name(k) in left_set}
                              for k, v in sorted(status_seen.items(), key=lambda x: -x[1])],
            "skipped_no_name": skipped}
    return recs, used


# ── 差异计算（纯函数·同样的输入永远同样的结果：预览、处理冲突、生效三处都调它）──────────────────
def _users_index(users: list[dict[str, Any]], hm: Hm) -> tuple[dict[str, int], dict[str, list[int]]]:
    acct: dict[str, int] = {}
    names: dict[str, list[int]] = {}
    for u in users:
        c = account_canon(str(u.get("account") or ""))
        if c:
            acct[hm(c[0], c[1])] = int(u["user_id"])
        nn = norm_name(str(u.get("name") or ""))
        if nn and str(u.get("status") or "") != "pending":
            names.setdefault(nn, []).append(int(u["user_id"]))
    return acct, names


ANY_ROW_KINDS = ("missing", "self", "dupname")   # 这几类冲突可以从文件里任选一行当上级


def _conf(cid: str, kind: str, rec: dict[str, Any] | None, options: list[dict[str, Any]],
          res: dict[str, str], value: str = "", auto: str | None = None) -> dict[str, Any]:
    choice = res.get(cid) or auto
    valid = {o["choice"] for o in options}
    if choice is not None and choice not in valid and not (kind in ANY_ROW_KINDS and choice.startswith("row:")):
        choice = None
    return {"id": cid, "kind": kind, "row": rec["n"] if rec else None, "name": rec["name"] if rec else "",
            "value": display(value), "options": options, "choice": choice, "auto": auto is not None}


def build_plan(table: dict[str, Any], cmap: dict[str, str], opts: dict[str, Any], res: dict[str, str],
               snap: dict[str, Any], users: list[dict[str, Any]], hm: Hm, ent_name: str,
               platform: str) -> dict[str, Any]:
    recs, used = normalize_rows(table, cmap, opts, hm, ent_name)
    people = snap["people"]
    acct_idx, uname_idx = _users_index(users, hm)
    boss_uids = set(snap["boss_uids"])
    key_idx: dict[str, int] = {p["ext_key_hash"]: pid for pid, p in people.items() if p.get("ext_key_hash")}
    hash_idx: dict[str, int] = {}
    for pid, p in people.items():
        for h in p.get("match_hashes") or []:
            hash_idx.setdefault(h, pid)
    conflicts: list[dict[str, Any]] = []
    notices: list[dict[str, Any]] = []
    by_n = {r["n"]: r for r in recs}

    # 1) 对人：上次导入认人 → 手机 / 邮箱 HMAC 对账号 → 姓名只作建议 → 占位
    for r in recs:
        pid = key_idx.get(r["key_hash"]) if r["key_hash"] else None
        how = "key" if pid is not None else ""
        if pid is None:
            for h in r["hashes"]:
                if h in hash_idx:
                    pid, how = hash_idx[h], "hash"
                    break
        uid: int | None = None
        for h in r["acct"]:
            if h in acct_idx:
                uid = acct_idx[h]
                break
        if uid is not None:
            how = how or "account"
            if pid is None and uid in snap["uid_pid"]:
                pid = snap["uid_pid"][uid]
            elif pid is not None and people[pid].get("user_id") not in (None, uid):
                uid = None   # 这一行按工号已经认成了组织里的另一个人（已对上别的账号）：以组织为准
        if pid is not None and uid is None and people[pid].get("user_id") is not None:
            uid = int(people[pid]["user_id"])
        r.update(pid=pid, uid=uid, how=how, suggest=None)
    # 一个账号 / 组织里的一个人只能对一行
    for field, kind in (("uid", "acct"), ("pid", "dup")):
        claims: dict[int, list[dict[str, Any]]] = {}
        for r in recs:
            if r[field] is not None:
                claims.setdefault(int(r[field]), []).append(r)
        for key, rs in claims.items():
            if len(rs) < 2:
                continue
            cid = f"c:{kind}:{key}"
            opts_ = [{"choice": f"row:{x['n']}", "label": x["name"], "row": x["n"]} for x in rs]
            if kind == "acct":
                opts_.append({"choice": "none", "label": "都不对上账号"})
            c = _conf(cid, kind, rs[0], opts_, res, value=snap["user_names"].get(key, "") if kind == "acct"
                      else org.person_name(snap, key))
            conflicts.append(c)
            keep = c["choice"]
            for x in rs:
                if keep is None or keep == "none" or keep != f"row:{x['n']}":
                    if kind == "acct":
                        x["uid"] = None
                        if x["pid"] is not None and people[x["pid"]].get("user_id") == key:
                            x["pid"] = None
                    elif keep is not None:
                        x["pid"] = None
                        x["uid"] = None
    # 姓名唯一相同 → 只作建议（默认不对上）
    claimed = {r["uid"] for r in recs if r["uid"] is not None}
    for r in recs:
        if r["uid"] is None:
            cands = [u for u in uname_idx.get(r["name_n"], []) if u not in claimed and u not in snap["uid_pid"]]
            if len(cands) == 1:
                r["suggest"] = cands[0]
                if res.get(f"link:{r['n']}") == "link":
                    r["uid"] = cands[0]
                    claimed.add(cands[0])
    # 2) 部门：按完整路径认同一个部门；同一上级下按成员重合认出「改名」
    dept_on = "dept" in cmap or "main_dept" in cmap
    path_map: dict[tuple[str, ...], int | None] = {}
    renames: dict[int, str] = {}
    archives: list[int] = []
    if dept_on:
        path_map, renames, archives = _match_depts(snap, recs)
    # 3) 上级
    ref_k: dict[str, list[int]] = {}
    ref_n: dict[str, list[int]] = {}
    for r in recs:
        if r["key_id"]:
            ref_k.setdefault(r["key_id"], []).append(r["n"])
        for h in r["hashes"]:
            ref_k.setdefault("h:" + h, []).append(r["n"])
        ref_n.setdefault(r["name_n"], []).append(r["n"])
    boss_by_hash = {h: u for h, u in acct_idx.items() if u in boss_uids}
    boss_by_name = {n: us[0] for n, us in uname_idx.items() if len(us) == 1 and us[0] in boss_uids}
    row_of_uid = {r["uid"]: r["n"] for r in recs if r["uid"] is not None}

    def lookup(part: str) -> tuple[str, Any]:
        for _k, h in tokens_of(part):
            hit = ref_k.get("h:" + h)
            if hit:
                return ("row", hit[0]) if len(set(hit)) == 1 else ("amb", sorted(set(hit)))
            if h in boss_by_hash:
                return ("boss", boss_by_hash[h])
        plain = _plain(part)
        tries: list[tuple[str, str]] = [("k", plain)]
        m = _BRACKET_RE.match(part)
        if m:
            inner = m.group(2)
            for _k, h in tokens_of(inner):
                hit = ref_k.get("h:" + h)
                if hit:
                    return ("row", hit[0])
            tries += [("k", _plain(inner)), ("n", _plain(m.group(1)))]
        tries.append(("n", plain))
        for kind, val in tries:
            nv = norm_name(val)
            if not nv:
                continue
            hit = ref_k.get("s:" + nv) if kind == "k" else ref_n.get(nv)
            if hit:
                hs = sorted(set(hit))
                return ("row", hs[0]) if len(hs) == 1 else ("amb", hs)
            if kind == "n" and nv in boss_by_name:
                return ("boss", boss_by_name[nv])
        return ("miss", display(part))

    def node_of_row(n: int) -> tuple[str, int]:
        x = by_n[n]
        return ("p", int(x["pid"])) if x["pid"] is not None else ("r", n)

    def node_of_boss(u: int) -> tuple[str, int] | None:
        if u in row_of_uid:
            return node_of_row(row_of_uid[u])
        if u in snap["uid_pid"]:
            return ("p", snap["uid_pid"][u])
        return None

    mgr_on = "manager" in cmap
    infer = bool(used["infer_from_dept_head"]) and "dept_head" in cmap
    heads: dict[tuple[str, ...], int] = {}
    if "dept_head" in cmap:
        tally: dict[tuple[str, ...], dict[int, int]] = {}
        for r in recs:
            if not r["head_raw"]:
                continue
            kind, val = lookup(_split_multi(r["head_raw"])[0] if _split_multi(r["head_raw"]) else "")
            if kind == "row":
                tl = tally.setdefault(tuple(r["main"]), {})
                tl[int(val)] = tl.get(int(val), 0) + 1
        heads = {p: max(t.items(), key=lambda kv: kv[1])[0] for p, t in tally.items()}
    pick_row = [{"choice": "none", "label": "留空（向老板汇报）"}]
    for r in recs:
        r["mgr"] = "keep"           # keep = 不改；None = 向老板汇报；("p"|"r", id)
        r["dot"] = "keep"
        r["inferred"] = False
        is_boss = r["uid"] is not None and r["uid"] in boss_uids
        raw = r["mgr_raw"] if mgr_on else ""
        if is_boss:
            if raw.strip():
                conflicts.append(_conf(f"c:boss:{r['n']}", "boss", r, [{"choice": "ignore", "label": "忽略"}], res,
                                       value=raw, auto="ignore"))
            r["mgr"] = None if (mgr_on or infer) else "keep"
            continue
        parts = _split_multi(raw) if mgr_on else []
        if not parts:
            if infer:
                h = _infer_head(r, heads, by_n)
                r["mgr"] = node_of_row(h) if h is not None else None
                r["inferred"] = h is not None
            elif mgr_on:
                r["mgr"] = None
            continue
        found = [lookup(p) for p in parts]
        targets: list[int] = []
        for kind, val in found:
            if kind == "row" and val not in targets:
                targets.append(val)
        if len(parts) > 1 and len(targets) > 1:
            cid = f"c:two:{r['n']}"
            c = _conf(cid, "two", r, [{"choice": f"row:{t}", "label": by_n[t]["name"], "row": t} for t in targets]
                      + pick_row, res, value=raw)
            conflicts.append(c)
            if c["choice"] is None:
                r["mgr"] = "pending"
                continue
            if c["choice"] == "none":
                r["mgr"] = None
                continue
            prim = int(c["choice"][4:])
            r["mgr"] = node_of_row(prim)
            other = next((t for t in targets if t != prim), None)
            r["dot"] = node_of_row(other) if other is not None else None
            continue
        kind, val = found[0] if len(found) == 1 else next(
            (f for f in found if f[0] in ("row", "boss")), found[0])
        cid_choice: str | None = None
        if kind == "amb":
            c = _conf(f"c:dupname:{r['n']}", "dupname", r,
                      [{"choice": f"row:{t}", "label": by_n[t]["name"], "row": t} for t in val] + pick_row, res,
                      value=raw)
            conflicts.append(c)
            cid_choice = c["choice"]
        elif kind == "miss":
            c = _conf(f"c:mgr:{r['n']}", "missing", r, pick_row, res, value=raw)
            conflicts.append(c)
            cid_choice = c["choice"]
        elif kind == "row" and val == r["n"]:
            c = _conf(f"c:self:{r['n']}", "self", r, pick_row, res, value=raw)
            conflicts.append(c)
            cid_choice = c["choice"]
        elif kind == "boss":
            r["mgr"] = node_of_boss(int(val))
            continue
        else:
            r["mgr"] = node_of_row(int(val))
            continue
        if cid_choice is None:
            r["mgr"] = "pending"
        elif cid_choice == "none":
            r["mgr"] = None
        elif cid_choice.startswith("row:") and cid_choice[4:].isdigit() and int(cid_choice[4:]) in by_n \
                and int(cid_choice[4:]) != r["n"]:
            r["mgr"] = node_of_row(int(cid_choice[4:]))
        else:
            r["mgr"] = "pending"
            conflicts[-1]["choice"] = None
    # 4) 环：按生效后的样子沿上级往上走（老板已在某一行选了「留空」的先算进去，环就断在那里）
    cycle_cleared: list[dict[str, Any]] = []
    for r in recs:
        if res.get(f"c:cycle:{r['n']}") == "none" and r["mgr"] not in ("keep", "pending", None):
            r["mgr"] = None
            cycle_cleared.append(r)
    final_mgr: dict[tuple[str, int], tuple[str, int] | None] = {}
    for pid, p in people.items():
        m = p.get("manager_person_id")
        final_mgr[("p", pid)] = ("p", int(m)) if m is not None else None
    for r in recs:
        node = node_of_row(r["n"])
        if r["mgr"] not in ("keep", "pending"):
            final_mgr[node] = r["mgr"]
        elif node not in final_mgr:
            final_mgr[node] = None
    row_nodes = {node_of_row(r["n"]): r for r in recs}
    in_cycle: set[tuple[str, int]] = set()
    for start in row_nodes:
        seen: list[tuple[str, int]] = [start]
        cur = final_mgr.get(start)
        steps = 0
        while cur is not None and steps <= org.MAX_DEPTH:
            if cur in seen:
                in_cycle.update(seen[seen.index(cur):])
                break
            seen.append(cur)
            cur = final_mgr.get(cur)
            steps += 1
    for node in sorted(in_cycle):
        r2 = row_nodes.get(node)
        if r2 is None or r2["mgr"] in ("keep", "pending"):
            continue
        conflicts.append(_conf(f"c:cycle:{r2['n']}", "cycle", r2, pick_row, {}, value=r2["mgr_raw"]))
        r2["mgr"] = "pending"
    for r2 in cycle_cleared:
        conflicts.append(_conf(f"c:cycle:{r2['n']}", "cycle", r2, pick_row, res, value=r2["mgr_raw"]))
    # 5) 差异
    groups: dict[str, list[dict[str, Any]]] = {k: [] for k in ("new", "leave", "manager", "dept", "title",
                                                               "departments", "suggest")}
    unchanged = 0
    matched_pids = {r["pid"] for r in recs if r["pid"] is not None}
    reports = _report_counts(snap)

    def dref(path: list[str]) -> Any:
        if not path:
            return None
        t = tuple(path)
        return path_map[t] if path_map.get(t) is not None else ("new", PJ.join(t))

    def mname(ref: Any) -> str:
        if ref in ("keep", "pending") or ref is None:
            return ""
        return by_n[ref[1]]["name"] if ref[0] == "r" else org.person_name(snap, ref[1])

    def cur_node(pid: int, key: str) -> Any:
        m = people[pid].get(key)
        return ("p", int(m)) if m is not None else None

    def node_eq(a: Any, b: Any) -> bool:
        return bool(a == b)

    left_skipped = 0
    for r in recs:
        dept_target = dref(r["main"]) if dept_on else "keep"
        r["dept_ref"] = dept_target
        r["extra_refs"] = [dref(x) for x in r["extras"]] if dept_on else "keep"
        acct_state = "linked" if r["uid"] is not None else ("suggest" if r["suggest"] is not None else "placeholder")
        base = {"row": r["n"], "name": r["name"], "account": acct_state,
                "suggest": snap["user_names"].get(r["suggest"], "") if r["suggest"] is not None else ""}
        if r["left"]:
            if r["pid"] is not None and people[r["pid"]].get("status") == "active" \
                    and not org.is_boss_person(snap, int(r["pid"])):
                groups["leave"].append({"id": f"leave:{r['pid']}", "person_id": r["pid"], "name": r["name"],
                                        "reason": "status", "user_id": people[r["pid"]].get("user_id"),
                                        "reports": reports.get(int(r["pid"]), 0)})
            elif r["pid"] is None:
                left_skipped += 1
            continue
        if r["pid"] is None:
            groups["new"].append({**base, "id": f"new:{r['n']}", "kind": "new",
                                  "dept": " / ".join(r["main"]) if dept_on else "",
                                  "manager": mname(r["mgr"]), "title": r["title"] if "title" in cmap else "",
                                  "inferred": r["inferred"]})
            continue
        p = people[r["pid"]]
        changed = False
        if p.get("status") == "left":
            groups["new"].append({**base, "id": f"back:{r['n']}", "kind": "back", "person_id": r["pid"],
                                  "dept": " / ".join(r["main"]) if dept_on else "", "manager": mname(r["mgr"]),
                                  "title": r["title"] if "title" in cmap else "", "inferred": r["inferred"]})
            changed = True
        if p.get("user_id") is None and r["uid"] is not None:
            groups["new"].append({**base, "id": f"acct:{r['n']}", "kind": "link", "person_id": r["pid"]})
            changed = True
        elif p.get("user_id") is None and r["suggest"] is not None:
            # 组织里已有的占位、按姓名可能对得上某个账号：单独列「建议」（不算变化·老板点了「对上」才算）
            groups["suggest"].append({**base, "id": f"sug:{r['n']}", "kind": "suggest", "person_id": r["pid"]})
        if dept_on:
            cur_path = org.dept_path(snap, p.get("dept_id")) if org.active_dept(snap, p.get("dept_id")) else []
            same = (dept_target is None and p.get("dept_id") is None) or (
                isinstance(dept_target, int) and dept_target == p.get("dept_id"))
            extras_now = sorted(int(x) for x in p.get("extra_dept_ids") or [])
            extras_new = r["extra_refs"]
            extras_same = all(isinstance(x, int) for x in extras_new) and sorted(extras_new) == extras_now
            if not same or not extras_same:
                groups["dept"].append({"id": f"dept:{r['n']}", "row": r["n"], "person_id": r["pid"],
                                       "name": r["name"], "from": " / ".join(cur_path), "to": " / ".join(r["main"])})
                changed = True
        if r["mgr"] not in ("keep", "pending"):
            cm, cd = cur_node(int(r["pid"]), "manager_person_id"), cur_node(int(r["pid"]), "dotted_person_id")
            new_dot = r["dot"] if r["dot"] != "keep" else cd
            if not node_eq(cm, r["mgr"]) or not node_eq(cd, new_dot):
                groups["manager"].append({"id": f"mgr:{r['n']}", "row": r["n"], "person_id": r["pid"],
                                          "name": r["name"], "from": mname(cm), "to": mname(r["mgr"]),
                                          "dotted": mname(new_dot) if new_dot is not None else "",
                                          "inferred": r["inferred"]})
                changed = True
        if "title" in cmap and r["title"] != (p.get("title") or ""):
            groups["title"].append({"id": f"title:{r['n']}", "row": r["n"], "person_id": r["pid"], "name": r["name"],
                                    "from": p.get("title") or "", "to": r["title"]})
            changed = True
        if not changed:
            unchanged += 1
    for pid, p in sorted(people.items()):
        if pid in matched_pids or p.get("status") != "active" or org.is_boss_person(snap, pid):
            continue
        groups["leave"].append({"id": f"leave:{pid}", "person_id": pid, "name": org.person_name(snap, pid),
                                "reason": "missing", "user_id": p.get("user_id"), "reports": reports.get(pid, 0)})
    if dept_on:
        new_paths = sorted({tuple(r["main"]) for r in recs if r["main"]} | {tuple(x) for r in recs
                                                                            for x in r["extras"] if x},
                           key=lambda t: (len(t), t))
        seen_new: set[tuple[str, ...]] = set()
        for np_ in new_paths:
            for i in range(1, len(np_) + 1):
                sub = np_[:i]
                if sub in seen_new or path_map.get(sub) is not None:
                    continue
                seen_new.add(sub)
                groups["departments"].append({"id": "dnew:" + PJ.join(sub), "kind": "new", "key": PJ.join(sub),
                                              "path": " / ".join(sub)})
        for did, nm in sorted(renames.items()):
            groups["departments"].append({"id": f"dren:{did}", "kind": "rename", "dept_id": did,
                                          "from": " / ".join(org.dept_path(snap, did)), "to": nm})
        for did in archives:
            inside = [org.person_name(snap, q) for q, p in people.items()
                      if p.get("dept_id") == did and p.get("status") == "active" and q not in matched_pids]
            groups["departments"].append({"id": f"darc:{did}", "kind": "archive", "dept_id": did,
                                          "path": " / ".join(org.dept_path(snap, did)), "members_inside": inside[:20]})
    if left_skipped:
        notices.append({"kind": "left_not_in_org", "count": left_skipped})
    if used["skipped_no_name"]:
        notices.append({"kind": "no_name_rows", "count": used["skipped_no_name"]})
    unresolved = [c for c in conflicts if c["choice"] is None]
    summary = {k: len(v) for k, v in groups.items()}
    summary.update(conflicts=len(conflicts), unresolved=len(unresolved), unchanged=unchanged, rows=len(recs))
    effects = {
        "placeholders": sum(1 for x in groups["new"] if x["kind"] == "new" and x["account"] != "linked"),
        "linked": sum(1 for x in groups["new"] if x["account"] == "linked"),
        "leaving_with_reports": [x["name"] for x in groups["leave"] if x["reports"]][:20],
        "routing_changed": False,
    }
    rows_index = [[r["n"], r["name"], " / ".join(r["main"])] for r in recs]
    public = {"summary": summary, "groups": groups, "conflicts": conflicts, "notices": notices, "effects": effects,
              "rows_index": rows_index, "options": {k: v for k, v in used.items() if k != "skipped_no_name"}}
    internal = {"recs": recs, "path_map": path_map, "renames": renames, "archives": archives, "heads": heads,
                "dept_on": dept_on, "mgr_on": mgr_on or infer, "title_on": "title" in cmap,
                "platform": platform}
    return {"public": public, "internal": internal}


def _report_counts(snap: dict[str, Any]) -> dict[int, int]:
    """每人的在职直属下属数（一次算好·离开名单很长时不再逐个全表扫）。"""
    out: dict[int, int] = {}
    for p in snap["people"].values():
        m = p.get("manager_person_id")
        if m is not None and p.get("status") == "active":
            out[int(m)] = out.get(int(m), 0) + 1
    return out


def _infer_head(r: dict[str, Any], heads: dict[tuple[str, ...], int], by_n: dict[int, dict[str, Any]]) -> int | None:
    """「按部门主管推上级」：没写直属上级的人，上级 = 所在部门的主管；主管本人 → 上一级部门的主管。"""
    path = tuple(r["main"])
    while path:
        h = heads.get(path)
        if h is not None and h != r["n"] and h in by_n:
            return h
        path = path[:-1]
    return None


def _match_depts(snap: dict[str, Any], recs: list[dict[str, Any]]) -> tuple[
        dict[tuple[str, ...], int | None], dict[int, str], list[int]]:
    """按路径认同一个部门；同一个上级部门下名字对不上的，按成员重合（≥ 一半）认作「改名」；剩下的现有部门撤销（归档）。"""
    depts = {d: row for d, row in snap["depts"].items() if row.get("archived_at") is None}
    e_kids: dict[int | None, list[int]] = {}
    for d, row in depts.items():
        par = row.get("parent_id")
        e_kids.setdefault(int(par) if par is not None and int(par) in depts else None, []).append(d)
    paths = {tuple(r["main"]) for r in recs if r["main"]} | {tuple(x) for r in recs for x in r["extras"] if x}
    n_nodes: set[tuple[str, ...]] = set()
    for t in paths:
        for i in range(1, len(t) + 1):
            n_nodes.add(t[:i])
    n_kids: dict[tuple[str, ...], list[str]] = {}
    for t in sorted(n_nodes):
        n_kids.setdefault(t[:-1], []).append(t[-1])
    # 成员：现有部门子树里的在职者 / 文件里主部门落在新子树里的已有成员
    cur_members: dict[int, set[int]] = {}
    for pid, p in snap["people"].items():
        d = p.get("dept_id")
        if p.get("status") != "active" or d is None or int(d) not in depts:
            continue
        x: int | None = int(d)
        hops = 0
        while x is not None and hops <= org.MAX_DEPTH:
            cur_members.setdefault(x, set()).add(pid)
            par = depts[x].get("parent_id") if x in depts else None
            x = int(par) if par is not None and int(par) in depts else None
            hops += 1
    new_members: dict[tuple[str, ...], set[int]] = {}
    for r in recs:
        if r.get("pid") is None or not r["main"]:
            continue
        t = tuple(r["main"])
        for i in range(1, len(t) + 1):
            new_members.setdefault(t[:i], set()).add(int(r["pid"]))
    path_map: dict[tuple[str, ...], int | None] = {}
    renames: dict[int, str] = {}
    archives: list[int] = []

    def archive_tree(d: int) -> None:
        archives.append(d)
        for k in sorted(e_kids.get(d, [])):
            archive_tree(k)

    def rec(e_par: int | None, n_par: tuple[str, ...], depth: int) -> None:
        ek = sorted(e_kids.get(e_par, []))
        nk = sorted(set(n_kids.get(n_par, [])))
        left_e = [d for d in ek]
        left_n = list(nk)
        pairs: list[tuple[int, str]] = []
        for nm in nk:
            hit = next((d for d in left_e if depts[d]["name"] == nm), None)
            if hit is not None:
                pairs.append((hit, nm))
                left_e.remove(hit)
                left_n.remove(nm)
        scored: list[tuple[float, int, str]] = []
        for d in left_e:
            em = cur_members.get(d, set())
            if not em:
                continue
            for nm in left_n:
                ov = len(em & new_members.get(n_par + (nm,), set()))
                if ov and ov * 2 >= len(em):
                    scored.append((ov / len(em), d, nm))
        scored.sort(key=lambda x: (-x[0], x[1], x[2]))
        for _s, d, nm in scored:
            if d in left_e and nm in left_n:
                pairs.append((d, nm))
                renames[d] = nm
                left_e.remove(d)
                left_n.remove(nm)
        for d, nm in pairs:
            path_map[n_par + (nm,)] = d
            if depth < org.MAX_DEPTH:
                rec(d, n_par + (nm,), depth + 1)
        for d in left_e:
            archive_tree(d)
    rec(None, (), 0)
    return path_map, renames, archives


# ── 管理员看导入预览（A）──────────────────────────────────────────────
# 老板指定的管理员（org_admins·只管某几个部门）导入时：预览里只显示他范围内的人和部门；范围外的变化只给人数
# （「另有 N 人不在你的管理范围」），不出现名字、手机、邮箱等任何信息；提交时照旧整批拒（看不见就没法取消勾选）。
# 「范围内」与生效时的整批核对（org_grants.import_scope_check）同一口径：这个人改之前、改之后的部门都在范围里
# （新建的部门要挂在范围里的部门下面），且不是管理员自己、不是老板。老板导入不经过这里＝逐字节同原来。
ViewFn = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
CHANGE_GROUPS = ("new", "leave", "manager", "dept", "title")
OUT_OF_SCOPE_PEOPLE = "另有 {n} 人不在你的管理范围"          # 前端同一句（OrgPanel·英 / 马词典按句型登记）
OUT_OF_SCOPE_DEPTS = "另有 {n} 个部门不在你的管理范围"


class Viewer:
    """管理员视角（老板 = None）：只认他自己上传的批次（别人的批次一律当不存在）+ 预览按范围过滤。"""

    def __init__(self, uid: int, view: ViewFn) -> None:
        self.uid = int(uid)
        self.view = view


def scope_view(plan: dict[str, Any], snap: dict[str, Any], inside: set[int], blocked: set[int]) -> dict[str, Any]:
    """完整预览（build_plan 的返回·含 internal）→ 管理员能看的那份（结构同 public）+ out_of_scope 人数 / 部门数。
    inside = 范围里的部门（含子部门）；blocked = 不许他动的账号（老板 + 他自己）。纯函数。"""
    pub, it = plan["public"], plan["internal"]
    path_map: dict[tuple[str, ...], int | None] = it.get("path_map") or {}
    people = snap["people"]
    recs = {int(r["n"]): r for r in it.get("recs") or []}

    def dept_ok(ref: Any) -> bool:
        if ref is None or ref in ("keep", "pending"):
            return False
        if isinstance(ref, int):
            return ref in inside
        t = tuple(str(ref[1]).split(PJ))          # 这次新建的部门：看最近的现有上级部门
        for i in range(len(t), 0, -1):
            got = path_map.get(t[:i])
            if got is not None:
                return int(got) in inside
        return False

    def uid_ok(u: Any) -> bool:
        return u is None or int(u) not in blocked

    def person_ok(pid: Any) -> bool:
        p = people.get(int(pid)) if pid is not None else None
        if not p:
            return False
        return uid_ok(p.get("user_id")) and p.get("dept_id") is not None and int(p["dept_id"]) in inside

    def row_ok(n: Any) -> bool:
        r = recs.get(int(n)) if n is not None else None
        if r is None:
            return False
        ref = r.get("dept_ref", "keep")
        if r.get("pid") is None:                  # 新人：落在哪个部门
            return uid_ok(r.get("uid")) and dept_ok(ref)
        return person_ok(r["pid"]) and uid_ok(r.get("uid")) and (ref == "keep" or dept_ok(ref))

    def key_of_row(n: Any) -> tuple[str, int]:
        r = recs.get(int(n)) if n is not None else None
        if r is not None and r.get("pid") is not None:
            return ("p", int(r["pid"]))
        return ("r", int(n) if n is not None else -1)

    def item_ok(g: str, x: dict[str, Any]) -> bool:
        if g == "leave":
            return person_ok(x.get("person_id"))
        if g == "departments":
            if x["kind"] == "new":
                return dept_ok(("new", x["key"]))
            return x.get("dept_id") is not None and int(x["dept_id"]) in inside
        return row_ok(x.get("row"))

    hidden_people: set[tuple[str, int]] = set()
    hidden_depts = 0
    groups: dict[str, list[dict[str, Any]]] = {}
    for g, items in pub["groups"].items():
        keep: list[dict[str, Any]] = []
        for x in items:
            if item_ok(g, x):
                keep.append(x)
            elif g == "departments":
                hidden_depts += 1
            elif g in CHANGE_GROUPS:
                hidden_people.add(("p", int(x["person_id"])) if g == "leave" else key_of_row(x.get("row")))
        groups[g] = keep
    visible_rows = {int(n) for n in recs if row_ok(n)}
    conflicts: list[dict[str, Any]] = []
    for c in pub["conflicts"]:
        rows = [int(o["row"]) for o in c["options"] if o.get("row") is not None]
        ok = row_ok(c.get("row"))
        kind = str(c.get("kind") or "")
        ref = str(c.get("id") or "").split(":")
        if ok and kind in ("acct", "dup"):        # 值里是 Lucia 那边的账号 / 人名：那个人也要在范围里，几行也都要看得见
            target = int(ref[2]) if len(ref) > 2 and ref[2].lstrip("-").isdigit() else None
            pid = snap["uid_pid"].get(target) if (kind == "acct" and target is not None) else target
            ok = (kind != "acct" or uid_ok(target)) and person_ok(pid) and all(n in visible_rows for n in rows)
        if not ok:
            if c.get("choice") is None:
                hidden_people.add(key_of_row(c.get("row")))
            continue
        conflicts.append({**c, "options": [o for o in c["options"] if o.get("row") is None
                                           or int(o["row"]) in visible_rows]})
    changed_rows = {int(x["row"]) for g in ("new", "manager", "dept", "title") for x in groups[g]
                    if x.get("row") is not None}
    unchanged = sum(1 for n, r in recs.items() if n in visible_rows and not r.get("left")
                    and r.get("pid") is not None and n not in changed_rows)
    summary = {k: len(v) for k, v in groups.items()}
    summary.update(conflicts=len(conflicts), unresolved=sum(1 for c in conflicts if c["choice"] is None),
                   unchanged=unchanged, rows=pub["summary"].get("rows", len(recs)))
    eff = pub.get("effects") or {}
    effects = {
        "placeholders": sum(1 for x in groups["new"] if x.get("kind") == "new" and x.get("account") != "linked"),
        "linked": sum(1 for x in groups["new"] if x.get("account") == "linked"),
        "leaving_with_reports": [x["name"] for x in groups["leave"] if x.get("reports")][:20],
        "routing_changed": bool(eff.get("routing_changed")),
    }
    return {"summary": summary, "groups": groups, "conflicts": conflicts, "notices": pub.get("notices") or [],
            "effects": effects, "rows_index": [r for r in pub.get("rows_index") or [] if int(r[0]) in visible_rows],
            "options": pub.get("options") or {},
            "out_of_scope": {"people": len(hidden_people), "departments": hidden_depts}}


def hidden_changes(shown: dict[str, Any]) -> bool:
    """管理员看不见的变化（范围外的人 / 部门）：有就整批拒——他没法逐条取消勾选（提交时照旧整批拒）。"""
    oos = shown.get("out_of_scope") or {}
    return bool(oos.get("people") or oos.get("departments"))


# ── 生效（在内存里先算出生效后的完整样子、校验、再写库）──────────────────────────────────────
def final_state(plan: dict[str, Any], snap: dict[str, Any], excluded: set[str],
                eid: int, by: str) -> dict[str, Any]:
    """→ {"depts": 生效后部门(新部门编号为负), "people": 生效后人(新人编号为负), "new_depts": [负编号…按先后],
          "new_people": [负编号…], "leaving_uids": set}。校验不过抛 OrgImportError。"""
    pub, it = plan["public"], plan["internal"]
    valid_ids = {x["id"] for g in pub["groups"].values() for x in g}
    bad = excluded - valid_ids
    if bad:
        raise OrgImportError("bad_item")
    depts = {d: dict(row) for d, row in snap["depts"].items()}
    people = {p: {**row, "extra_dept_ids": list(row["extra_dept_ids"]), "match_hashes": list(row["match_hashes"])}
              for p, row in snap["people"].items()}
    now = datetime.now(UTC)
    platform = it["platform"] if it["platform"] in org.SOURCES else "other"
    new_depts: list[int] = []
    path_id: dict[tuple[str, ...], int] = {}
    for t, d in it["path_map"].items():
        if d is not None:
            path_id[t] = d
    nd = 0
    for item in [x for x in pub["groups"]["departments"] if x["kind"] == "new"]:
        t = tuple(item["key"].split(PJ))
        if item["id"] in excluded:
            continue
        par = t[:-1]
        if par and par not in path_id:
            continue                          # 上级部门没建（被排除）→ 这个也建不了
        nd -= 1
        depts[nd] = {"dept_id": nd, "enterprise_id": eid, "name": t[-1], "parent_id": path_id.get(par) if par
                     else None, "head_person_id": None, "sort_no": 0, "source": platform,
                     "ext_path": "/".join(t), "archived_at": None}
        path_id[t] = nd
        new_depts.append(nd)
    for did, nm in it["renames"].items():
        if f"dren:{did}" not in excluded:
            depts[did]["name"] = nm
    for t, d in path_id.items():
        if d > 0 and not (d in it["renames"] and f"dren:{d}" in excluded):
            depts[d]["ext_path"] = "/".join(t)
    for did in it["archives"]:
        if f"darc:{did}" not in excluded:
            depts[did]["archived_at"] = now

    def resolve_dept(ref: Any, cur: Any) -> Any:
        if ref == "keep":
            return cur
        if ref is None:
            return None
        if isinstance(ref, int):
            return ref
        t = tuple(str(ref[1]).split(PJ))
        return path_id.get(t, cur)

    recs = it["recs"]
    row_pid: dict[int, int] = {}
    new_people: list[int] = []
    npid = 0
    leaving: set[int] = set()
    for r in recs:
        if r["left"]:
            pid = r["pid"]
            if pid is not None and f"leave:{pid}" not in excluded and f"leave:{pid}" in valid_ids:
                people[pid].update(status="left", left_at=now, updated_by=by)
                if people[pid].get("user_id") is not None:
                    leaving.add(int(people[pid]["user_id"]))
            continue
        ident: dict[str, Any] = {"ext_platform": platform}
        if r["key_hash"]:
            ident["ext_key_hash"] = r["key_hash"]
        if r["hashes"]:
            ident["match_hashes"] = list(r["hashes"])
        if r["pid"] is None:
            if f"new:{r['n']}" in excluded:
                continue
            npid -= 1
            people[npid] = org.new_person(
                eid, person_id=npid, user_id=r["uid"], display_name=r["name"], ext_key_hash=r["key_hash"],
                match_hashes=list(r["hashes"]),
                dept_id=resolve_dept(r["dept_ref"], None),
                extra_dept_ids=[x for x in (resolve_dept(e, None) for e in r["extra_refs"]) if x is not None]
                if r["extra_refs"] != "keep" else [],
                title=r["title"] if it["title_on"] else "", source=platform, updated_by=by, ext_platform=platform)
            row_pid[r["n"]] = npid
            new_people.append(npid)
            continue
        pid = int(r["pid"])
        row_pid[r["n"]] = pid
        p = people[pid]
        before = dict(p)
        p.update(ident)
        if f"back:{r['n']}" in valid_ids and f"back:{r['n']}" not in excluded:
            p.update(status="active", left_at=None)
        if f"acct:{r['n']}" in valid_ids and f"acct:{r['n']}" not in excluded:
            p["user_id"] = r["uid"]
        if f"dept:{r['n']}" in valid_ids and f"dept:{r['n']}" not in excluded:
            p["dept_id"] = resolve_dept(r["dept_ref"], p["dept_id"])
            if r["extra_refs"] != "keep":
                p["extra_dept_ids"] = [x for x in (resolve_dept(e, None) for e in r["extra_refs"]) if x is not None]
        if f"title:{r['n']}" in valid_ids and f"title:{r['n']}" not in excluded:
            p["title"] = r["title"]
        if p != before:
            p["updated_by"] = by

    def resolve_node(ref: Any, cur: Any, fallback_keep: bool) -> Any:
        if ref in ("keep", "pending"):
            return cur
        if ref is None:
            return None
        if ref[0] == "p":
            return int(ref[1])
        got = row_pid.get(int(ref[1]))
        if got is not None:
            return got
        return cur if fallback_keep else None
    for r in recs:
        pid2 = row_pid.get(r["n"])
        if pid2 is None or r["left"]:
            continue
        p = people[pid2]
        is_new = pid2 < 0
        if is_new or (f"mgr:{r['n']}" in valid_ids and f"mgr:{r['n']}" not in excluded):
            p["manager_person_id"] = resolve_node(r["mgr"], p["manager_person_id"] if not is_new else None,
                                                  not is_new)
            if r["dot"] != "keep":
                p["dotted_person_id"] = resolve_node(r["dot"], p["dotted_person_id"] if not is_new else None,
                                                     not is_new)
            if p["dotted_person_id"] == p["manager_person_id"]:
                p["dotted_person_id"] = None
            p["updated_by"] = by
    for item in pub["groups"]["leave"]:
        pid = int(item["person_id"])
        if item["reason"] == "missing" and item["id"] not in excluded:
            people[pid].update(status="left", left_at=now, updated_by=by)
            if people[pid].get("user_id") is not None:
                leaving.add(int(people[pid]["user_id"]))
    for t, h in it["heads"].items():
        d = path_id.get(t)
        hp = row_pid.get(h)
        if d is not None and hp is not None and depts[d].get("archived_at") is None:
            depts[d]["head_person_id"] = hp
    for pid, p in people.items():               # 老板永远在最上面
        if p.get("user_id") is not None and int(p["user_id"]) in snap["boss_uids"]:
            p["manager_person_id"] = None
            p["dotted_person_id"] = None
    _validate_final(depts, people)
    return {"depts": depts, "people": people, "new_depts": new_depts, "new_people": new_people,
            "leaving_uids": leaving}


def _validate_final(depts: dict[int, dict[str, Any]], people: dict[int, dict[str, Any]]) -> None:
    for start in people:
        seen = [start]
        cur = people[start].get("manager_person_id")
        steps = 0
        while cur is not None and steps <= org.MAX_DEPTH:
            cur = int(cur)
            if cur in seen:
                names = [str(people[x].get("display_name") or x) for x in seen[seen.index(cur):]]
                raise OrgImportError("final_cycle", 409, x=" → ".join(names[:6]))
            seen.append(cur)
            cur = people.get(cur, {}).get("manager_person_id")
            steps += 1
    for did, d in depts.items():
        if d.get("archived_at") is None:
            continue
        busy = any(p.get("dept_id") == did and p.get("status") == "active" for p in people.values()) or any(
            k.get("parent_id") == did and k.get("archived_at") is None for k in depts.values())
        if busy:
            raise OrgImportError("final_archived", 409, x=str(d["name"]))


async def write_final(conn: Any, eid: int, snap: dict[str, Any], fin: dict[str, Any]) -> dict[str, int]:
    """把 final_state 写进库（调用方在事务 + 咨询锁里）：新部门（先上级后下级）→ 新人（先不挂上级）→ 改动。"""
    dmap: dict[int, int] = {}
    for nd in fin["new_depts"]:
        d = dict(fin["depts"][nd])
        if d["parent_id"] is not None and d["parent_id"] < 0:
            d["parent_id"] = dmap[d["parent_id"]]
        dmap[nd] = await org.insert_dept(conn, eid, d)

    def rd(x: Any) -> Any:
        return dmap.get(x, x) if isinstance(x, int) and x < 0 else x
    pmap: dict[int, int] = {}
    for npid in fin["new_people"]:
        p = dict(fin["people"][npid])
        p.update(dept_id=rd(p["dept_id"]), extra_dept_ids=[rd(x) for x in p["extra_dept_ids"]],
                 manager_person_id=None, dotted_person_id=None)
        pmap[npid] = await org.insert_person(conn, eid, p)

    def rp(x: Any) -> Any:
        return pmap.get(x, x) if isinstance(x, int) and x < 0 else x
    n_upd = 0
    for did, d in fin["depts"].items():
        if did < 0:
            row = {**d, "dept_id": dmap[did], "parent_id": rd(d["parent_id"]), "head_person_id": rp(d["head_person_id"])}
            if row["head_person_id"] is not None:
                await org.update_dept(conn, eid, row)
            continue
        row = {**d, "head_person_id": rp(d["head_person_id"])}
        old = snap["depts"].get(did)
        if old is None or any(row[k] != old[k] for k in ("name", "parent_id", "head_person_id", "ext_path",
                                                          "source")) or (row["archived_at"] is None) != (
                old.get("archived_at") is None):
            await org.update_dept(conn, eid, row)
            n_upd += 1
    for pid, p in fin["people"].items():
        row = {**p, "person_id": pmap.get(pid, pid), "dept_id": rd(p["dept_id"]),
               "extra_dept_ids": [rd(x) for x in p["extra_dept_ids"]],
               "manager_person_id": rp(p["manager_person_id"]), "dotted_person_id": rp(p["dotted_person_id"])}
        if pid < 0:
            if row["manager_person_id"] is not None or row["dotted_person_id"] is not None:
                await org.update_person(conn, eid, row)
            continue
        old = snap["people"].get(pid)
        if old is None or any(row[k] != old[k] for k in org.PERSON_COLS if k not in ("person_id", "enterprise_id",
                                                                                      "updated_by", "left_at")):
            await org.update_person(conn, eid, row)
            n_upd += 1
    return {"new_depts": len(dmap), "new_people": len(pmap), "updated": n_upd}


# ── 库：批次 / 模板 ──────────────────────────────────────────────────────────────────────
BATCH_COLS = ("batch_id", "enterprise_id", "platform", "filename_enc", "file_sha256", "column_map", "preview_enc",
              "summary", "before_enc", "status", "created_by_uid", "applied_by_uid", "created_at", "applied_at")
SQL_BATCH_INSERT = ("INSERT INTO org_import_batches(enterprise_id, platform, filename_enc, file_sha256, column_map, "
                    "preview_enc, summary, status, created_by_uid) VALUES($1,$2,$3,$4,$5::jsonb,$6,$7::jsonb,"
                    "'preview',$8) RETURNING batch_id")
SQL_BATCH_GET = f"SELECT {', '.join(BATCH_COLS)} FROM org_import_batches WHERE batch_id=$1 AND enterprise_id=$2"
SQL_BATCH_BY_SHA = ("SELECT batch_id FROM org_import_batches WHERE enterprise_id=$1 AND file_sha256=$2 "
                    "AND status='preview' ORDER BY batch_id DESC LIMIT 1")
SQL_BATCH_SAVE = ("UPDATE org_import_batches SET column_map=$3::jsonb, preview_enc=$4, summary=$5::jsonb, "
                  "before_enc=$6, status=$7, applied_by_uid=$8, applied_at=$9 WHERE batch_id=$1 AND enterprise_id=$2")
SQL_BATCH_LIST = ("SELECT batch_id, platform, filename_enc, status, summary, created_at, applied_at, "
                  "(before_enc<>'') AS has_before FROM org_import_batches WHERE enterprise_id=$1 "
                  "ORDER BY batch_id DESC LIMIT 20")
SQL_BATCH_BLOBS = ("SELECT batch_id, enterprise_id FROM org_import_batches "
                   "WHERE preview_enc<>'' OR before_enc<>''")
SQL_TPL_GET = "SELECT column_map FROM org_import_templates WHERE enterprise_id=$1 AND platform=$2"
SQL_TPL_UPSERT = ("INSERT INTO org_import_templates(enterprise_id, platform, column_map) VALUES($1,$2,$3::jsonb) "
                  "ON CONFLICT (enterprise_id, platform) DO UPDATE SET column_map=EXCLUDED.column_map, updated_at=now()")
SQL_USER_ACCOUNTS = "SELECT user_id, name, role, status, account FROM app_users WHERE enterprise_id=$1"
SQL_ENT_NAME = "SELECT name FROM enterprises WHERE enterprise_id=$1"


def _j(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return {}
    return v if v is not None else {}


def _enc(obj: Any) -> str:
    from poc_pharma.shared import field_crypto
    return field_crypto.encrypt(json.dumps(obj, ensure_ascii=False, default=str))


def _dec(blob: str) -> Any:
    from poc_pharma.shared import field_crypto
    if not blob:
        return None
    try:
        return json.loads(field_crypto.decrypt(blob))
    except ValueError:
        return None


def _aware(v: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    if isinstance(v, datetime) and v.tzinfo is None:
        v = v.replace(tzinfo=UTC)
    return v if isinstance(v, datetime) else None


async def _save(conn: Any, b: dict[str, Any]) -> None:
    await conn.execute(SQL_BATCH_SAVE, int(b["batch_id"]), int(b["enterprise_id"]),
                       json.dumps(b["column_map"] or {}, ensure_ascii=False), b["preview_enc"],
                       json.dumps(b["summary"] or {}, ensure_ascii=False), b["before_enc"], b["status"],
                       b["applied_by_uid"], b["applied_at"])


async def _get(conn: Any, eid: int, batch_id: int) -> dict[str, Any]:
    row = await conn.fetchrow(SQL_BATCH_GET, int(batch_id), eid)
    if row is None:
        raise OrgImportError("no_batch", 404)
    b = {c: row[c] for c in BATCH_COLS}
    b["column_map"] = _j(b["column_map"])
    b["summary"] = _j(b["summary"])
    return b


def _expire_if_old(b: dict[str, Any]) -> bool:
    now = datetime.now(UTC)
    created = _aware(b["created_at"]) or now
    changed = False
    if b["status"] == "preview" and now - created > PREVIEW_TTL:
        b["status"], b["preview_enc"] = "expired", ""
        changed = True
    if b["status"] in ("discarded", "expired", "undone", "applied") and b["preview_enc"]:
        b["preview_enc"] = ""
        changed = True
    applied = _aware(b["applied_at"])
    if b["before_enc"] and (b["status"] != "applied" or (applied and now - applied > UNDO_TTL)):
        b["before_enc"] = ""
        changed = True
    return changed


async def _load_ctx(conn: Any, eid: int, hm: Hm) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    snap = await org.load_snap(conn, eid)
    users = [dict(u) for u in await conn.fetch(SQL_USER_ACCOUNTS, eid)]
    ent = ""
    try:
        ent = str(await conn.fetchval(SQL_ENT_NAME, eid) or "")
    except Exception:  # noqa: BLE001
        ent = ""
    return snap, users, ent


def _base_fp(snap: dict[str, Any], users: list[dict[str, Any]], hm: Hm) -> str:
    """预览时的底子：组织指纹 + 账号名单（编号 / 姓名 / 角色 / 状态 / 账号 HMAC）。生效前核对没变过。"""
    us = []
    for u in sorted(users, key=lambda x: int(x["user_id"])):
        c = account_canon(str(u.get("account") or ""))
        us.append([int(u["user_id"]), str(u.get("name") or ""), str(u.get("role") or ""), str(u.get("status") or ""),
                   hm(c[0], c[1]) if c else ""])
    blob = json.dumps([org.fingerprint(snap), us], ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _upload_view(b: dict[str, Any], st: dict[str, Any], resumed: bool) -> dict[str, Any]:
    t = st["table"]
    out: dict[str, Any] = {
        "batch_id": int(b["batch_id"]), "platform": b["platform"], "resumed": resumed,
        "stage": "mapped" if st.get("plan") else "uploaded", "header_row": t["header_row"],
        "columns": t["columns"], "guess": st["guess"], "sample": sample_rows(t), "rows": len(t["rows"]),
        "warnings": st.get("warnings", []),
    }
    if st.get("plan"):
        out.update(column_map=st["cmap"], plan=st["plan"])
    return out


def _mine(b: dict[str, Any], viewer: Viewer | None) -> bool:
    """老板（viewer=None）什么批次都认；管理员只认自己上传的。"""
    if viewer is None:
        return True
    by = b.get("created_by_uid")
    return by is not None and int(by) == viewer.uid


def _own(b: dict[str, Any], viewer: Viewer | None) -> None:
    if not _mine(b, viewer):
        raise OrgImportError("no_batch", 404)


async def _viewed(conn: Any, eid: int, b: dict[str, Any], st: dict[str, Any], viewer: Viewer | None,
                  out: dict[str, Any]) -> dict[str, Any]:
    """管理员看已存的预览：按此刻的组织重算一遍再过滤（存下来的那份是全量的）；老板原样返回。"""
    if viewer is None or not out.get("plan") or not st.get("cmap"):
        return out
    hm = make_hm(await pepper(), eid)
    snap, users, ent = await _load_ctx(conn, eid, hm)
    plan = await asyncio.to_thread(_plan_for, st, snap, users, hm, ent, b["platform"])
    return {**out, "plan": viewer.view(plan, snap)}


async def upload(eid: int, by_uid: int | None, platform: str, filename: str, raw: bytes,
                 viewer: Viewer | None = None) -> dict[str, Any]:
    """viewer（管理员）：同一份文件只回到他自己上传的那次预览（别人的批次当不存在·另起一批），预览按范围过滤。"""
    if platform not in PLATFORMS:
        raise OrgImportError("bad_platform")
    if not raw:
        raise OrgImportError("empty")
    if len(raw) > MAX_BYTES:
        raise OrgImportError("too_big")
    sha = hashlib.sha256(raw).hexdigest()
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await org.ensure(conn)
        hit = await conn.fetchval(SQL_BATCH_BY_SHA, eid, sha)
        if hit is not None:
            b = await _get(conn, eid, int(hit))
            if _expire_if_old(b):
                await _save(conn, b)
            st = _dec(b["preview_enc"]) if b["status"] == "preview" else None
            if st and _mine(b, viewer):
                return await _viewed(conn, eid, b, st, viewer, _upload_view(b, st, True))
    hm = make_hm(await pepper(), eid)
    rows, warns = await asyncio.to_thread(read_rows, raw, filename)
    table = await asyncio.to_thread(build_table, rows, hm)
    del rows
    async with db_client.get_connection() as conn:
        tpl = await conn.fetchrow(SQL_TPL_GET, eid, platform)
        guess = guess_columns(table["columns"], platform)
        if tpl is not None:
            saved = {k: v for k, v in _j(tpl["column_map"]).items() if k in FIELDS and v in table["columns"]}
            if "name" in saved and any(f in saved for f in ID_FIELDS):
                guess = saved
        st = {"v": 1, "table": table, "warnings": warns, "guess": guess, "cmap": None, "opts": {}, "res": {},
              "base_fp": "", "plan": None}
        bid = await conn.fetchval(SQL_BATCH_INSERT, eid, platform, _enc(filename[:200]), sha,
                                  json.dumps(guess, ensure_ascii=False), _enc(st),
                                  json.dumps({"rows": len(table["rows"])}), by_uid)
    b = {"batch_id": int(bid), "platform": platform}
    org._log("org_import_upload", eid, batch_id=int(bid), rows=len(table["rows"]), platform=platform, by_uid=by_uid)
    return _upload_view(b, st, False)


async def _open_preview(conn: Any, eid: int, batch_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    b = await _get(conn, eid, batch_id)
    if _expire_if_old(b):
        await _save(conn, b)
        raise OrgImportError("expired", 410)
    if b["status"] == "expired":
        raise OrgImportError("expired", 410)
    if b["status"] != "preview":
        raise OrgImportError("not_preview", 409)
    st = _dec(b["preview_enc"])
    if not st:
        raise OrgImportError("expired", 410)
    return b, st


def _plan_for(st: dict[str, Any], snap: dict[str, Any], users: list[dict[str, Any]], hm: Hm, ent: str,
              platform: str) -> dict[str, Any]:
    return build_plan(st["table"], st["cmap"], st["opts"], st["res"], snap, users, hm, ent, platform)


async def _replan(eid: int, batch_id: int, mutate: Callable[[dict[str, Any]], None],
                  check: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
                  viewer: Viewer | None = None) -> dict[str, Any]:
    from poc_pharma.db import db_client
    hm = make_hm(await pepper(), eid)
    async with db_client.get_connection() as conn:
        await org.ensure(conn)
        async with conn.transaction():
            await conn.execute(org.SQL_LOCK, eid)          # 同一企业的预览改动排队（两个窗口同时处理冲突不互相覆盖）
            b, st = await _open_preview(conn, eid, batch_id)
            _own(b, viewer)
            snap, users, ent = await _load_ctx(conn, eid, hm)
            if check is not None:
                cur = await asyncio.to_thread(_plan_for, st, snap, users, hm, ent, b["platform"]) if st.get("cmap") \
                    else None
                # 管理员只能处理他看得见的冲突、只能从他看得见的行里挑上级
                check(st, (viewer.view(cur, snap) if viewer is not None else cur["public"]) if cur else {})
            mutate(st)
            plan = await asyncio.to_thread(_plan_for, st, snap, users, hm, ent, b["platform"])
            st["plan"] = plan["public"]
            st["base_fp"] = _base_fp(snap, users, hm)
            b["preview_enc"] = _enc(st)
            b["column_map"] = st["cmap"]
            b["summary"] = {"rows": len(st["table"]["rows"]), **plan["public"]["summary"]}
            await _save(conn, b)
            shown = viewer.view(plan, snap) if viewer is not None else st["plan"]
    return {"batch_id": int(batch_id), "column_map": st["cmap"], "plan": shown}


async def map_columns(eid: int, by_uid: int | None, batch_id: int, column_map: dict[str, str],
                      opts: dict[str, Any], viewer: Viewer | None = None) -> dict[str, Any]:
    def mutate(st: dict[str, Any]) -> None:
        st["cmap"] = check_map(column_map, st["table"]["columns"])
        st["opts"] = {k: v for k, v in opts.items() if k in ("dept_sep", "strip_root", "infer_from_dept_head",
                                                                "left_values") and v is not None}
        st["res"] = {}
    out = await _replan(eid, batch_id, mutate, viewer=viewer)
    org._log("org_import_map", eid, batch_id=int(batch_id), fields=sorted(out["column_map"]), by_uid=by_uid)
    return out


async def resolve(eid: int, by_uid: int | None, batch_id: int, cid: str, choice: str,
                  viewer: Viewer | None = None) -> dict[str, Any]:
    def check(st: dict[str, Any], plan: dict[str, Any]) -> None:
        if not st.get("cmap"):
            raise OrgImportError("not_mapped", 409)
        if cid.startswith("link:"):
            n = cid[5:]
            ok = any(str(x.get("row")) == n and x.get("suggest")
                     for x in plan["groups"]["new"] + plan["groups"].get("suggest", []))
            if not ok or choice not in ("link", "skip"):
                raise OrgImportError("bad_choice")
            return
        c = next((x for x in plan["conflicts"] if x["id"] == cid), None)
        if c is None or c["auto"]:
            raise OrgImportError("bad_conflict")
        valid = {o["choice"] for o in c["options"]}
        if choice not in valid:
            rows = {int(x[0]) for x in plan["rows_index"]}
            if not (c["kind"] in ANY_ROW_KINDS and choice.startswith("row:")
                    and choice[4:].isdigit() and int(choice[4:]) in rows and int(choice[4:]) != c["row"]):
                raise OrgImportError("bad_choice")

    def mutate(st: dict[str, Any]) -> None:
        st["res"][cid] = choice
    out = await _replan(eid, batch_id, mutate, check, viewer=viewer)
    org._log("org_import_resolve", eid, batch_id=int(batch_id), kind=cid.split(":")[1] if ":" in cid else cid,
             by_uid=by_uid)
    return out


async def apply(eid: int, by_uid: int | None, batch_id: int, excluded: list[str],
                also_disable_uids: list[int],
                scope_check: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
                viewer: Viewer | None = None) -> dict[str, Any]:
    """确认生效：一个事务写入 + 生效前快照。返回 (结果, 要一并停用的账号)。停用由接口层走「停用员工」同一函数。scope_check（
    组织架构·管理员导入）：在内存里算出生效后的样子之后、写库之前调 (改之前, 改之后)，改到范围外就抛错（整个事务回滚·
    一行都不写）；老板导入不传 = 与原来逐字节相同。viewer（A）：只认他自己上传的批次；预览里他看不见的范围外变化（人 /
    部门）有任何一条就整批拒——放在「还有冲突没处理」之前判，免得他看到一句处理不了的「还有冲突」。"""
    from poc_pharma.db import db_client
    hm = make_hm(await pepper(), eid)
    by = org._by(by_uid)
    async with db_client.get_connection() as conn:
        await org.ensure(conn)
        async with conn.transaction():
            await conn.execute(org.SQL_LOCK, eid)
            b, st = await _open_preview(conn, eid, batch_id)
            _own(b, viewer)
            if not st.get("cmap"):
                raise OrgImportError("not_mapped", 409)
            snap, users, ent = await _load_ctx(conn, eid, hm)
            if _base_fp(snap, users, hm) != st.get("base_fp"):
                raise OrgImportError("changed_since", 409)
            plan = await asyncio.to_thread(_plan_for, st, snap, users, hm, ent, b["platform"])
            if viewer is not None and hidden_changes(viewer.view(plan, snap)):
                raise OrgImportError("out_of_scope", 403)
            if plan["public"]["summary"]["unresolved"]:
                raise OrgImportError("unresolved", 409)
            fin = final_state(plan, snap, set(excluded), eid, by)
            if scope_check is not None:
                scope_check(snap, fin)
            bad = [u for u in also_disable_uids if int(u) not in fin["leaving_uids"] or int(u) in snap["boss_uids"]]
            if bad:
                raise OrgImportError("disable_not_leaving")
            counts = await write_final(conn, eid, snap, fin)
            after = await org.load_snap(conn, eid)
            b.update(status="applied", preview_enc="", applied_by_uid=by_uid, applied_at=datetime.now(UTC),
                     before_enc=_enc({"before": org.serialize(snap), "after_fp": org.fingerprint(after)}),
                     summary={**plan["public"]["summary"], "excluded": len(excluded), **counts})
            await _save(conn, b)
            await conn.execute(SQL_TPL_UPSERT, eid, b["platform"], json.dumps(st["cmap"], ensure_ascii=False))
    await org.bump()
    org._log("org_import_apply", eid, batch_id=int(batch_id), excluded=len(excluded), by_uid=by_uid,
             disable_requested=len(also_disable_uids), **counts)
    return {"ok": True, "batch_id": int(batch_id), "applied": counts}


def _restore_rows(items: list[dict[str, Any]], cols: tuple[str, ...]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for it in items:
        row = {c: it.get(c) for c in cols}
        for c in ("archived_at", "left_at"):
            if c in row:
                row[c] = _aware(row[c])
        key = int(row["dept_id"] if "person_id" not in cols else row["person_id"])  # type: ignore[arg-type]
        out[key] = row
    return out


async def undo(eid: int, by_uid: int | None, batch_id: int) -> dict[str, Any]:
    """撤销本次导入：7 天内、之后组织架构没再改过 → 恢复到生效前快照。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await org.ensure(conn)
        async with conn.transaction():
            await conn.execute(org.SQL_LOCK, eid)
            b = await _get(conn, eid, batch_id)
            if b["status"] != "applied":
                raise OrgImportError("undo_not_applied", 409)
            applied = _aware(b["applied_at"])
            saved = _dec(b["before_enc"])
            if not saved or applied is None or datetime.now(UTC) - applied > UNDO_TTL:
                raise OrgImportError("undo_expired", 409)
            cur = await org.load_snap(conn, eid)
            if org.fingerprint(cur) != saved.get("after_fp"):
                raise OrgImportError("undo_changed", 409)
            bd = _restore_rows(saved["before"]["depts"], org.DEPT_COLS)
            bp = _restore_rows(saved["before"]["people"], org.PERSON_COLS)
            for pid, p in bp.items():                       # 1) 原有的人恢复原样（只指向原有的部门 / 人）
                if pid in cur["people"] and p != {c: cur["people"][pid].get(c) for c in org.PERSON_COLS}:
                    await org.update_person(conn, eid, p)
            extra_p = [pid for pid in cur["people"] if pid not in bp]
            for pid in extra_p:                             # 2) 这次新建的人：先解开互相的上级，再删
                p = {**cur["people"][pid], "manager_person_id": None, "dotted_person_id": None}
                await org.update_person(conn, eid, p)
            for pid in extra_p:
                await conn.execute(org.SQL_PERSON_DELETE, pid, eid)
            extra_d = [d for d in cur["depts"] if d not in bd]
            for d in extra_d:                               # 3) 这次新建的部门：先解开上下级，再删
                await org.update_dept(conn, eid, {**cur["depts"][d], "parent_id": None, "head_person_id": None})
            for d in extra_d:
                await conn.execute(org.SQL_DEPT_DELETE, d, eid)
            for d, row in bd.items():                       # 4) 原有部门恢复（改名 / 撤销都回来）
                if d in cur["depts"]:
                    await org.update_dept(conn, eid, row)
            b.update(status="undone", before_enc="")
            await _save(conn, b)
    await org.bump()
    org._log("org_import_undo", eid, batch_id=int(batch_id), removed_people=len(extra_p), removed_depts=len(extra_d),
             by_uid=by_uid)
    return {"ok": True, "batch_id": int(batch_id), "removed_people": len(extra_p), "removed_depts": len(extra_d)}


async def discard(eid: int, by_uid: int | None, batch_id: int, viewer: Viewer | None = None) -> dict[str, Any]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await org.ensure(conn)
        b = await _get(conn, eid, batch_id)
        _own(b, viewer)
        if b["status"] != "preview":
            raise OrgImportError("not_preview", 409)
        b.update(status="discarded", preview_enc="")
        await _save(conn, b)
    org._log("org_import_discard", eid, batch_id=int(batch_id), by_uid=by_uid)
    return {"ok": True}


async def get_batch(eid: int, batch_id: int, viewer: Viewer | None = None) -> dict[str, Any]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await org.ensure(conn)
        b, st = await _open_preview(conn, eid, batch_id)
        _own(b, viewer)
        return await _viewed(conn, eid, b, st, viewer, _upload_view(b, st, True))


async def list_batches(eid: int, viewer: Viewer | None = None) -> list[dict[str, Any]]:
    """viewer（管理员）：只列他自己上传的批次，且没有「撤销」（撤销导入只老板）。"""
    from poc_pharma.db import db_client
    out: list[dict[str, Any]] = []
    async with db_client.get_connection() as conn:
        await org.ensure(conn)
        rows = await conn.fetch(SQL_BATCH_LIST, eid)
        latest_applied = next((r for r in rows if r["status"] == "applied"), None)
        undo_ok = False
        if latest_applied is not None and latest_applied["has_before"]:
            b = await _get(conn, eid, int(latest_applied["batch_id"]))
            saved = _dec(b["before_enc"])
            applied = _aware(b["applied_at"])
            if saved and applied and datetime.now(UTC) - applied <= UNDO_TTL:
                undo_ok = org.fingerprint(await org.load_snap(conn, eid)) == saved.get("after_fp")
    from poc_pharma.shared import field_crypto
    for r in rows:
        if viewer is not None and (r["created_by_uid"] is None or int(r["created_by_uid"]) != viewer.uid):
            continue
        out.append({"batch_id": int(r["batch_id"]), "platform": r["platform"], "status": r["status"],
                    "filename": field_crypto.decrypt(r["filename_enc"]) if r["filename_enc"] else "",
                    "summary": _j(r["summary"]), "created_at": org._ts(r["created_at"]),
                    "applied_at": org._ts(r["applied_at"]),
                    "can_undo": bool(viewer is None and undo_ok and latest_applied is not None
                                     and r["batch_id"] == latest_applied["batch_id"])})
    return out


def _csv_cell(v: Any) -> str:
    s = str(v) if v is not None else ""
    return ("'" + s) if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


DIFF_LABELS = {"new": "新增成员", "back": "重新加入", "link": "对上账号", "leave": "离开", "manager": "换上级",
               "dept": "换部门", "title": "职务变化", "dnew": "部门新增", "dren": "部门改名", "darc": "部门撤销",
               "conflict": "需处理"}


async def diff_csv(eid: int, batch_id: int, viewer: Viewer | None = None) -> str:
    """差异导出 CSV（单元格防公式注入；手机 / 邮箱本来就只有打码后的样子）。管理员：只导范围内的，范围外只写人数。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await org.ensure(conn)
        b, st = await _open_preview(conn, eid, batch_id)
        _own(b, viewer)
        plan = (await _viewed(conn, eid, b, st, viewer, {"plan": st.get("plan")}))["plan"]
    if not plan:
        raise OrgImportError("not_mapped", 409)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["类型", "行号", "姓名", "原来", "改成", "说明"])
    g = plan["groups"]
    for x in g["new"]:
        w.writerow([_csv_cell(v) for v in (DIFF_LABELS.get(x.get("kind", "new"), "新增成员"), x.get("row"), x["name"],
                                           "", x.get("dept", ""), x.get("manager", ""))])
    for x in g["leave"]:
        w.writerow([_csv_cell(v) for v in (DIFF_LABELS["leave"], "", x["name"], "", "", x["reason"])])
    for k in ("manager", "dept", "title"):
        for x in g[k]:
            w.writerow([_csv_cell(v) for v in (DIFF_LABELS[k], x.get("row"), x["name"], x.get("from", ""),
                                               x.get("to", ""), "")])
    for x in g["departments"]:
        lab = {"new": "dnew", "rename": "dren", "archive": "darc"}[x["kind"]]
        w.writerow([_csv_cell(v) for v in (DIFF_LABELS[lab], "", x.get("path") or x.get("from", ""),
                                           x.get("from", ""), x.get("to", ""), "")])
    for c in plan["conflicts"]:
        w.writerow([_csv_cell(v) for v in (DIFF_LABELS["conflict"], c.get("row"), c.get("name"), c.get("value"),
                                           c.get("choice") or "", c["kind"])])
    oos = plan.get("out_of_scope") or {}
    for k, label in (("people", OUT_OF_SCOPE_PEOPLE), ("departments", OUT_OF_SCOPE_DEPTS)):
        if oos.get(k):
            w.writerow([_csv_cell(v) for v in ("说明", "", "", "", "", label.format(n=int(oos[k])))])
    return buf.getvalue()


async def purge() -> int:
    """到期清理：预览满 24 小时清空、生效前快照满 7 天清空（以及放弃 / 撤销后残留的数据）。"""
    from poc_pharma.db import db_client
    n = 0
    try:
        async with db_client.get_connection() as conn:
            await org.ensure(conn)
            for r in await conn.fetch(SQL_BATCH_BLOBS):
                b = await _get(conn, int(r["enterprise_id"]), int(r["batch_id"]))
                if _expire_if_old(b):
                    await _save(conn, b)
                    n += 1
    except Exception as exc:  # noqa: BLE001
        print(f"[org_import] 到期清理失败(下一趟再试): {type(exc).__name__}")
    return n


async def loop() -> None:
    """main 生命周期里每小时一趟。ORG_IMPORT_SWEEP_SEC=0 关（关了预览与快照就不会按时清空，别关）。"""
    import time
    try:
        every = int(os.getenv("ORG_IMPORT_SWEEP_SEC", "3600"))
    except ValueError:
        every = 3600
    if every <= 0:
        return
    await asyncio.sleep(120)
    while True:
        t0 = time.monotonic()
        await purge()
        await asyncio.sleep(max(60.0, every - (time.monotonic() - t0)))
