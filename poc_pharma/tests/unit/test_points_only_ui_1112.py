"""计费只按积分·客户前端（「改成按照积分吧」开工）。

客户能看到的界面只许积分口径。这里锁住前端这一半：
① 两壳铁律：LiquidModules 是 ModuleDetail 的整体拷贝换色，本批对「我的积分」等段的改动两壳逐字一致
  （配色走各壳常量 GOLD/SOFT，字号偏移走各壳 FZ，像素格只在 2.0 浅色外壳出现——同一段代码两种外观）；
③ 客户界面 t() 用到的键，英文 / 马来语译文里也扫不到这些（service fee / evolution pack / buyout …）；
④也不再发 renew（续费）/ pack:<名>（申请）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
UI_FILES = ("ModuleDetail.tsx", "LiquidModules.tsx", "LiquidApp.tsx", "WalletCard.tsx", "ModuleDeck.tsx",
            "IntroPreview.tsx", "SuspendGate.tsx", "LiquidChat.tsx", "SettingsPanel.tsx", "UploadVault.tsx")


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _seg(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i:text.index(end, i)]


def _strip_comments(src: str) -> str:
    """去掉 // 与 /* */ 注释（字符串里的不算）——注释不进 bundle，客户看不到；说明历史的注释可以提旧口径。"""
    out: list[str] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'`":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            out.append(src[i:j + 1])
            i = j + 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _kv(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', _read(name)):
        try:
            out[json.loads(m.group(1))] = json.loads(m.group(2))
        except ValueError:
            pass
    return out


# ── ① 两壳铁律 ──────────────────────────────────────────────────────────────
def test_两壳_经验沉淀说明与确认回执逐字一致() -> None:
    a, b = _read("ModuleDetail.tsx"), _read("LiquidModules.tsx")
    for k in ('{t("提炼经验和平时用 AI 同事一样，按实际用量扣积分，没有额外收费。")}',
              'toast(ev?.queued ? t("已沉淀 · 稍后自动同步给 AI 同事（越聊越懂）") : t("已沉淀 · AI 将吸收这些经验（越聊越懂）"))'):
        assert a.count(k) == 1 and b.count(k) == 1, k
    s0, s1 = '<Sect note={t("喂成交/流失', "{/* 多模态录入"
    assert _seg(a, s0, s1) == _seg(b, s0, s1)
    # 两壳都不再为它单独拉一次订阅接口
    for s in (a, b):
        assert "evoOn" not in s and "subData" not in s


def test_两壳_各自有配色与字号常量_同一段代码两种外观() -> None:
    a, b = _read("ModuleDetail.tsx"), _read("LiquidModules.tsx")
    assert 'const SOFT = "#e8b878", FZ = 0;' in a           # 老版暖金·字号基准
    assert 'const SOFT = "#b9a3ef", FZ = 1;' in b           # 2.0 紫韵·正文大 1px
    sub = _seg(a, "function SubDetail() {", "// 客户：身份分级")
    assert "const [calmRef, calm] = useCalm<HTMLDivElement>();" in sub and "<div ref={calmRef}>" in sub
    assert "{calm && fuel && <div className={`qk-fuel" in sub and "<PxWaffle parts={parts} />" in sub


# ── ② 客户界面扫不到付费档位 / 美元 / tokens / 模型名 ─────────────────────────
# 白名单（逐条写原因）：
#   ".opus,"            —— 音频文件扩展名（上传框 accept 列表），不是模型名；
#   "ANTHROPIC_API_KEY" —— 密钥年龄提醒按环境变量名查中文显示名（界面只显示「模型密钥」）。
_ALLOW = (".opus,", "ANTHROPIC_API_KEY")
_ZH_BAD = re.compile(r"服务费|进化包|买断|首月免费|2999|美元")
_EN_BAD = re.compile(r"\bUSD\b|US\$\s?\d|\btokens\b|claude|anthropic|\bopus\b|sonnet", re.I)


def test_客户界面去掉注释后扫不到付费档位与技术口径() -> None:
    hits: list[str] = []
    for name in UI_FILES:
        s = _strip_comments(_read(name))
        for w in _ALLOW:
            s = s.replace(w, "")
        for rx in (_ZH_BAD, _EN_BAD):
            for m in rx.finditer(s):
                hits.append(f"{name}:{s.count(chr(10), 0, m.start()) + 1}: {m.group(0)}")
    assert not hits, "客户界面仍有旧口径：\n" + "\n".join(hits[:30])


# ── ③ 英文 / 马来语译文同样不许出现 ────────────────────────────────────────
_TR_BAD = re.compile(
    r"service fee|evolution pack|buy-?out|first month free|free first month|yuran perkhidmatan|pek evolusi|"
    r"beli putus|bulan pertama percuma|\bUSD\b|US\$|\btokens\b|token usage|input token|output token|"
    r"claude|anthropic|\bopus\b|sonnet|2999", re.I)
_CALL = re.compile(r'(?<![\w.])(?:t|tf|tr)\("((?:[^"\\]|\\.)*)"')


def test_客户界面用到的键_英马译文扫不到旧口径() -> None:
    used: set[str] = set()
    for name in UI_FILES:
        for m in _CALL.finditer(_read(name)):
            used.add(json.loads(f'"{m.group(1)}"'))
    en, ms = _kv("i18n_en.ts"), _kv("i18n_ms.ts")
    bad = [f"{lang}: {k} => {d[k]}" for lang, d in (("en", en), ("ms", ms))
           for k in sorted(used) if k in d and _TR_BAD.search(d[k])]
    assert not bad, "\n".join(bad[:30])


def test_词典里旧口径的死键已删_新句子三语齐() -> None:
    en, ms = _kv("i18n_en.ts"), _kv("i18n_ms.ts")
    for d in (en, ms):
        dead = [k for k in d if re.search(r"服务费|进化包|买断|首月免费|2999", k)]
        assert not dead, dead
    # 后端会直出到界面的新句子 + 走 tf()/间接 t() 的新串（test_i18n_coverage_1013 只认字面 t("…")，这里补上）
    for k in ("这是旧版按时长的激活码，现在只按积分计费，此码未消耗，请联系服务商换成积分码",
              "该更新尚未上架，暂不可更新", "能力咨询已提交，服务提供商会尽快与您对接。",
              "本企业 AI 额度（积分）已用尽，请到「我的积分」充值或输入激活码后继续使用。",
              "兑换成功，到账 {n} 积分", "{n} 天", "近 30 天用掉", "下月预估", "按近 30 天日均估算",
              "积分已用完 · 宽限期内照常使用，充值后自动抵扣", "积分已用完 · 充值或兑换激活码后恢复",
              "积分余额 / 用量 / 充值", "积分余额、用量与充值（只按积分消耗）", "AI 积分", "按用量扣"):
        assert k in en and k in ms, k


# ── ④ 「我的积分」两处实现只剩积分口径 ─────────────────────────────────────
_OLD_FIELDS = ("service_fee_cny", "evolution_pack", "research_pack", "pay_state", "paid_until", "packs",
               "entitlement", "tier_months", "trial_days_left", "free_first_month", "price_cny")


def _liquid_sub_page() -> str:
    app = _read("LiquidApp.tsx")
    return _seg(app, 'case "我的积分": {', 'case "系统上线": {')


def test_我的积分_不再读服务费进化包付费到期字段() -> None:
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        sub = _seg(_read(f), "// 我的积分＝积分账户", "// 客户：身份分级")
        for k in _OLD_FIELDS:
            assert k not in sub, (f, k)
        assert "PAY_LABEL" not in _read(f)
    page = _liquid_sub_page()
    for k in _OLD_FIELDS + ("payTxt", "packOn", "qk-evo-sec", "feeTxt"):
        assert k not in page, k


def test_我的积分_积分视图要素齐() -> None:
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        sub = _seg(_read(f), "function SubDetail() {", "// 客户：身份分级")
        assert "useApiData<any>(api.costOverview as any, DEMO_COST)" in sub        # 与成本与用量同一份数据
        assert "creditFuel(balN, Number(us.total_points) || 0, Number(us.days_counted) || 0)" in sub
        assert 'api.renewRequest(12, "recharge")' in sub and "api.redeemCdk(code)" in sub
        assert "r?.points_granted" in sub and "tier_months" not in sub              # 积分码只到账积分
        assert '{t("钱花在哪")}' in sub and '{t("积分明细")}' in sub and '{t("可用进化更新")}' in sub
        assert "¥" not in sub and "解锁" not in sub and "确认支付" not in sub        # 进化更新不再标价
    page = _liquid_sub_page()
    assert 'api.renewRequest(12, "recharge")' in page and "api.redeemCdk(code)" in page
    assert '["积分余额", pointsTxt' in page and '["近 30 天用掉", usedTxt' in page and '["下月预估", projTxt' in page
    assert "const spendSec = (" in page and "{spendSec}" in page
    assert "服务延至" not in _strip_comments(page) and "mN" not in page          # 兑换回执不再报「服务延至 +N 个月」


def test_不再发续费与进化包申请() -> None:
    for name in UI_FILES:
        s = _read(name)
        assert 'renewRequest(12, "renew")' not in s, name
        assert "pack:" not in _strip_comments(s), name


def test_侧栏积分卡与断供层不再提月费和续费() -> None:
    wc, app, sg = _read("WalletCard.tsx"), _read("LiquidApp.tsx"), _read("SuspendGate.tsx")
    assert "feeTxt" not in wc and "feeTxt" not in app
    # 标题加了 whiteSpace: "nowrap"（马来语不拆行）——这里只锁卡头仍是「AI 积分 · 按用量扣」
    assert '<span style={{ fontWeight: 600, whiteSpace: "nowrap" }}>{t("AI 积分")}</span>' in wc and '{t("按用量扣")}' in wc
    assert '{t("已处理 · 重试")}' in sg and "续费" not in _strip_comments(sg)
    assert '"我的积分": ["积分余额、用量与充值（只按积分消耗）"]' in app
    deck = _read("ModuleDeck.tsx")
    assert '<Hint text="积分余额 / 用量 / 充值" />' in deck
