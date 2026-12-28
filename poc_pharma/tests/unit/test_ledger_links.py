"""台账跳转链接登记测试：URL 拼接、markdown 蓝链、脚注格式。

A：飞书 table_id 已外置到 env（真值只在 .env）——断言改对 workspace 口径（conftest 注入假值 tid_<slug>），不再写死真实
table_id，同时验证「台账名→正确 slug」的映射没错。
ledger_links 去掉 import 时固化的 BASE/_TABLES 常量（曾恒空致蓝链全失效），改函数现读（env→Redis 回退）。断言改用
workspace 函数现算的口径。
"""
from __future__ import annotations

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.ledger_links import ledger_footer, ledger_link, ledger_url


def test_有table_id的台账_精确到表() -> None:
    assert ledger_url("报价表") == f"{_ws.ledger_base_url()}?table={_ws.table_id('quotation')}"
    assert ledger_url("客户分析台账").endswith(f"?table={_ws.table_id('analytics')}")


def test_未知台账_回落base级() -> None:
    assert ledger_url("不存在的台账") == _ws.ledger_base_url()  # 没登记 → base 级，不崩


def test_markdown蓝链格式() -> None:
    link = ledger_link("合同台账")
    assert link.startswith("[合同台账](") and link.endswith(")")
    assert _ws.table_id("contract") in link and _ws.table_id("contract")  # 非空·映射对


def test_脚注含可点链接与图标() -> None:
    f = ledger_footer("库存建议台账")
    assert "📊" in f and "[库存建议台账](" in f


def test_价格红线_登记表无任何价格字段() -> None:
    # 链接只跳转，登记里不含价格/处方药信息（价格红线正交）
    from poc_pharma.feishu import ledger_links
    blob = repr(ledger_links._NAME_SLUG).lower()
    for banned in ("price", "rx", "价格", "处方"):
        assert banned not in blob
