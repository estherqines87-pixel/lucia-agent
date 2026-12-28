"""第二轮走查：演示数据版 + 假后端版各把英/马界面逐页点开（按钮/页签/弹窗再往里一层/悬停卡片），另用语法树查「有译文但显
示时没走翻译」的地方。这里锁住查出来的几类漏网：
① 只有中文标点的拼接片段（「」？）马来语缺译；② 显示处直接输出中文（改密码弹窗提示/待批事项原因/头像首字）；
③ 句型里代入的人名客户名原来永远不送翻译；④ 「原因 · 内容」拼起来的通知摘要整串对不上词典；
⑤ 按钮转交到对话中枢的指令在英/马界面显示中文、同事也用中文回；⑥ 浏览器标签页标题写死中文；⑦ 开箱引导整段。"""
from __future__ import annotations

import json
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _keys(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', _read(name)):
        try:
            out[json.loads(m.group(1))] = json.loads(m.group(2))
        except ValueError:
            pass
    return out


def test_标点片段两种语言都有() -> None:
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        d = _keys(name)
        for k in ("「", "」", "」？", "）", "）。", "删除「"):
            assert k in d, (name, k)
        assert "」" not in d["」？"] and "？" not in d["」？"]          # 原来马来语删除确认框显示 Padam "公司介绍.pdf」？


def test_显示处不再直出中文() -> None:
    app = _read("LiquidApp.tsx")
    assert "{t(modalMsg)}" in app                                         # 改密码弹窗：提交中…/密码已修改/原密码不对
    assert '<span title={isOnline(k0) ? t("在线") : t("离线")}' in app
    assert '${td(r.task || r.reason || "")}' in app                       # 待批事项：后端给的原因/内容
    assert 'tf("（{x} 提交）", { x: td(person(r.requester)) })' in app
    assert "lead={<QsAva name={t(String(r.name))} />}" in app             # 头像首字跟显示的译名一致
    assert '[t("时间"), t("事项"), t("增减"), t("余额")].join(",")' in app   # 积分流水 CSV 表头
    assert "<CountUp text={td(String(k.value))} />" in app
    assert "{td(pp.customer_name || pp.name) || t(\"未命名客户\")}" in app
    assert "tdSeg(String(onb.message" in app                               # 开箱引导多行（末尾另起一行播报台账）


def test_句型代入的名字单独送翻译_等译好不进缓存() -> None:
    s = _read("i18n.ts")
    i = s.index("function _byPattern(")
    body = s[i:s.index("function _quiet(")]
    assert "const v = _quiet(m[i + 1]);" in body and "const v2 = td(v);" in body
    assert "if (wait) return r;" in body and body.index("if (wait) return r;") < body.index("_patHit.set(ck, r);")


def test_拼接的通知摘要按行按段翻() -> None:
    s = _read("i18n.ts")
    assert "export function tdSeg(" in s
    seg = s[s.index("export function tdSeg("):s.index("export function onLang(")]
    assert 's.split("\\n")' in seg and 's.split(" · ")' in seg
    assert "_byPattern(s) === null" in seg                                 # 整串句型能对上就不拆
    n = _read("NotifyPanel.tsx")
    assert "{dm(tdSeg(n.summary))}" in n and "{dm(tdSeg(n.body))}" in n   # 演示通知翻译之后再换本币符号（真实通知 dm 原样）
    w = _read("NotifyWatcher.tsx")
    assert '`${td(v.title)}${v.summary ? "\\n" + tdSeg(v.summary) : ""}`' in w   # 桌面系统通知原来直出中文


def test_按钮转交的指令_英马界面显示译文并请同事用该语言回() -> None:
    c = _read("LiquidChat.tsx")
    i = c.index("const askedRef = useRef<string | null>(null);")
    body = c[i:i + 1600]
    assert 'shownNext.current = lang === "zh" ? "" : td(ask);' in body
    assert "(Please reply in English.)" in body and "(Sila balas dalam Bahasa Melayu.)" in body
    assert "const shownText = opts?.shown || shownNext.current || raw" in c
    # 发给后端的仍是中文原文（分诊/调研章法按中文关键词判）——不翻指令本身（转交指令按原指令执行，带 { plan: false } 绕过互
    # 译/先出方案模式——送出的仍是 out）
    assert "send(out, m[1], { plan: false }); else send(out, undefined, { plan: false });" in body and "const out = lang === \"en\" ? `${ask}" in body


def test_标签页标题跟随语言() -> None:
    m = _read("main.tsx")
    assert 'document.title = t("Lucia · AI 中控")' in m and "onLang(_title)" in m
    assert "export function onLang(" in _read("i18n.ts")


def test_新补的句型与开箱引导() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for k in ("帮我调研一下{x}，按调研章法出一份完整报告", "帮我查：{x}", "「{x}」这个话题是什么，讲讲", "{x}（演示）",
              "未命名客户的{y}流程停在第 {n} 步「{z}」已 {d} 天没动，要不要让对口同事跟进一下？",
              "全部就绪 ✅ 已为您分类归档并核实无误：{x}，各位 AI 同事均已上线，您可以放心使用您的系统了。",
              "（业务台账已就绪：新建 {n} 张、已有 {d} 张，均已真实创建核实。）",
              "Aria · 销售", "Iris · 客户", "Atlas · 经营", "Ann · 客服"):
        assert k in en and k in ms, k
        assert not re.search(r"[一-鿿]", en[k] + ms[k]), k


def test_开箱引导每个分支都有整句译文() -> None:
    from poc_pharma.shared import onboarding as o
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for st in ("feishu_setup", "feishu_config", "indexing", "verifying", "needs_upload", "still_empty"):
        msg = o._msg(st, {"internal": 0, "concierge": 0, "bad": 0})
        assert msg in en and msg in ms, st


def test_桌面主进程文字跟界面语言() -> None:
    root = SRC.parent / "electron"
    mc = (root / "main.cjs").read_text(encoding="utf-8")
    pre = (root / "preload.cjs").read_text(encoding="utf-8")
    assert 'setLang: (lang) => ipcRenderer.send("qk-lang", lang),' in pre
    assert 'ipcMain.on("qk-lang",' in mc and "tray.setContextMenu(trayMenu())" in mc
    for zh in ("打开Lucia", "退出", "去下载新版", "稍后", "Lucia AI 中控"):
        assert f'L("{zh}")' in mc, zh                                         # 托盘菜单/更新弹窗/通知默认标题
        assert mc.count(f'"{zh}":') >= 2, zh                                  # en / ms 各一份
    assert "qkDesktop?.setLang?.(getLang())" in _read("main.tsx")             # 旧版桌面壳没有此接口也不报错


def test_飞书自动配置进度提示按界面语言显示() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for f in ("FeishuSetup.tsx", "LiquidFeishuSetup.tsx"):
        assert '${td(p.msg || "")}' in _read(f), f
    eng = (SRC.parent / "electron" / "feishu_autoconfig.js").read_text(encoding="utf-8")
    fixed = re.findall(r'emit\("(?:step|ok|warn|err)", "([^"]*[一-鿿][^"]*)"\)', eng)
    assert len(fixed) > 15
    miss = [s for s in fixed if s not in en or s not in ms]
    assert not miss, miss
