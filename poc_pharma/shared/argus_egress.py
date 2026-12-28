"""数据去向记录（Argus·B·参照 Apple App 隐私报告 / Google·Microsoft 隐私面板的格式）。

**不另建台账**——这里不建新表 / 新键，也不在任何出口加记账调用。次数与时间线一律从系统里**已有的记录**现算（只读）：
  · 用量表 `vendor_usage`（usage_tracker 落库·按天 × 用途 × 次数）：AI 处理服务 / 看图识别 / 判断引擎 / 深度研究联网；
  · 对话记录 `conversations` + `chat_messages`（conversation_store.record_turn）：会话号是飞书 / 企业微信 / 海外通道的回复条数；
  · 内容中心草稿 `content_drafts` 的发布结果（各平台 state=published·系统真的替你发出去的那几条）；
  · 邮件通道 `email_messages`（status=sent·确认后真发出去的回信）。没有现成记录的出口（Lucia 服务方的故障信息与意见反
馈、日常联网查询、短信服务商、快递查询、开票资料）只列「去向 + 保护说明」，不显示次数。

「做了什么保护」是固定说明（`PROTECTIONS`），每一条都有测试锁住代码里确实这么做（test_v1105_argus_egress.py·代码一改说明就对不上、测试失败）。
客户可见面：不出现模型名 / 厂商名 / 用量单位 / 美元，也不出现任何内容本身（只有次数与类别）。
按企业隔离：单租户 = 本机全部记录；中央多租户 = 只算这家企业的（用量行按操作人归企业，与 usage_tracker 的按企业聚合同口径）。
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timedelta
from typing import Any

MAX_DAYS = 400

# 固定保护说明：id → 人话。每条在测试里有一条锁（LOCKS 与它逐个对上）。这里每个字都原样显示给客户（「安全值守 → 数据去
# 向」+ 导出 CSV）：内部待办记号（等谁审阅 / 等谁确认）不许写进来。锁：test_d4_ui_small.py。
PROTECTIONS: dict[str, str] = {
    "rx_out": "受管制品类的价格不会出现在发出的回复里，发出前由代码拦下",
    "secret_out": "密钥、令牌这类系统凭证不会出现在发出的内容里",
    "via_gateway": "AI 调用经 Lucia 中央服务加密转发给 AI 处理服务，客户服务器不直接连接 AI 处理服务",
    "confidential_never": "标为「机密」的资料永不送去云端看图",
    "vision_default_off": "资料云端看图出厂默认关闭，老板打开才会用",
    "judge_mask": "送出前先把手机号、身份证号、银行卡号、邮箱、内部身份编号和密钥替换掉",
    "judge_clip": "只送截短后的节选，不送整段原文",
    "web_private": "问题里有电话、邮箱或证件号就不拿到网上查",
    "web_customer": "问题里有本公司客户的名字就不拿到网上查",
    "web_switch": "老板可以随时关掉联网查询",
    "external_tenant": "外部群里别家公司的人发的消息不接",
    "sender_hash": "对方的账号在本机只存成不可逆的编号",
    "publish_preview": "每条内容都要老板在内容中心预览里确认后才发",
    "image_meta": "图片发出前去掉拍摄地点、设备等隐藏信息",
    "fault_only": "只含异常类型、代码位置、版本号和次数，不含聊天、客户或价格内容",
    # 意见反馈送到服务方（shared/feedback_relay·上报体白名单四个字段）
    "feedback_only": "意见反馈只发你自己写的文字、软件版本号、类别、提交时间和一个只用来去重的随机编号，不带账号信息、聊天记录和文件",
    # 使用情况上报（shared/health_beacon·上报体白名单·只有档位 / 是否 / 固定名单·老板可关）C10-5：多了各功能按档位的使用次
    # 数（shared/feature_usage·功能名单写死·只有代号与档位）
    "health_counts": "使用情况上报只有上线检查过了哪几项、接了哪些渠道和按档位的人数、资料片数、处理次数，以及各功能按档位的使用次数（只有功能名），不含姓名、账号、聊天和客户内容；老板可以随时关掉",
    # 界面出错上报（shared/ui_error_relay·上报体白名单·每个值只能是固定名单里的词·老板可关）
    "ui_error_only": "界面出错时只发出错的页面名、组件名、错误类型、软件版本号和发生时间（都只能是固定名单里的词），不含你输入的内容、聊天内容、客户数据、账号和错误原文；同一个错误一天只发一次；老板可以随时关掉",
    # 工单（gateway/tickets·support_api）——与意见反馈同一套规矩
    "ticket_text": "工单只发你自己写的标题和内容、类别、紧急程度和一个看不出是谁的提交人编号，不带账号信息、聊天记录和文件",
    # 新增的对外出口——短信服务商 / 快递查询 / 邮件外发 / 开票资料
    "sms_template": "只按短信服务商审核过的模板发；手机号不进日志、不入库（退订名单只存不可逆的编号）；每一批都要有人在确认卡里点发送",
    "sms_rx_block": "短信里出现受管制品类且带任何数字就不发；受管制名单读不到时一律不发",
    "logistics_min": "只发快递单号和收件人手机号后四位，单号与号码不进日志；同一单号 10 分钟内不重复查",
    "email_confirm": "每封回信都要老板或经理在确认卡里看过原文、点了发送才发出，AI 不会自己发信；碰到需要审批的内容先走审批",
    # 自动回执（channels/email_receipt·出厂关·老板写死的固定文字·不经 AI）
    "email_receipt_fixed": "自动回执出厂关闭，老板打开后才发；内容只能是老板写好的固定文字（不经 AI），同一发件人 24 小时最多一封，计入对外消息的自动操作上限；出现需要审批的内容、或受管制品类带数字就不发",
    "invoice_only": "只发你填的开票抬头、税号、发票类型、收票邮箱、备注和充值订单号，不带聊天记录、客户资料或价格",
    # 催收邮件——经营提醒「应收」栏发给欠款客户的邮件（人工确认后发 + 出厂开的自动发送）
    "dunning_confirm": "人工发的每一封都要老板或经理在确认卡里看过收件人和原文、点了发送才发出；稿子里出现受管制品类且带数字就不发；内容里有需要审批的词先走审批",
    "dunning_auto": "自动发送只在你公司接入了自己的邮箱时才有，只发给你们亲手发过一次催收邮件的客户（邮箱加密保存），同一位客户 14 天内不重复、每天有上限；所催金额达到大额审批线的每一封先等老板审批；第一封发出前提前 24 小时告诉老板打算发给谁；老板可以随时关掉",
    # 在线充值下单（commerce_api → 中央·的出口原来没登记·这次下单多带了公司所在国家 / 地区代码）
    "pay_min": "在线充值下单只发你选的充值档位编号、支付方式、币种、公司所在国家 / 地区代码和一个看不出是谁的下单人编号；金额由服务方按档位表定，不带账号、聊天记录和客户资料",
    # 新增的对外出口（CRM 回写 / ERP 只读 / 开放接口回调 / 员工自己的 AI 工具 / AI 买家前台）
    "crm_confirm": "每一条写回（跟进记录、任务、商机变更）都要本人在确认卡里点过才写；改商机还要再验一次身份；受管制品类的价格不会写进去",
    "erp_readonly": "只读：只发查询请求，不往进销存 / 财务软件里写任何数据；授权令牌加密保存在本机",
    # CRM / 进销存的授权令牌并不是「从未离开本服务器」——首次授权与每次续期、断开都经中央中转，照实写
    "token_relay": "连接 CRM、进销存 / 财务软件时，首次授权和之后的令牌续期、断开都要经 Lucia 服务方中转（对方平台发给 Lucia 的应用密钥只放在服务方）；令牌只是经手：首次授权最多暂存 15 分钟、取走即删，续期与断开时令牌不落库（进销存 / 财务软件只留一个认不出原文的校验值，用来认这把令牌是不是你们企业的）",
    "token_local": "授权令牌平时只加密保存在本机，没配加密钥匙就拒绝保存",
    "hook_owner": "接口只回给拿着本企业钥匙的调用方（钥匙只有老板能建、能随时作废）；回调只发到对方给的 https 公网地址（解析后、连上后各核对一次，不发内网），每次带签名；回调里只有事件名、编号、状态和时间，不带结果正文和客户联系方式（要结果得带钥匙来查）",
    "mcp_self": "员工自己建令牌、自己接入；能查到的内容不超过这位员工自己的权限；老板可以随时关掉整个功能、员工可以随时作废令牌；出厂默认关闭",
    "mcp_provider": "经员工自己选的 AI 工具发出去的内容，由那个工具的服务商处理（不是 Lucia 的处理服务）——接入前请确认那个工具的数据条款",
    "storefront_public": "只给老板公开的商品目录、可约时间和营业信息；受管制品类永不报价，显示的价格只是零售参考；出厂默认关闭；按来源限速",
    # D5（B）生成图片改直连官方图片生成服务（generators/ai_image·shared/model_registry.image_endpoint）
    "image_no_price": "送去生成图片的文字不带产品价格：产品图只用品名、规格和卖点；海报与演示图发出前先把产品单价抹掉（路演材料里的融资额等财务数字会保留）",
    "image_key_gate": "只有配置了图片生成服务的钥匙才会用到；没配置时在本机绘制，不出本服务器",
    # 知识库段落背景（shared/kb_contextual）
    "kbctx_confidential": "标为「机密」的资料和 AI 自己沉淀的经验、研究永不送去写段落背景",
    "kbctx_switch": "老板可以随时关掉资料段落背景，关掉后已写的背景不再用于查找",
}

# 去向（顺序 = 页面顺序）。source：usage / chat / publish / None（没有单独的发送记录）。
# deidentified=这个去向的数据在送出前一定先去掉个人信息（摘要里的「先去掉个人信息的占比」按它算）。
DESTS: list[dict[str, Any]] = [
    {"key": "ai", "name": "AI 处理服务（经 Lucia 中央服务加密转发）", "source": "usage",
     "categories": ["对话文字", "文件节选"], "protections": ["rx_out", "secret_out", "via_gateway"],
     "deidentified": False},
    {"key": "ai_vision", "name": "AI 处理服务 · 看图识别", "source": "usage",
     "categories": ["图片", "文件节选"], "protections": ["confidential_never", "vision_default_off"],
     "deidentified": False},
    # 知识库段落背景——整份非机密资料交 AI 处理服务给每段写一句背景（不在「对话文字/文件节选」那一行里）
    {"key": "ai_kbctx", "name": "AI 处理服务 · 资料段落背景", "source": "usage",
     "categories": ["整份资料"], "protections": ["kbctx_confidential", "kbctx_switch", "via_gateway"],
     "deidentified": False},
    # 生成产品图 / 海报时，图片描述文字由本机直接发给图片生成服务（不经 Lucia 中央转发·默认是该服务的官方地址）。用量行与文
    # 字调用混在同一位同事名下，分不出单独的次数 → 只列去向与保护。
    {"key": "ai_image", "name": "图片生成服务（生成产品图 / 海报时·本机直接连接）", "source": None,
     "categories": ["图片描述文字", "企业名"], "protections": ["image_no_price", "image_key_gate"], "deidentified": False,
     "note": "没有单独的发送记录，只列去向与保护"},
    # 类别补「对话文字」——记忆相关的几道判断（值不值得记 / 是不是业务做法 / 与公司规矩冲不冲突）送的是对话里的一句话与记下
    # 的一句（同样先替换号码与密钥、只送截短的节选；记忆把关那两道另先过受管制品名与价格清洗）
    {"key": "judge", "name": "判断引擎", "source": "usage",
     "categories": ["对话文字", "文件节选"], "protections": ["judge_mask", "judge_clip"], "deidentified": True},
    {"key": "web", "name": "联网搜索", "source": "usage",
     "categories": ["搜索关键词"], "protections": ["web_private", "web_customer", "web_switch"],
     "deidentified": True,
     "note": "这里的次数是深度研究的联网查询；日常对话里的联网查询记在 AI 处理服务的次数里，没有单独的记录"},
    {"key": "feishu", "name": "飞书", "source": "chat",
     "categories": ["回复文字"], "protections": ["rx_out", "external_tenant"], "deidentified": False},
    {"key": "wecom", "name": "企业微信", "source": "chat",
     "categories": ["回复文字"], "protections": ["rx_out"], "deidentified": False},
    # 起不只海外四个（钉钉 / LINE / Zalo / Slack / Teams 同属这一行·会话号头统一认 im_channels）
    {"key": "channels", "name": "WhatsApp / LINE / 钉钉等即时通讯渠道", "source": "chat",
     "categories": ["回复文字"], "protections": ["rx_out", "sender_hash"], "deidentified": False},
    {"key": "email", "name": "收件人的邮箱（你确认后发出的回信；老板打开自动回执后还有固定回执）", "source": "email",
     "categories": ["回信正文", "收件人邮箱地址", "固定回执"],
     "protections": ["email_confirm", "email_receipt_fixed", "rx_out"], "deidentified": False,
     "note": "这里的次数是确认后发出的回信；自动回执没有单独的发送记录（每一封都记在 AI 工作日志里）"},
    {"key": "dunning", "name": "欠款客户的邮箱（催收邮件·经你公司自己的邮箱发出）", "source": None,
     "categories": ["催收邮件正文（客户名称、未结笔数与天数、应收合计）", "收件人邮箱地址"],
     "protections": ["dunning_confirm", "dunning_auto"], "deidentified": False,
     "note": "没有单独的发送记录，只列去向与保护；每一封发没发、发给谁（打码）在「经营提醒」的「应收」栏里能看到"},
    {"key": "sms", "name": "短信服务商（替你发出的通知 / 营销短信）", "source": None,
     "categories": ["手机号", "短信模板参数"], "protections": ["sms_template", "sms_rx_block"], "deidentified": False,
     "note": "没有单独的发送记录，只列去向与保护"},
    {"key": "logistics", "name": "快递查询服务（查快递到哪了）", "source": None,
     "categories": ["快递单号", "收件人手机号后四位"], "protections": ["logistics_min"], "deidentified": False,
     "note": "没有单独的发送记录，只列去向与保护"},
    # 新增的去向（原来没登记 = 数据去向页与合规文档跟实际不一致）
    {"key": "crm", "name": "你公司的 CRM（HubSpot / Salesforce 等·确认后写回）", "source": None,
     "categories": ["跟进记录", "任务", "商机阶段变更"], "protections": ["crm_confirm", "rx_out"], "deidentified": False,
     "note": "没有单独的发送记录，只列去向与保护；读进来的 CRM 资料不算对外发出"},
    {"key": "erp", "name": "你公司的进销存 / 财务软件（只读接口）", "source": None,
     "categories": ["查询请求"], "protections": ["erp_readonly"], "deidentified": True,
     "note": "没有单独的发送记录，只列去向与保护"},
    {"key": "open_api", "name": "你公司自己的系统（开放接口·含 Zapier / Make / n8n 等自动化平台）", "source": None,
     "categories": ["接口回包（问答、识别、翻译结果等）", "事件回调（事件名、编号、状态）"], "protections": ["hook_owner", "rx_out"],
     "deidentified": False, "note": "没有单独的发送记录，只列去向与保护"},
    {"key": "mcp", "name": "员工自己常用的 AI 工具（AI 工具接入）", "source": None,
     "categories": ["问答结果", "资料检索片段", "待办"], "protections": ["mcp_self", "mcp_provider", "rx_out"],
     "deidentified": False, "note": "没有单独的发送记录，只列去向与保护"},
    {"key": "storefront", "name": "外部买家的 AI 助手（AI 买家前台）", "source": None,
     "categories": ["公开商品目录与零售参考价", "可约时间"], "protections": ["storefront_public", "rx_out"],
     "deidentified": True, "note": "没有单独的发送记录，只列去向与保护；对方发来的询盘 / 预约不算对外发出"},
    {"key": "publish", "name": "内容发布平台", "source": "publish",
     "categories": ["发布内容"], "protections": ["publish_preview", "image_meta"], "deidentified": False},
    # 多了「你主动提交的意见反馈」——反馈是用户自己写的文字，不保证去掉了个人信息 → deidentified 改 False（这个去向没有次数，
    # 摘要里的占比不受影响）。名字里原来写「不含业务数据」——反馈原文用户写什么就发什么（可能写进客户名、手机号），这句话不
    # 成立，改成照实说「原文照原样发出」。
    {"key": "vendor", "name": "Lucia 服务方（故障信息、使用情况统计，以及你主动提交的意见反馈与工单原文——你写进去的内容会照原样发出）", "source": None,
     "categories": ["故障信息", "使用情况统计", "意见反馈", "工单"],
     "protections": ["fault_only", "ui_error_only", "health_counts", "feedback_only", "ticket_text"],
     "deidentified": False,
     "note": "没有单独的发送记录，只列去向与保护"},
    {"key": "auth_relay", "name": "Lucia 服务方 · 授权中转（连接 CRM、进销存 / 财务软件等外部平台时）", "source": None,
     "categories": ["授权令牌（经手不留存）"], "protections": ["token_relay", "token_local"], "deidentified": False,
     "note": "没有单独的发送记录，只列去向与保护"},
    {"key": "pay", "name": "Lucia 服务方 · 在线充值下单", "source": None,
     "categories": ["充值档位与支付方式", "公司所在国家 / 地区"], "protections": ["pay_min"], "deidentified": True,
     "note": "没有单独的发送记录，只列去向与保护；付款本身在支付服务方的页面上完成，卡号等支付信息不经过本系统"},
    {"key": "invoice", "name": "Lucia 服务方 · 开票资料", "source": None,
     "categories": ["开票抬头与税号", "收票邮箱"], "protections": ["invoice_only"], "deidentified": False,
     "note": "没有单独的发送记录，只列去向与保护"},
]
DEST_KEYS = tuple(d["key"] for d in DESTS)
_NEEDS_VENDOR = frozenset({"vendor", "auth_relay", "pay", "invoice"})      # 发给服务方的四个去向：社区版没有服务方，一个字都不发


def active_dests() -> list[dict[str, Any]]:
    """这一份系统真有的去向：商业版 = 整张表；社区版去掉发给服务方的那四个。"""
    from poc_pharma.shared import edition
    return [d for d in DESTS if d["key"] not in _NEEDS_VENDOR] if edition.is_community() else DESTS

# 从未离开本服务器（固定列表·每条有测试锁）
NEVER_LEFT: list[dict[str, str]] = [
    {"key": "confidential", "text": "标为「机密」的资料（AI 同事检索不到，也不送去云端看图或写段落背景）"},
    {"key": "id_card", "text": "员工身份证号（只存打码后的样子和不可逆的校验值）"},
    {"key": "password", "text": "登录密码（只存不可逆的加盐散列）"},
    {"key": "totp", "text": "二次验证密钥（加密保存在本机）"},
    # 「各平台授权令牌」原来列在这里——不属实（续期要经服务方中转·见上面 auth_relay 去向），审计后拿掉：对话里上传后留存的原
    # 件副本（shared/upload_vault）——副本本身只在本机；读文件时交给 AI 的内容照旧算在「AI 处理服务」
    {"key": "chat_uploads",
     "text": "对话里上传文件的保存副本（加密保存在本机、7 天后自动删除、只有上传者本人能用、不进备份；"
             "读取时交给 AI 处理的内容算在「AI 处理服务」里）"},
]

# 用量表的「用途」→ 去向（没列到的用途一律算 AI 处理服务；本机算力行不算离开）
_USAGE_DEST: dict[str, str] = {
    "judge": "judge",
    "kb_vision": "ai_vision", "vision": "ai_vision", "hr": "ai_vision",
    "deep_research_web": "web",
    "kb_context": "ai_kbctx",
}
# 本机自己的算力（服务器出片 / 素材识别 / 资料识别·本机识别容器）：数据没离开服务器 → 不计
LOCAL_AGENTS = frozenset({"render", "media_ai", "kb_ai"})
# 名单统一从 im_channels 取（钉钉 / LINE / Zalo / Slack / Teams 同属「渠道」去向·chat_dest 里用 head_of）


def usage_dest(agent: str) -> str | None:
    a = str(agent or "")
    if a in LOCAL_AGENTS:
        return None
    return _USAGE_DEST.get(a, "ai")


def chat_dest(chat_id: str) -> str | None:
    """会话号 → 去向；网页 / 桌面（dash:）与对外网页客服是在本系统里聊，不算离开到第三方。"""
    c = str(chat_id or "")
    if c[:3] in ("oc_", "ou_", "on_"):
        return "feishu"
    if c.startswith(("wecom-", "wecom:")):
        return "wecom"
    # 对内会话 `通道-哈希` 与对外会话 `通道:哈希`（Ann 回给客户的）都算（原来只认 `-`）
    from poc_pharma.shared.im_channels import head_of
    if head_of(c):
        return "channels"
    return None


def _clamp_days(days: Any) -> int:
    try:
        return max(1, min(MAX_DAYS, int(days)))
    except (TypeError, ValueError):
        return 30


def _day_str(v: Any) -> str:
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v or "")[:10]
    return s


async def _eid_scope(eid: Any) -> tuple[bool, int | None]:
    """(多租户?, 企业号)。多租户没企业号 → (True, None) = 什么都不算（绝不把全局记录当成某一家的）。"""
    from poc_pharma.shared import tenant
    multi = await tenant.is_multi_tenant()
    try:
        e = int(eid) if eid is not None else None
    except (TypeError, ValueError):
        e = None
    if e is None and not multi:
        e = await tenant.own_eid()
    return multi, e


async def _usage_counts(conn: Any, multi: bool, eid: int | None, days: int) -> dict[tuple[str, str], int]:
    """{(去向, 日期): 次数}——vendor_usage 按天 × 用途 × 次数（巡检测试企业的行不算）。"""
    if multi:
        if eid is None:
            return {}
        rows = await conn.fetch(
            "SELECT v.day AS day, v.agent AS agent, SUM(v.calls) AS calls FROM vendor_usage v "
            "LEFT JOIN app_users u ON u.feishu_open_id = v.operator AND v.operator <> '' "
            "WHERE v.day >= CURRENT_DATE - ($1::int - 1) AND v.operator NOT LIKE 'synthetic:%' "
            "AND COALESCE(v.enterprise_id, u.enterprise_id) = $2 GROUP BY v.day, v.agent", days, eid)
    else:
        rows = await conn.fetch(
            "SELECT v.day AS day, v.agent AS agent, SUM(v.calls) AS calls FROM vendor_usage v "
            "WHERE v.day >= CURRENT_DATE - ($1::int - 1) AND v.operator NOT LIKE 'synthetic:%' "
            "GROUP BY v.day, v.agent", days)
    out: dict[tuple[str, str], int] = {}
    for r in rows or []:
        d = usage_dest(str(r["agent"] or ""))
        if d is None:
            continue
        k = (d, _day_str(r["day"]))
        out[k] = out.get(k, 0) + int(r["calls"] or 0)
    if multi and eid is not None:
        # 中央托管企业的段落背景直连模型、用量行上没有企业号 → 上面那句按企业算恒 0。段落背景自己按企业 × 天记了送出次数；取两
        # 边里大的那个（以后用量行带上企业号也不会重复算）。
        try:
            from poc_pharma.shared import kb_contextual
            for day, n in (await kb_contextual.egress_counts(eid, days)).items():
                k = ("ai_kbctx", day)
                out[k] = max(out.get(k, 0), int(n))
        except Exception:  # noqa: BLE001 读不到 → 只按用量表
            pass
    return out


async def _chat_counts(conn: Any, multi: bool, eid: int | None, days: int) -> dict[tuple[str, str], int]:
    """{(去向, 日期): 回复条数}——对话记录里 AI 同事发回飞书 / 企业微信 / 海外通道的回复。"""
    args: list[Any] = [days]
    where = ""
    if multi:
        if eid is None:
            return {}
        where = " AND c.enterprise_id = $2"
        args.append(eid)
    rows = await conn.fetch(
        "SELECT m.created_at::date AS day, c.chat_id AS chat_id, COUNT(*) AS n FROM chat_messages m "
        "JOIN conversations c ON c.id = m.conversation_id WHERE m.role = 'assistant' "
        "AND m.created_at >= CURRENT_DATE - ($1::int - 1)" + where + " GROUP BY m.created_at::date, c.chat_id",
        *args)
    out: dict[tuple[str, str], int] = {}
    for r in rows or []:
        d = chat_dest(str(r["chat_id"] or ""))
        if d is None:
            continue
        k = (d, _day_str(r["day"]))
        out[k] = out.get(k, 0) + int(r["n"] or 0)
    return out


def _results(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        v = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


async def _publish_counts(conn: Any, multi: bool, eid: int | None,
                          days: int) -> tuple[dict[tuple[str, str], int], dict[str, int]]:
    """({("publish", 日期): 条数}, {平台: 条数})——系统替你在各平台真发出去的（手动发的不算·那不经本系统）。"""
    args: list[Any] = [days]
    where = ""
    if eid is not None:
        where = " AND eid = $2"
        args.append(eid)
    elif multi:
        return {}, {}
    rows = await conn.fetch(
        "SELECT results FROM content_drafts WHERE status IN ('published', 'partially_published') "
        "AND updated_at >= CURRENT_DATE - ($1::int - 1)" + where, *args)
    cut = (date.today() - timedelta(days=days - 1)).isoformat()
    by_day: dict[tuple[str, str], int] = {}
    by_plat: dict[str, int] = {}
    for r in rows or []:
        chans = (_results(r["results"]).get("channels") or {})
        if not isinstance(chans, dict):
            continue
        for plat, rec in chans.items():
            if not isinstance(rec, dict) or rec.get("state") != "published":
                continue
            day = _day_str(rec.get("at"))
            if not day or day < cut:
                continue
            by_day[("publish", day)] = by_day.get(("publish", day), 0) + 1
            by_plat[str(plat)] = by_plat.get(str(plat), 0) + 1
    return by_day, by_plat


async def _email_counts(conn: Any, multi: bool, eid: int | None, days: int) -> dict[tuple[str, str], int]:
    """{("email", 日期): 封数}——邮件通道确认后真发出去的回信（status=sent）。邮件通道只在客户独立实例上跑：多企业共享部署 = 不算。"""
    if multi:
        return {}
    rows = await conn.fetch(
        "SELECT sent_at::date AS day, COUNT(*) AS n FROM email_messages WHERE status = 'sent' AND sent_at IS NOT NULL "
        "AND sent_at >= CURRENT_DATE - ($1::int - 1) GROUP BY sent_at::date", days)
    out: dict[tuple[str, str], int] = {}
    for r in rows or []:
        k = ("email", _day_str(r["day"]))
        out[k] = out.get(k, 0) + int(r["n"] or 0)
    return out


async def _collect(eid: Any, days: int) -> tuple[dict[tuple[str, str], int], dict[str, int], set[str]]:
    """全部已有记录 → ({(去向, 日期): 次数}, {平台: 条数}, 读不到的来源)。哪个来源读不到就记下（页面如实说）。"""
    multi, e = await _eid_scope(eid)
    counts: dict[tuple[str, str], int] = {}
    plats: dict[str, int] = {}
    failed: set[str] = set()
    from poc_pharma.db import db_client
    try:
        async with db_client.get_connection() as conn:
            for src, fn in (("usage", _usage_counts), ("chat", _chat_counts), ("email", _email_counts)):
                try:
                    counts.update(await fn(conn, multi, e, days))
                except Exception:  # noqa: BLE001 - 某张表还没有 / 读不到：这个来源如实标「暂时读不到」
                    failed.add(src)
            try:
                pc, plats = await _publish_counts(conn, multi, e, days)
                counts.update(pc)
            except Exception:  # noqa: BLE001
                failed.add("publish")
    except Exception:  # noqa: BLE001
        failed.update({"usage", "chat", "publish", "email"})
    return counts, plats, failed


def _platform_names() -> dict[str, str]:
    try:
        from poc_pharma.channels.publish_connect import PLATFORM_NAMES
        return dict(PLATFORM_NAMES)
    except Exception:  # noqa: BLE001
        return {}


async def summary(eid: Any, days: int = 30) -> dict[str, Any]:
    """页面 / 体检报告 / 安全值守问答用的完整数据（只有次数与类别，不含任何内容）。"""
    days = _clamp_days(days)
    counts, plats, failed = await _collect(eid, days)
    pnames = _platform_names()
    dests: list[dict[str, Any]] = []
    total = deid = 0
    places = 0
    for d in active_dests():
        src = d["source"]
        n: int | None
        if src is None or src in failed:
            n = None
        else:
            n = sum(v for (k, _day), v in counts.items() if k == d["key"])
        item: dict[str, Any] = {"key": d["key"], "name": d["name"], "count": n,
                                "categories": list(d["categories"]),
                                "protections": [PROTECTIONS[p] for p in d["protections"]],
                                "has_record": src is not None}
        if d.get("note"):
            item["note"] = d["note"]
        if src is not None and src in failed:
            item["note"] = "这一项的记录暂时读不到"
        if d["key"] == "publish" and plats:
            item["platforms"] = [{"name": pnames.get(p, p), "count": c} for p, c in sorted(plats.items())]
        dests.append(item)
        if n:
            total += n
            places += 1
            if d.get("deidentified"):
                deid += n
    cats: dict[str, list[str]] = {}
    for d in active_dests():
        for c in d["categories"]:
            cats.setdefault(c, []).append(d["name"])
    return {
        "days": days,
        "summary": {"left_times": total, "destinations": places,
                    "deidentified_share": round(deid / total, 3) if total else None},
        "destinations": dests,
        "by_category": [{"category": c, "destinations": names} for c, names in cats.items()],
        "never_left": [x["text"] for x in NEVER_LEFT],
    }


async def timeline(eid: Any, dest: str, days: int = 30) -> dict[str, Any]:
    """某个去向按天的次数（窗口内每天一行·没有的天写 0）。没有单独记录的去向 → days 为空、no_record=True。"""
    days = _clamp_days(days)
    spec = next((d for d in active_dests() if d["key"] == dest), None)
    if spec is None:
        raise ValueError("unknown dest")
    if spec["source"] is None:
        return {"dest": dest, "name": spec["name"], "days": [], "no_record": True}
    counts, _plats, failed = await _collect(eid, days)
    if spec["source"] in failed:
        return {"dest": dest, "name": spec["name"], "days": [], "no_record": True}
    today = date.today()
    rows = []
    for i in range(days - 1, -1, -1):
        day = (today - timedelta(days=i)).isoformat()
        rows.append({"day": day, "count": int(counts.get((dest, day), 0))})
    return {"dest": dest, "name": spec["name"], "days": rows, "no_record": False}


def _cell(v: Any) -> Any:
    """Excel 把 = + - @ 开头的格当公式——文本格前置单引号（与价格变更 / 订单导出同口径）。"""
    if isinstance(v, str):
        return ("'" + v) if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v
    return v


async def csv_text(eid: Any, days: int = 30) -> str:
    """导出 CSV：上半去向汇总（次数 / 类别 / 保护），下半按天明细。只有次数与类别。"""
    data = await summary(eid, days)
    counts, _p, failed = await _collect(eid, data["days"])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([_cell(x) for x in ("去向", "数据类别", f"近 {data['days']} 天次数", "做了什么保护")])
    for d in data["destinations"]:
        n = d["count"]
        w.writerow([_cell(x) for x in (d["name"], "、".join(d["categories"]),
                                       "没有单独记录" if n is None else n, "；".join(d["protections"]))])
    w.writerow([])
    w.writerow([_cell(x) for x in ("日期", "去向", "次数")])
    names = {d["key"]: d["name"] for d in active_dests()}
    for (k, day), n in sorted(counts.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        w.writerow([_cell(x) for x in (day, names.get(k, k), n)])
    w.writerow([])
    w.writerow([_cell("从未离开本服务器")])
    for t in data["never_left"]:
        w.writerow([_cell(t)])
    return buf.getvalue()


__all__ = ["DESTS", "DEST_KEYS", "LOCAL_AGENTS", "MAX_DAYS", "NEVER_LEFT", "PROTECTIONS", "chat_dest", "csv_text",
           "summary", "timeline", "usage_dest"]
