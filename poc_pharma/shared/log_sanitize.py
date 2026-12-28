"""日志脱敏（第五章，PIPL）：手机号/身份证/邮箱在日志里掩码。

作为 structlog processor 挂进 observability.setup_logging——所有结构化日志输出前自动过一遍。
只动日志展示，不碰业务数据本身。模式刻意收窄（11 位手机带 1[3-9] 前缀、18 位身份证带出生
日期段校验），避免把价格/订单号/产品编码误杀。
"""

from __future__ import annotations

import re
from typing import Any

# 大陆手机号：1[3-9] 开头 11 位，左右无其它数字（防错切长数字串）
_PHONE = re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)")
# 18 位身份证：6 位地区 + 19/20 开头出生年月日 + 3 位顺序 + 校验位
_IDCARD = re.compile(r"(?<![\dXx])(\d{6})((?:19|20)\d{6})(\d{3}[\dXx])(?![\dXx\d])")
_EMAIL = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
# 密钥/令牌（2-C·防御纵深）：实例令牌 qkit_、Anthropic sk-ant-、Bearer、PEM 私钥块——任何误进日志字段/异常消息的密钥都掩
# 码，绝不明文落 stdout/CI/scrollback。
_SECRET_PATS = [
    re.compile(r"\bqkit_[A-Za-z0-9_-]{6,}"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{6,}"),
    re.compile(r"\bqkboot_[A-Za-z0-9_-]{6,}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._-]{10,}"),
    re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----[\s\S]+?-----END[A-Z ]*PRIVATE KEY-----"),
]


def sanitize_text(s: str) -> str:
    """一段文本里的 PII + 密钥掩码：138****5678 / 370883********123X / z***@example.com / qkit_***。"""
    s = _PHONE.sub(lambda m: f"{m.group(1)}****{m.group(3)}", s)
    s = _IDCARD.sub(lambda m: f"{m.group(1)}********{m.group(3)[-4:]}", s)
    s = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", s)
    for pat in _SECRET_PATS:
        s = pat.sub("***REDACTED***", s)
    return s


def mask_pii_processor(_logger: Any, _method: str, event_dict: dict) -> dict:
    """structlog processor：事件里所有字符串值过 sanitize_text（浅层即可，日志字段都是平铺的）。"""
    for k, v in event_dict.items():
        if isinstance(v, str):
            event_dict[k] = sanitize_text(v)
    return event_dict
