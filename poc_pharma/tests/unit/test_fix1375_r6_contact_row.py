# ruff: noqa: N802
"""老板决定落地 R6（二）：旧版设置页「联系我们」那一行去掉（公司邮箱还没开好），前端源码里不留任何个人邮箱。

原来三处写着同一个个人邮箱：① 设置页「帮助与反馈」里的「联系我们」一行；② 意见反馈在没连后端时回落成「发邮件」；
③ 帮助文档末尾那句「…或邮件 某某」（连同英 / 马两条词条）。现在三处都没有了：意见反馈一律走 feedback.ts（经服务端发给
服务方·没连后端 / 没登录时与 2.0 设置页同一个口径），帮助文档那句只留「点意见反馈发给 Lucia 服务方」。

锁：① frontend/src 下任何文件都不再出现个人邮箱（按邮箱域名匹配）、也没有 mailto: 链接；② 设置页没有「联系我们」一行、
帮助页签只剩「帮助文档」「意见反馈」两行；③ 意见反馈只有 sendFeedback 一条路；④ 换掉的句子三语齐、旧句子与用不上的词条不留。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
PERSONAL_MAIL = re.compile(r"@(?:gmail|qq|163|126|outlook|hotmail|foxmail|icloud|yahoo)\.", re.I)


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _text_files() -> list[Path]:
    keep = {".ts", ".tsx", ".js", ".jsx", ".css", ".json", ".html", ".md", ".svg", ".txt"}
    return [p for p in SRC.rglob("*") if p.is_file() and p.suffix in keep]


def test_前端源码里不再出现个人邮箱_也没有发邮件链接() -> None:
    files = _text_files()
    assert len(files) > 200
    bad = [p.relative_to(SRC).as_posix() for p in files if PERSONAL_MAIL.search(p.read_text(encoding="utf-8", errors="ignore"))]
    assert not bad, f"前端源码里又出现了个人邮箱：{bad}"
    mailto = [p.relative_to(SRC).as_posix() for p in files
              if p.name != "api-types.gen.ts" and "mailto:" in p.read_text(encoding="utf-8", errors="ignore")]
    assert not mailto, f"前端里又有「发邮件」链接：{mailto}"


def test_设置页没有联系我们一行_帮助页签只剩两行() -> None:
    sp = _read("SettingsPanel.tsx")
    assert "联系我们" not in sp and '"发邮件 ↗"' not in sp
    assert "openExt(" not in sp and "const openExt" not in sp                  # 只给那两处发邮件用的小函数一并去掉
    i = sp.index('{tab === "help" && (<>')
    block = sp[i:sp.index("</>)}", i)]
    rows = re.findall(r'<Row label=\{t\("([^"]+)"\)\}', block)
    assert rows == ["帮助文档", "意见反馈"], rows
    assert 'sub={t("遇到问题或有建议，发给 Lucia 服务方")}' in block
    # 2.0 外壳与别的页面里本来就没有这一行——别处也不许再加回来
    for p in SRC.glob("*.tsx"):
        assert '{t("联系我们")}' not in p.read_text(encoding="utf-8"), p.name


def test_意见反馈只走服务端这一条路_没连后端也不回落到发邮件() -> None:
    sp = _read("SettingsPanel.tsx")
    i = sp.index("const submitFb = async () => {")
    fn = sp[i:sp.index("\n  };", i)]
    assert "const k = await sendFeedback(fbText);" in fn and "setFbMsg(t(FEEDBACK_MSG[k]));" in fn
    assert "getApiBase" not in fn and "window.open" not in fn and "openExternal" not in fn
    fb = _read("feedback.ts")
    assert 'if (!hasBackend() || !isLoggedIn()) return "demo";' in fb          # 没连后端 / 没登录：三处反馈框同一个口径
    for k in ("sent", "queued", "submitted", "limited", "fail", "demo"):
        assert f"  {k}: " in fb


def test_帮助文档末尾那句三语齐_旧句子与用不上的词条不留() -> None:
    new = "系统跑在你公司自己的机器上、数据不出门。遇到问题点「意见反馈」发给 Lucia 服务方。"
    assert f'{{t("{new}")}}' in _read("SettingsPanel.tsx")
    for d in ("i18n_en.ts", "i18n_ms.ts"):
        s = _read(d)
        assert s.count(f'  "{new}": "') == 1, d
        assert "发给 Lucia 服务方，或邮件" not in s, d                          # 旧句子就地换掉
        assert '  "发邮件 ↗":' not in s and '  "Lucia反馈":' not in s, d         # 只有被去掉的那两处用过
    en = _read("i18n_en.ts")
    line = next(ln for ln in en.split("\n") if ln.startswith(f'  "{new}": "'))
    assert "Feedback" in line and "email" not in line.lower() and "@" not in line
