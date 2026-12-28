# ruff: noqa: N802
"""（英文客户实测）：英 / 马界面的几处显示问题 + 公开演示版演示数据跟着语言。

E5-1 经营概览「客户总数 6 家」英文界面显示「6 tenants」：根因不是运行时翻译，而是厂商版构建（网页正式入口 = 厂商版，
     也服务托管客户）把服务方后台词典整表压在客户词典后面——「家」被服务方后台的 "tenants" 盖掉（同样被盖的还有「张」「人」「待审」
     「托管」「管理」「充值积分」等共 31 个英文键、17 个马来语键）。修法：两表同键时客户词典优先；数量单位按用途取词（tc(中文, 用途)·客户数 = customers）；
     服务方后台要不同说法的三处改用自己的「中文｜用途」词条。中文界面一字不变（tc 在中文下原样返回）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

FE = Path(__file__).resolve().parents[3] / "frontend"
SRC = FE / "src"


def _r(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _dict(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', _r(name)):
        try:
            out[json.loads(m.group(1))] = json.loads(m.group(2))
        except ValueError:
            pass
    return out


# ───────────────────────── E5-1 ─────────────────────────

def test_E5_1_tc按用途取词_中文原样() -> None:
    s = _r("i18n.ts")
    i = s.index("export function tc(zh: string, ctx: string): string {")
    body = s[i:i + 260]
    assert 'if (_lang === "zh") return zh;' in body                  # 中文界面与 t(zh) 一字不差
    assert "const k = `${zh}｜${ctx}`;" in body
    assert "return _DICTS[_lang]?.[k] ?? _fb()?.[k] ?? t(zh);" in body   # 没有带用途的词条 → 照旧 t(zh)


def test_E5_1_经营概览客户数单位按客户取词() -> None:
    app = _r("LiquidApp.tsx")
    assert "${snap.customers_total} ${tc(\"家\", \"客户\")}" in app
    assert "VIP ${snap.customers_vip} ${tc(\"家\", \"客户\")}" in app
    assert "${ss.customers_total} ${tc(\"家\", \"客户\")}" in app and "${ss.customers_vip} ${tc(\"家\", \"客户\")}" in app
    assert "${allN} ${tc(\"家\", \"客户\")}" in app and "47 ${tc(\"家\", \"客户\")}" in app
    assert not re.search(r"customers_(total|vip)\} \$\{t\(\"家\"\)\}", app)   # 客户数不再走裸「家」
    en, ms = _dict("i18n_en.ts"), _dict("i18n_ms.ts")
    assert en["家｜客户"] == "customers" and ms["家｜客户"] == "pelanggan"
    assert en["47 家"] == "47 customers" and ms["47 家"] == "47 pelanggan"   # 演示态的「活跃客户 47 家」同一说法
    assert "tenants" not in (en["家"], ms["家"])


# ───────────────────────── E5-2 ─────────────────────────
# 马来语「我的积分」两处 + 英 / 马五页（我的积分 / 安全值守 / 员工与权限 / 经营概览 / 对话中枢）截图巡查发现的溢出、截断、夹中文。
# 规矩：只在中文以外的界面放宽排版——中文界面的样式与原来一样。

def test_E5_2_专属客户经理头像只取一个字() -> None:
    app = _r("LiquidApp.tsx")
    assert '{Array.from(t("服"))[0]?.toUpperCase()}</span>' in app            # 马来语「khidmat」原来整词塞进 44px 圆里
    assert '>{t("服")}</span>' not in app
    i = app.index('{Array.from(t("服"))[0]?.toUpperCase()}')
    assert 'overflow: "hidden"' in app[i - 300:i] and 'flex: "0 0 auto"' in app[i - 300:i]


def test_E5_2_卡头放不下时右侧换行_只对外文界面() -> None:
    app = _r("LiquidApp.tsx")
    assert 'const hdWrap = getLang() !== "zh";' in app
    i = app.index("const Section = ({ title, extra, children, grow, tint }: any) => (")
    seg = app[i:i + 1600]
    assert '...(hdWrap ? { flexWrap: "wrap", rowGap: 4 } : {})' in seg              # 标题与右侧放不下 → 右侧换到下一行
    assert '...(hdWrap ? { flex: "0 1 auto", minWidth: 0, flexWrap: "wrap", rowGap: 6 } : {})' in seg   # 右侧说明可以折行
    assert 'flex: "0 0 auto", ...(hdWrap' in seg                                       # 中文界面仍是原来的 0 0 auto


def test_E5_2_系统页卡头说明外文界面可以折行() -> None:
    i18n = _r("i18n.ts")
    assert 'document.documentElement.setAttribute("data-qk-lang", _lang);' in i18n
    i = i18n.index("export function setLang(l: Lang): void {")
    assert "_markLang();" in i18n[i:i + 300]                                           # 切语言即时跟着变
    css = _r("sysui.css")
    assert 'html:not([data-qk-lang="zh"]) .qs-card-hd { flex-wrap: wrap; row-gap: 2px; }' in css
    assert 'html:not([data-qk-lang="zh"]) .qs-card-sub { white-space: normal; overflow: visible; }' in css
    # 原规则一字未动（中文界面照旧一行省略）
    assert ".qs-card-sub { font-size: 13px; color: var(--qs-ink3); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }" in css
    assert 'html lang="zh-CN"' in (FE / "index.html").read_text(encoding="utf-8")     # 不改 <html lang>（影响缺字时的字形）


def test_E5_2_侧栏积分卡标题不拆行() -> None:
    w = _r("WalletCard.tsx")
    assert 'fontSize: 13, flexWrap: "wrap", columnGap: 8 }}>' in w
    assert '<span style={{ fontWeight: 600, whiteSpace: "nowrap" }}>{t("AI 积分")}</span>' in w
    app = _r("LiquidApp.tsx")
    assert '<span style={{ fontWeight: 600, whiteSpace: "nowrap" }}>{t("AI 积分")}</span><span style={{ color: T.ink3 }}>{t("按用量扣")}</span>' in app


def test_E5_2_团队动态时间列放得下Yesterday() -> None:
    app = _r("LiquidApp.tsx")
    i = app.index('<Section grow title={t("团队最新动态")}')
    assert 'width: getLang() !== "zh" ? 72 : 44,' in app[i:i + 900]


def test_E5_2_开关状态英文不再是Closed() -> None:
    en, ms = _dict("i18n_en.ts"), _dict("i18n_ms.ts")
    assert en["已关"] == "Disabled" and en["已开"] == "Enabled" and ms["已关"] == "Mati"


def test_E5_2_演示数据跟语言_真实数据原样() -> None:
    cr = _r("ComputeRuns.tsx")
    assert 'title={(demo ? tKnown(r.purpose) : r.purpose) || t("（没写用途）")}' in cr      # 安全值守·计算记录演示行
    assert "(demo ? tKnown(r.user) : r.user) || t(\"未知\")" in cr
    en = _dict("i18n_en.ts")
    assert en["一层平面图 R1 按房间计数 + 红点图 + 坐标表"].startswith("Ground-floor plan") and "李经理" not in en
    ap = _r("ApprovalSheets.tsx")
    assert '<span className="qs-ava" aria-hidden="true">{Array.from(t(who))[0]}</span>' in ap   # 原来取中文首字「内」
    dm = _r("DotMatrix.tsx")
    assert '.join(getLang() === "zh" ? "，" : ", ")' in dm                               # 读屏文字外文界面不用全角逗号


# ───────────────────────── E5-3 ─────────────────────────
# 公开演示版（以及没有后端地址时的演示态）：英 / 马界面的演示数据跟着语言。只查词典（tKnown / tDemo·不送 AI——公开演示版
# 没有后端）；真实数据一律不经过这些函数；中文界面原样（tKnown / tDemo 在中文下返回原值）。

def _cjk(s: str) -> bool:
    return any("一" <= c <= "鿿" for c in s)


def _block(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def test_E5_3_tDemo只查词典_中文原样() -> None:
    s = _r("i18n.ts")
    body = _block(s, "export function tDemo<T>(x: T): T {", "/** 精确命中才译")
    assert 'if (_lang === "zh") return x;' in body
    assert 'typeof v === "string" ? tKnown(v)' in body                    # 只查词典，不排队送 AI
    assert "td(" not in body and "_pending" not in body
    assert "Object.getPrototypeOf(v) === Object.prototype" in body       # 只走普通对象 / 数组，键名不动
    assert "**只给演示数据用**" in s


def test_E5_3_tDemo每处调用都在演示分支里() -> None:
    hits = 0
    for p in SRC.glob("*.tsx"):
        for ln in p.read_text(encoding="utf-8").splitlines():
            code = ln.split("//")[0]
            if re.search(r"\btDemo\(", code) and "import" not in code:
                hits += 1
                assert "demo" in code, (p.name, ln.strip()[:120])          # demo ? tDemo(…) : 原样 / if (demo) { …tDemo(…) }
    assert hits >= 12


def test_E5_3_内容中心演示稿跟语言() -> None:
    cc = _r("ContentCenter.tsx")
    demo = _block(cc, "function demoDrafts(): ContentDraft[] {", "// 演示态「检查」")
    assert "const L = _demoL, H = _demoH, LG = _demoLg;" in demo
    en, ms = _dict("i18n_en.ts"), _dict("i18n_ms.ts")
    # 标题 / 正文 / 作者 / 平台回执 / 审查片段：中文字面量一律包在 L(…) 里，并且有英文和马来语
    raw = re.findall(r'(?:title|body|created_by_name|error|next|snippet|suggestion|by|approved_by): "((?:[^"\\]|\\.)*)"', demo)
    assert not [x for x in raw if _cjk(x)], [x for x in raw if _cjk(x)]
    wrapped = [json.loads(f'"{x}"') for x in re.findall(r'\bL\("((?:[^"\\]|\\.)*)"\)', demo)]
    assert len(wrapped) >= 30
    for k in wrapped:
        if not _cjk(k):                                                     # 示例人名换成英文名：各语言原样显示，不用译
            continue
        assert k in en and k in ms, k
        assert not _cjk(en[k]) and not _cjk(ms[k]), k
        assert "¥" not in en[k] and "¥" not in ms[k], k                     # 英 / 马演示稿的价格写 RM（与 E4 公开演示版同口径）
    # 话题：按「话题｜话题」取（话题不带空格·不和界面同名词共用一条）
    tags = re.findall(r'H\(\[([^\]]*)\]\)', demo)
    assert len(tags) >= 8
    for grp in tags:
        for x in re.findall(r'"([^"]+)"', grp):
            for d in (en, ms):
                v = d[f"{x}｜话题"]
                assert v and " " not in v and not _cjk(v), (x, v)
    # 被拦的那条（绝对化用语）译成外文后演示「检查」照样拦得住；拦下的片段仍是正文里的原话
    body_k = "本周六、周日店庆两天，全场满 200 减 30。\n全网最低，错过再等一年！"
    snip_k = "满 200 减 30。\n全网最低，错过再等一年！"
    assert "cheapest" in en[body_k].lower() and "terbaik di dunia" in ms[body_k].lower()
    for d in (en, ms):
        assert d[snip_k] in d[body_k]
        assert d["三步就能用。\n首发价 ¥99，到店扫码还送收纳袋"] in d["新品今天正式上架！\n一步打开，两步调好，三步就能用。\n首发价 ¥99，到店扫码还送收纳袋。"]
    assert "(?:[¥￥$€]|\\bRM)\\s?\\d[\\d,.]*" in cc                         # 演示「检查」认 RM 价格（与 E4-2 合并后同一条正则）
    # 稿子被译成外文时 lang 跟着标；中文界面 / 本来就是外文的稿原样
    assert 'getLang() === "zh" || lang !== "zh" || tKnown(title) === title ? lang : getLang() === "ms" ? "ms" : "en";' in cc


def test_E5_3_内容中心演示态切语言即时换_真实数据不动() -> None:
    cc = _r("ContentCenter.tsx")
    assert "const lang = useLang();" in cc
    eff = _block(cc, "const demoLang = useRef(lang);", "}, [demo, lang]);")
    assert "if (!demo || demoLang.current === lang) return;" in eff           # 只在演示态、只在语言真变了时
    assert "const fresh = demoDrafts();" in eff and "setItems(fresh);" in eff
    assert 'key={open === "new" ? "new" : demo ? `${open.id}:${lang}` : open.id}' in cc   # 编辑页随语言重开（真实数据 key 不变）
    assert "setItems(Array.isArray(r?.items) ? r.items : []);" in cc            # 真实草稿照原样进列表
    ve, ml = _r("VideoEdit.tsx"), _r("MediaLibrary.tsx")
    assert '"周末到店可以现场试一试"].map((x) => tKnown(x));' in _block(ve, "export function demoEdit(", "let at = 0;")
    assert 'draft_title: tKnown(String(o.draft_title || "")),' in _block(ml, "function demoItems(): LibItem[] {", "return [")


def test_E5_3_业务全景与其它页演示数据跟语言() -> None:
    bv, bc = _r("BizView.tsx"), _r("BizConflicts.tsx")
    assert ": (demo ? tDemo(list) : list).map((x, i) => (" in bv
    assert "<EntityCard ent={demo ? tDemo(ent) : ent}" in bv
    assert "const items: Item[] = demo ? tDemo(d.items || []) : d.items || [];" in bc
    en, ms = _dict("i18n_en.ts"), _dict("i18n_ms.ts")
    for k in ("完成", "还没验收", "已验收", "滨江改造项目", "方案确认"):
        assert k in en and k in ms, k
    # 其它页：演示常量里的中文都有英文和马来语（tDemo 只查词典，缺了就会停在中文）
    for f, var in (("EmailInbox.tsx", "DEMO_ITEMS"), ("AssistantsPanel.tsx", "DEMO"), ("FileScanPanel.tsx", "DEMO_RECS"),
                   ("ColleagueHabits.tsx", "DEMO"), ("OpenApiSection.tsx", "DEMO"), ("AgentStorefront.tsx", "DEMO"),
                   ("BizView.tsx", "DEMO_LIST"), ("BizConflicts.tsx", "DEMO")):
        src = _r(f)
        assert f"tDemo({var})" in src or f"tDemo({var}." in src or "tDemo(list)" in src or "tDemo(d.items" in src, f
        m = re.search(r"const " + var + r"\b[^=]*=\s*", src)
        assert m, (f, var)
        i, depth, j = m.end(), 0, m.end()
        while j < len(src):
            if src[j] in "[{(":
                depth += 1
            elif src[j] in "]})":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        for v in re.findall(r'"((?:[^"\\]|\\.)*[一-鿿](?:[^"\\]|\\.)*)"', src[i:j + 1]):
            k = json.loads(f'"{v}"')
            assert k in en and k in ms, (f, k)


def test_E5_3_通知与审批头像取译名首字() -> None:
    np_ = _r("NotifyPanel.tsx")
    assert 'Array.from(t(name))[0]?.toUpperCase()' in np_ and "name.slice(0, 1).toUpperCase()" not in np_


def test_E5_3_不用公开演示版开关_正常构建与公开演示版同一套演示数据() -> None:
    # 本批只在「演示态」（没有后端地址 / 公开演示版·demo 为真）里本地化——没有新增 __PUBLIC_DEMO__ 分支（折叠规矩由 test_public_demo_1123 锁）
    for f in ("ContentCenter.tsx", "BizView.tsx", "BizConflicts.tsx", "EmailInbox.tsx", "AssistantsPanel.tsx", "FileScanPanel.tsx",
              "HelpCenter.tsx", "ColleagueHabits.tsx", "McpPanel.tsx", "OpenApiSection.tsx", "AgentStorefront.tsx", "VideoEdit.tsx",
              "MediaLibrary.tsx", "NotifyPanel.tsx", "ComputeRuns.tsx"):
        assert "__PUBLIC_DEMO__" not in _r(f), f
