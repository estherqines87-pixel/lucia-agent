"""设置页「开放接口」前端。

锁住：① 只老板、只在 2.0 外壳的设置页挂；② 建 / 作废 / 轮换走 withReauth（再验身）；③ 读接口失败三态（404 = 升级 / 其它 = LoadFail /
读到才显示）、不用原生 prompt / confirm / alert；④ 钥匙明文只在新建 / 轮换回包那一刻显示；⑤ 开关两页对齐 + 对话里改开关认得这个名字；
⑥ 后端报错 / 能力名 / Argus 标题都有英文和马来语（界面 td(e.detail) 直出）。"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


def _r(n: str) -> str:
    return (SRC / n).read_text(encoding="utf-8")


def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', _r(name)):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def test_只老板_挂在2点0设置页() -> None:
    app = _r("LiquidApp.tsx")
    assert 'import OpenApiSection from "./OpenApiSection";' in app
    assert 'const oapiSec = myRole === "boss" ? <OpenApiSection' in app
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert "OpenApiSection" not in _r(f)


def test_高危操作走再验身_改名不用() -> None:
    a = _r("openApiApi.ts")
    for fn in ("create:", "revoke:", "rotate:"):
        assert "withReauth" in a[a.index(fn):a.index(fn) + 200], fn
    assert "withReauth" not in a[a.index("rename:"):a.index("rename:") + 200]


def test_三态_不用原生弹窗_明文只显示一次() -> None:
    s = _r("OpenApiSection.tsx")
    assert 'e?.status === 404' in s and "<LoadFail" in s and "loadErrMsg(e)" in s
    assert not re.search(r"(?<![\w.])(prompt|confirm|alert)\(", s.replace("uiConfirm(", ""))
    assert "uiConfirm(" in s and "copyText(" in s
    assert "setFresh({ key: r.key" in s and "只显示这一次" in s
    assert not re.search(r"(?i)claude|anthropic|openai|tokens?\b|美元", s)


def test_开关两页对齐_对话里认得() -> None:
    from poc_pharma import sys_actions_api as sa
    app = _r("LiquidApp.tsx")
    assert '["FF_OPEN_API", "开放接口",' in app and sa.FLAG_NAMES["开放接口"] == "FF_OPEN_API"
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert 'toggleFlag("FF_OPEN_API")' in _r(f)
    assert 'FF_OPEN_API: "开放接口"' in _r("GoalsPanel.tsx")


def test_后端文案_能力名_Argus标题都有英马译文() -> None:
    from poc_pharma import open_api
    from poc_pharma.shared import open_api_jobs, open_api_keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    texts = [*open_api_keys.MSG.values(), *open_api_jobs.MSG.values(), *open_api.ERR.values(),
             *[v for pair in open_api_keys.SCOPES.values() for v in pair], *open_api_keys._ARGUS_TITLE.values(),
             "暂时读不到接口钥匙，请稍后再试", "暂时读不到接口用量，请稍后再试", "开放接口"]
    miss = [x for x in texts if x not in en or x not in ms]
    assert not miss, miss
