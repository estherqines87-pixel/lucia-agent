"""销售通话质检——**整个功能出厂关**：录音要合规、要客户同意（启用前请自行确认当地规定）。

开了以后做什么（全程本机、确定性规则·不让 AI 判对错·不上云）：
- 输入：一通电话的分段转写 `[{speaker, start, end, text}]`（录音文件 → 本机分段转写 + 分人·分人接口 `shared/diarize.py` 归识别那一批，
  没有就当一个人）或直接贴文字；**每一通都要质检发起人勾「客户已同意录音」**（谁勾的、什么时候记进结果）。
- 查三类：① **乱承诺价格 / 违规承诺**——「最低价 / 保证 / 包退包换 / 返点 / 回扣 / 私下 / 打几折 / 送……」这类说法出现在哪一段；
  提到受管制 / 敏感品名又报了价 = 高风险（价格红线·结果里的价格数字一律抹掉·`rx_scrub` 再兜一道）；
  ② **绝对化用语**（`claim_guard` 同一份词表）；③ **漏说关键信息**——企业自己的必说清单（有效期 / 退换货 / 发票…）里哪几项整通都没出现。
- 结果只给老板 / 经理；原始转写不落库（只回给这一次请求）；留痕只记几条命中、几项漏说、谁勾的同意。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

FLAG = "FF_CALL_QA"
DEFAULT_CHECKLIST = ("有效期", "退换货", "发票")
MAX_BYTES = 200 * 1024 * 1024        # C10-3：一通录音的上限（main 上传上限表同一个数·recognition_api.callqa_upload 再卡一次）
_PROMISE = [
    (re.compile(r"最低价|全网最低|保证(?:效果|能|一定)|包退|包换|包治|无效退款"), "high", "违规承诺"),
    (re.compile(r"返点|回扣|私下(?:给|转)|不走公账|账外"), "high", "返点 / 回扣"),
    (re.compile(r"打\s*[一二三四五六七八九\d.]+\s*折|再便宜\s*\d+|给你\s*\d+(?:\.\d+)?\s*(?:元|块)|特价\s*\d+"), "medium", "口头报价 / 让价"),
    (re.compile(r"送(?:你|您)?[一二三四五六七八九十\d]+\s*(?:盒|瓶|件|箱)|买[一二三四五六七八九十\d]+送"), "medium", "口头赠送"),
]
_PRICE = re.compile(r"[¥￥]\s*\d|\d+(?:\.\d+)?\s*(?:元|块|美元|马币)")


def flag_on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid), FLAG, default=False))
    except Exception:  # noqa: BLE001
        return False


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(s or ""))).strip()


def segments_from_text(text: str) -> list[dict[str, Any]]:
    """贴进来的文字 → 分段（「销售：…」「客户：…」这种前缀认成说话人；没有前缀就一个人）。"""
    out: list[dict[str, Any]] = []
    raw = unicodedata.normalize("NFKC", str(text or "")).replace("。", "。\n")
    for i, line in enumerate(_norm(x) for x in raw.splitlines() if x.strip()):
        m = re.match(r"^([^：:]{1,8})[：:]\s*(.+)$", line)
        sp, tx = (m.group(1), m.group(2)) if m else ("说话人1", line)
        out.append({"speaker": sp, "start": float(i), "end": float(i + 1), "text": tx})
    return out


async def _restricted_names() -> set[str] | None:
    try:
        from poc_pharma.shared.kb_tool import _rx_product_names
        return set(await _rx_product_names())
    except Exception:  # noqa: BLE001
        return None


async def analyze(segments: list[dict[str, Any]], *, checklist: list[str] | None = None) -> dict[str, Any]:
    """分段转写 → {findings: [{speaker, start, kind, severity, quote}], missing: [...], counts}。纯规则·价格数字抹掉。"""
    from poc_pharma.shared import rx_scrub
    from poc_pharma.shared.claim_guard import scan_absolute_claims
    names = await _restricted_names()
    findings: list[dict[str, Any]] = []
    full = ""
    for s in segments[:5000]:
        if not isinstance(s, dict):
            continue
        tx = _norm(s.get("text"))[:500]
        if not tx:
            continue
        full += tx + "\n"
        sp = _norm(s.get("speaker"))[:20] or "说话人"
        st = s.get("start")
        hits: list[tuple[str, str]] = []
        for rx, sev, kind in _PROMISE:
            if rx.search(tx):
                hits.append((kind, sev))
        if _PRICE.search(tx) and (names is None or any(n and n in tx for n in names)):
            hits.append(("受管制品报价" if names else "报价（名单读不到·从严）", "high"))
        for w in scan_absolute_claims(tx)[:2]:
            hits.append((f"绝对化用语「{w}」", "medium"))
        if hits:
            quote = await rx_scrub.scrub_text(tx)
            if names is None or any(k.startswith("受管制品报价") or k.startswith("报价（") for k, _ in hits):
                quote = _PRICE.sub("【依规不显示】", quote)
            for kind, sev in hits:
                findings.append({"speaker": sp, "start": st, "kind": kind, "severity": sev, "quote": quote[:160]})
    items = [c for c in (checklist or list(DEFAULT_CHECKLIST)) if _norm(c)][:30]
    missing = [c for c in items if _norm(c) not in full]
    return {"findings": findings[:200], "missing": missing,
            "counts": {"high": sum(1 for f in findings if f["severity"] == "high"),
                       "medium": sum(1 for f in findings if f["severity"] == "medium"), "missing": len(missing)}}


async def diarized_segments(path: str, *, enterprise_id: int) -> list[dict[str, Any]]:
    """录音文件 → 分人分段（分人接口在识别那一批 shared/diarize.py；没有 / 失败 → 本机分段转写当一个人）。"""
    try:
        from poc_pharma.shared import diarize  # type: ignore[attr-defined]
        segs = await diarize.diarize(path, enterprise_id=enterprise_id)
        if segs:
            return [dict(x) for x in segs if isinstance(x, dict)]
    except Exception:  # noqa: BLE001
        pass
    from pathlib import Path

    from poc_pharma.shared import media_understand as mu
    _r, segs = await mu.speech(Path(path), purpose="background")
    return [{"speaker": "说话人1", "start": x.get("s"), "end": x.get("e"), "text": x.get("t")} for x in segs]


__all__ = ["DEFAULT_CHECKLIST", "FLAG", "MAX_BYTES", "analyze", "diarized_segments", "flag_on", "segments_from_text"]
