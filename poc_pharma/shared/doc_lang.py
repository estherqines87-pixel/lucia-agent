"""对外文件用哪种语言：zh / en / ms（英文客户实测：英文提问出的报价单 PDF 整份中文）。

管的是报价单 / 合同 / 价目表 / 组合方案 / 跟进邮件草稿这类「生成出来、客户会直接转发」的文件，以及生成后
工具结果里给同事看的固定说明（免得英文回复里照抄中文）。

口径（共同口径）：
1. 按这一句用户原话的语种（`reply_lang.lang_of`）——只看用户自己说的话（`route_guard.own_words`：去掉附件读取内容、
   「先出方案」/ 试验场入口的固定说明），含汉字 → zh。
2. 判不出（没有原话，或只有一个拉丁词，如「ok」「yes」「2」——拉丁词少于 2 个）→ 对话中枢这一轮的界面语言
   （main 每轮登记的 `compute:lang:{会话号}`·只认对话中枢个人会话·读不到就跳过）→ 同一会话上一句判出的语种
   （本进程内·30 分钟）→ 中文。
3. 中文 = 与改前逐字节一样：生成器拿到 zh（或没有 lang 键）一律走原来那段代码。

请求入口（service_base 的 /ask 与 /ask_stream）调 `note_turn(原话, 内容块, 会话号)` 登记；Nova 进程内转派给同事那一跳在
同一请求上下文的副本里跑，天然带着入口登记的那一句（而不是 Nova 改写过的派工句）。生成文件的能力只调 `resolve()`。
全程永不抛：任何一步出错都当判不出，最后落到中文。
"""
from __future__ import annotations

import contextvars
import re
import time
from collections import OrderedDict
from typing import Any

LANGS = ("zh", "en", "ms")
_CJK = re.compile(r"[㐀-鿿]")              # 与 reply_lang 同一范围
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")
_HUB_RE = re.compile(r"^dash:(\d+):(\d+):([A-Za-z0-9]{1,32})$")   # 与 compute_api.HUB_RE 同一形状
_MAX_TEXT = 4000

# 本轮：(判出的语种〔判不出 = 空串〕, 会话号)
_TURN: contextvars.ContextVar[tuple[str, str]] = contextvars.ContextVar("qk_doc_lang_turn", default=("", ""))
# 同一会话上一句判出的语种（本进程·有上限·过期即弃）
_RECENT: OrderedDict[str, tuple[str, float]] = OrderedDict()
_RECENT_MAX = 2000
_RECENT_TTL = 1800.0


def detect(text: Any) -> str:
    """一句话的语种：zh / en / ms；判不出 → 空串。
    合并统一：与回复尾注 / 固定话术用同一个判定（`turn_lang._judge2`）——认界面发来的回复语言提示「(Please reply in
    English.)」、去掉链接与「系统附加」块；含汉字 → zh；拉丁词少于 2 个 → 判不出；其余交 reply_lang.lang_of。"""
    try:
        from poc_pharma.shared import turn_lang
        lang, sure = turn_lang._judge2(str(text or "")[:_MAX_TEXT])
        return lang if sure and lang in LANGS else ""
    except Exception:  # noqa: BLE001
        return ""


def _remember(chat_id: str, lang: str) -> None:
    _RECENT[chat_id] = (lang, time.monotonic())
    _RECENT.move_to_end(chat_id)
    while len(_RECENT) > _RECENT_MAX:
        _RECENT.popitem(last=False)


def _recall(chat_id: str) -> str:
    if not chat_id:
        return ""
    got = _RECENT.get(chat_id)
    if not got:
        return ""
    lang, ts = got
    if time.monotonic() - ts > _RECENT_TTL:
        _RECENT.pop(chat_id, None)
        return ""
    return lang


def note_turn(message: Any, content_blocks: Any = None, chat_id: Any = "") -> str:
    """请求入口登记本轮用户原话的语种（只在本请求上下文有效·每请求必设·不串）。返回判出的语种（判不出 = 空串）。永不抛。"""
    chat = str(chat_id or "")
    try:
        try:
            from poc_pharma.shared.route_guard import own_words
            words = own_words(str(message or ""), content_blocks if isinstance(content_blocks, list) else None)
        except Exception:  # noqa: BLE001 - 切不出 → 整条
            words = str(message or "")
        lang = detect(words)
        _TURN.set((lang, chat))
        if lang and chat:
            _remember(chat, lang)
        return lang
    except Exception:  # noqa: BLE001
        try:
            _TURN.set(("", chat))
        except Exception:  # noqa: BLE001
            pass
        return ""


def current() -> str:
    """同步版：本轮判出的 → 同一会话上一句判出的 → zh（不查界面语言）。"""
    try:
        lang, chat = _TURN.get()
        return lang or _recall(chat) or "zh"
    except Exception:  # noqa: BLE001
        return "zh"


async def _ui_lang(chat_id: str) -> str:
    """对话中枢这一轮的界面语言（main 每轮入口登记·15 分钟）；不是对话中枢个人会话 / 读不到 → 空串。最多等 0.3 秒。"""
    if not _HUB_RE.match(chat_id or ""):
        return ""
    try:
        import asyncio

        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        v = await asyncio.wait_for(r.get(f"compute:lang:{chat_id}"), timeout=0.3)
        v = v.decode() if isinstance(v, (bytes, bytearray)) else str(v or "")
        return v if v in LANGS else ""
    except Exception:  # noqa: BLE001
        return ""


async def resolve() -> str:
    """生成文件用的语种：本轮原话判出的 → 对话中枢界面语言 → 同一会话上一句判出的 → zh。永不抛。"""
    try:
        lang, chat = _TURN.get()
        if lang:
            return lang
        return await _ui_lang(chat) or _recall(chat) or "zh"
    except Exception:  # noqa: BLE001
        return "zh"


def norm(lang: Any) -> str:
    """生成器拿到的 lang 键归一：认得的三种原样，其余（没有 / 写错）一律 zh（= 原来那段代码）。"""
    v = str(lang or "").strip().lower()
    return v if v in LANGS else "zh"


def pick(texts: dict[str, str], lang: str) -> str:
    """按语种取一句；缺该语种 → 中文。"""
    return texts.get(lang) or texts.get("zh") or ""


# ── 文件名（E3：去掉内部客户编号·中文也去掉）──────────────────────────────────────────────
_FILE_PREFIX = {
    "quotation": {"zh": "报价单", "en": "Quotation", "ms": "Sebut_Harga"},
    "contract": {"zh": "采购合同", "en": "Sales_Contract", "ms": "Kontrak_Jualan"},
    "proposal": {"zh": "组合方案", "en": "Proposal", "ms": "Cadangan"},
    "price_list": {"zh": "价目表", "en": "Price_List", "ms": "Senarai_Harga"},
    # E8-4：营销演示稿 / 产品图——只有英马用（中文文件名仍是原来那种写法·逐字节不变）
    "marketing": {"zh": "营销方案", "en": "Marketing_Deck", "ms": "Pembentangan_Pemasaran"},
    "product_image": {"zh": "产品图", "en": "Product_Image", "ms": "Imej_Produk"},
}


def file_prefix(kind: str, lang: str) -> str:
    return pick(_FILE_PREFIX[kind], norm(lang))


# ── 核实资料的两句固定占位（E8-4）：jinnang.product_knowledge 的 _DOC_PLACEHOLDER / _EXAMPLE_DISCLAIMER ──────────
# 演示稿 / 产品图里卖点、适用说明查不到时的占位与「示例数据」免责，英马换成对应说法（资料原文照旧·不翻译）。
# 键必须与 product_knowledge 里的原文逐字一样（锁 test_e8_doc_identity）。
KB_FIXED: dict[str, dict[str, str]] = {
    "—（待企业核实）": {"en": "— (to be confirmed by the company)", "ms": "— (akan disahkan oleh syarikat)"},
    "【示例数据·待企业核实，非正式资料】": {"en": "[Sample data · to be confirmed by the company, not official material]",
                                 "ms": "[Data contoh · akan disahkan oleh syarikat, bukan bahan rasmi]"},
}


def kb_fixed(text: Any, lang: str) -> str:
    """英 / 马：把核实资料里的两句固定占位换成对应语种，资料之间的中文分号换成「; 」；中文原样。"""
    s = str(text if text is not None else "")
    lg = norm(lang)
    if lg == "zh":
        return s
    for zh, tr in KB_FIXED.items():
        s = s.replace(zh, tr[lg])
    return s.replace("；", "; ")


def safe_name(name: Any) -> str:
    """文件名里的客户名：与原来同一种清洗（「/」→「_」·去空格）。"""
    return str(name or "").replace("/", "_").replace(" ", "")


# ── 生成器共用的几句（金额与税行的写法·阶梯价行注）────────────────────────────────────────
_TIER_NOTE_RE = re.compile(r"^满\s*(\d+)\s*享\s*(.+)$")


def tier_note(note: Any, lang: str) -> str:
    """阶梯价行注（line_pricing 写的「满 N 享 ¥X」）按语种；中文 / 认不出原样。"""
    s = str(note or "").strip()
    if norm(lang) == "zh" or not s:
        return s
    m = _TIER_NOTE_RE.match(s)
    if not m:
        return s
    n, price = m.group(1), m.group(2).strip()
    return {"en": f"{n}+ at {price}", "ms": f"{n} ke atas: {price}"}[norm(lang)]


_MOQ_NOTE_RE = re.compile(r"^(.*) 协议价要求起订 (\d+)，本单 (\d+) 不足，按常规价$")


def line_note(note: Any, lang: str) -> str:
    """报价单 / 合同的行级说明（line_pricing 写的协议起订量不足那句）按语种；中文 / 认不出原样。"""
    s = str(note or "")
    if norm(lang) == "zh":
        return s
    m = _MOQ_NOTE_RE.match(s)
    if not m:
        return s
    name, mq, q = m.group(1), m.group(2), m.group(3)
    if norm(lang) == "ms":
        return (f"{name}: harga perjanjian memerlukan kuantiti minimum {mq}; pesanan ini hanya {q}, "
                "jadi harga biasa digunakan")
    return f"{name}: the agreed price requires a minimum quantity of {mq}; this order has {q}, so the regular price applies"


def tax_label(tax: dict[str, Any], lang: str) -> str:
    """含税 / 不含税那一行（money.tax_lines 的 label 是中文）按语种重写；中文直接用原 label。"""
    lang = norm(lang)
    if lang == "zh":
        return str(tax.get("label") or "")
    if not tax.get("label"):
        return ""
    from poc_pharma.shared import money
    rate = float(tax.get("tax_rate") or 0)
    inc = bool(tax.get("included", True))
    t = money.fmt(tax.get("tax_amount"))
    if lang == "ms":
        if inc:
            return f"Termasuk cukai (kadar {rate:g}%) / Cukai {t} / Tanpa cukai {money.fmt(tax.get('net'))}"
        return f"Tidak termasuk cukai (kadar {rate:g}%) / Cukai {t} / Termasuk cukai {money.fmt(tax.get('gross'))}"
    if inc:
        return f"Tax inclusive (rate {rate:g}%) / Tax {t} / Excluding tax {money.fmt(tax.get('net'))}"
    return f"Tax exclusive (rate {rate:g}%) / Tax {t} / Including tax {money.fmt(tax.get('gross'))}"


def join_names(names: list[str], lang: str) -> str:
    """品名清单的连接符：中文「、」，英 / 马「, 」。"""
    return ("、" if norm(lang) == "zh" else ", ").join(str(n) for n in names)


# ── 计量单位（英文实测：英文报价单单价后缀仍是「/件」）──────────────────────────────────
# 产品表 products.unit 存的是企业自己录的单位（多数是中文·默认空串＝不显示）。英 / 马文件里常见的中文单位换成对应说法，
# 认不出的原样（不丢信息、不猜）；中文文件原样。报价单 / 合同（含组合方案以后要加单位的地方）只从这里取。
# 值：(英文单数, 英文复数, 马来语)——马来语名词跟在数字后面不变复数。马来语说法待母语者核（交接 E8 第 7 节）。
_UNITS: dict[str, tuple[str, str, str]] = {
    "盒": ("box", "boxes", "kotak"),
    "箱": ("carton", "cartons", "karton"),
    "件": ("piece", "pieces", "unit"),
    "个": ("piece", "pieces", "unit"),
    "只": ("piece", "pieces", "unit"),
    "条": ("piece", "pieces", "unit"),
    "瓶": ("bottle", "bottles", "botol"),
    "包": ("pack", "packs", "pek"),
    "袋": ("bag", "bags", "beg"),
    "套": ("set", "sets", "set"),
    "台": ("unit", "units", "unit"),
    "支": ("piece", "pieces", "batang"),
    "根": ("piece", "pieces", "batang"),
    "片": ("piece", "pieces", "keping"),
    "块": ("piece", "pieces", "keping"),
    "粒": ("piece", "pieces", "biji"),
    "罐": ("can", "cans", "tin"),
    "桶": ("bucket", "buckets", "baldi"),
    "卷": ("roll", "rolls", "gulung"),
    "张": ("sheet", "sheets", "helai"),
    "双": ("pair", "pairs", "pasang"),
    "对": ("pair", "pairs", "pasang"),
    "打": ("dozen", "dozen", "dozen"),
    "千克": ("kg", "kg", "kg"),
    "公斤": ("kg", "kg", "kg"),
    "克": ("g", "g", "g"),
    "吨": ("tonne", "tonnes", "tan"),
    "升": ("L", "L", "L"),
    "毫升": ("ml", "ml", "ml"),
    "米": ("m", "m", "m"),
    "厘米": ("cm", "cm", "cm"),
    "毫米": ("mm", "mm", "mm"),
    "平方米": ("m²", "m²", "m²"),
    "立方米": ("m³", "m³", "m³"),
}
# 企业本来就录了英文单数（carton / box …）：英文文件里数量不是 1 时同样换复数（认不出的英文原样）
_EN_PLURAL: dict[str, str] = {s.lower(): p for s, p, _m in _UNITS.values() if s.isascii() and s != p}


def _is_one(qty: Any) -> bool:
    try:
        return float(qty) == 1
    except (TypeError, ValueError):
        return False


def unit_label(unit: Any, lang: str, qty: Any = None) -> str:
    """计量单位按语种。中文 / 空 → 原样；认得的中文单位 → 英（给了数量且不是 1 → 复数）/ 马；认不出原样。
    不给数量 = 单价后面那种「/box」（单数）。"""
    s = str(unit or "").strip()
    lg = norm(lang)
    if lg == "zh" or not s:
        return s
    hit = _UNITS.get(s)
    plural = qty is not None and not _is_one(qty)
    if hit is None:
        if lg == "en" and plural and s.lower() in _EN_PLURAL:
            many = _EN_PLURAL[s.lower()]
            return many.capitalize() if s[:1].isupper() else many
        return s
    en_one, en_many, ms = hit
    if lg == "ms":
        return ms
    return en_many if plural else en_one


__all__ = ["KB_FIXED", "LANGS", "current", "detect", "file_prefix", "join_names", "kb_fixed", "line_note", "norm",
           "note_turn", "pick", "resolve", "safe_name", "tax_label", "tier_note", "unit_label"]
