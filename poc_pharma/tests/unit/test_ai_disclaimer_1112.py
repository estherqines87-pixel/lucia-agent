"""「AI 可能出错」声明。

照主流 AI 助手的做法加三处：
① 员工和 AI 同事对话的每个输入框下面一行浅灰小字「AI 同事可能会出错，重要信息请核对。」
   （2.0 对话中枢欢迎页 + 对话中两处 / 旧版对话中枢 / 安全值守「和 Argus 说」·桌面端同一份前端）；
② 对外网页客服（Ann 对外面·服务端静态页）输入框下面「由 AI 回答，可能有误，重要事项以人工确认为准。」三语跟浏览器语言；
③ 客户手册第 9 节「AI 回答不准怎么办」（为什么会错 / 怎么核对 / 系统兜底 / 答错了怎么办）+ PDF 重渲染。
锁住：三处文案在、三语齐、文案里没有任何模型名 / 厂商名（客户可见面铁律）、两壳没被单边改、手册这一节在。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SRC = REPO / "frontend" / "src"
KEFU = REPO / "poc_pharma" / "agents" / "concierge" / "web" / "index.html"
NOTE_ZH = "AI 同事可能会出错，重要信息请核对。"
NOTE_EN = "AI colleagues can make mistakes. Please double-check important information."
NOTE_MS = "Rakan AI mungkin melakukan kesilapan. Sila semak semula maklumat penting."
KEFU_ZH = "由 AI 回答，可能有误，重要事项以人工确认为准。"
KEFU_EN = "Answered by AI and may contain errors. Please confirm important matters with our staff."
KEFU_MS = "Dijawab oleh AI dan mungkin terdapat kesilapan. Sila sahkan perkara penting dengan kakitangan kami."

# 客户可见面不许出现的模型名 / 厂商名（大小写不敏感）
_VENDOR_NAMES = re.compile(
    r"claude|anthropic|openai|chatgpt|\bgpt|gemini|deepseek|qwen|千问|通义|文心|豆包|kimi|"
    r"opus|sonnet|haiku|grok|llama|mistral|模型",
    re.I,
)


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _dict(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', _read(SRC / name)):
        out[json.loads(m.group(1))] = json.loads(m.group(2))
    return out


# ─────────────────────────── ① 对话输入框下面 ───────────────────────────

def test_chat_note_component_fixed_text_and_restrained_style() -> None:
    """一份组件多处共用：文案写死在组件里（i18n 覆盖锁能扫到），浅灰小字、不加图标。（B「要有链接，像那样」）：句末一个「了解
    更多」——只打开产品内说明（showAiHelp），不外链。"""
    s = _read(SRC / "AiNote.tsx")
    assert f't("{NOTE_ZH}")' in s
    assert "fontSize: 12," in s and 'textAlign: "center"' in s and 'role="note"' in s
    assert "<a " not in s and "href" not in s and "<svg" not in s and "<img" not in s
    assert 'onClick={showAiHelp}' in s and 't("了解更多")' in s and s.count("onClick") == 1
    # 手机宽：按句拆 inline-block（在句与句之间换行·不在半句中间断开）
    assert 'split(/(?<=[.!?])\\s+/)' in s and 'display: "inline-block"' in s


def test_chat_note_three_languages() -> None:
    en, ms = _dict("i18n_en.ts"), _dict("i18n_ms.ts")
    assert en.get(NOTE_ZH) == NOTE_EN
    assert ms.get(NOTE_ZH) == NOTE_MS


def test_chat_note_splits_into_sentences_that_fit_a_phone() -> None:
    """英 / 马按句拆成两段、每段放得进 360px 手机（12px 字·约 55 个字母内）；中文一句不拆。"""
    rx = re.compile(r"(?<=[.!?])\s+")
    assert rx.split(NOTE_ZH) == [NOTE_ZH]
    for s in (NOTE_EN, NOTE_MS):
        parts = rx.split(s)
        assert len(parts) == 2 and all(len(p) <= 55 for p in parts), parts


def test_chat_note_under_every_chat_input() -> None:
    """2.0 对话中枢两处（对话中输入卡下面 + 欢迎页输入卡下面）、旧版对话中枢、安全值守问答各一处。"""
    chat = _read(SRC / "LiquidChat.tsx")
    assert 'import AiNote from "./AiNote";' in chat and chat.count("<AiNote ") == 2
    i_send = chat.index("{sendBtn(32)}")                       # 对话中：输入卡最后一个按钮
    i_note1 = chat.index("<AiNote ", i_send)
    assert i_note1 < chat.index(") : (", i_send)               # 还在对话中这一支里、紧跟输入卡
    i_try = chat.index('{t("试试这些")}')
    i_note2 = chat.index("<AiNote ", i_note1 + 1)
    assert chat.index("{sendBtn(34)}") < i_note2 < i_try        # 欢迎页：输入卡之后、「试试这些」之前
    hub = _read(SRC / "ChatHub.tsx")
    assert 'import AiNote from "./AiNote";' in hub and hub.count("<AiNote ") == 1
    assert hub.index("➤</button>") < hub.index("<AiNote ") < hub.index("场景引导")
    argus = _read(SRC / "ArgusPage.tsx")
    assert 'import AiNote from "./AiNote";' in argus and argus.count("<AiNote ") == 1
    i_ask = argus.index('placeholder={t("问 Argus 一个安全或隐私问题")}')
    assert i_ask < argus.index("<AiNote ") < argus.index('title={t("数据去向")}')


def test_two_shells_not_changed_on_one_side() -> None:
    """经典面板（ModuleDetail）没有对话输入框（旧版对话在 ChatHub），本批两壳都没动；以后要加必须两边一样。"""
    a, b = _read(SRC / "ModuleDetail.tsx"), _read(SRC / "LiquidModules.tsx")
    assert a.count("AiNote") == b.count("AiNote")
    assert a.count(NOTE_ZH) == b.count(NOTE_ZH)


# ─────────────────────────── ② 对外网页客服 ───────────────────────────

def test_kefu_page_note_three_languages() -> None:
    s = _read(KEFU)
    # 声明文字包进 #aitx，后面跟同页「了解更多」（访客说明·不外链）
    assert f'<div class="note ai" id="ainote"><span id="aitx">{KEFU_ZH}</span> <a href="#" id="aimore"' in s
    i_bar, i_ai = s.index('<div class="inputbar">'), s.index('id="ainote"')
    assert i_bar < i_ai < s.index("</footer>")                  # 紧贴输入框下面
    for v in (KEFU_ZH, KEFU_EN, KEFU_MS):
        assert f"ai:'{v}'" in s, v
    # 原有那行提示的翻译不能把声明行盖掉（querySelector('.note') 会先选中声明行）
    assert "document.querySelector('.note:not(.ai)')" in s and "document.querySelector('.note')" not in s
    assert "getElementById('ainote')" in s


def test_kefu_page_script_has_no_lookbehind() -> None:
    """对外客服页给任何访客的浏览器用：脚本里不许用后行断言（老 Safari 不认＝整页脚本语法错、聊天框整个不能用）。"""
    script = re.search(r"<script>(.*)</script>", _read(KEFU), re.S).group(1)
    assert "(?<" not in script


def test_kefu_prompt_untouched() -> None:
    """规矩：Ann 人设一条不动——声明只在页面上，不进提示词。"""
    for f in (REPO / "poc_pharma" / "agents" / "concierge" / "prompts").glob("*.txt"):
        t = _read(f)
        assert KEFU_ZH not in t and NOTE_ZH not in t, f.name


# ─────────────────────────── 文案不含模型名 / 厂商名 ───────────────────────────

# ─────────────────────────── ③ 客户手册 ───────────────────────────
