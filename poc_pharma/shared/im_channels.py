"""IM 通道标识的唯一一份名单。

原来「海外四通道」的名字散在十几处各写一遍（rbac 陌生人只读身份、对外会话号形状、审批回执投递、数据去向、渠道统计……）。
加钉钉 / LINE / Zalo / Slack / Teams 时，漏改任何一处都是真洞——例如陌生人只读身份的正则不认 `dingtalk:<哈希>`，陌生人
就不再按只读判。现在这些地方一律从这里取。

纯常量 + 纯函数、只许标准库（shared 下面任何模块都能导入·不会循环导入 channels 包）。
"""
from __future__ import annotations

import re

# 的海外四通道（统一通道层 channels/）。顺序 = 面板里的顺序，别改。
OVERSEAS: tuple[str, ...] = ("whatsapp", "messenger", "instagram", "telegram")
# 钉钉（国内·企业内部应用机器人）+ LINE / Zalo / Slack / Teams（海外·官方接口）
EXTRA: tuple[str, ...] = ("dingtalk", "line", "zalo", "slack", "teams")
ALL: tuple[str, ...] = OVERSEAS + EXTRA

NAMES: dict[str, str] = {
    "whatsapp": "WhatsApp", "messenger": "Facebook Messenger", "instagram": "Instagram",
    "telegram": "Telegram", "dingtalk": "钉钉", "line": "LINE", "zalo": "Zalo",
    "slack": "Slack", "teams": "Microsoft Teams",
}

_ALT = "|".join(ALL)
# 陌生人只读身份 / 对外会话号：`通道:16 位十六进制哈希`（channels/base.sender_hash）
STRANGER_RE = re.compile(rf"^({_ALT}):[0-9a-f]{{16}}$")


def head_of(session_or_chat: str) -> str:
    """会话号 / 对内会话号的通道头（`whatsapp:…` / `dingtalk-…`）→ 通道名；不是 IM 通道 → 空串。"""
    s = str(session_or_chat or "")
    for ch in ALL:
        if s.startswith(ch + ":") or s.startswith(ch + "-"):
            return ch
    return ""
