"""「AI 可能出错」加到三个 AI 产出页 + 每处带「了解更多」（B「三个页面下面加的要有链接，像那样」）。

① 三个产出页：深度研究报告 / 简历打分结果（榜单 + 候选详情）/ 内容中心一条内容页（草稿与成片预览）下面各一行同一个声明组件；
② 所有声明（对话框下面四处 + 三个产出页 + 对外客服页）都带「了解更多」→ 产品内说明「AI 回答不准怎么办」
   （四段：为什么会答错 / 怎么核对 / 系统已经兜住的几件事 / 发现答错了怎么办 + 直接发给服务方的反馈框）；
   对外客服页给访客一份同页展开说明（访客口径·不提内部功能）；
③ 客户可见面不出现任何模型名 / 厂商名，不外链到任何第三方网站；兜底那几条逐条对到代码；三语齐；两壳同一处。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
PKG = ROOT / "poc_pharma"
KEFU = PKG / "agents" / "concierge" / "web" / "index.html"
_VENDOR_NAMES = re.compile(
    r"claude|anthropic|openai|chatgpt|\bgpt|gemini|deepseek|qwen|千问|通义|文心|豆包|kimi|"
    r"opus|sonnet|haiku|grok|llama|mistral|模型", re.I)


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _keys(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', _read(SRC / name)):
        try:
            out[json.loads(m.group(1))] = json.loads(m.group(2))
        except ValueError:
            pass
    return out


def _code(s: str) -> str:
    return "\n".join(ln.split("//", 1)[0] for ln in s.splitlines())


def _zh_literals(s: str) -> list[str]:
    return re.findall(r'"([^"\n]*[一-鿿][^"\n]*)"', _code(s))


# ───────────────────────── ① 三个 AI 产出页 ─────────────────────────
def test_深度研究报告下面一行_在结果块里_导出按钮之后() -> None:
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        s = _read(SRC / f)
        assert 'import AiNote from "./AiNote";' in s, f
        i_res = s.index('<Sect>{t("研究结果")}</Sect>')
        i_exp = s.index('t("导出 Word 报告")', i_res)
        i_note = s.index("<AiNote ", i_exp)
        assert i_note < s.index("</>)}", i_exp), f"{f}：声明要在「研究结果」这一块里（有结果才显示）"


def test_简历打分结果_榜单与候选详情各一行() -> None:
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        s = _read(SRC / f)
        i_iv = s.index('<Sect note={t("AI 按候选人定制")}>{t("面试题")}</Sect>')
        i_detail = s.index("<AiNote ", i_iv)
        assert i_detail < s.index("const rankLeft = (", i_iv), f"{f}：候选详情页最下面"
        i_cmp = s.index('<Sect note={t("AI 横向对比 · 基于已评分")}>{t("对比结论")}</Sect>')
        i_rank = s.index("<AiNote ", i_cmp)
        assert i_rank < s.index('{t("没打上分")}', i_cmp), f"{f}：打分榜单下面（没打上分那一组之前）"
        assert "{!!goodList.length && <AiNote " in s, f"{f}：有打上分的才显示"


def test_两壳同一处_逐字一致() -> None:
    a, b = _read(SRC / "ModuleDetail.tsx"), _read(SRC / "LiquidModules.tsx")
    la = [ln.strip() for ln in a.splitlines() if "<AiNote " in ln]
    lb = [ln.strip() for ln in b.splitlines() if "<AiNote " in ln]
    assert la == lb and len(la) == 3


def test_内容中心_一条内容页最下面一行_两壳共用() -> None:
    s = _read(SRC / "ContentCenter.tsx")
    assert 'import AiNote from "./AiNote";' in s and s.count("<AiNote ") == 1
    i_view = s.index("function DraftView(")
    i_note = s.index("<AiNote ", i_view)
    assert s.index("<CheckCard ", i_view) < i_note < s.index("function EditCard(", i_view)
    app = _read(SRC / "LiquidApp.tsx")
    assert 'case "内容中心": return dark ? panelWrap("content")' in app        # 两壳共用这一份内容中心


# ───────────────────────── ② 了解更多 → 产品内说明 ─────────────────────────
def test_每一处声明都带了解更多_只打开产品内说明() -> None:
    note = _read(SRC / "AiNote.tsx")
    assert 'import { showAiHelp } from "./AiHelp";' in note and "onClick={showAiHelp}" in note
    assert "href" not in note and "window.open" not in note and "openExternal" not in note
    # 所有声明都经这一个组件：对话框下面四处 + 三个产出页七个挂点（深度研究 / 简历榜单 / 候选详情两壳各一 + 内容中心）
    users = {f.name: _read(f).count("<AiNote ") for f in SRC.glob("*.tsx") if "<AiNote " in _read(f)}
    # 专项小助手的对话框下面一处、线下面谈 AI 整理的纪要下面一处
    assert users == {"LiquidChat.tsx": 2, "ChatHub.tsx": 1, "ArgusPage.tsx": 1, "ModuleDetail.tsx": 3,
                     "LiquidModules.tsx": 3, "ContentCenter.tsx": 1, "AssistantsPanel.tsx": 1,
                     "FaceMeetingPanel.tsx": 1,
                     "DocExtractPanel.tsx": 1,
                     "TrialBenchPanel.tsx": 1,
                     "PhotoCheck.tsx": 1}, users   # 试验场的两份 AI 回答下面 # ：单据识别页（AI 拆出的字段）也是 AI 产出页 # C10-2：拍照认商品的候选（本机识别 + 比对）


def test_说明四段_结构照参考那篇写_内容是自己的() -> None:
    s = _read(SRC / "AiHelp.tsx")
    assert "export function showAiHelp(): void" in s and "mountOverlay(" in s
    titles = re.findall(r'title: "([^"]+)"', s)
    assert titles == ["为什么会答错", "怎么核对", "系统已经替你兜住的几件事", "发现答错了怎么办"]
    for k in ("不确定的也说得很像真的", "资料里没有的，它可能会猜", "最新的情况它可能不知道", "理解偏了",       # 为什么会错
              "有出处的说法才算数", "回到原始资料看一眼", "重要决定人工再确认", "价格以系统和正式报价为准",     # 怎么核对
              "当场指出来", "把错的来源改掉", "告诉服务方", "拦不住所有错"):                          # 答错了 / 诚实边界
        assert k in s, k


def test_说明里直接能发给服务方_带类别() -> None:
    s = _read(SRC / "AiHelp.tsx")
    assert 'sendFeedback(txt, "ai_answer")' in s and "t(FEEDBACK_NOTE)" in s and "maxLength={FEEDBACK_MAX}" in s
    from poc_pharma.shared import feedback_relay
    assert feedback_relay.CATEGORIES["ai_answer"] == "AI 回答不准"


def test_说明不外链_不出现模型名厂商名_不出现内部用语() -> None:
    for f in ("AiHelp.tsx", "AiNote.tsx", "feedback.ts"):
        s = _read(SRC / f)
        assert not _VENDOR_NAMES.search(s), f
        assert "http" not in _code(s) and "href" not in s, f
    s = _read(SRC / "AiHelp.tsx")
    for w in ("价格红线", "人设配置", "知识包", "投射", "Boss", "处方药", "医药", "token", "审计", "Jev"):
        assert w not in _code(s), w


def test_说明三语齐() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    lits = _zh_literals(_read(SRC / "AiHelp.tsx")) + _zh_literals(_read(SRC / "feedback.ts"))
    assert len(lits) >= 40
    miss = [k for k in lits if k not in en or k not in ms]
    assert not miss, miss[:5]
    assert en["了解更多"] == "Learn more" and ms["了解更多"] == "Ketahui lebih lanjut"
    for v in (en, ms):
        for k in lits:
            assert not _VENDOR_NAMES.search(v[k]), (k, v[k])


def test_手机宽_英马按句拆后了解更多单独成块() -> None:
    """了解更多是自己一块（inline-block·不折行），放不下时整块换到下一行，不在词中间断开。"""
    note = _read(SRC / "AiNote.tsx")
    assert 'display: "inline-block"' in note and 'whiteSpace: "nowrap"' in note
    assert '{" "}<button type="button"' in note


# ───────────────────────── ③ 对外客服页：访客口径的同页说明 ─────────────────────────
def test_对外客服页_了解更多打开同页访客说明_三语() -> None:
    s = _read(KEFU)
    assert '<a href="#" id="aimore" role="button" aria-controls="aihelp">了解更多</a>' in s
    assert '<div class="sheet" id="aihelp" hidden role="dialog" aria-modal="true"' in s
    for v in ("more:'了解更多'", "more:'Learn more'", "more:'Ketahui lebih lanjut'"):
        assert v in s, v
    assert s.count("hs:[[") == 3
    script = re.search(r"<script>(.*)</script>", s, re.S).group(1)
    assert "(?<" not in script, "访客浏览器：不许后行断言"
    assert "innerHTML" not in script.split("const hp=")[1], "说明内容用 textContent 拼，不拼 HTML"
    assert "e.key==='Escape'" in script and "hideHelp" in script


def test_对外客服页说明_访客口径_说到的转人工说法真的认() -> None:
    s = _read(KEFU)
    seg = s[s.index("ai:'由 AI 回答"):s.index("}}[LG];")]
    assert not _VENDOR_NAMES.search(seg) and "Lucia" not in seg
    for w in ("知识库", "审批", "老板", "积分", "设置", "意见反馈", "同事"):
        assert w not in seg, w
    assert "http" not in seg
    from poc_pharma.agents.concierge import external_gate
    for phrase in ("转人工", "talk to a human", "cakap dengan kakitangan"):
        assert phrase in seg and external_gate.wants_human(phrase), phrase


def test_对外客服页_声明文字的翻译只换文字_了解更多留着() -> None:
    s = _read(KEFU)
    assert "ax=document.getElementById('aitx')" in s and "ax.textContent=''" in s
    assert "an.textContent=''" not in s, "整行清空会把「了解更多」一起抹掉"
    assert "document.getElementById('aimore').textContent=TX.more" in s


# ───────────────────────── 客户手册第 9 节同步 ─────────────────────────
