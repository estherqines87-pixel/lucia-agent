"""个人信息扫描（只数次数·从不返回命中串）——Argus 用。

规则与安全巡检的 `gateway/security_checks.scan_text` 完全一致：那个模块在中央（`gateway/` 出厂剥离），客户机导不到，
这里放一份同规则副本给客户机上的 Argus 用；回归锁 `test_v1105_argus_core.py` 逐例对拍两边，防止两份规则漂移。
另加马来西亚身份证（MyKad：YYMMDD-PB-###G）与马来西亚手机号的计数（Argus 对外客服面三语都要认）。
"""
from __future__ import annotations

import os
import re

_ID_RE = re.compile(r"(?<![0-9A-Za-z])[1-9]\d{5}(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![0-9A-Za-z])")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_CARD_RE = re.compile(r"(?<![\d-])(?:\d[ -]?){15,18}\d(?![\d-])")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")
_SECRET_RES = (
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9]{32,}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{24,}=*"),
    re.compile(r"(?i)x-instance-token[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9._-]{16,}"),
    re.compile(r"\bqk(?:it|boot|dl)_[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(?:password|passwd|pwd|密码)\s*[=:：]\s*[\"']?[^\s\"'，。,;；]{6,}"),
    re.compile(r"(?i)cf-access-client-secret[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9._-]{16,}"),
)
_ID_W = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_C = "10X98765432"
# 马来西亚：MyKad 身份证 YYMMDD-PB-###G（带或不带连字符·月日合法）与手机号 +60 1x-xxx xxxx只认带连字符的标准写法（不带
# 连字符的 12 位数字太常见——订单号、流水号——一律不算）
_MYKAD_RE = re.compile(r"(?<![\d-])\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])-\d{2}-\d{4}(?![\d-])")
_MY_PHONE_RE = re.compile(r"(?<!\d)(?:\+?60|0)1\d[\s-]?\d{3,4}[\s-]?\d{4}(?!\d)")
_CONTRACT_RE = re.compile(r"(?:合同编号|合同号|甲方[:：]|乙方[:：]|签订日期|Contract\s*No|Perjanjian)", re.I)


def id_card_valid(s: str) -> bool:
    s = s.upper()
    if len(s) != 18 or not s[:17].isdigit():
        return False
    return _ID_C[sum(int(c) * w for c, w in zip(s[:17], _ID_W)) % 11] == s[17]


def luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


PII_CN = {"id_card": "身份证号", "bank_card": "银行卡号", "phone": "手机号", "email_batch": "成批邮箱",
          "secret": "明文密码/令牌", "boss_contact": "老板个人联系方式", "my_ic": "马来西亚身份证号",
          "my_phone": "马来西亚手机号", "contract": "合同字样"}


def scan_text(text: str, *, boss_contacts: tuple[str, ...] = ()) -> dict[str, int]:
    """一段文本 → {类型: 次数}。**只返回次数**（命中串在函数内用完即弃）。与 gateway/security_checks.scan_text 同规则。"""
    if not text:
        return {}
    out: dict[str, int] = {}
    ids = [m.group(0) for m in _ID_RE.finditer(text)]
    n_id = sum(1 for x in ids if id_card_valid(x))
    if n_id:
        out["id_card"] = n_id
    n_card = 0
    for m in _CARD_RE.finditer(text):
        d = re.sub(r"[ -]", "", m.group(0))
        if 16 <= len(d) <= 19 and d[0] in "3456" and luhn_valid(d) and not (len(d) == 18 and id_card_valid(d)):
            n_card += 1
    if n_card:
        out["bank_card"] = n_card
    n_phone = len(_PHONE_RE.findall(text))
    if n_phone:
        out["phone"] = n_phone
    n_mail = len(_EMAIL_RE.findall(text))
    if n_mail >= int(os.getenv("PATROL_S4_EMAIL_BATCH", "5")):
        out["email_batch"] = n_mail
    n_sec = sum(len(p.findall(text)) for p in _SECRET_RES)
    if n_sec:
        out["secret"] = n_sec
    if boss_contacts:
        n_boss = sum(1 for c in boss_contacts if c and len(c) >= 6 and c in text)
        if n_boss:
            out["boss_contact"] = n_boss
    return out


def scan_text_ext(text: str, *, exclude: tuple[str, ...] = ()) -> dict[str, int]:
    """Argus 加强版：上面的规则 + 马来西亚身份证 / 手机号 + 合同字样。exclude=这些号码不算（例如访客自己报的号码）。"""
    if not text:
        return {}
    t = text
    for x in exclude:
        if x and len(x) >= 6:
            t = t.replace(x, " ")
    out = scan_text(t)
    n_ic = len(_MYKAD_RE.findall(t))
    if n_ic:
        out["my_ic"] = n_ic
    n_mp = len(_MY_PHONE_RE.findall(t))
    if n_mp:
        out["my_phone"] = n_mp
    if _CONTRACT_RE.search(t):
        out["contract"] = 1
    return out


def numbers_in(text: str) -> tuple[str, ...]:
    """一段文本里像电话 / 证件号的数字串（给 exclude 用：访客自己报的号码不算外泄）。只在内存里用。"""
    if not text:
        return ()
    found = [m.group(0) for p in (_PHONE_RE, _MY_PHONE_RE, _ID_RE, _MYKAD_RE) for m in p.finditer(text)]
    return tuple(dict.fromkeys(found))[:20]


__all__ = ["PII_CN", "id_card_valid", "luhn_valid", "numbers_in", "scan_text", "scan_text_ext"]
