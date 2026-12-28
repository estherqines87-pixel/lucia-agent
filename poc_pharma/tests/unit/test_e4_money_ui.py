# ruff: noqa: N802
"""E4-2（英文客户实测）：前端金额按企业本币显示（money.ts）——原来约 78 处写死「¥」，马来西亚企业看到人民币符号。

锁：① money.ts（node 真跑）：人民币企业的金额 / 单价写法与改前公式逐字相同（中英马与按需加载的语言）；别的币种只换符号与小数位、
不换算金额；curText 人民币原样；输入框剥任何本币符号；公开演示版非中文界面 = RM、中文界面 = ¥（分支能折叠）；
② 两壳一比一（ModuleDetail / LiquidModules 同一套调用）；LiquidApp 原有缩写规矩不动只换符号；写死「¥」的地方都改成调 money.ts；
③ 前端只此一处取本币（读 /api/auth/me 顺手交给 money.ts·换账号回人民币）；设置页「本币」三态 + 不用原生弹框；词典三语齐全。
后端（shared/ent_currency + 接口）的锁在 test_e4_currency.py。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import ent_currency as ec

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


def _r(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


# ── ③ 前端 money.ts：node 真跑 ────────────────────────────────────────────────────────────────
_STUB_I18N = """
let _l = "zh"; const subs = new Set();
export const getLang = () => _l;
export const setLang = (l) => { _l = l; subs.forEach((f) => f()); };
export const onLang = (f) => { subs.add(f); return () => subs.delete(f); };
"""
_STUB_REACT = "export const useSyncExternalStore = () => null;\n"

# 改前的两段公式（ModuleDetail / LiquidModules 的 wan、价格页 priceFmt·f737a5d0）——人民币企业逐字对拍
_OLD = r"""
const oldWan = (n, getLang) => {
  const v = Number(n);
  if (n == null || isNaN(v)) return "—";
  if (getLang() !== "zh") {
    if (v >= 1e6) return `¥${(v / 1e6).toFixed(1)}M`;
    if (v >= 1e3) return `¥${(v / 1e3).toFixed(v >= 1e4 ? 0 : 1)}K`;
    return `¥${Math.round(v).toLocaleString()}`;
  }
  if (v >= 10000) { const w = v / 10000; return `¥${Number.isInteger(w) ? w : w.toFixed(1)}万`; }
  return `¥${Math.round(v).toLocaleString()}`;
};
const oldPrice = (v) => {
  const n = Number(v);
  return v == null || v === "" || isNaN(n) ? "—" : `¥${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
};
"""


def _run_money(tmp_path: Path, body: str, *, public_demo: bool = False) -> Any:
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node")
    src = _r("money.ts")
    src = src.replace('import { useSyncExternalStore } from "react";', 'import { useSyncExternalStore } from "./react_stub.ts";')
    src = src.replace('import { getLang, onLang } from "./i18n";', 'import { getLang, onLang } from "./i18n_stub.ts";')
    assert "react_stub" in src and "i18n_stub" in src
    (tmp_path / "money.ts").write_text(src, encoding="utf-8")
    (tmp_path / "i18n_stub.ts").write_text(_STUB_I18N, encoding="utf-8")
    (tmp_path / "react_stub.ts").write_text(_STUB_REACT, encoding="utf-8")
    js = tmp_path / "t.mjs"
    js.write_text(f"globalThis.__PUBLIC_DEMO__ = {'true' if public_demo else 'false'};\n"
                  f'const m = await import("{(tmp_path / "money.ts").as_uri()}");\n'
                  f'const L = await import("{(tmp_path / "i18n_stub.ts").as_uri()}");\n'
                  + _OLD + body, encoding="utf-8")
    run = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


_VALS = "[null, undefined, \"\", \"x\", NaN, 0, 1, 999, 999.5, 1000, 1500, 9999, 10000, 12000, 12345, 99999, 100000, 286000, 999999, 1e6, 5820000, 7450000, 123456789, -5, -12000, \"5820000\"]"


def test_人民币企业_金额与单价写法和改前公式逐字相同_中英马(tmp_path: Path) -> None:
    out = _run_money(tmp_path, f"""
const vals = {_VALS};
const diff = [];
for (const lang of ["zh", "en", "ms", "ja"]) {{
  L.setLang(lang);
  for (const v of vals) {{
    if (m.fmtMoney(v) !== oldWan(v, L.getLang)) diff.push([lang, String(v), m.fmtMoney(v), oldWan(v, L.getLang)]);
    if (m.fmtPrice(v) !== oldPrice(v)) diff.push([lang, "price", String(v), m.fmtPrice(v), oldPrice(v)]);
  }}
}}
L.setLang("zh");
const same = ["¥15,328", "近月营收（万元）", "Revenue by Month (¥10k)", "", "没有符号"].map((s) => m.curText(s) === s);
console.log(JSON.stringify([diff, same, m.currencyCode(), m.moneySym(), m.unitLabel("¥"), m.unitLabel("%")]));
""")
    diff, same, code, sym, u1, u2 = out
    assert diff == [] and all(same) and (code, sym, u1, u2) == ("CNY", "¥", "¥", "%")


def test_别的币种_只换符号与小数位_不换算金额(tmp_path: Path) -> None:
    out = _run_money(tmp_path, """
const r = [];
m.setCurrency("MYR"); L.setLang("en");
r.push([m.currencyCode(), m.fmtMoney(5820000), m.fmtMoney(12000), m.fmtMoney(999), m.fmtMoney(null), m.fmtPrice(36)]);
L.setLang("zh");
r.push([m.fmtMoney(286000), m.fmtMoney(5000), m.curText("近月营收（万元）"), m.curText("¥15,328"), m.unitLabel("¥")]);
L.setLang("ms");
r.push([m.curText("Hasil bulanan (¥10k)"), m.fmtMoney(1500)]);
m.setCurrency("jpy"); r.push([m.fmtPrice(1234.5), m.moneySym(), m.fmtMoney(5000, { compact: false })]);
m.setCurrency("RMB"); r.push(m.currencyCode());
m.setCurrency("CHF"); r.push(m.currencyCode());
m.setCurrency("SGD"); m.resetCurrency(); r.push(m.currencyCode());
m.setCurrency(undefined); r.push(m.currencyCode());
r.push(Object.keys(m.CURRENCIES));
console.log(JSON.stringify(r));
""")
    assert out[0] == ["MYR", "RM5.8M", "RM12K", "RM999", "—", "RM36.00"]
    assert out[1] == ["RM28.6万", "RM5,000", "近月营收（万RM）", "RM15,328", "RM"]
    assert out[2] == ["Hasil bulanan (RM10k)", "RM1.5K"]
    assert out[3] == ["JP¥1,235", "JP¥", "JP¥5,000"]                    # 日元没有小数（单价四舍五入显示·数值不改）
    assert out[4:8] == ["CNY", "CNY", "CNY", "CNY"]                          # RMB 认成人民币；认不出 / 换账号 / 旧后端没字段 = 人民币
    assert out[8] == list(ec.CURRENCIES)                                     # 前后端同一组代码、同一顺序


def test_金额输入框_任何本币符号与代码都剥掉(tmp_path: Path) -> None:
    out = _run_money(tmp_path, """
console.log(JSON.stringify(["RM 5,000", "¥5,000", "￥5,000", "S$1,200.50", "5000 MYR", "usd 30", "HK$ 8", "₩10000", "12%", " 3 000 "].map(m.stripMoney)));
""")
    assert out == ["5000", "5000", "5000", "1200.50", "5000", "30", "8", "10000", "12%", "3000"]


def test_公开演示版_非中文界面RM_中文界面人民币(tmp_path: Path) -> None:
    out = _run_money(tmp_path, """
const r = [];
r.push([m.currencyCode(), m.curText("¥15,328")]);
L.setLang("en"); r.push([m.currencyCode(), m.fmtMoney(286000), m.curText("Model Chain bundle ¥158K (above large-amount limit)")]);
L.setLang("ms"); r.push(m.currencyCode());
m.setCurrency("USD"); r.push(m.currencyCode());             // 演示版不连后端：就算收到也不认
console.log(JSON.stringify(r));
""", public_demo=True)
    assert out == [["CNY", "¥15,328"], ["MYR", "RM286K", "Model Chain bundle RM158K (above large-amount limit)"], "MYR", "MYR"]
    src = _r("money.ts")
    assert 'if (__PUBLIC_DEMO__) { return getLang() === "zh" ? "CNY" : "MYR"; }' in src   # 能折叠的写法（正常构建整段删掉）


# ── ④ 接线：两壳一比一 / 写死的「¥」都改成调 money.ts / 一处取本币 ────────────────────────────────
def test_两壳一比一_金额都走money(tmp_path: Path) -> None:
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        s = _r(f)
        assert 'import { curText, fmtMoney, fmtPrice, useCurrency } from "./money";' in s
        assert "const wan = (n: any) => fmtMoney(n);" in s
        assert "const priceFmt = (v: any) => fmtPrice(v);" in s
        assert 'right={curText("¥15,328")}' in s
        assert '{demo ? curText(td(sel.resume || t("（无摘要）"))) : td(sel.resume || t("（无摘要）"))}' in s
        assert "  useCurrency();   // E4-2" in s
        code = "\n".join(ln.split("//")[0] for ln in s.splitlines())
        assert not re.search(r"`¥\$\{|\"¥\"|>¥<", code), f                       # 不再有写死「¥」拼金额
    a, b = _r("ModuleDetail.tsx"), _r("LiquidModules.tsx")
    seg = lambda s: s[s.index("// 金额格式化：后端返回 raw number"):s.index("const pctOf")]   # noqa: E731
    assert seg(a) == seg(b)


def test_LiquidApp_缩写规矩不动_只换符号() -> None:
    app = _r("LiquidApp.tsx")
    line = next(ln for ln in app.splitlines() if ln.strip().startswith("const wan = (n: any) =>"))
    old = ('  const wan = (n: any) => { const v = Number(n) || 0; if (getLang() !== "zh") return v >= 1000 ? `¥${(v / 1000).toFixed(v >= 100000 ? 0 : 1)}k` '
           ': `¥${Math.round(v).toLocaleString()}`; return v >= 10000 ? `¥${(v / 10000).toFixed(1)}万` : `¥${Math.round(v).toLocaleString()}`; };')
    assert line.replace("const s = moneySym(); ", "").replace("${s}", "¥") == old      # 人民币 = 改前那一行逐字
    assert "  useCurrency();   // E4-2" in app
    assert 'title={curText(t(demo ? "近 7 日营收（万元）" : "近月营收（万元）"))}' in app
    assert '[32, `Aria · ${curText(td("Harbor Mart 组合方案 ¥15.8万（超大额线）"))}`]' in app
    assert '<CurrencySetting demo={demo}' in app and '(demo || myRole === "boss" || myRole === "manager") && <div data-qk-currency' in app


def test_一处取本币_读me顺手交给money_换账号回人民币() -> None:
    api = _r("api.ts")
    assert 'me: () => req("/api/auth/me").then((r: any) => { setCurrency(r?.currency); return r; }),' in api
    assert "setCurrencyLoader(() => (hasBackend() && isLoggedIn() ? api.me() : null));" in api
    i = api.index("export function setToken(")
    assert "resetCurrency();" in api[i:i + 400]
    assert 'entCurrency: () => req("/api/dashboard/currency"),' in api
    cs = _r("CurrencySetting.tsx")
    for k in ("e?.status === 404", "<LoadFail", "uiConfirm(", "if (demo) {", "只有老板能改"):
        assert k in cs, k
    assert not re.search(r"\b(window\.)?(prompt|alert|confirm)\(", cs.replace("uiConfirm(", ""))   # 不用原生弹框
    sp = _r("SettingsPanel.tsx")
    assert '<Row label={t("本币")}' in sp and '(curDemo || myRole === "boss" || myRole === "manager")' in sp


def test_词典_本币设置与币种名三语齐全_马来语图表单位不再写死RMB() -> None:
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    keys = ["本币", "界面金额用哪种货币的符号和写法 · 只换显示，不换算金额", "按本机配置的价格币种", "跟随公司所在地区", "没设过 · 默认人民币",
            "本币已改为 {x}", "已恢复默认", "演示模式 · 登录后老板可改", "不认识这个币种", "当前账号未绑定企业，无法设置本币", "暂时保存不了，请稍后再试"]
    keys += list(ec.CURRENCIES.values())
    for k in keys:
        assert k in en and k in ms, k
    ms_src = _r("i18n_ms.ts")
    assert '"近月营收（万元）": "Hasil bulanan (¥10k)",' in ms_src and "RMB 10k" not in ms_src
