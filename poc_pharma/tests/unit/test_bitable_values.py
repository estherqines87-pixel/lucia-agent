"""bitable_values（台账字段类型化的共享转换层）：解析成功/失败留空两条腿都要稳。"""

from __future__ import annotations

from datetime import datetime

from poc_pharma.feishu.bitable_values import TZ, ms_timestamp, now_ms, num, pct01, url_value


def test_日期解析_常见台账格式全覆盖() -> None:
    # 旧台账实际存在的两种格式
    assert ms_timestamp("2026-05-28 04:14") == int(
        datetime(2026, 5, 28, 4, 14, tzinfo=TZ).timestamp() * 1000
    )
    assert ms_timestamp("2026-12-31") == int(
        datetime(2026, 12, 31, tzinfo=TZ).timestamp() * 1000
    )
    # datetime/date 对象直接转
    dt = datetime(2026, 6, 1, 8, 30, tzinfo=TZ)
    assert ms_timestamp(dt) == int(dt.timestamp() * 1000)
    assert ms_timestamp(dt.date()) == int(datetime(2026, 6, 1, tzinfo=TZ).timestamp() * 1000)


def test_日期解析失败_返回None留空() -> None:
    assert ms_timestamp("无") is None
    assert ms_timestamp("") is None
    assert ms_timestamp(None) is None


def test_数字解析_剥货币符与单位后缀() -> None:
    assert num("999.0") == 999.0
    assert num("¥150.50") == 150.5
    assert num("28,790.40") == 28790.4
    assert num("3款") == 3.0
    assert num(7) == 7.0
    # 价格红线脱敏占位（处方药协议价）必须解析为 None=留空，绝不出数字
    assert num("—（处方药·依规不展示）") is None
    assert num("") is None


def test_百分比转进度_0到1() -> None:
    assert pct01("25.0%") == 0.25
    assert pct01("100%") == 1.0
    assert pct01("60") == 0.6  # 大于 1 视为百分数
    assert pct01(0.6) == 0.6  # 已经是 0~1 直接用
    assert pct01("完成3家") is None  # 自由文本进度→None，调用方放进最新动态
    assert pct01("150%") == 1.0  # 封顶
    assert pct01(-5) is None


def test_超链接_只收http() -> None:
    assert url_value("https://ecnmmh3hme6o.feishu.cn/docx/XDu1") == {
        "text": "https://ecnmmh3hme6o.feishu.cn/docx/XDu1",
        "link": "https://ecnmmh3hme6o.feishu.cn/docx/XDu1",
    }
    assert url_value("经营建议-overall-20260529") is None
    assert url_value("") is None


def test_now_ms_是毫秒级整数() -> None:
    v = now_ms()
    assert isinstance(v, int)
    assert v > 1_700_000_000_000  # 2023 年之后的毫秒戳
