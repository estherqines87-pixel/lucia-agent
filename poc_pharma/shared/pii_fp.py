"""手机 / 邮箱 / 渠道身份的统一规范化与指纹（三路指纹合成一个）。

为什么要有这一个文件：并行时三路各写了一套——C1 业务视图 `bizview.fingerprint`（64 位·加密钥匙派生·按企业隔开）、C11 全
渠道 `omni_link.phone_fp`（32 位·实例盐）、C7 AI 买家前台 `contact_fp`（另一把派生钥匙·不分企业·键名 contact_hmac），
再加 C3 CRM 自己的规范化（`crm_model.canon_phone`：大陆号补 86）。同一个号在四处算出四个指纹 → 跨渠道认不出同一个客户；
C1 的匹配又只认 64 位 → C11 送来的 32 位指纹被整条忽略。现在全部走这里，算法与 C1 原来的完全一致（key =
field_crypto.subkey("bizview-fp")、消息 = "企业|种类|规范值"、HMAC-SHA256 全 64 位），只是规范化换成 C11 那套（国家号
表：+62 812… 与 0812… 是同一个号）。

纪律：
- **没配 CONVO_ENC_KEY（派生不出钥匙）→ 不出指纹**（返回 None），绝不退化成裸哈希或固定盐——号码空间小，裸哈希可穷举。
  客户机装机时 install.sh 一定生成这把钥匙。
- 只许标准库 + field_crypto（这里被业务视图、渠道、CRM、买家前台各处导入，不能反过来依赖它们）。
- 原始号码 / 邮箱不出本文件，调用方只拿指纹。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata
from typing import Any

KINDS = ("phone", "email", "channel")

# 国家号 → 本国号码位数范围（去掉国家号与开头 0 之后）。只列常见的，没列的国家：写了 + 就原样保留数字。
_CC: dict[str, tuple[int, int]] = {
    "86": (9, 11), "60": (8, 10), "65": (8, 8), "852": (8, 8), "853": (8, 8), "886": (8, 9), "62": (8, 12),
    "66": (8, 9), "84": (9, 10), "63": (9, 10), "81": (9, 10), "82": (8, 10), "61": (9, 9), "44": (9, 10),
    "91": (10, 10), "971": (8, 9), "1": (10, 10),
}
_CN_MOBILE = re.compile(r"^1[3-9]\d{9}$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
_EMAIL_FIND = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")
_PHONE_FIND = re.compile(r"\+?\d[\d\s().-]{5,20}\d")


def norm_phone(raw: Any) -> str:
    """电话 → 只剩本国号码数字（去国家号 / 去开头 0 / 去分隔符）。不像电话（< 7 位或 > 15 位）→ 空串。
    写了「+」或「00」开头 = 一定带国家号：按上表最长匹配去掉；没写 = 只有「明显是别国号码 + 本国位数对得上」才去：
    中国大陆手机号形状（1 开头 11 位）原样保留、国家号 1（美加）不猜。"""
    s = unicodedata.normalize("NFKC", str(raw or "")).strip()
    if not s:
        return ""
    intl = s.startswith("+") or re.sub(r"[\s().-]", "", s).startswith("00")
    d = re.sub(r"\D", "", s)
    if intl and d.startswith("00"):
        d = d[2:]
    if not intl:
        d = d.lstrip("0")
    if len(d) < 7 or len(d) > 15:
        return ""
    if intl:
        for n in (3, 2, 1):
            cc, rest = d[:n], d[n:].lstrip("0")
            lo_hi = _CC.get(cc)
            if lo_hi and lo_hi[0] <= len(rest) <= lo_hi[1]:
                return rest
        return d
    if _CN_MOBILE.match(d):
        return d
    for n in (3, 2):
        cc, rest = d[:n], d[n:].lstrip("0")
        lo_hi = _CC.get(cc)
        if cc != "1" and lo_hi and lo_hi[0] <= len(rest) <= lo_hi[1] and len(d) > lo_hi[1]:
            return rest
    return d


def norm_email(raw: Any) -> str:
    s = unicodedata.normalize("NFKC", str(raw or "")).strip().lower()
    return s if _EMAIL_RE.match(s) else ""


def split_contact(raw: Any) -> tuple[str, str]:
    """一段联系方式 → (电话, 邮箱)（各自规范化·认不出的那一项空串）。微信号之类两样都不是 → ("", "")。"""
    s = unicodedata.normalize("NFKC", str(raw or "")).strip()
    if not s:
        return "", ""
    m = _EMAIL_FIND.search(s)
    email = norm_email(m.group(0)) if m else ""
    rest = s.replace(m.group(0), " ") if m else s
    pm = _PHONE_FIND.search(rest)
    phone = norm_phone(pm.group(0)) if pm else ""
    return phone, email


def _canon(kind: str, raw: Any) -> str:
    if kind == "phone":
        return norm_phone(raw)
    if kind == "email":
        return norm_email(raw)
    if kind == "channel":
        ch, _, uid = str(raw or "").partition("|")
        return f"{ch.strip().lower()}|{uid.strip()}" if ch.strip() and uid.strip() else ""
    return ""


def _key() -> bytes | None:
    try:
        from poc_pharma.shared import field_crypto
        return field_crypto.subkey("bizview-fp") or None
    except Exception:  # noqa: BLE001 - 没配加密钥匙 / 配坏了 → 不出指纹
        return None


def fingerprint(kind: str, raw: Any, *, eid: int | None = None) -> str | None:
    """手机 / 邮箱 / 渠道身份 → HMAC 指纹（64 位十六进制·按企业隔开）。kind ∈ phone / email / channel（channel 的 raw 写「渠道|用户编号」）。
    认不出 / 没钥匙 → None（调用方据此不存、不按它认人）。"""
    if kind not in KINDS:
        return None
    canon = _canon(kind, raw)
    if not canon:
        return None
    key = _key()
    if not key:
        return None
    return hmac.new(key, f"{int(eid or 0)}|{kind}|{canon}".encode(), hashlib.sha256).hexdigest()


def contact_fps(raw: Any, *, eid: int | None = None) -> dict[str, str]:
    """一段联系方式（可能同时写了电话和邮箱）→ {"phone_fp": …, "email_fp": …}（认不出 / 没钥匙的那一项不出现）。"""
    phone, email = split_contact(raw)
    out: dict[str, str] = {}
    pf = fingerprint("phone", phone, eid=eid) if phone else None
    if pf:
        out["phone_fp"] = pf
    ef = fingerprint("email", email, eid=eid) if email else None
    if ef:
        out["email_fp"] = ef
    return out
