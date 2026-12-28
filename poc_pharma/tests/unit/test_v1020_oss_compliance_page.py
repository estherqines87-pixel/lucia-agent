"""开源许可页：2.0 设置页与旧版「关于」都能打开；内容只来自生成文件（不手抄）；桌面端主进程按白名单读文件、能打开
Electron / Chromium 自带许可；三语界面文字进词典。"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
FE = REPO / "frontend"
SRC = FE / "src"


def _legal_files() -> list[str]:
    s = (SRC / "OssLicenses.tsx").read_text(encoding="utf-8")
    m = re.search(r"export const LEGAL_FILES = \[(.*?)\] as const;", s, re.S)
    assert m, "OssLicenses.tsx 里要有 LEGAL_FILES 白名单常量"
    return re.findall(r'"([^"]+)"', m.group(1))


def test_页面只读生成文件不手抄正文():
    s = (SRC / "OssLicenses.tsx").read_text(encoding="utf-8")
    assert "fetch(" in s and "legal/" in s
    assert "readLegal" in s and "dangerouslySetInnerHTML" not in s
    for phrase in ("至少三（3）年", "任何第三方", "complete corresponding source", "Apple Inc."):
        assert phrase not in s, "正文必须来自生成文件，不许在界面代码里手抄"


def test_两个入口都接上():
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    old = (SRC / "SettingsPanel.tsx").read_text(encoding="utf-8")
    for s in (app, old):
        assert 'import { openOssLicenses } from "./OssLicenses"' in s
        assert "openOssLicenses()" in s and 't("开源许可")' in s
    assert app.index('t("版本与更新")') < app.index("openOssLicenses()")      # 紧挨在「版本与更新」后
    assert old.index('tab === "about"') < old.index("openOssLicenses()")


def test_界面文字三语():
    s = (SRC / "OssLicenses.tsx").read_text(encoding="utf-8")
    keys = set(re.findall(r'(?<![\w.])t\("([^"]*[一-鿿][^"]*)"\)', s))
    keys |= {"开源组件声明", "GPL 书面要约", "商标与免责声明", "开源许可", "组件声明 · GPL 书面要约 · 商标声明"}
    en = (SRC / "i18n_en.ts").read_text(encoding="utf-8")
    ms = (SRC / "i18n_ms.ts").read_text(encoding="utf-8")
    for k in keys:
        assert f'"{k}":' in en, f"英文缺：{k}"
        assert f'"{k}":' in ms, f"马来语缺：{k}"
