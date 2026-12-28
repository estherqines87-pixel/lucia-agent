"""接进销存 / 财务软件（只读）：导出文件「认家认表」+ 列对应 + 只读预览 + 暂存（供确认导入）。

原则：**只读**——永远不往对方软件里写任何东西。本文件不发任何网络请求（锁）：官方接口适配器在 `shared/erp_connect.py`，
凭证没配一律「即将开放」。
现在能做的：客户在自家软件里把「存货 / 客户 / 销售单 / 库存 / 应收 / 记账流水」导出成 Excel / CSV 发上来 → 认出是哪家（各家
列名资料在 `shared/erp_vendors.py`·国内三家按版本区分）哪种表 → 把列对到统一字段（可手动改）→ 给老板 / 经理看预览
（几行样本 + 没对上的列 + 哪些列是按经验对的要核对）→ 确认后由 `shared/erp_batches.py` 记进业务全景（参考层）。
价格红线：预览里受管制 / 敏感品类那几行的单价 / 金额 / 余额 / 成本一律隐藏——名单用宽名单 `compute_guard.restricted_names()`
（品名 / 通用名 / 品牌 / 产品编号 / 批准文号 + 品类名），整行任一格含受管制名即算；**名单读不到 = 所有钱类字段都隐藏**（从严），
文字再过 `rx_scrub` 文本侧兜底。
**不写 Lucia 自己的产品 / 客户 / 订单表**（照旧挂着·取最保守的一边）。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

# 没配加密钥匙（CONVO_ENC_KEY）就不能导入导出文件——与官方接口令牌「没钥匙拒存」同口径。为什么：导出文件里是客户名单 /
# 金额 / 联系方式，上传后要先原样落在服务器暂存盘（最长 24 小时·续跑要用），文件名、电话邮箱税号指纹也都靠这把钥匙；没
# 钥匙 = 这些只能明文或干脆记不了。拒收发生在落盘之前（一个字节都不写）。
NO_KEY_MSG = ("这台服务器还没有配置加密钥匙，暂时不能导入导出文件：文件里有客户名单、金额、联系方式，"
              "上传后要先加密保管才能处理。请联系服务方配置好加密钥匙后再导入。")
DATE_FIELDS: tuple[str, ...] = ("date", "due")     # 统一字段里的日期字段（D2-4·日期格式判定只看这几列）
DATE_SCAN_ROWS = 2000                              # 判日期格式时看开头多少行（大文件也只读开头）
MAX_ROWS = 50_000          # 小文件整读（read_table）的行数上限；大文件导入不受它限·见 import_max_rows()
MAX_ROWS_HARD = 5_000_000
SAMPLE = 8
KINDS = ("products", "customers", "sales", "inventory", "receivables", "journal")
KIND_CN = {"products": "存货 / 商品", "customers": "客户", "sales": "销售单", "inventory": "库存", "receivables": "应收",
           "journal": "记账流水（只作参考）"}
MONEY_FIELDS = {"price", "amount", "balance", "cost", "debit", "credit"}
PII_FIELDS = {"contact", "phone", "email", "address", "tax_id"}
HIDDEN = "【依规不显示】"
# 每种表的统一字段（顺序 = 界面列对应的顺序）与中文名
FIELD_CN: dict[str, dict[str, str]] = {
    "products": {"code": "编号", "name": "名称", "spec": "规格", "unit": "单位", "category": "分类", "price": "售价",
                 "cost": "成本", "barcode": "条码"},
    "customers": {"code": "客户编号", "name": "客户名称", "contact": "联系人", "phone": "电话", "email": "邮箱",
                  "address": "地址", "tax_id": "税号"},
    "sales": {"order_no": "单号", "date": "日期", "customer": "客户", "customer_code": "客户编号", "product_code": "商品编号",
              "product": "商品", "qty": "数量", "price": "单价", "amount": "金额", "currency": "币种"},
    "inventory": {"warehouse": "仓库", "code": "商品编号", "product": "商品", "qty": "数量", "cost": "库存金额"},
    "receivables": {"customer": "客户", "customer_code": "客户编号", "invoice_no": "单据 / 发票号", "date": "日期",
                    "due": "到期日", "amount": "原金额", "balance": "未收余额", "currency": "币种"},
    "journal": {"date": "日期", "amount": "金额", "debit": "借方", "credit": "贷方", "dc": "借贷标记", "account": "科目 / 账户",
                "contra": "对方科目", "doc_no": "单据号", "text": "摘要", "currency": "币种"},
}
# 认出某种表至少要对上的字段（元组里的每一项是「几选一」）
MUST: dict[str, tuple[tuple[str, ...], ...]] = {
    "products": (("name",),), "customers": (("name",),), "sales": (("product",), ("qty",)),
    "inventory": (("product", "code"), ("qty",)), "receivables": (("customer", "customer_code"), ("balance",)),
    "journal": (("amount", "debit", "credit"), ("account", "contra")),
}
# 统一字段 ← 中文通用列名（原样保留 + 本批补的几个通用中文列名·都不属于任何一家·对上了也提示核对）
FIELDS: dict[str, dict[str, tuple[str, ...]]] = {
    "products": {"code": ("存货编码", "物料编码", "商品编号", "商品编码", "货品编号"),
                 "name": ("存货名称", "物料名称", "商品全名", "商品名称", "货品名称"),
                 "spec": ("规格型号", "规格", "型号"), "unit": ("计量单位", "基本单位", "单位", "主计量单位"),
                 "category": ("存货分类", "物料分组", "商品类别", "类别"), "price": ("参考售价", "零售价", "销售单价", "售价"),
                 "cost": ("参考成本", "成本价"), "barcode": ("条形码", "条码")},
    "customers": {"code": ("客户编码", "往来单位编号", "客户编号"), "name": ("客户名称", "往来单位名称", "往来单位", "客户全称"),
                  "contact": ("联系人",), "phone": ("联系电话", "电话", "手机"), "address": ("地址", "联系地址"),
                  "email": ("邮箱", "电子邮件"), "tax_id": ("税号", "纳税人识别号")},
    "sales": {"order_no": ("销售订单号", "单据编号", "单据号", "订单编号"), "date": ("单据日期", "日期", "录单日期", "订单日期"),
              "customer": ("客户名称", "客户", "往来单位"), "customer_code": ("客户编码",),
              "product_code": ("存货编码", "物料编码", "商品编号"),
              "product": ("存货名称", "物料名称", "商品全名", "商品名称"),
              "qty": ("数量", "销售数量"), "price": ("单价", "含税单价", "销售单价"),
              "amount": ("价税合计", "金额", "含税金额", "销售金额"), "currency": ("币种",)},
    "inventory": {"warehouse": ("仓库", "仓库名称"), "code": ("存货编码", "物料编码", "商品编号"),
                  "product": ("存货名称", "物料名称", "商品全名", "商品名称"), "qty": ("现存量", "库存量", "库存数量", "结存数量"),
                  "cost": ("结存金额", "库存金额", "成本金额")},
    "receivables": {"customer": ("客户名称", "往来单位", "客户"), "customer_code": ("客户编码",),
                    "balance": ("应收余额", "期末余额", "余额", "应收金额"), "due": ("到期日", "最晚收款日"),
                    "invoice_no": ("发票号", "发票号码")},
    "journal": {"date": ("凭证日期", "制单日期"), "doc_no": ("凭证号", "凭证字号"), "text": ("摘要",),
                "account": ("科目编码", "科目代码"), "debit": ("借方金额",), "credit": ("贷方金额",)},
}
# 认是哪家导出的：国内三家的特征列（原样）——别的家在 erp_vendors.VENDORS[*].hints（国内三家那里是同一份）
VENDOR_HINTS: dict[str, tuple[str, ...]] = {
    "yonyou": ("存货编码", "存货名称", "现存量", "价税合计", "计量单位"),
    "kingdee": ("物料编码", "物料名称", "基本单位", "物料分组", "单据编号"),
    "grasp": ("商品全名", "商品编号", "往来单位", "往来单位编号", "往来单位名称", "录单日期", "库存数量"),
}
VENDOR_CN = {"yonyou": "用友", "kingdee": "金蝶", "grasp": "管家婆", "": "没认出是哪家"}


@dataclass
class Connector:
    """的老登记（只看本地环境变量·不联网）。官方接口的适配器与真实状态在 shared/erp_connect.py。"""
    key: str
    name: str
    env_keys: tuple[str, ...] = field(default_factory=tuple)

    def configured(self) -> bool:
        import os
        return bool(self.env_keys) and all((os.getenv(k) or "").strip() for k in self.env_keys)


CONNECTORS: dict[str, Connector] = {
    "yonyou": Connector("yonyou", "用友（开放平台）", ("ERP_YONYOU_APP_KEY", "ERP_YONYOU_APP_SECRET")),
    "kingdee": Connector("kingdee", "金蝶（云星空 / 精斗云开放接口）", ("ERP_KINGDEE_APP_ID", "ERP_KINGDEE_APP_SECRET")),
    "grasp": Connector("grasp", "管家婆（开放接口）", ("ERP_GRASP_APP_KEY", "ERP_GRASP_APP_SECRET")),
}


class NoKeyError(RuntimeError):
    """本机没配加密钥匙：拒收导出文件（接口转 409·人话 NO_KEY_MSG）。"""

    def __init__(self) -> None:
        super().__init__(NO_KEY_MSG)


def encryption_ready() -> bool:
    try:
        from poc_pharma.shared import field_crypto
        return bool(field_crypto.encryption_on())
    except Exception:  # noqa: BLE001 - 判不出 = 当没有（从严）
        return False


def require_key() -> None:
    """导出文件导入的每个入口（上传预览 / 改列对应 / 确认导入 / 续跑）先过这一关：没钥匙 → NoKeyError。"""
    if not encryption_ready():
        raise NoKeyError()


def date_view(m: dict[str, int], rows: list[list[str]], choice: Any = "auto") -> dict[str, Any]:
    """日期格式这一块（D2-4·与经营提醒导入同一处实现 date_fmt）：只看对上了日期字段的那几列、开头 DATE_SCAN_ROWS 行。"""
    from poc_pharma.shared import date_fmt
    cols = [i for f, i in m.items() if f in DATE_FIELDS]
    sc = date_fmt.scan(r[i] for r in rows[:DATE_SCAN_ROWS] for i in cols if i < len(r))
    return date_fmt.view(choice, sc)


def connectors_view() -> list[dict[str, Any]]:
    """的老接口（`GET /api/dashboard/erp/connectors`）：不联网、恒「即将开放」。官方接口完整状态见 erp_connect.status()。"""
    return [{"key": c.key, "name": c.name, "state": "coming_soon"} for c in CONNECTORS.values()]


def _norm(s: Any) -> str:
    """列名比对口径：全角半角一样、去所有空白、大小写不敏感、去掉首尾的「*」（Xero 样板用 * 标必填列）。"""
    t = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s if s is not None else ""))).strip().lower()
    return t.strip("*")


# ── 读表（小文件整读 read_table；大文件按路径流式读 iter_rows / read_head·几十万行不整份进内存）────────────
MAX_UPLOAD = 95 * 1024 * 1024          # 单个导出文件上限（经边缘代理的单次请求不超过 100MB）·约等于 CSV 几十万到上百万行
HEAD_ROWS = 10                         # 表头在前 10 个非空行里找（顶上常有「存货档案」「打印日期」这种标题行）
_ALIAS_NORMS: list[str] = []


def _all_alias_norms() -> list[str]:
    """所有登记过的列名（规范化后·≥4 个字符）——只用来在两种编码里挑「表头对上更多已知列名」的那一种。"""
    if not _ALIAS_NORMS:
        from poc_pharma.shared import erp_vendors as ev
        seen: set[str] = set()
        for src in [FIELDS, ev.GENERIC_EN, *(v.official for v in ev.VENDORS), *(v.unverified for v in ev.VENDORS)]:
            for flds in src.values():
                for als in flds.values():
                    for a in als:
                        n = _norm(a)
                        if len(n) >= 4:
                            seen.add(n)
        _ALIAS_NORMS.extend(sorted(seen))
    return _ALIAS_NORMS


def _encoding(raw: bytes) -> str:
    """CSV 编码：BOM 优先；UTF-8 能解就用；否则 GB18030 与 Windows-1252（欧洲软件 / DATEV 常用）二选一——看谁的表头里对上的已
    知列名多（一样多取 GB18030 = 原来的口径）；首行是 DATEV 格式头（EXTF / DTVF）时取 Windows-1252。raw 只需要文件开头
    一段（截在最后一个换行，免得多字节字被切断）。"""
    if raw[:3] == b"\xef\xbb\xbf":
        return "utf-8-sig"
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16"
    cut = raw.rfind(b"\n")
    sample = raw[: cut + 1] if 0 < cut < len(raw) - 1 else raw
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    cands: list[tuple[int, int, str]] = []
    for i, enc in enumerate(("gb18030", "cp1252")):
        try:
            text = sample.decode(enc)
        except UnicodeDecodeError:
            continue
        head = _norm(text[:4000])
        score = sum(1 for a in _all_alias_norms() if a in head)
        if enc == "cp1252" and text.lstrip('"').startswith(("EXTF", "DTVF")):
            score += 1000
        cands.append((score, -i, enc))
    if not cands:
        raise ValueError("文件编码认不出")
    return max(cands)[2]


def _decode(raw: bytes) -> str:
    return raw.decode(_encoding(raw), errors="replace")


def _delimiter(text: str) -> str:
    """逗号 / 分号（欧洲 Excel 与 DATEV）/ Tab / 竖线：看前几行哪个分隔符切出来的列最多且各行一样多。"""
    lines = [ln for ln in text.splitlines()[:8] if ln.strip()]
    best, best_score = ",", -1.0
    for d in (",", ";", "\t", "|"):
        counts = [len(next(csv.reader([ln], delimiter=d))) for ln in lines] or [0]
        score = max(counts) + (0.5 if len(set(counts)) == 1 else 0.0)
        if max(counts) > 1 and score > best_score:
            best, best_score = d, score
    return best


def _is_xlsx(name: str, head: bytes) -> bool:
    return (name or "").lower().endswith((".xlsx", ".xlsm")) or head[:2] == b"PK"


def _is_csv(name: str, head: bytes) -> bool:
    return head[:4] != b"\xd0\xcf\x11\xe0" and ((name or "").lower().endswith((".csv", ".txt", ".tsv"))
                                                 or any(c in head[:2000] for c in (b",", b";", b"\t")))


def _head_bytes(src: Any) -> bytes:
    if isinstance(src, (bytes, bytearray)):
        return bytes(src[:65536])
    with open(src, "rb") as fh:
        return fh.read(65536)


_BAD_FORMAT = "只认 Excel（.xlsx）或 CSV 导出文件——老版 .xls 请在软件里另存为 .xlsx"


def _nonempty_rows(name: str, src: Any) -> Any:
    """导出文件 → 逐行（只出非空行·每格去首尾空白）的生成器；src = 字节或文件路径。DATEV 格式头那一行跳过。"""
    head = _head_bytes(src)
    first = True
    if _is_xlsx(name, head):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src, read_only=True, data_only=True)
        try:
            for r in wb.worksheets[0].iter_rows(values_only=True):
                row = ["" if v is None else str(v).strip() for v in r]
                if any(row):
                    yield row
        finally:
            wb.close()
        return
    if not _is_csv(name, head):
        raise ValueError(_BAD_FORMAT)
    enc = _encoding(head)
    if isinstance(src, (bytes, bytearray)):
        fh: Any = io.StringIO(bytes(src).decode(enc, errors="replace"))
    else:
        fh = open(src, encoding=enc, errors="replace", newline="")  # noqa: SIM115
    try:
        delim = _delimiter(head.decode(enc, errors="replace"))
        for r in csv.reader(fh, delimiter=delim):
            row = [c.strip() for c in r]
            if first:
                first = False
                if row and row[0].strip('"').upper() in ("EXTF", "DTVF"):
                    continue     # DATEV：第一行是格式头（EXTF / DTVF + 版本 + 数据类别…），第二行才是列名
            if any(row):
                yield row
    finally:
        fh.close()


def _header_index(rows: list[list[str]]) -> int:
    return max(range(min(HEAD_ROWS, len(rows))), key=lambda i: sum(1 for c in rows[i] if c)) if rows else 0


def read_head(name: str, src: Any, n: int = 8) -> tuple[list[str], list[list[str]], int]:
    """只读文件开头：→ (表头, 前 n 行数据, 表头之前跳过的非空行数)。大文件也只读开头那一点。"""
    buf: list[list[str]] = []
    gen = _nonempty_rows(name, src)
    try:
        for row in gen:
            buf.append(row)
            if len(buf) >= HEAD_ROWS + n:
                break
    finally:
        gen.close()
    if not buf:
        return [], [], 0
    h = _header_index(buf[:HEAD_ROWS])
    return buf[h], buf[h + 1: h + 1 + n], h


def count_rows(name: str, src: Any, skip: int) -> int:
    """数据行数（表头之后的非空行）。xlsx 按工作表登记的尺寸估（不整份解析）；CSV 逐行数。"""
    head = _head_bytes(src)
    if _is_xlsx(name, head):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src, read_only=True, data_only=True)
        try:
            ws = wb.worksheets[0]
            mr = ws.max_row
            if mr is None or mr > MAX_ROWS_HARD:
                ws.reset_dimensions()
                mr = sum(1 for _ in ws.iter_rows(values_only=True))
            return max(0, int(mr) - skip - 1)
        finally:
            wb.close()
    n = 0
    for _ in _nonempty_rows(name, src):
        n += 1
    return max(0, n - skip - 1)


def iter_rows(name: str, src: Any, *, skip: int, start: int = 0, chunk: int = 500) -> Any:
    """表头之后的数据行，按块（每块 chunk 行）出；start = 从第几行数据开始（续跑用·0 起）。"""
    gen = _nonempty_rows(name, src)
    try:
        for _ in range(skip + 1):
            next(gen, None)
        buf: list[list[str]] = []
        i = 0
        for row in gen:
            if i >= start:
                buf.append(row)
                if len(buf) >= chunk:
                    yield buf
                    buf = []
            i += 1
        if buf:
            yield buf
    finally:
        gen.close()


def read_table(name: str, raw: bytes) -> list[list[str]]:
    """小文件整读：导出文件 → 二维表（第一行是表头）。认不出抛 ValueError。（原接口·大文件请走 read_head / iter_rows）"""
    if not (_is_xlsx(name, raw[:65536]) or _is_csv(name, raw[:65536])):
        raise ValueError(_BAD_FORMAT)
    rows = []
    for i, r in enumerate(_nonempty_rows(name, raw)):
        if i > MAX_ROWS:
            break
        rows.append(r)
    return _drop_title_rows(rows)


def _drop_title_rows(rows: list[list[str]]) -> list[list[str]]:
    """导出表顶上常有一两行标题（「存货档案」「打印日期」）：表头取前 10 行里非空格子最多的那一行。"""
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        return []
    return rows[_header_index(rows):]


# ── 认家认表 ──────────────────────────────────────────────────────────────────
Src = dict[str, dict[str, tuple[str, ...]]]


def _sources(vendor: str) -> list[tuple[str, Src]]:
    """某一家（或不知道是哪家）参与对列的列名来源，按优先级：官方依据 → 待验证 → 通用中文 / 通用英文。"""
    from poc_pharma.shared import erp_vendors as ev
    v = ev.BY_KEY.get(vendor)
    if v is None:
        return [("generic", FIELDS), ("generic", ev.GENERIC_EN)]
    return [("official", v.official), ("unverified", v.unverified),
            ("generic", FIELDS if v.region == "cn" else ev.GENERIC_EN)]


def _must_ok(kind: str, m: dict[str, int]) -> bool:
    return all(any(f in m for f in alt) for alt in MUST[kind])


def _map_kind(kind: str, hn: list[str], vendor: str) -> tuple[dict[str, int], dict[str, str]]:
    """一种表 × 一家：每个统一字段按来源优先级找第一个对上的列（一列只给一个字段）。→ ({字段: 列号}, {字段: 依据})。"""
    m: dict[str, int] = {}
    basis: dict[str, str] = {}
    used: set[int] = set()
    srcs = _sources(vendor)
    for f in FIELD_CN[kind]:
        for b, src in srcs:
            hit = None
            for a in src.get(kind, {}).get(f, ()):
                na = _norm(a)
                if na in hn and hn.index(na) not in used:
                    hit = hn.index(na)
                    break
            if hit is not None:
                m[f], basis[f] = hit, b
                used.add(hit)
                break
    return m, basis


def _strict(s: Any) -> str:
    """认厂商用的比对口径（比对列口径严一点：保留词与词之间的空格——「ItemCode」是 SAP 的写法，「Item Code」是谁都用的写法）。"""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(s if s is not None else ""))).strip().lower().strip("*")


def _vendor_hits(header: list[str]) -> dict[str, int]:
    from poc_pharma.shared import erp_vendors as ev
    hs = {_strict(h) for h in header}
    return {v.key: sum(1 for h in v.hints if _strict(h) in hs) for v in ev.VENDORS}


def analyze(header: list[str], *, kind: str = "", vendor: str = "") -> dict[str, Any]:
    """表头 → {kind, vendor, mapping, basis, vendor_candidates}。kind / vendor 由人选了就照人选的。
    认厂商：特征列对上最多的那家（并列 → 按哪家能把表对得更全挑一个，其余列为「也可能是」）；一列都没对上 = 没认出是哪家。"""
    from poc_pharma.shared import erp_vendors as ev
    hn = [_norm(h) for h in header]
    hits = _vendor_hits(header)
    top = max(hits.values()) if hits else 0
    order = list(ev.BY_KEY)
    cands = sorted((k for k, n in hits.items() if n and n == top), key=order.index) if top else []
    vendors = [vendor] if vendor in ev.BY_KEY else (cands or [""])
    best: tuple[float, str, str, dict[str, int], dict[str, str]] = (-1.0, "", "", {}, {})
    for v in vendors:
        for k in ([kind] if kind in KINDS else list(KINDS)):
            m, b = _map_kind(k, hn, v)
            if kind not in KINDS and not _must_ok(k, m):
                continue
            score = len(m) + 0.5 * sum(1 for x in b.values() if x == "official") + (2 if k == "sales" and "order_no" in m else 0)
            if score > best[0]:
                best = (score, v, k, m, b)
    _s, v, k, m, b = best
    if vendor in ev.BY_KEY:
        v = vendor
    elif not k and cands:
        v = cands[0]
    return {"kind": k, "vendor": v, "mapping": m, "basis": b,
            "vendor_candidates": [c for c in cands if c != v] if len(cands) > 1 else [], "vendor_hits": top}


def detect(header: list[str]) -> tuple[str, str, dict[str, int]]:
    """表头 → (哪一种表, 哪一家, {统一字段: 列号})。认不出种类 → ('', 家, {})。（原签名·新调用方用 analyze）"""
    a = analyze(header)
    return a["kind"], a["vendor"], (a["mapping"] if a["kind"] else {})


def vendor_name(key: str) -> str:
    from poc_pharma.shared import erp_vendors as ev
    v = ev.BY_KEY.get(key)
    return VENDOR_CN.get(key) or (v.name if v else VENDOR_CN[""])


def apply_mapping(kind: str, header: list[str], auto: dict[str, int], basis: dict[str, str],
                  mapping: dict[str, Any] | None) -> tuple[dict[str, int], dict[str, str]]:
    """人手改的列对应盖在自动对上的上面：值 = 列号或列名；None / "" / -1 = 这个字段不要。改过的字段依据记 manual。"""
    m, b = dict(auto), dict(basis)
    if not mapping:
        return m, b
    hn = [_norm(h) for h in header]
    for f, val in mapping.items():
        if f not in FIELD_CN.get(kind, {}):
            continue
        idx: int | None = None
        if isinstance(val, int) and not isinstance(val, bool):
            idx = val if 0 <= val < len(header) else None
        elif isinstance(val, str) and val.strip():
            nv = _norm(val)
            idx = hn.index(nv) if nv in hn else None
        if idx is None:
            m.pop(f, None)
            b.pop(f, None)
            continue
        for other, col in list(m.items()):        # 一列只给一个字段：被抢走的那个字段让出
            if col == idx and other != f:
                m.pop(other, None)
                b.pop(other, None)
        m[f], b[f] = idx, "manual"
    return m, b


async def restricted_names() -> set[str] | None:
    """受管制品宽名单（compute_guard·只读）。读不到 → None（预览里所有钱类字段都隐藏·导入拒绝）。"""
    try:
        from poc_pharma.shared import compute_guard
        return await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001
        return None


def row_restricted(row: list[Any], names: set[str] | None) -> bool:
    """整行任一格含受管制名 → 这一行的钱类字段不出；名单读不到 → 一律当命中。"""
    from poc_pharma.shared import compute_guard
    return bool(compute_guard.rx_hit([str(c or "") for c in row], names))


def fingerprint(raw: bytes) -> str:
    return hashlib.sha256(raw or b"").hexdigest()


async def preview(name: str, raw: bytes, *, kind: str = "", vendor: str = "", mapping: dict[str, Any] | None = None,
                  path: str = "", table: list[list[str]] | None = None, date_format: str = "auto") -> dict[str, Any]:
    """导出文件 → {ok, kind, vendor, mapped, unmapped, rows, sample, hidden_cells, …}。受管制品那几行的钱类字段隐藏。
    三种来源：raw（小文件字节）/ path（已落盘的大文件·只读开头 + 数行数，不整份进内存）/ table（已解析好的表）。"""
    import asyncio
    if table is not None:
        tbl = _drop_title_rows(table)
        header, scan_rows, total = (tbl[0] if tbl else []), tbl[1: 1 + DATE_SCAN_ROWS], max(0, len(tbl) - 1)
    else:
        src: Any = path or raw
        header, scan_rows, skip = await asyncio.to_thread(read_head, name, src, DATE_SCAN_ROWS)
        total = await asyncio.to_thread(count_rows, name, src, skip) if header else 0
    body = scan_rows[:SAMPLE]          # 样本照旧只给开头几行；多读的那些只用来判日期格式（D2-4）
    if not header or total < 1:
        return {"ok": False, "reason": "empty", "note": "表里没有数据行"}
    a = analyze(header, kind=kind, vendor=vendor)
    k, v = a["kind"], a["vendor"]
    if not k:
        return {"ok": False, "reason": "unknown_kind", "vendor": vendor_name(v), "vendor_key": v,
                "note": "没认出是哪种表（存货 / 客户 / 销售单 / 库存 / 应收 / 记账流水）：请导出时保留软件自带的列名，"
                        "或者手动选表的种类、把列对上", "header": header[:60], "rows": total, "_rows_total": total}
    m, basis = apply_mapping(k, header, a["mapping"], a["basis"], mapping)
    missing = [list(alt) for alt in MUST[k] if not any(f in m for f in alt)]
    names = await restricted_names()
    hidden = 0
    sample = []
    for r in body:
        rec = {f: (r[i] if i < len(r) else "") for f, i in m.items()}
        if row_restricted(r, names):
            for f in MONEY_FIELDS & set(rec):
                if rec[f]:
                    rec[f] = HIDDEN
                    hidden += 1
        sample.append(rec)
    try:
        from poc_pharma.shared import rx_scrub
        for rec in sample:
            for f, val in rec.items():
                rec[f] = await rx_scrub.scrub_text(str(val))
    except Exception:  # noqa: BLE001
        pass
    from poc_pharma.shared import erp_vendors as ev
    used = set(m.values())
    vend = ev.BY_KEY.get(v)
    unmapped = [h for i, h in enumerate(header) if i not in used and h]
    return {"ok": not missing, "reason": "missing_fields" if missing else "", "missing": missing,
            "kind": k, "kind_cn": KIND_CN[k], "vendor": vendor_name(v), "vendor_key": v,
            "vendor_candidates": [{"key": c, "name": vendor_name(c)} for c in a["vendor_candidates"]],
            "editions": [{"key": ek, "name": en} for ek, en in (vend.editions if vend else ())],
            "mapped": m, "basis": basis,
            "check_fields": [f for f, bs in basis.items() if bs not in ("official", "manual")],
            "fields": [{"key": f, "name": nm, "money": f in MONEY_FIELDS, "pii": f in PII_FIELDS}
                       for f, nm in FIELD_CN[k].items()],
            "header": header[:60], "unmapped": unmapped[:40], "kept_as_custom": len(unmapped), "rows": total,
            "sample": sample, "hidden_cells": hidden, "names_unavailable": names is None,
            "date_format": date_view(m, scan_rows, date_format),
            "note": "只读预览：没往任何地方写数据，也没往对方软件里写任何东西。对不上统一字段的列会原样保留下来。",
            "_rows_total": total}


# ── 落盘与暂存（预览 → 确认导入）─────────────────────────────────────────────────
# 上传的导出文件边收边写到大文件暂存目录（客户机 = media_spool 卷 /var/spool/qk·真磁盘），权限 0600；缓存库里只记
# 「谁的、文件在哪、指纹」（2 小时）。确认导入后文件留到这一批导完（续跑 / 重跑失败行要用）+ 24 小时，之后自动删。
STAGE_TTL = 7200
SPOOL_KEEP_SEC = 24 * 3600


def _stage_key(token: str) -> str:
    return f"erp:imp:{token}"


def import_max_rows() -> int:
    """单次导入的行数上限（默认 100 万行·环境变量 ERP_IMPORT_MAX_ROWS 可调·最多 500 万）。"""
    import os
    try:
        return max(100, min(MAX_ROWS_HARD, int(os.getenv("ERP_IMPORT_MAX_ROWS", "1000000"))))
    except ValueError:
        return 1_000_000


def spool_dir() -> str:
    """大文件暂存目录：KB_MEDIA_SPILL_DIR（客户机 /var/spool/qk）下的 erp/；建不了 → 系统临时目录下的 qk_erp/。"""
    import os
    import tempfile
    for base in (os.getenv("ERP_SPOOL_DIR") or "", os.path.join(os.getenv("KB_MEDIA_SPILL_DIR") or "/var/spool/qk", "erp"),
                 os.path.join(tempfile.gettempdir(), "qk_erp")):
        if not base:
            continue
        try:
            os.makedirs(base, mode=0o700, exist_ok=True)
            if os.access(base, os.W_OK):
                return base
        except OSError:
            continue
    raise OSError("没有可写的暂存目录")


def sweep_spool(now: float | None = None) -> int:
    """删掉暂存目录里超过保留期的文件（每次落盘顺手清一遍）。"""
    import os
    import time
    t = time.time() if now is None else now
    n = 0
    try:
        d = spool_dir()
        for fn in os.listdir(d):
            p = os.path.join(d, fn)
            if fn.startswith("erp_") and os.path.isfile(p) and t - os.path.getmtime(p) > SPOOL_KEEP_SEC:
                os.remove(p)
                n += 1
    except OSError:
        pass
    return n


async def spool_upload(file: Any, max_bytes: int = MAX_UPLOAD) -> tuple[str, str, int]:
    """上传文件边收边写盘（每次 1MB·不整份进内存）→ (路径, sha256, 字节数)。超过上限抛 ValueError（已写的删掉）。"""
    import os
    import secrets
    sweep_spool()
    path = os.path.join(spool_dir(), f"erp_{secrets.token_hex(12)}")
    h = hashlib.sha256()
    size = 0
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError("too_large")
                h.update(chunk)
                out.write(chunk)
    except BaseException:
        drop_file(path)
        raise
    return path, h.hexdigest(), size


def drop_file(path: str) -> None:
    import os
    try:
        if path and os.path.basename(path).startswith("erp_"):
            os.remove(path)
    except OSError:
        pass


async def stage(eid: int, uid: Any, name: str, path: str, sha: str, rows_total: int) -> str:
    """把落盘的文件登记给「改列对应 / 确认导入」用 → token；超行数 / 缓存库不可用 → ""（界面照实说）。"""
    import secrets
    if rows_total > import_max_rows():
        return ""
    token = secrets.token_urlsafe(18)
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.set(_stage_key(token), json.dumps({"eid": int(eid), "uid": uid, "name": str(name or "")[:120],
                                                   "path": path, "sha": sha, "rows": int(rows_total)}), ex=STAGE_TTL)
    except Exception as exc:  # noqa: BLE001
        print(f"[erp_import] 暂存登记失败: {type(exc).__name__}")
        return ""
    return token


async def load_stage(token: str, eid: int, uid: Any) -> dict[str, Any] | None:
    """取暂存（只能取自己企业、自己上传的那份·文件还在）→ {name, path, sha, rows}；否则 None。"""
    import os
    if not re.match(r"^[A-Za-z0-9_-]{16,64}$", str(token or "")):
        return None
    try:
        from poc_pharma.shared.webauth import _get_redis
        raw = await (await _get_redis()).get(_stage_key(token))
        d = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(d, dict) or int(d.get("eid") or -1) != int(eid) or d.get("uid") != uid:
        return None
    if not os.path.isfile(str(d.get("path") or "")):
        return None
    return {"name": str(d.get("name") or ""), "path": str(d["path"]), "sha": str(d.get("sha") or ""),
            "rows": int(d.get("rows") or 0)}


async def drop_stage(token: str) -> None:
    try:
        from poc_pharma.shared.webauth import _get_redis
        await (await _get_redis()).delete(_stage_key(token))
    except Exception:  # noqa: BLE001
        pass


# 列名里带这些词 = 当个人信息列（对不上统一字段的 custom 列只记指纹）——宁可多当成个人信息，也不把手机号原样记进去
_PII_WORDS = ("电话", "手机", "邮箱", "邮件", "地址", "联系人", "身份证", "证件", "护照", "税号", "纳税人",
              "phone", "mobile", "tel", "fax", "email", "e-mail", "mail", "address", "contact", "passport", "nric",
              "icno", "idcard", "idno", "ssn", "taxid", "taxnumber", "vat", "telefon", "adresse", "straße", "strasse",
              "telefoon", "adres", "téléphone", "teléfono", "telefono", "indirizzo", "dirección", "nif", "cif",
              "codicefiscale", "partitaiva", "steuernummer", "ust-id", "ustid", "btw", "siren", "siret")


def pii_header(h: Any) -> bool:
    n = _norm(h)
    return any(w in n for w in _PII_WORDS)


def pii_columns(header: list[str]) -> set[int]:
    """表头里像个人信息（联系人 / 电话 / 邮箱 / 地址 / 税号 / 证件）的列：任何一家、任何一种表里登记过的列名，
    加上列名里带个人信息字眼的（见 _PII_WORDS）。"""
    from poc_pharma.shared import erp_vendors as ev
    hn = [_norm(h) for h in header]
    out: set[int] = {i for i, h in enumerate(header) if pii_header(h)}
    for src in [FIELDS, ev.GENERIC_EN, *(v.official for v in ev.VENDORS), *(v.unverified for v in ev.VENDORS)]:
        for flds in src.values():
            for f in PII_FIELDS:
                for a in flds.get(f, ()):
                    if _norm(a) in hn:
                        out.add(hn.index(_norm(a)))
    return out


__all__ = ["CONNECTORS", "DATE_FIELDS", "FIELDS", "FIELD_CN", "KINDS", "MAX_UPLOAD", "MONEY_FIELDS", "NO_KEY_MSG", "NoKeyError",
           "PII_FIELDS", "VENDOR_HINTS", "analyze", "apply_mapping", "connectors_view", "date_view", "detect",
           "encryption_ready", "iter_rows", "load_stage", "preview", "read_head", "read_table", "require_key",
           "row_restricted", "spool_upload", "stage"]
