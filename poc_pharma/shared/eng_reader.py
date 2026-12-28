"""工程文件读取框架·主服务侧分发入口（先接 CAD 图纸 DWG / DXF，PCB / 机械 / 私有格式后面同一套）。

按扩展名（共用扩展名再看文件头）认类型（eng_files.match）→ 字节经内网交给识别隔离容器 kbvision 的 `/v1/eng/summarize`
（解析只在那边的一次性子进程里跑）→ 统一外壳校验 → 交给这一类的渲染函数写成给 AI 读的中文文字块。
统一管：大小上限、请求时长、摘要文字总长、失败话术（「读不了（原因）——怎么导出成能读的格式」）、截断提示。
私有格式（只登记了导出指引的类型）不调识别服务，直接回导出指引。

知识库 / 简历 / 对话中枢 / 飞书 / 企业微信都经 `feishu.ingest.extract_document_text` 走到这里（统一读取层·同一套能力）。
本模块绝不 import 解析库或 kbvision 侧模块（eng_runner / 各解析器）——锁 test_cad_reader。
只做「进」：产出的文字照旧过注入防护与价格红线输出过滤（文件里的名字 / 文字是不可信数据）。
"""
from __future__ import annotations

import importlib
import os
from collections.abc import Callable
from typing import Any

from poc_pharma.shared import eng_files as ef

HTTP_SLACK = float(os.getenv("ENG_HTTP_SLACK", "60"))      # 请求时长 = 这一类的处理限时 + 排队余量


def is_eng(name: str, head: bytes = b"") -> bool:
    return ef.match(name, head) is not None


def failure_note(t: ef.EngType, name: str, reason: str, detail: str = "") -> str:
    why = ef.REASONS.get(reason, ef.REASONS["parse_failed"])
    if reason == "too_large":
        why = why.format(mb=detail or f"{t.max_mb:g}")
    tip = t.hint_for(name)
    sep = " " if t.label[:1].isascii() else ""        # 「这份 CAD 图纸」/「这份元件清单」
    return f"这份{sep}{t.label}「{name}」读不了（{why}）" + (f"——{tip}" if tip else "")


def fetch(t: ef.EngType, name: str, raw: bytes, timeout: float | None = None) -> dict[str, Any]:
    """→ 统一外壳（失败也是外壳：ok=False + reason）。同步·调用方放线程池（与 media_reader.convert_legacy 同一模式）。"""
    from poc_pharma.shared import media_reader as mr
    url = mr._URL
    if not raw:
        return ef.envelope(t, ef.fail("empty_file"))
    if len(raw) > t.max_bytes:
        return ef.envelope(t, ef.fail("too_large", f"{t.max_mb:g}"))
    if not url or url.lower() == "off":
        return ef.envelope(t, ef.fail("unavailable"))
    import base64

    import httpx
    try:
        with httpx.Client(timeout=timeout or (t.timeout_s + HTTP_SLACK), trust_env=False) as c:
            r = c.post(f"{url}/v1/eng/summarize",
                       json={"type": t.key, "name": name, "data_b64": base64.b64encode(raw).decode("ascii")})
        if r.status_code == 413:
            return ef.envelope(t, ef.fail("too_large", f"{t.max_mb:g}"))
        if r.status_code != 200:          # 404 = 识别服务还是旧版（没有工程文件读取）
            return ef.envelope(t, ef.fail("unavailable"))
        d = r.json()
    except Exception as exc:  # noqa: BLE001
        print(f"[eng] 工程文件读取请求失败: {type(exc).__name__}")
        return ef.envelope(t, ef.fail("unavailable"))
    if not isinstance(d, dict) or d.get("type") not in (None, t.key):
        return ef.envelope(t, ef.fail("parse_failed"))
    if d.get("ok") and isinstance(d.get("summary"), dict):
        return d
    return ef.envelope(t, ef.fail(str(d.get("reason") or "parse_failed"), str(d.get("detail") or "")))


def _renderer(t: ef.EngType) -> Callable[..., str]:
    mod, _sep, fn = t.renderer.partition(":")
    return getattr(importlib.import_module(mod), fn or "render")  # type: ignore[no-any-return]


def cap(text: str) -> str:
    if len(text) <= ef.RENDER_MAX_CHARS:
        return text
    return text[:ef.RENDER_MAX_CHARS].rsplit("\n", 1)[0] + "\n（摘要很长，后面的明细省略了）"


def render(env: dict[str, Any], name: str) -> str:
    t = ef.REGISTRY[str(env.get("type"))]
    return cap(_renderer(t)(env.get("summary") or {}, name, env).strip())


def read_eng(name: str, raw: bytes) -> tuple[str, list[str]]:
    """工程文件 → (给 AI 读的文字, 给用户看的说明)。读不了 → ("", [人话原因 + 怎么导出])。永不抛。"""
    t = ef.match(name, raw)              # 整份字节：压缩包要读结尾的中央目录（识别函数自己只看需要的一段）
    if t is None:
        return "", []
    if not t.worker:                     # 私有格式：只给导出指引
        return "", [t.guide or failure_note(t, name, "private")]
    try:
        env = fetch(t, name, raw)
        if not env.get("ok"):
            return "", [failure_note(t, name, str(env.get("reason") or ""), str(env.get("detail") or ""))]
        notes = []
        if (env.get("limits") or {}).get("truncated"):
            notes.append(f"「{name}」内容很多，只统计了前一部分（摘要里已注明）")
        return render(env, name), notes
    except Exception as exc:  # noqa: BLE001
        print(f"[eng] 工程文件摘要渲染失败: {type(exc).__name__}")
        return "", [failure_note(t, name, "parse_failed")]


__all__ = ["cap", "failure_note", "fetch", "is_eng", "read_eng", "render"]
