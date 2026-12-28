"""红线加词的正反例自验（端点侧·价格红线文件 rx_categories 零改动）。

每条策略规则自带「必须命中的正例」和「必须放过的反例」，录入时验证、不过即拒——把规则回归测试内建进录入动作。

Lucia落点：老板/识别管道给企业叠加敏感品类词时，最易犯两类错——
  ①词太窄/写错：以为拦住了某类内容，实际判定永不命中（假安全感·redline_health 只能事后对账）；
  ②词太宽：把正常内容一并误伤（如加「药」误伤全部品类）。
加词时附带正反例样本，当场用与运行时一致的判定语义（子串命中·同 rx_scrub 品名扫描口径）
自查。纯函数、零 IO、验证失败=词不入名单=保护面不变，方向恒安全。
"""
from __future__ import annotations


def validate_term(term: str, must_block: list[str] | None = None,
                  must_pass: list[str] | None = None) -> dict[str, object]:
    """验证加词的正反例。返回 {"ok": True} 或 {"ok": False, "errors": [人话原因...]}。

    - must_block：正例——这些样本文本在加词后必须被判为敏感（term 需作为子串出现）。
    - must_pass：反例——这些样本文本不得被**新词**命中（既有名单命中不归本词管）。
    - 两者都为空/未提供 → 直接通过（行为与不带样本的 add_term 完全一致·零破坏）。
    """
    t = (term or "").strip()
    if not t:
        return {"ok": False, "errors": ["词不能为空"]}
    errors: list[str] = []
    for s in (must_block or []):
        sample = (s or "").strip()
        if sample and t not in sample:
            errors.append(f"正例未命中：加「{t}」拦不住「{sample[:50]}」——请换更贴切的品类词")
    for s in (must_pass or []):
        sample = (s or "").strip()
        if sample and t in sample:
            errors.append(f"反例误伤：「{t}」会连正常内容「{sample[:50]}」一起拦——词太宽泛，请收窄")
    return {"ok": True} if not errors else {"ok": False, "errors": errors}
