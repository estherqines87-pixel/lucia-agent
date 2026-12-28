"""IM 通道接口健康·计数入口（随客户镜像·通道无关）。

任何 IM 通道（飞书/企业微信/WhatsApp/Messenger/Instagram/Telegram/以后新增的）在这几处调一行：

    from poc_pharma.shared import im_health
    im_health.note("whatsapp", "send_fail")

种类固定五个：token_fail（取令牌/刷新令牌失败）、verify_fail（回调验签失败）、send_fail（主动发消息失败）、
api_error（其它接口调用报错）、ok_call（接口调用成功——算报错率的分母）。通道名只认小写标识
`^[a-z][a-z0-9_]{1,23}$`，不合规的不计。只计数（Redis 小时桶 `im:cnt:{小时}` field="{通道}|{种类}"），
**不存任何原文**；随第 2 层签名上报带到中央，中央按通道算报错率立运维事件。

热路径安全：丢后台计、不等 Redis、绝不抛——计数失败绝不影响消息收发本身。
"""
from __future__ import annotations

KINDS = ("token_fail", "verify_fail", "send_fail", "api_error", "ok_call")


def note(channel: str, kind: str, n: int = 1) -> None:
    """记一次（通道, 种类）。不合规的通道名/种类静默忽略。"""
    try:
        from poc_pharma.shared import error_signatures
        field = error_signatures.im_field(channel, kind)
        if field:
            error_signatures.bump_nowait("im", field, n)
    except Exception:  # noqa: BLE001
        pass


async def note_async(channel: str, kind: str, n: int = 1) -> None:
    """测试/需要确定落库时用：等到计数写完。"""
    try:
        from poc_pharma.shared import error_signatures
        field = error_signatures.im_field(channel, kind)
        if field:
            await error_signatures.bump("im", field, n)
    except Exception:  # noqa: BLE001
        pass
