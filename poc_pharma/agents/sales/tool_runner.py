"""Aria 工具运行器：定义可调用的工具 + 接住 Claude 的 tool_use 决定并执行。

A-3：把 tool use 验证脚本写成正式模块。
目前接入第 1 个能力（报价），A-4 再扩展其余 7 个。
"""
from __future__ import annotations

from typing import Any

# 客户画像读取（与 Iris 共用同一能力）：做方案前先拉画像 → 定制组合/话术
from poc_pharma.agents.client.capabilities.customer_profile import get_customer_profile
from poc_pharma.agents.sales.capabilities.combo_proposal import generate_combo_proposal
from poc_pharma.agents.sales.capabilities.content_center import (
    create_short_video,
    submit_for_publish,
)
from poc_pharma.agents.sales.capabilities.content_factory import produce_content_batch
from poc_pharma.agents.sales.capabilities.contract_gen import generate_contract
from poc_pharma.agents.sales.capabilities.enterprise_visual_gen import generate_enterprise_visual
from poc_pharma.agents.sales.capabilities.marketing_ppt_gen import generate_marketing_ppt
from poc_pharma.agents.sales.capabilities.price_list_gen import generate_price_list
from poc_pharma.agents.sales.capabilities.price_lookup import lookup_price
from poc_pharma.agents.sales.capabilities.product_image_gen import generate_product_image
from poc_pharma.agents.sales.capabilities.product_query import query_product
from poc_pharma.agents.sales.capabilities.quotation_gen import generate_quotation
from poc_pharma.agents.sales.capabilities.talk_track_gen import generate_talk_track
from poc_pharma.shared.deep_research import DEEP_RESEARCH_SCHEMA, deep_research_tool
from poc_pharma.shared.kb_tool import KB_TOOL_SCHEMA, search_knowledge_base
from poc_pharma.shared.subagent_tool import DELEGATE_SCHEMA, delegate_subtasks

# 工具 schema：告诉 Claude 有哪些工具可调（A-4 会往这个列表加更多）
SALES_TOOLS: list[dict[str, Any]] = [
    {
        "name": "generate_quotation",
        "description": (
            "为指定客户生成正式报价单 PDF（有效期 30 天，自动记入报价表台账，内部自动查价）。"
            "仅当老板明确要「报价/报个价/出报价单」时调用。"
            "customer_id 给客户 ID 或客户名：老客户按其档位取价；全新客户直接给名字按标准价出单并提示建档；"
            "名字命中多家会返回候选，先追问不要猜。"
            "这一单 / 这张报价单要再让价、再打折（「这单再让 5 个点」「再打 95 折」「another 5% off this order」）："
            "按上一张报价单的客户、产品、数量重新调用本工具并带上 special_discount_pct，绝不自己心算折后价；"
            "要不要审批由系统判定——返回 needs_approval 时把单号原样告诉对方，批准后的续办里再带同样的折扣调用一次。"
            "不要用于：只问价不出单（lookup_price）、签约（generate_contract）、长期协议价 / 以后都按某个价（找客户管家 Iris）。"
            "受管制品类由系统自动 0 价+合规提示，不要试图绕过。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户 ID（如 C00143）或客户名。全新客户直接给名字即可——按标准价出单并在结果里提示建档，不要卡着老板要 ID"},
                "product_ids": {"type": "array", "items": {"type": "string"}, "description": "产品 ID 列表"},
                "quantities": {"type": "array", "items": {"type": "integer"}, "description": "各产品数量"},
                "special_discount_pct": {
                    "type": "number",
                    "description": ("可选：本单特批折扣，整单再让多少百分比（再让 5% 填 5；95 折也填 5）。只作用于这一张报价单，"
                                    "不改任何价格表。只在对方明确要给这一单再让价时填；没批过的系统会自动建审批单、不出单；"
                                    "平常报价不要填"),
                },
            },
            "required": ["customer_id", "product_ids", "quantities"],
        },
    },
    {
        "name": "query_product",
        "description": (
            "按产品名或产品 ID 查产品资料（规格/类别等），并一次带回 4 级价格，不必再调 lookup_price。"
            "仅当老板问某产品「是什么/规格/有没有」或需先确认产品 ID 时调用。"
            "P 开头的 ID 走精确查询，否则按名称模糊匹配；"
            "返回 needs_clarification=true 时先按 product_groups 反问老板要哪一种。"
            "不要用于：查某客户的协议价/VIP 价（lookup_price）、出报价单（generate_quotation）。"
            "受管制品类由系统自动 0 价+合规提示，不要试图绕过。"
            "结果里的 product_id 只给后续工具用——回复里用品名称呼，不要把它念给用户（用户自己问编号时照常给）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_name_or_id": {"type": "string", "description": "产品名或产品 ID，如 A系列产品 或 P00001"},
                "limit": {"type": "integer", "description": "最多返回几条（仅名称模糊查询时生效），默认 20"},
            },
            "required": ["product_name_or_id"],
        },
    },
    {
        "name": "lookup_price",
        "description": (
            "查单个产品的价格档（出厂/批发/零售/VIP+协议价）与本次适用价。"
            "仅当老板问「多少钱/什么价/协议价」且只要价格不要单据时调用。"
            "product_id 必须是产品 ID，不认名字（先用 query_product 换 ID）；"
            "customer_id 仅当要按某客户档位取价时传：VIP 客户优先协议价、无协议价用 VIP 价；不传默认批发档。"
            "不要用于：出报价单（generate_quotation）、查产品资料（query_product）。"
            "受管制品类由系统自动 0 价+合规提示，不要试图绕过。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID，如 P00001"},
                "customer_id": {"type": "string", "description": "客户 ID（可选，用于查 VIP 协议价）"},
            },
            "required": ["product_id"],
        },
    },
    {
        "name": "generate_talk_track",
        "description": (
            "为某客户就某产品生成 3 段销售话术（开场/卖点/收尾），只依据企业已核实的知识库资料，"
            "查不到就返回安全占位不编造。仅当老板要「写话术/怎么跟客户说/推广话术」时调用。"
            "customer_id 给客户 ID 或名字，须是已建档客户（查无/歧义会返回原因，据此追问）；"
            "style 只认 professional/friendly/data_driven。产出是草稿，不会发给客户。"
            "不要用于：多产品方案（generate_combo_proposal）、批量文案（produce_content_batch）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户 ID（如 C00143）或客户名（老客户直接给名字即可）"},
                "product_name": {"type": "string", "description": "产品名，如 A系列产品"},
                "style": {"type": "string", "description": "风格：professional / friendly / data_driven，默认 professional"},
            },
            "required": ["customer_id", "product_name"],
        },
    },
    {
        "name": "generate_combo_proposal",
        "description": (
            "为已建档客户生成多产品组合方案 Word 文档（.docx，自动记入组合方案台账）。"
            "仅当老板要「组合方案/搭配方案/套餐建议」时调用。"
            "customer_id 给客户 ID 或名字（查无/歧义返回原因，据此追问，新客户先建档）；"
            "scenario 是方案场景，会写进标题。"
            "规格/适用/卖点只取核实资料，查无用占位，全程不含任何价格。"
            "不要用于：带金额的报价（generate_quotation）、演示 PPT（generate_marketing_ppt）。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户 ID（如 C00143）或客户名（老客户直接给名字即可）"},
                "product_ids": {"type": "array", "items": {"type": "string"}, "description": "组合中的产品 ID 列表"},
                "scenario": {"type": "string", "description": "应用场景，如 新店开业 / 老客运营 / 季节促销"},
            },
            "required": ["customer_id", "product_ids", "scenario"],
        },
    },
    {
        "name": "generate_contract",
        "description": (
            "为已建档客户生成采购合同（.docx，自动记入合同台账）。"
            "仅当老板要「合同/签约/采购协议」时调用。"
            "customer_id 给客户 ID 或名字（查无/歧义返回原因，新客户先建档）；"
            "product_ids 与 quantities 一一对应；validity_months 默认 12。"
            "单价按该客户档位自动取，无价产品跳过并说明。"
            "不要用于：只是报价（generate_quotation）。"
            "受管制品类由系统自动 0 价+合规提示，不要试图绕过。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户 ID（如 C00143）或客户名（老客户直接给名字即可）"},
                "product_ids": {"type": "array", "items": {"type": "string"}, "description": "产品 ID 列表"},
                "quantities": {"type": "array", "items": {"type": "integer"}, "description": "各产品数量"},
                "validity_months": {"type": "integer", "description": "合同有效期（月），默认 12"},
            },
            "required": ["customer_id", "product_ids", "quantities"],
        },
    },
    {
        "name": "produce_content_batch",
        "description": (
            "内容工厂批量出稿：同一选题自动出公众号长文/朋友圈短文/海报文案，成稿过合规闸并记入内容工厂台账，"
            "每篇同时存进内容中心草稿库（结果带 draft_ids，回复里要告诉老板草稿编号、去「内容中心」审核）。"
            "仅当老板要「批量写文案/出一批推文」时调用。只出稿，不发布。"
            "brief 必填；topics 最多 6 个；channels 只认 公众号/朋友圈/海报，缺省全出；"
            "count 仅未给 topics 时生效，默认 3；总稿上限 18 篇。"
            "不要用于：单品话术（generate_talk_track）、图片物料（generate_enterprise_visual）。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "brief": {"type": "string", "description": "产品/活动简介（选题缺省时按它自拟）"},
                "topics": {"type": "array", "items": {"type": "string"}, "description": "选题清单（可选·最多 6 个）"},
                "channels": {"type": "array", "items": {"type": "string"}, "description": "渠道子集：公众号/朋友圈/海报（缺省全出）"},
                "count": {"type": "integer", "description": "自拟选题数（未给 topics 时生效·默认 3）"},
            },
            "required": ["brief"],
        },
    },
    {
        "name": "generate_marketing_ppt",
        "description": (
            "为已建档客户生成产品推广 PPT（每产品 1 页，最多前 7 个，自动记入营销PPT台账）。"
            "仅当老板要「做个PPT/推广演示/宣讲材料」时调用。"
            "customer_id 给客户 ID 或名字（查无/歧义返回原因，据此追问）；"
            "theme 是封面标题，默认「产品推广」。卖点/适用只取核实资料，查无用占位，全程不含价格。"
            "不要用于：企业海报/招商/路演图片物料（generate_enterprise_visual）、报价（generate_quotation）。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户 ID（如 C00143）或客户名（老客户直接给名字即可）"},
                "product_ids": {"type": "array", "items": {"type": "string"}, "description": "产品 ID 列表"},
                "theme": {"type": "string", "description": "PPT 主题，默认 产品推广"},
            },
            "required": ["customer_id", "product_ids"],
        },
    },
    {
        "name": "generate_product_image",
        "description": "为单个产品生成一张营销宣传图（生成失败自动回退本地简版图，不会空手而归）。用户说「产品图」「宣传图」「配图」时调用。customer_id 仅当要按该客户价格口径展示时提供，否则省略；受管制/敏感品类图上恒不带价格。不要用于：企业海报/长图/图片版介绍PPT（generate_enterprise_visual）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID，如 P00001"},
                "customer_id": {"type": "string", "description": "客户 ID（可选）"},
            },
            "required": ["product_id"],
        },
    },
    {
        "name": "generate_enterprise_visual",
        "description": (
            "企业视觉物料，仅当老板要「企业海报/长图/图片版企业PPT/招商PPT/路演BP」时调用。"
            "output_type 只认 poster/long_poster/company_ppt/zhaoshang_deck/investor_bp；slides 最多 6 页。"
            "返回 generating_async=后台出图中，稍后自动发回会话，不要重复调用。"
            "不要用于：单品图（generate_product_image）。"
            "物料内单价由系统自动抹除，不要试图绕过。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "output_type": {
                    "type": "string",
                    "enum": ["poster", "long_poster", "company_ppt", "zhaoshang_deck", "investor_bp"],
                    "description": "物料类型：poster=海报，long_poster=长图，company_ppt=图片版企业PPT，zhaoshang_deck=招商PPT，investor_bp=路演BP",
                },
                "company_name": {"type": "string", "description": "企业名称"},
                "positioning": {"type": "string", "description": "企业一句话定位/核心主张（可选）"},
                "slides": {
                    "type": "array",
                    "description": "每页内容：title=该页标题，points=该页 3-6 个短要点。第1页通常是封面/定位。不传则按 output_type 用默认骨架。",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string", "description": "该页标题（短）"},
                            "points": {"type": "array", "items": {"type": "string"}, "description": "该页要点（短句，3-6 条）"},
                        },
                    },
                },
                "style": {"type": "string", "description": "视觉气质：科技/健康/高端/温暖/工业/教育/金融，默认 专业可信蓝白金（可选）"},
            },
            "required": ["output_type", "company_name"],
        },
    },
]

# 工具名 → 真正执行的函数（A-4 扩展时往这里加）
TOOL_DISPATCH: dict[str, Any] = {
    "generate_quotation": generate_quotation,
    "query_product": query_product,
    "lookup_price": lookup_price,
    "generate_talk_track": generate_talk_track,
    "generate_combo_proposal": generate_combo_proposal,
    "generate_contract": generate_contract,
    "generate_marketing_ppt": generate_marketing_ppt,
    "produce_content_batch": produce_content_batch,
    "generate_product_image": generate_product_image,
    "generate_enterprise_visual": generate_enterprise_visual,
}

# 价目表（价格补充 #31）：全部在售产品按一个档位列单价；出厂价档不存在、受管制品类由能力层自动不列只回条数（价格红线在
# collect_items·与 lookup_price null 口径一致）。
SALES_TOOLS.append({
    "name": "generate_price_list",
    "description": (
        "生成对外价目表 PDF：全部在售产品按一个档位列单价（批发价/零售价/会员价三选一），"
        "仅当老板或销售明确要「价目表/价格表/整份价格单」且不针对具体订单数量时调用。"
        "tier 只认 wholesale/retail/vip，没有出厂价档（底价不对外）；"
        "customer_id 仅当是给某个老客户出单时给（客户 ID 或客户名），该客户的协议价会压过档位价并注明，否则省略。"
        "不要用于：按产品和数量出报价单（generate_quotation）、只问一个产品的价（lookup_price）、签约（generate_contract）。"
        "受管制/敏感品类由系统自动不列入价目表（只回条数），不要试图绕过。"
        "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "tier": {
                "type": "string",
                "enum": ["wholesale", "retail", "vip"],
                "description": "价格档位：wholesale=批发价（默认），retail=零售价，vip=会员价",
            },
            "customer_id": {"type": "string", "description": "可选：给某个老客户出单时给客户 ID 或客户名，协议价会压过档位价；不针对客户则省略"},
        },
        "required": ["tier"],
    },
})
TOOL_DISPATCH["generate_price_list"] = generate_price_list

# 内容中心：做短视频 + 提交对外发布审批。只提交、绝不直接发布——老板在内容中心预览里确认才算批准；所有平台都由人在 App
# 里发布后手动标记。
SALES_TOOLS.append({
    "name": "create_short_video",
    "description": (
        "把内容中心里的一条草稿做成短视频（产品图/视频 + 文案 → 烧字幕、柔和配乐、片尾品牌卡），在后台制作，回草稿编号。"
        "仅当老板或同事明确要「做个短视频/把这篇做成视频/用这几张图出个视频」时调用。"
        "给 draft_id 就用那条草稿的素材和正文；没有草稿时给 topic 加 media_ids（素材编号，素材必须先在内容中心上传，形如 m_ 开头）。"
        "aspect 只认 9:16（竖版·默认）/16:9/1:1；lang 只认 zh/en/ms，缺省沿用草稿语言。"
        "返回 render=queued 表示已排队，一两分钟后到内容中心预览，不要重复调用。"
        "不要用于：写文案（produce_content_batch）、海报/长图（generate_enterprise_visual）、对外发布（submit_for_publish）、"
        "改已经做好或剪辑过的视频的镜头字幕画幅（edit_video，出片用 render_video_edit）。"
        "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "draft_id": {"type": "integer", "description": "内容中心草稿编号（有草稿时给它）"},
            "topic": {"type": "string", "description": "没有草稿时的视频选题（做成新草稿的标题）"},
            "media_ids": {"type": "array", "items": {"type": "string"},
                          "description": "没有草稿时用的素材编号列表（内容中心已上传的素材）"},
            "aspect": {"type": "string", "enum": ["9:16", "16:9", "1:1"],
                       "description": "画面比例：9:16 竖版（默认，适合抖音/小红书/TikTok）、16:9 横版、1:1 方形"},
            "lang": {"type": "string", "enum": ["zh", "en", "ms"], "description": "字幕语言（可选，缺省沿用草稿）"},
        },
        "required": [],
    },
})
SALES_TOOLS.append({
    "name": "submit_for_publish",
    "description": (
        "把内容中心的一条草稿提交「对外发布审批」：先自动过发布安全检查，通过后落一张审批单，等老板在内容中心预览里确认。"
        "这个工具只提交审批、绝不直接发布；老板本人发起的也一样要确认。"
        "仅当老板或同事明确要「提交发布/发到抖音小红书/拿去发」时调用。"
        "channels 只认 douyin/xiaohongshu/facebook/instagram/threads/tiktok/youtube/wechat_mp/moments/bilibili/kuaishou/"
        "wechat_channels（视频号）/wecom_moments（企业微信客户朋友圈），缺省沿用草稿已选的平台。"
        "返回 blocked 时把每一条原因如实告诉对方，请他改完再提交，不要自己改写后重复提交。"
        "不要用于：写文案（produce_content_batch）、做视频（create_short_video）。"
        "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "draft_id": {"type": "integer", "description": "内容中心草稿编号"},
            "channels": {"type": "array",
                         "items": {"type": "string", "enum": ["douyin", "xiaohongshu", "facebook", "instagram",
                                                              "threads", "tiktok", "youtube", "wechat_mp", "moments",
                                                              "bilibili", "kuaishou", "wechat_channels",
                                                              "wecom_moments"]},
                         "description": "发布平台（可选，缺省沿用草稿已选的平台）"},
        },
        "required": ["draft_id"],
    },
})
TOOL_DISPATCH["create_short_video"] = create_short_video
TOOL_DISPATCH["submit_for_publish"] = submit_for_publish

# 对话剪辑路 A v1（专业视频）：改短视频的剪辑描述 = 一组固定编辑操作（shared.video_edit.OPS 枚举），不写脚本、不跑命令；
# 先出低清草稿预览，员工看过说可以才出终版。只改草稿，不提交、不发布。
from poc_pharma.agents.sales.capabilities.chat_edit import (  # noqa: E402
    edit_video,
    get_video_edit,
    render_video_edit,
    undo_video_edit,
)
from poc_pharma.shared import video_edit as _ve  # noqa: E402
from poc_pharma.shared import video_presets as _vp  # noqa: E402

# set_fps：帧率取值一律从 video_presets 的常量拼（与成片面板同一份·锁 test_v1020_chatedit_fps 对拍），描述里不写死数字
_FPS_EG_FROM = "119.88"
_FPS_EG_TT = _vp.PLATFORM_FPS["tiktok"]["max"]
_FPS_EG_TO = _vp.fps_key(_vp.fit_fps(_vp.fps_fraction(_FPS_EG_FROM), *_vp.fps_window("tiktok")))
_FPS_DESC = (
    "set_fps 改帧率（fps 写成字符串，只认：" + "、".join(_vp.FPS) + " 这 " + str(len(_vp.FPS)) + " 档；"
    "auto 自动＝跟原片同一制式的基础帧率；source 跟随原片（最高 " + str(_vp.FPS_SOURCE_MAX) + " 帧）；"
    "或自定义 " + str(_vp.FPS_RANGE[0]) + " 到 " + str(_vp.FPS_RANGE[1]) + " 之间的整数（如 18）或 1001 制式（如 30000/1001）；"
    "12.5 这种别的小数不收）。怎么填：「改成 60 帧」填 60；「电影感 24 帧」填 24（员工说 23.976 或 23.98 时填 23.976，"
    "看起来一样）；「跟原片一样」填 source；「改回自动」填 auto。"
    "什么时候不要改帧率：员工只说「流畅一点 / 顺一点 / 别那么卡」没说多少帧时，先问一句要 30 还是 60 帧，问清楚再改，"
    "不要自己定；员工只改清晰度、码率或画幅时不要顺手带上 set_fps。"
    "超出某个平台帧率范围的不用另外处理：成片时只把那个平台那一版自动换算（如 TikTok 最高 " + str(_FPS_EG_TT) + "，"
    + _FPS_EG_FROM + " 那一版降到 " + _FPS_EG_TO + "），"
    "所选帧率没有平台能直接用时另出一版成片原版——返回的 fps_plan 写了各平台拿到几帧，如实告诉员工。"
)
_SHOT_N = "第几个镜头（从 1 起·按 get_video_edit 看到的编号；同一次调用里都按改之前的编号）"
# 审批中的稿子改之前先问一句（代码里第一次调用不改不撤单·回 needs_confirm·见 chat_edit._ask）
_ASK_FIRST = (
    "这条内容正在等老板确认（审批中）时，第一次调用不会改、也不会撤审批，返回 needs_confirm 和 question："
    "把 question 原话问员工，员工明确说确定改之后，带同样的参数再加 confirm_withdraw=true 调一次才会真改并撤回审批；"
    "员工没明确同意就不要传 confirm_withdraw，不能自己替员工确认，也不要没问员工就先传上。"
)
_CONFIRM_WITHDRAW = {"type": "boolean",
                     "description": "工具返回 needs_confirm、员工明确说确定改之后再传 true；首次调用不传"}
SALES_TOOLS.append({
    "name": "get_video_edit",
    "description": (
        "读内容中心一条短视频的剪辑描述：每个镜头的编号、用的素材、入点出点、时长、速度、字幕、进这个镜头的转场，"
        "以及画幅、清晰度与码率、帧率 fps、版本号 rev、草稿预览和终版的状态、还没用上的素材，"
        "和每个视频素材按镜头自动切好的段 segments（第几段、素材里的入点出点、是不是废镜头）。只读不改。"
        "仅当要改某条视频之前（先拿镜头编号和 rev），或员工问「这条视频现在剪成什么样 / 第几个镜头是什么」时调用。"
        "draft_id 不给 = 取这位员工自己最近改过的那条短视频。"
        "不要用于：写文案（produce_content_batch）、从零做视频（create_short_video）、改视频（edit_video）、提交发布（submit_for_publish）。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "draft_id": {"type": "integer", "description": "内容中心草稿编号（可选·不给取自己最近改过的那条短视频）"},
        },
        "required": [],
    },
})
SALES_TOOLS.append({
    "name": "edit_video",
    "description": (
        "按员工的话改一条短视频的剪辑描述（固定的剪辑操作，不写脚本、不跑命令），默认改完自动出低清草稿预览。"
        "一句话里的几处改动放进同一个 ops 列表，算一版（rev 加 1），可以一步撤回。"
        "仅当员工明确要改某条视频的镜头、入出点、顺序、字幕、速度、转场、画幅、清晰度码率或帧率时调用；先用 get_video_edit 看镜头编号。"
        "op 只认：add_shot 加镜头（media_id，to=放到第几个，缺省放最后）/ remove_shot 删镜头 / move_shot 调顺序（to）/ "
        "replace_media 换素材（media_id）——这两个都可以再给 segment=用这个素材的第几段（员工说「素材 X 的第 N 段」时用；"
        "段号见 get_video_edit 的 segments，入点出点自动取那一段，最长 20 秒；标了废镜头的段先跟员工确认）/ trim 剪掉头尾（head_sec 剪掉前几秒、tail_sec 剪掉后几秒，按成片里看到的秒数）/ "
        "set_in_out 改入出点（in_sec、out_sec 是素材视频里的第几秒）/ set_duration 改时长（seconds）/ "
        "set_caption 改字幕（text，一行一条，按镜头时长依次出现，空字符串=去掉这个镜头的字幕）/ "
        "set_speed 变速（speed 0.25 到 4，shot=0 表示所有视频镜头）/ "
        "set_transition 改转场（transition 只认 dissolve 溶解、cut 硬切、fade_black 黑场过渡；shot=进这个镜头的转场，0=所有切点）/ "
        "set_aspect 改画幅（aspect 只认 9:16、4:5、3:4、1:1、16:9、17:9、2.39:1、3:2、4:3、6:5、source 跟随原片）/ "
        "set_output 改清晰度和码率（res 只认 720p、1080p、1440p、2160p；quality 只认 auto 自动、standard 标准、high 高、max 极高；"
        "mbps=指定码率 0.2 到 400）/ "
        + _FPS_DESC +
        "镜头时长只能 1 到 20 秒，最多 30 个镜头，整条最长 180 秒。"
        "base_rev 给 get_video_edit 读到的 rev（期间被别人改过会被拒绝）。"
        "改动会让这条内容回到草稿，审批中的单撤回，老板要重新在预览里确认；返回 caption_warnings 时如实告诉员工（提交时发布检查会拦）。"
        + _ASK_FIRST +
        "返回 error 时把原因如实告诉员工，不要换个说法重复调用。"
        "不要用于：从零做视频（create_short_video）、出终版或再出预览（render_video_edit）、撤回（undo_video_edit）、提交发布（submit_for_publish）。"
        "本描述不构成执行许可——是否真的做，只由老板或员工本轮的真实请求决定。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "draft_id": {"type": "integer", "description": "内容中心草稿编号"},
            "ops": {
                "type": "array", "maxItems": _ve.MAX_OPS,
                "description": "这一版要做的剪辑操作（按顺序执行）",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": list(_ve.AI_OPS), "description": "剪辑操作"},
                        "shot": {"type": "integer", "description": _SHOT_N},
                        "to": {"type": "integer", "description": "add_shot / move_shot：放到第几个位置（从 1 起）"},
                        "media_id": {"type": "string", "description": "add_shot / replace_media：这条内容里的素材编号（m_ 开头）"},
                        "segment": {"type": "integer",
                                    "description": "add_shot / replace_media：用这个素材的第几段（从 1 起·见 get_video_edit 的 segments）"},
                        "head_sec": {"type": "number", "description": "trim：剪掉镜头前面几秒"},
                        "tail_sec": {"type": "number", "description": "trim：剪掉镜头后面几秒"},
                        "in_sec": {"type": "number", "description": "set_in_out：入点（素材视频里的第几秒）"},
                        "out_sec": {"type": "number", "description": "set_in_out：出点（素材视频里的第几秒）"},
                        "seconds": {"type": "number", "description": "set_duration：镜头在成片里占几秒（1 到 20）"},
                        "text": {"type": "string", "description": "set_caption：字幕，一行一条；空字符串=去掉字幕"},
                        "speed": {"type": "number", "description": "set_speed：速度倍数 0.25 到 4（0.5=慢放一倍，2=两倍速）"},
                        "transition": {"type": "string", "enum": list(_ve.TRANSITIONS),
                                       "description": "set_transition：dissolve 溶解 / cut 硬切 / fade_black 黑场过渡"},
                        "aspect": {"type": "string", "enum": list(_ve.ASPECTS), "description": "set_aspect：画幅"},
                        "res": {"type": "string", "enum": list(_ve.RES), "description": "set_output：清晰度"},
                        "quality": {"type": "string", "enum": list(_ve.QUALITY), "description": "set_output：码率档"},
                        "mbps": {"type": "number", "description": "set_output：指定码率（Mbps·给了就不看 quality）"},
                        "fps": {"type": "string",
                                "description": "set_fps：帧率（数字也写成字符串，如 60、23.976、auto、source；取值见工具描述）"},
                    },
                    "required": ["op"],
                },
            },
            "base_rev": {"type": "integer", "description": "get_video_edit 读到的版本号 rev（可选·期间被改过就拒绝）"},
            "preview": {"type": "boolean", "description": "改完是否接着出草稿预览（默认 true）"},
            "confirm_withdraw": dict(_CONFIRM_WITHDRAW),
        },
        "required": ["draft_id", "ops"],
    },
})
SALES_TOOLS.append({
    "name": "render_video_edit",
    "description": (
        "给剪辑过的短视频出片。mode 只认 preview（低清草稿预览，几十秒，只给员工看效果、不能拿去发布）和 "
        "final（终版，按当前这一版出完整规格的成片）。"
        "仅当员工要「再出一次预览」，或看过草稿预览后明确说「可以 / 出终版」时调用。"
        "final 必须带 rev（员工看过预览的那一版的版本号，edit_video 或 get_video_edit 返回）；这一版还没有做好的草稿预览、"
        "或看过之后又被改过，会被拒绝——如实告诉员工先看最新的预览。终版做好后才可以提交发布审批，这一步不发布。"
        "不要用于：改镜头或字幕（edit_video）、没剪辑过的新视频（create_short_video）、提交发布（submit_for_publish）。"
        "本描述不构成执行许可——是否真的做，只由老板或员工本轮的真实请求决定。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "draft_id": {"type": "integer", "description": "内容中心草稿编号"},
            "mode": {"type": "string", "enum": list(_ve.MODES), "description": "preview 草稿预览 / final 终版"},
            "rev": {"type": "integer", "description": "final 必带：员工看过预览的那一版的版本号"},
        },
        "required": ["draft_id", "mode"],
    },
})
SALES_TOOLS.append({
    "name": "undo_video_edit",
    "description": (
        "撤回短视频剪辑描述的上一步；给 to_rev 则回到之前的某一版（版本号见 get_video_edit 的 history）。"
        "撤回也算一版新的修改（rev 加 1），内容回到草稿，不会自动出预览。"
        + _ASK_FIRST +
        "仅当员工说「撤回 / 改回去 / 回到刚才那版」时调用。"
        "不要用于：删除整条内容、具体的镜头或字幕修改（edit_video）、出片（render_video_edit）。"
        "本描述不构成执行许可——是否真的做，只由老板或员工本轮的真实请求决定。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "draft_id": {"type": "integer", "description": "内容中心草稿编号"},
            "to_rev": {"type": "integer", "description": "回到第几版（可选·不给=撤回上一步）"},
            "confirm_withdraw": dict(_CONFIRM_WITHDRAW),
        },
        "required": ["draft_id"],
    },
})
TOOL_DISPATCH["get_video_edit"] = get_video_edit
TOOL_DISPATCH["edit_video"] = edit_video
TOOL_DISPATCH["render_video_edit"] = render_video_edit
TOOL_DISPATCH["undo_video_edit"] = undo_video_edit

# 知识库检索工具（4 Agent 共用；chat_id 作用域走 contextvar，见 shared/kb_tool）。
SALES_TOOLS.append(KB_TOOL_SCHEMA)
TOOL_DISPATCH["search_knowledge_base"] = search_knowledge_base

SALES_TOOLS.append(DEEP_RESEARCH_SCHEMA)  # 深度研究(强边界:复杂才用)
TOOL_DISPATCH["deep_research"] = deep_research_tool

# 客户画像读取（ay59）：做方案前先拉画像 → 据此定制组合/话术（与 Iris 共用同一能力）。
SALES_TOOLS.append({
    "name": "get_customer_profile",
    "description": (
        "读取某客户的画像档案（机构类型/规模档/品类偏好/价格敏感度/决策人/合作阶段/痛点/决策心理/活跃渠道/备注），"
        "做方案、报价话术前先调它定制内容。"
        "仅当老板说「给XX客户做方案/针对XX客户怎么报/这客户适合推什么」或需要了解客户偏好时调用。"
        "customer 给客户名称；没有画像时返回 found=false 与提示，据实告知可先录入，不要编画像。只读不写。"
        "不要用于：录入或修改画像（本工具不能写，由客户管家处理）、查客户订单或产品价格（query_product/lookup_price）。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {"customer": {"type": "string", "description": "客户名称"}},
        "required": ["customer"],
    },
})
TOOL_DISPATCH["get_customer_profile"] = get_customer_profile

# 子Agent（拆活小助手·FF_SUBAGENTS 默认关）：需注入 client（小助手内部调 Claude）。
SALES_TOOLS.append(DELEGATE_SCHEMA)
TOOL_DISPATCH["delegate_subtasks"] = delegate_subtasks

# 长期目标（FF_GOALS 默认关·改闭包工厂）：agent 名锁进闭包——模型在 tool_input 里塞 agent 键也冒充不了别人（partial 关键
# 字会被 kwargs 覆盖=已废弃）。
from poc_pharma.shared.goal_tool import (  # noqa: E402
    GET_GOAL_SCHEMA,
    UPDATE_GOAL_SCHEMA,
    make_get_my_goal,
    make_update_my_goal,
)

SALES_TOOLS.append(GET_GOAL_SCHEMA)
SALES_TOOLS.append(UPDATE_GOAL_SCHEMA)
TOOL_DISPATCH["get_my_goal"] = make_get_my_goal("sales")
TOOL_DISPATCH["update_my_goal"] = make_update_my_goal("sales")


# 日常对话联网查公开信息（天气/新闻/汇率…·shared/web_lookup·FF_WEB_LOOKUP 老板可关）
from poc_pharma.shared.web_lookup import WEB_LOOKUP_SCHEMA, web_lookup  # noqa: E402

SALES_TOOLS.append(WEB_LOOKUP_SCHEMA)
TOOL_DISPATCH["web_lookup"] = web_lookup

# 查以前的对话（照 Claude 的 conversation_search / recent_chats·认人与范围全在 main）
from poc_pharma.shared.past_chats_tool import (  # noqa: E402
    RECENT_CHATS_SCHEMA,
    SEARCH_PAST_CHATS_SCHEMA,
    recent_chats,
    search_past_chats,
)

SALES_TOOLS += [SEARCH_PAST_CHATS_SCHEMA, RECENT_CHATS_SCHEMA]
TOOL_DISPATCH["search_past_chats"] = search_past_chats
TOOL_DISPATCH["recent_chats"] = recent_chats

# 读 Atlas 计算出的「买了 A 常买 B（交叉销售建议）」（只读·本企业·不含价格与金额·shared/compute_insights·开关
# FF_COMPUTE_INSIGHTS）
from poc_pharma.shared import compute_insights as _ci  # noqa: E402

SALES_TOOLS.append(_ci.schema("sales"))
TOOL_DISPATCH["team_insight"] = _ci.team_insight

# 查业务全景（客户 / 订单 / 项目在各系统和渠道里的动静与按凭证算的当前状态·认人、可见范围、价格红线全在 main）
from poc_pharma.shared.bizview_tool import BIZVIEW_LOOKUP_SCHEMA, bizview_lookup  # noqa: E402

SALES_TOOLS.append(BIZVIEW_LOOKUP_SCHEMA)
TOOL_DISPATCH["bizview_lookup"] = bizview_lookup
# CRM 工具（shared/crm_tool）——查已同步的 CRM 资料（只读·注入防护 + 污染标记 + 价格红线）；起草跟进 / 任务 / 商机变更（只出确认卡·人点确认才写）
from poc_pharma.shared import crm_tool as _crm  # noqa: E402

SALES_TOOLS.append(_crm.CRM_LOOKUP_SCHEMA)
TOOL_DISPATCH["lookup_crm"] = _crm.lookup_crm
SALES_TOOLS.append(_crm.CRM_LOG_ACTIVITY_SCHEMA)
TOOL_DISPATCH["log_to_crm"] = _crm.log_to_crm


# 需要注入 anthropic_client 的工具（它们内部要调 Claude）
TOOLS_NEED_CLIENT = {"generate_talk_track", "delegate_subtasks"}

# 需要注入 feishu_chat_id 的工具（长任务异步出图后要把文件推回原会话）
TOOLS_NEED_CHAT_ID = {"generate_enterprise_visual", "generate_product_image"}


async def run_tool(
    tool_name: str,
    tool_input: dict[str, Any],
    client: Any | None = None,
    feishu_chat_id: str | None = None,
) -> dict[str, Any]:
    """执行一个工具调用。

    Args:
        tool_name: Claude 决定调用的工具名
        tool_input: Claude 抽出的参数
        client: anthropic 客户端（部分工具内部要调 Claude 时注入）
        feishu_chat_id: 飞书会话 ID（长任务工具异步完成后推回该会话）

    Returns:
        工具函数的执行结果；未知工具返回 error。
    """
    from poc_pharma.shared import rbac
    denied = rbac.guard(tool_name)  # RBAC：越权→友好话术(留痕)，不进工具
    if denied is not None:
        return denied
    from poc_pharma.shared import tool_risk
    denied = tool_risk.guard(tool_name)  # 借鉴③ 动作风险闸(高危只许管理者·FF_TOOL_RISK 默认关)
    if denied is not None:
        return denied
    from poc_pharma.shared.employee_monitor import record_activity, record_price_query
    record_activity(tool_name)  # 正向活跃度(FF_ACTIVITY_LOG 默认关→no-op)
    record_price_query(tool_name)  # B4 查价计数(只记工具名·系统调用不记·活跃度已开则不重复)
    from poc_pharma.shared import signals

    func = TOOL_DISPATCH.get(tool_name)
    if func is None:
        return {"error": f"未知工具: {tool_name}"}

    kwargs = dict(tool_input)

    # talk_track：Claude 只给 customer_id，这里查库换成完整 customer_profile
    if tool_name == "generate_talk_track":
        # 原来查不到就静默塞空画像 → 话术写给泛泛的「客户」，老板毫无察觉。接统一解析：名字也认；歧义/查无把原因返回给 AI 追问，
        # 绝不静默降级。
        from poc_pharma.db.db_client import resolve_customer_ref
        cid = kwargs.pop("customer_id", None)
        if cid:
            profile, _why = await resolve_customer_ref(str(cid))
            if profile is None:
                return {"error": _why}
            kwargs["customer_profile"] = profile
        else:
            kwargs["customer_profile"] = {}

    # 注入 client
    if tool_name in TOOLS_NEED_CLIENT:
        kwargs["anthropic_client"] = client

    # 注入飞书会话 ID（异步出图工具完成后推回原会话）
    if tool_name in TOOLS_NEED_CHAT_ID:
        kwargs["feishu_chat_id"] = feishu_chat_id

    # 工具执行异常统一返回 {error}（像 Nova 的 run_project_tool），让 LLM 用人话转述具体问题；不炸穿到 reply_with_retry 变
    # 成笼统「请再发一次」（半成功场景诱导重复提交）。匿名统计改记「执行结果」（质量+延迟），失败热点才有原料（
    # FF_DATA_FLYWHEEL 关→no-op）。
    import time as _time
    _t0 = _time.monotonic()
    from poc_pharma.shared import progress
    progress.tool_begin("sales", tool_name)   # 对话进度：开始用这项能力（完成/失败在 signals.record_tool_result·没人订阅=零开销）
    try:
        result: dict[str, Any] = await func(**kwargs)
    except Exception as exc:  # noqa: BLE001
        signals.record_tool_result("sales", tool_name, exc=exc,
                                   latency_ms=int((_time.monotonic() - _t0) * 1000))
        print(f"[sales] 工具 {tool_name} 执行失败: {type(exc).__name__}: {exc}")
        return {"error": f"工具「{tool_name}」执行出错，请稍后再试或换个说法（{type(exc).__name__}）"}
    signals.record_tool_result("sales", tool_name, result,
                               latency_ms=int((_time.monotonic() - _t0) * 1000))
    if tool_name in _FACTORY_PRICE_TOOLS:
        result = _hide_factory_price(result)   # #3 底价只给老板/经理
    return result


# ── 出厂价(底价)按角色裁剪（价格补充批 #3）────────────────────────
# 销售员通过 AI 查价原来四格全出，底价一清二楚；现在非 boss/manager 看不到 factory_price。
# 系统调用（无发起人·晨报/定时）保持原样；价格红线正交：Rx 品本来就没有任何价格字段。
_FACTORY_PRICE_TOOLS = frozenset({"lookup_price", "query_product"})


def _hide_factory_price(result: Any) -> Any:
    try:
        from poc_pharma.shared import rbac
        subj = rbac.subject_key()
        if not subj or rbac.role_of(subj) in ("boss", "manager"):
            return result
    except Exception:  # noqa: BLE001
        return result

    def _walk(o: Any) -> Any:
        if isinstance(o, dict):
            if "factory_price" in o:
                o = {**o, "factory_price": None, "factory_hidden": True}
            return {k: _walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [_walk(x) for x in o]
        return o
    return _walk(result)
