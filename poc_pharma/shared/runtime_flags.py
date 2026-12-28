"""运行时开关：老板在 Dashboard 上自己开/关 FF_RBAC、FF_CHAT_BOUNDARY。

存 Redis(`settings:<flag>`)=跨进程共享 + 重启不丢；各进程内存缓存(由 RBAC 刷新循环每 60s 拉一次，
老板点开关时设置进程即时更新本地缓存)。判定走内存缓存=零延迟，**不每次打 Redis**。
Redis 里没设过的开关 → 回落环境变量(向后兼容：env 仍是初始默认)。

正交价格红线/风控：这层只决定"要不要启用权限/边界判定"，绝不碰价格/审批逻辑。
"""
from __future__ import annotations

import contextvars as _contextvars
import json
import os
from typing import Any

# 快速判断各落点（FF_JEV_<SLOT>）：写死在这里不 import judge_slots（避免循环引用）；
# 与 judge_slots.SLOT_CATALOG 的一致性由 test_jev_system_page 锁死。
_JEV_SLOT_FLAGS = tuple(f"FF_JEV_{s.upper()}" for s in (
    "risk", "precheck", "injection", "supersede", "deposit", "alert", "triage", "kefu",
    "kb", "memory", "resume", "rpa", "redline_suggest", "selftest",
    "channel_diagnose", "privacy_request", "conflict"))

# （118–127）各功能的企业总开关：出厂开的放 _BIZ_ON（老板不配置就什么都不发生），出厂关的放 _BIZ_OFF。两组都进
# TOGGLEABLE（老板在「助手与自动化」页自助开关）；_BIZ_ON 另进 _DEFAULT_ON。
_BIZ_ON = ("FF_CUSTOM_ASSISTANTS",    # 专项小助手（老板建了才有·收窄现有同事的能力）
           "FF_FACE_MEETING",         # 线下面谈记录（有人上传录音才整理·按积分）
           "FF_INQUIRY_ROUTING",      # 询盘自动评级和分配（不配分配规则就只打分、不派人·不调模型）
           "FF_AUTO_TRIGGERS",        # 条件触发自动做事（老板 / 经理建了规则才跑·交给同事的按积分）
           "FF_MINI_APPS",            # 说一句话生成小应用（只出数据描述·只在 Lucia 里用）
           "FF_MEETING_ISSUES",       # 会议问题跟踪闭环（合并反复出现的问题·贴会议记录挑问题按积分）
           "FF_BOOKING")              # 客服帮客户预约（老板设好并打开前 Ann 拿不到预约工具）
_BIZ_OFF: tuple[str, ...] = ("FF_PROSPECTS",   # 整理潜在客户名单（只用公开信息·只到公司层面·启用前请自行确认当地合规要求→出厂关）
                              "FF_AGENT_STOREFRONT")   # C7 AI 买家前台（别人的 AI agent 来查公开商品 / 询盘 / 预约·老板打开）

# 业务全景·信息不一致：识别本身随 C1 的 FF_BIZVIEW；这两项是它的子开关（都进 TOGGLEABLE）。FF_BIZVIEW_ASK_CUSTOMER 冲突
#   时备好请客户确认的草稿（中风险·对外·**出厂关**·开了也只备草稿、由负责人经现有渠道发）FF_BIZVIEW_TRUST_HINTS 来源可
#   信度建议（只向老板提建议·老板点头才成为公司规矩·出厂开·进 _DEFAULT_ON）FF_BIZVIEW_STAFF_MONEY D2-1员工看自己负责客
#   户的金额（只看不改·出厂开·进 _DEFAULT_ON·不花积分）
_BV_FLAGS = ("FF_BIZVIEW_ASK_CUSTOMER", "FF_BIZVIEW_TRUST_HINTS", "FF_BIZVIEW_STAFF_MONEY")

# 渠道与数据接入的企业总开关——全部出厂开：每一项都要老板先接入平台凭证 / 导入文件才会动，开着本身不调任何外部服务、不花
# 积分；关掉 = 这个企业不再处理该功能（凭证与数据保留）。
_B6_FLAGS = ("FF_DINGTALK",       # 钉钉机器人（channels/dingtalk·Stream 长连接）
             "FF_IM_MORE",        # LINE / Zalo / Slack / Teams（channels/line·zalo·slack·teams）
             "FF_EMAIL_CHANNEL",  # 邮件（channels/email_api·读来信起草·人确认 + 风控后才发）
             "FF_WECOM_SIDEBAR",  # 企业微信聊天侧边栏（wecom/sidebar·复用企业微信五件凭证）
             "FF_LOGISTICS",      # 物流查询（shared/logistics·快递100 凭证配齐才点亮·按次计费由客户自己的账户付）
             "FF_SMS",            # 短信（shared/sms·签名模板备案 + 凭证配齐才点亮·人确认 + 风控后才发）
             "FF_ECOM_SYNC",      # 电商订单（shared/ecom_orders·手动导入随时可用·自动同步要平台凭证）
             "FF_PAY_RECON",      # 收款对账（shared/recon·只读客户导出的流水文件·不直连银行）
             # CRM 连接（HubSpot / Salesforce / Zoho / Pipedrive / Dynamics 365 / 纷享销客 / 销售易·shared/crm_sync）——凭证没配 = 即
             # 将开放·一个请求都不发；回写只走确认卡。关 = 不再同步、同事查不了也起草不了（数据与连接保留）
             "FF_CRM_CONNECT",
             )

# （A 三项都做）记忆把关（shared/memory_guard）：三项各一个企业级开关，全部出厂开；运维应急总闸是 env `MEMORY_GUARD=0`
# （三项全停·与没有这个功能时逐字节相同）。FF_MEMORY_BIZ_PRACTICE 业务做法不存成记忆、交给老板处理（规则拿不准时问一次
# 判断引擎·每家每天封顶）FF_MEMORY_SKIP_WATCH 反复要求跳过流程的只记次数与类别进员工行为监控（不调 AI·不记原话）
# FF_MEMORY_RULE_CONFLICT 个人记忆 / 相处习惯与公司规矩冲突时不带上并提醒老板（规则拿不准时问一次判断引擎）
_MG_FLAGS = ("FF_MEMORY_BIZ_PRACTICE", "FF_MEMORY_SKIP_WATCH", "FF_MEMORY_RULE_CONFLICT")

# 可被老板后台开关的标志（白名单——别让随便什么 env 都能被前端改）FF_REVIEWER=输出审查员（非客服 Agent 的回复出厂前多一
# 轮质检·Ann 客服恒开不走此开关）
TOGGLEABLE = ("FF_RBAC", "FF_CHAT_BOUNDARY", "FF_SUBAGENTS", "FF_REVIEWER", "FF_TOOL_RISK",
              "FF_CONTEXT_SQUEEZE",  # 上下文压缩(默认关·企业级开关)
              "FF_AUTO_MEMORY",      # 自动记忆(企业专属记忆目录·出厂默认开·见 _DEFAULT_ON)
              "FF_ACTIVITY_LOG",     # 员工活跃度记录(Dashboard补全批·老板自助开)
              "FF_MONITOR_ALERTS",   # 员工监控异常告警(同上·原先只能运维改配置)
              # 四个「后台自动任务」原来只能改 env 重启才关，老板看不见也关不掉、持续烧积分。进白名单 = 老板在成本面板上自助开关。**
              # 默认值见 _DEFAULT_ON**（这三个默认开，关掉会掉「像真员工」的核心体验，所以是老板主动选择关，不是我们悄悄改默认）。
              "FF_LOOSE_ENDS",       # 遗漏巡检（每天 11:00 / 16:30）
              "FF_TEAM_PULSE",       # 日间团队冒泡（每天 15:00）
              "FF_TEAM_FEED",        # 事件驱动团队动态（有事才说·节流）
              "FF_SECRETARY_REPORT",  # 小秘主动汇报老板（每 5 分钟轮询·默认关）
              "FF_MORNING_STANDUP",  # 晨会互聊（每天 08:30·多 Agent 依次发言＝单次最贵·原来无开关）
              "FF_GOALS",            # 长期目标续跑（默认关灰度）
              "FF_BG_YIELD",         # 低积分后台自动让路（默认开·见 _DEFAULT_ON）
              "FF_JEV",              # 快速判断模型总闸（默认开·没 TYPESAFE_API_KEY 自动静默
                                     # 进白名单=老板可按企业关掉「内容送第三方判断」）
              "FF_CLOCK_CONTEXT",    # 「今天几号」注入（时间戳批·默认开·缓存断点之后不破前缀）
              "FF_KB_VISION",        # 知识库云端看图（**出厂默认关**：资料原文送云端=数据外流
                                     # 老板自己点开才走·机密资料无论开关一律不上云）
              "FF_KB_VISION_LOCAL",  # 知识库本机多模态精读（默认开·数据不出客户机·吃本机 CPU）
              "FF_KB_CONTEXT",       # 知识库段落背景（出厂开·企业级）：
                                     # 非机密资料后台请云端 AI 给每段写一句背景再算向量；机密 / AI 沉淀件一个字不上云·
                                     # 关=不再写、已写的向量后台改回原样（背景留着，再开时免费复用）·shared/kb_contextual
              "FF_TRUSTED_DEVICES",  # 为全体成员要求使用受信任的设备（默认关·只加保护不关防线
                                     # 开了=新设备登录须在受信任设备上允许或经飞书/企业微信确认）
              "FF_REQUIRE_2FA_BOSS",  # 要求管理人员（老板/经理）开启二次验证（出厂默认关
                                     # 开了=没开二次验证的老板/经理登录后只能先去「账户」开启·shared/second_factor）
              "FF_CONTENT_LOCAL_FIRST",  # 素材本地优先（原片留员工电脑·服务器只存代理与截图）：
                                     # 没设过 → 服务端在我们这里默认开、私有化默认关（shared/hosting.local_first·不进 _DEFAULT_ON）
              "FF_WEB_LOOKUP",       # 日常对话联网查公开信息（默认开
                                     # 老板可关=同事不再上网查天气/新闻等·shared/web_lookup）
              "FF_THINKING",         # 先想再答（Claude 模式第一阶段·默认开·shared/thinking_mode）：
                                     # 同事生成回答前先想清楚（多处匹配列全给合计/两种理解都给）·关=请求与改前逐字节相同
              "FF_COMPUTE_SANDBOX",  # 写程序算数（出厂默认开·企业总开关）：
                                     # 关=全公司的同事都不用计算环境；谁能用另由能力项 compute 管（老板与经理出厂能用）
              # 计算材料（shared/compute_materials·出厂默认开·见 _DEFAULT_ON）：
              "FF_COMPUTE_MATERIALS",  # 拿本人以前的文件来算：7 天内别的对话里传过的 + 同事给他生成的（只本人）
              "FF_COMPUTE_KB",         # 拿知识库资料来算：只读·按本人权限·机密永不进
              "FF_AMOUNT_IN_WORDS",    # 合同 / 报价单的人民币金额大写一行（shared/cn_amount·出厂开）
              "FF_COMPUTE_ALERTS",     # 计算发现的经营异常交安全值守提醒老板（shared/compute_outputs·出厂开）
              "FF_COMPUTE_INSIGHTS",   # 计算结论存给同事（交叉销售给 Aria / 流失与价值分层给 Iris·出厂开）
              "FF_COMPUTE_REPORT",     # 计算结果出带图表的 Word / PPT 报告（受信生成器·出厂开）
              "FF_COMPUTE_LEDGER",     # 计算结果写回飞书台账（先弹确认卡·只本企业·出厂开）
              *_B6_FLAGS,            # 渠道与数据接入：各功能企业总开关（见下方 _B6_FLAGS 说明）
              # 多模态识别（各功能一个企业级总开关·出厂默认值见 _DEFAULT_ON 末尾那一组）
              "FF_DOC_VISION",       # 单据与表格识别（表格照片还原 Excel / 票据拆字段确认后入台账 / 图表还原 / 印章签字 / 手写·本机优先）
              "FF_PUBLISH_REDACT",   # 对外发布前自动打码（图片里的人脸 / 车牌 / 手机号 / 证件号·本机找·去不掉就不许提交）
              "FF_DIARIZE",          # 会议录音分人（本机声纹聚类·纪要按人整理·shared/diarize）
              "FF_VOICE_REPLY",      # AI 用语音回答（飞书语音消息回语音 / 网页朗读·本机合成·shared/tts）
              "FF_PHOTO_HINT",       # 上传时提醒重拍（照片模糊 / 太暗 / 反光 / 拍歪·本机像素统计·只提醒不拦）
              "FF_COMPUTE_IM",       # 飞书 / 企业微信私聊里也能写程序算数（**出厂默认关**·企业级）：只认私聊
                                     # 按本系统绑定表认人 + 近期网页 / 桌面登录过（多一道身份核对）·shared/compute_im
              "FF_UNIFIED_SEARCH",   # 一句话搜所有东西（出厂开·本机检索·按人过滤）·shared/unified_search
              "FF_KB_MEDIA_INDEX",   # 知识库音视频时间索引（出厂开·本机算）·shared/media_time_index
              "FF_RECOG_LEARN",      # 识别越用越准（出厂开·按企业记住人纠正过的识别结果）·shared/recognition_corrections
              "FF_VISUAL_SEARCH",    # 以图搜图 / 拍照认商品 / 现场照片检查（出厂开·本机算）·shared/visual_search
              "FF_ASR_DIALECTS",     # 更多方言（出厂开·只改转写路由与提示）·shared/dialect_asr
              "FF_CALL_QA",          # 销售通话质检（**出厂关**·启用前请自行确认当地合规要求·每通要勾客户已同意）·shared/call_qa
              "FF_ERP_IMPORT",       # 进销存 / 财务软件导出文件只读预览（出厂开）·shared/erp_import
              "FF_COMPUTE_SCHEDULE",  # 定时重算（出厂默认开：没人设定时就什么都不跑）：
                                     # 关=已设的定时到点只跳过（不暂停）；还要 FF_COMPUTE_SANDBOX 开着·shared/compute_schedules
              "FF_COMPUTE_MASK_DEFAULT",  # 导出的表默认打码（出厂默认关）：开=计算导出的表格与程序输出里
                                     # 手机号、身份证号一律打码（不开时同事按用户要求才打）·shared/compute_mask
              "FF_DATA_SNAPSHOTS",   # 定期数据快照（出厂默认关·开不开是数据留存口径·待 ）：开=每天凌晨把库存 /
                                     # 客户 / 订单 / 价格各存一份加密的不可改副本（月初另存月末快照）·没配加密钥匙不存·shared/data_snapshots
              # 商业化与客户成功：企业级开关·出厂开（见 _DEFAULT_ON）
              "FF_AI_MONTHLY_REPORT",  # AI 同事月度表现报告（只统计次数·不存原文·月初推老板与经理·shared/ai_report）
              "FF_HEALTH_BEACON",    # 客户健康度上报（私有化客户机每天报一次档位计数给服务方·老板可关·shared/health_beacon）
              "FF_UI_ERROR_REPORT",  # 界面出错上报：出错的页面名 / 组件名 / 错误类型 / 版本号发给服务方·老板可关·shared/ui_error_relay
              "FF_SUPPORT",          # 工单与帮助中心（客户问题提给服务方可跟踪 / 常见问题与操作视频·support_api）
              # 隔离区与演练：「隔离与演练」页里的只读试算 / 预演 / 以某人视角 / 成本估算 / 隔离区状态（出厂开·不扣积分）、「AI 同事
              # 调教试验场」（出厂开·试问按积分扣·只读工具闸）、常设攻防演练（出厂关·定时自己打自己·只用规则探针不扣积分）
              "FF_ISOLATION_CENTER", "FF_TRIAL_BENCH", "FF_ATTACK_DRILL",
              # 业务全景（同一客户 / 订单 / 项目跨系统认成同一个、谁在什么时候说了什么、按凭证算当前状态）·出厂开：没有数据时什么都不
              # 显示、什么都不做·不调 AI·不扣积分（shared/bizview）
              "FF_BIZVIEW",
              # 后台从客户在各渠道说的话里整理验收 / 付款承诺 / 交期等事实进业务全景（按积分扣·每天封顶·出厂开·老板可关·
              # shared/biz_facts）
              "FF_BIZ_FACTS",
              # 数据中枢：字段映射 AI 建议（出厂开·按积分·每家每天封顶·记后台「字段整理」·建议只是建议、老板确认才生效）
              "FF_FIELD_MAP_SUGGEST",
              "FF_DATA_HEALTH",      # C12：数据质量体检（出厂开·每天一次·不花积分·只读检查不自动删改任何数据）
              # ERP 之上的经营增值：经营提醒四栏（异常 / 补货 / 应收 / 比价·出厂开·没数据什么都不发生）、凭证起草（出厂开·只老板 + 经
              # 理·只起草不记账）、催收消息自动发送（**出厂关**·待定）
              "FF_BIZ_INSIGHTS", "FF_VOUCHER_DRAFT", "FF_DUNNING_AUTO_SEND",
              # 开放接口：企业系统拿钥匙调这家自己的 Lucia（/v1·poc_pharma/open_api.py）。**出厂关**（不在 _DEFAULT_ON）：老板打开才
              # 有「设置 → 开放接口」钥匙页、钥匙才认·shared/open_api_keys
              "FF_OPEN_API",
              # AI 工具接入（员工在自己常用的、支持 MCP 的 AI 工具里接入 Lucia·/mcp·个人接入令牌）。**出厂关**：老板打开后员工才能在
              # 个人资料里建令牌、令牌才认·shared/mcp_tokens
              "FF_MCP_SERVER",
              # 快速判断分落点开关（老板面板逐项开关·名单与 judge_slots.SLOT_CATALOG 一一对应·回归锁核对两边一致）。默认开（见
              # _DEFAULT_ON）——与 judge.enabled 的 default=True 同口径。
              *_JEV_SLOT_FLAGS, *_BIZ_ON, *_BIZ_OFF, *_BV_FLAGS, *_MG_FLAGS)

# 白名单开关的默认值（env 与 Redis 都没设过时用）。不在此表 → 默认关（与历史一致）。
# 这张表是必须的：原来 is_on() 硬编码「没设过=关」，而 team_feed/team_pulse/loose_ends
# 在各自模块里是 ff(..., default=True)＝默认开——不带默认值就改走 is_on()，会把三个
# 默认开的功能悄悄改成默认关（客户没设 env 的实例直接哑掉）。
_DEFAULT_ON = ("FF_LOOSE_ENDS", "FF_TEAM_PULSE", "FF_TEAM_FEED", "FF_MORNING_STANDUP",
               "FF_BG_YIELD",
               "FF_COMPUTE_MATERIALS", "FF_COMPUTE_KB",   # 计算材料：数据不出本机、只本人、机密不进
               "FF_AMOUNT_IN_WORDS",                       # 人民币单据金额大写（只对 CNY·外币不写）
               "FF_COMPUTE_ALERTS", "FF_COMPUTE_INSIGHTS",  # 计算异常提醒老板 / 计算结论存给同事
               "FF_COMPUTE_REPORT",                         # 计算结果出 Word / PPT 报告
               "FF_COMPUTE_LEDGER",                         # 计算结果写回飞书台账（点确认才写）
               # 三闸出厂默认开（本机已开）。FF_GOALS=无目标不消耗；FF_REVIEWER=有 1-token 预检兜成本；FF_CONTEXT_SQUEEZE=长会话才触发。
               "FF_GOALS", "FF_REVIEWER", "FF_CONTEXT_SQUEEZE",
               "FF_JEV",   # 判断模型：没 key 恒静默，开着无副作用
               "FF_CLOCK_CONTEXT",   # 今天几号：一行文本·不破缓存前缀·关了 AI 只能猜日期
               "FF_WEB_LOOKUP",      # 联网查公开信息（搜索词不带公司数据·老板可关）
               "FF_KB_VISION_LOCAL",  # 本机多模态精读：不出客户机·后台串行·服务不在自动回落本机 OCR
               # 知识库段落背景：按积分计（约每万字几个积分）；机密 / AI 沉淀件永不上云；老板在知识库页或「成本与用量」里可关（表过态
               # 仍优先）。
               "FF_KB_CONTEXT",
               # 权限管控：关着时员工在对话里让 Atlas 出财务报表、销售分析都能拿到。角色从账号表自动认（网页注册 + 老板审批 + 飞书绑定），
               # 不必再手配名单；老板可在「权限开关」里关，env 显式 FF_RBAC=0 / Redis 里老板表过态仍优先（存量客户的选择不被覆盖）。
               "FF_RBAC",
               # 自动记忆：跨对话记住偏好/规定/事实（公司级共享·个人级只给本人·条目在设置里可看可改可删）。每条消息后台多一次快模型提
               # 取。老板在「权限开关」里表过态（Redis 有值）或env FF_AUTO_MEMORY=0 仍优先——存量客户关过的不会被打开。
               "FF_AUTO_MEMORY",
               # 先想再答：思考 token 按输出计费（积分照常扣·口径不变）；老板/运维可按企业关。
               "FF_THINKING",
               # 写程序算数：企业总开关出厂开；没装计算环境的机器上工具自动不出现。
               "FF_COMPUTE_SANDBOX",
               *_B6_FLAGS,           # 渠道与数据接入：凭证 / 文件没到位前什么都不做
               # 单据与表格识别（本机优先·云端只在老板开了「资料云端看图」且非机密时）
               "FF_DOC_VISION",
               "FF_PUBLISH_REDACT",   # 对外发布前自动打码：只会让发出去的更少；没装检测的类别如实提醒
               "FF_DIARIZE",          # 录音分人：全在本机·没装分人模型时自动返回空（不假装分了人）
               "FF_VOICE_REPLY",      # 语音回答：本机合成·没有本机声音时飞书只发文字、网页用设备自带朗读
               "FF_PHOTO_HINT",       # 提醒重拍：只提醒不拦·零成本
               # 全局搜索 / 知识库音视频时间索引——都是本机检索与本机计算，不上云、不扣积分（私有化）
               "FF_UNIFIED_SEARCH", "FF_KB_MEDIA_INDEX", "FF_RECOG_LEARN", "FF_VISUAL_SEARCH", "FF_ASR_DIALECTS", "FF_ERP_IMPORT",
               # 定时重算：没人设就什么都不跑；设了的按发起人身份每次重新判权限。
               "FF_COMPUTE_SCHEDULE",
               # AI 同事月度表现报告（零 AI 调用·不花积分）
               "FF_AI_MONTHLY_REPORT",
               "FF_HEALTH_BEACON",   # 只报档位与是否·不含任何姓名 / 聊天 / 客户内容（Argus 数据去向照实写）
               "FF_UI_ERROR_REPORT", # 界面出错只报位置与类型（固定名单里的词）·不含输入 / 聊天 / 客户数据 / 账号·不花积分
               "FF_SUPPORT",         # 工单与帮助中心（不花积分）
               # 隔离与演练页的只读工具 + 试验场（试问按积分扣·界面先说清会问两遍）出厂开；攻防演练出厂关
               "FF_ISOLATION_CENTER", "FF_TRIAL_BENCH",
               "FF_BIZVIEW",          # 业务全景：只读本机已有数据 + 别的路写进来的断言·不调 AI·不扣积分
               "FF_BIZ_FACTS",       # 客户对话事实整理：话题预筛命中才叫模型·每企业每天封顶·只当参考改不了价格金额
               "FF_FIELD_MAP_SUGGEST",   # C12：字段映射建议（没有自建字段就什么都不调·每天封顶·老板可关）
               "FF_DATA_HEALTH",         # C12：数据质量体检（没接业务视图就什么都不做·不花积分）
               # 经营提醒（AI 讲解按积分·每天封顶）/ 凭证起草（只起草·只老板 + 经理）出厂开
               "FF_BIZ_INSIGHTS", "FF_VOUCHER_DRAFT",
               # 自动发催收邮件出厂开——只有企业接了自己的邮箱才会发、只发给人发过一次的客户、金额达到大额审批线每封先审批、照走对外发
               # 送审批与熔断上限、首封前提前 24 小时告诉老板（shared/insights_dunning）
               "FF_DUNNING_AUTO_SEND",
               *_JEV_SLOT_FLAGS,     # 快速判断各落点：默认开（没 key 恒静默·与 judge.enabled 同口径）
               *_BIZ_ON,             # 里出厂开的那几项（见 _BIZ_ON）
               "FF_BIZVIEW_TRUST_HINTS",   # 来源可信度只提建议（老板点头才成规矩）
               "FF_BIZVIEW_STAFF_MONEY",   # D2-1：员工看自己负责客户的金额（只看不改·出厂价 / 毛利 / 受管制品价格照旧不给）
               *_MG_FLAGS)                 # 记忆把关三项（见 _MG_FLAGS）

_CACHE: dict[str, bool] = {}

# ── 升级时系统代为表态──────────────────────────────────────
# 存量客户升级后第一次启动，shared/upgrade_notices 按实情一次性写一个显式值（目前只有 FF_RBAC=0：飞书 / 企业微信里还有人没认领账号时，
# 权限管控先保持升级前的「关」）。值照常写在全局键 settings:<flag>（与老板自己设的同一处·老板随时可改回）；另在
# hash settings:upgrade_origin 记一笔「这是升级时系统写的」→ origin() 报 "upgrade"（不是 "global"）。老板自己设过一次（或恢复默认）
# 这笔记录就删掉，之后就是老板的选择。
_UPGRADE_KEY = "settings:upgrade_origin"
_UPGRADE: dict[str, dict[str, object]] = {}

# ── 开关改动留痕（全系统时间戳）────────────────────────────────
# 背景：开关「改了不知道谁、什么时候改的」——Redis 里只有现值。每次 set_flag 追加一条到
# Redis list `settings:flag_log`（最新在前·封顶 500），同时本进程记「某开关最近一次改动」给
# explain()/debug-config 显示。全部 fail-soft：留痕失败绝不让开关切换失败。
_FLAG_LOG_KEY = "settings:flag_log"
_FLAG_LOG_CAP = 500
# (eid|None, FLAG) → {"ts","by","old","new"}；refresh() 从 Redis 重建（跨进程可见）
_LAST_CHANGED: dict[tuple[int | None, str], dict[str, object]] = {}


def _who(by: str = "") -> str:
    """改动人：显式传入 > 飞书 open_id > 网页登录 uid > 空串（定时任务/无上下文）。"""
    if by:
        return str(by)
    try:
        from poc_pharma.shared.operator_context import get_operator, get_web_uid
        return get_operator() or get_web_uid() or ""
    except Exception:  # noqa: BLE001
        return ""


def _remember_change(entry: dict[str, object]) -> None:
    """本进程缓存「最近一次改动」（explain 用）。"""
    try:
        eid = entry.get("eid")
        eid_i = int(str(eid)) if eid is not None and str(eid).lstrip("-").isdigit() else None
        key = (eid_i, str(entry.get("name", "")))
        prev = _LAST_CHANGED.get(key)
        if prev is None or str(entry.get("ts", "")) >= str(prev.get("ts", "")):
            _LAST_CHANGED[key] = {"ts": entry.get("ts", ""), "by": entry.get("by", ""),
                                  "old": entry.get("old"), "new": entry.get("new")}
    except Exception:  # noqa: BLE001
        pass


async def _append_flag_log(r: Any, name: str, eid: int | None, old: bool | None,
                           new: bool | None, by: str) -> None:
    """追加一条留痕到 Redis list（lpush + ltrim 封顶）。任何失败静默。"""
    try:
        from poc_pharma.shared.clock import now_local
        entry: dict[str, object] = {
            "ts": now_local().isoformat(timespec="seconds"),
            "name": name, "eid": eid, "old": old, "new": new, "by": _who(by),
        }
        _remember_change(entry)
        await r.lpush(_FLAG_LOG_KEY, json.dumps(entry, ensure_ascii=False))
        await r.ltrim(_FLAG_LOG_KEY, 0, _FLAG_LOG_CAP - 1)
    except Exception:  # noqa: BLE001 留痕失败绝不反噬开关切换
        pass


def _parse_log_item(raw: Any) -> dict[str, object] | None:
    try:
        s = raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)
        d = json.loads(s)
        return d if isinstance(d, dict) else None
    except Exception:  # noqa: BLE001
        return None


async def flag_log(limit: int = 50, eid: int | None = None) -> list[dict[str, object]]:
    """读开关改动留痕（最新在前）。eid 给了 → 只看该企业的；None → 只看全局（单租户=全部）。

    多租户隔离：A 企业的 debug-config 不该看到 B 企业谁改了什么，故按 eid 过滤而非全量。
    读失败 → 空列表（诊断信息，不抛）。
    """
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        n = max(1, min(int(limit or 50), _FLAG_LOG_CAP))
        raw = await r.lrange(_FLAG_LOG_KEY, 0, _FLAG_LOG_CAP - 1)
        out: list[dict[str, object]] = []
        want = int(eid) if eid is not None else None
        for item in raw or []:
            d = _parse_log_item(item)
            if d is None:
                continue
            e = d.get("eid")
            e_norm = int(e) if isinstance(e, int) or (isinstance(e, str) and e.isdigit()) else None
            if e_norm != want:
                continue
            out.append(d)
            if len(out) >= n:
                break
        return out
    except Exception:  # noqa: BLE001
        return []


def last_changed(name: str, eid: int | None = None) -> dict[str, object] | None:
    """某开关最近一次改动 {ts, by}（本企业层与全局层取更近的一条）；没改过 → None。"""
    cands = [_LAST_CHANGED.get((None, name))]
    if eid is not None:
        cands.append(_LAST_CHANGED.get((int(eid), name)))
    best = None
    for c in cands:   # 同一秒内全局与企业都改过 → 企业层（更具体）优先，故用 >=
        if c and (best is None or str(c.get("ts", "")) >= str(best.get("ts", ""))):
            best = c
    return {"ts": best.get("ts", ""), "by": best.get("by", "")} if best else None


# ── 企业覆盖层────────────────────────────────────────
# 背景： 曾把多租户栈上的开关改动一刀切禁掉（settings:* 键全栈生效，改一家=改所有家），结果中央/演示栈上老板的「权限开
# 关」页整页点不动。现改为**企业覆盖层**：
# - 多租户：老板改开关 → 写本企业 Redis hash `settings:ent:{eid}`，只影响自己家；
# - 判定：请求入口把归属企业放 contextvar（service_base 按 chat_id `dash:{eid}` 解析），
#   is_on() 先查本企业覆盖，无覆盖 → 走全局老路（Redis 全局键 → env → 默认表）；
# - 单租户客户机：set_flag 照旧写全局键、企业覆盖恒空 → **行为逐字节不变**；
# - 定时任务（无请求上下文）→ 恒走全局层（多租户栈上企业覆盖对纯定时任务不生效·诚实边界）。
_ECACHE: dict[tuple[int, str], bool] = {}   # (eid, FLAG) → 企业覆盖值（refresh 维护）
_current_eid: _contextvars.ContextVar[int | None] = _contextvars.ContextVar(
    "qk_flags_eid", default=None)


def set_request_eid(eid: int | None) -> None:
    """请求入口登记归属企业（service_base /ask 按 chat_id 解析后调用）。None=清空。"""
    _current_eid.set(eid)


def is_on(name: str, default: bool | None = None) -> bool:
    """开关是否开。企业覆盖(请求上下文)→全局 Redis 缓存→环境变量→默认值。同步、零延迟。

    default=None 时取 _DEFAULT_ON 表（不在表里＝关）。显式传 default 优先（调用点自述语义）。
    """
    eid = _current_eid.get()
    if eid is not None:
        v = _ECACHE.get((eid, name))
        if v is not None:
            return v
    if name in _CACHE:
        return _CACHE[name]
    raw = os.getenv(name, "").strip().lower()
    if raw in ("0", "false", "off", "no"):
        return False
    if raw in ("1", "true", "on", "yes"):
        return True
    return (name in _DEFAULT_ON) if default is None else default


def is_on_for(eid: int | None, name: str, default: bool | None = None) -> bool:
    """按指定企业视角判开关（无请求上下文的场合用·如登录端点）。不改调用方的请求上下文。"""
    tok = _current_eid.set(eid)
    try:
        return is_on(name, default)
    finally:
        _current_eid.reset(tok)


async def refresh() -> None:
    """从 Redis 拉各开关进内存缓存。某键没设→从缓存移除(回落 env)。失败保留旧值，绝不影响判定。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        for k in TOGGLEABLE:
            v = await r.get(f"settings:{k.lower()}")
            if v is None:
                _CACHE.pop(k, None)
            else:
                _CACHE[k] = (v == "1")
        # 企业覆盖层：hash settings:ent:{eid} → {FLAG: "0"/"1"}（键很少·全量重建）
        try:
            enew: dict[tuple[int, str], bool] = {}
            async for key in r.scan_iter(match="settings:ent:*", count=100):
                ks = key.decode() if isinstance(key, (bytes, bytearray)) else str(key)
                tail = ks.rsplit(":", 1)[-1]
                if not tail.isdigit():
                    continue
                h = await r.hgetall(ks)
                for fk, fv in (h or {}).items():
                    fks = fk.decode() if isinstance(fk, (bytes, bytearray)) else str(fk)
                    fvs = fv.decode() if isinstance(fv, (bytes, bytearray)) else str(fv)
                    if fks in TOGGLEABLE:
                        enew[(int(tail), fks)] = (fvs == "1")
            _ECACHE.clear()
            _ECACHE.update(enew)
        except Exception:  # noqa: BLE001 - 覆盖层刷新失败保留旧值（全局层不受影响）
            pass
        # 升级时系统代为表态的记录：读不到保留旧值（只影响「来源」显示，不影响任何判定）
        try:
            uh = await r.hgetall(_UPGRADE_KEY)
            unew: dict[str, dict[str, object]] = {}
            for fk, fv in (uh or {}).items():
                fks = fk.decode() if isinstance(fk, (bytes, bytearray)) else str(fk)
                d = _parse_log_item(fv)
                if fks in TOGGLEABLE and d is not None:
                    unew[fks] = d
            _UPGRADE.clear()
            _UPGRADE.update(unew)
        except Exception:  # noqa: BLE001
            pass
        # 改动留痕（D1）：从 Redis list 重建「各开关最近一次改动」——别的进程改的也能看到
        try:
            raw = await r.lrange(_FLAG_LOG_KEY, 0, _FLAG_LOG_CAP - 1)
            for item in raw or []:
                d = _parse_log_item(item)
                if d is not None:
                    _remember_change(d)
        except Exception:  # noqa: BLE001 - 留痕读不到不影响任何判定
            pass
    except Exception as exc:  # noqa: BLE001 - 刷新失败保留旧值
        print(f"[runtime_flags] 刷新失败(保留旧值): {exc!r}")


async def set_flag(name: str, on: bool | None, eid: int | None = None,
                   by: str = "") -> dict[str, object]:
    """老板设开关：写 Redis(跨进程) + 即时更新本进程缓存。仅允许白名单内的开关。

    eid（多租户企业覆盖）：给了 → 只写该企业 hash，别家不受影响；None → 全局键（单租户老路）。on=None（借鉴「面板只动
    未表态项」）：**清除**该层的显式表态——键删掉、回到未表态状态，由下层（env/默认表）接管。根治「Redis 设过一次就永远
    压住 env」的历史困惑。
    by（D1 留痕）：改动人；面板端点传当前账号，不传则从请求上下文取（定时任务=空串）。
    每次改动追加一条到 `settings:flag_log`（老/新值·谁·何时）——留痕失败绝不影响切换。
    """
    if name not in TOGGLEABLE:
        return {"error": f"不可设置的开关：{name}"}
    from poc_pharma.shared.webauth import _get_redis
    r = await _get_redis()
    if eid is not None:
        old_e = _ECACHE.get((int(eid), name))
        if on is None:
            await r.hdel(f"settings:ent:{int(eid)}", name)
            _ECACHE.pop((int(eid), name), None)
            await _append_flag_log(r, name, int(eid), old_e, None, by)
            return {"ok": True, "name": name, "cleared": True, "scope": f"ent:{int(eid)}"}
        await r.hset(f"settings:ent:{int(eid)}", name, "1" if on else "0")
        _ECACHE[(int(eid), name)] = on
        await _append_flag_log(r, name, int(eid), old_e, on, by)
        return {"ok": True, "name": name, "on": on, "scope": f"ent:{int(eid)}"}
    old_g = _CACHE.get(name)
    await _forget_upgrade(r, name)   # 老板自己表态（或恢复默认）→ 不再是「升级时系统写的」
    if on is None:
        await r.delete(f"settings:{name.lower()}")
        _CACHE.pop(name, None)
        await _append_flag_log(r, name, None, old_g, None, by)
        return {"ok": True, "name": name, "cleared": True}
    await r.set(f"settings:{name.lower()}", "1" if on else "0")
    _CACHE[name] = on
    await _append_flag_log(r, name, None, old_g, on, by)
    return {"ok": True, "name": name, "on": on}


async def _forget_upgrade(r: Any, name: str) -> None:
    _UPGRADE.pop(name, None)
    try:
        await r.hdel(_UPGRADE_KEY, name)
    except Exception:  # noqa: BLE001 - 只影响「来源」显示
        pass


async def set_upgrade_default(name: str, on: bool, reason: str = "") -> bool:
    """升级时系统代为表态（只由 shared/upgrade_notices 调）：**只在全局键还没有值时**写（SET NX——老板 / 运维已经表过态的绝不
    覆盖），写成了再记一笔 settings:upgrade_origin（origin() 报 "upgrade"）+ 留痕（by=upgrade）。返回是否真的写了。"""
    if name not in TOGGLEABLE:
        return False
    from poc_pharma.shared.webauth import _get_redis
    r = await _get_redis()
    if not await r.set(f"settings:{name.lower()}", "1" if on else "0", nx=True):
        return False
    from poc_pharma.shared.clock import now_local
    note: dict[str, object] = {"on": bool(on), "reason": str(reason)[:200],
                               "ts": now_local().isoformat(timespec="seconds")}
    try:
        await r.hset(_UPGRADE_KEY, name, json.dumps(note, ensure_ascii=False))
    except Exception:  # noqa: BLE001 - 记不上只影响「来源」显示；值已经写了
        pass
    _CACHE[name] = bool(on)
    _UPGRADE[name] = note
    await _append_flag_log(r, name, None, None, bool(on), "upgrade")
    return True


def upgrade_note(name: str) -> dict[str, object] | None:
    """这个开关的当前值是不是升级时系统写的：是 → {on, reason, ts}；不是 → None。"""
    d = _UPGRADE.get(name)
    if d is None or name not in _CACHE or bool(d.get("on")) != _CACHE[name]:
        return None
    return dict(d)


def _default_of(name: str) -> bool:
    """哪里都没设过时的默认值（给面板显示）。FF_CONTENT_LOCAL_FIRST 按部署形态（与 hosting.local_first 同口径：服务端在我们这
    里默认开、私有化默认关）——不然中央托管的老板面板会显示「已关」、实际却开着。其余 = _DEFAULT_ON 表。"""
    if name == "FF_CONTENT_LOCAL_FIRST":
        try:
            from poc_pharma.shared import hosting
            return hosting.is_hosted()
        except Exception:  # noqa: BLE001
            return False
    return name in _DEFAULT_ON


def snapshot(eid: int | None = None) -> dict[str, bool]:
    """当前各开关状态（给 Dashboard 显示）。eid 给了 → 按该企业视角（覆盖优先）。"""
    if eid is None:
        eid = _current_eid.get()
    out: dict[str, bool] = {}
    for k in TOGGLEABLE:
        ov = _ECACHE.get((int(eid), k)) if eid is not None else None
        out[k] = ov if ov is not None else is_on(k, _default_of(k))
    return out


def _env_state(name: str) -> bool | None:
    """env 层的显式表态（认识的取值才算表态；没设/写错=未表态）。"""
    raw = os.getenv(name, "").strip().lower()
    if raw in ("0", "false", "off", "no"):
        return False
    if raw in ("1", "true", "on", "yes"):
        return True
    return None


def origin(name: str, eid: int | None = None) -> str:
    """某开关当前生效值来自哪一层：enterprise / global / upgrade / env / default（origins map）。upgrade= 全局键的值是升级时
    系统代为写的（见 set_upgrade_default），老板还没自己表过态。"""
    if eid is not None and _ECACHE.get((int(eid), name)) is not None:
        return "enterprise"
    if name in _CACHE:
        return "upgrade" if upgrade_note(name) is not None else "global"
    if _env_state(name) is not None:
        return "env"
    return "default"


def explain(eid: int | None = None) -> dict[str, dict[str, object]]:
    """全部可设开关的「值+来源+各层原始表态」一览（/debug-config 用）。

    借鉴：合并配置时顺手记「每个键的值来自哪层」——「租户开关为何不生效」变一次调用。
    """
    out: dict[str, dict[str, object]] = {}
    for k in TOGGLEABLE:
        ent = _ECACHE.get((int(eid), k)) if eid is not None else None
        out[k] = {
            "on": ent if ent is not None else (
                _CACHE[k] if k in _CACHE else (
                    _env_state(k) if _env_state(k) is not None else _default_of(k))),
            "source": origin(k, eid=eid),
            "layers": {
                "enterprise": ent,
                "global": _CACHE.get(k),
                "env": _env_state(k),
                "default": _default_of(k),
            },
            # D1：最近一次改动 {ts, by}；没人改过（只靠 env/默认）→ null
            "last_changed": last_changed(k, eid=eid),
            # 升级时系统代为表态的说明（{on, reason, ts}）；不是 → null
            "upgrade": upgrade_note(k),
        }
    return out


def shadowing_enterprises(name: str) -> list[int]:
    """哪些企业对该开关有覆盖层表态（写全局键时用于「被上层覆盖」诚实警告）。"""
    return sorted({e for (e, k) in _ECACHE if k == name})


def enterprise_overrides(name: str) -> dict[int, bool]:
    """某开关的企业覆盖层表态 {企业: 开/关}（多租户上后台任务按企业分流用·如 kb_contextual 收回关掉那几家的背景）。"""
    return {e: v for (e, k), v in _ECACHE.items() if k == name}
