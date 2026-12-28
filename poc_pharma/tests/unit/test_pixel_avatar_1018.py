"""宣传片后「这个我喜欢 做成他们的动态头像显示吧」。六位 AI 同事的头像换成 9×9 像素动态头像（frontend/src/AgentPixel.tsx
+ agentpixel.css）。锁住：① 六个图标与 定稿逐格一致；② 外形/配色（瓷面底·主色 #6d28d9·每第 5 个亮格 #8b5cf6·小尺寸去投
影·深色版）；
③ 动态只按 「慢·稀·错开」：约五分之一亮格 4~6 秒只变明暗（0.55~1）、不变色不发光不缩放不位移、无悬停弹层、不起
requestAnimationFrame、「减少动态效果」完全静止；④ 所有显示 AI 同事头像的位置都换成新组件（逐处列出）；
⑤ 人类头像不动；⑥ 同事身份映射复用通知中心那份；⑦ 两份老面板（ModuleDetail / LiquidModules）同处同改、该段逐字一致。"""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"

# 定稿（照抄·`#`=亮格 `.`=暗格）
ICONS = {
    "Nova": ["....#....", "....#....", "...###...", "..#####..", "#########", "..#####..", "...###...", "....#....", "....#...."],
    "Aria": [".#######.", "#########", "##.....##", "#########", "##.....##", "#########", ".#######.", "..##.....", ".#......."],
    "Iris": [".........", ".##...##.", "####.####", "#########", "#########", ".#######.", "..#####..", "...###...", "....#...."],
    "Atlas": [".......##", ".......##", "....##.##", "....##.##", ".##.##.##", ".##.##.##", ".##.##.##", ".##.##.##", "#########"],
    "Ann": ["..#####..", ".#.....#.", "#.......#", "#.#...#.#", "#.......#", "#.#...#.#", "#..###..#", ".#.....#.", "..#####.."],
    "Esther": [".#.....#.", "#########", "#.......#", "#########", "#.#.#.#.#", "#########", "#.#.#.#.#", "#########", "........."],
    # 第 7 位 Argus（安全与隐私值守）：盾牌 + 钥匙孔（认可）
    "Argus": [".#######.", "#########", "###...###", "###...###", "####.####", ".###.###.", ".#######.", "..#####..", "...###..."],
}


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _css_block(css: str, head: str) -> str:
    i = css.index(head)
    j, depth = css.index("{", i), 0
    for k in range(j, len(css)):
        depth += {"{": 1, "}": -1}.get(css[k], 0)
        if depth == 0:
            return css[j + 1:k]
    raise AssertionError(head)


def test_六个图标与定稿逐格一致() -> None:
    s = _read("AgentPixel.tsx")
    start = s.index("export const AGENT_PIXEL_ICONS")
    block = s[start:s.index("\n};", start)]
    assert re.findall(r"^\s+(\w+): \[", block, re.M) == list(ICONS)        # 恰好这七位、顺序同定稿
    for name, rows in ICONS.items():
        assert len(rows) == 9 and all(len(r) == 9 and set(r) <= {".", "#"} for r in rows)
        m = re.search(rf"^\s+{name}: \[(.*?)\],", block, re.M)
        assert m, name
        assert re.findall(r'"([.#]+)"', m.group(1)) == rows, name


def test_外形与配色() -> None:
    css = _read("agentpixel.css")
    base = _css_block(css, ".qk-agpx {")
    assert "--agpx-on: #6d28d9; --agpx-on2: #8b5cf6;" in base                  # 亮格主色 + 层次色
    assert "background: linear-gradient(135deg, #ffffff 0%, #f0eef6 100%);" in base   # 白 → #f0eef6 斜向渐变
    assert "border: 1px solid rgba(22, 20, 44, .06);" in base and "box-shadow:" in base   # 极淡描边 + 柔投影
    assert _css_block(css, ".qk-agpx.sm {").strip() == "box-shadow: none;"      # ≤28px 列表头像去投影只留浅底
    dk = _css_block(css, ".qk-agpx.dk {")                                        # 深底版：暗格/底跟着换，深底上看得清
    assert "--agpx-off: rgba(255, 255, 255, .09);" in dk and "--agpx-on: #a78bfa;" in dk
    tsx = _read("AgentPixel.tsx")
    assert "tone2: on && lit % 5 === 4" in tsx                                   # 每第 5 个亮格用层次色
    assert 'shapeRendering="crispEdges"' in tsx                                  # 小尺寸不糊：取整到物理像素 + 不抗锯齿
    assert "const sqOf = (p: number) => (p <= 2 ? p : Math.round((p * 2) / 3));" in tsx   # 方块:缝 ≈ 2:1（4px+2px 比例）
    assert "const compact = size <= 28;" in tsx


def test_动态只变明暗_慢稀错开_减少动态效果完全静止() -> None:
    css = _read("agentpixel.css")
    kf = _css_block(css, "@keyframes qkAgpxTw")
    props = set(re.findall(r"([a-z-]+)\s*:", kf))
    assert props == {"opacity"}                                                  # 不变色/不发光/不缩放/不位移
    assert "opacity: var(--twa, .55)" in kf
    assert ".qk-agpx rect.tw { animation: qkAgpxTw var(--twd, 5s) ease-in-out var(--twl, 0s) infinite; }" in css
    red = css[css.index("@media (prefers-reduced-motion: reduce)"):]
    assert ".qk-agpx rect.tw { animation: none !important; opacity: 1; }" in red
    assert ":hover" not in css and "filter" not in css and "drop-shadow" not in css
    assert "transform: none !important" in css                                  # 外层行悬停放大不许作用到头像
    tsx = _read("AgentPixel.tsx")
    assert "const n = Math.max(1, Math.round(litCells.length / 5));" in tsx      # 约五分之一亮格
    assert "dur: 4 + hash(name, k + 101) * 2" in tsx                             # 周期 4~6 秒
    assert "low: 0.55 + hash(name, k + 307) * 0.1" in tsx                        # 最暗 0.55~0.65
    code = re.sub(r"//[^\n]*", "", tsx)                                       # 只看代码（注释里写了「不起 requestAnimationFrame」）
    assert "requestAnimationFrame" not in code and "setInterval" not in code
    assert "onMouseEnter" not in code and "title=" not in code                   # 鼠标经过绝不弹东西
    assert tsx.count("new IntersectionObserver(") == 1                           # 全站共用一个：离屏停动画
    assert "const lag = (epoch + c.tw.off + ph) % c.tw.dur;" in tsx              # 相位按全局时钟：重挂不跳


def test_所有AI同事头像位置都换成新组件() -> None:
    np_ = _read("NotifyPanel.tsx")
    assert "if (!sys && agentPixelName(name)) return <AgentPixel agent={name} size={size} seed={seed} />;" in np_
    assert "<AgentAvatar name={n.agent} seed={n.id} />" in np_                  # 通知中心每条来源同事
    assert "<AgentAvatar name={v.agent} size={30} seed={tt.id} />" in _read("NotifyWatcher.tsx")   # 新通知轻提示

    chat = _read("LiquidChat.tsx")                                               # 对话中枢：气泡/思考胶囊旁/会话栏 AI 团队
    assert ("const Ava = useCallback(({ k, size = 30, seed }: { k?: string; size?: number; seed?: number }) => (\n"
            '    <AgentPixel agent={AGENTS.find(([ak]) => ak === k)?.[1] || "Nova"} size={size} dark={dark} seed={seed} />\n'
            "  ), [dark]);") in chat
    assert '(AGENTS.find(([ak]) => ak === k)?.[1] || "N")[0]' not in chat        # 旧首字母圆标已去掉
    assert "<Ava k={k} size={22} />" in chat
    assert '<Ava k={m.agent === "team" ? "nova" : m.agent} seed={i} />' in chat
    assert chat.count('<Ava k={typing === "team" ? "nova" : typing} />') == 2

    app = _read("LiquidApp.tsx")                                                 # 员工与权限「AI 同事状态」
    assert "<AgentPixel agent={n0} size={22} dark={dark} />" in app
    assert "fontSize: 11.5, fontWeight: 700 }}>{n0[0]}</span>" not in app

    ap = _read("ApprovalSheets.tsx")                                             # 审批记录：发起同事
    assert "lead={agentPixelName(who) ? <AgentPixel agent={who} size={30} seed={it.ticket} style={{ marginTop: 1 }} />" in ap

    line = ("lead={agentPixelName(who) ? <AgentPixel agent={who} size={30} seed={c.id} style={{ marginTop: 1 }} />"
            " : <QsAva name={who} />}")
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):                          # 行为监控 → 历史会话
        assert _read(f).count(line) == 1, f

    hub = _read("ChatHub.tsx")                                                   # 老版对话中枢（?classic·深色）
    assert "if (agentPixelName(a?.n)) return <AgentPixel agent={a.n} size={size} dark seed={seed} />;" in hub
    assert "borderRadius: Math.round((isMobile ? 42 : 46) * 0.3)" in hub        # 在线光晕外框随头像改成圆角方块


def test_人类头像不像素化() -> None:
    for f in ("profileAvatar.tsx", "ProfilePage.tsx", "listKit.tsx", "SysUI.tsx"):
        assert "AgentPixel" not in _read(f), f
    app = _read("LiquidApp.tsx")
    assert "<UserAvatar size={dark ? 27 : 28} fallback={bossName}" in app       # 右上角本人头像照旧
    assert "lead={<QsAva name={t(String(r.name))} />}" in app                    # 团队成员（员工）照旧首字母


def test_同事身份复用通知中心映射() -> None:
    tsx = _read("AgentPixel.tsx")
    assert 'import { agentDisplay } from "./notifyFormat";' in tsx
    assert "const n = agentDisplay(raw);" in tsx
    for k in ('"orchestrator"', '"secretary"', '"concierge"', '"anan"', '"mi"'):   # 不另起一份身份映射
        assert k not in tsx, k
    assert not re.search(r"(?<![\w.])t[df]?\(", tsx) and "i18n" not in tsx   # 无新增界面文字（不用补三语）
