"""部署/更新脚本跨平台可移植性回归锁（以后给已部署客户推更新）。

结构性钉死，防未来编辑再引入：
① `docker exec ... <<heredoc` 必带 `-i`（否则 heredoc 进不了容器 stdin → 判定恒空）。
② 变量紧跟全角标点必须 `${VAR}`（macOS 自带 bash 3.2 会把全角字节吞进变量名 → unbound variable 崩）。

纯静态扫描仓库脚本文件，不依赖运行环境。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
# 只扫**客户机会跑的脚本**——mac bash 3.2 兼容规则只对它们成立；
# scripts/ 是中央/服务器运维脚本，跑在我们的 Ubuntu 新 bash，不受此约束。
_SCRIPT_DIRS = ["deploy/customer", "updates/deploy"]


def _shell_scripts() -> list[Path]:
    out: list[Path] = []
    for d in _SCRIPT_DIRS:
        p = _ROOT / d
        if p.is_dir():
            out += [f for f in p.rglob("*.sh") if f.is_file()]
    return out


def test_docker_exec_heredoc_has_dash_i():
    """任何 `docker exec <名> ... python - <<` 形式必须带 -i。"""
    offenders: list[str] = []
    # docker exec 后到 <<（heredoc）之间若无独立的 -i 参数 → 违规
    pat = re.compile(r"docker\s+exec\s+(?P<mid>[^\n]*?)<<")
    for f in _shell_scripts():
        text = f.read_text(encoding="utf-8", errors="replace")
        for m in pat.finditer(text):
            mid = m.group("mid")
            if not re.search(r"(^|\s)-i(\s|t\b)", mid) and "-it" not in mid:
                offenders.append(f"{f.relative_to(_ROOT)}: docker exec 缺 -i → {mid.strip()[:50]}")
    assert not offenders, "docker exec heredoc 缺 -i（会判定恒空）:\n" + "\n".join(offenders)


def test_no_variable_hugging_fullwidth_punct():
    """`$VAR` 后紧跟全角标点（，。：、（）「」…）必须改 `${VAR}`（mac bash3.2 会崩）。"""
    # $NAME 直接跟全角字符（U+3000..U+FFEF 常见中文标点区）——排除 ${...} 花括号形式
    pat = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*[＀-￯　-〿‐-‟]")
    offenders: list[str] = []
    for f in _shell_scripts():
        for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if pat.search(line):
                offenders.append(f"{f.relative_to(_ROOT)}:{i}: {line.strip()[:60]}")
    assert not offenders, ("变量紧跟全角标点(mac bash3.2 崩)，改 ${VAR}:\n" + "\n".join(offenders))


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
