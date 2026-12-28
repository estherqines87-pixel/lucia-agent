"""飞书消息发送 - Mock 版本

飞书组件 3/18
- 文本消息
- 卡片消息（带按钮）
- 文件消息
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from poc_pharma.feishu.client import FeishuClient

# 整行的 --- / *** / ___ 横线（3+ 同字符，可夹空格）。飞书卡片把它渲染成难看的虚线。
_HR_LINE_RE = re.compile(r"(?m)^[ \t]*([-*_])[ \t]*(?:\1[ \t]*){2,}$")


def tidy_feishu_markdown(text: str) -> str:
    """把回复整理成"像真人发微信"的样子（代码兜底，补提示词管不稳的地方）。

    老板要的是正常人能看的消息，不是程序员文档。LLM 常不听"别用 Markdown 符号"，
    所以这里硬性清掉那几类符号，只留下 emoji / 普通文字 / 列表项 / 链接：
    - 整行的 `---`/`***`/`___` 横线 → 删（飞书渲染成难看的虚线）。
    - 行首 `* ` 当列表符 → 先转成 `- `，免得下面去星号时把列表也吞了。
    - 行首 `#` 标题标记、`>` 引用标记 → 删掉标记、保留文字。
    - 所有 `*` 星号（**加粗**/*斜体* 的标记）→ 删掉，文字照留（不靠加粗强调）。
    - 删完把多出来的连续空行收敛回 1 个空行。
    `- 列表项`、`[名称](URL)` 链接、emoji、中文标点都不动。
    """
    text = _HR_LINE_RE.sub("", text)                        # --- / *** / ___ 横线整行删
    text = re.sub(r"(?m)^([ \t]*)\*[ \t]+", r"\1- ", text)  # 行首 "* " 列表符 → "- "
    text = re.sub(r"(?m)^[ \t]*#{1,6}[ \t]*", "", text)     # 去行首 # 标题标记
    text = re.sub(r"(?m)^[ \t]*>[ \t]?", "", text)          # 去行首 > 引用标记
    text = text.replace("*", "")                            # 去掉所有星号(加粗/斜体标记)
    text = re.sub(r"\n{3,}", "\n\n", text)                  # 收敛多余空行
    return text.strip()


def markdown_card_content(text: str) -> str:
    """飞书互动卡片(markdown 元素)的 content 串。

    飞书纯文本消息(msg_type=text)**不渲染** Markdown——**加粗**、列表、链接会原样显示。
    富文本回复改走 interactive 卡片的 markdown 元素,让 MD 真正渲染。
    无 header、宽屏,观感接近一条干净的消息气泡而非沉重的系统通知。
    送进卡片前先经 tidy_feishu_markdown 清掉横线等渲染不好看的元素。
    """
    card = {
        "config": {"wide_screen_mode": True},
        "elements": [{"tag": "markdown", "content": tidy_feishu_markdown(text)}],
    }
    return json.dumps(card, ensure_ascii=False)


async def send_rich_card(fc: FeishuClient, chat_id: str, text: str) -> None:
    """把 markdown 渲染成富卡片发出去（和 webhook 回复同款 rich_card_content：表格/色块/脚注）。

    定时推送(晨报/晨会)统一走这里——群里看到的是干净卡片，而不是裸 # / ** / |表格| 的程序员 markdown。卡片被拒/异常 →
    回退纯文本，绝不因渲染失败漏发。
    """
    if not chat_id or not text:
        return
    from poc_pharma.feishu.card_render import rich_card_content

    async def _post(mt: str, content: str) -> dict[str, Any]:
        return await fc.call_api(
            "POST", "/im/v1/messages?receive_id_type=chat_id",
            {"receive_id": chat_id, "msg_type": mt, "content": content})

    try:
        r = await _post("interactive", rich_card_content(text))
        if r.get("code") == 0:
            return
        print(f"[card] 卡片被拒 {r.get('code')} {r.get('msg')}，回退纯文本")
    except Exception as e:  # noqa: BLE001 - 渲染/网络失败回退纯文本，不漏发
        print(f"[card] 发卡片异常(回退纯文本): {type(e).__name__}")
    try:
        await _post("text", json.dumps({"text": tidy_feishu_markdown(text)}, ensure_ascii=False))
    except Exception:
        pass


class FeishuMessages:
    """飞书消息发送"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def send_text(
        self,
        chat_id: str,
        text: str,
    ) -> dict[str, Any]:
        """发送文本消息"""
        response = await self.client.call_api(
            "POST",
            "/im/v1/messages?receive_id_type=chat_id",
            {
                "receive_id": chat_id,
                "msg_type": "text",
                "content": json.dumps({"text": text}),
            },
        )
        return {
            "message_id": f"om_sent_{datetime.now().strftime('%H%M%S')}",
            "chat_id": chat_id,
            "text": text,
            "type": "text",
            "_response": response,
        }

    async def send_card(
        self,
        chat_id: str,
        title: str,
        content: str,
        buttons: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """发送卡片消息（互动消息）"""
        elements: list[dict[str, Any]] = [
            {"tag": "div", "text": {"tag": "lark_md", "content": content}},
        ]
        card: dict[str, Any] = {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "blue",
            },
            "elements": elements,
        }
        if buttons:
            actions = [
                {"tag": "button", "text": {"tag": "plain_text", "content": btn["text"]}, "value": {"action": btn.get("action", "")}}
                for btn in buttons
            ]
            elements.append({"tag": "action", "actions": actions})

        response = await self.client.call_api(
            "POST",
            "/open-apis/im/v1/messages",
            {
                "receive_id_type": "chat_id",
                "receive_id": chat_id,
                "msg_type": "interactive",
                "content": str(card),
            },
        )
        return {
            "message_id": f"om_card_{datetime.now().strftime('%H%M%S')}",
            "chat_id": chat_id,
            "title": title,
            "type": "card",
            "_response": response,
        }

    async def send_file(
        self,
        chat_id: str,
        file_path: str,
        file_name: str,
    ) -> dict[str, Any]:
        """发送文件消息（PDF/Word/PPT）：先上传拿 file_key，再发 file 消息。"""
        file_key = await self.client.upload_file(file_path, file_name)
        response = await self.client.call_api(
            "POST",
            "/im/v1/messages?receive_id_type=chat_id",
            {
                "receive_id": chat_id,
                "msg_type": "file",
                "content": json.dumps({"file_key": file_key}),
            },
        )
        return {
            "message_id": f"om_file_{datetime.now().strftime('%H%M%S')}",
            "chat_id": chat_id,
            "file_path": file_path,
            "file_name": file_name,
            "file_key": file_key,
            "type": "file",
            "_response": response,
        }
