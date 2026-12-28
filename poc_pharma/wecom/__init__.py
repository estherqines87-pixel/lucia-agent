"""企业微信（WeCom）自建应用接入：官方回调协议 + 主动发送。

与飞书并列的第二个 IM 通道：
- crypto.py  回调验签 + AES 加解密（官方 WXBizMsgCrypt 协议）
- client.py  access_token 缓存 + 主动发消息（私信）
- service.py 消息编排：绑定拦截 → 转 Nova 分诊 → 回复（价格红线/RBAC 经 /ask 正交照旧）

未配 env（WECOM_CORP_ID 等五件）→ 整条通道禁用，零影响（向后兼容默认关）。
"""
