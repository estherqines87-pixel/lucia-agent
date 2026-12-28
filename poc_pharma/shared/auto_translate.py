"""后端数据值实时翻译。

界面切英文时，前端把后端返回的数据值（客户名/公司名/人名/任意文本）批量送来，
这里：Redis 缓存优先（同值只译一次、之后零延迟）→ 未命中调 Haiku 批量翻译 → 缓存。

价格红线正交：只翻译**展示文本**，绝不碰价格/合规判定/业务逻辑。fail-open：任何失败 → 回退原文，
绝不阻断 UI（顶多某条数据暂时显示原文）。专有名词（公司名/人名）按拼音、医药 B 端语境。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any

from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared.content_pack import text as content_text

_redis: Any = None
_client: Any = None
_TTL = 30 * 86400  # 译文缓存 30 天
_MODEL = os.getenv("TRANSLATE_MODEL") or _bt.LITE  # 便宜快；可 env 换便宜供应商
_MAX = 80           # 单批上限（防超长）


async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis
        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
        )
    return _redis


# 用途头：服务方后台给企业指派了模型时，中央网关见到这个用途（且没带自定义工具、型号不比指派的贵）就不改写型号，翻译照
# 旧用这里的便宜档；积分明细显示「翻译」。实时字幕用的是同一个客户端。
PURPOSE = "translate"


def _client_get() -> Any:
    global _client
    if _client is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        _client = AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY", ""),
                                 default_headers={"X-QK-Purpose": PURPOSE})
    return _client


def _key(text: str, to: str) -> str:
    return f"i18n:{to}:" + hashlib.md5(text.encode("utf-8")).hexdigest()


def _needs(text: str) -> bool:
    """只译含 CJK 的非空短文本（纯数字/英文/符号不送 LLM）。"""
    return bool(text and text.strip()) and bool(re.search(r"[一-鿿]", text)) and len(text) <= 120


async def translate_batch(texts: list[str], to: str = "en") -> dict[str, str]:
    """批量译：缓存优先 → 未命中调 LLM → 写缓存。返回 {原文: 译文}。fail-open（失败回退原文）。"""
    uniq = list(dict.fromkeys(t for t in (texts or []) if _needs(t)))[:_MAX]
    if not uniq:
        return {}
    out: dict[str, str] = {}
    miss: list[str] = []
    try:
        r = await _get_redis()
        cached = await r.mget([_key(t, to) for t in uniq])
        for t, c in zip(uniq, cached):
            if c:
                out[t] = c
            else:
                miss.append(t)
    except Exception:  # noqa: BLE001 - 缓存失败 → 全部走 LLM
        miss = uniq
    if miss:
        fresh = await _llm_translate(miss, to)
        for t in miss:
            out[t] = fresh.get(t) or t  # 缺失/失败 → 回退原文
        try:
            r = await _get_redis()
            pipe = r.pipeline()
            for t, en in fresh.items():
                if en and en != t:
                    pipe.set(_key(t, to), en, ex=_TTL)
            await pipe.execute()
        except Exception:  # noqa: BLE001 - 写缓存失败不影响返回
            pass
    return out


# 更多界面语言（与前端 i18n_langs.ts 同一张表）。人名 / 公司名：拉丁字母语言与韩 / 泰等一律拼音（与英文态同一规矩），日
# 语保留汉字原文。不在表里的代码原样交给模型（兼容旧调用）。
LANG_NAMES: dict[str, str] = {
    "en": "English", "ms": "Malay (Bahasa Melayu)", "ja": "Japanese", "ko": "Korean", "es": "Spanish", "de": "German",
    "fr": "French", "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "pl": "Polish", "th": "Thai", "vi": "Vietnamese",
    "id": "Indonesian (Bahasa Indonesia)"}
KEEP_HAN_NAMES = frozenset({"ja"})


async def _llm_translate(texts: list[str], to: str) -> dict[str, str]:
    """调 Haiku 批量译，返回 {原文: 译文}。任何异常 → 空（调用方回退原文）。"""
    if to not in LANG_NAMES:   # 目标语言只认登记表里的（它会写进给模型的指令里·不让外部任意字符串进去）
        return {}
    lang = LANG_NAMES[to]
    names = ("company/brand/store names and person names → keep the original Chinese characters; "
             if to in KEEP_HAN_NAMES else
             "company/brand/store names → pinyin (e.g. 康明商贸→Kangming Shangmao); person names → pinyin; ")
    sys = content_text("translate.ui_sys").format(lang=lang, names=names)
    try:
        client = _client_get()
        msg = await client.messages.create(
            model=_MODEL, max_tokens=2048,
            system=sys,
            messages=[{"role": "user", "content": json.dumps(texts, ensure_ascii=False)}],
        )
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(msg, "i18n")   # 补计费
        raw = "".join(getattr(b, "text", "") for b in msg.content).strip()
        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            return {}
        data = json.loads(m.group(0))
        return {k: str(v) for k, v in data.items() if isinstance(v, (str, int, float))}
    except Exception as exc:  # noqa: BLE001 - 翻译失败 fail-open
        print(f"[auto_translate] 翻译失败(回退原文): {type(exc).__name__}")
        return {}
