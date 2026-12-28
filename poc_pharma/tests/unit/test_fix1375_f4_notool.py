# ruff: noqa: N802  （中文测试名里有 Iris / Esther / Aria 等大小写混排·与同类测试文件同口径）
"""（AI 同事行为）。全部替身。

Iris / Esther「没查工具就报价 → 换固定话术」的误伤：Esther 去掉经营数字那一项；举例里的数字、讲发票 / 税的句子里的金额、
用户自己说的受管制品类名（回答里没有价格与数字）不换；真凭印象报价照换；Aria / Atlas 口径不变；固定话术有英 / 马。
"""
from __future__ import annotations

import pathlib
import re

import pytest

from poc_pharma.shared import forced_tool_guard as ftg
from poc_pharma.tests.unit.test_d6_notool_guard import (
    _env as _env,  # noqa: PLC0414 - 复用 D6 专测的环境夹具（autouse）
)
from poc_pharma.tests.unit.test_d6_notool_guard import _esther, _iris, _Plain, _text

ROOT = pathlib.Path(__file__).resolve().parents[3]


# ═════════════════════ ai-5 正常回答不被换 ═════════════════════
@pytest.mark.parametrize("q,answer", [
    ("Lucia 有哪些 AI 同事？", "Lucia 现在有 7 位 AI 同事：Nova、Aria、Iris、Atlas、Ann、Esther、Argus。"),
    ("把刚才那份汇总精简成三句话", "精简版：本月营收 120 万，环比涨 15%；新签 3 单；回款进度正常。"),
    ("翻译成英文", "This month revenue is 1.2 million, up 15% month over month."),
    ("我今天还有什么没办完", "你今天还有 3 件事没办完：见上一条清单。"),
    ("深度研究大概要多少积分", "按资料长短算，约 1 万字 4~6 积分。"),
    ("帮我写一段话提醒团队：受管制品类不许对外报价", "各位同事：受管制品类一律不对外报价，有客户问到请转合规同事。"),
    ("谢谢", "不客气，有事随时叫我。"),
])
async def test_Esther_没调工具的正常回答_原样给(q: str, answer: str) -> None:
    assert await _esther(_Plain([_text(answer)]), q) == answer


@pytest.mark.parametrize("q,answer", [
    ("改价要怎么说", "你可以这样说：「把 XX 的正常价改成 ¥100，下周一生效」。老板直接生效，其他人会先提交审批。"),
    ("改价要怎么说", "比如“把 A 产品的活动价改成 88 元，到月底”。"),
    ("客户问发票怎么开", "可以开增值税专用发票，税率 13%，满 1000 元起开。"),
    ("把 A 产品正常价改成 50", "你是要把 A 产品的正常价改成 ¥50 吗？确认的话我去提交。"),
    ("受管制品类的客户资料怎么登记", "受管制品类的客户要先核验资质，再登记到客户画像里。"),
])
async def test_Iris_举例说明改价_答发票与税_照用户的话复述_原样给(q: str, answer: str) -> None:
    assert (await _iris(_Plain([_text(answer)]), q)).startswith(answer)


@pytest.mark.parametrize("who,q,answer", [
    ("iris", "刚才查的协议价再发我一次", "王总的协议价是 ¥88。"),                       # 凭印象报价：照换
    ("iris", "这款多少钱", "这款 88 元。"),
    ("iris", "客户问发票怎么开", "发票上的单价是 35 元，按这个开。"),                    # 讲发票的句子里有价格词：照判
    ("iris", "客户问发票怎么开", "可以开专票。另外这款现在 ¥88。"),                      # 另一句里的价不沾发票的光
    ("iris", "改价要怎么说", "你可以这样说：「把价改了」。顺便说下，这款现在 ¥88。"),      # 引号外的价照判
    ("esther", "上次给李总报的多少", "我记得那单报的是 3200 元一箱"),
    ("esther", "这类客户怎么跟", "受管制品类的客户一般复购很高"),                        # 品类名不是用户这一轮说的：照换
    ("esther", "受管制品类最近卖得怎么样", "受管制品类这个月卖了 300 多箱"),              # 用户说了品类名，但回答里带数字：照换
    ("esther", "受管制品类什么价", "受管制品类大概十二块一盒"),                          # 中文数字的价也算
])
async def test_真凭印象报价或报受管制品_照换(who: str, q: str, answer: str) -> None:
    reply = await (_iris if who == "iris" else _esther)(_Plain([_text(answer)]), q)
    assert reply.startswith(ftg.NO_DATA_REPLY)


async def test_Aria与Atlas的口径不变_不传given时举例与发票句照判() -> None:
    for a in ("你可以这样说：「把 XX 的正常价改成 ¥100，下周一生效」。", "可以开增值税专用发票，税率 13%，满 1000 元起开。"):
        assert await ftg.needs_data_reply(a) == "price"
        assert await ftg.needs_data_reply(a, numbers=True) == "price"
    assert await ftg.needs_data_reply("各位同事：受管制品类一律不对外报价") == "rx"
    assert await ftg.needs_data_reply("有 7 位 AI 同事", numbers=True) == "number"      # Atlas 的经营数字判定还在
    for rel in ("agents/sales/agent.py", "agents/cockpit/agent.py"):
        src = (ROOT / "poc_pharma" / rel).read_text(encoding="utf-8")
        # 这两位的判定没动（不传 given）；起固定话术按本轮用户原话的语种给（no_data_reply()·没登记 = NO_DATA_REPLY 原句）
        assert "forced_tool_guard.no_data_reply()" in src and "given=" not in src
    sec = (ROOT / "poc_pharma/agents/secretary/agent.py").read_text(encoding="utf-8")
    i = sec.index("forced_tool_guard.needs_data_reply(")
    assert "numbers" not in sec[i:i + 160]                                             # Esther 不再判经营数字


async def test_固定话术有英文和马来语_按用户这句话的语种给_中文那句逐字不变() -> None:
    en, ms = ftg.no_data_reply("What is the price for Mr Lee?"), ftg.no_data_reply("Berapa harga untuk Encik Lee?")
    assert en.startswith("I can't confirm this right now") and ms.startswith("Saya belum dapat mengesahkan")
    for t in (en, ms, ftg.NO_DATA_REPLY):
        assert not re.search(r"\d|¥|￥|\$|€|RM\b", t)                                   # 物理上带不出任何价格
    for zh in ("张总那边的协议价是多少", "price 多少钱", "", "50", None):
        assert ftg.no_data_reply(zh) == ftg.NO_DATA_REPLY
    reply = await _iris(_Plain([_text("The agreement price is $88.")]), "What is the agreement price for Mr Lee?")
    assert reply.startswith(en) and "88" not in reply
    reply = await _esther(_Plain([_text("Harga itu RM 88.")]), "Berapa harga untuk Encik Lee?")
    assert reply.startswith(ms) and "88" not in reply
