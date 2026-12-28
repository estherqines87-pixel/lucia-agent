"""业务全景·实体对齐的纯函数（只许标准库·不碰库、不调任何外部服务）。

同一个客户 / 产品 / 订单 / 项目 / 合同 / 发票 / 回款在 Lucia、ERP、CRM、电商、聊天、单据里各有一份记录——这里判断「是不是同一个」：
  1. **先比硬编号**：订单号 / 合同号 / 客户编码 / 产品编号 / 发票号 / 运单号 / 税号 / 手机号与邮箱指纹 / 渠道身份指纹。
     - 全企业通用的编号（合同号、发票号、运单号、税号、Lucia 自己的编号、手机 / 邮箱 / 渠道身份指纹）一样 → 同一个（1.0·自动连）；
     - 只在某个系统里唯一的编号（「客户编码」「订单号」「SKU」…）按来源隔开：同一来源同一编号 → 同一个；
       **不同来源**编号恰好一样 → 只算中把握（0.8·待确认），不同系统的编号撞号很常见；
     - 同一来源里两个不同编号、或两个不同税号 / 不同 Lucia 编号 → 一定不是同一个（0·连名字一样也不连）。
  2. **再比名称**（只对客户 / 产品 / 项目）：全半角、大小写、空格标点归一；再去掉「有限公司 / Sdn Bhd / Ltd」等法律后缀比核心名；
     相似度用标准库 difflib。完全同名且够长 → 0.92（自动连·但同时有两家都这么像时不自动连）；只差后缀 → 0.85；
     名字「像」最多 0.8——**绝不因为名字像就自动合并**（低于自动线 0.9，只进「待确认」）。项目名只进待确认，不自动连。
  3. 订单 / 合同 / 发票 / 回款只认编号，不按名字比。
手机号 / 邮箱 / 渠道里的用户编号是个人信息：这里只接收**已经算好的指纹**（HMAC·由 bizview.fingerprint 算），从不存明文。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

KINDS: tuple[str, ...] = ("customer", "product", "order", "project", "invoice", "payment", "contract", "content")
KIND_CN: dict[str, str] = {"customer": "客户", "product": "产品", "order": "订单", "project": "项目",
                           "invoice": "发票", "payment": "回款", "contract": "合同", "content": "内容"}   # content：C11 内容发布
NAME_KINDS = frozenset({"customer", "product", "project"})     # 这几类才按名字比
NAME_AUTO_KINDS = frozenset({"customer", "product"})            # 名字一模一样时能自动连的（项目同名常见·只进待确认）

AUTO = 0.9          # ≥ 自动连
REVIEW = 0.75       # ≥ 进「待确认」；更低不连
# （attack /）：**自报的名称**（聊天里的昵称 / 资料名、询盘与预约里对方填的公司名、外部 AI 买家报的公司名）没人核实过——
# 再像也只到这里（≥ 待确认线、< 自动线）：只进「待确认」等老板 / 经理点，绝不据此自动认成现有客户、更不把这次带来的手机
# / 邮箱 / 渠道身份指纹登记到那位客户名下。自动线只留给硬编号（合同号 / 税号 / 系统编号 / 已登记的手机邮箱指纹…）和我方
# 自己系统里的名称（Lucia 客户名册 / ERP / CRM / 单据）。反过来也一样：只凭自报线索建起来的那条记录（名下编号全是自报的
# ·bizview_links.linked_by='claimed'），我方系统后来出现同名客户时也不自动并过去（否则先留一条同名询盘、等真客户进来，
# 自己的号码照样成了真客户的编号）。
CLAIMED_NAME_CAP = 0.85
CLAIMED_NOTE = "名称是对方自己报的（未核实）"

# 全企业通用（跨来源）的编号；其余编号按来源隔开
GLOBAL_KEYS = frozenset({"lucia_id", "contract_no", "invoice_no", "tracking_no", "tax_id",
                         "phone_fp", "email_fp", "channel_fp"})
SCOPED_KEYS = frozenset({"code", "order_no", "customer_code", "product_code", "sku", "project_code", "payment_ref"})
# 两边都有、却不一样 → 一定不是同一个
CONFLICT_GLOBAL = frozenset({"lucia_id", "tax_id", "contract_no", "invoice_no"})
FP_KEYS = frozenset({"phone_fp", "email_fp", "channel_fp"})
KEY_CN: dict[str, str] = {
    "lucia_id": "系统编号", "contract_no": "合同号", "invoice_no": "发票号", "tracking_no": "运单号", "tax_id": "税号",
    "phone_fp": "手机号", "email_fp": "邮箱", "channel_fp": "渠道身份", "code": "编号", "order_no": "订单号",
    "customer_code": "客户编码", "product_code": "产品编号", "sku": "SKU", "project_code": "项目编号", "payment_ref": "流水号",
}

_LEGAL_SUFFIXES: tuple[str, ...] = tuple(sorted({
    "股份有限公司", "有限责任公司", "集团有限公司", "集团股份有限公司", "有限公司", "股份公司", "公司", "集团",
    "sdnbhd", "berhad", "bhd", "pteltd", "privatelimited", "limited", "ltd", "incorporated", "inc", "corporation",
    "corp", "company", "llc", "plc", "gmbh", "co", "pty", "pvt", "sarl", "srl", "bv", "ag", "kk",
}, key=len, reverse=True))
_PUNCT = re.compile(r"[\s　.,，。·•\-_/\\&'\"“”‘’()（）\[\]【】<>《》:：;；!！?？+*#@|]+")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def norm_name(s: Any) -> str:
    """全半角 / 大小写 / 空格标点归一（不去后缀）。"""
    t = unicodedata.normalize("NFKC", str(s or "")).casefold()
    return _PUNCT.sub("", t)[:200]


def core_name(s: Any) -> str:
    """norm_name 之后再反复去掉结尾的法律后缀（「有限公司」「Sdn Bhd」「Ltd」…）。去完为空就保留原样。"""
    n = norm_name(s)
    changed = True
    while changed and n:
        changed = False
        for suf in _LEGAL_SUFFIXES:
            if n.endswith(suf) and len(n) > len(suf):
                n = n[: -len(suf)]
                changed = True
                break
    return n or norm_name(s)


def norm_code(v: Any) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(v or ""))).upper()[:120]


def norm_phone(v: Any) -> str:
    """手机号 → 本国号码数字（去国家号 / 开头 0 / 分隔符）。与 C11 / C7 / C3 同一个（shared/pii_fp·带国家号表）。"""
    from poc_pharma.shared.pii_fp import norm_phone as _np
    return _np(v)


def norm_email(v: Any) -> str:
    from poc_pharma.shared.pii_fp import norm_email as _ne
    return _ne(v)


def is_fp(v: Any) -> bool:
    return bool(_HEX64.match(str(v or "")))


@dataclass
class Probe:
    """一侧的「线索」：名称（已归一）+ 编号集合 {(类型, 值)}。值：通用编号原值；按来源编号写成「来源|值」。"""
    kind: str
    name: str = ""
    norm: str = ""
    core: str = ""
    keys: set[tuple[str, str]] = field(default_factory=set)
    claimed: bool = False        # 这一侧是「只凭对方自报的线索建的记录」（名下编号全是自报的）→ 按名称只当待确认候选


def scoped_value(source: str, v: str) -> str:
    return f"{source}|{v}"


def _split_scoped(v: str) -> tuple[str, str]:
    src, _, raw = v.partition("|")
    return (src, raw) if raw else ("", v)


def score_pair(a: Probe, b: Probe) -> tuple[float, list[str]]:
    """两侧是不是同一个：(把握 0~1, 理由)。0 = 一定不是。纯函数。"""
    if a.kind != b.kind:
        return 0.0, ["类型不同"]
    # ① 硬编号相同 → 同一个
    same = a.keys & b.keys
    if same:
        t, _v = sorted(same)[0]
        return 1.0, [f"{KEY_CN.get(t, t)}相同"]
    # ② 硬编号冲突 → 一定不是
    for t in CONFLICT_GLOBAL:
        av = {v for k, v in a.keys if k == t}
        bv = {v for k, v in b.keys if k == t}
        if av and bv and not (av & bv):
            return 0.0, [f"{KEY_CN.get(t, t)}不同"]
    a_sc: dict[tuple[str, str], set[str]] = {}
    b_sc: dict[tuple[str, str], set[str]] = {}
    for k, v in a.keys:
        if k in SCOPED_KEYS:
            src, raw = _split_scoped(v)
            a_sc.setdefault((k, src), set()).add(raw)
    for k, v in b.keys:
        if k in SCOPED_KEYS:
            src, raw = _split_scoped(v)
            b_sc.setdefault((k, src), set()).add(raw)
    for key, av in a_sc.items():
        bvals = b_sc.get(key)
        if bvals and not (av & bvals):
            return 0.0, [f"同一系统里{KEY_CN.get(key[0], key[0])}不同"]
    best, why = 0.0, []
    # ③ 不同系统里编号恰好一样 → 中把握（撞号常见·只进待确认）
    for (k, src), av in a_sc.items():
        for (k2, src2), bv in b_sc.items():
            if k == k2 and src != src2 and av & bv:
                best, why = 0.8, [f"不同系统里{KEY_CN.get(k, k)}一样（{sorted(av & bv)[0]}）"]
    # ④ 名称（只对客户 / 产品 / 项目）
    if a.kind in NAME_KINDS and a.core and b.core:
        s, w = _name_score(a, b)
        if s > best:
            best, why = s, w
    return round(best, 3), why


def _name_score(a: Probe, b: Probe) -> tuple[float, list[str]]:
    if a.norm and a.norm == b.norm:
        if a.kind in NAME_AUTO_KINDS and len(a.core) >= 4:
            return 0.92, ["名称完全一样"]
        return 0.8, ["名称一样（名称较短或是项目名·需要确认）"]
    if a.core == b.core and len(a.core) >= 2:
        return 0.85, ["名称只差公司后缀（如「有限公司 / Sdn Bhd / Ltd」）"]
    ratio = SequenceMatcher(None, a.core, b.core).ratio()
    if ratio >= 0.85:
        return round(0.6 + 0.2 * ratio, 3), [f"名称相近（相似度 {ratio:.2f}）"]
    return round(ratio * 0.7, 3), [f"名称相似度 {ratio:.2f}"]


def decide(scored: list[tuple[int, float, list[str]]]) -> tuple[int | None, list[tuple[int, float, list[str]]]]:
    """候选 [(实体号, 把握, 理由)] → (自动连到的实体号 | None, 进待确认的候选)。
    自动连只在「唯一一个 ≥ 自动线、且没有第二个 ≥ 待确认线」时成立（两家都很像 → 交人确认，不替人选）。
    把握 1.0（硬编号相同）总是自动连（同一编号只会对到一个实体）。"""
    ranked = sorted((x for x in scored if x[1] > 0), key=lambda x: -x[1])
    if not ranked:
        return None, []
    top = ranked[0]
    if top[1] >= 1.0:
        return top[0], []
    review = [x for x in ranked if x[1] >= REVIEW]
    if top[1] >= AUTO and len(review) == 1:
        return top[0], []
    return None, review[:5]


def cap_claimed(score: float, why: list[str]) -> tuple[float, list[str]]:
    """自报名称的把握封顶（见 CLAIMED_NAME_CAP）。只在「没有任何硬编号对上」的名称比对那一步用。纯函数。"""
    if score <= 0:
        return score, why
    return min(float(score), CLAIMED_NAME_CAP), [*why, CLAIMED_NOTE]


__all__ = ["AUTO", "CLAIMED_NAME_CAP", "CLAIMED_NOTE", "CONFLICT_GLOBAL", "FP_KEYS", "GLOBAL_KEYS", "KEY_CN", "KINDS", "KIND_CN", "NAME_KINDS", "Probe",
           "REVIEW", "SCOPED_KEYS", "cap_claimed", "core_name", "decide", "is_fp", "norm_code", "norm_email", "norm_name", "norm_phone",
           "score_pair", "scoped_value"]
