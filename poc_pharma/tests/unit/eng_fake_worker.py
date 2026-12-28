"""测试用的「第二类」工程文件解析器（test_cad_reader 用它证明框架真能接新类型·不出厂：tests/ 不进镜像）。

格式：纯文本，每行一个元件编号（如 R1 / C3）。解析器只数各编号出现几次——形状照新解析器的约定写：
process_file(path, name) → {ok, version, summary, counts, warnings, truncated}；render(summary, name, env) → 文字；
文件末尾 child_main。
"""
from __future__ import annotations

import sys
from collections import Counter
from typing import Any

from poc_pharma.shared import eng_files as ef


def available() -> bool:
    return True


def process_file(path: str, name: str = "") -> dict[str, Any]:
    with open(path, "rb") as fh:
        raw = fh.read()
    if not raw.startswith(b"PARTS"):
        return ef.fail("not_recognized")
    if b"BOOM" in raw:
        raise RuntimeError("fake parser crash")
    c = Counter(ln.strip() for ln in raw.decode("utf-8", "replace").splitlines()[1:] if ln.strip())
    top = c.most_common(ef.TOP_N)
    return {"ok": True, "version": 3, "summary": {"parts": top}, "counts": {"parts": sum(c.values())},
            "warnings": ["truncated"] if len(c) > ef.TOP_N else [], "truncated": len(c) > ef.TOP_N}


def render(summary: dict[str, Any], name: str, env: dict[str, Any] | None = None) -> str:
    return f"【元件清单】{name}：" + "、".join(f"{k} {v}" for k, v in summary.get("parts") or [])


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
