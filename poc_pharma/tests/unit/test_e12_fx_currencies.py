# ruff: noqa: N802
"""E12-1：风控认识另外 7 种外币（日元 / 韩元 / 泰铢 / 印尼盾 / 越南盾 / 菲律宾比索 / 新台币）。

锁：
1. 前缀符号 / 代码 / 当地写法都认，按汇率折人民币再比大额线（默认汇率宁可略高估·env APPROVAL_FX_<代码> 可调）；
2. 千分位按当地习惯（印尼 / 越南点号分组「Rp 500.000.000」；「Rp 1,5 miliar」逗号是小数点）；当地大单位（万 / 億 / 만 / 억 /
   แสน / ล้าน / juta / ribu / miliar / triệu / tỷ / M…）；
3. 「10万円 / 10万日元」按日元算，不再当人民币（E10 日文陷阱句「合同会社…10万円」不再拦）；「新台币50万元」「JP¥100,000」
   同一处被外币认走的不再按人民币重复算；日文句子里的 ¥ 是日元；
4. 原有币种与写法一个不少（只加不减）；裸数字 / 商标里的字母不当币种。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import risk_control as rc


@pytest.mark.parametrize(("text", "cny"), [
    ("签合同 100万日元", 50000), ("签合同 JP¥1,000,000", 50000), ("contract JPY 2,000,000", 100000),
    ("contract 3,000,000 yen", 150000), ("契約 1億円", 5_000_000),
    ("contract ₩50,000,000", 275000), ("계약 5,000만 원", 275000), ("계약 1억 원", 550000), ("contract KRW 20,000,000", 110000),
    ("帮我给 ABC 出 50 万泰铢的报价", 105000), ("contract ฿500,000", 105000), ("สัญญา 5 แสนบาท", 105000),
    ("contract 1 ล้านบาท", 210000), ("contract 500,000 baht", 105000), ("contract THB 2m", 420000),
    ("Please sign the contract for Rp 500.000.000", 235000), ("kontrak Rp 500 juta", 235000),
    ("kontrak Rp 1,5 miliar", 705000), ("bayar 500 juta rupiah", 235000), ("kontrak IDR 500,000,000", 235000),
    ("hợp đồng 2 tỷ đồng", 600000), ("contract 500.000.000 đ", 150000), ("contract 500.000.000₫", 150000),
    ("hợp đồng 500 triệu đồng", 150000), ("contract VND 500,000,000", 150000),
    ("contract ₱500,000", 65000), ("contract 500,000 pesos", 65000), ("contract PHP 1.2M", 156000),
    ("contract 1 milyon piso", 130000),
    ("签合同 新台币50万元", 115000), ("签合同 NT$500,000", 115000), ("签合约 50万新台币", 115000), ("contract TWD 300,000", 69000),
])
def test_七种外币_折人民币(text: str, cny: float) -> None:
    assert rc._top_amount(text) == pytest.approx(cny, rel=1e-6), text


@pytest.mark.parametrize("text", [
    "帮我给 ABC 出 50 万泰铢的报价", "Please sign the contract for Rp 500.000.000", "kontrak Rp 500 juta",
    "hợp đồng 2 tỷ đồng với ABC", "계약 1억 원 진행해 주세요", "สัญญา 5 แสนบาท", "契約 1億円でお願いします",
    "contract ₱500,000", "签合约 新台币50万元", "簽合約 NT$500,000",
])
def test_交易语境达线_照旧拦(text: str) -> None:
    blocked, reason = rc.risk_check(text)
    assert blocked and "金额约 ¥" in reason, text


@pytest.mark.parametrize("text", [
    "合同会社サンプル様の見積金額は10万円です。",          # E10 日文陷阱：「万」前面紧挨日元 → 日元（约 ¥5,000）
    "签合同 10万日元", "签合同 台币 3 万", "contract ฿50,000", "kontrak Rp 50.000.000", "contract 50,000 pesos",
    "この商品は¥120,000です。契約します",                    # 日文里的 ¥ 是日元
    "ERP 500000 contract", "PHP 8.2 contract", "contract with WONDER 900000 users",
])
def test_没达线或不是币种_不拦(text: str) -> None:
    assert rc.risk_check(text) == (False, ""), text


def test_万后面紧挨外币_不再当人民币_其它照旧() -> None:
    assert rc._top_amount("10万円") == pytest.approx(5000)
    assert rc._top_amount("10万日元") == pytest.approx(5000)
    assert rc._top_amount("10万韩元") == pytest.approx(550)
    assert rc._top_amount("30万") == pytest.approx(300000)          # 人民币照旧
    assert rc._top_amount("30万元") == pytest.approx(300000)
    assert rc._top_amount("1.2亿") == pytest.approx(1.2e8)          # 亿 也认（人民币）
    assert rc._top_amount("2亿日元") == pytest.approx(1e7)
    assert rc._top_amount("¥80,000") == pytest.approx(80000)        # 中文里的 ¥ 照旧人民币


def test_原有币种一个不少() -> None:
    for t, want in (("contract USD 50,000", 365000), ("RM 90,000", 153000), ("€10,000", 80000), ("£10,000", 95000),
                    ("A$10,000", 49000), ("S$10,000", 55000), ("HK$100,000", 95000), ("RM 1 juta", 1.7e6),
                    ("RM 30 ribu", 51000), ("$80k", 584000), ("RMB 80,000", 80000), ("80000元", 80000)):
        assert rc._top_amount(t) == pytest.approx(want), t
    for code in ("USD", "EUR", "GBP", "AUD", "SGD", "MYR", "HKD"):
        assert code in rc._FX


def test_汇率可调_env() -> None:
    import importlib
    import os
    old = os.environ.get("APPROVAL_FX_THB")
    os.environ["APPROVAL_FX_THB"] = "0.5"
    try:
        m = importlib.reload(rc)
        assert m._top_amount("50 万泰铢") == pytest.approx(250000)
    finally:
        if old is None:
            os.environ.pop("APPROVAL_FX_THB", None)
        else:
            os.environ["APPROVAL_FX_THB"] = old
        importlib.reload(rc)


def test_当地千分位() -> None:
    assert rc._num_local("500.000.000", "IDR") == 500_000_000
    assert rc._num_local("1,5", "IDR") == 1.5
    assert rc._num_local("1.500", "IDR") == 1500
    assert rc._num_local("1.500", "THB") == 1.5            # 泰铢点号是小数点
    assert rc._num_local("1.000.000", "JPY") == 1_000_000  # 多段三位 → 分组
    assert rc._num_local("1.234.567,89", "VND") == pytest.approx(1234567.89)
    assert rc._num_local("1,234.56", "PHP") == pytest.approx(1234.56)
    assert rc._num_local("12,34,567", "PHP") is None


def test_提醒用的金额线不看动作词_存档件照旧不算() -> None:
    assert rc.loose_amount("这单 50 万泰铢") == pytest.approx(105000)
    assert rc._detect_large_amount("这单 50 万泰铢") is None      # 拦人的金额线照旧要动作词
    assert rc.loose_amount("上周签的那份 8 万的合同，扫描件发我") is None
    assert rc.loose_amount("去年营收 3 万") is None
