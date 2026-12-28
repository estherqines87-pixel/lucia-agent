"""对外客服 Ann 查产品时原来把出厂价/批发价/VIP 价四档全交给模型（只靠提示词挡）——代码层只给零售价。"""
from __future__ import annotations


async def test_对外只给零售价_库存只说有没有(monkeypatch):
    from poc_pharma.agents.concierge import agent as ca

    async def _qp(_q):
        return {"matched": 1, "query": "维C", "products": [
            {"product_id": "P1", "product_name": "维C泡腾片", "stock": 120,
             "price": {"factory_price": 8, "wholesale_price": 12, "retail_price": 19.9, "vip_price": 15}},
            {"product_id": "P2", "product_name": "缺货品", "stock": 0, "price": None}]}
    monkeypatch.setattr(ca, "query_product", _qp)
    a = ca.PharmaConciergeAgent.__new__(ca.PharmaConciergeAgent)
    res = await a._run_external_tool_inner("query_product", {"product_name_or_id": "维C"}, "s1", "多少钱")
    p1, p2 = res["products"]
    assert p1["price"] == {"retail_price": 19.9}
    assert p1["stock"] == "有货" and p2["stock"] == "暂时缺货" and p2["price"] is None
    flat = str(res)
    for k in ("factory_price", "wholesale_price", "vip_price"):
        assert k not in flat
