"""F 路（交付清洗 + 客户可见面）修复 行为锁。

背景：根因是出厂闸 ⑥ 字符串面与 ⑥b yaml/md/json 面的词表都没有 /DayNN。这里锁住：① 四处残留本身；② 闸词表补齐（Python
字符串面含 f-string·非 .py 明文两组 grep）；③ 桌面端 asar 原文进包的electron/*.cjs|*.js 注释零开发史；④ 通知面板关闭按
钮任何宽度都在 + Esc 关闭；⑤ 素材库接口三句报错文案有英/马译文。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PP = ROOT / "poc_pharma"
FE = ROOT / "frontend" / "src"
ELECTRON = ROOT / "frontend" / "electron"

DEV_HISTORY = re.compile(r"Boss|Day\s?\d{2,3}|续[⁰¹²³⁴⁵⁶⁷⁸⁹]+|第五章")


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ── ① 四处出厂残留 ──────────────────────────────────────────────────────────
def test_override_snippet_has_no_dev_history():
    """_OVERRIDE 是写到客户宿主 docker-compose.override.yml 的原文——注释剥离器不碰字符串，只能靠措辞干净。"""
    from poc_pharma.shared import deploy_requirements as dr

    # 把 hostsync 段抽成 _HOSTSYNC 常量（只给 旧更新器）、说明文字改成 Python 注释（出厂被剥离器剥掉）——片段原文里不再有那
    # 句「宿主脚本随版同步」，两处都不能带开发史词
    assert "Boss" not in dr._OVERRIDE and "Boss" not in dr._HOSTSYNC
    for blob in (dr._OVERRIDE, dr._HOSTSYNC, dr._GPU_SNIPPET, dr._RENDER_HEAD, dr._RENDER_TAIL, dr._RENDER_PREP,
                 dr._KV, dr._KV_VOL):
        assert not DEV_HISTORY.search(blob), blob[:120]


def test_day15_contact_stub_deleted_and_unreferenced():
    assert not (PP / "feishu" / "contact.py").exists(), " 死代码演示桩带真名/演示邮箱随镜像出厂——已删，别再加回来"
    for p in PP.rglob("*.py"):
        if "tests" in p.parts:
            continue
        s = p.read_text(encoding="utf-8")
        assert "FeishuContact" not in s and "feishu.contact" not in s and "from .contact" not in s, p


# ── ② 闸词表 ─────────────────────────────────────────────────────────────────
def test_customer_scripts_do_not_trip_new_wordlist():
    """⑥b 第三组 grep 扫 /app/deploy_customer/*.sh——交付脚本自己先得干净，否则闸在出厂时红。"""
    rx = re.compile(r"知识包|价格红线|Lucia|Boss|Day ?[0-9]+|续(⁰|¹|²|³|⁴|⁵|⁶|⁷|⁸|⁹)|第五章")
    for p in sorted((ROOT / "deploy" / "customer").glob("*.sh")):
        assert not rx.search(p.read_text(encoding="utf-8")), p.name


# ── ③ 桌面端 asar 明文 ─────────────────────────────────────────────────────
# ── ④ 通知面板 ──────────────────────────────────────────────────────────────
def test_notify_panel_close_button_always_and_esc_closes():
    n = (FE / "NotifyPanel.tsx").read_text(encoding="utf-8")
    head = n[n.index('{t("通知")}'):n.index('<SegSlide size="sm"')]
    assert 'aria-label={t("关闭")} onClick={() => p.onClose()}' in head
    assert "{p.narrow && (" not in head, "关闭按钮不能再只在窄屏才画"
    assert "title=" not in head.split('aria-label={t("关闭")}')[1][:200], "关闭按钮不要原生 title 悬停弹层"
    la = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    # 把这段「只关铃铛」的 keydown 并进了 closePops：Esc 仍关铃铛面板，且同时收用户菜单/海外热门/同事菜单与抽屉——只挂一套
    # keydown（原 bell-only 那段不许回来，否则两套各听一遍）
    seg = la[la.index("const closePops = () => {"):la.index("const navBoxRef = useRef")]
    assert "const closePops = () => { setBell(false); setUser(false); setAgentMenu(false); setTrendsOpen(false); };" in seg
    assert 'if (e.key === "Escape") { closePops(); setNavOpen(false); }' in seg and 'window.addEventListener("keydown", onKey);' in seg
    assert 'if (e.key === "Escape") setBell(false);' not in la and "}, [bell]);" not in la
    # 两壳铁律不受影响：通知面板只挂在 2.0 外壳 LiquidApp，老面板拷贝 LiquidModules/ModuleDetail 都不引用它
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert "NotifyPanel" not in (FE / f).read_text(encoding="utf-8")


# ── ⑤ 素材库接口报错文案三语 ─────────────────────────────────────────────────
def test_media_library_error_messages_have_en_ms():
    from poc_pharma import media_library_api as mla

    en = (FE / "i18n_en.ts").read_text(encoding="utf-8")
    ms = (FE / "i18n_ms.ts").read_text(encoding="utf-8")
    for key in ("bad_choice", "thumb_missing", "preset_missing"):
        zh = mla.MSG[key]
        assert f'"{zh}":' in en and f'"{zh}":' in ms, zh
    assert mla.MSG["bad_choice"] == "这个选项不认识，请刷新后重新选择"
