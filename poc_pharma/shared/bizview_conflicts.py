"""业务全景·信息不一致：识别 → 分级 → 记录 → 转行动 → 收敛。

产品口径（讨论全文「信息不一致怎么判断」「有更好的方案吗」「全自动」「人定规则」几段）：
- 默认全自动、例外才找人。**
- 数据只经 C1 的接口读：`bizview.facts / current_state / authority_for`（本模块不读 C1 的表）；bizview 不在 /
  返回 None / 关着（FF_BIZVIEW）→ 什么都不做（与没有本模块逐字节一样）。
- 判一致在 bizview_compare（四步·拿不准一律「待确认」）；这里负责：按影响分级（C2-2）、记一条「信息不一致」单据、
  重要的转行动（C2-3·bizview_actions）、数据自己对上了就收敛（「已自动消除」）、周报汇总、可信度学习的数据来源（C2-5）。

分级（C2-2）：涉及钱（金额 / 价格 / 开票回款步骤）、交期（交货日期 / 交付验收步骤）、对外承诺（条款 / 承诺 / 签约）、
受管制品（任何一句说法或对象名里有受管制名·名单读不到从严当有）＝**重要**（提醒到负责人）；其它＝**一般**（只记进周报汇总，
不打扰人）。风险：钱 / 价格 / 合同 / 承诺 / 受管制品＝**高**（AI 不自动改·只有老板或经理能确认）；其它＝低（内部全自动问人 + 待办）。
阈值企业可调、**只能更严**（容差只能调小、「金额差多少才算重要」只能调低、只能多加重要字段）——`save_settings` 校验。

存储：`biz_docs`（shared/biz_store·已有表·不新建表不加迁移）——
  bv_conflict  一条不一致（ref = e{对象}:{字段}·status open / asked / resolved / dismissed / gone）·各来源原话加密存（seal）
  bv_watch     要看的对象（C1 写入断言后调 note_change·或本模块从 bizview.changed_entities 拉）·due_at = 下次看的时间
  bv_cfg       企业阈值（只能更严）
价格红线：每个出口（接口回包 / 提醒 / 周报）都过宽名单 `compute_guard.restricted_names()`（读不到 = 从严抹数字）；
外来说法（客户聊天 / 外部系统）过注入防护中和 + 标「外部信息·只当信号」。
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared import bizview_compare as bc
from poc_pharma.shared import bizview_flow as bf
from poc_pharma.shared import bizview_policy as _pol
from poc_pharma.shared.price_patterns import masked as _rx_masked

KIND = "bv_conflict"
WATCH = "bv_watch"
CFG = "bv_cfg"
LIVE = ("open", "asked")
DONE = ("resolved", "dismissed", "gone")
STATUSES = LIVE + DONE
MAX_FIELDS = 40
MAX_CLAIMS_KEPT = 8

# 平台默认阈值（企业只能调得更严）
PLATFORM: dict[str, float] = {**bc.DEFAULT_TOL, "important_money_min": 50.0}
_SETTING_MAX = {"money_abs_tol": 1_000_000.0, "money_pct_tol": 1.0, "qty_tol": 1_000_000.0, "date_tol_days": 365.0,
                "important_money_min": 1e12}
MAX_IMPORTANT_FIELDS = 30

KIND_CN = {"customer": "客户", "product": "产品", "order": "订单", "project": "项目", "invoice": "发票",
           "payment": "回款", "contract": "合同"}
FIELD_CN = {"status": "状态", "stage": "阶段", "amount": "金额", "total": "总额", "total_amount": "总额",
            "price": "价格", "unit_price": "单价", "quantity": "数量", "qty": "数量", "delivery_date": "交货日期",
            "due_date": "到期日", "paid_amount": "回款金额", "invoice_amount": "开票金额", "payment_terms": "付款条件",
            "terms": "条款", "warranty": "质保", "promise": "承诺", "discount": "折扣"}
# 来源显示名不在这里另存一张表：统一用 bizview_policy 那一张（source_label 见下）。
EXTERNAL = ("chat", "ecom")          # 外来的说法（客户 / 平台）：只当信号

MSG = {
    "off": "业务全景没有打开（或还没就绪），信息不一致识别暂不可用",
    "not_found": "没有这条信息不一致",
    "forbidden": "这条只有负责人、老板或经理能处理",
    "boss_only": "只有老板能改阈值",
    "looser": "阈值只能调得更严，不能比平台默认更松",
    "bad_value": "阈值填得不对",
    "too_many_fields": "重要字段最多加 30 个",
}

STATUS_CN = {"open": "待处理", "asked": "已问负责人", "resolved": "已确认", "dismissed": "不用处理", "gone": "已自动消除"}


class ConflictError(ValueError):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or MSG.get(code, code))
        self.code = code


def _now() -> datetime:
    return datetime.now(UTC)


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


# ── C1 接口（只调用不实现）────────────────────────────────────────────────────────
def bv() -> Any | None:
    """C1 的 shared/bizview；还没合进来 / 导入失败 → None（本模块什么都不做）。"""
    try:
        from poc_pharma.shared import bizview
        return bizview
    except Exception:  # noqa: BLE001
        return None


def enabled(eid: Any) -> bool:
    """冲突识别随 FF_BIZVIEW（C1 的企业级开关·出厂开·没数据时什么都不做）。"""
    m = bv()
    if m is None or eid is None:
        return False
    try:
        return bool(m.enabled(int(eid)))
    except Exception:  # noqa: BLE001
        return False


async def _facts(eid: int, entity_id: int) -> list[dict[str, Any]]:
    m = bv()
    if m is None:
        return []
    try:
        out = await m.facts(int(eid), int(entity_id))
    except Exception:  # noqa: BLE001
        return []
    return [f for f in (out or []) if isinstance(f, dict)]


async def _state(eid: int, entity_id: int) -> dict[str, Any]:
    m = bv()
    if m is None:
        return {}
    try:
        out = await m.current_state(int(eid), int(entity_id))
    except Exception:  # noqa: BLE001
        return {}
    return out if isinstance(out, dict) else {}


async def _responsible(eid: int, entity_id: int, fallback: int | None) -> int | None:
    """对象的负责人：业务全景提供 responsible_uid 就以它为准（它认「所属客户的负责人」——订单 / 项目自己身上没有负责人；
    指定的优先·否则 CRM 负责人对到的账号·认不出 = None → 去问老板）；没有这个函数（旧版 / 替身）→ 用 current_state 里取到的。"""
    m = bv()
    fn = getattr(m, "responsible_uid", None) if m is not None else None
    if fn is None:
        return fallback
    try:
        v = await fn(int(eid), int(entity_id))
        return int(v) if v else None
    except Exception:  # noqa: BLE001
        return None


def authority(eid: int, field_name: str) -> list[str]:
    m = bv()
    if m is None:
        return []
    try:
        return [str(x) for x in (m.authority_for(int(eid), field_name) or [])]
    except Exception:  # noqa: BLE001
        return []


def state_fields(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """current_state → {字段: {value, source, as_of, why…}}（C1 两种可能的形状都认）。"""
    f = state.get("fields")
    if isinstance(f, dict):
        return {str(k): v for k, v in f.items() if isinstance(v, dict)}
    return {str(k): v for k, v in state.items() if isinstance(v, dict) and "value" in v}


_LABEL_KEYS = ("name", "title", "label", "project_name", "customer_name", "order_no", "contract_no", "invoice_no",
               "名称", "项目名称", "客户名称", "订单号", "合同号")
# 去掉了 "owner"——那是 CRM 同步来的负责人**写法**（姓名 / 对方系统里的编号），不是本系统账号号；对方给的是数字编号时会
# 被当成同号的本系统账号。
_OWNER_KEYS = ("owner_uid", "assignee_uid", "负责人")


def entity_info(entity_id: int, state: dict[str, Any], facts: list[dict[str, Any]]) -> dict[str, Any]:
    """对象的类型 / 名称 / 负责人。真的 bizview.current_state 是 {"entity": {kind, name, owner_uid…}, "fields": …}——
    原来只按平铺形状取（state["kind"] / ["name"] / ["owner_uid"]），接到真的业务全景上三样都取不到（类型空 → 确认时按
    「项目」记 → 对客户 / 订单一律「没记上」；名称成了「对象 #N」；负责人永远认不出）。平铺形状照旧认。"""
    fields = state_fields(state)
    raw_ent = state.get("entity")
    ent: dict[str, Any] = raw_ent if isinstance(raw_ent, dict) else {}
    kind = str(ent.get("kind") or state.get("kind") or state.get("entity_kind") or "")
    if not kind:
        kind = next((str(f.get("entity_kind")) for f in facts if f.get("entity_kind")), "")
    label = str(ent.get("name") or state.get("label") or state.get("name") or "")
    if not label:
        for k in _LABEL_KEYS:
            v = (fields.get(k) or {}).get("value")
            if isinstance(v, (str, int)) and str(v).strip():
                label = str(v).strip()
                break
    if not label:
        label = f"{KIND_CN.get(kind, '对象')} #{int(entity_id)}"
    label = neutral(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", label))   # 对象名可能来自外部系统 / 客户：注入特征中和
    owner: int | None = None
    for k in _OWNER_KEYS:
        v = ent.get(k) if ent.get(k) is not None else state.get(k)
        if v is None:
            v = (fields.get(k) or {}).get("value")
        try:
            if v is not None and not isinstance(v, bool) and int(v) > 0:
                owner = int(v)
                break
        except (TypeError, ValueError):
            continue
    return {"entity_id": int(entity_id), "kind": kind, "label": label[:80], "owner_uid": owner}


def field_label(name: str) -> str:
    return FIELD_CN.get(name, name)[:40]


def source_label(src: str) -> str:
    """来源显示名——与业务全景同一张表（`bizview_policy.source_label`）。

    原来这里自带一张不全的表：银行流水 / 物流 / 外部 AI / 企业微信客户 / 网页客服 / 管家婆等在「信息不一致」卡和它发出的
    问询、确认文字里显示成机器名（「bank（bank）」「客户聊天（wecom_external）」），同一页上面的业务全景却是人话。"""
    fam, _, vendor = str(src or "").strip().partition(":")
    if not fam:
        return "未知来源"
    if fam == "human" or not vendor:
        return _pol.source_label(fam)
    return _pol.source_label(f"{fam}:{vendor.lower()[:30]}")


def is_external(src: str) -> bool:
    return str(src or "").split(":", 1)[0] in EXTERNAL


# ── 阈值（C2-2·只能更严）────────────────────────────────────────────────────────
async def settings(eid: Any) -> dict[str, Any]:
    out: dict[str, Any] = {**PLATFORM, "important_fields": []}
    try:
        from poc_pharma.shared import biz_store
        rows = await biz_store.store().list(CFG, eid, ref="cfg", limit=1)
    except Exception:  # noqa: BLE001 - 读不到 = 平台默认
        return out
    if rows:
        d = rows[0].get("data") or {}
        for k, dflt in PLATFORM.items():
            try:
                v = float(d.get(k, dflt))
            except (TypeError, ValueError):
                continue
            if 0 <= v <= dflt:            # 库里被人改坏成更松 → 不认（只能更严）
                out[k] = v
        out["important_fields"] = [str(x)[:40] for x in (d.get("important_fields") or [])
                                   if isinstance(x, str) and x.strip()][:MAX_IMPORTANT_FIELDS]
    return out


def check_stricter(body: dict[str, Any]) -> dict[str, Any]:
    """校验企业阈值：每一项必须 0 ≤ 值 ≤ 平台默认（只能更严）。→ 规范化后的值；不合格抛 ConflictError。"""
    out: dict[str, Any] = {}
    for k, dflt in PLATFORM.items():
        if body.get(k) is None:
            out[k] = dflt
            continue
        try:
            v = float(body[k])
        except (TypeError, ValueError):
            raise ConflictError("bad_value") from None
        if v != v or v < 0 or v > _SETTING_MAX[k]:
            raise ConflictError("bad_value")
        if v > dflt + 1e-12:
            raise ConflictError("looser")
        out[k] = v
    flds = body.get("important_fields") or []
    if not isinstance(flds, list):
        raise ConflictError("bad_value")
    clean = [re.sub(r"\s+", " ", str(x)).strip()[:40] for x in flds if str(x or "").strip()]
    clean = list(dict.fromkeys(clean))
    if len(clean) > MAX_IMPORTANT_FIELDS:
        raise ConflictError("too_many_fields")
    out["important_fields"] = clean
    return out


async def save_settings(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    if user.get("role") != "boss":
        raise ConflictError("boss_only")
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    data = check_stricter(body)
    data["updated_by"] = int(user.get("user_id") or 0)
    data["updated_at"] = _now().isoformat()
    rows = await biz_store.store().list(CFG, eid, ref="cfg", limit=1)
    if rows:
        await biz_store.store().update(CFG, eid, rows[0]["id"], {"data": data})
    else:
        await biz_store.store().insert(CFG, eid, data, status="active", ref="cfg")
    _audit("bizview_conflict_settings", eid=eid, uid=data["updated_by"])
    return await settings(eid)


async def tax_context(eid: Any) -> tuple[str, float | None]:
    """含税 / 不含税默认口径与税率：读计算沙箱的指标口径库（老板 / 经理定的「销售额 / 回款…怎么算」）。没定过 → ("", None)。"""
    try:
        from poc_pharma.shared import compute_metrics
        rows = await compute_metrics._backend.live(eid)
    except Exception:  # noqa: BLE001
        return "", None
    tax, rate = "", None
    for r in rows:
        text = " ".join(str(r.get(k) or "") for k in ("name", "definition", "formula")) + " " + \
            " ".join(str(a) for a in (r.get("aliases") or []))
        if not re.search(r"销售额|金额|成交|回款|开票|收入|amount|revenue|sales", text, re.I):
            continue
        if not tax:
            if re.search(r"不含税|未税|excl|net of tax", text, re.I):
                tax = "excl"
            elif re.search(r"含税|incl", text, re.I):
                tax = "incl"
        m = re.search(r"税率\s*[:：]?\s*(\d+(?:\.\d+)?)\s*%", text)
        if m and rate is None:
            try:
                rate = float(m.group(1)) / 100.0
            except ValueError:
                rate = None
    return tax, rate


# ── 分级（C2-2）──────────────────────────────────────────────────────────────────
def price_or_cost(field_name: Any) -> bool:
    """价格类（业务全景的字段分类）或名字带成本 / 毛利 / 出厂价等字眼的字段——价格红线只归老板，这类不一致永远只给老板 / 经理。
    分类读不出 → 当是（从严）。"""
    try:
        from poc_pharma.shared import bizview_policy as pol
        f = str(field_name or "")
        return bool(pol.staff_never(f)) or pol.field_class(f) == "price"
    except Exception:  # noqa: BLE001
        return True


def money_field(field_name: Any) -> bool:
    """这个字段本身是不是钱（金额 / 价格 / 成本类·含挂在客户上的商机金额）——与业务全景「谁能看钱」同一个判定。读不出 → 当是。"""
    try:
        from poc_pharma.shared import bizview_policy as pol
        f = str(field_name or "")
        return bool(pol.is_money_field(f)) or bool(pol.staff_never(f))
    except Exception:  # noqa: BLE001
        return True


@dataclass
class Severity:
    level: str = "normal"              # important / normal
    risk: str = "low"                  # high / low
    tags: list[str] = field(default_factory=list)
    customer_ok: bool = False          # 中风险（可以请客户确认）——只在低风险的状态 / 交期上


def _money_gap(claims: list[bc.Claim]) -> float | None:
    vals = [bc.money_of(c)[0] for c in claims]
    nums = [v for v in vals if v is not None]
    if len(nums) < 2:
        return None
    return max(nums) - min(nums)


def classify(field_name: str, kind: str, fv: bc.FieldVerdict, cfg: dict[str, Any], names: set[str] | None,
             entity_label: str = "", flow: dict[str, Any] | None = None) -> Severity:
    from poc_pharma.shared import compute_guard
    tags: list[str] = []
    texts = [entity_label, *[bc._text(c.value) for c in fv.used]]
    if compute_guard.rx_hit(texts, names):
        tags.append("regulated")
    if kind in (bc.MONEY, bc.PRICE) or price_or_cost(field_name):
        # 金额 / 价格 / 成本类：差额够大（≥ important_money_min）或比不出差额（认不出数 / 币种不一样）才算「重要」去问人；差额小的只记进周报。
        # 轮曾把价格 / 成本类不看差额一律打成重要 + 高风险——刚导入进销存的企业 200 个产品单价各差2 元，老板连续 7 天每天收 30
        # 条。「牵涉钱的不给员工看、不让员工确认」不靠这个标签：money_only（字段本身是钱就算）与 can_confirm 单独挡着，差额小、
        # 只记成「一般」的价格 / 成本不一致对员工照样不可见、不可确认（有锁）。「待确认」（系统拿不准）：金额类照原口径算重要；
        # **价格类与按文字比的成本类不单凭它**——单价差一两块时「差额正好像含税 / 不含税」很常见（200 个里九十来个），按文字比的
        # 字段更是条条待确认；这两类算得出差额、币种也一样，就只看差额。
        gap = _money_gap(fv.used)
        curs = {str(bc.money_of(c)[1].get("currency") or "") for c in fv.used} - {""}
        unsure = fv.verdict == "pending" and kind == bc.MONEY
        if gap is None or len(curs) > 1 or unsure \
                or gap >= float(cfg.get("important_money_min", PLATFORM["important_money_min"])):
            tags.append("money")
    elif kind == bc.COMMIT:
        tags.append("commitment")
    elif kind == bc.DATE and bc.is_delivery_date(field_name):
        tags.append("delivery")
    elif kind == bc.STATUS:
        flow = flow or bf.flow_map()
        keys = [str(st.get("key")) for st in bf.steps(flow)]
        hit: set[str] = set()
        for c in fv.used:
            for i, _d in bf.parse_status(bc._text(c.value), flow) or set():
                if 0 <= i < len(keys):
                    hit.add(keys[i])
        if hit & set(bf.MONEY_STEPS):
            tags.append("money")
        if hit & set(bf.CONTRACT_STEPS):
            tags.append("contract")
        if not tags or hit - set(bf.MONEY_STEPS) - set(bf.CONTRACT_STEPS):
            tags.append("delivery")
    if field_name in (cfg.get("important_fields") or []) or field_label(field_name) in (cfg.get("important_fields") or []):
        tags.append("company")
    tags = list(dict.fromkeys(tags))
    high = bool({"money", "commitment", "contract", "regulated"} & set(tags))
    level = "important" if tags else "normal"
    return Severity(level=level, risk="high" if high else "low", tags=tags,
                    customer_ok=(not high and level == "important" and kind in (bc.STATUS, bc.DATE)))


# ── 出口清洗（价格红线 + 注入）──────────────────────────────────────────────────────────
def show_value(c: bc.Claim, kind: str) -> str:
    v = c.value
    if isinstance(v, dict):
        v = v.get("value", v.get("text", ""))
    if kind in (bc.MONEY, bc.PRICE) and isinstance(v, (int, float)) and not isinstance(v, bool):
        s = f"{v:,.2f}".rstrip("0").rstrip(".")
        tax = (c.evidence or {}).get("tax")
        s += f"（{tax}）" if isinstance(tax, str) and tax else ""
    else:
        s = bc._text(v)
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", s).strip()[:200]
    return s


def neutral(text: str) -> str:
    """外来文字：注入特征中和（只在判出恶意 / 可疑时改）。"""
    try:
        from poc_pharma.shared import injection_guard
        if injection_guard.scan(text, aggressive=True).risk != "none":
            return injection_guard.neutralize(text)
    except Exception:  # noqa: BLE001 - 防线 4 非承重
        pass
    return text


def guard(texts: list[str], names: set[str] | None, context: list[str] | None = None, *, force: bool = False,
          bare: bool = True) -> list[str]:
    """价格红线：整份判一次（名单读不到 = 命中）→ 命中则每段抹价格与数字。force= 调用方已经按整个对象判出沾受管制品（单子里没
    存商品 / 分类，光看对象名与各方说法判不出）→ 不再判、直接抹。bare=False（只和 force 一起用·调用方用 numbers_plain
    判）：这张单比的肯定不是钱（交货日期 / 数量）→只抹**价格写法**（¥12、12 元…），日期 / 数量这些裸数字留着——全抹的话
    老板打开只看到占位，没法判断以哪个为准。"""
    from poc_pharma.shared import compute_guard
    if force and not bare:
        pat = compute_guard._price_pat()
        return [str(pat.sub(compute_guard.PLACEHOLDER, t)) if t else t for t in texts]
    if force:
        return [compute_guard.mask_price(t, names) if t else t for t in texts]
    out, _hit = compute_guard.guard_texts(texts, names, context=context or [])
    return out


_PLAIN_KINDS = (bc.DATE, bc.QTY)


def numbers_plain(d: dict[str, Any]) -> bool:
    """这张单比的东西**肯定不是钱**（比对类型是日期 / 数量，字段本身不是金额 / 价格 / 成本类，也没打「钱」标签）——
    对象沾受管制品时这类单子里的日期、数量不用抹（价格写法照抹）。其余一律按钱类：金额 / 价格 / 文字 / 条款 / 认不出的类型·
    字段分类读不出 → 当是钱，数字全抹。**状态**也在「其余」里：状态是自由文字，「已验收 / 还没验收」这些字照常显示（本来就不是数字），
    夹在里面的数字拿不准是不是金额（「已回款 5000」）→ 照抹。拿不准就从严。"""
    try:
        return str(d.get("kind") or "") in _PLAIN_KINDS and not money_field(d.get("field")) \
            and "money" not in (d.get("tags") or [])
    except Exception:  # noqa: BLE001
        return False


async def rx_entities(eid: Any, docs: list[dict[str, Any]]) -> set[int]:
    """这批单子的对象里，**此刻**按整个对象（它的商品 / 分类 / 归属的产品与订单·此刻的名单）判为沾受管制品的那些（对象编号）。
    单子是早先存下的各方说法：名单后来才变、或对象的商品不在单子里（订单 1001 的商品是受管制品）时，只看单子自己判不出。
    业务全景读不到 / 出错 → 这批对象全部算沾（从严）。"""
    ids = {int(d["entity_id"]) for d in ((r.get("data") or {}) for r in docs) if d.get("entity_id") is not None}
    m = bv()
    fn = getattr(m, "restricted_entities", None) if m is not None else None
    if not ids or fn is None or eid is None:
        return set()
    try:
        return {int(i) for i in await fn(int(eid), sorted(ids))}
    except Exception:  # noqa: BLE001
        return set(ids)


async def names_now() -> set[str] | None:
    try:
        from poc_pharma.shared import compute_guard
        return await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001
        return None


# ── 记录 ────────────────────────────────────────────────────────────────────────
def fingerprint(claims: list[bc.Claim]) -> str:
    items = sorted((c.source, json.dumps(c.value, ensure_ascii=False, default=str, sort_keys=True)[:400])
                   for c in claims)
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


def _claim_rec(c: bc.Claim) -> dict[str, Any]:
    return {"source": c.source, "value": c.value, "as_of": c.as_of, "ref": c.ref, "aid": c.aid,
            "tainted": bool(c.tainted or is_external(c.source)), "confidence": c.confidence,
            "evidence": {k: v for k, v in (c.evidence or {}).items()
                         if k in ("tax", "tax_rate", "currency", "unit", "step", "type", "supersedes")}}


def claims_of(doc: dict[str, Any]) -> list[bc.Claim]:
    from poc_pharma.shared import biz_store
    raw = biz_store.unseal((doc.get("data") or {}).get("claims"), default=[])
    out: list[bc.Claim] = []
    for r in raw if isinstance(raw, list) else []:
        if isinstance(r, dict) and r.get("source"):
            out.append(bc.Claim(source=str(r["source"]), value=r.get("value"), as_of=float(r.get("as_of") or 0),
                                evidence=dict(r.get("evidence") or {}), ref=str(r.get("ref") or ""),
                                aid=r.get("aid"), tainted=bool(r.get("tainted")), confidence=r.get("confidence")))
    return out


def _history(d: dict[str, Any], what: str, by: int | None = None) -> None:
    h = list(d.get("history") or [])
    h.append({"at": _now().isoformat(), "what": what[:60], **({"by": int(by)} if by else {})})
    d["history"] = h[-30:]


def _owner_moved(doc: dict[str, Any], info: dict[str, Any], d: dict[str, Any]) -> bool:
    """这张在办的单据落库时记的负责人，和对象此刻的负责人（info["owner_uid"]·scan_entity 刚按业务全景取的）是不是不一样了。
    不一样 → 把旧负责人从 d["asked_uids"] 里拿掉、记一句，返回 True（调用方把新负责人写回）。"""
    old, new = doc.get("owner_uid"), info.get("owner_uid")
    if (int(old) if old else None) == (int(new) if new else None):
        return False
    if old:
        d["asked_uids"] = [u for u in (d.get("asked_uids") or []) if not (isinstance(u, int) and u == int(old))]
    _history(d, "这位客户的负责人变了，已按现在的负责人更新")
    return True


async def _upsert(eid: int, info: dict[str, Any], fname: str, kind: str, fv: bc.FieldVerdict,
                  sev: Severity) -> tuple[str, dict[str, Any] | None]:
    """→ (结果, 单据)：new / changed / same / gone / skip。"""
    from poc_pharma.shared import biz_store
    st = biz_store.store()
    ref = f"e{int(info['entity_id'])}:{fname}"[:80]
    live = await st.list(KIND, eid, status=LIVE, ref=ref, limit=5)
    if fv.verdict not in ("conflict", "pending"):
        for doc in live:
            d = dict(doc.get("data") or {})
            _history(d, "数据已经对上了，自动消除")
            d["gone_reason"] = fv.reason or "各来源已经一致"
            await st.update(KIND, eid, doc["id"], {"status": "gone", "due_at": None, "data": d},
                            expect_status=doc.get("status"))
            doc.update(status="gone", data=d)
            return "gone", doc
        return "skip", None
    fp = fingerprint(fv.used)
    rec = {"entity_id": int(info["entity_id"]), "entity_kind": info.get("kind") or "",
           "entity_label": info.get("label") or "", "field": fname,
           "field_label": (info.get("field_labels") or {}).get(fname) or field_label(fname), "kind": kind,
           "verdict": fv.verdict, "level": sev.level, "risk": sev.risk, "tags": sev.tags,
           "customer_ok": sev.customer_ok, "reason": fv.reason[:200], "fp": fp,
           "pairs": [{"a": p.a, "b": p.b, "verdict": p.verdict, "reason": p.reason[:160]} for p in fv.pairs][:15],
           "skipped": fv.skipped, "authority": authority(eid, fname)[:6]}
    sealed = biz_store.seal([_claim_rec(c) for c in fv.used[-MAX_CLAIMS_KEPT:]])
    if live:
        doc = live[0]
        d = dict(doc.get("data") or {})
        # 对象换了负责人，单据上的负责人跟着写回（原来只在新建时写：说法没变直接返回、说法变了也是「原来有就留原来的」）；旧负
        # 责人从「问过的人」里拿掉。读的那一头另按此刻的负责关系过一道（as_of_now）——以此刻为准。
        moved = _owner_moved(doc, info, d)
        if d.get("fp") == fp:
            if moved:
                await st.update(KIND, eid, doc["id"], {"data": d, "owner_uid": info.get("owner_uid")})
                doc.update(data=d, owner_uid=info.get("owner_uid"))
            return "same", doc
        escalated = d.get("level") != "important" and sev.level == "important"
        d.update(rec)
        d["claims"] = sealed
        d["last_seen"] = _now().isoformat()
        d["card"] = None                  # 说法变了：之前提议的确认卡作废（防 落 B）
        _history(d, "各来源说法有变化，已更新")
        await st.update(KIND, eid, doc["id"], {"data": d, "owner_uid": info.get("owner_uid")})
        doc.update(data=d, owner_uid=info.get("owner_uid"))
        return ("changed_up" if escalated else "changed"), doc
    # 人已经定过的同一组说法不再翻出来
    for old in await st.list(KIND, eid, status=("resolved", "dismissed"), ref=ref, limit=5):
        if (old.get("data") or {}).get("fp") == fp:
            return "skip", None
    d = {**rec, "claims": sealed, "first_seen": _now().isoformat(), "last_seen": _now().isoformat(),
         "history": [], "card": None}
    _history(d, "发现不一致" if fv.verdict == "conflict" else "发现可能不一致（待确认）")
    did = await st.insert(KIND, eid, d, status="open", owner_uid=info.get("owner_uid"), ref=ref)
    return "new", await st.get(KIND, eid, did) or {"id": did, "enterprise_id": eid, "status": "open", "data": d,
                                                   "owner_uid": info.get("owner_uid"), "ref": ref}


# 「一条断言 = 一件发生过的事」的字段：不是各来源对同一件事的不同说法，不拿来比。payment = 订单上的回款事件（收款对账每
# 配上一笔流水记一条·来源是那份流水 bank:<哪份>）。（与 R1 合并后实跑）：R1 让回款记到真正的订单实体上之后，同一张订单
# 从两份流水各配上一笔（定金走一个账户、尾款走另一个）会被当成「金额对不上」——重要 + 高风险、去问老板；其实是两笔钱。原
# 来两份流水各记在各自的同号订单上，比不到。付没付够由收款对账自己判（部分付款 / 金额不符）。
EVENT_LOG_FIELDS: frozenset[str] = frozenset({"payment"})


def crm_echo(source: Any, field_name: Any) -> bool:
    """CRM 回写成功后 Lucia 自己照记的那一笔（来源 lucia·字段 deal:<商机那一段>:<阶段 / 金额 / 预计成交日>）——不是另一个来源
    对同一件事的说法，不拿来和 CRM 同步来的值比。（实跑）：负责人在 Lucia 里把商机金额从 1000 改成 1200，下一轮同步把
    新值带回来之前，会出「金额对不上」「阶段可能对不上」两条去问老板；之后有人在 CRM 里再改，这一笔旧的还会一直和新值
    「对不上」。判定与 bizview_store.crm_echo 同一个（全仓只有 CRM 回写以 lucia 来源写 deal:* 字段）。"""
    try:
        from poc_pharma.shared import bizview_store
        return bool(bizview_store.crm_echo(source, field_name))
    except Exception:  # noqa: BLE001
        return False


def sub_labels(facts: list[dict[str, Any]], groups: dict[str, Any]) -> dict[str, str]:
    """挂在客户上的商机字段（deal:<那一段>:<字段> / custom:deal:<那一段>:<原字段名>）给人看的叫法：「商机「华康续约」的金额」
    （bizview_policy.deal_label·与业务全景页同一个）。商机叫什么从同一位客户身上这个商机的名称那条说法里取（facts 新 → 旧·取最新的）；
    取不到 →「商机的金额」。名称来自外部系统：去控制字符、注入特征中和。"""
    from poc_pharma.shared import bizview_policy as pol
    names: dict[str, str] = {}
    for f in facts:
        sub = pol.deal_sub(f.get("field"))
        if sub and str(f.get("field") or "").endswith(":name") and not str(f.get("field") or "").startswith("custom:") \
                and sub[0] not in names:
            v = f.get("value")
            if isinstance(v, str) and v.strip() and not _rx_masked(v):   # E6：中 / 英 / 马三种占位都认
                names[sub[0]] = neutral(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", v).strip())[:20]
    out: dict[str, str] = {}
    for fname in groups:
        label = pol.deal_label(fname, names)
        if label:
            out[fname] = label
    return out


async def scan_entity(eid: int, entity_id: int) -> dict[str, Any]:
    """看一个对象：按字段分组 → 判一致 → 分级 → 记录 → 重要的转行动 / 对上了的收敛。返回统计。绝不抛给调用方以外。"""
    if not enabled(eid):
        return {"skipped": "off"}
    facts = await _facts(eid, entity_id)
    if not facts:
        return {"skipped": "no_facts"}
    state = await _state(eid, entity_id)
    info = entity_info(entity_id, state, facts)
    info["owner_uid"] = await _responsible(eid, entity_id, info.get("owner_uid"))
    groups: dict[str, list[bc.Claim]] = {}
    hints: dict[str, str] = {}
    for f in facts:
        c = bc.claim_from_fact(f)
        fname = str(f.get("field") or "").strip()[:60]
        if c is None or not fname or fname in EVENT_LOG_FIELDS or crm_echo(c.source, fname):
            continue
        groups.setdefault(fname, []).append(c)
        t = (c.evidence or {}).get("type")
        if isinstance(t, str) and t:
            hints.setdefault(fname, t)
    cfg = await settings(eid)
    tax, rate = await tax_context(eid)
    try:
        from poc_pharma.shared import bg_quota
        judge_ok = await bg_quota.background_allowed("bizview_conflicts")
    except Exception:  # noqa: BLE001
        judge_ok = True
    flow = bf.flow_map()
    names = await names_now()
    stat = {"fields": 0, "new": 0, "changed": 0, "gone": 0, "same": 0}
    labels = info["field_labels"] = sub_labels(facts, groups)
    for fname, claims in list(groups.items())[:MAX_FIELDS]:
        kind = bc.field_kind(fname, hints.get(fname, ""))
        ctx = bc.Ctx(tol={k: float(cfg[k]) for k in bc.DEFAULT_TOL}, tax_default=tax, tax_rate=rate,
                     label=f"{info['label']}的{labels.get(fname) or field_label(fname)}", flow=flow, judge_ok=judge_ok)
        fv = await bc.judge_field(kind, claims, ctx)
        sev = classify(fname, kind, fv, cfg, names, info["label"], flow)
        res, doc = await _upsert(eid, info, fname, kind, fv, sev)
        stat["fields"] += 1
        key = "changed" if res.startswith("changed") else res
        if key in stat:
            stat[key] += 1
        if doc is None:
            continue
        await _after(eid, res, doc, claims)
    try:
        from poc_pharma.shared import bizview_trust
        await bizview_trust.on_scan(eid, int(entity_id), groups)
    except Exception as exc:  # noqa: BLE001
        print(f"[信息不一致] 来源跟上没记上: {type(exc).__name__}")
    return stat


async def _after(eid: int, res: str, doc: dict[str, Any], claims: list[bc.Claim]) -> None:
    """记录之后：新的 / 升级成重要的 → 转行动（C2-3）；自动消除 → 告诉负责人不用管了；人定过的 → 看来源有没有跟上（C2-5）。"""
    try:
        from poc_pharma.shared import bizview_actions
    except Exception:  # noqa: BLE001
        return
    try:
        if res in ("new", "changed_up"):
            await bizview_actions.on_conflict(eid, doc)
        elif res == "gone":
            await bizview_actions.on_gone(eid, doc)
    except Exception as exc:  # noqa: BLE001
        print(f"[信息不一致] 转行动跳过: {type(exc).__name__}")


# ── 读（界面 / 周报）──────────────────────────────────────────────────────────────
def money_only(doc: dict[str, Any]) -> bool:
    """牵涉钱（金额 / 价格 / 开票回款）的不一致 = 经营数据：只给老板和经理看、只问老板和经理（权限口径）。
    除了分级时打的 money 标签，**字段本身是钱**（金额 / 价格 / 成本类）也算——差额小、只记成「一般」的金额不一致没有标
    签，原来对负责人员工照样可见可确认。"""
    d = doc.get("data") or {}
    return "money" in (d.get("tags") or []) or str(d.get("kind") or "") in (bc.MONEY, bc.PRICE) \
        or money_field(d.get("field"))


def can_see(user: dict[str, Any], doc: dict[str, Any]) -> bool:
    """老板 / 经理看全部；其他人只看派给自己的（负责人 / 被问到的）、且不牵涉钱的。"""
    if user.get("role") in ("boss", "manager"):
        return True
    if money_only(doc):
        return False
    uid = int(user.get("user_id") or -1)
    d = doc.get("data") or {}
    if doc.get("owner_live"):     # 负责人已经按此刻的换过（as_of_now）：只认此刻的负责人——「当初问过他」不再算数
        return int(doc.get("owner_uid") or -2) == uid
    return int(doc.get("owner_uid") or -2) == uid or uid in [int(x) for x in (d.get("asked_uids") or [])
                                                            if isinstance(x, int)]


async def live_owner(eid: Any, doc: dict[str, Any]) -> int | None:
    """这张单据的对象**此刻**归谁负责（业务全景说了算·与新建单据时同一个取法：指定的优先·否则 CRM 负责人对到的唯一账号·
    认不出 / 出错 = None）。业务全景没有这个能力（旧版 / 替身）、单据没记对象 → 单据上落库时记的那个。"""
    d = doc.get("data") or {}
    cur = doc.get("owner_uid")
    fallback = int(cur) if cur else None
    if d.get("entity_id") is None or eid is None:
        return fallback
    return await _responsible(int(eid), int(d["entity_id"]), fallback)


async def as_of_now(user: dict[str, Any], docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """员工看 / 办单据之前：每张单的负责人换成对象**此刻**的负责人。原来 can_see / can_confirm 只认单据落库那一刻记的负责人——
    客户换了负责人，旧负责人对已有的单据照样看得到各方说法、还能确认（此时业务全景里他已经看不到这位客户），新负责人反
    而看不到。返回的是副本（带 owner_live 标记·不落库）。老板 / 经理本来就看全部 → 原样；牵涉钱的单据员工本来就看不到
    （只读那一类由业务全景按此刻判）→ 不查；业务全景没有 responsible_uid（旧版 / 替身）→ 原样（照旧按单据上记的）。"""
    if user.get("role") in ("boss", "manager") or not docs:
        return docs
    m = bv()
    if m is None or getattr(m, "responsible_uid", None) is None:
        return docs
    eid = user.get("enterprise_id")
    seen: dict[int, int | None] = {}
    out: list[dict[str, Any]] = []
    for doc in docs:
        ent = (doc.get("data") or {}).get("entity_id")
        if ent is None or eid is None or money_only(doc):
            out.append(doc)
            continue
        if int(ent) not in seen:
            seen[int(ent)] = await _responsible(int(eid), int(ent), None)
        out.append({**doc, "owner_uid": seen[int(ent)], "owner_live": True})
    return out


def staff_money_readable(doc: dict[str, Any]) -> bool:
    """这条牵涉钱的不一致，原则上能不能给这位客户的负责人**看**（D2-1）：只限白名单金额（订单额 / 应收 / 回款 / 商机金额…）；
    受管制品相关的、价格类 / 成本类字段的、认不出是哪个对象的一律不行（是不是他负责的客户另由业务全景判）。"""
    d = doc.get("data") or {}
    if not money_only(doc) or "regulated" in (d.get("tags") or []) or d.get("entity_id") is None:
        return False
    try:
        from poc_pharma.shared import bizview_policy as pol
        return bool(pol.staff_money_ok(str(d.get("field") or "")))
    except Exception:  # noqa: BLE001
        return False


async def money_readable_ids(user: dict[str, Any], docs: list[dict[str, Any]]) -> set[int]:
    """这批单据里，这个人能**只读**地看的那些牵涉钱的（单据编号）：他是这位客户的负责人 + 企业开关开着（业务全景说了算）。
    业务全景没有 / 出错 → 空集（= 与原来一样：牵涉钱的员工一条都看不到）。"""
    cand = [d for d in docs if not can_see(user, d) and staff_money_readable(d)]
    m = bv()
    if not cand or m is None or not hasattr(m, "money_filter"):
        return set()
    try:
        ok = await m.money_filter(int(user.get("enterprise_id") or 0), user,
                                  [int((d.get("data") or {})["entity_id"]) for d in cand])
    except Exception:  # noqa: BLE001
        return set()
    return {int(d["id"]) for d in cand if int((d.get("data") or {})["entity_id"]) in ok}


def can_confirm(user: dict[str, Any], doc: dict[str, Any]) -> bool:
    """高风险（钱 / 价格 / 合同 / 承诺 / 受管制品）只有老板或经理能确认；其它负责人也能确认。"""
    if user.get("role") in ("boss", "manager"):
        return True
    if (doc.get("data") or {}).get("risk") == "high" or money_only(doc):
        return False
    return int(doc.get("owner_uid") or -2) == int(user.get("user_id") or -1)


def view(doc: dict[str, Any], names: set[str] | None, user: dict[str, Any] | None = None,
         rx_ents: set[int] | None = None) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    d = doc.get("data") or {}
    force = d.get("entity_id") is not None and int(d["entity_id"]) in (rx_ents or ())     # 见 rx_entities
    kind = str(d.get("kind") or bc.TEXT)
    claims = claims_of(doc)
    shown = [show_value(c, kind) for c in claims]
    shown = [neutral(s) if c.tainted or is_external(c.source) else s for s, c in zip(shown, claims)]
    label = str(d.get("entity_label") or "")
    pairs = list(d.get("pairs") or [])
    masked = guard([label, *shown, *[str(p.get("reason") or "") for p in pairs], str(d.get("reason") or "")], names)
    bare = not numbers_plain(d)     # 钱类（或拿不准）→ 数字全抹；肯定不是钱的（交货日期 / 数量 / 状态）→ 只抹价格写法
    if force:      # 对象名不抹（它是哪张单 / 哪个品·不是价格），其余各方说法与原因里的价格和数字一律抹
        masked = [label, *guard(masked[1:], names, force=True, bare=bare)]
    pair_reasons = masked[1 + len(shown):1 + len(shown) + len(pairs)]
    out_claims = [{"source": c.source, "source_label": source_label(c.source), "value": masked[i + 1],
                   "day": bc.fmt_day(c.as_of), "as_of": c.as_of, "external": bool(c.tainted or is_external(c.source)),
                   "ref": c.ref[:60]} for i, c in enumerate(claims)]
    out: dict[str, Any] = {
        "id": doc["id"], "status": doc.get("status"), "status_label": STATUS_CN.get(str(doc.get("status")), ""),
        "entity_id": d.get("entity_id"), "entity_kind": d.get("entity_kind") or "", "entity_label": masked[0],
        "field": d.get("field"), "field_label": d.get("field_label") or "", "kind": kind,
        "verdict": d.get("verdict"), "level": d.get("level"), "risk": d.get("risk"), "tags": d.get("tags") or [],
        "reason": masked[-1], "claims": out_claims,
        "pairs": [{"a": source_label(p.get("a", "")), "b": source_label(p.get("b", "")), "verdict": p.get("verdict"),
                   "reason": pair_reasons[i]} for i, p in enumerate(pairs)],
        "authority": [source_label(s) for s in (d.get("authority") or [])],
        "owner_uid": doc.get("owner_uid"), "created_at": biz_store.iso(doc.get("created_at")),
        "asked_at": d.get("asked_at") or "", "todo_id": d.get("todo_id"),
        "resolution": _resolution_view(d.get("resolution"), names, force, bare),
        "history": [{"at": h.get("at"), "what": h.get("what")} for h in (d.get("history") or [])][-10:],
    }
    if user is not None:
        # D2-1：负责人只读地看到的牵涉钱的不一致——不能提议 / 确认 / 结案（那几个动作仍走 can_see·对他是「没有这条」）
        out["read_only"] = not can_see(user, doc)
        out["can_confirm"] = can_confirm(user, doc)
        card = d.get("card") or None
        mine = isinstance(card, dict) and (int(card.get("by_uid") or -1) == int(user.get("user_id") or -2)
                                           or can_confirm(user, doc))
        out["card"] = _card_view(card, names, force, bare) if mine else None
        if d.get("customer_draft") and can_see(user, doc):
            out["customer_draft"] = guard([str(d["customer_draft"])], names, force=force, bare=bare)[0]
    return out


def _resolution_view(r: Any, names: set[str] | None, force: bool = False, bare: bool = True) -> dict[str, Any] | None:
    if not isinstance(r, dict):
        return None
    txt = guard([str(r.get("value_shown") or ""), str(r.get("note") or "")], names, force=force, bare=bare)
    return {"by_uid": r.get("by_uid"), "at": r.get("at"), "choice": r.get("choice"),
            "source_label": source_label(str(r.get("source") or "")) if r.get("source") else "",
            "value": txt[0], "note": txt[1]}


def _card_view(card: Any, names: set[str] | None, force: bool = False, bare: bool = True) -> dict[str, Any] | None:
    if not isinstance(card, dict):
        return None
    lines = guard([str(x) for x in (card.get("lines") or [])], names, force=force, bare=bare)
    return {"id": card.get("id"), "title": card.get("title") or "", "lines": lines,
            "needs": card.get("needs") or "", "expires": card.get("expires")}


async def list_for(user: dict[str, Any], *, box: str = "open", limit: int = 200) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    status = LIVE if box == "open" else (DONE if box == "done" else None)
    rows = await as_of_now(user, await biz_store.store().list(KIND, eid, status=status, limit=max(1, min(limit, 500))))
    names = await names_now()
    ro = await money_readable_ids(user, rows)          # D2-1：自己负责客户的、牵涉钱的（只读）
    rows = [r for r in rows if can_see(user, r) or int(r["id"]) in ro]
    rows.sort(key=lambda r: ((r.get("data") or {}).get("level") != "important", -int(r["id"])))
    rx = await rx_entities(eid, rows)
    return [view(r, names, user, rx) for r in rows]


async def get_for(user: dict[str, Any], cid: int) -> dict[str, Any]:
    doc = (await as_of_now(user, [await _doc(user.get("enterprise_id"), cid)]))[0]
    if not can_see(user, doc) and int(doc["id"]) not in await money_readable_ids(user, [doc]):
        raise ConflictError("not_found")
    return view(doc, await names_now(), user, await rx_entities(user.get("enterprise_id"), [doc]))


async def _doc(eid: Any, cid: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc: dict[str, Any] | None = await biz_store.store().get(KIND, eid, int(cid))
    if not doc:
        raise ConflictError("not_found")
    return doc


async def digest(eid: Any, *, days: int = 7) -> dict[str, Any]:
    """周报汇总：这段时间发现了多少、重要的处理了多少；一般的（只记录不打扰人）逐条列出。只给老板 / 经理。"""
    from poc_pharma.shared import biz_store
    days = max(1, min(int(days), 90))
    since = _now() - timedelta(days=days)
    rows = await biz_store.store().list(KIND, eid, limit=2000)
    names = await names_now()
    imp = {"total": 0, "open": 0, "done": 0}
    normal: list[dict[str, Any]] = []
    by_field: dict[str, int] = {}
    pending = 0
    normal_n = 0
    for r in rows:
        ca = r.get("created_at")
        if isinstance(ca, datetime) and (ca if ca.tzinfo else ca.replace(tzinfo=UTC)) < since \
                and r.get("status") not in LIVE:
            continue
        d = r.get("data") or {}
        fl = str(d.get("field_label") or d.get("field") or "")
        by_field[fl] = by_field.get(fl, 0) + 1
        if d.get("verdict") == "pending":
            pending += 1
        if d.get("level") == "important":
            imp["total"] += 1
            imp["open" if r.get("status") in LIVE else "done"] += 1
        else:
            normal_n += 1
        if d.get("level") != "important" and len(normal) < 50:
            v = view(r, names)
            normal.append({"id": v["id"], "entity_label": v["entity_label"], "field_label": v["field_label"],
                           "sources": [c["source_label"] for c in v["claims"]], "status_label": v["status_label"],
                           "verdict": v["verdict"], "created_at": v["created_at"]})
    chases = 0
    try:
        chases = await bf.chases_since(eid, since)
    except Exception:  # noqa: BLE001
        chases = 0
    return {"days": days, "important": imp, "normal_count": normal_n, "normal": normal, "pending": pending,
            "by_field": by_field, "flow_chases": chases}


# ── 要看的对象（C1 写入后调 note_change；或从 bizview.changed_entities 拉）────────────────────
DEBOUNCE_SEC = 60
RECHECK_HOURS = 12


async def note_change(eid: Any, entity_id: Any, field_name: str | None = None) -> None:
    """C1 在 record_assertion 之后调（fire-and-forget）：这个对象有新说法了，一分钟后看一眼。绝不抛。"""
    try:
        if not enabled(eid):
            return
        from poc_pharma.shared import biz_store
        st = biz_store.store()
        ref = f"e{int(entity_id)}"
        due = _now() + timedelta(seconds=DEBOUNCE_SEC)
        rows = await st.list(WATCH, eid, ref=ref, limit=1)
        if rows:
            cur = rows[0].get("due_at")
            if cur is None or (isinstance(cur, datetime) and cur > due):
                await st.update(WATCH, eid, rows[0]["id"], {"due_at": due})
        else:
            await st.insert(WATCH, eid, {"entity_id": int(entity_id)}, status="active", ref=ref, due_at=due)
    except Exception:  # noqa: BLE001
        pass


def _pin(eid: int) -> None:
    """后台看对象时的计费与开关视角：不是任何人发起的、按这家企业记（后台口径）、企业级开关按这家企业判。"""
    from poc_pharma.shared import operator_context, runtime_flags, usage_tracker
    from poc_pharma.shared.kb_tool import current_chat_id
    operator_context.current_operator.set("")
    with contextlib.suppress(Exception):
        operator_context.current_web_uid.set("")
    current_chat_id.set(f"dash:{int(eid)}:sys")
    runtime_flags.set_request_eid(int(eid))
    usage_tracker.mark_background()


async def in_enterprise(eid: int, fn: Any, *args: Any) -> Any:
    """在钉好这家企业视角的新上下文里跑 fn(*args)（不继承调用方的发起人 / 会话）。"""
    ctx = contextvars.copy_context()
    try:
        ctx.run(_pin, int(eid))
    except Exception:  # noqa: BLE001
        pass
    return await asyncio.get_running_loop().create_task(fn(*args), context=ctx)


async def _watch_one(doc: dict[str, Any]) -> None:
    from poc_pharma.shared import biz_store
    eid = doc.get("enterprise_id")
    ent = int((doc.get("data") or {}).get("entity_id") or 0)
    nxt: datetime | None = _now() + timedelta(hours=RECHECK_HOURS)
    if eid is None or not ent or not enabled(eid):
        await biz_store.store().update(WATCH, eid, doc["id"], {"due_at": None})
        return
    await in_enterprise(int(eid), scan_entity, int(eid), ent)
    try:   # C2-4 流程预期：到期没出现凭证就追；走到最后一步 / 没有状态 → False（不再定时看，有新说法再看）
        keep = await in_enterprise(int(eid), bf.check_and_chase, int(eid), ent)
        if keep is False:
            nxt = None
    except Exception:  # noqa: BLE001
        pass
    await biz_store.store().update(WATCH, eid, doc["id"], {"due_at": nxt})


async def run_due(limit: int = 100) -> int:
    from poc_pharma.shared import biz_store
    n = 0
    for doc in await biz_store.store().due(WATCH, _now(), status=("active",), limit=limit):
        try:
            await _watch_one(doc)
            n += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[信息不一致] 对象 {doc.get('id')} 这轮跳过: {type(exc).__name__}")
    return n


_CURSOR: dict[str, float] = {"since": 0.0}


async def pull_changed() -> int:
    """C1 提供了 changed_entities(since, limit) 就拉一遍新变化的对象（没有这个接口 = 只靠 note_change）。"""
    m = bv()
    fn = getattr(m, "changed_entities", None) if m is not None else None
    if fn is None:
        return 0
    since = _CURSOR["since"] or (_now() - timedelta(hours=1)).timestamp()
    try:
        rows = await fn(since, 500)
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    top = since
    for r in rows or []:
        if isinstance(r, dict):
            eid, ent, ts = r.get("eid", r.get("enterprise_id")), r.get("entity_id"), r.get("at")
        elif isinstance(r, (list, tuple)) and len(r) >= 2:
            eid, ent, ts = r[0], r[1], (r[2] if len(r) > 2 else None)
        else:
            continue
        if eid is None or ent is None:
            continue
        await note_change(eid, ent)
        n += 1
        top = max(top, bc.to_epoch(ts) or top)
    _CURSOR["since"] = top if n else max(since, (_now() - timedelta(minutes=5)).timestamp())
    return n


async def prune_old() -> int:
    """处理完的单据保留 BIZVIEW_CONFLICT_KEEP_DAYS（默认 180）天。"""
    from poc_pharma.shared import biz_store
    keep = max(30, _int_env("BIZVIEW_CONFLICT_KEEP_DAYS", 180))
    cutoff = _now() - timedelta(days=keep)
    st = biz_store.store()
    n, after = 0, 0
    while True:
        page = await st.list_before(KIND, cutoff, after_id=after, limit=500)
        if not page:
            break
        for r in page:
            after = max(after, int(r["id"]))
            if r.get("status") in DONE and await st.delete(KIND, r["enterprise_id"], r["id"]):
                n += 1
        if len(page) < 500:
            break
    return n


async def loop() -> None:
    """main 后台：每 BIZVIEW_CONFLICT_LOOP_SEC（默认 600）秒看一遍到点的对象 + 提醒 / 周报 / 可信度建议；=0 关。"""
    every = _int_env("BIZVIEW_CONFLICT_LOOP_SEC", 600)
    if every <= 0:
        return
    last_prune = 0.0
    while True:
        await asyncio.sleep(every)
        if bv() is None:
            continue
        try:
            await pull_changed()
            await run_due()
            from poc_pharma.shared import bizview_actions
            await bizview_actions.sweep()
        except Exception as exc:  # noqa: BLE001
            print(f"[信息不一致] 一轮跳过: {type(exc).__name__}")
        now = _now().timestamp()
        if now - last_prune > 86400:
            last_prune = now
            with contextlib.suppress(Exception):
                await prune_old()


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass
