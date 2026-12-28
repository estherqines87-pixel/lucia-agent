"""CI ：`set -o pipefail` 的脚本里 `… | grep -q 模式`——grep 一找到就退出，上游 printf / docker / crontab还在写就收
SIGPIPE（141），pipefail 下整条管道判「假」：已经有的定时任务又加一遍（install_watchdog 跑两遍不一样）、docker info 里
明明有 nvidia 却判成没显卡……时有时无，只有输入超过一次写的长度才出现。

规矩：pipefail 脚本里一律 `| grep 模式 >/dev/null`（读完输入），不用 -q。客户机脚本（deploy/customer）同样适用。
"""
from __future__ import annotations

import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[3]
_PIPEFAIL = re.compile(r"^\s*set -[a-z]*o pipefail", re.M)
_GREP_Q = re.compile(r"\|\s*grep\s+-[A-Za-z]*q")
_NUM_NOT_IN = re.compile(r"""['"][0-9a-f]{2,4}['"] not in (json\.dumps|str|repr)\(""")


def _sh_files() -> list[pathlib.Path]:
    out = subprocess.run(["git", "ls-files", "*.sh"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [ROOT / p for p in out.split()]


def test_pipefail脚本里不许用_管道接grep_q() -> None:
    bad = []
    for f in _sh_files():
        s = f.read_text(encoding="utf-8", errors="replace")
        if not _PIPEFAIL.search(s):
            continue
        for n, line in enumerate(s.splitlines(), 1):
            code = line.split(" #", 1)[0]
            if _GREP_Q.search(code):
                bad.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()[:120]}")
    assert not bad, "pipefail 脚本里 `| grep -q` 会让上游收 SIGPIPE、整条判假——改成 `| grep … >/dev/null`：\n" + "\n".join(bad)


def test_测试里查数字片段不在_一律经stable_不许直接转整份记录() -> None:
    """`"128" not in json.dumps(记录)` 会被时间戳微秒 / 秒级时间戳 / 随机编号偶然撞上（两天红四次）——一律写 `"128" not in
    stable(记录)`（tests/unit/_stable.py 只盖时间与字母数字混合的随机串，价格与手机号照样查得出）。"""
    pat = _NUM_NOT_IN
    assert pat.search('assert "128" not in json.dumps(x)') and pat.search("assert '99' not in str(x)")   # 扫描本身认得出
    assert not pat.search('assert "128" not in stable(x)')
    bad = []
    for f in sorted((ROOT / "poc_pharma" / "tests" / "unit").glob("test_*.py")):
        if f.name == pathlib.Path(__file__).name:      # 本文件的说明与自检里有示例写法
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if pat.search(line) and "_vis(" not in line:
                bad.append(f"{f.name}:{n}: {line.strip()[:100]}")
    assert not bad, "改成 `not in stable(…)`（from poc_pharma.tests.unit._stable import stable）：\n" + "\n".join(bad)
