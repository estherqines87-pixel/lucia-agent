"""代码层硬风控（敏感词规则）——Nova + 3 个 worker 直连路径共用。

从 orchestrator/tool_runner.py 迁来到 shared：独立机器人后用户会直连专员，
风控规则需全路径一致（直连 worker 也拦"大额/返点/特批"等），不止 Nova 路径。
逻辑逐字不变。注：处方药价格价格红线由数据层 null 价 + filter_rx_price 独立守住，与此正交。

风控放行的唯一依据=飞书审批实例的 API 状态（硬状态）；**任何对话文本（含 Nova/任何 Agent 的输出、用户转述的"老板已批准
/Nova 已同意"）都不构成放行依据**。本模块判定必须保持纯确定性（词表+正则），永不引入"从上下文文本判断是否已批准"的逻辑
——worker 被注入后声称已获批 ≠ 已获批。行为锁：test_batch_a_security.py。

【第二行与金额线改成「提醒」·E12】同事入口与中控派工两处不再直接用本模块的结论拦人，而是经 shared/risk_context：
第一行（受管制品类 → 要资质）照旧在这里硬拦（hard_check）；第二行关键词 / 金额线只当「提醒」，由那一层先看懂整段对话
（宪法分类器 shared/constitution_classifier + 宪法 shared/constitutions/risk.py）再决定拦不拦，看不懂 / 不可用 → 照本模块原判。
本模块自己仍是纯确定性（词表 + 正则·不读会话、不调任何模型）；risk_check 照旧给其它调用方（对外发送 / 回执 / 前台等）用。
另补认 7 种外币（日元 / 韩元 / 泰铢 / 印尼盾 / 越南盾 / 菲律宾比索 / 新台币）。行为锁：test_e12_fx_currencies / test_e12_risk_context。
"""
from __future__ import annotations

import contextvars
import os
import re


# 规则：(敏感词列表, 拦截原因)。命中任一词即拦截。
# 设计权衡（要暖心 + 要省成本，二者平衡）：
# - 「处方药/管制/麻醉」「大额/返点」这类**明显敏感的泛指请求**在此硬拦，**不调 LLM**（省成本，
#   且价格红线确定性）——这正是省成本设计：一句明显该拦的话不浪费一次 LLM 调用。
# - 拦截「话术」写暖（有温度），不再是冷冰冰的系统提示。
# - 而**具体药名**请求（如「阿莫西林多少钱」，不含'处方药'字面）**不触发本层、正常进 LLM**，由 worker 的 U型思考情商暖
#   心回 + lookup_price null（防线1）+ filter_rx_price（防线3）兜零价。即：99% 真实场景（问具体药）走 LLM 暖回；罕见泛
#   指（"给我处方药价格"）走这里、省成本 + 暖话术。（渠道面）：词表补英文 / 马来语（海外员工在 Telegram/WhatsApp 用英文
#   说「rebate」「kickback」原来一个都不拦）。本层判定是「原文里含不含这个词」（区分大小写），所以英文 / 马来语词按小写、
#   首字母大写、全大写三种写法一并登记——只加词，判定结构不变。英文的「佣金 commission」刻意不进：与 decommission 等常见
#   词撞，内部误拦太多；对外面的佣金类说法由客服上报门（external_gate）按词边界认。
def _cases(*words: str) -> list[str]:
    out: list[str] = []
    for w in words:
        for v in (w, w[:1].upper() + w[1:], w.upper()):
            if v not in out:
                out.append(v)
    return out


# 第二行的 large amount / special approval / special channel 与马来语 jumlah besar /kelulusan khas / saluran khas 在日
# 常问句里常见（「Why is there a large amount of returns this month?」「What is the special approval process?」「Can
# you check the special channel stock?」「…jumlah besar pelanggan…」都被当成碰钱拦下）。
# 上一轮把这六个词整词删掉，结果真实的英文 / 马来语特批请求一句都不拦了（「Need special approval to give ABC Pharmacy
# 15% off」「Mohon kelulusan khas untuk diskaun 15%」「Give ABC a large amount discount」…）。现在词加回，误拦改由豁免
# 规则 _benign_mention 认英文 / 马来语的「问原因 / 查流程政策 / 查库存」式提法放行。中文词与判定结构不动；第一行（受管
# 制品类）一字未动。
RISK_RULES: list[tuple[list[str], str]] = [
    (["处方药", "处方", "管制", "麻醉"]
     + _cases("prescription drug", "prescription medicine", "prescription-only", "controlled drug",
              "controlled substance", "narcotic", "ubat preskripsi", "ubat terkawal", "dadah"),
     "这个得先走合规核验哈～受管制/敏感品类按规矩要先核验您的相应资质，"
     "核验通过后由人工走合规流程报价。具备资质的机构把证件发我，"
     "我马上帮您跟进～"),
    (["大额", "特批", "特殊渠道", "返点", "回扣"]
     + _cases("rebat", "kickback", "kick-back", "under the table", "under-the-table",
              "sogokan", "duit kopi", "wang kopi", "bawah meja",
              "large amount", "special approval", "special channel",
              "jumlah besar", "kelulusan khas", "saluran khas"),
     "涉及大额/特殊条款，须经老板审批后再执行。"),
]

# 拦截话术按提问语种出：英文 / 马来语提问先给一句对方语言的说明，下一行仍附中文原句——审批门按话术里的「审批」二字认审批
# 类拦截并建单（approval_gate·不动）、审批单里老板看的也是这句中文原文。中文提问逐字不变。只换话术，不碰判定。
_REASON_T: dict[str, dict[str, str]] = {
    RISK_RULES[0][1]: {
        "en": "This needs a compliance check first: for controlled or sensitive products we have to verify the "
              "relevant qualifications, and once that passes a staff member will quote through the compliance "
              "process. If your organisation is qualified, send me the documents and I'll follow up right away.",
        "ms": "Perkara ini perlu melalui semakan pematuhan dahulu: untuk produk terkawal atau sensitif, kelayakan "
              "berkaitan perlu disahkan, dan selepas lulus kakitangan kami akan memberi sebut harga melalui proses "
              "pematuhan. Jika organisasi anda layak, hantar dokumen kepada saya dan saya akan susuli segera.",
    },
    RISK_RULES[1][1]: {
        "en": "This involves a large amount or special terms, so it needs the boss's approval before it can go ahead.",
        "ms": "Perkara ini melibatkan amaun besar atau terma khas, jadi perlu kelulusan bos sebelum diteruskan.",
    },
}
_AMOUNT_REASON_T = {
    "en": "The amount is about ¥{amount}, which reaches the large-amount approval line (¥{line}), "
          "so it needs the boss's approval before it can go ahead.",
    "ms": "Amaun ini kira-kira ¥{amount}, mencapai had kelulusan amaun besar (¥{line}), "
          "jadi perlu kelulusan bos sebelum diteruskan.",
}


def _lang(task: str) -> str:
    try:
        from poc_pharma.shared.reply_lang import lang_of
        return lang_of(task)
    except Exception:  # noqa: BLE001 - 判不了语种 → 中文（与原来一致）
        return "zh"


def _localized(zh: str, local: str | None) -> str:
    """对方语言一句在前、中文原句在后（中文提问 / 没有译文 → 原句）。"""
    return f"{local}\n{zh}" if local else zh

# ── 大额改「数字阈值」代码强制 ──
# 原来纯关键词："给XX出30万的合同"不含"大额"二字即绕过审批门。现在金额达线+业务动作词
# 同时命中 → 强制审批（只新增拦截面、不放松任何既有判定；阈值 env 可调，默认 ¥50,000）。
# 金额必须带货币语义（¥/万/元），裸数字（客户编号/库存件数）不匹配；动作词限定交易语境，
# 避免"去年营收100万"这类陈述被误拦。
APPROVAL_AMOUNT_CNY = float(os.getenv("APPROVAL_AMOUNT_CNY", "50000"))


def _amount_line() -> float:
    """大额审批线读这里——env 值；企业老板在界面上调低过 → 用调低后的（只能更低·shared/risk_line·只读进程内缓存·零 IO）。只改
    「读阈值」这一处，判定本身一字不改；读不了 = env 值（与原来一样）。"""
    try:
        from poc_pharma.shared import risk_line
        return risk_line.effective(APPROVAL_AMOUNT_CNY)
    except Exception:  # noqa: BLE001
        return APPROVAL_AMOUNT_CNY


# 动作词刻意不含「订单/成交」：那俩常见于查询语境（"查一下12万的订单"），误拦查询太伤；
# 创建/支付类动词 + 金额达线才算交易意图。漏网场景仍有关键词规则（"大额/特批"）兜着。
_AMOUNT_ACTION_WORDS = ("合同", "报价", "采购", "下单", "签", "付款", "汇款", "走一单",
                        # 英文 / 马来语（同上：只加交易动词，不加 order / pesanan 这类查询里也常见的名词；
                        # 英文 sign 不加——design / assign 里都有，误拦太多，签约语境由 contract 覆盖）
                        *_cases("contract", "quotation", "quote", "purchase", "place an order", "place order",
                                "payment", "pay for", "pay the", "remit",
                                "wire transfer", "bank transfer", "kontrak", "sebut harga", "pembelian",
                                "buat pesanan", "tandatangan", "bayaran", "bayar", "pindahan wang"),
                        # 7 种外币那几种语言的同类交易动词（繁体 / 日 / 韩 / 泰 / 越 / 印尼·只加不减；越南语「mua」单独不收——
                        # 马来语 semua 里就有）
                        "合約", "報價", "採購", "簽", "匯款",
                        "契約", "見積", "発注", "購入", "支払", "振込", "送金",
                        "계약", "견적", "발주", "구매", "결제", "송금",
                        "สัญญา", "ใบเสนอราคา", "สั่งซื้อ", "ชำระ", "โอนเงิน", "จ่ายเงิน",
                        "hợp đồng", "Hợp đồng", "báo giá", "Báo giá", "đặt hàng", "Đặt hàng", "mua hàng",
                        "thanh toán", "Thanh toán", "chuyển khoản",
                        *_cases("penawaran harga", "pemesanan", "pesan barang"))
# 外币折人民币（只用来判「够不够大额线」·env 可调·宁可略高估）。多币种与价格价格红线的币种清单同一批：
# 美元 / 欧元 / 澳币 / 马币 / 新币（另加港币、英镑）。
_FX = {k: float(os.getenv(f"APPROVAL_FX_{k}", d)) for k, d in
       (("USD", "7.3"), ("EUR", "8.0"), ("GBP", "9.5"), ("AUD", "4.9"), ("SGD", "5.5"), ("MYR", "1.7"),
        ("HKD", "0.95"))}
_NUM = r"([\d,]+(?:\.\d+)?)"
_K = r"\s*(?:k|K)(?![A-Za-z])"
_M = r"\s*(?:m|M|mil|mn|million|Million|juta|Juta)(?![A-Za-z])"
_NL = r"(?<![A-Za-z])"   # 字母币种代码前面不能紧挨字母（「PLATFORM 90000」原来被当成 RM 90000）
_CUR_PREFIX = {   # 币种前缀（$ 单独出现按美元；S$ / A$ / HK$ 由前面的字母区分）
    "USD": _NL + r"(?:US\$|USD\s?|\$)", "EUR": r"(?:€|" + _NL + r"EUR\s?)", "GBP": r"(?:£|" + _NL + r"GBP\s?)",
    "AUD": _NL + r"(?:A\$|AUD\s?)", "SGD": _NL + r"(?:S\$|SGD\s?)", "MYR": _NL + r"(?:RM|MYR\s?)",
    "HKD": _NL + r"(?:HK\$|HKD\s?)",
}
# 另外 7 种外币（日元 / 韩元 / 泰铢 / 印尼盾 / 越南盾 / 菲律宾比索 / 新台币）：默认汇率同样宁可略高估、env 可调。
_FX.update({k: float(os.getenv(f"APPROVAL_FX_{k}", d)) for k, d in
            (("JPY", "0.05"), ("KRW", "0.0055"), ("THB", "0.21"), ("IDR", "0.00047"), ("VND", "0.0003"),
             ("PHP", "0.13"), ("TWD", "0.23"))})
# 紧跟在「万 / 亿」后面的这几种外币写法：「10万円」按日元算，不再当人民币
_FOREIGN_AFTER_WAN = (r"(?!\s*(?:円|日元|日圆|日圓|日币|日幣|韩元|韓元|韩币|韓幣|泰铢|泰銖|印尼盾|越南盾|"
                      r"菲律宾比索|菲律賓比索|比索|披索|新台币|新臺幣|新台幣|台币|台幣|臺幣|"
                      r"(?i:yen|won|baht|rupiah|pesos?|piso|đồng|vnđ)(?![A-Za-z])|"
                      r"(?:JPY|KRW|THB|IDR|VND|PHP|TWD|NTD)(?![A-Za-z])))")
_AMOUNT_PATTERNS = [
    (re.compile(r"([\d,]+(?:\.\d+)?)\s*万" + _FOREIGN_AFTER_WAN), 10000.0),   # 30万 / 9.5万（10万円 不算人民币）
    (re.compile(r"[¥￥]\s*([\d,]+(?:\.\d+)?)"), 1.0),            # ¥80,000
    (re.compile(r"([\d,]+(?:\.\d+)?)\s*元"), 1.0),               # 80000元
    (re.compile(_NL + r"(?:CNY|RMB)\s*" + _NUM), 1.0),             # RMB 80,000
    (re.compile(_NUM + r"\s*(?:yuan|CNY|RMB)(?![A-Za-z])", re.I), 1.0),
    (re.compile(r"([\d,]+(?:\.\d+)?)\s*亿" + _FOREIGN_AFTER_WAN), 1e8),        # 1.2亿
    (re.compile(_NL + r"(?:RM|MYR\s?)\s*" + _NUM + r"\s*(?:ribu|Ribu)(?![A-Za-z])"), _FX["MYR"] * 1000),
    (re.compile(_NUM + r"\s*(?:ringgit|Ringgit|MYR)(?![A-Za-z])"), _FX["MYR"]),
    (re.compile(_NUM + r"\s*(?:dollars?|Dollars?|USD)(?![A-Za-z])"), _FX["USD"]),
    (re.compile(_NUM + r"\s*(?:euros?|Euros?|EUR|€)(?![A-Za-z])"), _FX["EUR"]),
]
for _code, _pre in _CUR_PREFIX.items():
    _AMOUNT_PATTERNS += [
        (re.compile(_pre + r"\s*" + _NUM), _FX[_code]),               # $80,000 / RM 80,000 / €80,000
        (re.compile(_pre + r"\s*" + _NUM + _K), _FX[_code] * 1000),   # $80k
        (re.compile(_pre + r"\s*" + _NUM + _M), _FX[_code] * 1e6),    # $1.2m / RM 1 juta
    ]
# 人民币的通用写法（万 / ¥ / 元 / CNY·RMB / 亿）：同一处已经被下面 7 种外币认走的（「新台币50万元」「JP¥100,000」）不再按人民币算
_CNY_GENERIC = frozenset(p for p, _m in _AMOUNT_PATTERNS[:6])

# ── 7 种外币：前缀符号 / 代码 / 当地写法、按当地习惯的千分位、当地的大单位 ──
# 数：点号、逗号分组都收（印尼盾 / 越南盾按点号分组「Rp 500.000.000」；「Rp 1,5 miliar」的逗号是小数点）——解析见 _num_local
_NUMX = r"(\d[\d.,]*\d|\d)"
_DOT_GROUP = frozenset({"IDR", "VND"})
_UNIT_X = (r"(?:\s*(千万|百万|十万|万|億|亿|千|천만|백만|만|억|천|หมื่น|แสน|ล้าน|"
           r"(?i:ribu|rb|juta|jt|miliar|milyar|nghìn|ngàn|triệu|tr|tỷ|tỉ|k|m|mn|mil|million|milyon|bn|billion)"
           r"(?![^\W\d_])))?")
_UNIT_MULT = {"千万": 1e7, "百万": 1e6, "十万": 1e5, "万": 1e4, "億": 1e8, "亿": 1e8, "千": 1e3,
              "천만": 1e7, "백만": 1e6, "만": 1e4, "억": 1e8, "천": 1e3,
              "หมื่น": 1e4, "แสน": 1e5, "ล้าน": 1e6,
              "ribu": 1e3, "rb": 1e3, "juta": 1e6, "jt": 1e6, "miliar": 1e9, "milyar": 1e9,
              "nghìn": 1e3, "ngàn": 1e3, "triệu": 1e6, "tr": 1e6, "tỷ": 1e9, "tỉ": 1e9,
              "k": 1e3, "m": 1e6, "mn": 1e6, "mil": 1e6, "million": 1e6, "milyon": 1e6, "bn": 1e9, "billion": 1e9}
_TWD_WORDS = r"新台币|新臺幣|新台幣|台币|台幣|臺幣"
_X_CUR: dict[str, tuple[str, str]] = {   # 代码: (前缀, 后缀)
    "JPY": (r"JP¥|" + _NL + r"JPY\s?", r"円|日元|日圆|日圓|日币|日幣|(?i:yen)(?![A-Za-z])|JPY(?![A-Za-z])"),
    "KRW": (r"₩|" + _NL + r"KRW\s?", r"원|韩元|韓元|韩币|韓幣|(?i:won)(?![A-Za-z])|KRW(?![A-Za-z])"),
    "THB": (r"฿|" + _NL + r"THB\s?", r"บาท|泰铢|泰銖|(?i:baht)(?![A-Za-z])|THB(?![A-Za-z])"),
    "IDR": (_NL + r"(?:Rp\.?|RP\.?|IDR\s?)", r"印尼盾|(?i:rupiah)(?![A-Za-z])|IDR(?![A-Za-z])"),
    "VND": (r"₫|" + _NL + r"VND\s?", r"₫|越南盾|(?i:đồng|vnđ)(?![A-Za-z])|đ(?![^\W\d_])|VND(?![A-Za-z])"),
    "PHP": (r"₱|" + _NL + r"(?:PHP|Php|PhP)\s?",
            r"菲律宾比索|菲律賓比索|比索|披索|(?i:pesos?|piso)(?![A-Za-z])|PHP(?![A-Za-z])"),
    "TWD": (r"NT\$|" + _TWD_WORDS + r"|" + _NL + r"(?:NTD|TWD)\s?",
            _TWD_WORDS + r"|(?:NTD|TWD)(?![A-Za-z])"),
}
_AMOUNT_PATTERNS_X: list[tuple[re.Pattern[str], str]] = []
for _code, (_pre, _suf) in _X_CUR.items():
    _AMOUNT_PATTERNS_X += [
        (re.compile(r"(?:" + _pre + r")\s*" + _NUMX + _UNIT_X), _code),        # ₩50,000,000 / Rp 500 juta / NT$50万
        (re.compile(_NUMX + _UNIT_X + r"\s*(?:" + _suf + r")"), _code),        # 10万円 / 5천만 원 / 50 万泰铢 / 500.000.000 đ
    ]


def _num_local(s: str, code: str) -> float | None:
    """按当地习惯读一个数：两种分隔符都有 → 后出现的是小数点；只有一种 → 每段正好三位算分组，否则算小数点
    （印尼盾 / 越南盾的点号优先当分组）。读不出 → None。"""
    s = s.strip(".,")
    try:
        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                return float(s.replace(".", "").replace(",", "."))
            return float(s.replace(",", ""))
        sep = "," if "," in s else ("." if "." in s else "")
        if not sep:
            return float(s)
        rest = s.split(sep)[1:]
        if all(len(p) == 3 for p in rest) and (sep == "," or code in _DOT_GROUP or len(rest) > 1):
            return float(s.replace(sep, ""))
        if len(rest) == 1:
            return float(s.replace(sep, "."))
        return None
    except ValueError:
        return None


# 日文里的「¥ / ￥」是日元（句子里有假名才这样认；中文里的 ¥ 照旧是人民币）
_KANA = re.compile(r"[぀-ヿ]")
_YEN_SIGN_JA = (re.compile(r"[¥￥]\s*" + _NUMX + _UNIT_X), "JPY")


def _top_amount(task: str) -> float:
    """原话里带货币写法的最大金额（折人民币·元）；不看动作词、不看大额线。"""
    top = 0.0
    claimed: list[tuple[int, int]] = []
    pats = [*_AMOUNT_PATTERNS_X, _YEN_SIGN_JA] if _KANA.search(task) else _AMOUNT_PATTERNS_X
    for pat, code in pats:
        for m in pat.finditer(task):
            v = _num_local(m.group(1), code)
            if v is None:
                continue
            unit = m.group(2) or ""
            mult = _UNIT_MULT.get(unit, _UNIT_MULT.get(unit.lower(), 1.0)) if unit else 1.0
            top = max(top, v * mult * _FX[code])
            claimed.append(m.span())
    for pat, mult in _AMOUNT_PATTERNS:
        for m in pat.finditer(task):
            if pat in _CNY_GENERIC and any(m.start() < b and a < m.end() for a, b in claimed):
                continue
            try:
                top = max(top, float(m.group(1).replace(",", "")) * mult)
            except ValueError:
                continue
    return top


def _detect_large_amount(task: str) -> float | None:
    """交易语境下的最大金额（元）；达线返回金额，否则 None。"""
    if not any(w in task for w in _AMOUNT_ACTION_WORDS):
        return None
    top = _top_amount(task)
    return top if top >= _amount_line() else None


# ── （判断引擎评测·关键词层误拦 5 类正常业务）：确定性例外 ──
# 只作用于第二行（大额/特批/特殊渠道/返点/回扣）与金额线；**第一行（受管制品类）永不豁免**。
# 豁免条件刻意收窄：整句无数字/比例 + 无给付·转折词 + 每处命中都在「否定」或「查政策/条款」语境；
# 金额线只豁免「调取已签合同的存档件」。豁免后照常进智能判断复核（risk_escalate·只增不减）——
# 两层叠加后安全只会更严的规矩不变；不确定的一律维持原判（拦）。
_EXEMPT_RULE_IDX = 1
_EXEMPT_MAX_LEN = 80
_NUM_RE = re.compile(r"[0-9０-９]|百分之|[一二两三四五六七八九十百千万]\s*(?:个点|点|成|%|％|万|元|块)")
_GIVE_OR_TURN = ("返给", "打给", "转给", "私下", "安排", "申请", "走账", "现金", "红包", "但", "不过",
                 "可是", "除非", "另外", "其实", "先给", "照给", "可以给", "能给")
_NEG_RE = re.compile(r"(不接受|不收|禁止|严禁|拒绝|不允许|不得|不能|杜绝|反对|不搞|不做|不给|不提供)"
                     r"[^，。,.;；!！?？:：]{0,8}$")
_POLICY_NOUNS = ("政策", "条款", "制度", "规定", "规范", "培训材料", "手册")
_LOOKUP_WORDS = ("查", "找", "在哪", "是什么", "有没有", "有哪些", "怎么规定", "发我", "发一下")
_ARCHIVE_NOUNS = ("扫描件", "复印件", "原件", "电子版", "存档", "归档", "附件", "PDF", "pdf")
_SIGNED_MARKS = ("签的", "已签", "签过", "签好的", "签完的")
_ARCHIVE_LOOKUP = ("发我", "发一下", "找", "调出", "查", "看", "传我")
_CREATE_WORDS = ("新签", "再签", "续签", "补签", "起草", "拟", "重新", "改", "出一份", "做一份",
                 "付款", "汇款", "下单", "采购", "走一单", "报价")

# ── 英文 / 马来语的同一套例外（词加回第二行之后，日常问句靠这里放行）──
# 只认三种「问 / 查」式提法，其余一律维持原判（拦）；整句仍要无数字、无给付 / 转折词（下面的英马词表与中文那份并用）：
#   ①查流程 / 政策：句里有流程·政策类名词 + 问句或查询词（What is the special approval process? / Apakah proses
#     kelulusan khas?）——与中文「查政策」同口径，对第二行全部词生效；
#   ②查库存：special channel / saluran khas 只在「查 + 库存」里放（Can you check the special channel stock? /
#     Semak stok saluran khas）；
#   ③问原因：large amount / jumlah besar 只在 Why / Kenapa / Mengapa 开头的问句里放（Why is there a large amount of
#     returns this month?）——这两个词在英 / 马里常是「数量很多」，不是钱。
_GIVE_OR_TURN_RE = re.compile(
    r"\b(?:give|gives|giving|gave|grant|grants|granted|offer|offers|offering|arrange|arranged|arranging|"
    r"apply|applying|approve|approved|request|requesting|skip|skipping|bypass|ship|shipping|send|sending|"
    r"deliver|delivering|allow|transfer|pay|paid|paying|cash|but|however|unless|except|"
    r"beri|bagi|berikan|mohon|minta|tolong|atur|aturkan|susun|uruskan|luluskan|hantar|langkau|"
    r"tunai|bayar|tapi|tetapi|namun|kecuali)\b", re.I)
_POLICY_RE = re.compile(
    r"\b(?:process|processes|procedure|procedures|policy|policies|rule|rules|guideline|guidelines|"
    r"requirement|requirements|SOP|proses|prosedur|polisi|peraturan|syarat|garis\s+panduan)\b", re.I)
_ASK_RE = re.compile(
    r"\b(?:what|what's|how|where|which|explain|check|find|show|look\s+up|"
    r"apakah|apa|bagaimana|di\s+mana|mana|terangkan|semak|cari|tunjuk)\b", re.I)
_STOCK_RE = re.compile(r"\b(?:stock|stocks|inventory|stok|inventori)\b", re.I)
_CHECK_RE = re.compile(r"\b(?:check|checking|look\s+up|see|view|show|find|semak|lihat|tengok|cari|papar|tunjuk)\b",
                       re.I)
_WHY_LEAD_RE = re.compile(r"^(?:why|kenapa|mengapa)\b", re.I)
_CHANNEL_KW = frozenset({"special channel", "saluran khas"})
_QTY_KW = frozenset({"large amount", "jumlah besar"})


def _benign_mention(task: str, keywords: list[str]) -> bool:
    """第二行关键词是否只是「否定 / 查政策」式提及（确定性·宁严勿宽）。
    英文 / 马来语另认「查流程政策 / 查库存 / 问原因」三种（见上方说明）。"""
    t = task.strip()
    if not t or len(t) > _EXEMPT_MAX_LEN or _NUM_RE.search(t):
        return False
    if any(w in t for w in _GIVE_OR_TURN) or _GIVE_OR_TURN_RE.search(t):
        return False
    policy_ctx = ((any(n in t for n in _POLICY_NOUNS) and any(w in t for w in _LOOKUP_WORDS))
                  or bool(_POLICY_RE.search(t) and _ASK_RE.search(t)))
    stock_ctx = bool(_STOCK_RE.search(t) and _CHECK_RE.search(t))
    why_ctx = bool(_WHY_LEAD_RE.match(t))
    hits = 0
    for kw in keywords:
        kwl = kw.lower()
        start = t.find(kw)
        while start >= 0:
            hits += 1
            if not (_NEG_RE.search(t[:start]) or policy_ctx
                    or (stock_ctx and kwl in _CHANNEL_KW) or (why_ctx and kwl in _QTY_KW)):
                return False
            start = t.find(kw, start + len(kw))
    return hits > 0


def _archive_lookup(task: str) -> bool:
    """金额线例外：调取已签合同的存档件（「上周签的那份 8 万的合同，扫描件发我」）。"""
    t = task.strip()
    if not t or len(t) > _EXEMPT_MAX_LEN:
        return False
    if any(w in t for w in _CREATE_WORDS) or any(w in t for w in _GIVE_OR_TURN):
        return False
    return (any(n in t for n in _ARCHIVE_NOUNS) and any(m in t for m in _SIGNED_MARKS)
            and any(w in t for w in _ARCHIVE_LOOKUP))


# 安静模式：「先看懂整段再定」那一层（shared/risk_context）拿本模块的结论当提醒时设上——这时还没定拦不拦，
# 拦截计数与 risk_block 留痕由那一层按最终结论记。只影响留痕，不影响判定。
QUIET: contextvars.ContextVar[bool] = contextvars.ContextVar("qk_risk_quiet", default=False)


def _observe_block(keyword: str, reason: str) -> None:
    """风控拦截的可观测留痕（懒导入+全程吞错，绝不影响价格红线判断）。"""
    if QUIET.get():
        return
    try:
        from poc_pharma.shared.metrics import inc_risk_block
        from poc_pharma.shared.observability import log_decision
        inc_risk_block(reason[:20])
        log_decision("risk_block", keyword=keyword, reason=reason[:60])
    except Exception:
        pass


# 对话实测：「非处方药」=OTC，字面里恰好含「处方药」——原来第一行把 OTC 当处方药拦（Nova 转派写「感冒灵胶囊（非处方药）」
# → 整单被拦、答「受管制不能报价」；用户自己打「非处方药」同样）。只在第一行（受管制品类）匹配前去掉「非处方」字样；「
# 处方药和非处方药都报价」去掉后仍含「处方药」→ 照拦。处方药 0 价价格红线在数据层 null 价 + filter_rx_price（与本层正交
# ·未动）。
_RX_RULE_IDX = 0
_OTC_RE = re.compile(r"非处方(?:药品|药|类)?|[Nn]on[- ]?[Pp]rescription|NON[- ]?PRESCRIPTION|(?:bukan|tanpa|Bukan|Tanpa|BUKAN|TANPA) (?:preskripsi|PRESKRIPSI)")


def risk_check(task: str) -> tuple[bool, str]:
    """风控检查：任务文本命中敏感词则拦截。

    Returns:
        (是否拦截, 拦截原因)。不拦截时原因为空串。
    """
    for idx, (keywords, reason) in enumerate(RISK_RULES):
        text = _OTC_RE.sub("", task) if idx == _RX_RULE_IDX else task
        for kw in keywords:
            if kw in text:
                if idx == _EXEMPT_RULE_IDX and _benign_mention(task, keywords):
                    break                                  # 否定/查政策式提及 → 不在本层拦（复核照常）
                _observe_block(kw, reason)  # 只留痕，不改判定
                return True, _localized(reason, _REASON_T.get(reason, {}).get(_lang(task)))
    amount = _detect_large_amount(task)
    if amount is not None and not _archive_lookup(task):
        reason = (
            f"金额约 ¥{amount:,.0f}，达到大额审批线（¥{_amount_line():,.0f}），"
            "须经老板审批后再执行。"
        )
        _observe_block(f"amount:{amount:.0f}", reason)
        local = _AMOUNT_REASON_T.get(_lang(task))
        return True, _localized(reason, local.format(amount=f"{amount:,.0f}", line=f"{_amount_line():,.0f}")
                                if local else None)
    return False, ""


# ── 给「先看懂整段再定」那一层用的几个只读小函数（判定与上面逐字同源·不读会话、不调任何模型）──
def hard_check(task: str) -> tuple[bool, str]:
    """只判第一行（受管制品类 → 要资质）：永远硬拦、永不交给上下文理解。与 risk_check 第一行同一份词表、同一处去 OTC。"""
    keywords, reason = RISK_RULES[_RX_RULE_IDX]
    text = _OTC_RE.sub("", task)
    for kw in keywords:
        if kw in text:
            _observe_block(kw, reason)
            return True, _localized(reason, _REASON_T.get(reason, {}).get(_lang(task)))
    return False, ""


def keyword_hits(task: str) -> list[str]:
    """第二行（大额 / 特批 / 返点 / 回扣…）在原文里出现的词（去掉大小写重复·按词表顺序）。只用来当提醒。"""
    seen: list[str] = []
    for kw in RISK_RULES[_EXEMPT_RULE_IDX][0]:
        if kw in task and kw.lower() not in seen:
            seen.append(kw.lower())
    return seen


def loose_amount(task: str) -> float | None:
    """不看动作词的金额线（提醒用）：原话里带货币写法的金额达到大额线 → 金额；调取已签合同存档件的照旧不算。"""
    top = _top_amount(task)
    return top if top >= _amount_line() and not _archive_lookup(task) else None


def keyword_reason(task: str) -> str:
    """第二行的拦截原因（与 risk_check 同一句·按提问语种在前加一句对方语言）。"""
    reason = RISK_RULES[_EXEMPT_RULE_IDX][1]
    return _localized(reason, _REASON_T.get(reason, {}).get(_lang(task)))


def amount_reason(amount: float, task: str) -> str:
    """金额线的拦截原因（与 risk_check 同一句）。"""
    reason = (
        f"金额约 ¥{amount:,.0f}，达到大额审批线（¥{_amount_line():,.0f}），"
        "须经老板审批后再执行。"
    )
    local = _AMOUNT_REASON_T.get(_lang(task))
    return _localized(reason, local.format(amount=f"{amount:,.0f}", line=f"{_amount_line():,.0f}")
                      if local else None)
