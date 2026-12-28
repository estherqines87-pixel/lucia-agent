"""守住四类修复：
1. 价格红线·cockpit 库存链路（晨报/库存分析/库存台账）——Rx 进价源头置空，绕过
   filter_rx_price 的直发群/台账路径里数字根本不存在。
2. 价格红线·KB RAG——检索片含 Rx 品名+价格 → 工具返回体附 is_prescription/compliance_note
   结构化标记，出口 filter_rx_price 自动接管。
3. 数据不丢·record_lead 真落盘（写客户跟进台账），失败如实报 record_failed。
4. 安全·webhook 未配 token 在 prod 口径 fail-closed；错 token 恒定时间比较仍拒。
5. 完整性·bitable_values.num() 挡 NaN/inf（透传会让飞书拒收整行）。
"""

from __future__ import annotations

import math
from typing import Any

import pytest

# ---------------- 假连接：驱动 cockpit 两条 SQL 链路（不连真库） ----------------


class _FakeConn:
    """按调用顺序出队：fetch/fetchrow 各自一条队列（与被测函数 SQL 顺序对齐）。"""

    def __init__(self, fetch_q: list[Any], fetchrow_q: list[Any]) -> None:
        self._fetch_q = list(fetch_q)
        self._fetchrow_q = list(fetchrow_q)

    async def fetch(self, _sql: str, *_a: Any) -> Any:
        return self._fetch_q.pop(0)

    async def fetchrow(self, _sql: str, *_a: Any) -> Any:
        return self._fetchrow_q.pop(0)


class _FakeAcquire:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self._conn

    async def __aexit__(self, *_exc: Any) -> None:
        return None


# ---------------- 1a. 晨报：Rx 不出进价、OTC 照常 ----------------


@pytest.mark.asyncio
async def test_晨报_Rx进价不出现_OTC进价照常(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.cockpit.capabilities import morning_briefing as mb

    inv_row = {"out_count": 1, "critical_count": 2, "low_count": 3,
               "overstock_count": 0, "total_units": 1000}
    cust_row = {"total": 10, "vip": 2}
    type_rows = [{"t": "连锁", "n": 4}, {"t": "单店", "n": 6}]
    agr_row = {"total": 5, "active": 4, "avg_price": 88.5}
    urgent = [
        {"product_name": "某受管制产品", "stock": 0, "category": "受管制品类", "factory_price": 199.0},
        {"product_name": "维生素C片", "stock": 5, "category": "OTC", "factory_price": 12.0},
    ]
    conn = _FakeConn(fetch_q=[type_rows, urgent], fetchrow_q=[inv_row, cust_row, agr_row])
    monkeypatch.setattr(mb, "get_connection", lambda: _FakeAcquire(conn))

    out = await mb.generate_morning_briefing()
    text = out["briefing_text"]
    # 价格红线：Rx 行绝不出现 199；OTC 行照常出 12（不误伤）
    assert "199" not in text
    assert "依规不展示" in text
    assert "进价¥12" in text


@pytest.mark.asyncio
async def test_晨报_企业叠加敏感品类进价也隐藏(monkeypatch: pytest.MonkeyPatch) -> None:
    """回归（安全审计确认）：晨报曾用冻结的 RX_CATEGORIES → 企业经 Dashboard add_term 叠加的
    敏感品类（如生物制品）进价会直漏内部群。改用 sensitive_categories() 后必须一并隐藏。"""
    from poc_pharma.agents.cockpit.capabilities import morning_briefing as mb

    inv_row = {"out_count": 1, "critical_count": 2, "low_count": 3,
               "overstock_count": 0, "total_units": 1000}
    cust_row = {"total": 10, "vip": 2}
    type_rows = [{"t": "连锁", "n": 4}, {"t": "单店", "n": 6}]
    agr_row = {"total": 5, "active": 4, "avg_price": 88.5}
    # 生物制品是企业自加的敏感品类（不在冻结默认 3 类里）
    urgent = [
        {"product_name": "某生物制剂", "stock": 0, "category": "生物制品", "factory_price": 888.0},
        {"product_name": "维生素C片", "stock": 5, "category": "OTC", "factory_price": 12.0},
    ]
    conn = _FakeConn(fetch_q=[type_rows, urgent], fetchrow_q=[inv_row, cust_row, agr_row])
    monkeypatch.setattr(mb, "get_connection", lambda: _FakeAcquire(conn))
    # 模拟企业已叠加「生物制品」进敏感名单（refresh_extra 空转·sensitive 返回并集）
    async def _noop() -> None:
        return None
    monkeypatch.setattr(mb, "refresh_extra", _noop)
    monkeypatch.setattr(
        mb, "sensitive_categories",
        lambda: frozenset({"受管制品类", "敏感品类", "管制品类", "生物制品"}))

    out = await mb.generate_morning_briefing()
    text = out["briefing_text"]
    # 企业叠加品类进价 888 绝不出现；OTC 照常
    assert "888" not in text, "企业叠加敏感品类进价漏进晨报！"
    assert "依规不展示" in text
    assert "进价¥12" in text


# ---------------- 1b. 库存分析：Rx 价格统计/单品价全置空 ----------------


@pytest.mark.asyncio
async def test_库存分析_Rx价全留空_OTC价保留(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.cockpit.capabilities import inventory_advice as ia
    from poc_pharma.agents.cockpit.capabilities import inventory_advice_to_bitable as iab

    cat_rows = [
        {"category": "受管制品类", "cnt": 97, "avg_price": 66.0, "min_price": 15.0,
         "max_price": 200.0, "total_stock": 5000, "avg_stock": 50,
         "out_of_stock_count": 0, "critical_count": 0, "low_count": 0},
        {"category": "OTC", "cnt": 69, "avg_price": 20.0, "min_price": 5.0,
         "max_price": 60.0, "total_stock": 9000, "avg_stock": 130,
         "out_of_stock_count": 0, "critical_count": 0, "low_count": 0},
    ]
    overstock_rows = [
        {"product_id": "P1", "product_name": "某受管制产品", "category": "受管制品类",
         "stock": 4000, "factory_price": 30.0},
        {"product_id": "P2", "product_name": "达喜", "category": "OTC",
         "stock": 3500, "factory_price": 25.0},
    ]
    urgent_rows = [
        {"product_id": "P1", "product_name": "某受管制产品", "category": "受管制品类",
         "stock": 0, "factory_price": 30.0},
        {"product_id": "P3", "product_name": "维生素C片", "category": "OTC",
         "stock": 3, "factory_price": 12.0},
    ]
    stats_row = {"out_count": 1, "critical_count": 1, "low_count": 0,
                 "overstock_count": 2, "total_products": 166, "total_stock_units": 14000}
    conn = _FakeConn(
        fetch_q=[cat_rows, [], [], [], overstock_rows, urgent_rows],
        fetchrow_q=[stats_row],
    )
    monkeypatch.setattr(ia, "get_connection", lambda: _FakeAcquire(conn))

    captured: dict[str, Any] = {}

    async def _fake_record(**kw: Any) -> dict[str, Any]:
        captured.update(kw)
        return {"recorded": True}

    monkeypatch.setattr(iab, "record_inventory_advice_to_bitable", _fake_record)

    out = await ia.analyze_inventory()

    rx_cat = next(c for c in out["categories"] if c["name"] == "受管制品类")
    otc_cat = next(c for c in out["categories"] if c["name"] == "OTC")
    assert rx_cat["avg_factory_price"] is None
    assert rx_cat["min_price"] is None and rx_cat["max_price"] is None
    assert otc_cat["avg_factory_price"] == 20.0  # OTC 不误伤

    rx_over = next(p for p in out["stock_alerts"]["overstock"] if p["category"] == "受管制品类")
    assert rx_over["price"] is None and rx_over["tied_value"] is None
    rx_urgent = next(p for p in out["top_urgent_restock"] if p["name"] == "某受管制产品")
    assert rx_urgent["price"] is None
    otc_urgent = next(p for p in out["top_urgent_restock"] if p["name"] == "维生素C片")
    assert otc_urgent["price"] == 12.0

    # 整棵结果树序列化后不含 Rx 单品价（30/199 这类数字不可能来自 Rx 行）
    assert "30.0" not in str(out["top_urgent_restock"][0])


# ---------------- 1c. 库存台账拼装：None 价不崩、不出数字 ----------------


@pytest.mark.asyncio
async def test_库存台账_高价值产品None价_只列名不出价(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.cockpit.capabilities import inventory_advice_to_bitable as iab

    captured: dict[str, Any] = {}

    class _FakeClient:
        def __init__(self, **_kw: object) -> None:
            pass

        async def write_bitable_records(self, app_token, table_id, records):  # noqa: ANN001
            captured.update(records=records)
            return {"code": 0}

    monkeypatch.setattr(iab, "FeishuClient", _FakeClient)
    await iab.record_inventory_advice_to_bitable(
        summary="测试",
        categories=[{"name": "受管制品类", "count": 97}],
        high_value_products=[
            {"name": "某受管制产品", "price": None, "price_note": "受管制/敏感品类，依规不展示进价"},
            {"name": "达喜", "price": 25.0},
        ],
    )
    hv = captured["records"][0]["高价值产品"]
    assert "某受管制产品（价依规不展示）" in hv
    assert "达喜¥25" in hv
    assert "None" not in hv


# ---------------- 2. KB RAG 价格红线标记 ----------------


@pytest.mark.asyncio
async def test_KB检索_Rx名加价格同片_附价格红线标记(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _fake_search(_cid: str, _q: str, top_k: int = 5) -> list[dict[str, Any]]:
        return [{"source_name": "供货价目表.pdf", "chunk_idx": 0,
                 "text": "阿莫西林胶囊 出厂价：¥3.5/盒，区域协议另议", "score": 0.9}]

    async def _fake_names() -> set[str]:
        return {"阿莫西林胶囊"}

    monkeypatch.setattr(kb_tool.kb, "search", _fake_search)
    monkeypatch.setattr(kb_tool, "_rx_product_names", _fake_names)
    out = await kb_tool.search_knowledge_base("阿莫西林多少钱", chat_id="oc_test")
    assert out.get("is_prescription") is True
    assert "compliance_note" in out  # 出口 filter_rx_price 凭这两个键触发


@pytest.mark.asyncio
async def test_KB检索_OTC价格或Rx无价_不附标记(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _fake_search(_cid: str, _q: str, top_k: int = 5) -> list[dict[str, Any]]:
        return [
            {"source_name": "OTC价目.pdf", "chunk_idx": 0,
             "text": "维生素C片 零售价：¥12/瓶", "score": 0.9},
            {"source_name": "说明书.pdf", "chunk_idx": 1,
             "text": "阿莫西林胶囊适应症：敏感菌所致感染", "score": 0.8},
        ]

    async def _fake_names() -> set[str]:
        return {"阿莫西林胶囊"}

    monkeypatch.setattr(kb_tool.kb, "search", _fake_search)
    monkeypatch.setattr(kb_tool, "_rx_product_names", _fake_names)
    out = await kb_tool.search_knowledge_base("查资料", chat_id="oc_test")
    # OTC 含价但非 Rx 名、Rx 名但无价：都不标——否则正常含价回复被整条误杀
    assert "is_prescription" not in out and "compliance_note" not in out


# ---------------- 3. record_lead 真落盘 + 失败如实报 ----------------


@pytest.mark.asyncio
async def test_record_lead_真落盘到跟进台账(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.client.capabilities import follow_up_to_bitable as fub
    from poc_pharma.agents.client.capabilities import lead_recording as lr

    async def _fake_customer(_cid: str) -> dict[str, Any]:
        return {"customer_name": "示例连锁药店B(广东-三店)"}

    captured: dict[str, Any] = {}

    async def _fake_followup(**kw: Any) -> dict[str, Any]:
        captured.update(kw)
        return {"recorded": True}

    monkeypatch.setattr(lr, "fetch_customer_by_id", _fake_customer)
    monkeypatch.setattr(fub, "record_follow_up_to_bitable", _fake_followup)
    out = await lr.record_lead("C001", "phone", "客户询问年度框架协议")
    assert out["status"] == "recorded"
    assert captured["customer_name"] == "示例连锁药店B(广东-三店)"
    assert captured["follow_up_type"] == "电话"
    assert "年度框架协议" in captured["result"]


@pytest.mark.asyncio
async def test_record_lead_台账写失败_如实报record_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.client.capabilities import follow_up_to_bitable as fub
    from poc_pharma.agents.client.capabilities import lead_recording as lr

    async def _fake_customer(_cid: str) -> dict[str, Any]:
        return {"customer_name": "测试客户"}

    async def _boom(**_kw: Any) -> dict[str, Any]:
        raise RuntimeError("feishu 503")

    monkeypatch.setattr(lr, "fetch_customer_by_id", _fake_customer)
    monkeypatch.setattr(fub, "record_follow_up_to_bitable", _boom)
    out = await lr.record_lead("C001", "wechat", "x")
    assert out["status"] == "record_failed"  # 绝不谎报成功
    assert "warning" in out


# ---------------- 4. webhook：prod fail-closed + 错 token 拒 ----------------


@pytest.mark.asyncio
async def test_webhook_prod未配token_拒收事件(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu.webhook import FeishuWebhook, mock_message_event

    monkeypatch.setenv("APP_ENV", "prod")
    wh = FeishuWebhook(verification_token="")
    out = await wh.receive(mock_message_event())
    assert out["code"] == 1 and "fail-closed" in out["msg"]


@pytest.mark.asyncio
async def test_webhook_dev未配token_保持宽松(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu.webhook import FeishuWebhook, mock_message_event

    monkeypatch.setenv("APP_ENV", "dev")
    wh = FeishuWebhook(verification_token="")

    @wh.on("im.message.receive_v1")
    async def _h(_evt: dict) -> dict:
        return {"ok": True}

    out = await wh.receive(mock_message_event())
    assert out["code"] == 0


@pytest.mark.asyncio
async def test_webhook_配了token_错token仍拒(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu.webhook import FeishuWebhook, mock_message_event

    monkeypatch.setenv("APP_ENV", "prod")
    wh = FeishuWebhook(verification_token="tok_a,tok_b")

    @wh.on("im.message.receive_v1")
    async def _h(_evt: dict) -> dict:
        return {"ok": True}

    evt = mock_message_event()  # header.token = "mock_token"
    out = await wh.receive(evt)
    assert out["code"] == 1
    evt["header"]["token"] = "tok_b"
    out2 = await wh.receive(evt)
    assert out2["code"] == 0


# ---------------- 5. num()：NaN/inf 留空 ----------------


def test_num_NaN与inf_一律留空() -> None:
    from poc_pharma.feishu.bitable_values import num, pct01

    assert num(float("nan")) is None
    assert num(float("inf")) is None
    assert num("nan") is None
    assert num("inf") is None
    assert num(12.5) == 12.5  # 正常数不误伤
    assert pct01(float("nan")) is None
    assert math.isclose(pct01("60%"), 0.6)
