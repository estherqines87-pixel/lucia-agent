"""业务台账开箱自动建表（A）：字段类型推断 + env短路/按名找/缺表建/无base优雅跳过。"""
from __future__ import annotations

import pytest

from poc_pharma.feishu import ledger_tables as lt


@pytest.fixture(autouse=True)
def _clear_cache():
    lt._cache.clear()
    yield
    lt._cache.clear()


class _FC:
    async def get_tenant_access_token(self):
        return "t_xxx"

    async def write_bitable_records(self, app_token, tid, records):
        self.wrote = (app_token, tid, list(records))


def test_字段类型推断() -> None:
    assert lt._infer_field("客户", "张三")["type"] == 1                       # 文本
    assert lt._infer_field("金额", 12.5)["type"] == 2                         # 数字
    assert lt._infer_field("产品款数", 3)["type"] == 2                        # 数字
    assert lt._infer_field("报价时间", 1_700_000_000_000)["type"] == 5        # 日期(名含时间+数值)
    assert lt._infer_field("操作者", [{"id": "ou_abc"}])["type"] == 11        # 人员
    assert lt._infer_field("报价单PDF", [{"file_token": "f_1"}])["type"] == 17  # 附件


async def test_env配了table_id_直接用_不触API(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_TID_QUOTATION", "tblEnvConfigured")

    async def _boom(*a, **k):
        raise AssertionError("不该触 API")
    monkeypatch.setattr(lt, "_list_tables", _boom)
    assert await lt.ensure_table(_FC(), "quotation", {"客户": "x"}) == "tblEnvConfigured"


async def test_env空_按名找到同名表_复用(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_TID_CONTRACT", "")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tk_base")

    async def _list(fc, app_token):
        return [{"name": "销售合同台账", "table_id": "tblFound"}]
    monkeypatch.setattr(lt, "_list_tables", _list)
    assert await lt.ensure_table(_FC(), "contract") == "tblFound"


async def test_env空_没同名表_有样本则自动建(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_TID_INVENTORY", "")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tk_base")
    created = {}

    async def _list(fc, app_token):
        return []
    async def _create(fc, app_token, name, fields):
        created["name"], created["fields"] = name, fields
        return "tblCreated"
    monkeypatch.setattr(lt, "_list_tables", _list)
    monkeypatch.setattr(lt, "_create_table", _create)
    tid = await lt.ensure_table(_FC(), "inventory", {"品名": "维C", "库存": 100})
    assert tid == "tblCreated"
    assert created["name"] == "库存建议台账"
    assert {f["field_name"] for f in created["fields"]} == {"品名", "库存"}


async def test_无base_app_token_优雅跳过(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_TID_COMBO", "")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "")
    assert await lt.ensure_table(_FC(), "combo", {"x": 1}) == ""


async def test_读取方无样本_没表则不建空表(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_TID_ANALYTICS", "")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tk_base")

    async def _list(fc, app_token):
        return []
    called = {"create": False}
    async def _create(*a, **k):
        called["create"] = True
        return "x"
    monkeypatch.setattr(lt, "_list_tables", _list)
    monkeypatch.setattr(lt, "_create_table", _create)
    assert await lt.ensure_table(_FC(), "analytics") == ""       # 无样本→不建
    assert called["create"] is False


async def test_write_ledger_解析后写入(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_TID_FOLLOW_UP", "tblFU")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tk_base")
    fc = _FC()
    ok = await lt.write_ledger(fc, "follow_up", [{"客户": "李四"}])
    assert ok is True and fc.wrote == ("tk_base", "tblFU", [{"客户": "李四"}])


async def test_write_ledger_无表跳过_不抛(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_TID_COMBO", "")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "")
    assert await lt.write_ledger(_FC(), "combo", [{"x": 1}]) is False
    assert await lt.write_ledger(_FC(), "combo", []) is False       # 空记录也不抛


# ── 三审·防线四：幂等/断连容错/并发竞态 ──────────────────────────────

def _patch_locks(monkeypatch, acquired: bool = True):
    """跨进程 Redis 锁在单测里 pat 掉（不连 Redis）。"""
    async def _lock(slug):
        return acquired
    async def _unlock(slug):
        return None
    monkeypatch.setattr(lt, "_sync_lock", _lock)
    monkeypatch.setattr(lt, "_sync_unlock", _unlock)


async def test_upsert_读现有失败_中止不写_绝无重复行(monkeypatch) -> None:
    """断连容错：网络抖动读不到现有记录 → 中止本轮（0 行写入），绝不退化为全量新增造双重对账单。"""
    monkeypatch.setenv("FEISHU_TID_SALES_ORDER", "tblOrd")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tk_base")
    _patch_locks(monkeypatch)

    async def _boom(*a):
        raise RuntimeError("网络抖断")
    monkeypatch.setattr(lt, "_list_records", _boom)
    fc = _FC()
    n = await lt.upsert_ledger(fc, "sales_order", [{"订单号": "O1"}], "订单号")
    assert n == 0 and not hasattr(fc, "wrote")     # 一行都没写 = 不可能产生脏数据


async def test_upsert_拿不到跨进程锁_本轮跳过(monkeypatch) -> None:
    """定时任务与手动工具撞车 → 后到者本轮跳过（幂等·下轮补齐），绝无双跑双写。"""
    monkeypatch.setenv("FEISHU_TID_SALES_ORDER", "tblOrd")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tk_base")
    _patch_locks(monkeypatch, acquired=False)

    async def _boom(*a):
        raise AssertionError("没锁不该碰任何 API")
    monkeypatch.setattr(lt, "_list_records", _boom)
    fc = _FC()
    assert await lt.upsert_ledger(fc, "sales_order", [{"订单号": "O1"}], "订单号") == 0
    assert not hasattr(fc, "wrote")


async def test_upsert_幂等_已存在键更新_新键新增(monkeypatch) -> None:
    """重复同步收敛：已有键→更新原行；新键→新增。重放 N 次也只有一行/键。"""
    monkeypatch.setenv("FEISHU_TID_SALES_ORDER", "tblOrd")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tk_base")
    _patch_locks(monkeypatch)

    async def _list(fc, app_token, tid):
        return [{"record_id": "r1", "fields": {"订单号": "O1"}}]
    updated = []

    async def _upd(fc, app_token, tid, rid, fields):
        updated.append((rid, fields))
    monkeypatch.setattr(lt, "_list_records", _list)
    monkeypatch.setattr(lt, "_update_record", _upd)
    fc = _FC()
    n = await lt.upsert_ledger(
        fc, "sales_order",
        [{"订单号": "O1", "金额": 9.9}, {"订单号": "O2", "金额": 1.1}], "订单号")
    assert n == 2
    assert updated == [("r1", {"订单号": "O1", "金额": 9.9})]       # O1 走更新
    assert fc.wrote[2] == [{"订单号": "O2", "金额": 1.1}]            # O2 走新增


async def test_并发首写_只建一次表(monkeypatch) -> None:
    """同进程两协程并发首写缺失台账 → 建表锁保证只建一次（无同名双表）。"""
    import asyncio

    monkeypatch.setenv("FEISHU_TID_INVENTORY", "")
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tk_base")
    calls = {"create": 0}

    async def _list(fc, app_token):
        await asyncio.sleep(0.01)                                  # 强制协程交错
        return []

    async def _create(fc, app_token, name, fields):
        calls["create"] += 1
        return "tblOnce"
    monkeypatch.setattr(lt, "_list_tables", _list)
    monkeypatch.setattr(lt, "_create_table", _create)
    r1, r2 = await asyncio.gather(
        lt.ensure_table(_FC(), "inventory", {"品名": "x"}),
        lt.ensure_table(_FC(), "inventory", {"品名": "y"}))
    assert r1 == r2 == "tblOnce" and calls["create"] == 1
