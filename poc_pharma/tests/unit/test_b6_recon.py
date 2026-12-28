"""支付和银行流水对账（导入银行流水 / 微信账单 / 支付宝账单 → 自动和订单对上·不直连银行）。

金额匹配的边界写足：分毫不差才算（Decimal 相等·差 0.01 不配）/ 单号对上但金额少了 = 部分付款、多了 = 金额不符（都留人看）/
同额两个订单 = 有多个候选（绝不自动挑）/ 一个订单只配一次（第二笔同额进未配）/ 日期窗口边界（3 天整算、超 1 秒不算）/
支出·退款·关闭失败的不配 / 付款方对得上客户名才自动配、对不上只给建议 / 单号先于金额（不被同额订单抢走）/
银行收入支出两列、借贷标志、微信「收/支」、支付宝·商户账单反引号与表头不在第一行 / 重复导入不重复记 / 人工改配不能一单两配 /
价格红线：配上的电商订单含受管制品类 → 订单金额不显示（名单读不到从严）/ 三保险 DDL / 文案三语。
"""
from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

import pytest

from poc_pharma.shared import recon

T0 = 1_763_000_000.0       # 固定时刻（测试不依赖当前时间）
DAY = 86400


def _t(key: str, amount: str, t: float = T0, cp: str = "", memo: str = "", ref: str = "", dead: bool = False) -> recon.Txn:
    return recon.Txn(key=key, time=t, amount=Decimal(amount), counterparty=cp, memo=memo, ref_no=ref, dead=dead)


def _o(ref: str, amount: str, t: float = T0, customer: str = "", no: str = "") -> dict[str, Any]:
    return {"ref": ref, "no": no or ref.rsplit(":", 1)[-1], "amount": Decimal(amount), "time": t, "customer": customer}


def _by(results: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {r["key"]: r for r in results}


def test_exact_cent_only() -> None:
    r = _by(recon.match([_t("a", "100.00", cp="华康连锁")], [_o("orders:SO-1", "100.01", customer="华康连锁")]))
    assert r["a"]["status"] == "unmatched"                                            # 差一分钱不配
    r = _by(recon.match([_t("a", "100.10", cp="华康连锁")], [_o("orders:SO-1", "100.1", customer="华康连锁")]))
    assert r["a"]["status"] == "matched" and r["a"]["order_ref"] == "orders:SO-1"     # 100.1 与 100.10 是同一个数


def test_ref_partial_and_mismatch() -> None:
    orders = [_o("orders:SO2026001", "500.00"), _o("orders:SO2026002", "300.00"), _o("orders:SO2026003", "80.00")]
    res = _by(recon.match([_t("p", "200.00", memo="货款 SO2026001"), _t("m", "350.00", ref="SO2026002"),
                           _t("x", "80.00", memo="SO2026003 尾款")], orders))
    assert res["p"]["status"] == "partial" and res["p"]["rule"] == "ref"              # 少付：部分付款
    assert res["m"]["status"] == "mismatch"                                           # 多付：金额不符
    assert res["x"]["status"] == "matched" and res["x"]["rule"] == "ref"


def test_ambiguous_never_auto() -> None:
    orders = [_o("orders:A1", "99.00", customer="张三"), _o("orders:A2", "99.00", customer="张三")]
    r = _by(recon.match([_t("a", "99.00", cp="张三")], orders))
    assert r["a"]["status"] == "ambiguous" and set(r["a"]["candidates"]) == {"orders:A1", "orders:A2"}
    assert r["a"]["order_ref"] == ""


def test_order_used_once() -> None:
    orders = [_o("orders:A1", "50.00", customer="李四")]
    r = _by(recon.match([_t("a", "50.00", cp="李四"), _t("b", "50.00", cp="李四")], orders))
    assert r["a"]["status"] == "matched" and r["b"]["status"] == "unmatched"


def test_date_window_boundary() -> None:
    orders = [_o("orders:A1", "10.00", t=T0, customer="王五")]
    assert recon.match([_t("a", "10.00", t=T0 + 3 * DAY, cp="王五")], orders)[0]["status"] == "matched"
    assert recon.match([_t("a", "10.00", t=T0 + 3 * DAY + 2, cp="王五")], orders)[0]["status"] == "unmatched"
    assert recon.match([_t("a", "10.00", t=T0 - 3 * DAY, cp="王五")], orders)[0]["status"] == "matched"
    assert recon.match([_t("a", "10.00", t=T0 + 5 * DAY, cp="王五")], orders, days=7)[0]["status"] == "matched"


def test_skip_expense_refund_dead_zero() -> None:
    orders = [_o("orders:A1", "10.00")]
    res = recon.match([_t("e", "-10.00"), _t("z", "0.00"), _t("d", "10.00", dead=True)], orders)
    assert [r["status"] for r in res] == ["skipped", "skipped", "skipped"]


def test_name_must_match_for_auto() -> None:
    orders = [_o("orders:A1", "66.00", customer="杭州华康医药连锁有限公司")]
    assert recon.match([_t("a", "66.00", cp="华康医药连锁")], orders)[0]["status"] == "matched"
    r = recon.match([_t("a", "66.00", cp="某某个人")], orders)[0]
    assert r["status"] == "suggested" and r["order_ref"] == "orders:A1"              # 对不上名字：只建议，要人确认
    assert not recon.names_match("", "华康") and not recon.names_match("华", "华康")


def test_ref_beats_amount() -> None:
    """单号对上的先配：同额的别的流水不能把它抢走。"""
    orders = [_o("orders:SO777777", "20.00", customer="甲")]
    res = _by(recon.match([_t("x", "20.00", cp="甲"), _t("y", "20.00", memo="SO777777")], orders))
    assert res["y"]["status"] == "matched" and res["y"]["rule"] == "ref"
    assert res["x"]["status"] == "unmatched"


BANK_CSV = ("中国XX银行账户明细\n账号：6222****1234\n\n交易日期,摘要,收入金额,支出金额,余额,对方户名,交易流水号\n"
            "2026-11-10 09:00:00,货款,\"1,000.00\",,5000.00,华康连锁,BK001\n"
            "2026-11-10 10:00:00,手续费,,2.50,4997.50,,BK002\n合计,,1000.00,2.50,,,\n")
WECHAT_CSV = ("微信支付账单明细\n\n交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号,备注\n"
              "2026-11-10 10:00:00,商户消费,张三,维C,收入,¥88.00,零钱,支付成功,`4200001`,`SO888888`,/\n"
              "2026-11-10 11:00:00,转账,李四,/,支出,¥20.00,零钱,支付成功,`4200002`,/,/\n"
              "2026-11-10 12:00:00,商户消费,王五,/,收入,¥30.00,零钱,已关闭,`4200003`,/,/\n")
ALIPAY_CSV = ("交易创建时间,交易对方,商品说明,收/支,金额,交易状态,交易订单号,商家订单号\n"
              "2026-11-11 09:00:00,赵六,订单 SO999999,收入,12.30,交易成功,AP001,\n")


def test_parse_bank_wechat_alipay() -> None:
    txns, info = recon.parse_txns("b.csv", BANK_CSV.encode("gb18030"))
    assert [(t.key, t.amount) for t in txns] == [("BK001", Decimal("1000.00")), ("BK002", Decimal("-2.50"))]
    assert info["header_row"] == 3 and info["txns"] == 2 and info["skipped"] == 1      # 「合计」行丢掉
    w, _ = recon.parse_txns("w.csv", ("﻿" + WECHAT_CSV).encode())
    assert [(t.key, t.amount, t.ref_no, t.dead) for t in w] == [("4200001", Decimal("88.00"), "SO888888", False),
                                                                ("4200002", Decimal("-20.00"), "/", False),
                                                                ("4200003", Decimal("30.00"), "/", True)]
    a, _ = recon.parse_txns("a.csv", ALIPAY_CSV.encode())
    assert a[0].amount == Decimal("12.30") and "SO999999" in a[0].memo
    res = recon.match(w + a, [_o("orders:SO888888", "88.00"), _o("orders:SO999999", "12.30")])
    assert [r["status"] for r in res] == ["matched", "skipped", "skipped", "matched"]


def test_parse_rejects_unknown_columns() -> None:
    from poc_pharma.shared import tabular
    with pytest.raises(tabular.TableError):
        recon.parse_txns("x.csv", b"name,age\nA,1\n")


def test_parse_same_content_same_key() -> None:
    csv_ = "交易时间,金额,交易对方\n2026-11-10 09:00:00,10.00,甲\n"
    a, _ = recon.parse_txns("x.csv", csv_.encode())
    b, _ = recon.parse_txns("x.csv", csv_.encode())
    assert a[0].key == b[0].key and len(a[0].key) == 40                                # 没有交易单号：按内容指纹去重


def test_rx_refs_hide_order_amount() -> None:
    """价格红线：配上的电商订单里有受管制品类商品 → 对账页的订单金额不显示；名单读不到 → 电商订单一律不显示。"""
    orders = [{"ref": "ecom:taobao:1", "items": [{"name": "安眠宁片"}]}, {"ref": "ecom:taobao:2", "items": '[{"name": "维C"}]'},
              {"ref": "orders:SO1", "items": []}]
    assert recon.rx_refs(orders, {"安眠宁片"}) == {"ecom:taobao:1"}
    assert recon.rx_refs(orders, None) == {"ecom:taobao:1", "ecom:taobao:2"}
    v = recon.view({"id": 1, "amount": Decimal("99"), "order_ref": "ecom:taobao:1", "status": "matched"}, {"ecom:taobao:1"})
    assert v["order_amount_hidden"] and "items" not in v


async def test_set_match_one_order_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    class Conn:
        def __init__(self) -> None:
            self.rows = {1: {"order_ref": "orders:A1", "status": "matched"}, 2: {"order_ref": "", "status": "unmatched"}}

        async def fetchval(self, sql: str, *a: Any) -> Any:
            return next((k for k, r in self.rows.items() if r["order_ref"] == a[1] and r["status"] == "matched" and k != a[2]), None)

        async def execute(self, sql: str, *a: Any) -> str:
            if a[1] in self.rows:
                self.rows[a[1]].update(status=a[2], order_ref=a[4])
                return "UPDATE 1"
            return "UPDATE 0"

        def transaction(self) -> Any:
            class Tx:
                async def __aenter__(self) -> None:
                    return None

                async def __aexit__(self, *x: Any) -> bool:
                    return False
            return Tx()
    conn = Conn()

    @asynccontextmanager
    async def gc() -> Any:
        yield conn
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", gc)
    monkeypatch.setattr(recon, "_DDL_DONE", True)
    assert not await recon.set_match(1, 2, "orders:A1", 9)                            # 已配给 1 号流水：不能一单两配
    assert await recon.set_match(1, 1, "", 9) and conn.rows[1]["status"] == "unmatched"
    assert await recon.set_match(1, 2, "orders:A1", 9) and conn.rows[2]["status"] == "matched"


def test_ddl_three_way_and_texts() -> None:
    from pathlib import Path

    from poc_pharma.channels import recon_api
    from poc_pharma.shared import ddl_guard
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _cjk, _keys
    root = Path(__file__).resolve().parents[2]

    def norm(sql: str) -> set[str]:
        return {" ".join(x.split()) for x in ddl_guard.split_statements(sql) if "recon_txns" in x}
    want = norm(recon.DDL)
    assert want and want <= norm((root / "db/migrations/0042_recon_txns.sql").read_text(encoding="utf-8"))
    assert want <= norm((root / "db/schema.sql").read_text(encoding="utf-8"))
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    miss = [m for m in recon_api.MSG.values() if _cjk(m) and (m not in en or m not in ms)]
    assert not miss, miss


def test_since_default_is_recent() -> None:
    assert time.time() - recon.since_default() == pytest.approx(180 * DAY, abs=5)
