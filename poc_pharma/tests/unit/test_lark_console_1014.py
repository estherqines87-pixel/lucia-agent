"""① 飞书自动配置引擎支持海外 Lark 英文后台：按钮/标签词表中英并列（英文取自 Lark 官方英文文档与截图）、
   跳页跟当前后台域名走（原写死 open.feishu.cn）、桌面开窗按后端下发的 console_url 开对的那家后台；
② 引擎横幅跟 Lucia 界面语言（中/英/马），横幅里引用的后台按钮名跟后台实际语言；
③ 设置页「快捷打开」：飞书/Lark 按实例域名 + 海外四通道（已接通直达对话，未接通开网页版）。
引擎在仿真英/中文后台上逐步实跑过（建应用/启用机器人/填回调保存/读验签 Token 不碰重置/填版本表单），
真 Lark 后台未实测——半自动两步在英文后台不靠猜页面判完成，给「已完成，继续」按钮。"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ENG = ROOT / "frontend/electron/feishu_autoconfig.js"


def _eng() -> str:
    return ENG.read_text(encoding="utf-8")


def test_词表中英并列_关键步骤都有英文后台名() -> None:
    s = _eng()
    w = s[s.index("const W = {"):s.index("const TO_SERVER")]
    for en in ("Create Custom App", "interact with users in a chat", '"Add"', "Add Events", "Event Configuration",
               "Callback Configuration", "Encryption Strategy", "Subscription mode", '"Save"', '"Cancel"',
               "Create a version", "App version", "Update notes", "Submit for release", "Add in bulk"):
        assert en in w, en
    assert "developer'?s server" in s                       # 「Send notifications to developer's server」单选


def test_跳页跟当前后台域名_不再写死飞书() -> None:
    s = _eng()
    assert "https://open.feishu.cn/app/${" not in s
    assert "${consoleOrigin()}/app/${appId}/${page}" in s
    assert "/^open\\.(feishu\\.cn|larksuite\\.com)$/.test(location.hostname)" in s


def test_横幅全部按界面语言_按钮名按后台语言() -> None:
    s = _eng()
    calls = [m.start() for m in re.finditer(r"\bbanner\(", s)]
    bad = []
    for i in calls:
        tail = s[i:i + 40]
        if tail.startswith("banner(text") or re.match(r"banner\((L\(|wa\(L\(|wa\(consoleZh|permsText|eventsText)", tail):
            continue
        bad.append(s[i:i + 60])
    assert not bad, bad
    assert not re.search(r'label: "[^"]*[一-鿿]', s)            # 横幅按钮文字也走 L()
    assert 'L("Lucia配置助手：", "Lucia setup assistant: ", "Pembantu konfigurasi Lucia: ")' in s
    assert "const CL = (zh, en) => (consoleZh() ? `「${zh}」` : `“${en}”`);" in s


def test_半自动步骤英文后台不猜完成_给已完成继续() -> None:
    s = _eng()
    assert s.count("doneBtn(st, ") == 3                           # 权限 / 回调 / 事件
    assert "Add in bulk|Confirm" in s                             # 英文后台权限页认作「面板开着」=不自动放行


def test_在某块里找按钮取最深层_离标签最近的卡片() -> None:
    s = _eng()
    body = s[s.index("function buttonInBlockWith("):s.index("function fieldNearLabel(")]
    assert "!all.some((o) => o !== el && el.contains(o))" in body   # 包装层文字同按钮，点包装层中心=点空
    assert "if (txt.length < bestLen)" in body                      # 多张卡片里取离标签最近的那张


def test_桌面开窗按后端下发的后台地址() -> None:
    mc = (ROOT / "frontend/electron/main.cjs").read_text(encoding="utf-8")
    assert 'feishuWin.loadURL("https://open.feishu.cn/app")' not in mc
    assert '"https://open.larksuite.com/app" : "https://open.feishu.cn/app"' in mc
    assert "feishuWin.loadURL(wantUrl)" in mc
    for f in ("FeishuSetup.tsx", "LiquidFeishuSetup.tsx"):
        src = (ROOT / "frontend/src" / f).read_text(encoding="utf-8")
        assert src.count("console_url: links.console_url, lang: getLang()") == 3, f


def test_快捷打开_飞书或Lark加海外四平台() -> None:
    im = (ROOT / "frontend/src/ImOpen.tsx").read_text(encoding="utf-8")
    assert 'const LARK_APPLINK = "https://applink.larksuite.com/client/op/open";' in im
    for k in ("whatsapp", "messenger", "instagram", "telegram"):
        assert f'["{k}", ' in im, k
    assert "https://wa.me/${d}" in im and "https://t.me/${user(a.username)}" in im
    assert "/^[A-Za-z0-9_.]{1,64}$/" in im and "/^\\d{5,25}$/" in im   # 只拼校验过的号码/用户名，其余回平台网页版
    app = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    assert "OVERSEAS.map(([k, name]) => (" in app and 'const isLark = imInfo?.brand === "Lark";' in app
    assert 'if (page !== "设置" || demo || imInfo) return;' in app      # 只在打开设置页时拉一次
