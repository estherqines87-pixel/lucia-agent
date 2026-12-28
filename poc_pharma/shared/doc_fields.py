"""票据单据拆字段 + 认不准的标出来（手写单据也走这里）。

流程（本机优先·与 doc_vision 同一套规矩）：
  照片 / 扫描件 / PDF → 拆页 → ① 本机认字（kbvision 文档模型·整页文字，用来交叉核对）
  → ② 本机看图模型按类型拆字段（kbvision /v1/extract·JSON 结构约束：字段只能是 doc_types 表里那些）
  → ③ 主服务逐字段核对，给每个字段一个状态：
       ok      = 校验通过且和原文认字对得上；
       check = **标黄让人确认**：模型自己说拿不准 / 格式校验不过（信用代码校验位、日期、手机号、发票号位数…）/和原文认
                 字对不上 / 金额加不平（金额 + 税额 ≠ 价税合计、大写 ≠ 小写）/ 手写（手写一律先标黄）；missing = 图上
                 没有这一栏（必填项缺了也标出来）。
  本机识别服务不在 → 老板开了「资料云端看图」且非机密才交云端（同一份提示词·只拿文字回来再解析）；都没有 → 如实说。
  **标黄的字段必须由人逐个确认或改过之后才能入台账**（doc_records.confirm 硬校验，不靠界面）。

价格红线：单据里出现受管制品名（明细或任一字段）→ 所有金额类字段与明细的单价 / 金额一律「【依规不显示】」、
不进台账（compute_guard.restricted_names 宽名单·只读调用；名单读不到 → 金额类字段一律不显示·从严）。
识别出的文字过注入防护（调用方 doc_api.neutralize）；本模块不改任何价格判定。
"""
from __future__ import annotations

import difflib
import re
from datetime import date
from typing import Any

from poc_pharma.shared import doc_types as dt

PLACEHOLDER = "【依规不显示】"
ST_OK, ST_CHECK, ST_MISSING = "ok", "check", "missing"

# ── 1. 单字段校验 ─────────────────────────────────────────────────────────────
_USCC_CHARS = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_W = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)


def uscc_ok(code: str) -> bool:
    """统一社会信用代码（GB 32100-2015）18 位 + 校验位。"""
    s = (code or "").strip().upper()
    if len(s) != 18 or any(c not in _USCC_CHARS for c in s):
        return False
    total = sum(_USCC_CHARS.index(c) * w for c, w in zip(s[:17], _USCC_W, strict=True))
    return _USCC_CHARS[(31 - total % 31) % 31] == s[17]


def tax_id_ok(code: str) -> bool:
    s = re.sub(r"\s", "", code or "").upper()
    if len(s) == 18:
        return uscc_ok(s)
    return bool(re.fullmatch(r"[0-9A-Z]{15}|[0-9A-Z]{17}|[0-9A-Z]{20}", s))


def parse_date(s: str) -> str | None:
    """常见写法 → YYYY-MM-DD；不是合法日期 → None。"""
    t = (s or "").strip()
    m = (re.fullmatch(r"(\d{4})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})\s*日?", t)
         or re.fullmatch(r"(\d{4})(\d{2})(\d{2})", t))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def parse_amount(s: str) -> float | None:
    t = re.sub(r"[\s,，]", "", s or "")
    t = re.sub(r"^(?:[¥￥$€£]|RM|S\$|A\$|人民币|CNY|MYR|USD)", "", t, flags=re.I)
    t = re.sub(r"(?:元整?|圆整?)$", "", t)
    neg = t.startswith("-") or (t.startswith("(") and t.endswith(")"))
    t = t.strip("-()（）")
    if not re.fullmatch(r"\d+(?:\.\d{1,4})?", t):
        return None
    v = float(t)
    return -v if neg else v


_CN_DIGIT = {"零": 0, "壹": 1, "贰": 2, "叁": 3, "肆": 4, "伍": 5, "陆": 6, "柒": 7, "捌": 8, "玖": 9,
             "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"拾": 10, "十": 10, "佰": 100, "百": 100, "仟": 1000, "千": 1000}
_CN_BIG = {"万": 10_000, "亿": 100_000_000}


def cn_upper_amount(s: str) -> float | None:
    """中文大写金额（壹万贰仟叁佰肆拾伍元陆角柒分 / 圆整）→ 数值；认不出 → None。"""
    t = re.sub(r"[\s⊗ⓧ（）()人民币]", "", s or "").replace("圆", "元").replace("整", "").replace("正", "")
    if not t or any(c not in _CN_DIGIT and c not in _CN_UNIT and c not in _CN_BIG and c not in "元角分" for c in t):
        return None
    if "元" in t:
        yuan, frac = t.split("元", 1)
    else:
        yuan, frac = t, ""
    total = section = num = 0
    for c in yuan:
        if c in _CN_DIGIT:
            num = _CN_DIGIT[c]
        elif c in _CN_UNIT:
            section += (num or 1) * _CN_UNIT[c]
            num = 0
        elif c in _CN_BIG:
            section += num
            total += section * _CN_BIG[c]
            section = num = 0
    total += section + num
    jiao = fen = 0
    m = re.search(r"([零壹贰叁肆伍陆柒捌玖一二三四五六七八九])角", frac)
    if m:
        jiao = _CN_DIGIT[m.group(1)]
    m = re.search(r"([零壹贰叁肆伍陆柒捌玖一二三四五六七八九])分", frac)
    if m:
        fen = _CN_DIGIT[m.group(1)]
    return round(total + jiao / 10 + fen / 100, 2)


def phone_ok(s: str) -> bool:
    d = re.sub(r"[\s\-()（）]", "", s or "")
    if re.fullmatch(r"(?:\+?86)?1[3-9]\d{9}", d):
        return True
    if re.fullmatch(r"(?:\+?60|0)1\d{8,9}", d):           # 马来西亚手机
        return True
    if re.fullmatch(r"0\d{2,3}\d{7,8}(?:转\d{1,6})?", d):   # 带区号座机
        return True
    return bool(re.fullmatch(r"\+\d{7,15}", d))


def check_value(kind: str, value: str) -> tuple[bool, str]:
    """→ (校验过没过, 没过的原因·人话)。普通文字恒过。"""
    v = (value or "").strip()
    if kind == "uscc":
        return (True, "") if uscc_ok(v) else (False, "统一社会信用代码校验位对不上（可能有字认错）")
    if kind == "tax_id":
        return (True, "") if tax_id_ok(v) else (False, "纳税人识别号位数或校验位不对")
    if kind == "invoice_no":
        d = re.sub(r"\s", "", v)
        return (True, "") if re.fullmatch(r"\d{8}|\d{20}", d) else (False, "发票号码应为 8 位或 20 位数字")
    if kind == "invoice_code":
        d = re.sub(r"\s", "", v)
        return (True, "") if re.fullmatch(r"\d{10}|\d{12}", d) else (False, "发票代码应为 10 位或 12 位数字")
    if kind == "date":
        return (True, "") if parse_date(v) else (False, "不是一个有效的日期")
    if kind in ("amount", "number"):
        ok = parse_amount(v) is not None if kind == "amount" else bool(re.fullmatch(r"-?[\d,]+(?:\.\d+)?", v.replace(" ", "")))
        return (True, "") if ok else (False, "不是一个有效的数字")
    if kind == "cn_upper":
        return (True, "") if cn_upper_amount(v) is not None else (False, "大写金额认不出来")
    if kind == "phone":
        return (True, "") if phone_ok(v) else (False, "电话号码格式不对（位数或开头不像）")
    if kind == "email":
        return (True, "") if re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", v) else (False, "邮箱格式不对")
    if kind == "tracking_no":
        return (True, "") if re.fullmatch(r"[A-Za-z0-9]{8,30}", re.sub(r"\s", "", v)) else (False, "运单号格式不对")
    if kind == "url":
        return (True, "") if re.fullmatch(r"(?:https?://)?[\w.-]+\.[A-Za-z]{2,}\S*", v) else (False, "网址格式不对")
    return True, ""


# ── 2. 和原文认字交叉核对 ──────────────────────────────────────────────────────
def _norm(s: str) -> str:
    return re.sub(r"[\s,，.。:：;；·\-—_/\\|()（）【】\[\]'\"“”‘’¥￥$]", "", s or "").upper()


def in_ocr(value: str, ocr_norm: str, kind: str) -> bool:
    """字段值在原文认字里找得到吗（去空白标点后比；长文字按相似度 ≥0.85）。原文为空 → 当找得到（没法核对不罚）。"""
    if not ocr_norm:
        return True
    v = _norm(value)
    if not v:
        return True
    if kind in ("amount", "number"):
        a = parse_amount(value)
        if a is None:
            return v in ocr_norm
        cands = {f"{a:.2f}".replace(".", ""), f"{a:g}".replace(".", ""), re.sub(r"\D", "", value)}
        digits = re.sub(r"\D", "", ocr_norm)
        return any(c and c in digits for c in cands)
    if v in ocr_norm:
        return True
    if len(v) < 6:
        return False
    sm = difflib.SequenceMatcher(None, v, ocr_norm, autojunk=False)
    matched = sum(b.size for b in sm.get_matching_blocks())
    return matched / len(v) >= 0.85


# ── 3. 整份单据的状态 ──────────────────────────────────────────────────────────
def _consistency(doc_type: str, vals: dict[str, str | None]) -> dict[str, str]:
    """跨字段核对 → {字段: 原因}。"""
    bad: dict[str, str] = {}
    if doc_type == "invoice":
        a, t, tot = (parse_amount(vals.get(k) or "") for k in ("amount", "tax", "total"))
        if a is not None and t is not None and tot is not None and abs(a + t - tot) > 0.011:
            for k in ("amount", "tax", "total"):
                bad[k] = "金额 + 税额 和价税合计对不上"
        up = cn_upper_amount(vals.get("total_upper") or "") if vals.get("total_upper") else None
        if up is not None and tot is not None and abs(up - tot) > 0.011:
            bad["total"] = bad["total_upper"] = "价税合计的大写和小写对不上"
    if doc_type == "statement":
        o, dbt, cr, cl = (parse_amount(vals.get(k) or "") for k in ("opening", "debit", "credit", "closing"))
        if None not in (o, dbt, cr, cl) and abs(o + dbt - cr - cl) > 0.011:  # type: ignore[operator]
            for k in ("opening", "debit", "credit", "closing"):
                bad[k] = "期初 + 增加 − 减少 和期末余额对不上"
    return bad


def assess(doc_type: str, raw: dict[str, Any], ocr_text: str = "", *, handwriting: bool = False) -> dict[str, Any]:
    """识别结果（{fields, unsure, items, handwritten}）+ 原文认字 → 带状态的字段清单。纯函数。"""
    t = dt.DOC_TYPES[doc_type]
    vals: dict[str, str | None] = {k: (raw.get("fields") or {}).get(k) for k in dt.field_keys(doc_type)}
    unsure = set(raw.get("unsure") or [])
    hand = bool(handwriting or raw.get("handwritten"))
    ocr_norm = _norm(ocr_text)
    cross = _consistency(doc_type, vals)
    fields: list[dict[str, Any]] = []
    for key, label, kind, required in t["fields"]:
        v = vals.get(key)
        f: dict[str, Any] = {"key": key, "label": label, "kind": kind, "required": required, "value": v or "",
                             "status": ST_OK, "why": ""}
        if not v:
            f["status"] = ST_MISSING
            f["why"] = "必填项图上没找到，请补上" if required else ""
        else:
            ok, why = check_value(kind, v)
            reasons: list[str] = []
            if not ok:
                reasons.append(why)
            if key in cross:
                reasons.append(cross[key])
            if key in unsure:
                reasons.append("识别时就没把握")
            if not in_ocr(v, ocr_norm, kind):
                reasons.append("和原图上认出的字对不上")
            strong = ok and kind in ("uscc",) and uscc_ok(v)
            if hand and not strong:
                reasons.append("手写内容，请核对")
            if reasons:
                f["status"], f["why"] = ST_CHECK, "；".join(dict.fromkeys(reasons))
        fields.append(f)
    items: list[dict[str, Any]] = []
    for row in raw.get("items") or []:
        cells = []
        for key, label, kind in t.get("items") or []:
            v = (row or {}).get(key) or ""
            st, why = ST_OK, ""
            if v:
                ok, w = check_value(kind, v)
                if not ok:
                    st, why = ST_CHECK, w
                elif hand:
                    st, why = ST_CHECK, "手写内容，请核对"
            cells.append({"key": key, "label": label, "kind": kind, "value": v, "status": st, "why": why})
        if any(c["value"] for c in cells):
            items.append({"cells": cells})
    n_check = sum(f["status"] == ST_CHECK for f in fields) + sum(c["status"] == ST_CHECK for r in items for c in r["cells"])
    n_missing_req = sum(f["status"] == ST_MISSING and f["required"] for f in fields)
    return {"doc_type": doc_type, "label": t["label"], "fields": fields, "items": items, "handwritten": hand,
            "check": n_check, "missing_required": n_missing_req}


# ── 4. 价格红线 ────────────────────────────────────────────────────────────────────
async def restricted_names() -> set[str] | None:
    try:
        from poc_pharma.shared import compute_guard
        return await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001
        return None


def _price_pat() -> Any:
    from poc_pharma.shared.rx_scrub import _PRICE_PAT  # 价格写法唯一来源（只读用·不改）
    return _PRICE_PAT


def guard(result: dict[str, Any], names: set[str] | None, *, ocr_text: str = "",
          extra: tuple[str, ...] | list[str] = ()) -> int:
    """原地：单据里出现受管制品名（任一字段或明细·**整页认字**·来源文件名）→ 金额类字段与明细的单价 / 金额 / 税额改成
    PLACEHOLDER（状态 ok·不再要人确认），文字栏里的价格写法也抹掉。名单读不到（None）→ 金额类一律隐藏。
    命中过一次就记 `rx_hit`（不存原文）——确认时再跑一遍（doc_records.confirm），人改过 / 补的明细金额同样隐藏。
    返回这次新隐藏了几处。

    原来只看拆出的字段——品名在单据上但模型没拆进明细时（整页认字里有），金额照样进台账。"""
    texts = [str(f.get("value") or "") for f in result.get("fields") or []]
    texts += [str(c.get("value") or "") for r in result.get("items") or [] for c in r.get("cells") or []]
    texts += [str(ocr_text or ""), *(str(x or "") for x in extra)]
    hit = names is None or bool(result.get("rx_hit")) or any(n and n in t for n in names for t in texts)
    if not hit:
        return 0
    result["rx_hit"] = True
    pat = _price_pat()
    n = 0
    for f in result.get("fields") or []:
        v = str(f.get("value") or "")
        if not v or v == PLACEHOLDER:
            continue
        if f.get("kind") in dt.AMOUNT_KINDS:
            f.update(value=PLACEHOLDER, status=ST_OK, why="", masked=True)
            n += 1
        elif pat.search(v):
            f["value"] = pat.sub(PLACEHOLDER, v)
            n += 1
    for r in result.get("items") or []:
        for c in r.get("cells") or []:
            v = str(c.get("value") or "")
            if not v or v == PLACEHOLDER:
                continue
            if c.get("kind") == "amount":
                c.update(value=PLACEHOLDER, status=ST_OK, why="", masked=True)
                n += 1
            elif pat.search(v):
                c["value"] = pat.sub(PLACEHOLDER, v)
                n += 1
    result["check"] = sum(f["status"] == ST_CHECK for f in result["fields"]) + \
        sum(c["status"] == ST_CHECK for r in result["items"] for c in r["cells"])
    result["rx_masked"] = int(result.get("rx_masked") or 0) + n
    return n


# ── 5. 编排 ────────────────────────────────────────────────────────────────────
MSG_NO_ENGINE = ("这台服务器上的本机识别服务没装好或没开，「资料云端看图」也没开，这次没法拆字段。"
                 "可以请管理员检查本机识别服务，或由老板在「员工与权限 → 权限开关」里打开「资料云端看图」（机密资料不会上云）。")
MSG_BAD_FILE = "这份文件打不开（不是图片或 PDF，或者已经损坏），换一份清楚的照片或扫描件再试。"
MSG_FAILED = "这张单据没认出来，请正对着拍清楚（别反光、别拍斜）后再试。"
MSG_NO_POINTS = "本企业积分不足，暂时没法识别，请联系管理员充值后再试。"


async def retake_notes(imgs: list[Any], eid: int | None, name: str = "") -> list[str]:
    """照片模糊 / 太暗 / 反光 / 拍歪 → 一句提醒（只提醒不拦）。扫描 PDF 一般不会触发。截图 / PNG / 没有相机信息的图不判太暗与
    模糊（photo_quality.is_photo）。"""
    try:
        from poc_pharma.shared import doc_vision as dv
        from poc_pharma.shared import photo_quality as pq
        if not pq.enabled(eid):
            return []
        out = []
        for i, img in enumerate(imgs[:5], 1):
            probs = await dv.to_thread(pq.check, img, photo=pq.is_photo(name, img))
            if probs:
                out += pq.sentences(probs, None if len(imgs) == 1 else i)
        return out
    except Exception:  # noqa: BLE001
        return []


def _cloud_prompt(doc_type: str) -> str:
    return (dt.prompt_for(doc_type) + "\n只输出一个 JSON 对象，结构：{\"fields\":{…},\"unsure\":[…],\"handwritten\":true/false"
            + (",\"items\":[…]" if dt.DOC_TYPES[doc_type].get("items") else "") + "}，不要别的文字。")


async def _cloud_extract(img: Any, doc_type: str) -> dict[str, Any] | None:
    """云端看图拆字段（同一份提示词·积分走 vision_read 单一咽喉）。调用方先判过 cloud_allowed。"""
    try:
        from poc_pharma.shared import doc_vision as dv
        from poc_pharma.shared import vision_read
        from poc_pharma.shared.kbv_extra import _clean_fields, parse_json
        r = await vision_read._call([
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": dv.b64png(img)}},
            {"type": "text", "text": _cloud_prompt(doc_type)}], agent="kb_vision", client=None, max_tokens=3072,
            timeout=vision_read.VISION_TIMEOUT)
        d = parse_json(r.text) if r.ok else None
        return _clean_fields(d, doc_type) if d else None
    except Exception:  # noqa: BLE001
        return None


def merge_pages(results: list[dict[str, Any]], doc_type: str) -> dict[str, Any]:
    """多页单据：字段取第一页有值的；拿不准取并集；明细按页拼起来。"""
    out: dict[str, Any] = {"fields": {k: None for k in dt.field_keys(doc_type)}, "unsure": [], "handwritten": False}
    items: list[dict[str, Any]] = []
    for r in results:
        for k, v in (r.get("fields") or {}).items():
            if v and not out["fields"].get(k):
                out["fields"][k] = v
        out["unsure"] = sorted(set(out["unsure"]) | set(r.get("unsure") or []))
        out["handwritten"] = out["handwritten"] or bool(r.get("handwritten"))
        items += list(r.get("items") or [])
    if dt.item_keys(doc_type):
        out["items"] = items[:200]
    return out


async def extract(name: str, raw: bytes, doc_type: str, *, eid: int | None, sensitivity: str = "",
                  handwriting: bool = False, max_pages: int = 3) -> dict[str, Any]:
    """一份单据 → {ok, result(assess 结构·已过价格红线), engine, ocr_text, notes, preview(PNG 字节)} 或 {ok: False, message}。"""
    from poc_pharma.shared import doc_vision as dv
    if doc_type not in dt.DOC_TYPES:
        return {"ok": False, "message": "不认识这种单据类型"}
    imgs, total = await dv.to_thread(dv.page_images, name, raw, max_pages)
    if not imgs:
        return {"ok": False, "message": MSG_BAD_FILE}
    if not await dv.billing_ok(eid):
        return {"ok": False, "message": MSG_NO_POINTS}
    local = await dv.local_ready(eid)
    cloud = await dv.cloud_allowed(eid, "", sensitivity)
    if not local and not cloud:
        return {"ok": False, "message": MSG_NO_ENGINE}
    notes: list[str] = []
    if total > len(imgs):
        notes.append(f"文件共 {total} 页，只读了前 {len(imgs)} 页。")
    notes += await retake_notes(imgs, eid, name)
    pages: list[dict[str, Any]] = []
    ocr_parts: list[str] = []
    gate_txt = ""                 # 只走云端时退云前认出的整页字（xa：并进价格红线判定）
    engine = ""
    async with dv.Metered(eid):
        if local:
            for img in imgs:                           # 两轮：先整份认字（同一个模型连着跑），再按类型拆字段
                ocr_parts.append(await dv.local_task(img, "ocr") or "")
            for img in imgs:
                d = await dv.kbv_post("/v1/extract", {"doc_type": doc_type, "image_b64": dv.b64png(img)}, count_images=1)
                if d and d.get("ok"):
                    pages.append(d)
            engine = "local" if pages else ""
        # 退云前用整页认字结果再判机密（本机没认出字 → 本机 tesseract 先认；判不了不上云）
        go_cloud = False
        if not pages and cloud:
            go_cloud, gate_txt = await dv.cloud_gate(eid, imgs, ocr_text="\n".join(ocr_parts), sensitivity=sensitivity)
        if go_cloud:
            for img in imgs:
                d = await _cloud_extract(img, doc_type)
                if d:
                    pages.append(d)
            engine = "cloud" if pages else ""
    if not pages:
        return {"ok": False, "message": MSG_FAILED, "notes": notes}
    ocr_text = "\n".join(ocr_parts)
    res = assess(doc_type, merge_pages(pages, doc_type), ocr_text, handwriting=handwriting)
    names = await restricted_names()
    # 整页认字与文件名也算；（xa）：只走云端时退云前认出的整页字也并进来
    guard_text = ocr_text if gate_txt.strip() in ("", ocr_text.strip()) else f"{ocr_text}\n{gate_txt}"
    if guard(res, names, ocr_text=guard_text, extra=(name,)):
        notes.append("单据里有受管制品类，金额依规不显示、不进台账。")
    if not ocr_text.strip() and engine == "local":
        notes.append("这次没拿到整页认字结果，没能和原图逐字核对，请多留意标黄以外的字段。")
    preview = b""
    try:
        preview = await dv.to_thread(dv.png_bytes, imgs[0], 1200)
    except Exception:  # noqa: BLE001
        preview = b""
    return {"ok": True, "result": res, "engine": engine, "ocr_text": ocr_text, "notes": notes, "preview": preview}
