"""常规问题直接答（「确认的日期都显示不出来吗」）。

根因：四份通用规矩里「强制基于检索铁律·最高优先级」写的是「你回答里的**任何事实**都必须来自工具查询」，
日期没经过工具查询 → Esther 在复合问句里答「今天的日期这一点我再确认后回复您」（单问日期却答得对）。
修法=收窄范围到本公司业务事实，写明日期时间/常识/一般问题直接答；禁止编造功效、禁止绝对化承诺、
不确定的业务问题说需人工确认——三条原样保留。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UNIVERSAL = ("pharma_base", "generic_base", "edu_base", "medaes_base")


def test_时间块明说直接答():
    from poc_pharma.shared.clock_context import context_text
    t = context_text()
    assert t.startswith("【当前时间】现在是 ")
    assert "被问到今天几号、星期几、现在几点就直接答" in t and "不要说「再确认」" in t


# ── 第二个元凶：回复发出前的「输出审查员」不知道今天几号，把同事答对的日期删掉换成「再确认」──
_ESTHER = ("你好！我是 Esther，您的私人秘书，带着 Nova、Aria、Iris、Atlas、Ann 帮您把活办妥。"
           "今天是 2026 年 11 月 4 日，周三。有什么要办的随时吩咐～")


async def test_审查稿删掉日期换成再确认_整稿作废用原文(monkeypatch):
    from poc_pharma.shared import output_reviewer as rv

    async def bad(q, r):   # 现网 实际发生的改写
        return r.replace("今天是 2026 年 11 月 4 日，周三。", "今天的日期这一点我再确认后回复您。")
    monkeypatch.setattr(rv, "_call", bad)
    assert await rv.review("介绍团队，再告诉我今天几号", _ESTHER, agent="concierge") == _ESTHER

    async def ok(q, r):   # 只删冗余、数字都在 → 正常收稿
        return r.replace("有什么要办的随时吩咐～", "")
    monkeypatch.setattr(rv, "_call", ok)
    out = await rv.review("介绍团队，再告诉我今天几号", _ESTHER, agent="concierge")
    assert out != _ESTHER and "11 月 4 日" in out

    async def honest(q, r):   # 原文确实漏答、审查员补「再确认」但没删任何数字 → 允许
        return r + "另外您问的库存这一点我再确认后回复您。"
    monkeypatch.setattr(rv, "_call", honest)
    assert "再确认后回复" in await rv.review("今天几号？库存多少？", _ESTHER, agent="concierge")


async def test_审查稿把回复砍成一句再确认_整稿作废(monkeypatch):
    from poc_pharma.shared import output_reviewer as rv
    orig = "感冒灵胶囊库里有三款，分别是示例药业D、示例药业A和示例药业H出的，规格不同；您要哪一款我再把批发价和会员价列给您。"

    async def gut(q, r):
        return "您好，关于感冒灵胶囊的价格，这一点我再确认后回复您。"
    monkeypatch.setattr(rv, "_call", gut)
    assert await rv.review("感冒灵胶囊多少钱？", orig, agent="concierge") == orig


def test_关键词风控不把非处方药当处方药():
    """Nova 转派写「感冒灵胶囊（非处方药）」→ 关键词「处方药」子串命中 → OTC 被说成受管制不能报价。"""
    from poc_pharma.shared.risk_control import risk_check
    for ok in ("查一下感冒灵胶囊（非处方药）的价格", "查询 OTC 非处方药 感冒灵胶囊 报价", "非处方类的感冒药有哪些", "帮我查一下感冒灵胶囊的价格"):
        assert risk_check(ok)[0] is False, ok
    for bad in ("二甲双胍片（处方药）多少钱", "处方药和非处方药都报个价", "给我处方药价格", "管制药品价格", "麻醉类报价", "开处方的那个药多少钱"):
        assert risk_check(bad)[0] is True, bad
