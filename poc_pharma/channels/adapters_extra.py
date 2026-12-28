"""新增通道的适配器（钉钉 / LINE / Zalo / Slack / Teams）——与 router.py 里四个海外通道同一套接口：configured / missing /
accounts / parse / send_text / send_file / typing / fetch_media / register / callback_url / on_inbound。

router.ADAPTERS 在模块末尾把这里的 ADAPTERS 并进去：入站之后的一切（去重 / 绑定 / 停机三闸 / 员工面转 Nova /
对外面转 Ann / 注入防护 / 价格红线出口 rx_scrub / 审批回执）走的都是原来那一条，不另写一套。
needs_callback=False：不需要本机公网回调地址（钉钉 Stream 模式），面板不再提示「还没有公网地址」。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.channels import dingtalk, line, slack, teams, zalo
from poc_pharma.channels.base import InboundMessage, MediaItem


class _DingTalkAdapter:
    key = "dingtalk"
    typing_every = 0.0          # 钉钉没有「正在输入」

    @property
    def needs_callback(self) -> bool:
        return dingtalk.transport() == "http"

    def configured(self) -> bool:
        return dingtalk.configured() and dingtalk.enabled()

    def missing(self) -> list[str]:
        return dingtalk.missing()

    def accounts(self) -> list[str]:
        rc = dingtalk.robot_code()
        return [rc] if rc else []

    def parse(self, payload: dict[str, Any]) -> list[InboundMessage]:
        return dingtalk.parse(payload)

    async def send_text(self, msg: InboundMessage, text: str) -> bool:
        return await dingtalk.send_text(msg, text)

    async def send_file(self, msg: InboundMessage, name: str, data: bytes, mime: str) -> bool:
        return False      # 机器人发文件要先走旧版媒体上传接口；员工面产出的文件改走「去网页版下载」提示

    async def typing(self, msg: InboundMessage) -> None:
        return None

    async def fetch_media(self, item: MediaItem) -> tuple[bytes, str]:
        return await dingtalk.fetch_media(item)

    async def register(self) -> tuple[bool, str]:
        return await dingtalk.register()

    def callback_url(self) -> str:
        return dingtalk.webhook_url() if dingtalk.transport() == "http" else ""

    def extra_status(self) -> dict[str, Any]:
        return {"stream": dingtalk.stream_status()}

    async def on_inbound(self, msg: InboundMessage) -> None:
        return None


class _ModAdapter:
    """LINE / Zalo / Slack / Teams：适配器方法一一转给各自模块（configured 另带企业总开关 FF_IM_MORE）。"""
    needs_callback = True

    def __init__(self, mod: Any, typing_every: float = 0.0) -> None:
        self.mod = mod
        self.key = mod.KEY
        self.typing_every = typing_every

    def configured(self) -> bool:
        return bool(self.mod.configured() and self.mod.enabled())

    def missing(self) -> list[str]:
        return list(self.mod.missing())

    def accounts(self) -> list[str]:
        return []

    def parse(self, payload: dict[str, Any]) -> list[InboundMessage]:
        return list(self.mod.parse(payload))

    async def send_text(self, msg: InboundMessage, text: str) -> bool:
        return bool(await self.mod.send_text(msg, text))

    async def send_file(self, msg: InboundMessage, name: str, data: bytes, mime: str) -> bool:
        return False      # 这几家发文件各要一套上传流程：员工面产出的文件改走「去网页版下载」提示（统一通道层已有）

    async def typing(self, msg: InboundMessage) -> None:
        fn = getattr(self.mod, "typing", None)
        if fn is not None:
            await fn(msg)

    async def fetch_media(self, item: MediaItem) -> tuple[bytes, str]:
        return await self.mod.fetch_media(item)

    async def register(self) -> tuple[bool, str]:
        return await self.mod.register()

    def callback_url(self) -> str:
        return str(self.mod.webhook_url())

    async def on_inbound(self, msg: InboundMessage) -> None:
        return None


ADAPTERS: dict[str, Any] = {
    "dingtalk": _DingTalkAdapter(),
    "line": _ModAdapter(line, typing_every=18.0),       # 1 对 1 的「正在输入」一次管 20 秒
    "zalo": _ModAdapter(zalo),
    "slack": _ModAdapter(slack),
    "teams": _ModAdapter(teams, typing_every=3.0),
}
