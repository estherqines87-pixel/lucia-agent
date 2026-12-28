"""模型注册表 + 按企业/Agent 选模型 + 多供应商接入。

规则：**每企业/每 Agent 用哪个真实模型由厂商后台指定，顾客完全看不到**。模型池含Claude(Opus/Sonnet/Haiku) + DeepSeek +
千问 + ChatGPT + Gemini + 智谱GLM + 豆包 + Grok 等**市面主流全模型**。

多供应商接入（最小侵入·零每家代码）：
- **Anthropic 走原生**（AsyncAnthropic·行为与从前完全一致）。
- **其余全是 OpenAI 兼容接口** → 统一走 `shared/llm_openai_adapter`（把 Anthropic 风格的
  system/messages/tools 翻成 OpenAI 格式调用、再把响应翻回 Anthropic 风格）。加一个模型 =
  本表加一行（provider + model_id + base_url + key_env），不用改 Agent、不用改适配器。
- **按 key 自动点亮**：某供应商的 key 在 .env 里配了 → 该供应商的模型 available=True 可指派；
  没配 → available=False（列出但不可选）。Anthropic 视为始终可用。

接入点：/ask 入口(service_base)按 operator→企业→模型 解析出真实 model_id 写进 contextvar
`current_model`；各 Agent messages.create 经 llm_fallback 单一咽喉，按 model 的 provider 分流到
原生 Anthropic 或 OpenAI 适配器。价格红线(filter_rx_price)在输出层、与用哪个模型无关——换模型不影响 Rx 0 价。
"""
from __future__ import annotations

import contextvars
import os
import re
from typing import Any

from poc_pharma.shared import brain_tiers as _bt

# /ask 入口设置；Agent messages.create 读取。空=用各 Agent 自带默认(self.model / AGENT_MODEL)。
current_model: contextvars.ContextVar[str] = contextvars.ContextVar("current_model_id", default="")

# 供应商接入配置：key_env=该家 API key 的环境变量名；base_url=OpenAI 兼容端点（env 可覆盖
# <PROVIDER>_BASE_URL）。anthropic 走原生不用 base_url。所有端点均为各家官方 OpenAI 兼容地址。
_PROVIDERS: dict[str, dict[str, str]] = {
    _bt.PROVIDER_A: {"key_env": "ANTHROPIC_API_KEY", "base_url": ""},
    "deepseek":  {"key_env": "DEEPSEEK_API_KEY",  "base_url": "https://api.deepseek.com/v1"},
    "qwen":      {"key_env": "DASHSCOPE_API_KEY", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1"},
    # 对话模型这一行（服务方后台给企业指派这一类型号时用）：`OPENAI_BASE_URL` 写了就用它；没写 → 中央沿用升级前的默认地址
    # （只放在中央才有的 gateway/central_defaults 里·客户镜像出厂时剥掉），客户机上是官方地址。见 _openai_chat_base。
    "openai":    {"key_env": "OPENAI_API_KEY",    "base_url": ""},
    "google":    {"key_env": "GEMINI_API_KEY",    "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/"},
    "zhipu":     {"key_env": "ZHIPU_API_KEY",     "base_url": "https://open.bigmodel.cn/api/paas/v4"},
    "doubao":    {"key_env": "ARK_API_KEY",       "base_url": "https://ark.cn-beijing.volces.com/api/v3"},
    "xai":       {"key_env": "XAI_API_KEY",       "base_url": "https://api.x.ai/v1"},
}

_OPENAI_OFFICIAL = "https://api.openai.com/v1"


def _openai_chat_base() -> str:
    """对话模型多供应商表里 openai 兼容那一行的地址：没写 `OPENAI_BASE_URL` = 官方地址。"""
    if "OPENAI_BASE_URL" in os.environ:
        return os.environ["OPENAI_BASE_URL"]
    from poc_pharma.shared import edition
    if edition.is_community():
        return _OPENAI_OFFICIAL
    return _OPENAI_OFFICIAL


_PROVIDERS["openai"]["base_url"] = _openai_chat_base()

# ── 生成图片的供应方（B「改直连官方」+「谁的生图能力最强就用谁的」）──
# 一行一个供应方：官方地址（base_url）/ 覆盖地址的环境变量（base_env）/ 钥匙的环境变量（key_env）/ 默认型号（model）/
# 接口形状（api·现在只有 openai_images 一种：POST {base_url}/images/generations）。默认 = 官方直连。
# 以后换更强的供应方：这里加一行 + generators/ai_image 里补那种接口形状的调用，再把 `IMAGE_PROVIDER` 指过去——调用方不用改。
# 本次**没有**接新的供应方（表里只有这一行）。地址一律写各家官方地址，不写任何第三方转发地址。
# 生图用**自己的**地址与钥匙变量（`IMAGE_BASE_URL` / `IMAGE_API_KEY`），不再和对话模型那一行共用——两边可以各连各的（比
# 如对话照旧、生图用官方钥匙直连官方）。没写自己的钥匙时沿用原来共用的那一把（legacy_key_env），这时原来共用的地址变量
# 写了也照旧认（legacy_base_env·与 D5 行为逐字节一致）；写了自己的钥匙就只认自己的地址变量或官方地址。
IMAGE_PROVIDERS: dict[str, dict[str, str]] = {
    "openai": {"base_url": _OPENAI_OFFICIAL, "base_env": "IMAGE_BASE_URL", "key_env": "IMAGE_API_KEY",
               "model": "gpt-image-2", "api": "openai_images",
               "legacy_base_env": "OPENAI_BASE_URL", "legacy_key_env": "OPENAI_API_KEY"},
}
IMAGE_PROVIDER_DEFAULT = "openai"


def image_provider_name() -> str:
    """当前生图供应方（env `IMAGE_PROVIDER`·只认登记表里的名字；没写 / 不认识 → 默认）。"""
    name = (os.getenv("IMAGE_PROVIDER") or "").strip().lower()
    return name if name in IMAGE_PROVIDERS else IMAGE_PROVIDER_DEFAULT


def image_endpoint() -> dict[str, str]:
    """生图调用要用的那一套：{provider, base_url, key_env, model, api}。
    地址：该供应方 base_env 指的环境变量有值就用它（覆盖），否则官方地址；型号：`IMAGE_MODEL` 有值就用它。每次调用现读。"""
    name = image_provider_name()
    p = IMAGE_PROVIDERS[name]
    own_key = bool((os.getenv(p["key_env"]) or "").strip())
    legacy_key, legacy_base = p.get("legacy_key_env", ""), p.get("legacy_base_env", "")
    key_env = p["key_env"] if own_key or not legacy_key else legacy_key
    base = (os.getenv(p["base_env"]) or "").strip()
    if not base and not own_key and legacy_base:
        base = (os.getenv(legacy_base) or "").strip()
    model = (os.getenv("IMAGE_MODEL") or "").strip() or p["model"]
    return {"provider": name, "base_url": base or p["base_url"], "key_env": key_env, "model": model, "api": p["api"]}


def image_available() -> bool:
    """配了当前生图供应方的钥匙才真出图；没配 → 调用方回退本机绘制（不出本服务器·不计费）。"""
    return bool((os.getenv(image_endpoint()["key_env"]) or "").strip())


# 模型池（顾客永远看不到任何模型信息·name 仅厂商后台自己看）。available 不写死=按 key 动态点亮。
MODELS: list[dict[str, Any]] = [
    {"key": "opus",     "name": "Opus 4.8（旗舰）",   "provider": _bt.PROVIDER_A, "model_id": _bt.MAX},
    # 新一代旗舰（升级准备）：只加不换——opus 键仍是 4.8；服务方后台给企业指派 opus55 = 单企业灰度，全局切换走 AGENT_MODEL。
    # 请求体差异由 shared/model_compat 适配（客户端 + 网关两侧）。
    {"key": "opus55",   "name": "Opus 5.5（新旗舰）", "provider": _bt.PROVIDER_A, "model_id": _bt.MAX55},
    {"key": "sonnet",   "name": "Sonnet 4.6（均衡）", "provider": _bt.PROVIDER_A, "model_id": _bt.STD},
    {"key": "haiku",    "name": "Haiku 4.5（高速）",  "provider": _bt.PROVIDER_A, "model_id": _bt.LITE},
    {"key": "deepseek", "name": "DeepSeek",          "provider": "deepseek",  "model_id": "deepseek-chat"},
    {"key": "qwen",     "name": "千问 Qwen-Max",     "provider": "qwen",      "model_id": "qwen-max"},
    {"key": "chatgpt",  "name": "ChatGPT（GPT-5）",  "provider": "openai",    "model_id": "gpt-5"},
    {"key": "gemini",   "name": "Gemini 2.5 Pro",    "provider": "google",    "model_id": "gemini-2.5-pro"},
    {"key": "glm",      "name": "智谱 GLM",          "provider": "zhipu",     "model_id": "glm-4.6"},
    {"key": "doubao",   "name": "豆包 Doubao",       "provider": "doubao",    "model_id": "doubao-pro-32k"},
    {"key": "grok",     "name": "Grok",              "provider": "xai",       "model_id": "grok-4"},
]

_BY_KEY = {m["key"]: m for m in MODELS}

# 每模型真实成本（USD / 百万 token）：输入 / 输出 / 缓存读 —— 按模型算积分的基础。公开价为准·未知用占位；env 可逐项覆盖：
# MODEL_COST_<FAM>_IN / _OUT / _CACHE（FAM 大写）。Opus 按版本分三档（官方价·WebFetch 核对）：同叫 Opus，4/4.1 与 4.5
# 起差三倍——不能再「名字带 opus 就一个价」。
_COST: dict[str, dict[str, float]] = {
    # Opus 4.5 / 4.6 / 4.7 / 4.8 / 5：输入 $5 / 输出 $25 / 缓存读 $0.50 / 5 分钟缓存写 $6.25（=输入×1.25）。
    # 现役 4.8 原来记的是 15/75/1.5（老 Opus 4 的价·换模型时没跟着改）=客户按真实成本约 4.2 倍在付。
    "opus":     {"in": 5.0,  "out": 25.0, "cache": 0.5},
    # Opus 4 / 4.1（官方已退役·Bedrock/Google Cloud 仍可调）：输入 $15 / 输出 $75 / 缓存读 $1.50 /
    # 5 分钟缓存写 $18.75（=输入×1.25）。万一有实例还在用老模型，按它自己的价收、不能少收。
    "opus_legacy": {"in": 15.0, "out": 75.0, "cache": 1.5},
    # Opus 5.5：输入 $4 / 输出 $20 / 缓存读 $0.20（=输入×0.05，比别家 0.1 倍更低）/
    # 5 分钟缓存写 $5（=输入×1.25·cache_write_per_mtok 通用公式算得）。
    "opus55":   {"in": 4.0,  "out": 20.0, "cache": 0.2},
    "sonnet":   {"in": 3.0,  "out": 15.0, "cache": 0.3},
    # Sonnet 5 / 5.5（原来名字带 sonnet 一律按 4.6 的 3/15 计＝多收 50%）——价格出处：claude-api 技能shared/models.md「
    # Claude Sonnet 5.5 … same prices ($2 / $10 per MTok), except cache reads at $0.10」与shared/model-migration.md「Sonnet
    # 5.5 … 5-minute cache writes $2.50, 1-hour cache writes $4 … cache reads, at $0.10, half Claude Sonnet 5's rate」「
    # cache reads cost … 0.05x on Claude Opus 5.5 and Claude Sonnet 5.5, and 0.1x on every other model」：Sonnet 5 ：输入
    # $2 / 输出 $10 / 缓存读 $0.20（=输入×0.1）/ 5 分钟缓存写 $2.50（=输入×1.25·通用公式）；Sonnet 5.5：输入 $2 / 输出 $10
    # / 缓存读 $0.10（=输入×0.05）/ 5 分钟缓存写 $2.50。1 小时缓存写 $4（=输入×2）与其它型号同一口径，由
    # points.billable_cache_write 按 5 分钟写价 ×1.6 折算。
    "sonnet5":  {"in": 2.0,  "out": 10.0, "cache": 0.2},
    "sonnet55": {"in": 2.0,  "out": 10.0, "cache": 0.1},
    "haiku":    {"in": 1.0,  "out": 5.0,  "cache": 0.1},
    # Haiku 5.5（知识库「段落背景」用·不进 MODELS 池=不可指派给企业）：官方两张价目表，按「这一次请求的提示总长」选档（见
    # LONG_PROMPT_TIER）——≤10 万 token：输入 $0.10 / 输出 $0.50 / 缓存读 $0.01（=输入×0.1）/ 5 分钟缓存写 $0.125（=输入×
    # 1.25）；>10 万 token：输入 $0.50 / 输出 $2.50 / 缓存读 $0.05 / 5 分钟缓存写 $0.625。1 小时缓存写=输入×2：与其它型号同
    # 一口径，由 points.billable_cache_write 按 5 分钟写价 ×1.6 折算。
    "haiku55":      {"in": 0.10, "out": 0.50, "cache": 0.01},
    "haiku55_long": {"in": 0.50, "out": 2.50, "cache": 0.05},
    "deepseek": {"in": 0.3,  "out": 1.2,  "cache": 0.03},
    "qwen":     {"in": 1.6,  "out": 6.4,  "cache": 0.16},
    "chatgpt":  {"in": 5.0,  "out": 15.0, "cache": 0.5},
    "gemini":   {"in": 2.5,  "out": 10.0, "cache": 0.25},
    "glm":      {"in": 0.6,  "out": 2.2,  "cache": 0.12},
    "doubao":   {"in": 0.15, "out": 0.4,  "cache": 0.03},
    "grok":     {"in": 3.0,  "out": 15.0, "cache": 0.75},
    # Jev 判断模型（TypeSafe·只答选择题）：$0.042/百万输入·输出免费。不进 MODELS 池（它不是聊天模型·顾客不可选），只是计费
    # 家族——usage_tracker.record_judge 按它算成本。
    "jev":      {"in": 0.042, "out": 0.0, "cache": 0.0},
}

# 兜底档（未知模型·铁律「绝不少收」）：**单独一档**，不挂在任何具体家族上——原来兜底=opus 家族，
# opus 一降价兜底就跟着降。现在按上表所有已知家族（含 env 覆盖后的生效价）**逐列取最高**现算，
# 以后表里加了更贵的模型兜底自动跟着抬；env MODEL_COST_UNKNOWN_{IN,OUT,CACHE,CACHEW} 可单独覆盖。
FALLBACK_FAMILY = "unknown"

# Opus 版本 → 成本家族（只收录官方价目表上核对过的版本；表外版本＝按兜底最贵档）。
_OPUS_VERSION_FAMILY: dict[tuple[int, int], str] = {
    (4, 0): "opus_legacy", (4, 1): "opus_legacy",
    (4, 5): "opus", (4, 6): "opus", (4, 7): "opus", (4, 8): "opus", (5, 0): "opus",
    (5, 5): "opus55",
}
# 「opus-4-8」「opus-4-1-日期」「opus-4-日期」「opus-4@日期」「opus 4.8」：主版本 + 可选一到两位次版本；
# 八位日期不会被当成次版本（次版本后面不许再跟数字）。认不出版本（如老 Opus 3 的「opus-日期」）→ 兜底档。
_OPUS_VERSION = re.compile(r"opus[-_. ]?(\d{1,2})(?:[-_.](\d{1,2}))?(?!\d)")
# Haiku 只单认 5.5（单列一档）；其余版本照旧归 haiku 家族（改前行为不变）。
_HAIKU_VERSION = re.compile(r"haiku[-_. ]?(\d{1,2})(?:[-_.](\d{1,2}))?(?!\d)")
# Sonnet 只单认 5 / 5.5（各自单列一档）；4.x 与表外版本照旧归 sonnet 家族（改前行为不变）。
_SONNET_VERSION = re.compile(r"sonnet[-_. ]?(\d{1,2})(?:[-_.](\d{1,2}))?(?!\d)")
_SONNET_VERSION_FAMILY: dict[tuple[int, int], str] = {(5, 0): "sonnet5", (5, 5): "sonnet55"}

# 按「这一次请求的提示总长」分档的家族（官方两张价目表）：家族 → (门槛 token 数, 超过门槛改用的家族)。
# 提示总长 = 输入 + 缓存读 + 缓存写（与官方长提示计价同一口径）。不在表里的家族一律单价、与改前逐字节一致。
LONG_PROMPT_TIER: dict[str, tuple[int, str]] = {"haiku55": (100_000, "haiku55_long")}

# 服务方后台「按模型实测拆账」里这几档没有模型池条目，给个人话名字（只厂商看）。
FAMILY_LABELS: dict[str, str] = {
    "opus_legacy": "Opus 4 / 4.1（旧版）",
    FALLBACK_FAMILY: "未识别模型（按最贵档计）",
    "compute": "服务器算力（出片 / 识别）",   # compute_billing 落的算力行（审计 C：原来显示英文 compute）
    "jev": "智能判断引擎（Jev）",     # 审计 G-G3：原来服务方后台拆账显示原始标识 jev
    "haiku55": "Haiku 5.5（资料段落背景）",          # 知识库段落背景（shared/kb_contextual）
    "haiku55_long": "Haiku 5.5（超过 10 万 token 的提示档）",
    "sonnet5": "Sonnet 5",
    "sonnet55": "Sonnet 5.5",
}


def _opus_family(s: str) -> str:
    m = _OPUS_VERSION.search(s)
    if not m:
        return FALLBACK_FAMILY
    return _OPUS_VERSION_FAMILY.get((int(m.group(1)), int(m.group(2) or 0)), FALLBACK_FAMILY)


def family_of(model_id: str) -> str:
    """真实 model_id（可能带后缀/前缀）或模型池 key → 成本家族键。未知 → 兜底档(按最贵算·绝不少收)。"""
    s = (model_id or "").strip().lower()
    if "jev" in s or "typesafe" in s:
        return "jev"
    if s in _COST:                        # 模型池 key / 家族键本身（如 opus=现役 4.8、opus55）
        return s
    if "opus" in s:                       # Opus 按版本分档（4/4.1 旧价·4.5 起新价·5.5 单列·表外=兜底）
        return _opus_family(s)
    if "haiku" in s:                      # Haiku 5.5 单列（官方价比 4.5 低十倍）；其余版本照旧 haiku
        m = _HAIKU_VERSION.search(s)
        if m and (int(m.group(1)), int(m.group(2) or 0)) == (5, 5):
            return "haiku55"
    if "sonnet" in s:                     # Sonnet 5 / 5.5 单列（官方价 2/10·比 4.6 低三分之一）；其余版本照旧 sonnet
        m = _SONNET_VERSION.search(s)
        if m:
            fam5 = _SONNET_VERSION_FAMILY.get((int(m.group(1)), int(m.group(2) or 0)))
            if fam5:
                return fam5
    for fam in ("sonnet", "haiku", "deepseek", "qwen", "gemini",
                "doubao", "grok"):
        if fam in s:
            return fam
    if "glm" in s or "zhipu" in s:
        return "glm"
    if "gpt" in s or "chatgpt" in s or "o1" in s or "o3" in s:
        return "chatgpt"
    return FALLBACK_FAMILY


_family_of = family_of   # 向后兼容旧调用名


def _env_rate(fam: str, kind: str, dflt: float) -> float:
    raw = os.getenv(f"MODEL_COST_{fam.upper()}_{kind}", "").strip()
    if not raw:
        return dflt
    try:
        return float(raw)
    except ValueError:
        return dflt


def _family_rates(fam: str) -> tuple[float, float, float, float]:
    """已知家族的生效单价（输入, 输出, 缓存读, 缓存写）——表值 + env 逐项覆盖。"""
    base = _COST[fam]
    return (_env_rate(fam, "IN", base["in"]), _env_rate(fam, "OUT", base["out"]),
            _env_rate(fam, "CACHE", base["cache"]),
            _env_rate(fam, "CACHEW", float(base["in"]) * 1.25))


def _rates(fam: str) -> tuple[float, float, float, float]:
    if fam in _COST:
        return _family_rates(fam)
    # 兜底档：所有已知家族生效价逐列取最高（绝不少收），再允许 MODEL_COST_UNKNOWN_* 单独覆盖。
    cols = list(zip(*(_family_rates(f) for f in _COST)))
    top = [max(c) for c in cols]
    return (_env_rate(FALLBACK_FAMILY, "IN", top[0]), _env_rate(FALLBACK_FAMILY, "OUT", top[1]),
            _env_rate(FALLBACK_FAMILY, "CACHE", top[2]), _env_rate(FALLBACK_FAMILY, "CACHEW", top[3]))


def cost_per_mtok(model_id: str) -> tuple[float, float, float]:
    """模型 → (输入, 输出, 缓存读) USD/百万token。env MODEL_COST_<FAM>_{IN,OUT,CACHE} 可覆盖。"""
    ci, co, cc, _cw = _rates(family_of(model_id))
    return ci, co, cc


def family_for_prompt(model_id: str, prompt_tokens: int = 0) -> str:
    """这一次调用实际适用的成本家族：分档家族（LONG_PROMPT_TIER）提示总长超过门槛 → 改用长提示档；其余 = family_of。"""
    fam = family_of(model_id)
    tier = LONG_PROMPT_TIER.get(fam)
    try:
        over = tier is not None and int(prompt_tokens or 0) > tier[0]
    except (TypeError, ValueError):
        over = False
    return tier[1] if (tier is not None and over) else fam


def rates_for_usage(model_id: str, prompt_tokens: int = 0) -> tuple[float, float, float, float]:
    """这一次调用实际适用的 (输入, 输出, 缓存读, 缓存写) 单价 USD/百万token。

    不分档的家族 = cost_per_mtok + cache_write_per_mtok（同一个 _rates·逐字节一致）；分档家族按提示总长选档
    （points.cost_usd_for_usage 唯一调用点·本机计费与中央网关同一份）。"""
    return _rates(family_for_prompt(model_id, prompt_tokens))


def cache_write_per_mtok(model_id: str) -> float:
    """缓存写(cache_creation)单价 USD/百万token。

    Anthropic 5 分钟缓存写 = 1.25×输入价（按表值）；env `MODEL_COST_<FAM>_CACHEW` 可覆盖。
    非 Anthropic 供应商响应里没有该字段（用量恒 0），此价不参与。
    """
    return _rates(family_of(model_id))[3]


# ── 多供应商接入辅助 ──
def provider_of(key_or_model_id: str) -> str:
    """模型 key 或真实 model_id → provider（anthropic/deepseek/openai/zhipu/...）。未知→anthropic。"""
    s = (key_or_model_id or "").strip()
    m = _BY_KEY.get(s)
    if m:
        return str(m["provider"])
    sl = s.lower()
    for mm in MODELS:
        if mm["model_id"].lower() == sl:
            return str(mm["provider"])
    # 真实 model_id 前缀判断（兜底）
    if sl.startswith(_bt.FAM) or sl.startswith(_bt.PROVIDER_A):
        return _bt.PROVIDER_A
    for fam_provider in (("deepseek", "deepseek"), ("qwen", "qwen"), ("gemini", "google"),
                         ("glm", "zhipu"), ("doubao", "doubao"), ("grok", "xai"),
                         ("gpt", "openai")):
        if fam_provider[0] in sl:
            return fam_provider[1]
    return _bt.PROVIDER_A


def is_openai_compatible(model_id: str) -> bool:
    """该模型是否走 OpenAI 兼容适配器（即非 Anthropic 原生）。"""
    return provider_of(model_id) != _bt.PROVIDER_A


def provider_base_url(provider: str) -> str:
    """供应商 OpenAI 兼容端点（env <PROVIDER>_BASE_URL 优先覆盖）。"""
    env = os.getenv(f"{provider.upper()}_BASE_URL", "").strip()
    if env:
        return env
    return _PROVIDERS.get(provider, {}).get("base_url", "")


def provider_api_key(provider: str) -> str:
    """供应商 API key（读其 key_env）。空=未配置。"""
    key_env = _PROVIDERS.get(provider, {}).get("key_env", "")
    return os.getenv(key_env, "").strip() if key_env else ""


def is_available(model: dict[str, Any]) -> bool:
    """该模型当前能否真跑：Anthropic 始终可用；其余=配了该供应商 key 才可用（按 key 自动点亮）。

    安全：**投射客户端强制只用 Anthropic**——非 Anthropic 走客户机直连各家公网端点，会绕开中央网关的计费与远程停用（
    is_projection_client 下本地也不扣分）。故投射态即使客户机被塞入某供应商 key，也一律判不可用，逼回 Anthropic-经网关
    路径。中央/自托管不受限。"""
    prov = str(model.get("provider", ""))
    if prov == _bt.PROVIDER_A:
        return True
    try:
        from poc_pharma.shared import points
        if points.is_projection_client():
            return False   # 投射态：非 Anthropic 一律挡回，绝不绕网关
    except Exception:  # noqa: BLE001
        pass
    return bool(provider_api_key(prov))


def catalog() -> list[dict[str, Any]]:
    """模型池（给厂商后台选；available 按 key 动态点亮）。顾客侧永不返回。"""
    return [{**m, "available": is_available(m)} for m in MODELS]


def get(key: str) -> dict[str, Any] | None:
    m = _BY_KEY.get((key or "").strip())
    return {**m, "available": is_available(m)} if m else None


def is_assignable(key: str) -> bool:
    """该模型当前能否指派（存在 且 该供应商已配 key）。"""
    m = _BY_KEY.get((key or "").strip())
    return bool(m and is_available(m))


def model_id_of(key: str) -> str | None:
    """模型 key → 真实 API model_id；不存在/未配 key → None（调用方兜底默认）。"""
    m = _BY_KEY.get((key or "").strip())
    return str(m["model_id"]) if (m and is_available(m)) else None


def effective_model(default: str) -> str:
    """本请求实际该用的 model_id：contextvar 有(已按企业解析)→用它；否则兜底 default。"""
    return current_model.get("") or default


def _follows(assigned: str | None, default: str) -> bool:
    """指派的与原来的便宜档是同一家才跟（与中央网关改写同规则：仅同家→同家；别家要走多供应商链路，
    这些小活的客户端只认这一家，硬塞别家型号只会失败）。"""
    fam = _bt.FAM
    return bool(assigned) and str(assigned).startswith(fam) and str(default or "").startswith(fam)


def follow_assigned(default: str) -> str:
    """后台小活「跟着服务方后台指派的模型走」的取法：本请求的企业有指派（/ask 入口set_request_model 解析进 current_model）且
    是同一家 → 用指派的；没指派 → 原来的便宜档 default，一切照旧。为什么：客户机经中央网关时这些调用本来就会被网关改写
    成指派型号；我方托管（中央多租户·直连不经网关）原来写死便宜档，两种部署不一致。用在：自动记忆提炼 / 同事性格养成提
    炼 / 旧聊天压缩 / 审查员预检 / 内容工厂写营销文案。「不跟」的五类（段落背景 / 翻译 / 群聊分派 / 审查员细查 / 联网
    查后整理）不调它、照旧写死便宜档并带用途头（网关不改写）。"""
    m = current_model.get("")
    return m if _follows(m, default) else default


async def follow_assigned_for(eid: int | None, default: str) -> str:
    """main 进程（不设 current_model）的同口径：按可信企业号查指派（对话中枢拆任务 / 长对话压摘要用）。
    没企业号 / 没指派 / 查不到 → default。"""
    if not eid:
        return default
    m = await resolve_for_enterprise(int(eid))
    return m if (m and _follows(m, default)) else default


async def resolve_for_operator(operator: str) -> str | None:
    """operator(飞书 open_id)→企业→指派模型 的真实 model_id。无/未指派/未配key/异常 → None。"""
    if not operator:
        return None
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            key = await conn.fetchval(
                "SELECT e.model FROM app_users u JOIN enterprises e ON e.enterprise_id=u.enterprise_id "
                "WHERE u.feishu_open_id=$1", operator)
        return model_id_of(key) if key else None
    except Exception as exc:  # noqa: BLE001 - 解析失败→兜底默认，绝不影响对话
        print(f"[model_registry] 解析企业模型失败(用默认): {type(exc).__name__}")
        return None


async def resolve_for_enterprise(eid: int) -> str | None:
    """企业 ID → 指派模型 的真实 model_id。Dashboard 路径(chat_id=dash:{eid}:..)直接按企业解析，杜绝『用户没绑飞书 open_id →
    解析不到 → 悄悄回落默认』（我点什么就一定是什么模型）。"""
    if not eid:
        return None
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            key = await conn.fetchval(
                "SELECT model FROM enterprises WHERE enterprise_id=$1", eid)
        return model_id_of(key) if key else None
    except Exception as exc:  # noqa: BLE001
        print(f"[model_registry] 按企业解析模型失败(用默认): {type(exc).__name__}")
        return None


def _eid_from_chat_id(chat_id: str | None) -> int | None:
    """从 Dashboard 派生的 chat_id `dash:{eid}:{uid}` 解析可信企业 ID（前端不可伪造）。"""
    if chat_id and chat_id.startswith("dash:"):
        parts = chat_id.split(":")
        if len(parts) >= 3 and parts[1].isdigit():
            return int(parts[1])
    return None


async def set_request_model(operator: str, chat_id: str | None = None) -> None:
    """/ask 入口调：解析并写 contextvar（失败→设空=兜底默认）。绝不抛。

    优先级：chat_id 里的可信企业 ID（Dashboard 不可伪造）→ 再退 operator(open_id) 反查。
    这样 Dashboard 用户即便没绑飞书，也一定用到企业在服务方后台选定的模型（点什么=什么）。"""
    try:
        eid = _eid_from_chat_id(chat_id)
        model_id = await resolve_for_enterprise(eid) if eid else None
        if model_id is None:
            model_id = await resolve_for_operator(operator)
        current_model.set(model_id or "")
    except Exception:
        current_model.set("")


def default_model() -> str:
    """全局默认模型（env AGENT_MODEL，兜底 Opus）。"""
    return _bt.agent_model()
