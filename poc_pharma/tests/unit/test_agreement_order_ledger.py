"""客户协议台账 / 销售订单台账同步（A）：**价格红线**——处方药协议价必留空 + 订单金额照常。"""
from __future__ import annotations

from datetime import date

import pytest

from poc_pharma.agents.client.capabilities import customer_agreement_to_bitable as agr
from poc_pharma.agents.cockpit.capabilities import sales_order_to_bitable as ordr


@pytest.fixture(autouse=True)
def _no_redis_refresh(monkeypatch):
    """协议同步会先 refresh_extra()(连 Redis)——单测里 pat 成 no-op(价格红线地板不依赖它)。"""
    from poc_pharma.shared import rx_categories

    async def _noop():
        return None
    monkeypatch.setattr(rx_categories, "refresh_extra", _noop)


class _Conn:
    def __init__(self, rows):
        self._rows = rows

    async def fetch(self, *a):
        return self._rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _pin_single_tenant(monkeypatch):
    """同步能力接了 tenant.current_eid——测试里钉死单租户（env 短路·不真查库），tenant_and 恒空 = 老断言的 SQL/记录形态逐字节
    不变。"""
    from poc_pharma.shared import tenant
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "5")
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.setattr(tenant, "_OWN_EID_RESOLVED", False)
    monkeypatch.setattr(tenant, "_OWN_EID", None)
    monkeypatch.setattr(tenant, "_MODE", "")


def _patch_conn(monkeypatch, module, rows):
    _pin_single_tenant(monkeypatch)
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda *a, **k: _Conn(rows))


async def test_价格红线_处方药协议价必留空_非处方照常(monkeypatch) -> None:
    """★价格红线★：品类=处方药/管制/麻醉 → 记录里绝无「协议价」字段；其余品类写真实价。"""
    captured = {}

    async def _upsert(fc, slug, records, key):
        captured["records"] = records
        return len(records)
    monkeypatch.setattr(agr, "upsert_ledger", _upsert)

    rows = [
        {"agreement_id": 1, "customer_id": "C1", "customer_name": "示例连锁药店J",
         "product_name": "某受管制产品", "category": "受管制品类", "agreed_price": 88.5,
         "valid_from": date(2026, 1, 1), "valid_until": date(2026, 12, 31)},
        {"agreement_id": 2, "customer_id": "C2", "customer_name": "赵医生诊所",
         "product_name": "西洋参含片", "category": "保健品", "agreed_price": 231.83,
         "valid_from": date(2026, 1, 1), "valid_until": date(2026, 12, 31)},
        {"agreement_id": 3, "customer_id": "C3", "customer_name": "某医院",
         "product_name": "某敏感产品", "category": "敏感品类", "agreed_price": 500.0,
         "valid_from": date(2026, 1, 1), "valid_until": None},
    ]
    _patch_conn(monkeypatch, agr, rows)
    res = await agr.sync_agreement_ledger()

    recs = {r["协议号"]: r for r in captured["records"]}
    # 处方药 + 麻醉：协议价字段必须不存在（留空）
    assert "协议价" not in recs["A00001"], "处方药协议价泄漏！价格红线破！"
    assert "协议价" not in recs["A00003"], "敏感品类协议价泄漏！价格红线破！"
    # 保健品：照常写真实价
    assert recs["A00002"]["协议价"] == 231.83
    # 统计
    assert res["rx_price_blanked"] == 2 and res["total"] == 3
    # 品名/品类/日期都在
    assert recs["A00001"]["品名"] == "某受管制产品" and recs["A00001"]["品类"] == "受管制品类"
    assert recs["A00001"]["生效日"] and recs["A00001"]["到期日"]


async def test_价格红线_企业自定义敏感品类也留空(monkeypatch) -> None:
    """企业把某品类加进敏感名单（sensitive_categories 扩展）→ 也留空（只能多保护）。"""
    async def _upsert(fc, slug, records, key):
        return records
    monkeypatch.setattr(agr, "upsert_ledger", _upsert)
    from poc_pharma.shared import rx_categories
    monkeypatch.setattr(rx_categories, "sensitive_categories",
                        lambda: frozenset({"受管制品类", "敏感品类", "管制品类", "特殊食品"}))

    rows = [{"agreement_id": 9, "customer_id": "C9", "customer_name": "x",
             "product_name": "某特食", "category": "特殊食品", "agreed_price": 66.0,
             "valid_from": date(2026, 1, 1), "valid_until": None}]
    _patch_conn(monkeypatch, agr, rows)
    captured = []

    async def _cap(fc, slug, records, key):
        captured.extend(records)
        return len(records)
    monkeypatch.setattr(agr, "upsert_ledger", _cap)
    await agr.sync_agreement_ledger()
    assert "协议价" not in captured[0]


async def test_订单同步_金额状态销售员齐全(monkeypatch) -> None:
    captured = {}

    async def _upsert(fc, slug, records, key):
        captured["records"] = records
        return len(records)
    monkeypatch.setattr(ordr, "upsert_ledger", _upsert)

    rows = [{"order_id": "O000001", "customer_id": "C184", "customer_name": "张医生诊所",
             "total_amount": 1111.57, "status": "completed", "sales_person": "Nova",
             "order_date": date(2025, 12, 31)}]
    _patch_conn(monkeypatch, ordr, rows)
    res = await ordr.sync_order_ledger()
    rec = captured["records"][0]
    assert rec["订单号"] == "O000001" and rec["金额"] == 1111.57
    assert rec["状态"] == "completed" and rec["销售员"] == "Nova" and rec["下单日期"]
    assert res["total"] == 1
