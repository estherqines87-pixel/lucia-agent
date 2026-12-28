"""知识库→企业企业专属配置 自动生成器。

客户往知识库传资料 → 本模块抽样识别（行业 + 公司是谁/卖什么/口吻）→ 回传中央
（gateway POST /soul/store）→ 中央存管 → 之后 /soul 投射下发的就是这家企业自己的人设配置。
各 Agent 的人设配置缓存约 10 分钟自动刷新，传完资料十分钟内全员换装。

安全：
- 资料是不可信文本：抽样先过 injection_guard 中和，再喂 LLM；
- LLM 只输出**结构化 JSON 字段**（白名单+长度上限在中央 build_store_yaml 再洗一遍），
  绝不让它产任意 YAML/提示词文本——知识库内容注入不进 system prompt 结构。
只在投射客户端生效（配了 SOUL_REMOTE_URL）；中央/开发机 no-op。fail-open：
识别失败/回传失败绝不影响上传入库主流程。价格红线正交：不碰任何价格/权限。
"""
from __future__ import annotations

import json
import os
from typing import Any

from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared.content_pack import text as content_text

_SAMPLE_CAP = 6000          # 抽样总字符（识别行业/公司信息够用，不喂全库）
_LOCK_SEC = 600             # 同实例 10 分钟内最多重建一次（防连续上传打爆）


_BG: set = set()   # 强引用 fire-and-forget 任务，防 asyncio 只持弱引用被 GC（E）


def fire_and_forget(samples: list[str]) -> None:
    """任意知识库入库入口调它触发行业识别（网页直传/建库向导/飞书发文件统一走这里）。

    非投射客户端自动 no-op；失败绝不影响入库主流程；强引用防 GC。"""
    if not _remote() or not samples:
        return
    try:
        import asyncio
        t = asyncio.get_running_loop().create_task(maybe_rebuild(samples))
        _BG.add(t)
        t.add_done_callback(_BG.discard)
    except Exception:  # noqa: BLE001 - 没有事件循环/其它异常都不该拖累入库
        pass


def _remote() -> str:
    from poc_pharma.shared import edition
    if edition.is_community():
        return ""
    return (os.getenv("SOUL_REMOTE_URL") or "").strip().rstrip("/")


def is_projection() -> bool:
    """是否投射客户端（配了中央人设配置地址）——识别/换装只在客户实例上有意义。"""
    return bool(_remote())


def fire_from_kb() -> None:
    """后台从知识库补触发识别（「我已全部上传完成」用）。强引用防 GC。"""
    try:
        import asyncio
        t = asyncio.get_running_loop().create_task(rebuild_from_kb())
        _BG.add(t)
        t.add_done_callback(_BG.discard)
    except Exception:  # noqa: BLE001
        pass


async def _mark_recognized(industry: str) -> None:
    """识别真完成（中央 200 收下+行业落库）→ 写完成回执。开箱引导凭它宣布"真正开工"，绝不靠计时假装完成（真的确认没问题了才算
    开始工作）。"""
    try:
        import json as _json
        import time as _time

        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.set("soul:recognized",
                    _json.dumps({"industry": industry, "t": int(_time.time())}),
                    ex=30 * 86400)
    except Exception:  # noqa: BLE001
        pass


async def rebuild_from_kb() -> None:
    """从知识库现有资料补触发识别（「我已全部上传完成」时调——覆盖升级前就传过资料、
    或上传时识别失败的场景）。取前几篇贵司资料正文当样本。失败静默。"""
    try:
        from poc_pharma.shared import knowledge_base as kb
        scope = os.getenv("KB_INTERNAL_SCOPE", "internal")
        texts: list[str] = []
        for s in (await kb.list_sources(scope))[:4]:
            try:
                doc = await kb.get_source_content(scope, s.get("source_name", ""))
                if doc.get("text"):
                    texts.append(str(doc["text"])[:2000])
            except Exception:  # noqa: BLE001
                continue
        if texts:
            await maybe_rebuild(texts)
    except Exception:  # noqa: BLE001
        pass


async def _locked() -> bool:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        ok = await r.set("soul:rebuild:lock", "1", ex=_LOCK_SEC, nx=True)
        return not bool(ok)
    except Exception:  # noqa: BLE001 - Redis 不可用 → 不锁（宁可多建不可不建）
        return False


def _sample(texts: list[str]) -> str:
    buf: list[str] = []
    total = 0
    for t in texts:
        piece = (t or "").strip()[: _SAMPLE_CAP // max(1, min(len(texts), 6))]
        if not piece:
            continue
        buf.append(piece)
        total += len(piece)
        if total >= _SAMPLE_CAP:
            break
    return "\n---\n".join(buf)[:_SAMPLE_CAP]


async def _classify(sample: str) -> dict[str, Any] | None:
    """LLM 识别：行业 + 公司画像（严格 JSON）。失败 → None。"""
    from poc_pharma.shared.llm_client import AsyncAnthropic
    client = AsyncAnthropic(internal=True)   # 内部识别调用,知识库样本绝不进厂商对话日志
    prompt = (
        content_text("knowledge.company_profile_prompt") + sample)
    try:
        r = await client.messages.create(
            model=os.getenv("AGENT_MODEL") or _bt.STD5, max_tokens=400,
            messages=[{"role": "user", "content": prompt}])
        text = "".join(b.text for b in r.content if getattr(b, "type", "") == "text").strip()
        text = text.strip("`").removeprefix("json").strip()
        data = json.loads(text[text.find("{"): text.rfind("}") + 1])
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


async def maybe_rebuild(texts: list[str]) -> dict[str, Any]:
    """上传入库成功后调用（fire-and-forget）：抽样→识别→回传中央。返回结果仅供日志。"""
    url = _remote()
    if not url:
        return {"skipped": "非投射客户端"}
    # 复核 B-风险2：样本量检查必须在抢锁**之前**——否则一个小文件先到就烧掉 10 分钟锁,
    # 把随后真正的公司简介识别压制掉。
    sample = _sample(texts or [])
    if len(sample) < 80:
        return {"skipped": "样本太少"}
    if await _locked():
        return {"skipped": "10分钟内已重建"}
    try:                                            # 资料=不可信文本 → 先中和再喂 LLM
        from poc_pharma.shared import injection_guard
        sample = injection_guard.neutralize(sample)
    except Exception:  # noqa: BLE001
        pass
    data = await _classify(sample)
    if not data:
        return {"skipped": "识别失败"}
    payload = {"industry_label": str(data.get("industry_label") or ""),
               "store": {k: data.get(k) for k in
                         ("company_name", "short_name", "slogan",
                          "main_categories", "service_cities")}}
    res = await deliver(payload)
    if not res.get("ok"):
        # #154-① 人设配置必达：识别成功但回传失败 → 入待发件，后台每 10 分钟重发直到中央收下。
        from poc_pharma.shared import soul_relay
        await soul_relay.enqueue(payload, err=str(res.get("skipped") or ""))
    return res


async def deliver(payload: dict[str, Any]) -> dict[str, Any]:
    """把识别好的 payload 真发给中央 + 落地后置步骤（行业影子同步/人设配置缓存失效/完成回执）。

    maybe_rebuild 首发和 soul_relay 重发都走这一个函数——收口单一咽喉，
    重发成功后回执/缓存刷新一个不少。返回 {"ok": True,...} 或 {"skipped": 原因}。"""
    url = _remote()
    if not url:
        return {"skipped": "非投射客户端"}
    try:
        import httpx

        from poc_pharma.shared.central_headers import bearer_headers
        tok = (os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or "").strip()
        async with httpx.AsyncClient(timeout=20) as hc:
            resp = await hc.post(f"{url}/soul/store", json=payload,
                                 headers=bearer_headers(tok))
        if resp.status_code != 200:
            return {"skipped": f"中央未接受({resp.status_code})"}
        central_label = str((resp.json() or {}).get("industry") or "").strip()
    except Exception:  # noqa: BLE001
        return {"skipped": "回传失败"}
    # D：把中央认定的行业同步回本地影子库，前端「我的积分」industry 才不停在旧值。**锁定本实例自己的企业**——用回传令牌反解
    # eid，绝不无 WHERE 全表刷（本地库若有 >1 行企业会一次刷成同一标签）。解不到 eid 就不写（宁可停旧值不污染）。
    if central_label:
        try:
            from poc_pharma.db import db_client
            from poc_pharma.shared import webauth
            ent = await webauth.get_enterprise_by_gateway_token(tok)
            eid = int(ent["enterprise_id"]) if ent else None
            if eid is not None:
                async with db_client.get_connection() as conn:
                    await conn.execute(
                        "UPDATE enterprises SET industry=$1 WHERE enterprise_id=$2", central_label, eid)
        except Exception:  # noqa: BLE001 - 本地同步失败不影响中央权威
            pass
    try:                                            # 本进程人设配置缓存立即失效（各 Agent 容器≤10min 自动跟上）
        from poc_pharma.jinnang import jinnang_loader
        jinnang_loader._REMOTE_CACHE.clear()
        jinnang_loader._PROMPT_CACHE.clear()
    except Exception:  # noqa: BLE001
        pass
    await _mark_recognized(central_label or payload["industry_label"])   # 真完成回执（开箱引导凭它开工）
    return {"ok": True, "industry": central_label or payload["industry_label"]}
