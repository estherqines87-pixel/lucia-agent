"""积分账户：余额、扣分、流水、兑换码。

社区版不收积分（用量照记，方便自己看花了多少）；下面的计价表是各家模型公开价目的折算，单价与系数由环境变量给，
没配 = 按 1 计。可靠性：记账失败不影响对话。
"""
from __future__ import annotations

import math
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # 去掉易混 0O1Il


# ── 计价配置：运行时设置 > 环境变量 > 1.0 ──
_CFG: dict[str, float] = {}
_NEUTRAL_ANCHOR, _NEUTRAL_MARKUP, _NEUTRAL_FX = 1.0, 1.0, 1.0   # 占位·非真值（真值在中央）


def apply_billing_config(anchor: float | None = None, markup: float | None = None,
                         fx: float | None = None) -> None:
    """把中央下发的计费真值注入【内存】缓存（客户端启动/定时拉一次）。只进内存，绝不落盘/写 env。"""
    if anchor and anchor > 0:
        _CFG["anchor"] = float(anchor)
    if markup and markup > 0:
        _CFG["markup"] = float(markup)
    if fx and fx > 0:
        _CFG["fx"] = float(fx)


def _cfg(cache_key: str, env_name: str, neutral: float) -> float:
    if cache_key in _CFG:
        return _CFG[cache_key]
    raw = os.getenv(env_name, "")
    if raw:
        try:
            v = float(raw)
            if v > 0:
                return v
        except ValueError:
            pass
    return neutral


def billing_configured() -> bool:
    """计费真值是否已到位（运行时中央注入 _CFG 或 env）。

    **命脉护栏**：T1 后代码默认是中性占位(1.0)，中央漏配 env → 权威网关会按占位静默少扣 ~99.9%。权威路径(网关 _meter /
    /config/billing / 启动自检)据此 fail-closed/响亮告警，绝不让"漏配"变成"悄悄免费送"。锚点+倍率两者都到位才算已配置。
    """
    anchor_ok = ("anchor" in _CFG) or bool(os.getenv("POINTS_YUAN_PER_POINT", "").strip())
    markup_ok = ("markup" in _CFG) or bool(os.getenv("POINTS_TOKEN_MARKUP", "").strip())
    return anchor_ok and markup_ok


def _markup() -> float:
    """成本→计费 计价系数（真值在中央·此处占位）。"""
    return _cfg("markup", "POINTS_TOKEN_MARKUP", _NEUTRAL_MARKUP)


def yuan_per_point() -> float:
    """1 积分 = 多少元（真值在中央·此处占位；>0 兜底防除零）。"""
    return _cfg("anchor", "POINTS_YUAN_PER_POINT", _NEUTRAL_ANCHOR)


def usd_cny() -> float:
    """美元→人民币汇率（真值在中央·此处占位）。"""
    return _cfg("fx", "POINTS_USD_CNY", _NEUTRAL_FX)


async def refresh_billing_from_central() -> bool:
    """【已退役·保留兜底】曾用于客户端启动时从中央拉计费真值进内存。

    config/billing 已收归**仅厂商 VENDOR_TOKEN 可读**；且投射客户端已不本地计费（中央网关为唯一权威·见
    is_projection_client）。故本函数用实例令牌调该端点会得 403 → 返回 False → 客户端沿用中性占位（反正不本地扣分，占位
    不影响任何真实计费）。保留不删仅为向后兼容/中央诊断；正常返回 False 即预期。
    """
    import os as _os

    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版不连中央（ANTHROPIC_BASE_URL 可能是用户自己的转发地址，更不能把钥匙发过去）
        return False
    base = (_os.getenv("SOUL_REMOTE_URL") or _os.getenv("ANTHROPIC_BASE_URL") or "").rstrip("/")
    tok = _os.getenv("SOUL_TOKEN") or _os.getenv("ANTHROPIC_API_KEY") or ""
    if not base or not tok:
        return False   # 中央/开发机无远程源 → 用 env 真值
    try:
        import httpx
        async with httpx.AsyncClient(timeout=8) as c:
            from poc_pharma.shared.central_headers import instance_headers
            r = await c.get(f"{base}/config/billing", headers=instance_headers(tok))
            if r.status_code != 200:
                return False
            d = r.json()
            apply_billing_config(d.get("anchor"), d.get("markup"), d.get("fx"))
            return True
    except Exception:  # noqa: BLE001 拉不到=沿用占位（客户端本就靠中央·失能时点数不准无碍）
        return False


async def fetch_central_points_state() -> dict[str, Any] | None:
    """投射客户端：查**自己企业**的中央积分余额/状态（「我的积分/积分余额」显示真实余额用）。

    走 SOUL_REMOTE_URL + 实例令牌，端点 /config/points（token 天然锁死只能看自己那家）。
    非投射/无远程源/失败 → None（调用方回退本地显示，绝不阻断）。
    """
    import os as _os

    from poc_pharma.shared import edition
    if edition.is_community():
        return None
    base = (_os.getenv("SOUL_REMOTE_URL") or _os.getenv("ANTHROPIC_BASE_URL") or "").rstrip("/")
    tok = _os.getenv("SOUL_TOKEN") or _os.getenv("ANTHROPIC_API_KEY") or ""
    if not base or not tok:
        return None
    try:
        import httpx
        async with httpx.AsyncClient(timeout=8) as c:
            from poc_pharma.shared.central_headers import instance_headers
            r = await c.get(f"{base}/config/points", headers=instance_headers(tok))
            if r.status_code != 200:
                return None
            d = r.json()
            return d if isinstance(d, dict) else None
    except Exception:  # noqa: BLE001 拉不到=回退本地显示（不阻断「我的积分」）
        return None


def is_projection_client() -> bool:
    """是否"投射客户端"（大脑+人设配置都来自中央·配了 SOUL_REMOTE_URL）。

    投射部署下 LLM 全过中央网关，**中央网关是唯一计费权威**（gateway._meter 已按真实 usage 扣中央库、
    kill-switch 也读中央）。客户机本地库是**永远充不进的幽灵钱包**——若本地再扣一次、再拿它当门禁：
      · 本地余额与中央脱节 → 客户面板显示的余额是错的；
      · 员工绑飞书后本地钱包从 0 转负、缓冲一过 → 本地闸误停 bot（中央明明还有额度）。
    故投射态：客户端**不本地扣分、不用本地积分拦人**，只信中央。SOUL_REMOTE_URL 是投射的唯一标记
    （中央网关/开发机都不设它）；自托管(无 SOUL_REMOTE_URL)保持原样=本地计费权威，零变化。
    """
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版没有中央：误写了这个地址也不算投射
        return False
    return bool(os.getenv("SOUL_REMOTE_URL", "").strip())


_usd_cny = usd_cny   # 向后兼容旧调用名


def cost_usd_for_usage(model_id: str, in_t: int, out_t: int, cache_r: int = 0,
                       cache_w: int = 0, prompt: int | None = None) -> float:
    """这次调用**我们的真实成本**(USD)，按**所用模型**分别给输入/输出/缓存读/缓存写计价。

    缓存写(cache_creation)须计费——重缓存架构下漏掉它=每个缓存窗口首调都在亏钱。官方按「这一次请求的提示总长」分两张价
    目表的型号（model_registry.LONG_PROMPT_TIER·目前只有知识库段落背景用的高速档）——提示总长（输入 + 缓存读 + 缓存写）
    超过门槛整次按长提示档计（绝不少收）；其余型号单价不变、逐字节一致。prompt=原始提示总长（调用方经 prompt_kw 传·只
    有分档家族才传）——1 小时缓存写折算后的等价量只用于计价、不用于判档（原来拿折算量判档，提示没超门槛也会被抬进长提示
    档）；不传＝原口径。
    """
    from poc_pharma.shared import model_registry
    if prompt is None:
        prompt = max(0, in_t) + max(0, cache_r) + max(0, cache_w)
    ci, co, cc, cw = model_registry.rates_for_usage(model_id, max(0, int(prompt)))
    return (max(0, in_t) * ci + max(0, out_t) * co + max(0, cache_r) * cc
            + max(0, cache_w) * cw) / 1_000_000


# 一小时缓存（llm_cache·PROMPT_CACHE_TTL）：官方写价 5 分钟 = 1.25×输入、1 小时 = 2×输入 → 一小时那部分按 5 分钟写价的 1.6 倍折算
CACHE_1H_FACTOR = 2.0 / 1.25


def billable_cache_write(usage: Any) -> int:
    """usage（SDK 对象或 dict）里的缓存写 token，折算成「按 5 分钟写价计」的等价量——计费四处（本机用量 / 网关 /
    客服当日预算 / 预算护栏）都经它，单价表不用分两档。5 分钟那部分原样，1 小时那部分 ×1.6（向上取整·只多不少）；
    没有拆分字段（旧响应 / 非 Anthropic）→ 原样（与改前一致）。永不抛。"""
    def _g(o: Any, k: str) -> Any:
        if o is None:
            return None
        return o.get(k) if isinstance(o, dict) else getattr(o, k, None)
    try:
        total = max(0, int(_g(usage, "cache_creation_input_tokens") or 0))
    except (TypeError, ValueError):
        return 0
    try:
        h1 = int(_g(_g(usage, "cache_creation"), "ephemeral_1h_input_tokens") or 0)
    except (TypeError, ValueError):
        h1 = 0
    h1 = min(max(0, h1), total)
    return total + (h1 * 3 + 4) // 5      # 多出的 0.6 倍（=3/5）用整数算、向上取整——浮点 0.6 会把 600 算成 601


def prompt_kw(model_id: str, in_t: int, cache_r: int, cache_w_raw: int) -> dict[str, int]:
    """计价函数的判档参数：按提示总长分档的家族（model_registry.LONG_PROMPT_TIER）→ {"prompt": 原始提示总长}（输入 + 缓存读 +
    缓存写原始量）；其余家族 → {}（调用形状与改前一致）。"""
    from poc_pharma.shared import model_registry
    if model_registry.family_of(model_id) not in model_registry.LONG_PROMPT_TIER:
        return {}
    return {"prompt": max(0, int(in_t)) + max(0, int(cache_r)) + max(0, int(cache_w_raw))}


def points_float_for_usage(model_id: str, in_t: int, out_t: int, cache_r: int = 0,
                           cache_w: int = 0, prompt: int | None = None) -> float:
    """与 points_for_usage 同口径（÷锚点），但不取整——给「一次远不到 1 分」的调用累计用。"""
    charge_cny = cost_usd_for_usage(model_id, in_t, out_t, cache_r, cache_w, prompt) * usd_cny() * _markup()
    return charge_cny / max(yuan_per_point(), 1e-9)


# 小数累计（判断引擎一次只有零点零几分）：INCRBYFLOAT 与「满 1 分扣掉整数部分」放进同一段Lua 原子执行——并发时不会两边都
# 看到 ≥1 而各扣一次（审计 C/D）。
_ACCRUE_LUA = """
local v = tonumber(redis.call('INCRBYFLOAT', KEYS[1], ARGV[1]))
local w = math.floor(v)
if w >= 1 then redis.call('INCRBYFLOAT', KEYS[1], -w) end
redis.call('EXPIRE', KEYS[1], 2592000)
return w
"""


async def accrue_points(key: str, pts_f: float) -> int | None:
    """把一笔小数积分累计到 key；返回这次应当真扣的整数分（0=还不满 1 分）。Redis 不可用 → None（调用方自定回落）。"""
    if pts_f <= 0:
        return 0
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        return int(await r.eval(_ACCRUE_LUA, 1, key, repr(float(pts_f))))
    except Exception:  # noqa: BLE001
        return None


def points_for_usage(model_id: str, in_t: int, out_t: int, cache_r: int = 0,
                     cache_w: int = 0, prompt: int | None = None) -> int:
    """**客户应扣积分**：

    扣分 = 这次调用我们的真实成本(**按所用模型**·含输入/输出/缓存读写各自单价) × 计价系数 ÷ 积分单价，向上取整。顾客看
    不到用了哪个模型、也看不到积分单价，算不出积分值多少钱。
    """
    charge_cny = cost_usd_for_usage(model_id, in_t, out_t, cache_r, cache_w, prompt) * usd_cny() * _markup()
    return int(math.ceil(charge_cny / yuan_per_point()))


# ── 出图(gpt-image-2)按 token 计费（图也按真实 token·与文字同口径）──
# 图像模型计费两块：文字输入 token(prompt) + 输出图像 token(图本身·大头)。token 单价 USD/百万·env 可配
# (按实际价校准)。默认取 gpt-image-1 公开口径：文字输入 $5、图像输出 $40。
def _img_text_in_rate() -> float:
    try:
        return float(os.getenv("IMAGE_TOKEN_TEXT_IN_USD_PM", "5"))
    except ValueError:
        return 5.0


def _img_out_rate() -> float:
    try:
        return float(os.getenv("IMAGE_TOKEN_IMG_OUT_USD_PM", "40"))
    except ValueError:
        return 40.0


def img_prompt_tokens_est() -> int:
    """API 不回 usage 时，单张图 prompt 文字 token 的兜底估值(很小·env 可配)。"""
    try:
        return int(os.getenv("IMAGE_PROMPT_TOKENS_EST", "120"))
    except ValueError:
        return 120


# 输出图像 token 数（gpt-image-1 口径·1024² 基准·按面积线性缩放）：低/中/高质量。
_IMG_OUT_BASE = {"low": 272, "medium": 1056, "high": 4160}


def image_output_tokens_for(size: str = "1024x1024", quality: str = "medium") -> int:
    """某尺寸/质量出一张图的**输出图像 token 数**（API 不回 usage 时的估值；按面积缩放）。"""
    base = _IMG_OUT_BASE.get((quality or "medium").lower(), 1056)
    try:
        w, h = (int(x) for x in (size or "1024x1024").lower().split("x", 1))
    except (ValueError, AttributeError):
        w, h = 1024, 1024
    return int(round(base * (w * h) / (1024 * 1024)))


def image_usage_cost_usd(in_tokens: int, out_tokens: int) -> float:
    """出图**我们的真实成本**(USD)：文字输入 token×输入价 + 输出图像 token×输出价。"""
    return (max(0, int(in_tokens)) * _img_text_in_rate()
            + max(0, int(out_tokens)) * _img_out_rate()) / 1_000_000


def points_for_image_usage(in_tokens: int, out_tokens: int) -> int:
    """**向上取整。"""
    charge_cny = image_usage_cost_usd(in_tokens, out_tokens) * usd_cny() * _markup()
    return int(math.ceil(charge_cny / yuan_per_point()))


def web_search_cost_usd(n: int) -> float:
    """联网搜索**我们的真实成本**(USD)：按次计（官方价按每千次报·env `WEB_SEARCH_USD_PER_1K` 可校准）。日常对话联网查（
    shared/web_lookup）起计费。"""
    try:
        per_1k = float(os.getenv("WEB_SEARCH_USD_PER_1K", "10"))
    except ValueError:
        per_1k = 10.0
    return max(0, int(n)) * max(per_1k, 0.0) / 1000


def points_for_web_searches(n: int) -> int:
    """**联网搜索应扣积分**（与 LLM 同口径：向上取整）。n≤0 → 0。"""
    if int(n) <= 0:
        return 0
    charge_cny = web_search_cost_usd(n) * usd_cny() * _markup()
    return int(math.ceil(charge_cny / yuan_per_point()))


def points_for_images(count: int = 1, size: str = "1024x1024", quality: str = "medium") -> int:
    """便捷：count 张同尺寸/质量图的应扣积分（用估值 token·供预估器 / 无 usage 兜底）。"""
    n = max(0, int(count))
    return points_for_image_usage(img_prompt_tokens_est() * n,
                                  image_output_tokens_for(size, quality) * n)


def _grace_hours() -> int:
    try:
        return int(os.getenv("POINTS_GRACE_HOURS", "4"))
    except ValueError:
        return 4


# ── 缓冲期透支上限（原来缓冲窗只按时间封顶、没有额度上限）──
# 余额≤0 后的缓冲（欠费缓冲 POINTS_GRACE_HOURS / 新企业开通缓冲 NEW_ENTERPRISE_GRACE_HOURS——两者共用
# points_grace_until 一列）窗内照常转发真实调用。弃号/令牌被盗时一个缓冲窗的真实成本敞口没有上限，
# 唯一自动上限只剩每分钟请求数。现加额度上限：窗内余额一旦低于「-上限」→ 与缓冲到点同样硬停，
# 时间与额度两道上限先到先停；开通缓冲同受约束（否则开通缓冲=无限额度）。
# 判定只在 points_state 一处：中央网关闸 / 客户机自托管本地闸 / 界面积分状态全读它，口径天然一致。
# 扣分本身不截断：跨过上限的那一笔照常全额结算、照记负余额，下一笔起才拒；充值照旧先抵欠账。
# 只有全局 env，没有按企业覆盖（现有企业级覆盖层只有老板可改的布尔开关，不能拿来放宽计费上限）。
_DEFAULT_OVERDRAFT_CAP = 20000


def overdraft_cap() -> int:
    """缓冲期最多可欠多少积分（≥0）。env POINTS_OVERDRAFT_CAP；空/非法/负数 → 默认值（封顶闸不因手滑失效）。

    0 = 不许欠：余额一落到 0 以下即停。没有关闭开关——要放宽只能调大。"""
    raw = os.getenv("POINTS_OVERDRAFT_CAP", "").strip()
    if raw:
        try:
            v = int(raw)
        except ValueError:
            v = -1
        if v >= 0:
            return v
    return _DEFAULT_OVERDRAFT_CAP


def over_overdraft_cap(balance: int) -> bool:
    """余额是否已欠过上限（低于 -上限）。纯函数·与缓冲窗是否到点无关。"""
    return int(balance) < -overdraft_cap()


def _overdraft_half_crossed(old_bal: int, new_bal: int) -> bool:
    """本笔扣分是否刚好把欠账推过上限的一半（厂商告警用·只在跨过那一刻为真）。上限<2 时无此关口。"""
    half = overdraft_cap() // 2
    return half > 0 and old_bal > -half >= new_bal


CDK_TIERS = (3, 6, 12)   # 旧版时长档（月）——只用于清单里认出存量旧码；不再生成


def tier_label(months: int) -> str:
    """旧版时长档中文：12→1年，否则 N个月（存量旧码的清单显示用）。"""
    return "1年" if months == 12 else f"{months}个月"


def _cdk_points_bounds() -> tuple[int, int]:
    """积分码面额上下限（env CDK_POINTS_MIN / CDK_POINTS_MAX·防手滑：0 = 白送 / 多打几个零 = 天价码）。"""
    def _i(name: str, dft: int) -> int:
        try:
            return int(os.getenv(name, "").strip() or dft)
        except ValueError:
            return dft
    lo, hi = max(1, _i("CDK_POINTS_MIN", 100)), _i("CDK_POINTS_MAX", 10_000_000)
    return lo, max(lo, hi)


def cdk_label(tier_months: int, pts: int) -> str:
    """码的面额文字：积分码 =「N 积分」；存量旧时长码 =「旧时长码·12个月」（已停用）。"""
    if int(tier_months or 0) > 0:
        return f"旧时长码·{tier_label(int(tier_months))}"
    return f"{int(pts or 0):,} 积分"


def points_for_tokens(tokens: int) -> int:
    """实际 token 数 → 应扣积分（×markup，向上取整保证不少扣）。"""
    return int(math.ceil(max(0, tokens) * _markup()))


def gen_code() -> str:
    """生成一张 CDK：4 组 4 位、去易混字符，如 A7K9-3MNP-Q2RS-TUVW。"""
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(16))
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def cdk_valid_days() -> int:
    """激活码有效期（天·env CDK_VALID_DAYS 默认 365）。≤0=不过期(expires_at 存 NULL)。"""
    try:
        return int(os.getenv("CDK_VALID_DAYS", "365"))
    except ValueError:
        return 365


def _cdk_expires_at() -> Any:
    """新码到期时刻；不过期 → None。「现在」统一走 clock（时间戳批）。"""
    from poc_pharma.shared import clock
    d = cdk_valid_days()
    return clock.now_local() + timedelta(days=d) if d > 0 else None


def _cdk_expired(ts: Any) -> bool:
    """到期判定：NULL=不过期（存量老码不受影响）；naive 时间按应用时区理解；形状不对→不过期（拒兑口径不扩面）。"""
    if not ts:
        return False
    from poc_pharma.shared import clock
    try:
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=clock.tz())
        return bool(ts <= clock.now_local())
    except Exception:  # noqa: BLE001
        return False


_EXPIRES_COL_READY = False
_EXPIRES_COL_OK = False


async def _ensure_expires_col(conn: Any) -> bool:
    """时间戳：cdk_codes.expires_at 老库幂等补列。**事务外调**。补不上 → 退回无有效期口径（生成不写、兑换不验、清单不带），钱
    的链路照常。成功后不再跑；失败下次再试。"""
    global _EXPIRES_COL_READY, _EXPIRES_COL_OK
    if _EXPIRES_COL_READY:
        return _EXPIRES_COL_OK
    try:
        await conn.execute("ALTER TABLE cdk_codes ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ")
        _EXPIRES_COL_OK = True
        _EXPIRES_COL_READY = True
    except Exception as exc:  # noqa: BLE001
        _EXPIRES_COL_OK = False
        print(f"[points] expires_at 列补建失败(退回无有效期口径): {type(exc).__name__}")
    return _EXPIRES_COL_OK


def _audit(action: str, **fields: Any) -> None:
    """CDK 操作留痕到 audit_log（溯源·谁生成/谁兑换了什么）。懒导入+吞错，绝不影响主流程。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(action, **fields)
    except Exception:
        pass


_NOTE_COL_READY = False
_NOTE_COL_OK = True     # ALTER 失败(无 DDL 权限/锁超时)→账本退回无 note 老口径,钱的链路照常


async def _ensure_note_col(conn: Any) -> None:
    """明细带用途——note 列懒加(幂等·老库自动补)。

    必须在**事务外**调（Postgres 事务内任一语句报错=整个事务进 aborted 态，钱的 UPDATE 一起回滚且 try/except 救不回来）
    ——DDL 失败只降级"没用途明细"，绝不拖垮扣分。"""
    global _NOTE_COL_READY, _NOTE_COL_OK
    if _NOTE_COL_READY:
        return
    try:
        await conn.execute("ALTER TABLE points_ledger ADD COLUMN IF NOT EXISTS note VARCHAR(200) DEFAULT ''")
        _NOTE_COL_OK = True
    except Exception as exc:  # noqa: BLE001 - 列补不上=退老口径,计费/兑码/充值绝不因它失败
        _NOTE_COL_OK = False
        print(f"[points] note 列补建失败(退回无用途明细口径): {type(exc).__name__}")
    _NOTE_COL_READY = True


async def _add_ledger(conn: Any, enterprise_id: int, delta: int, reason: str, balance_after: int,
                      note: str = "") -> None:
    """只做 INSERT——调用方须在开事务前先 await _ensure_note_col(conn)（本函数在事务内跑）。"""
    if _NOTE_COL_OK:
        await conn.execute(
            "INSERT INTO points_ledger(enterprise_id, delta, reason, balance_after, note) "
            "VALUES($1,$2,$3,$4,$5)",
            enterprise_id, delta, reason, balance_after, (note or "")[:200],
        )
    else:
        await conn.execute(
            "INSERT INTO points_ledger(enterprise_id, delta, reason, balance_after) VALUES($1,$2,$3,$4)",
            enterprise_id, delta, reason, balance_after,
        )


def _grace_after(balance: int, current_grace: Any) -> Any:
    """据新余额定缓冲到点：转正→清空；首次≤0→now+Nh；已在缓冲且仍≤0→保持。"""
    if balance > 0:
        return None
    if current_grace is None:
        return datetime.now(UTC) + timedelta(hours=_grace_hours())
    return current_grace


async def redeem_cdk(code: str, enterprise_id: int) -> dict[str, Any]:
    """兑换积分码：面额积分到账 + 待开通企业转 active。事务 + 行锁防重复兑换。

    计费只按积分：不再延长任何「到期日」（paid_until 不动）。存量旧时长码（tier_months>0）不兑、不烧——码保持 unused，
    提示联系服务商换成积分码（怎么折算由 ）。"""
    from poc_pharma.db import db_client
    code = (code or "").strip().upper()
    if not code:
        return {"error": "请输入激活码"}
    async with db_client.get_connection() as conn:
        await _ensure_note_col(conn)   # 事务外补列(失败只丢用途明细,兑码照常)
        has_exp = await _ensure_expires_col(conn)   # 事务外补列(失败退回不验有效期,兑码照常)
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT tier_months, points, status"
                + (", expires_at" if has_exp else "")
                + " FROM cdk_codes WHERE code=$1 FOR UPDATE", code)
            if not row:
                return {"error": "激活码无效"}
            if row["status"] != "unused":
                return {"error": "激活码已被使用"}
            # 时间戳：过期码只拒不烧（状态不动·厂商可查到它仍是 unused）。NULL=存量老码不过期。
            exp = row.get("expires_at") if has_exp else None
            if _cdk_expired(exp):
                return {"error": f"激活码已于 {exp.strftime('%Y-%m-%d') if exp else ''} 过期，请联系厂商"}
            if int(row["tier_months"] or 0) > 0:
                # 旧版时长码：计费已改为只按积分，这张码里没有积分——不兑、不烧，让服务商换码
                return {"error": "这是旧版按时长的激活码，现在只按积分计费，此码未消耗，请联系服务商换成积分码",
                        "legacy_time_code": True}
            granted = int(row["points"] or 0)
            if granted <= 0:
                return {"error": "激活码无效"}
            ent = await conn.fetchrow(
                "SELECT points_balance, points_grace_until, status FROM enterprises "
                "WHERE enterprise_id=$1 FOR UPDATE", enterprise_id)
            if not ent:
                return {"error": "企业不存在"}
            if str(ent.get("status") or "") == "banned":
                # 永久封禁不收钱：兑了也用不了（所有通道已关），别烧客户的码。
                # 话术不带品牌词：本模块编 .so 进客户镜像，闸⑩白名单不为文案扩面。
                return {"error": "该企业服务已终止，激活码未消耗，请联系服务商处理"}
            new_balance = int(ent["points_balance"] or 0) + granted
            grace = _grace_after(new_balance, ent["points_grace_until"])
            # 被厂商停用(suspended)/永久封禁(banned)的企业**不能**靠兑码自助复活——只加积分，状态保持不变（解停权在厂商；封禁是终态）。
            # pending(新客首激活)→active 照旧。
            await conn.execute(
                "UPDATE enterprises SET "
                "status = CASE WHEN status IN ('suspended','banned') THEN status ELSE 'active' END, "
                "points_balance=$1, points_grace_until=$2 WHERE enterprise_id=$3",
                new_balance, grace, enterprise_id)
            await conn.execute(
                "UPDATE cdk_codes SET status='used', used_by_enterprise=$1, used_at=NOW() WHERE code=$2",
                enterprise_id, code)
            await _add_ledger(conn, enterprise_id, granted, "cdk_grant", new_balance)
    _audit("cdk_redeem", code=code, enterprise_id=enterprise_id, points_granted=granted)
    await clear_low_flag(int(enterprise_id))   # 兑上码→低额标记清掉
    return {"ok": True, "points_granted": granted, "balance": new_balance}


async def recharge(enterprise_id: int, amount: int, reason: str = "recharge",
                   note: str = "") -> dict[str, Any]:
    """充值积分（厂商后台）。balance += amount；转正则清缓冲(欠账已被抵扣)。

    只收正数——负数会直接扣穿客户余额；扣减走 deduct_points。
    """
    amount = int(amount)
    if amount <= 0:
        return {"error": "充值额度必须是正数"}
    cap = int(os.getenv("VENDOR_RECHARGE_MAX", "5000000"))   # 单笔封顶
    if amount > cap:
        return {"error": f"单笔充值超上限 {cap:,} 积分——大额请分笔，或调 VENDOR_RECHARGE_MAX"}
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure_note_col(conn)   # 事务外补列(失败只丢用途明细,充值照常)
        async with conn.transaction():
            ent = await conn.fetchrow(
                "SELECT points_balance, points_grace_until FROM enterprises "
                "WHERE enterprise_id=$1 FOR UPDATE", enterprise_id)
            if not ent:
                return {"error": "企业不存在"}
            bal = int(ent["points_balance"] or 0) + amount
            grace = _grace_after(bal, ent["points_grace_until"])
            await conn.execute(
                "UPDATE enterprises SET points_balance=$1, points_grace_until=$2 WHERE enterprise_id=$3",
                bal, grace, enterprise_id)
            await _add_ledger(conn, enterprise_id, amount, reason, bal, note=note[:200])   # 操作者归因
    await clear_low_flag(int(enterprise_id))   # 充上钱→低额标记清掉
    return {"ok": True, "balance": bal}


# ── 客户积分预警(哨兵客户面)：余额跌破阈值→厂商告警(催费商机)+落低额标记。──
_LOW_TASKS: set[object] = set()


def _low_levels() -> list[int]:
    """预警阈值档(分)，env POINTS_WARN_LEVELS 可调，默认 5000/1000。"""
    try:
        vals = {int(x) for x in os.getenv("POINTS_WARN_LEVELS", "5000,1000").split(",") if x.strip()}
        return sorted(vals, reverse=True) or [5000, 1000]
    except Exception:  # noqa: BLE001
        return [5000, 1000]


def _low_points_watch(eid: int, old_bal: int, new_bal: int) -> None:
    """只在「从上方穿越阈值」那一刻报一次(不重复刷)。绝不反噬扣分主链路。

    三类关口：正余额预警档 / 进入欠费（由正跌到≤0，或新企业开通缓冲由 0 第一次欠下）/ 欠到透支上限一半。"""
    try:
        crossed = [lv for lv in _low_levels() if old_bal > lv >= new_bal]
        entered = old_bal > 0 >= new_bal or old_bal >= 0 > new_bal
        half = _overdraft_half_crossed(old_bal, new_bal)
        cust = [lv for lv in _customer_levels() if old_bal > lv >= new_bal]   # 客户侧提醒档（默认 2000）
        if not crossed and not entered and not half and not cust:
            return
        import asyncio as _a
        loop = _a.get_running_loop()
        coros: list[Any] = []
        if crossed or entered:
            coros.append(_low_points_alert(eid, new_bal, crossed))
        if half:
            coros.append(_overdraft_half_alert(eid, new_bal))
        if (cust or entered) and _hosted_customer_notice():
            coros.append(_customer_low_points_notice(eid, new_bal, cust))
        for c in coros:
            t = loop.create_task(c)
            _LOW_TASKS.add(t)
            t.add_done_callback(_LOW_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


def _customer_levels() -> list[int]:
    """客户侧提醒档（积分）：与客户机 points_reminder 同一个配置（POINTS_REMIND_LEVELS·默认 2000）。"""
    try:
        from poc_pharma.shared import points_reminder
        return points_reminder._levels()
    except Exception:  # noqa: BLE001
        return [2000]


def _hosted_customer_notice() -> bool:
    """只在中央多租户栈上替托管企业提醒（私有化客户机自己跑 points_reminder·不重复）。"""
    try:
        from poc_pharma.shared import tenant
        return tenant.is_multi_tenant_sync()
    except Exception:  # noqa: BLE001
        return False


async def _customer_low_points_notice(eid: int, bal: int, crossed: list[int]) -> None:
    """托管企业（只用网页、没有自己的即时通讯渠道）积分跌破提醒档 / 用完 → 进它自己的 Dashboard 通知中心（只给老板）；
    中央自家企业另走它已接入的渠道。话术与客户机同一条（只积分口径）。同一档一天一次。绝不抛。"""
    try:
        from poc_pharma.shared import ops_notify, points_reminder
        from poc_pharma.shared.webauth import _get_redis
        tag = "0" if bal <= 0 else str(min(crossed) if crossed else 0)
        r = await _get_redis()
        if not await r.set(f"points:remind:ent:{int(eid)}:{tag}", "1", nx=True, ex=86400):
            return
        if not await ops_notify.notify_boss_everywhere(points_reminder._message(bal, bal <= 0), eid=eid):
            await r.delete(f"points:remind:ent:{int(eid)}:{tag}")
    except Exception:  # noqa: BLE001
        pass


async def _is_test_ent(eid: int) -> bool:
    """巡检测试企业（shared/synthetic 统一判据·异步刷新）→ 厂商告警只进服务方后台并标「测试」，不推手机。判不了按真企业（照旧
    推）。"""
    try:
        from poc_pharma.shared import synthetic
        return await synthetic.is_synthetic_async(eid)
    except Exception:  # noqa: BLE001
        return False


async def _low_points_alert(eid: int, bal: int, crossed: list[int]) -> None:
    try:
        import json as _json
        import time as _time

        from poc_pharma.shared import alert_notify
        from poc_pharma.shared.webauth import _get_redis
        if bal <= 0:
            # 进入欠费：节流键固定（同一企业一天只报一次·不论这笔顺带跨过了哪些正余额档）
            level = f"已用完·进入欠费缓冲(缓冲到点或欠满 {overdraft_cap():,} 分即停)"
            key = f"points_low:{eid}:0"
        else:
            level = f"跌破 {min(crossed):,} 分"
            key = f"points_low:{eid}:{min(crossed)}"
        await alert_notify.alert(
            f"🪫 客户积分预警:企业#{eid} {level}",
            f"当前余额 {bal:,} 分。建议提醒客户充值(厂商台一键充值或发积分码)",
            key=key, throttle_sec=86400, enterprise_id=eid, test=await _is_test_ent(eid))
        r = await _get_redis()
        await r.set(f"points:low:{eid}",
                    _json.dumps({"balance": bal, "ts": int(_time.time())}), ex=7 * 86400)
    except Exception:  # noqa: BLE001
        pass


async def _overdraft_half_alert(eid: int, bal: int) -> None:
    """欠到透支上限一半：厂商告警（每企业每天一次）。只进厂商渠道，客户看不到。"""
    try:
        from poc_pharma.shared import alert_notify
        cap = overdraft_cap()
        await alert_notify.alert(
            f"🪫 客户欠费过半:企业#{eid} 已欠 {-int(bal):,} 分(上限 {cap:,} 分)",
            "欠满上限即停服务(与缓冲到点同样处理)。请尽快联系客户充值；"
            "若用量异常(疑似令牌外泄或脚本刷量)，可在厂商台停用该企业",
            key=f"points_od_half:{eid}", throttle_sec=86400, enterprise_id=eid, test=await _is_test_ent(eid))
    except Exception:  # noqa: BLE001
        pass


async def clear_low_flag(eid: int) -> None:
    """充值/兑码后清低额标记(尽力而为)。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.delete(f"points:low:{eid}")
    except Exception:  # noqa: BLE001
        pass


async def deduct_points(enterprise_id: int, pts: int, reason: str = "usage_deduct", note: str = "") -> bool:
    """从企业积分钱包扣 pts 分（核心·best-effort）。余额首次≤0→置缓冲。失败吞错、绝不影响对话。

    返回 是否真扣上了（usage 落库据此决定 points 列记多少——billed 必须=真扣的，系统/未归属调用不再虚增服务方后台"计费/
    利润"）。
    """
    pts = int(pts)
    if pts <= 0 or not enterprise_id:
        return False
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版不收积分：用量行照落库（次数 / 真实成本），钱包一分不动
        return False
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await _ensure_note_col(conn)   # 事务外补列(DDL 失败绝不回滚钱的事务)
            async with conn.transaction():
                ent = await conn.fetchrow(
                    "SELECT points_balance, points_grace_until FROM enterprises "
                    "WHERE enterprise_id=$1 FOR UPDATE", enterprise_id)
                if not ent:
                    return False
                bal = int(ent["points_balance"] or 0) - pts
                grace = _grace_after(bal, ent["points_grace_until"])
                await conn.execute(
                    "UPDATE enterprises SET points_balance=$1, points_grace_until=$2 "
                    "WHERE enterprise_id=$3", bal, grace, enterprise_id)
                await _add_ledger(conn, enterprise_id, -pts, reason, bal, note=note)
        _low_points_watch(int(enterprise_id), bal + pts, bal)   # 哨兵客户面:穿越阈值才报
        return True
    except Exception as exc:  # noqa: BLE001 - 扣分失败绝不影响对话
        print(f"[points] 扣分失败(忽略): {type(exc).__name__}")
        return False


async def deduct_for_operator(operator: str, pts: int, note: str = "") -> bool:
    """按 operator(飞书 open_id)→企业 扣 pts 积分（usage 单一咽喉调，积分已按模型算好）。

    查不到企业=系统调用/未绑定，不扣。pts 由 usage_tracker 按所用模型 points_for_usage 算出。
    返回 是否真扣上了（同 deduct_points·billed 对账用）。
    """
    if not operator or int(pts) <= 0:
        return False
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            eid = await conn.fetchval(
                "SELECT enterprise_id FROM app_users WHERE feishu_open_id=$1 AND enterprise_id IS NOT NULL",
                operator)
        if eid:
            return await deduct_points(int(eid), int(pts), note=note)
        return False
    except Exception as exc:  # noqa: BLE001
        print(f"[points] operator 扣分失败(忽略): {type(exc).__name__}")
        return False


async def points_state(enterprise_id: int) -> dict[str, Any]:
    """积分态：balance / ok(能否继续用) / in_grace(缓冲中) / grace_until。

    ok = 余额>0；或 余额≤0 但仍在缓冲内且没欠过透支上限。缓冲到点 或 欠过上限（余额 < -上限）
    → ok=False(硬停)，两者同样处理、对外同一套话术。这是中央网关闸/本地闸/界面积分状态的唯一判定。
    """
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版：所有积分闸恒放行（判定只有这一处，别处不用各改一遍）
        return {"balance": 0, "ok": True, "in_grace": False, "grace_until": None}
    from poc_pharma.db import db_client
    trial_only = False
    async with db_client.get_connection() as conn:
        ent = await conn.fetchrow(
            "SELECT points_balance, points_grace_until FROM enterprises WHERE enterprise_id=$1",
            enterprise_id)
        if ent and int(ent["points_balance"] or 0) <= 0:
            trial_only = await _trial_only(conn, enterprise_id)
    if not ent:
        return {"balance": 0, "ok": True, "in_grace": False, "grace_until": None}
    bal = int(ent["points_balance"] or 0)
    gu = ent["points_grace_until"]
    if bal > 0:
        return {"balance": bal, "ok": True, "in_grace": False, "grace_until": None}
    in_grace = bool(gu and datetime.now(UTC) < gu) and not over_overdraft_cap(bal) and not trial_only
    return {"balance": bal, "ok": in_grace, "in_grace": in_grace,
            "grace_until": gu.isoformat() if gu else None}


# 算「付过钱」的积分明细原因（在线充值 / 兑换码 / 服务方充值）——与中央自助开通漏斗 trial.PAID_REASONS 同一组（有锁）
PAID_REASONS = ("pay_recharge", "cdk_grant", "recharge")
_TRIAL_ONLY_SQL = (
    "SELECT EXISTS(SELECT 1 FROM points_ledger WHERE enterprise_id=$1 AND reason='trial_grant') "
    "AND NOT EXISTS(SELECT 1 FROM points_ledger WHERE enterprise_id=$1 AND reason = ANY($2::text[]))")


async def _trial_only(conn: Any, enterprise_id: int) -> bool:
    """只拿过体验积分、还没有任何充值 / 兑换记录的企业：不享受欠费缓冲，体验积分用到 0 即停；充值 / 兑换过一次就回到正常规则。
    原来自助开通（出厂开）送的 2000 用完后还会自动进缓冲、最多再欠到透支上限——没付过钱的企业这笔欠账收不回来。只在余额
    ≤ 0 时才查（正余额的热路径不多一次查询）；查不出来按「不是」处理（回到原规则）。"""
    try:
        return (await conn.fetchval(_TRIAL_ONLY_SQL, enterprise_id, list(PAID_REASONS))) is True
    except Exception:  # noqa: BLE001
        return False


# 顾客可见 reason 白名单（价格红线·厂商术语不外泄）：
# 内部 reason 码（gateway_usage/gateway_usage_probe 会泄「网关」架构术语；usage_deduct* 是内部字段名）
# 一律映射成中性顾客文案；任何不在册的码回落「系统计费」——原始码永不出后端到「我的积分」明细。
_REASON_PUBLIC: dict[str, str] = {
    "gateway_usage": "AI 用量",
    "gateway_usage_probe": "AI 用量",
    "usage_deduct": "AI 用量",
    "usage_deduct_dash": "AI 用量",
    "usage_deduct_bg": "AI 用量",       # 后台任务扣分（原来不在册→回落「系统计费」）
    "gateway_judge": "智能判断",        # 判断中继扣分（与网关备注、积分明细用途同一叫法）
    "cdk_grant": "激活码充值",
    "recharge": "充值",
    # 服务器算力三项不再统一叫「系统计费」，标题直接写用途（与 compute_billing.NOTE_* 同字·只许积分口径）
    "compute_render": "视频出片",
    "compute_media_ai": "素材识别",
    "compute_kb_ai": "资料识别",
    "compute_sandbox": "数据计算",     # 计算环境（AI 同事写程序算数）托管上按算力扣（与 sandbox_billing.NOTE 同字）
    # 在线充值到账 / 充值退款扣回 / 自助开通送的体验积分（与积分明细用途同字·只许积分口径）
    "pay_recharge": "在线充值",
    "pay_refund": "充值退款",
    "trial_grant": "体验积分",
}


def _public_reason(reason: str) -> str:
    """内部 reason 码 → 顾客可见中性文案。未知码回落「系统计费」，绝不透传原始码。"""
    return _REASON_PUBLIC.get((reason or "").strip(), "系统计费")


def _display_note(note: str) -> str:
    """老账本行的英文代号备注（「dispatch 服务」这类）读出来时换成现在的中文用途；换不了就原样（绝不因此读不出明细）。"""
    try:
        from poc_pharma.shared import usage_tracker
        return usage_tracker.display_note(note)
    except Exception:  # noqa: BLE001
        return note


async def recent_ledger(enterprise_id: int, limit: int = 50) -> list[dict[str, Any]]:
    """最近积分变动明细（充值 +/消耗 -/兑换）——给「我的积分」显示消耗记录。

    只回元数据（时间/增减/余额/原因），绝不回积分单价、绝不换算成钱（顾客算不出积分值多少钱）。
    reason 经 _public_reason 白名单过滤——内部码（gateway_usage 等）绝不透传，防泄「网关」等厂商术语。
    """
    from poc_pharma.db import db_client
    try:
        async with db_client.get_connection() as conn:
            await _ensure_note_col(conn)   # 老库先补列——否则 SELECT note 抛错被宽 except 吞成恒空(同款坑)
            # note 列真补不上(_NOTE_COL_OK=False)→退无 note 查询，账本别整个变空
            note_sel = "COALESCE(note,'') AS note" if _NOTE_COL_OK else "'' AS note"
            rows = await conn.fetch(
                f"SELECT delta, reason, balance_after, ts, {note_sel} FROM points_ledger "
                "WHERE enterprise_id=$1 ORDER BY ts DESC, id DESC LIMIT $2",
                enterprise_id, max(1, min(int(limit or 50), 1000)))
        out: list[dict[str, Any]] = []
        for r in rows:
            pub = _public_reason(str(r["reason"] or ""))
            note = str(r["note"] or "")
            if int(r["delta"]) < 0:      # 只有扣分行才可能是老写法的用途备注（充值 / 兑换行的备注是经办人等，绝不改）
                note = _display_note(note)
            # 标题已经写了用途（视频出片 / 素材识别 / 资料识别）→ 第二行不再重复同一个词
            out.append({"delta": int(r["delta"]), "reason": pub, "balance_after": int(r["balance_after"]),
                        "note": "" if note == pub else note, "at": r["ts"].isoformat() if r["ts"] else None})
        return out
    except Exception:  # noqa: BLE001 - 账本读不到不影响余额显示
        return []


async def operator_state(operator: str) -> dict[str, Any]:
    """按 operator(飞书 open_id)→企业 的积分态，给 bot 闸用。**fail-open**：

    无 operator(系统)/查不到企业/任何异常 → ok=True(放行)，绝不因积分逻辑误伤把 bot 打哑。
    只有「明确查到企业 且 余额≤0 且缓冲已过」才 ok=False(硬停)。
    """
    if not operator:
        return {"ok": True, "balance": None, "in_grace": False}
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            eid = await conn.fetchval(
                "SELECT enterprise_id FROM app_users WHERE feishu_open_id=$1 "
                "AND enterprise_id IS NOT NULL", operator)
        if not eid:
            return {"ok": True, "balance": None, "in_grace": False}
        return await points_state(int(eid))
    except Exception as exc:  # noqa: BLE001 - 积分查询失败 → 放行(fail-open)
        print(f"[points] operator 积分态查询失败(放行): {type(exc).__name__}")
        return {"ok": True, "balance": None, "in_grace": False}
