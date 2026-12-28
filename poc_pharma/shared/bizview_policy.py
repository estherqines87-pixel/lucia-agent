"""业务全景·字段级权威来源（纯函数·只许标准库）。

口径：**我们的底线 > 企业自己的规矩 > AI 判断**。
  - 平台默认（底线·写死在这里）：金额 / 库存 / 开票 / 付款以业务系统（Lucia 自己的表 / ERP / 电商平台）为准；
    合同条款以签字合同（单据·带凭证）为准；状态以凭证为准；价格只认 Lucia / ERP；审批结论只认 Lucia 自己的审批单；
    **客户聊天（chat:*）与外部 AI 买家（agent:*）只当信号，永远不能成为金额 / 价格 / 数量 / 状态 / 条款 / 审批结论的权威**；
    AI 生成的摘要（ai）最低，只在普通文字上排最后。
  - 企业规矩（bizview.add_company_rule）只能在底线之内：调整允许来源的先后、指定「以 X 为准」、去掉某个来源（更严）、
    把某一步要的凭证收窄（更严）——不能把底线不许的来源抬上去（例：把客户聊天设成金额依据 → 拒绝并说明原因）。
来源写法：lucia / erp:<厂商> / crm:<厂商> / ecom:<平台> / chat:<渠道> / agent:<名> / doc / human / ai。
"""
from __future__ import annotations

import fnmatch
import re
from typing import Any

SOURCE_FAMILIES: tuple[str, ...] = ("lucia", "erp", "crm", "ecom", "chat", "agent", "doc", "human", "ai")
SOURCES: dict[str, str] = {
    "lucia": "Lucia 系统里的记录", "erp:*": "进销存 / 财务软件", "crm:*": "客户关系系统（CRM）", "ecom:*": "电商平台",
    "chat:*": "客户聊天（只当信号）", "agent:*": "外部 AI 买家（只当信号）", "doc": "单据 / 签字凭证",
    "human": "员工确认", "ai": "AI 生成的摘要（最低）",
    # 全渠道记的物流状态与对账流水（原来不认 = 这两类断言整条被拒、业务全景看不到「快递已签收 / 银行已到账」）
    "logistics:*": "物流（快递公司）", "bank:*": "银行 / 支付流水",
}
_SOURCE_RE = re.compile(r"^(lucia|doc|human|ai|(erp|crm|ecom|chat|agent|logistics|bank):[a-z0-9_\-]{1,30})$")
_PATTERN_RE = re.compile(r"^(lucia|doc|human|ai|(erp|crm|ecom|chat|agent|logistics|bank):(\*|[a-z0-9_\-]{1,30}))$")
VENDOR_CN: dict[str, str] = {
    "kingdee": "金蝶", "yonyou": "用友", "grasp": "管家婆", "autocount": "AutoCount", "sqlaccount": "SQL Account",
    "netsuite": "NetSuite", "xero": "Xero", "quickbooks": "QuickBooks", "hubspot": "HubSpot", "salesforce": "Salesforce",
    "shopify": "Shopify", "taobao": "淘宝", "douyin": "抖店", "pdd": "拼多多", "jd": "京东", "shopee": "Shopee",
    "lazada": "Lazada", "whatsapp": "WhatsApp", "wecom": "企业微信", "wecom_external": "企业微信客户", "feishu": "飞书",
    "telegram": "Telegram", "line": "LINE", "zalo": "Zalo", "messenger": "Messenger", "instagram": "Instagram",
    "email": "邮件", "sms": "短信", "kefu_web": "网页客服", "storefront": "AI 买家前台", "dingtalk": "钉钉",
}
FAMILY_CN: dict[str, str] = {"lucia": "Lucia", "erp": "进销存 / 财务", "crm": "CRM", "ecom": "电商", "chat": "聊天",
                             "agent": "外部 AI", "doc": "单据", "human": "员工确认", "ai": "AI 摘要",
                             "logistics": "物流", "bank": "银行 / 支付流水"}
BANK_CN: dict[str, str] = {"bank": "银行", "wechat": "微信支付", "alipay": "支付宝", "other": "其他"}   # bank:* 的子类

# ── 字段 → 类别 ───────────────────────────────────────────────────────────────
FIELD_CLASS: dict[str, str] = {
    **dict.fromkeys(("amount", "total", "total_amount", "paid_amount", "balance", "receivable", "invoice_amount",
                     "payment_amount", "tax", "cost", "deal_amount", "statement_closing", "refund_amount"), "money"),
    **dict.fromkeys(("price", "unit_price", "retail_price", "wholesale_price", "vip_price", "agreed_price"), "price"),
    **dict.fromkeys(("qty", "quantity", "stock"), "qty"),
    **dict.fromkeys(("status", "stage", "signed_at", "delivered_at", "shipped_at", "accepted_at", "invoiced_at",
                     "paid_at", "closed_at"), "status"),
    **dict.fromkeys(("payment_terms", "acceptance_criteria", "delivery_terms", "contract_terms", "due_date",
                     "warranty"), "terms"),
    **dict.fromkeys(("approval", "approval_status"), "approval"),
    **dict.fromkeys(("phone", "mobile", "email", "address", "contact", "contact_person", "contact_phone", "buyer",
                     "id_no", "receiver", "signer"), "pii"),
    **dict.fromkeys(("name", "tier", "category", "province", "country", "customer_type", "is_vip", "spec", "unit",
                     "currency", "invoice_no", "tracking_no", "carrier", "shop", "platform", "items", "owner",
                     "last_contact_at", "order_date", "issue_date"), "identity"),
}
CLASS_CN: dict[str, str] = {"money": "金额", "price": "价格", "qty": "数量 / 库存", "status": "状态", "terms": "合同条款",
                            "approval": "审批结论", "pii": "联系方式", "identity": "基本信息", "text": "文字说明"}
FIELD_CN: dict[str, str] = {
    "amount": "金额", "total": "合计", "total_amount": "订单金额", "paid_amount": "已付金额", "balance": "余额",
    "receivable": "应收", "invoice_amount": "开票金额", "payment_amount": "回款金额", "tax": "税额", "cost": "成本",
    "deal_amount": "成交金额", "statement_closing": "对账期末余额", "refund_amount": "退款金额",
    "price": "价格", "unit_price": "单价", "retail_price": "零售价", "wholesale_price": "批发价", "vip_price": "会员价",
    "agreed_price": "协议价", "qty": "数量", "quantity": "数量", "stock": "库存", "status": "状态", "stage": "阶段",
    "signed_at": "签约", "delivered_at": "交付", "shipped_at": "发货", "accepted_at": "验收", "invoiced_at": "开票",
    "paid_at": "回款", "closed_at": "关闭", "payment_terms": "付款条件", "acceptance_criteria": "验收标准",
    "delivery_terms": "交付条款", "contract_terms": "合同条款", "due_date": "到期日", "warranty": "质保",
    "approval": "审批结论", "approval_status": "审批状态", "phone": "电话", "mobile": "手机", "email": "邮箱",
    "address": "地址", "contact": "联系人", "contact_person": "联系人", "contact_phone": "联系电话", "buyer": "买家",
    "id_no": "证件号", "receiver": "收货人", "signer": "签收人", "name": "名称", "tier": "客户等级", "category": "分类",
    "province": "地区", "country": "国家", "customer_type": "客户类型", "is_vip": "VIP", "spec": "规格", "unit": "单位",
    "currency": "币种", "invoice_no": "发票号", "tracking_no": "运单号", "carrier": "快递公司", "shop": "店铺",
    "platform": "平台", "items": "商品", "owner": "负责人", "last_contact_at": "最近联系", "order_date": "下单日期",
    "issue_date": "开票日期", "summary": "摘要", "note": "备注",
}
MONEY_CLASSES = frozenset({"money", "price"})

# ── 员工看自己负责客户的金额（只看不改）─────────────────────────────
# 白名单从严：只放「这位客户跟我们往来了多少钱」——订单额 / 已付 / 应收 / 开票 / 回款 / 退款 / 成交（商机）金额 / 对账余额。
# 不在名单里的钱照旧只给老板 / 经理：价格类（单价 / 零售价 / 批发价 / 协议价…·价格红线只归老板）、成本、税额，
# 以及名字里带「成本 / 毛利 / 利润 / 出厂价 / 底价 / 进价」字眼的任何字段（含对不上统一字段原样保留的 custom:*）。
STAFF_MONEY_FIELDS: frozenset[str] = frozenset({
    "amount", "total", "total_amount", "paid_amount", "balance", "receivable", "invoice_amount", "payment_amount",
    "deal_amount", "refund_amount", "statement_closing"})
_STAFF_NEVER = re.compile(r"cost|margin|profit|markup|factory|floor[_ ]?price|purchase[_ ]?price|buy[_ ]?price|"
                          r"成本|毛利|利润|出厂|底价|进价|进货价|采购价|kos|untung|harga[_ ]?kilang", re.I)


_DEAL_AMOUNT = re.compile(r"^deal:[^:]{1,40}:amount$")


def staff_never(field: Any) -> bool:
    """字段名带成本 / 毛利 / 利润 / 出厂价 / 底价 / 进价字眼 → 不管归哪一类、开关开没开，都不给老板 / 经理以外的人。"""
    return bool(_STAFF_NEVER.search(str(field or "")))


# 权威顺序里归「文字类」、但值就是钱的字段（进销存导入的应收余额 / 发票欠款 / 库存货值，以及原样保留的自定义列「custom:
# 单价」之类）。原来「谁能看钱」与读出口价格红线都只认金额 / 价格两类 → 这些字段对员工照出、挂在受管制品上也照出。只扩
# 「这是不是钱」的判定（可见性 / 读出口价格红线用），**不改** field_class（权威顺序 / 冲突比对不变）。
TEXT_MONEY_FIELDS: frozenset[str] = frozenset({"stock_value", "amount_due", "receivable_balance", "unit_cost", "subtotal",
                                               "discount", "gross_margin", "list_price"})
# 其中「这位客户欠我们多少」两项与应收同口径：员工在自己负责的客户上可以看（D2-1 白名单的延伸）；其余（货值 = 成本口径、
# 单价、折扣、自定义列）一律只给老板 / 经理。
STAFF_TEXT_MONEY_OK: frozenset[str] = frozenset({"amount_due", "receivable_balance"})
_MONEY_NAME = re.compile(
    r"price|amount|cost|subtotal|total|balance|receivable|payable|outstanding|margin|profit|revenue|rebate|discount|"
    r"debit|credit|_value$|^value$|\bfee\b|_fee$|\btax\b|_tax$|"
    r"价|金额|成本|货值|毛利|利润|费用|返点|折扣|合计|小计|总额|应收|应付|实收|实付|余额|欠款|货款|营收|销售额|"
    r"harga|amaun|jumlah|\bkos\b|untung|bayaran|rebat|diskaun", re.I)
# 名字里带这些尾巴 / 字眼的是日期、编号、数量、状态，不是钱（「receivable_due」是到期日、「price_list_no」是编号）
_NOT_MONEY_NAME = re.compile(r"(_at|_on|_date|_time|_due|_no|_id|_code|_qty|_days|_status|_terms|_count|_change|"
                             r"日期|时间|天数|编号|单号|数量|状态|币种|currency)$", re.I)


# 数量 / 日期 / 编号 / 往来单位名样子的字段名或键名：里面的数字不是价格（读出口价格红线复核时只抹价格写法、不抹裸数字——
# 数量照常给，「某医院 3 分院」这种名字不被抹花）
_PLAIN_NAME = re.compile(r"(_at|_on|_date|_time|_due|_no|_id|_code|_qty|_days|_count|日期|时间|天数|编号|单号|数量|库存|件数)$|"
                         r"^(qty|quantity|stock|date|due|code|sku|barcode|warehouse|items|customer|supplier|vendor|product|"
                         r"salesperson|account|contra|dc|shop|platform|carrier|unit|spec|category)$", re.I)


def plain_name(name: Any) -> bool:
    n = str(name or "")
    return bool(_PLAIN_NAME.search(n[7:] if n.startswith("custom:") else n))


def money_name(name: Any) -> bool:
    """一个字段名 / 字典里的键名，看起来是不是钱（价 / 金额 / 成本 / 合计 / 余额…·中英马）。日期 / 编号 / 数量 / 币种不算。"""
    n = str(name or "")
    if n.startswith("custom:"):
        n = n[7:]
    if not n or _NOT_MONEY_NAME.search(n):
        return False
    return bool(_MONEY_NAME.search(n))


def is_money_field(field: Any, cls: Any = None) -> bool:
    """给「谁能看钱」与读出口价格红线用的判定：金额 / 价格类，外加 CRM 商机金额挂在客户上的写法（deal:<编号>:amount·它在权威
    顺序里归文字类，但对可见性来说就是钱——原来漏在外面，任何看得到这位客户的员工都看得到），以及文字类里值就是钱的字段
    （TEXT_MONEY_FIELDS + 名字带钱字眼的文字类字段）。权威顺序 / 冲突比对不用它。"""
    f = str(field or "")
    if cls in MONEY_CLASSES or field_class(f) in MONEY_CLASSES or bool(_DEAL_AMOUNT.match(f)):
        return True
    return f in TEXT_MONEY_FIELDS or (field_class(f) == "text" and not f.startswith("deal:") and money_name(f))


def money_parts(value: Any, depth: int = 0) -> bool:
    """值是字典 / 列表、里面有钱字眼的键（进销存的行项目 {product, qty, price, amount}、报价事件 {total, items}…）。"""
    if depth > 6:
        return False
    if isinstance(value, dict):
        return any((money_name(k) and v not in (None, "", {}, [])) or money_parts(v, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return any(money_parts(x, depth + 1) for x in value[:200])
    return False


def redact_money_parts(value: Any, placeholder: str, depth: int = 0) -> Any:
    """把字典 / 列表里钱字眼的键下面的值换成占位（品名、数量、日期这些不是钱的照留）。没有这种键 → 原样返回同一个对象。"""
    if depth > 6 or not money_parts(value, depth):
        return value
    if isinstance(value, dict):
        return {k: (placeholder if money_name(k) and v not in (None, "", {}, []) else redact_money_parts(v, placeholder, depth + 1))
                for k, v in value.items()}
    return [redact_money_parts(x, placeholder, depth + 1) for x in value]


# 值是字典的事件类字段里，「这位客户跟我们往来了多少钱」的几种（报价合计 / 合同额 / 回款）：员工在自己负责的客户上可以看；
# 行项目（里面是单价·行金额除以数量也是单价）、记账分录等其余的，钱字眼的键一律只给老板 / 经理。
STAFF_PARTS_OK: frozenset[str] = frozenset({"quotation", "contract", "payment"})


def staff_parts(field: Any, value: Any, own: bool, placeholder: str) -> Any:
    """给老板 / 经理之外的人：字典 / 列表值里钱字眼的键换成占位（Y2）。own 且字段在 STAFF_PARTS_OK → 只换成本 / 毛利 /
    出厂价字眼的键。没有要换的 → 原样返回同一个对象。"""
    if not isinstance(value, (dict, list)):
        return value
    if own and str(field or "") in STAFF_PARTS_OK:
        def _never(v: Any, depth: int = 0) -> Any:
            if depth > 6:
                return v
            if isinstance(v, dict):
                return {k: (placeholder if staff_never(k) and x not in (None, "", {}, []) else _never(x, depth + 1))
                        for k, x in v.items()}
            if isinstance(v, list):
                return [_never(x, depth + 1) for x in v]
            return v
        out = _never(value)
        return out if out != value else value
    return redact_money_parts(value, placeholder)


def staff_money_ok(field: Any) -> bool:
    """员工在**自己负责的客户**上能看的钱类字段（白名单）。价格类、成本、税额、带敏感字眼的一律 False。"""
    f = str(field or "")
    if staff_never(f):
        return False
    if _DEAL_AMOUNT.match(f):          # CRM 商机金额挂在客户上的写法（deal:<编号>:amount）
        return True
    if f in STAFF_TEXT_MONEY_OK:       # 应收余额 / 发票欠款（进销存导入·文字类）：与「应收」同口径
        return True
    if field_class(f) != "money":
        return False
    return f in STAFF_MONEY_FIELDS or f.endswith("_amount")

# 平台默认权威顺序（排前面的优先）。没列在里面的来源 = 不能当这一类的依据（只当信号）。
PLATFORM_AUTHORITY: dict[str, tuple[str, ...]] = {
    "money": ("lucia", "erp:*", "ecom:*", "doc", "bank:*", "crm:*", "human"),
    "price": ("lucia", "erp:*"),
    "qty": ("lucia", "erp:*", "ecom:*", "doc", "human", "crm:*"),
    "status": ("doc", "lucia", "erp:*", "ecom:*", "logistics:*", "bank:*", "human", "crm:*"),
    "terms": ("doc", "lucia", "erp:*", "crm:*", "human"),
    "approval": ("lucia",),
    "pii": ("lucia", "crm:*", "erp:*", "doc", "ecom:*", "human", "chat:*", "agent:*"),
    "identity": ("lucia", "crm:*", "erp:*", "doc", "ecom:*", "human", "chat:*", "agent:*"),
    "text": ("human", "lucia", "doc", "crm:*", "erp:*", "ecom:*", "logistics:*", "bank:*", "chat:*", "agent:*", "ai"),
}
# 底线：这些类别里，下面的来源永远不能当依据（企业规矩也抬不上去）
NEVER_AUTHORITY: dict[str, frozenset[str]] = {
    c: frozenset({"chat", "agent", "ai"}) for c in ("money", "price", "qty", "status", "terms", "approval")}
NEVER_AUTHORITY["price"] = frozenset({"chat", "agent", "ai", "crm", "ecom", "doc", "human", "logistics", "bank"})
NEVER_AUTHORITY["approval"] = frozenset({"erp", "crm", "ecom", "chat", "agent", "doc", "human", "ai", "logistics", "bank"})
NEVER_AUTHORITY["money"] = NEVER_AUTHORITY["money"] | {"logistics"}     # 快递公司不知道钱
NEVER_AUTHORITY["terms"] = NEVER_AUTHORITY["terms"] | {"logistics", "bank"}
NEVER_AUTHORITY["pii"] = frozenset({"ai"})
NEVER_AUTHORITY["identity"] = frozenset({"ai"})
SIGNAL_ONLY = frozenset({"chat", "agent"})   # 这两族来源恒打污染标记（外来内容是数据不是指令）


class RuleError(ValueError):
    """企业规矩不合规（人话）。"""


def valid_source(s: Any) -> bool:
    return bool(_SOURCE_RE.match(str(s or "")))


def valid_pattern(p: Any) -> bool:
    return bool(_PATTERN_RE.match(str(p or "")))


def family(source: str) -> str:
    return str(source or "").split(":", 1)[0]


def field_class(field: str) -> str:
    f = str(field or "")
    if f in FIELD_CLASS:
        return FIELD_CLASS[f]
    if f.endswith("_amount") or f.endswith("_price"):
        return "money" if f.endswith("_amount") else "price"
    if f.endswith("_at") and f[:-3] in ("signed", "delivered", "accepted", "invoiced", "paid", "shipped", "closed"):
        return "status"
    return "text"


def field_label(field: str) -> str:
    return FIELD_CN.get(str(field or ""), str(field or ""))


# 挂在客户上的 CRM 商机字段（deal:<那一段>:<字段> / custom:deal:<那一段>:<原字段名>）给人看的叫法。字段名里的那一段不是给人看的
# （数字编号，或者编号换成的短记号·crm_model.deal_seg）——叫法用这个商机的名称：「商机「年度续约」的金额」。
_DEAL_SUB = re.compile(r"^deal:([a-z0-9_]{1,24}):([a-z0-9_]{1,24})$")
_DEAL_SUB_CUSTOM = re.compile(r"^custom:deal:([a-z0-9_]{1,24}):(.{1,60})$")
DEAL_SUB_CN: dict[str, str] = {"name": "名称", "stage": "阶段", "stage_state": "阶段状态", "amount": "金额", "currency": "币种",
                               "close_date": "预计成交日"}


def deal_sub(field: Any) -> tuple[str, str] | None:
    """商机字段 → (字段名里的那一段, 这个字段的叫法)；不是商机字段 → None。"""
    f = str(field or "")
    m = _DEAL_SUB.match(f)
    if m:
        return m.group(1), DEAL_SUB_CN.get(m.group(2), m.group(2))
    mc = _DEAL_SUB_CUSTOM.match(f)
    return (mc.group(1), mc.group(2)) if mc else None


def deal_label(field: Any, names: dict[str, str]) -> str | None:
    """商机字段给人看的叫法；names = {那一段: 商机名称}（调用方从同一位客户身上这个商机的名称那条说法里取·取不到就不给）。
    不是商机字段 → None。"""
    sub = deal_sub(field)
    if sub is None:
        return None
    name = str(names.get(sub[0]) or "").strip()[:20]
    return (f"商机「{name}」的{sub[1]}" if name else f"商机的{sub[1]}")[:40]


# 没进 VENDOR_CN 的子名：实际写进来的来源比上面那张表多——进销存按 erp_vendors 的 family（qbo / sql_account / sap_b1…三
# 十多家）、CRM 按 crm_model.PROVIDERS（zoho / fxiaoke…）、聊天按 im_channels（slack / teams…）、物流按查询服务名或「
# carrier」。原来查不到就把机器名直接放进括号（「进销存 / 财务（qbo）」「物流（carrier）」）。这里只补几个通用子名；其
# 余到各自的登记表现取显示名（登记表读不到 → 仍是原样，绝不抛）。
SUB_CN: dict[str, str] = {"other": "其他", "import": "导入的文件", "carrier": "快递公司", "kuaidi100": "快递100",
                          "statement": "对账单", "tmall": "天猫", "wa": "WhatsApp"}


def _registry_name(fam: str, sub: str) -> str:
    """子名在各自登记表里的显示名（没有 = 空串）。括号里的版本说明不带（「DATEV（…）」→「DATEV」）。"""
    try:
        if fam == "erp":
            from poc_pharma.shared import erp_vendors
            name = next((v.name for v in erp_vendors.VENDORS if sub in (v.family, v.key)), "")
        elif fam == "crm":
            from poc_pharma.shared import crm_model
            name = str((crm_model.PROVIDERS.get(sub) or {}).get("name") or "")
        elif fam == "chat":
            from poc_pharma.shared import im_channels
            name = str(im_channels.NAMES.get(sub) or "")
        else:
            name = ""
    except Exception:  # noqa: BLE001 - 登记表读不到：照原来显示
        return ""
    return name.split("（", 1)[0].strip()[:40]


def sub_label(fam: str, sub: str) -> str:
    """来源子名的显示名：本表 → 通用子名 → 各自登记表 → 原样。"""
    if fam == "bank" and sub in BANK_CN:
        return BANK_CN[sub]
    return VENDOR_CN.get(sub) or SUB_CN.get(sub) or _registry_name(fam, sub) or sub


def source_label(source: str) -> str:
    fam, _, sub = str(source or "").partition(":")
    if not sub or sub == "*":          # 「erp:*」= 整族（原来显示成「进销存 / 财务（*）」）
        return FAMILY_CN.get(fam, fam)
    return f"{FAMILY_CN.get(fam, fam)}（{sub_label(fam, sub)}）"


# ── 老板的原话词 → 机器字段 / 来源（C6「一句话改规矩」送来的是原话） ─────────────
# C6 把「针对验收状态·以客户签字的验收单为准」原样送来：field / prefer 是老板的说法，不是机器名——不翻就是
# 「不认识这个来源」（规矩根本立不起来）、或字段被归成「文字说明」（以错的类别判底线）。按关键词翻；认不出的原样留着，
# validate_rule 照旧给人话报错。顺序有讲究：先金额 / 条款（「开票金额」「验收标准」）再状态（「开票」「验收」）。
_FIELD_WORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("开票金额", "发票金额"), "invoice_amount"), (("回款金额", "收款金额", "付款金额", "到账金额"), "payment_amount"),
    (("退款金额",), "refund_amount"), (("应收", "欠款", "未收"), "receivable"), (("余额",), "balance"),
    (("单价", "协议价", "批发价", "零售价", "会员价", "售价", "报价", "价格", "价钱"), "price"),
    (("金额", "总额", "总价", "货款", "合同额", "成交额", "费用"), "amount"),
    (("库存",), "stock"), (("数量", "件数", "箱数", "台数"), "qty"),
    (("付款条件", "账期", "付款方式", "结算方式"), "payment_terms"), (("验收标准",), "acceptance_criteria"),
    (("交付条款", "交货条款"), "delivery_terms"), (("质保", "保修"), "warranty"), (("到期", "截止"), "due_date"),
    (("合同条款", "条款"), "contract_terms"),
    (("审批",), "approval_status"),
    (("验收",), "accepted_at"), (("签约", "签合同", "签订"), "signed_at"), (("发货", "出库"), "shipped_at"),
    (("交付", "交货", "送达", "到货", "签收"), "delivered_at"), (("开票", "发票"), "invoiced_at"),
    (("回款", "付款", "收款", "到账", "打款"), "paid_at"), (("关闭", "结案", "完结"), "closed_at"),
    (("状态", "进度", "阶段", "到哪一步"), "status"),
)
_VENDOR_FAMILY: dict[str, str] = {
    **dict.fromkeys(("kingdee", "yonyou", "grasp", "autocount", "sqlaccount", "netsuite", "xero", "quickbooks"), "erp"),
    **dict.fromkeys(("hubspot", "salesforce"), "crm"),
    **dict.fromkeys(("shopify", "taobao", "douyin", "pdd", "jd", "shopee", "lazada"), "ecom"),
}
_EXTRA_VENDOR_WORDS: dict[str, str] = {"zoho": "crm:zoho", "pipedrive": "crm:pipedrive", "dynamics": "crm:dynamics",
                                       "纷享销客": "crm:fxiaoke", "销售易": "crm:xiaoshouyi", "sql account": "erp:sqlaccount",
                                       "天猫": "ecom:taobao", "抖音": "ecom:douyin"}
_SOURCE_WORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("erp", "进销存", "财务软件", "记账软件", "财务系统", "会计软件"), "erp:*"),
    (("crm", "客户管理系统", "客户关系"), "crm:*"),
    (("电商", "网店", "店铺后台", "平台订单"), "ecom:*"),
    (("银行流水", "银行到账", "到账记录", "流水"), "bank:*"),
    (("验收单", "签字", "签收单", "回单", "凭证", "单据", "合同", "盖章", "扫描件", "纸质", "书面"), "doc"),
    (("lucia", "系统里", "我们系统", "系统记录", "本系统"), "lucia"),
    (("员工确认", "人工确认", "负责人确认", "人工", "员工"), "human"),
    (("快递", "物流", "运单", "签收记录"), "logistics:*"),
    (("微信支付",), "bank:wechat"), (("支付宝",), "bank:alipay"),
    (("聊天", "微信", "whatsapp", "客户说", "客户消息", "私信"), "chat:*"),
    (("ai 摘要", "ai摘要", "ai 总结", "ai总结"), "ai"),
)


def field_from_words(word: Any) -> str:
    """老板说的「哪一项」→ 机器字段（认不出 / 本来就是机器名 → 原样）。"""
    w = str(word or "").strip()
    if not w or w in FIELD_CLASS or w in PLATFORM_AUTHORITY or re.fullmatch(r"[a-z][a-z0-9_]*", w):
        return w
    for kws, f in _FIELD_WORDS:
        if any(k in w for k in kws):
            return f
    return w


def source_from_words(word: Any) -> str:
    """老板说的「以什么为准」→ 来源写法（具体厂商优先·认不出 / 本来就合规 → 原样）。"""
    w = str(word or "").strip()
    if not w or valid_pattern(w):
        return w
    low = w.lower()
    for sub, cn in VENDOR_CN.items():
        fam = _VENDOR_FAMILY.get(sub)
        if fam and (cn.lower() in low or sub in low):
            return f"{fam}:{sub}"
    for k, v in _EXTRA_VENDOR_WORDS.items():
        if k in low:
            return v
    for kws, src in _SOURCE_WORDS:
        if any(k in low for k in kws):
            return src
    return w


def normalize_words(rule: dict[str, Any]) -> dict[str, Any]:
    """authority 规矩里的原话词翻成机器名；老板原话（C6 的 text）没有 note 时当 note 存下。其它形状原样。"""
    if not isinstance(rule, dict) or str(rule.get("type") or "") != "authority":
        return rule
    out = dict(rule)
    out["field"] = field_from_words(rule.get("field"))
    raw = rule.get("prefer")
    out["prefer"] = source_from_words(raw) if isinstance(raw, str) else [source_from_words(x) for x in (raw or [])]
    out["order"] = [source_from_words(x) for x in (rule.get("order") or [])]
    out["exclude"] = [source_from_words(x) for x in (rule.get("exclude") or [])]
    if not str(rule.get("note") or "").strip() and str(rule.get("text") or "").strip():
        out["note"] = str(rule.get("text"))
    return out


def matches(source: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(str(source or ""), str(pattern or ""))


def allowed(cls: str, source_or_pattern: str) -> bool:
    """底线是否允许这个来源当这一类的依据。"""
    return family(source_or_pattern) not in NEVER_AUTHORITY.get(cls, frozenset())


# ── 企业规矩 ──────────────────────────────────────────────────────────────────
RULE_TYPES = ("authority", "evidence")
_KIND_OK = ("customer", "product", "order", "project", "invoice", "payment", "contract", "content")


def validate_rule(rule: dict[str, Any], *, step_kinds: dict[str, set[str]] | None = None) -> dict[str, Any]:
    """企业规矩 → 规范形状（不合规 → RuleError·人话）。step_kinds：每一步平台允许的凭证种类（evidence 规矩用）。
    authority：{"type":"authority","field":"status"|类别,"prefer":来源 或 [来源…],"order":[来源先后…],"exclude":[来源…],
               "kind":可选,"note":可选}——prefer 与 order 合起来按先后挪到最前（C2 / C6 统一形状：prefer 给一个、order 给整串都行）
    evidence ：{"type":"evidence","step":"accepted","require":[凭证种类…],"note":可选}
    其它 type 现在不认（RuleError·人话）：认不出的规矩宁可不收，也不存一条不生效的。"""
    if not isinstance(rule, dict):
        raise RuleError("规矩格式不对")
    rule = normalize_words(rule)      # 送来的原话词先翻成机器名
    t = str(rule.get("type") or "")
    note = re.sub(r"\s+", " ", str(rule.get("note") or "")).strip()[:120]
    kind = str(rule.get("kind") or "")
    if kind and kind not in _KIND_OK:
        raise RuleError("不认识这类业务对象")
    if t == "authority":
        target = str(rule.get("field") or "").strip()
        if not target:
            raise RuleError("要说明是哪一项（如「状态」「金额」）以谁为准")
        cls = target if target in PLATFORM_AUTHORITY else field_class(target)
        base = PLATFORM_AUTHORITY[cls]
        raw_pref = rule.get("prefer")
        pref_list = [raw_pref] if isinstance(raw_pref, str) else list(raw_pref or [])
        order_in = [str(p).strip() for p in (rule.get("order") or []) if str(p).strip()]
        prefer = list(dict.fromkeys([str(p).strip() for p in pref_list if str(p).strip()] + order_in))
        exclude = [str(p).strip() for p in (rule.get("exclude") or []) if str(p).strip()]
        if not prefer and not exclude:
            raise RuleError("要说明以哪个来源为准，或者不再参考哪个来源")
        for p in prefer + exclude:
            if not valid_pattern(p):
                raise RuleError(f"不认识这个来源：{p[:40]}")
        for p in prefer:
            if not allowed(cls, p):
                raise RuleError(f"{SOURCES.get(p, source_label(p))}不能作为「{CLASS_CN.get(cls, cls)}」的依据"
                                f"（平台底线：{_floor_text(cls)}）")
        order = apply_authority(base, [{"prefer": prefer, "exclude": exclude}])
        if not order:
            raise RuleError("把所有来源都去掉了，这一项就没有依据了")
        return {"type": "authority", "field": target, "class": cls, "prefer": prefer, "order": order_in, "exclude": exclude,
                "kind": kind, "note": note}
    if t == "evidence":
        step = str(rule.get("step") or "").strip()
        kinds = (step_kinds or {}).get(step)
        if kinds is None:
            raise RuleError("不认识这一步")
        req = [str(k).strip() for k in (rule.get("require") or []) if str(k).strip()]
        if not req:
            raise RuleError("要说明这一步要哪种凭证")
        bad = [k for k in req if k not in kinds]
        if bad:
            raise RuleError(f"这一步平台认的凭证里没有「{bad[0][:30]}」——企业规矩只能把凭证收窄，不能放宽")
        return {"type": "evidence", "step": step, "require": list(dict.fromkeys(req)), "kind": kind, "note": note}
    raise RuleError("只支持两种规矩：「某一项以谁为准」和「某一步要什么凭证」")


def _floor_text(cls: str) -> str:
    if cls == "price":
        return "价格只认 Lucia 系统与进销存 / 财务软件"
    if cls == "approval":
        return "审批结论只认 Lucia 自己的审批单"
    return "客户聊天和外部 AI 买家只当信号，AI 摘要最低，都不能当金额、数量、状态、条款的依据"


def apply_authority(base: tuple[str, ...] | list[str], rules: list[dict[str, Any]]) -> list[str]:
    """平台默认顺序 + 企业规矩（按先后应用）→ 最终顺序。prefer 挪到最前（按给的先后）；exclude 去掉；
    prefer 里的来源若不在平台默认里（如 erp:kingdee 之于 erp:*），插在它所属的通配之前。底线不许的永远进不来。"""
    order = list(base)
    for r in rules:
        for p in r.get("exclude") or []:
            order = [x for x in order if x != p and not (p.endswith(":*") and matches(x, p))]
        pre = [p for p in (r.get("prefer") or []) if p]
        if pre:
            rest = [x for x in order if x not in pre]
            order = pre + rest
    seen: set[str] = set()
    out: list[str] = []
    for x in order:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def rank_of(order: list[str], source: str) -> int | None:
    """来源在权威顺序里排第几（0 最优）；不在 → None（只当信号）。"""
    for i, p in enumerate(order):
        if matches(source, p):
            return i
    return None


def describe_rule(r: dict[str, Any], step_labels: dict[str, str] | None = None) -> str:
    """规矩 → 一句人话（界面与回执用）。"""
    kind = f"（{('客户', '产品', '订单', '项目', '发票', '回款', '合同', '内容')[_KIND_OK.index(r['kind'])]}）" if r.get("kind") in _KIND_OK else ""
    if r.get("type") == "authority":
        tgt = field_label(r.get("field", "")) if r.get("field") not in PLATFORM_AUTHORITY else CLASS_CN.get(r["field"], r["field"])
        parts = []
        if r.get("prefer"):
            parts.append("以" + "、".join(SOURCES.get(p, source_label(p)) for p in r["prefer"]) + "为准")
        if r.get("exclude"):
            parts.append("不再参考" + "、".join(SOURCES.get(p, source_label(p)) for p in r["exclude"]))
        return f"「{tgt}」{kind}" + "，".join(parts)
    if r.get("type") == "evidence":
        lab = (step_labels or {}).get(r.get("step", ""), r.get("step", ""))
        from poc_pharma.shared.bizview_flows import DOC_KIND_CN
        return f"「{lab}」{kind}只认：" + "、".join(DOC_KIND_CN.get(k, k) for k in r.get("require") or [])
    return ""


__all__ = ["CLASS_CN", "FIELD_CLASS", "FIELD_CN", "MONEY_CLASSES", "NEVER_AUTHORITY", "PLATFORM_AUTHORITY", "RULE_TYPES",
           "RuleError", "SIGNAL_ONLY", "SOURCES", "SOURCE_FAMILIES", "STAFF_MONEY_FIELDS", "allowed", "apply_authority",
           "describe_rule", "family", "field_class", "field_label", "is_money_field", "matches", "rank_of", "source_label",
           "staff_money_ok", "money_name", "plain_name", "money_parts", "redact_money_parts", "staff_parts", "TEXT_MONEY_FIELDS",
           "STAFF_TEXT_MONEY_OK", "STAFF_PARTS_OK",
           "staff_never", "valid_pattern", "valid_source", "validate_rule"]
