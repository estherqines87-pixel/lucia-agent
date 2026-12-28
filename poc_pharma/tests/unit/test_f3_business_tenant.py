"""F3：老业务表(products/customers/prices/orders/customer_agreements)按 enterprise_id 隔离。

锁的契约:①单租户/未开多租户 → tenant_and 恒空、参数不动(客户机查询逐字节不变=零改动铁律);
②多租户+eid → 追加 ` AND enterprise_id = $N` 并压入参数;③OR 组括号防优先级串流;
④价格红线正交(隔离只缩行、绝不改价格 null)。db_client 函数签名兼容(eid 可选默认 None)。
"""
from __future__ import annotations

import inspect

from poc_pharma.db import db_client
from poc_pharma.shared import tenant


def _single(monkeypatch):
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "5")   # 钉死单租户
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)


def _multi(monkeypatch):
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")


# ── ① 单租户零改动 ──

def test_tenant_and_empty_single_tenant(monkeypatch):
    _single(monkeypatch)
    params = ["P001"]
    assert tenant.tenant_and(7, params) == ""     # 单租户：即便传 eid 也不过滤
    assert params == ["P001"]                      # 参数一字未动


def test_tenant_and_fail_closed_when_no_eid(monkeypatch):
    """多租户 + eid=None → fail-closed 匹配空集:此前返回空串=空 operator 的定时任务会聚合**所有企业**的营收/库存(跨租户读泄漏)。
    与 kb_tool._internal_scope 同口径:解析不出归属宁可看不到,绝不读穿全租户。"""
    _multi(monkeypatch)
    params = ["P001"]
    assert tenant.tenant_and(None, params) == " AND FALSE"
    assert params == ["P001"]   # params 一字不动


# ── ② 多租户过滤 ──

def test_tenant_and_appends_filter(monkeypatch):
    _multi(monkeypatch)
    params = ["P001"]
    frag = tenant.tenant_and(9, params)
    assert frag == " AND enterprise_id = $2"
    assert params == ["P001", 9]


def test_tenant_and_alias(monkeypatch):
    _multi(monkeypatch)
    params = ["a", "b"]
    frag = tenant.tenant_and(3, params, alias="c.")
    assert frag == " AND c.enterprise_id = $3"
    assert params == ["a", "b", 3]


# ── ③ db_client 签名兼容 + 价格红线不受影响 ──

def test_db_client_eid_param_optional():
    for fn in ("fetch_product_by_id", "fetch_products_by_name", "fetch_price_by_product",
               "fetch_customer_by_id", "fetch_vip_price", "fetch_customers_by_filter"):
        sig = inspect.signature(getattr(db_client, fn))
        assert "eid" in sig.parameters, f"{fn} 缺 eid 参数"
        assert sig.parameters["eid"].default is None, f"{fn} 的 eid 默认必须 None(向后兼容)"


# ── ④ 迁移文件存在且幂等写法 ──

def test_migration_idempotent():
    import pathlib
    p = pathlib.Path(__file__).resolve().parents[2] / "db/migrations/0010_business_tables_tenant.sql"
    sql = p.read_text(encoding="utf-8")
    for tbl in ("products", "customers", "prices", "customer_agreements", "orders"):
        assert "ADD COLUMN IF NOT EXISTS enterprise_id" in sql
        assert tbl in sql
    assert "IF NOT EXISTS" in sql              # 幂等
    assert "OR enterprise_id IS NULL" not in sql   # 铁律：绝不留串流口子


# ── ⑤ OR 组括号(防 AND/OR 优先级串流) ──

async def test_products_by_name_parenthesizes_or_group(monkeypatch):
    """多租户下按名搜产品：OR 组必须括号包住，否则租户 AND 被 OR 拆开=串到别家。"""
    _multi(monkeypatch)
    captured = {}

    class _Conn:
        async def fetch(self, sql, *args):
            captured["sql"] = sql
            captured["args"] = args
            return []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(db_client, "get_connection", lambda *a, **k: _Conn())
    await db_client.fetch_products_by_name("维C", limit=10, eid=9)
    sql = captured["sql"]
    assert "(" in sql and "enterprise_id = $" in sql
    # 括号必须在 enterprise_id 之前闭合(OR 组独立)
    assert sql.index(")") < sql.index("enterprise_id")
    assert 9 in captured["args"]
