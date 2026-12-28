# ruff: noqa: N802
"""「业务全景 › 信息不一致」前端（frontend/src/BizConflicts.tsx）+ 两个子开关在两页开关表里。

静态锁：读不到三态（404 = 升级服务端 / 其它 = LoadFail / 没打开如实说）、不用原生 prompt / confirm / alert、要再验身份的写操作走
withReauth、确认卡先出后确认、外来说法标「只当信号」、草稿只复制不自动发、客户可见面不出模型 / 厂商名 / tokens / 美元。"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"


def _r(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


def test_读接口三态_没打开如实说():
    s = _r("BizConflicts.tsx")
    assert 'setLs(e?.status === 404 ? "old" : "err")' in s and "<LoadFail msg={err}" in s
    assert 't("需要升级服务端后才能使用信息不一致识别")' in s
    assert "if (!d?.enabled) return" in s and "业务全景没有打开（或还没就绪），信息不一致识别暂不可用" in s
    # 「没有要处理的」只在真读到、且打开了、且列表为空时才说
    # （frontend Y6）：空态不再说「都对得上」（没有数据时也是空的）——文案改成只说「现在没有要处理的」
    assert "各来源的说法目前都对得上" not in s
    i_empty = s.index("现在没有要处理的不一致。系统只比对已经进到业务全景的数据")
    assert s.index("if (!d?.enabled) return") < i_empty and s.index('if (ls === "err") return') < i_empty


def test_不用原生弹窗_写操作再验身份走withReauth():
    s = _r("BizConflicts.tsx")
    assert not re.search(r"(?<![\w.])(prompt|confirm|alert)\(", s.replace("uiConfirm(", "").replace("bizConflictsApi.confirm(", ""))
    assert "window.confirm" not in s and "window.prompt" not in s and "window.alert" not in s
    for path in ("}/confirm`", "}/dismiss`", "}/accept`"):
        seg = s[s.index(path) - 200:s.index(path)]
        assert "withReauth(" in seg, path
    assert "clipboard.writeText" not in s and "copyText(" in s


def test_确认卡_外来信号_草稿不自动发():
    s = _r("BizConflicts.tsx")
    assert 'choice: "source"' in s and 'choice: "value"' in s and "bizConflictsApi.confirm(it.id, card.id)" in s
    assert 't("外部信息 · 只当信号")' in s and "c.external ?" in s
    assert 't("已请老板或经理确认")' in s and "it.can_confirm ?" in s
    assert "系统不会自动发" in s and "send" not in s.lower().split("customer_draft")[1][:400]


def test_客户可见面没有内部词():
    s = _r("BizConflicts.tsx")
    strings = re.findall(r'"([^"\n]*[一-鿿][^"\n]*)"', s)
    blob = " ".join(strings).lower()
    for bad in ("claude", "anthropic", "openai", "token", "美元", "opus", "sonnet", "haiku", "模型", "jev"):
        assert bad not in blob, bad


def test_两个子开关两页都有_对话里也认得():
    from poc_pharma import sys_actions_api as sa
    app = _r("LiquidApp.tsx")
    seg = app[app.index("const FLAG_DEFS"):app.index("]];", app.index("const FLAG_DEFS"))]
    for key, name in (("FF_BIZVIEW_ASK_CUSTOMER", "信息不一致时请客户确认"), ("FF_BIZVIEW_TRUST_HINTS", "来源可信度建议")):
        assert f'["{key}", "{name}"' in seg
        assert sa.FLAG_NAMES[name] == key
        for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
            assert f'toggleFlag("{key}")' in _r(f) and f't("{name}")' in _r(f), (f, key)
        assert f'{key}: "{name}"' in _r("GoalsPanel.tsx")


def test_判断落点名称前后端一致():
    ts = _r("systemReport.ts")
    assert 'conflict: { name: "信息一致性判断"' in ts and '"channel_diagnose", "conflict"]' in ts
