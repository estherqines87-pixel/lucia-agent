#!/usr/bin/env python3
"""i18n 全量补齐：扫 frontend/src 所有中文字符串字面量 → 缺译的批量调 Claude 译好 → 写进 i18n_en.ts。

用法（仓库根目录）:
    source .venv/bin/activate && python scripts/i18n_fill.py           # 扫描+翻译+写入
    python scripts/i18n_fill.py --dry                                  # 只报告缺多少条,不调 LLM 不写文件

设计:
- key=中文原文(与 i18n_en.ts 约定一致)。扫描面=全部字符串字面量(不只 t() 包裹的),
  宁多勿漏——多出的条目无害(查表 miss 不到就不用),漏了才是英文界面夹中文。
- 运行时兜底(i18n.ts t()→td 管道)仍在:本脚本是「发版前预填」,让固定表零延迟、不闪中文。
- 幂等:已有的 key 跳过,重复跑只补新增。翻译规则与 shared/auto_translate.py 同口径。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "frontend" / "src"
EN_FILE = SRC / "i18n_en.ts"
_CJK = re.compile(r"[一-鿿]")
_BATCH = 60
_MODEL = "claude-haiku-4-5-20251001"

# 双引号/单引号字符串(带转义) + 无插值单行反引号串(跨行/含 ${} 的模板串=代码,不是文案)
_STR_RE = re.compile(r'"((?:[^"\\\n]|\\.)+)"|\'((?:[^\'\\\n]|\\.)+)\'|`((?:[^`\\$\n]|\\.)+)`')


def _existing_keys() -> set[str]:
    keys: set[str] = set()
    for line in EN_FILE.read_text(encoding="utf-8").splitlines():
        m = re.match(r'\s*("(?:[^"\\]|\\.)*")\s*:', line)
        if m:
            try:
                keys.add(json.loads(m.group(1)))   # 与写入端同一套 JSON 转义,含 \n 等才能对上
            except Exception:  # noqa: BLE001
                pass
    return keys


def _scan_literals() -> list[str]:
    found: set[str] = set()
    for f in sorted(SRC.rglob("*.ts*")):
        if f.name in ("i18n_en.ts",) or f.suffix not in (".ts", ".tsx"):
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        for m in _STR_RE.finditer(text):
            s = next(g for g in m.groups() if g is not None)
            s = s.replace('\\"', '"').replace("\\'", "'").replace("\\n", "\n").replace("\\\\", "\\")
            s = s.strip()
            if s and _CJK.search(s) and len(s) <= 200:
                found.add(s)
    return sorted(found)


def _anthropic_key() -> str:
    import os
    k = os.getenv("ANTHROPIC_API_KEY", "")
    if k:
        return k
    envf = ROOT / ".env"
    if envf.exists():
        for line in envf.read_text(encoding="utf-8").splitlines():
            if line.startswith("ANTHROPIC_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"')
    return ""


def _translate(texts: list[str]) -> dict[str, str]:
    import anthropic
    client = anthropic.Anthropic(api_key=_anthropic_key())
    sys_p = (
        "You are a professional UI translator for a pharma B2B SaaS dashboard. "
        "Translate each Chinese string into concise, natural, professional English UI copy. "
        "Rules: company/brand/store/person names → pinyin (成都安康→Chengdu Ankang); "
        "keep placeholders, numbers, punctuation, emoji, arrows and parentheses as-is; "
        "keep it short like real UI labels. "
        "Return ONLY a JSON object mapping each original string to its translation."
    )
    out: dict[str, str] = {}
    for i in range(0, len(texts), _BATCH):
        chunk = texts[i:i + _BATCH]
        try:
            msg = client.messages.create(
                model=_MODEL, max_tokens=4096, system=sys_p,
                messages=[{"role": "user", "content": json.dumps(chunk, ensure_ascii=False)}])
            raw = "".join(getattr(b, "text", "") for b in msg.content)
            m = re.search(r"\{[\s\S]*\}", raw)
            data = json.loads(m.group(0)) if m else {}
            for k, v in data.items():
                if isinstance(v, str) and v.strip() and k in chunk:
                    out[k] = v.strip()
            print(f"  批 {i // _BATCH + 1}: 译出 {len(data)}/{len(chunk)}")
        except Exception as exc:  # noqa: BLE001 - 单批失败跳过，下次再跑补上
            print(f"  批 {i // _BATCH + 1} 失败: {type(exc).__name__}（跳过，可重跑）")
    return out


def _js_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def main() -> int:
    dry = "--dry" in sys.argv
    existing = _existing_keys()
    scanned = _scan_literals()
    missing = [s for s in scanned if s not in existing]
    print(f"扫描到中文字面量 {len(scanned)} 条；固定表已有 {len(existing)} 条；缺译 {len(missing)} 条")
    if not missing:
        print("固定表已全覆盖 ✅")
        return 0
    if dry:
        for s in missing[:30]:
            print("  -", s[:60])
        if len(missing) > 30:
            print(f"  …等共 {len(missing)} 条")
        return 0
    fresh = _translate(missing)
    if not fresh:
        print("没有译出任何条目（检查 ANTHROPIC_API_KEY/余额）")
        return 1
    text = EN_FILE.read_text(encoding="utf-8")
    tail = text.rstrip()
    assert tail.endswith("};"), "i18n_en.ts 结构变了（结尾非 };），请人工检查"
    lines = [f"  {_js_str(k)}: {_js_str(v)}," for k, v in sorted(fresh.items())]
    body = tail[:-2].rstrip()
    if not body.endswith((",", "{")):
        body += ","        # 原表末条可能没逗号——追加前补上，防语法断裂
    block = "\n  // —— 自动补齐（scripts/i18n_fill.py·发版前跑）——\n" + "\n".join(lines) + "\n};"
    EN_FILE.write_text(body + block + "\n", encoding="utf-8")
    print(f"已写入 {len(fresh)} 条译文 → {EN_FILE.relative_to(ROOT)}")
    if len(fresh) < len(missing):
        print(f"仍缺 {len(missing) - len(fresh)} 条（重跑本脚本补齐）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
