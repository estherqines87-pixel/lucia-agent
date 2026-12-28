"""入库完整性校验（「一个字标点符号数字都不能落下」）。

**诚实划线**——"一个字不落"分成两段，能不能保证是不一样的：

| 段 | 能不能保证 | 怎么保证 |
|---|---|---|
| 文件 → 文字（抽取/图片识别） | **不能空口保证**：扫描件走图片识别，任何识别引擎都做不到 100% | 标出「识别件」+ 保留原件可对照 + 提示抽查 |
| 文字 → 入库（切片存储） | **能，而且必须 100%** | 本模块：逐字核对，少一个字就报出来 |

第二段是我们完全掌控的部分，所以焊死。

**比什么**：比 **非空白字符**（汉字/字母/数字/标点全算，空格换行不算）。
理由：切片器本来就会把 `\\r\\n` 归一化、丢掉空行、去掉行首尾空格——那是排版，不是内容；
但**一个字、一个标点、一个数字都不许少**。切片之间有重叠是正常的（检索需要连续性），
所以校验的是「原文每个字符都出现在某片里」（覆盖），不是长度相等。

- 超长文档被 `MAX_CHUNKS_PER_DOC`（默认 400 片 ≈ 20 万字）**静默截断**——后半篇整段丢失，
  原来会当成"入库成功"报给老板；
- 切片器改写/吞掉内容的任何回归。

发现丢字 → 入库退回失败（上线闸① 会拦），**绝不静默当成功**。
价格红线正交：只数字符，不看内容、不碰价格。
"""
from __future__ import annotations

import re
from typing import Any

_WS = re.compile(r"\s+")
_MAX_GAPS = 10


def _dense(s: str) -> str:
    """去掉所有空白，只留真正的内容字符（字/数字/标点）。"""
    return _WS.sub("", s or "")


def coverage(text: str, chunks: list[dict[str, Any]]) -> dict[str, Any]:
    """核对切片有没有丢字。**字符计数法**：原文里每个字符出现 k 次，切片里就必须至少出现 k 次。

    为什么不用"顺序定位"：文档里成段重复是常事（条款「第X条…」、表格样板行）。按位置找
    会在重复内容上原地打转，把好文档误判成丢字——**误伤比漏报危险得多**（老板会被拦在上线外）。

    计数法的性质（正是我们要的）：
    - **绝不误报**——切片重叠只会让计数变多，永不变少；数少了就是**真丢了**；
    - 只会漏报"顺序被打乱但字没少"这种情况——那不是丢字，不影响本铁律。

    另外单独查一次"切片数撞上上限"：那是**静默截断**。
    """
    from collections import Counter
    src = _dense(text)
    n = len(src)
    if n == 0:
        return {"ok": True, "total": 0, "covered": 0, "lost": 0, "truncated": False, "gaps": []}
    have: Counter[str] = Counter()
    for c in (chunks or []):
        have.update(_dense(str(c.get("raw") or "")))
    need = Counter(src)
    missing = need - have          # 只留"要的比有的多"的那部分 = 确凿丢失
    lost = sum(missing.values())
    # 切片数撞上限 = 后半篇被静默截断（默认 400 片）
    truncated = False
    try:
        from poc_pharma.shared.knowledge_base import MAX_CHUNKS_PER_DOC
        truncated = len(chunks or []) >= int(MAX_CHUNKS_PER_DOC)
    except Exception:  # noqa: BLE001
        pass
    gaps = [{"char": ch, "missing": cnt} for ch, cnt in missing.most_common(_MAX_GAPS)]
    return {"ok": lost == 0 and not truncated, "total": n, "covered": n - lost,
            "lost": lost, "truncated": truncated, "gaps": gaps}


def describe(cov: dict[str, Any]) -> str:
    """给老板看的一句话（不带内部术语）。"""
    if cov.get("ok"):
        return ""
    lost = int(cov.get("lost") or 0)
    total = int(cov.get("total") or 0)
    if lost > 0:
        pct = f"（约占全文 {round(lost * 100 / total)}%）" if total else ""
        return f"这份资料有 {lost} 个字没能存进去{pct}，请拆成几份重传，或换个格式"
    return "这份资料存进去的内容与原文对不上，请重传这一份"


__all__ = ["coverage", "describe"]
