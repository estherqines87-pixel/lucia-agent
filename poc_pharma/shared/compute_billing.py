"""算力计费（服务端在我们这里的客户，服务器出片按出片时长扣积分、素材 AI 识别按用量扣积分·私有化客户用自己的机器，不收）。

**只在 hosted（中央多租户栈）生效**：`hosting.is_hosted()` 为假时本模块所有扣分函数直接返回 0、不碰数据库、不碰 Redis
（私有化逐字节不变·锁）。判定只看服务器配置，应用端 / 网页 / 请求里任何字段都改变不了它。

成本（USD）：
- 服务器出片 = 机器时价 × 每分钟 1080p30 出片耗时 ÷ 3600 × 出片分钟数 × 工作量系数
  （工作量系数与 content_jobs.render_budget_s 同一公式：每个合成组 (短边/1080)² × 帧率档 × HDR 2 倍 × (1 + 0.35×(路数−1))）；
- 素材 AI 识别 = 机器时价 × (张数 × 每张耗时 + 讲话分钟 × 每分钟耗时) ÷ 3600。与 points.points_for_usage 同一套（三个
真值只在中央 env，本源码里没有）。出片按次向上取整（至少 1 分）；识别一次远不到 1 分 → points.accrue_points 按企业累计
满 1 分才扣（与判断引擎同口径）。

单价来源：服务方后台（中央 Redis `vendor:compute_rates`）> env > 默认（默认值的依据见 DEFAULTS 注释与方案 6.3）。
扣分走现有咽喉 points.deduct_points（钱的事务 / 低余额提醒 / 透支告警全复用）；出片 / 识别前查 points.points_state
（与网关 402、透支封顶同一个判定）。积分明细只写「视频出片」「素材识别」「资料识别」（只许积分口径·锁）。

**计费总开关**：服务方后台 `vendor:compute_rates` 里的 `enabled` > env`COMPUTE_BILLING` > 默认 DEFAULT_ENABLED。关着 =
所有扣分函数返回 0、出片 / 识别前也不因积分拦（与私有化走同一条路）。实测已做（DEFAULTS 注释【实测 】）→ 默认开，服务
方后台随时能关。

知识库本机识别（第 5 条）：hosted 上知识库入库时交本机识别服务（kbvision）看图 / 认字 / 转写的用量，按素材识别同一套单
价扣分（charge_kb_ai·明细写「资料识别」）；用量由 kb_vision.meter() 只数「识别服务真跑成了」的张数与分钟。
"""
from __future__ import annotations

import json
import math
import os
import time
from typing import Any

# ── 默认单价（env 可覆盖·服务方后台可覆盖）────────────────────────────────────
# COMPUTE_USD_PER_HOUR：【推断】云上同档按需价——AWS c7i.4xlarge（16 vCPU）约 $0.71/h、g6.xlarge（1×L4 GPU）约 $0.80/h，
#   取高者；中央现在是自有工作站（20 线程 + RTX 4070），电费折旧低于此。按云价收 = 将来上云也不亏。上云后按账单改。
#   RENDER_SECS_PER_MIN：【实测 ·中央这台（i5-14600K 20 线程 + RTX 4070·WSL 11GB）·线上主服务同一个镜像起一次性临时容器
#   （不连网·6g）·short_video.render 真出片·每档 3 次取中位】60 秒 16:9 1080p30 成片 = 3 张 1200 万像素照片（12 秒·缓推
#   缓拉）+ 3 段 1080p30 视频（8 秒）+ 每镜头字幕 + 程序配乐 + 转场：CPU 113.5 秒（0.53 倍速）；本分支代码顶进同一镜像
#   再测106.7 秒；4K 同一条 385 秒（工作量系数公式算 4 倍·实测 3.4 倍·公式略高 = 不亏）。分项（各 60 秒·最快一次）：全
#   照片 44–49 秒、全视频 212 秒、那次的「20 秒两张照片」今天 49.8 秒/分钟。默认取「照片 + 视频混剪」这一档（两次里高的）
#   并上取 = 114。RENDER_SECS_PER_MIN_IMAGE / _VIDEO：同一同批实测的分项——全照片 44–49 取高 = 49、全视频 212。成片规格
#   里每个镜头带 kind（image / video）与 dur：每分钟耗时 = 照片秒数占比 × 49 + 视频秒数占比 × 212。校准：上面那条混剪照
#   片 36 秒 / 视频 24 秒 → 0.6×49 + 0.4×212 = 114.2，实测 113.5–116.3（吻合）。认不出 kind 的镜头 / 没有镜头信息 → 混
#   剪单价 114。NVENC：中央编排里主服务本来就没分到显卡；临时容器里把显卡交进去，编码器试编也没通过（hw=false·全程
#   libx264）→ 服务器出片实际就是 CPU，按 CPU 收。（原值 32 只测了两张照片的短片，视频镜头的解码与合成没算进去 → 混剪会
#   少收约 3/4。MEDIA_AI_SECS_PER_IMAGE。MEDIA_AI_SECS_PER_MIN：逐条发（素材识别 15 秒一段的形态）中文 5.4 秒/分钟、马
#   来语 4.4；拼成长录音按 600 秒一段发（知识库长录音的形态）中文 8.6、马来语 3.1；首次加载模型另需 4.5–8.9 秒（不计）。
#   默认取最贵的「中文长录音」并上取 = 9。参考：没有显卡时聊天档（中文也走Qwen3-ASR）15.1 秒/分钟；后台档中文 FireRed
#   在 CPU 上约 175 秒/分钟（选型报告）——中央有显卡，按显卡收。（注：中文 + 马来语放在同一个 6g 容器里连着跑时，三个模
#   型同时常驻会撞内存上限、换页后每条慢到 20–60 秒——已分开重跑。）
DEFAULTS: dict[str, float] = {
    "usd_per_hour": 0.80,
    "render_secs_per_min": 114.0,
    "render_secs_per_min_image": 49.0,
    "render_secs_per_min_video": 212.0,
    "ai_secs_per_image": 0.8,
    "ai_secs_per_min": 9.0,
}
ENV_KEYS: dict[str, str] = {
    "usd_per_hour": "COMPUTE_USD_PER_HOUR",
    "render_secs_per_min": "RENDER_SECS_PER_MIN",
    "render_secs_per_min_image": "RENDER_SECS_PER_MIN_IMAGE",
    "render_secs_per_min_video": "RENDER_SECS_PER_MIN_VIDEO",
    "ai_secs_per_image": "MEDIA_AI_SECS_PER_IMAGE",
    "ai_secs_per_min": "MEDIA_AI_SECS_PER_MIN",
}
# 服务方后台可设的取值范围（防手滑：0 = 白送 / 天价 = 误扣）
RANGES: dict[str, tuple[float, float]] = {
    "usd_per_hour": (0.05, 50.0),
    "render_secs_per_min": (1.0, 3600.0),
    "render_secs_per_min_image": (1.0, 3600.0),
    "render_secs_per_min_video": (1.0, 3600.0),
    "ai_secs_per_image": (0.05, 120.0),
    "ai_secs_per_min": (0.1, 600.0),
}
REDIS_KEY = "vendor:compute_rates"
_VENDOR: dict[str, float] = {}
_VENDOR_ON: dict[str, bool] = {}        # 服务方后台的计费总开关（{"enabled": bool}·没设过 = 空）
_VENDOR_AT = [0.0]
_REFRESH_S = 60.0

# 计费总开关：实测已完成（见 DEFAULTS 注释）→ 默认开；服务方后台 enabled 字段 > env COMPUTE_BILLING > 这个默认。关着 =
# 所有扣分函数返回 0、出片 / 识别前不因积分拦。
DEFAULT_ENABLED = True
ENABLED_ENV = "COMPUTE_BILLING"

# 积分明细备注（顾客可见面·只许积分口径：不出现 tokens / 美元 / 模型名 / 机器 / 秒数）
NOTE_RENDER = "视频出片"
NOTE_MEDIA_AI = "素材识别"
NOTE_KB_AI = "资料识别"                 # 知识库入库时的本机识图 / 认字 / 转写
REASON_RENDER = "compute_render"
REASON_MEDIA_AI = "compute_media_ai"
REASON_KB_AI = "compute_kb_ai"

# 给界面的固定文字（中文原文·英/马在前端词典·锁）
MSG: dict[str, str] = {
    "no_points_render": "积分不足，服务器暂时不能出片：请充值，或打开 Lucia 应用端用自己的电脑出片",
    # 知识库（hosted）：积分不够时文件照常入库，只是不做精读 / 不识别
    "kb_no_points": "积分不足，这份资料没有做精读（扫描件、图表、照片里的内容）：充值后重新上传这一份即可补上",
    "kb_no_points_scan": "积分不足，暂时不能识别这份扫描件或图片：请充值后重新上传这一份",
    "kb_no_points_media": "积分不足，这段音视频暂时没有转写：请充值后重新上传这一份",
}


def _env_on() -> bool | None:
    raw = (os.getenv(ENABLED_ENV) or "").strip().lower()
    if raw in ("1", "true", "on", "yes"):
        return True
    if raw in ("0", "false", "off", "no"):
        return False
    return None


def enabled() -> bool:
    """计费总开关的生效值：服务方后台 > env > 默认（读进程缓存·同步·零 IO）。"""
    v = _VENDOR_ON.get("enabled")
    if isinstance(v, bool):
        return v
    e = _env_on()
    return DEFAULT_ENABLED if e is None else e


def enabled_source() -> str:
    if isinstance(_VENDOR_ON.get("enabled"), bool):
        return "vendor"
    return "env" if _env_on() is not None else "default"


# ── 单价 ──────────────────────────────────────────────────────────────────
def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _in_range(key: str, v: float | None) -> bool:
    lo, hi = RANGES[key]
    return v is not None and lo <= v <= hi


def rates() -> dict[str, float]:
    """生效单价：服务方后台（中央 Redis·进程内缓存）> env > 默认。env 非法 / 越界 → 默认（手滑不让计费失效）。"""
    out: dict[str, float] = {}
    for k, dv in DEFAULTS.items():
        v = _VENDOR.get(k)
        if not _in_range(k, v):
            e = _num((os.getenv(ENV_KEYS[k]) or "").strip() or None)
            v = e if _in_range(k, e) else dv
        out[k] = float(v if v is not None else dv)
    return out


def sources() -> dict[str, str]:
    """每个单价从哪来（vendor / env / default）——服务方后台显示用。"""
    out: dict[str, str] = {}
    for k in DEFAULTS:
        if _in_range(k, _VENDOR.get(k)):
            out[k] = "vendor"
        elif _in_range(k, _num((os.getenv(ENV_KEYS[k]) or "").strip() or None)):
            out[k] = "env"
        else:
            out[k] = "default"
    return out


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def refresh(force: bool = False) -> None:
    """从中央 Redis 读服务方后台设的单价进进程缓存（60 秒一次·读不到保留旧值）。只在 hosted 上有意义。"""
    if not force and time.monotonic() - _VENDOR_AT[0] < _REFRESH_S:
        return
    _VENDOR_AT[0] = time.monotonic()
    try:
        raw = await (await _redis()).get(REDIS_KEY)
    except Exception:  # noqa: BLE001 Redis 抖动：沿用缓存
        return
    data: Any = None
    if raw:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
    _VENDOR.clear()
    _VENDOR_ON.clear()
    if isinstance(data, dict):
        for k in DEFAULTS:
            v = _num(data.get(k))
            if _in_range(k, v):
                _VENDOR[k] = float(v)  # type: ignore[arg-type]
        if isinstance(data.get("enabled"), bool):
            _VENDOR_ON["enabled"] = bool(data["enabled"])


class RateError(ValueError):
    """服务方后台设的单价不合法（给厂商看的人话）。"""


_UNSET = object()


async def set_rates(patch: dict[str, Any], *, by: str = "") -> dict[str, float]:
    """服务方后台改单价 / 计费总开关：只认 DEFAULTS 里的单价键（范围校验）+ enabled（只能是开 / 关）；值给 None = 清掉这一项
    （回落 env / 默认）。返回改后的生效单价（总开关看 enabled()）。"""
    clean: dict[str, float | None] = {}
    on: Any = _UNSET
    for k, v in (patch or {}).items():
        if k == "enabled":
            if v is not None and not isinstance(v, bool):
                raise RateError("enabled 只能是开（true）或关（false）")
            on = v
            continue
        if k not in DEFAULTS:
            continue
        if v is None:
            clean[k] = None
            continue
        f = _num(v)
        if not _in_range(k, f):
            lo, hi = RANGES[k]
            raise RateError(f"{k} 要在 {lo}～{hi} 之间")
        clean[k] = f
    await refresh(force=True)
    cur: dict[str, Any] = dict(_VENDOR)
    for k, f in clean.items():
        if f is None:
            cur.pop(k, None)
        else:
            cur[k] = f
    cur_on: dict[str, bool] = dict(_VENDOR_ON)
    if on is not _UNSET:
        if on is None:
            cur_on.pop("enabled", None)
        else:
            cur_on["enabled"] = bool(on)
    r = await _redis()
    await r.set(REDIS_KEY, json.dumps({**cur, **cur_on, "by": str(by or "")[:80], "at": int(time.time())}))
    _VENDOR.clear()
    _VENDOR.update({k: float(v) for k, v in cur.items()})
    _VENDOR_ON.clear()
    _VENDOR_ON.update(cur_on)
    _VENDOR_AT[0] = time.monotonic()
    return rates()


# ── 成本 ──────────────────────────────────────────────────────────────────
def _fps_factor(fps: Any) -> float:
    """与 content_jobs.render_budget_s 同一帧率档：47～60 帧按 2、更低按 1、高于 60 按实际帧数 / 30。"""
    from poc_pharma.shared import video_presets as vp
    try:
        fr = float(vp.fps_fraction(vp.parse_fps(fps))) if str(fps) not in vp.FPS_MODES else 30.0
    except (vp.PresetError, TypeError, ValueError):
        fr = 30.0
    f = fr if fr > 60.5 else (60.0 if fr >= 47 else 30.0)
    return f / 30.0


def render_work(rspec: dict[str, Any]) -> float:
    """这份成片规格的工作量系数（1.0 = 1080p30 SDR 单路）。与 render_budget_s 同一公式（不另起一套）。"""
    ff = _fps_factor(rspec.get("fps"))
    work = 0.0
    for g in [rspec, *(rspec.get("also") or [])]:
        if not isinstance(g, dict):
            continue
        ss = int(g.get("short_side") or 1080)
        encs = g.get("encodes") or []
        hdr = any(isinstance(e, dict) and (e.get("hdr") or "sdr") != "sdr" for e in encs)
        n = max(1, len(encs))
        work += (ss / 1080.0) ** 2 * ff * (2.0 if hdr else 1.0) * (1 + 0.35 * (n - 1))
    return max(work, 0.05)


def render_secs_per_min(rspec: dict[str, Any]) -> float:
    """这份成片每分钟的出片耗时（1080p30 SDR 单路口径）：照片与视频分开定价——按镜头 kind / dur 加权；kind 认不出的镜头按混剪
    单价算；规格里一个镜头都没有 → 混剪单价。"""
    r = rates()
    secs = total = 0.0
    for sh in rspec.get("shots") or []:
        if not isinstance(sh, dict):
            continue
        d = _num(sh.get("dur"))
        d = d if d is not None and d > 0 else 3.0          # 与 content_jobs.render_budget_s 同一缺省
        k = sh.get("kind")
        rate = (r["render_secs_per_min_video"] if k == "video" else
                r["render_secs_per_min_image"] if k == "image" else r["render_secs_per_min"])
        secs += d * rate
        total += d
    return secs / total if total > 0 else r["render_secs_per_min"]


def render_cost_usd(rspec: dict[str, Any], duration_s: float) -> float:
    r = rates()
    minutes = max(0.0, float(duration_s or 0)) / 60.0
    return r["usd_per_hour"] * render_secs_per_min(rspec) / 3600.0 * minutes * render_work(rspec)


def media_ai_cost_usd(images: int = 0, audio_minutes: float = 0.0) -> float:
    r = rates()
    secs = max(0, int(images)) * r["ai_secs_per_image"] + max(0.0, float(audio_minutes)) * r["ai_secs_per_min"]
    return r["usd_per_hour"] * secs / 3600.0


def points_float(cost_usd: float) -> float:
    """成本 → 积分（不取整）：与 points.points_for_usage 同一套（真值在中央）。"""
    from poc_pharma.shared import points
    return float(cost_usd) * points.usd_cny() * points._markup() / max(points.yuan_per_point(), 1e-9)


# ── 闸 + 扣分 ─────────────────────────────────────────────────────────────
async def allowed(eid: int | None) -> bool:
    """这家企业现在能不能用服务器算力（出片 / 素材识别 / 资料识别）。private / 计费总开关关着 → 恒 True（不收也不拦）；
    hosted → points.points_state(eid).ok（与网关 402 / 透支封顶同一个判定）。查不到 → 放行（与 service_base 积分闸同口径·fail-open）。"""
    if not await billable(eid):
        return True
    try:
        from poc_pharma.shared import points
        return bool((await points.points_state(int(eid))).get("ok", True))  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001
        return True


def is_billable(eid: int | None) -> bool:
    """这一笔要不要计费：只有 hosted、计费总开关开着、且归属企业明确（读进程缓存·同步）。"""
    from poc_pharma.shared import hosting
    return hosting.is_hosted() and enabled() and bool(eid) and int(eid or 0) > 0


async def billable(eid: int | None) -> bool:
    """同 is_billable，但 hosted 时先刷一下服务方后台设置（总开关刚被关掉也立刻认）。private 不碰 Redis（锁）。"""
    from poc_pharma.shared import hosting
    if not hosting.is_hosted() or not eid or int(eid or 0) <= 0:
        return False
    await refresh()
    return enabled()


async def estimate_render(eid: int | None, rspec: dict[str, Any], duration_s: float) -> int:
    """这份规格交服务器出大约扣几分（与 charge_render 同一公式·只估不扣）。不计费（private / 总开关关着）→ 0。"""
    if not await billable(eid):
        return 0
    try:
        return max(1, int(math.ceil(points_float(render_cost_usd(rspec, duration_s)))))
    except Exception:  # noqa: BLE001
        return 0


async def _record_usage(agent: str, pts: int, cost_micro: int, eid: int | None = None) -> None:
    """失败只记日志。审计 C：行上带企业号（enterprise_id 列 + operator=`ent:{企业号}`·主键含 operator 才不会两家撞成一行），
    服务方后台「按企业拆账」里算力积分才归得到那家（原来 operator 空 → 全部落「系统 / 未归属」）。巡检测试企业照
    usage_tracker的口径写 synthetic: 前缀 = 不进任何服务方后台统计。"""
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import usage_tracker
        ent = int(eid) if eid and int(eid) > 0 else None
        op = f"{usage_tracker.ENT_OPERATOR_PREFIX}{ent}" if ent else ""
        if ent:
            try:
                from poc_pharma.shared import synthetic
                if ent in await synthetic.eids():
                    op = f"{synthetic.OPERATOR_PREFIX}{ent}"
            except Exception:  # noqa: BLE001
                pass
        async with db_client.get_connection() as conn:
            await usage_tracker.ensure_columns(conn)
            await conn.execute(
                "INSERT INTO vendor_usage(day, instance_id, operator, agent, model, calls, "
                "in_tokens, out_tokens, cache_read_tokens, points, cost_micro_usd, enterprise_id) "
                "VALUES (CURRENT_DATE, $1, $5, $2, 'compute', 1, 0, 0, 0, $3, $4, $6) "
                "ON CONFLICT (day, instance_id, operator, agent, model) DO UPDATE SET "
                "calls = vendor_usage.calls + 1, points = vendor_usage.points + EXCLUDED.points, "
                "cost_micro_usd = vendor_usage.cost_micro_usd + EXCLUDED.cost_micro_usd, "
                "enterprise_id = COALESCE(vendor_usage.enterprise_id, EXCLUDED.enterprise_id)",
                usage_tracker.instance_id(), agent, int(pts), int(cost_micro), op, ent)
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_billing] 用量落库失败(忽略): {type(exc).__name__}")


async def _deduct(eid: int, pts: int, reason: str, note: str) -> int:
    from poc_pharma.shared import points
    if pts <= 0:
        return 0
    return pts if await points.deduct_points(int(eid), int(pts), reason=reason, note=note) else 0


async def charge_render(eid: int | None, rspec: dict[str, Any], duration_s: float) -> int:
    """服务器出完一条（终版或草稿预览）后扣分。返回真扣的积分（private / 总开关关着 / 归属不明 → 0·不碰库）。"""
    if not await billable(eid):
        return 0
    try:
        cost = render_cost_usd(rspec, duration_s)
        pts = max(1, int(math.ceil(points_float(cost))))
        got = await _deduct(int(eid), pts, REASON_RENDER, NOTE_RENDER)  # type: ignore[arg-type]
        await _record_usage("render", got, int(round(cost * 1_000_000)), int(eid))  # type: ignore[arg-type]
        return got
    except Exception as exc:  # noqa: BLE001 计费 best-effort·绝不让已出好的成片变失败
        print(f"[compute_billing] 出片计费失败(忽略): {type(exc).__name__}")
        return 0


async def _charge_ai(eid: int | None, images: int, audio_minutes: float, *, key: str, reason: str, note: str,
                     agent: str) -> int:
    if not await billable(eid) or (images <= 0 and audio_minutes <= 0):
        return 0
    try:
        from poc_pharma.shared import points
        cost = media_ai_cost_usd(images, audio_minutes)
        pf = points_float(cost)
        whole = await points.accrue_points(f"{key}:{int(eid)}", pf)  # type: ignore[arg-type]
        if whole is None:            # Redis 不可用 → 逐次向上取整（宁多不漏·与判断入账同口径）
            whole = int(math.ceil(pf))
        got = await _deduct(int(eid), int(whole), reason, note) if whole else 0  # type: ignore[arg-type]
        await _record_usage(agent, got, int(round(cost * 1_000_000)), int(eid))  # type: ignore[arg-type]
        return got
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_billing] 识别计费失败(忽略): {type(exc).__name__}")
        return 0


async def charge_media_ai(eid: int | None, *, images: int = 0, audio_minutes: float = 0.0) -> int:
    """素材 AI 识别做完一个阶段后扣分（看图按张、讲话按分钟）。不足 1 分先按企业累计。返回这次真扣的整数分。"""
    return await _charge_ai(eid, images, audio_minutes, key="compute:ai:frac", reason=REASON_MEDIA_AI,
                            note=NOTE_MEDIA_AI, agent="media_ai")


async def charge_kb_ai(eid: int | None, *, images: int = 0, audio_minutes: float = 0.0) -> int:
    """知识库入库时本机识别服务做完一份后扣分（与素材识别同一套单价：看图 / 认字按张、转写按分钟）。不足 1 分先按企业累计（与
    素材识别各记各的·明细写「资料识别」）。private / 总开关关着 → 0、不碰库。"""
    return await _charge_ai(eid, images, audio_minutes, key="compute:kb:frac", reason=REASON_KB_AI,
                            note=NOTE_KB_AI, agent="kb_ai")


def vendor_view() -> dict[str, Any]:
    """服务方后台：单价（出片含照片 / 视频分项）+ 来源 + 默认值 + 取值范围 + 计费总开关（厂商专属·不下发客户）。"""
    from poc_pharma.shared import hosting
    return {"rates": rates(), "sources": sources(), "defaults": dict(DEFAULTS),
            "ranges": {k: list(v) for k, v in RANGES.items()}, "hosted": hosting.is_hosted(),
            "enabled": enabled(), "enabled_source": enabled_source(), "enabled_default": DEFAULT_ENABLED}


__all__ = ["DEFAULTS", "DEFAULT_ENABLED", "ENV_KEYS", "MSG", "NOTE_KB_AI", "NOTE_MEDIA_AI", "NOTE_RENDER", "RANGES",
           "RateError", "allowed", "billable", "charge_kb_ai", "charge_media_ai", "charge_render", "enabled",
           "enabled_source", "estimate_render", "is_billable", "media_ai_cost_usd", "points_float", "rates", "refresh",
           "render_cost_usd", "render_secs_per_min", "render_work", "set_rates", "sources", "vendor_view"]
