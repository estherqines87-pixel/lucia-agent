# ruff: noqa: N802, F811 - 夹具 snaps 从 test_data_snapshots_1115 导入后作参数（F811 是误报）
"""数据快照改成可以删：「不能改」不变，「到期前删不了」改成「删必留记录」。

- 老板删某一天 / 某一段：每删一份先记一行删除记录（谁 / 何时 / 哪一份的环与上一环）→ 校验认得出这是有记录的删除；
  没有记录的缺口照旧报「接不上」；删掉的那一天不再补存；确认时的份数对不上不删；
- 客户提出删除个人信息：按客户名称（完全一样·去空白 / 全半角 / 大小写）把含他的快照**整份删**；不含他的留着；
  解不开的一起删（没法证明没有）；留痕只有名称指纹，不落名称原文；
- 触发器第二版：UPDATE / TRUNCATE 照旧拒，提前删除只放行有删除记录的行；迁移 0070 / schema.sql / 代码自愈同一份；
- 接口：只老板 + 再验身；先预览后确认；别的企业的快照碰不到。
"""
from __future__ import annotations

import asyncio
import inspect
import pathlib
from datetime import date
from typing import Any

import pytest

from poc_pharma.shared import data_snapshots as dsn
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_data_snapshots_1115 import snaps  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
BOSS = {"user_id": 7, "enterprise_id": 1, "role": "boss"}


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    got: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(dsn, "_audit", lambda event, **kw: got.append((event, kw)))
    return got


def _take(days: list[int], eid: int = 1) -> None:
    for d in days:
        asyncio.run(dsn.take(eid, date(2026, 11, d)))


# ═══════════════ 老板删某一天 / 某一段 ═══════════════
def test_删中间一段_留记录_校验认得出_没记录的缺口照报(snaps, audit):
    _take([11, 12, 13, 14, 15])
    assert asyncio.run(dsn.verify(1)) == {"ok": True, "checked": 20, "problems": []}        # 没删过：与原来逐字节一样
    pv = asyncio.run(dsn.preview_range(1, "2026-11-12", "2026-11-13"))
    assert pv["count"] == 8 and {x["date"] for x in pv["items"]} == {"2026-11-12", "2026-11-13"}
    out = asyncio.run(dsn.delete_range(1, BOSS, "2026-11-12", "2026-11-13", expect=8))
    assert out["deleted"] == 8 and out["batch"].startswith("e_")
    be = snaps["be"]
    assert {r["snap_date"].day for r in be.rows} == {11, 14, 15} and len(be.erasures) == 8
    e = be.erasures[0]
    assert e["reason"] == "boss" and e["by_uid"] == 7 and e["batch_id"] == out["batch"] and len(e["link_sha256"]) == 64
    assert asyncio.run(dsn.verify(1)) == {"ok": True, "checked": 12, "problems": [], "erased": 8}   # 有记录的缺口不算问题
    ev, kw = audit[-1]
    assert ev == "data_snapshot_deleted" and kw["reason"] == "boss" and kw["count"] == 8 and kw["uid"] == 7
    assert (kw["date_from"], kw["date_to"]) == ("2026-11-12", "2026-11-13")
    victim = next(r for r in be.rows if r["snap_date"].day == 14 and r["dataset"] == "orders")
    be.rows.remove(victim)                                                                   # 有人绕过去删了一份、没有记录
    bad = asyncio.run(dsn.verify(1))
    assert bad["ok"] is False and any("接不上前一份" in p and "2026-11-15" in p for p in bad["problems"])


def test_只删指定数据集_删头删尾都接得上_之后再存照常连(snaps, audit):
    _take([11, 12, 13])
    asyncio.run(dsn.delete_range(1, BOSS, "2026-11-13", "2026-11-13", ["inventory"]))        # 删尾
    asyncio.run(dsn.delete_range(1, BOSS, "2026-11-11", "2026-11-11", ["orders"]))           # 删头
    left = {(r["dataset"], r["snap_date"].day) for r in snaps["be"].rows}
    assert ("inventory", 13) not in left and ("orders", 11) not in left and ("inventory", 12) in left and len(left) == 10
    _take([14])
    v = asyncio.run(dsn.verify(1))
    assert v["ok"] is True and v["erased"] == 2 and v["checked"] == 14


def test_删掉的那一天不再补存_别的天照常存(snaps, audit):
    _take([14])
    asyncio.run(dsn.delete_range(1, BOSS, "2026-11-14", "2026-11-14"))
    assert snaps["be"].rows == []
    assert asyncio.run(dsn.take(1, date(2026, 11, 14))) == {"daily": 0, "monthly": 0, "failed": 0}    # 30 分钟后的那一趟：不补
    assert asyncio.run(dsn.take(1, date(2026, 11, 15)))["daily"] == 4


def test_确认时份数对不上不删_日期不对给人话_别的企业碰不到(snaps, audit):
    _take([14])
    _take([14], eid=2)
    with pytest.raises(dsn.SnapshotError) as ei:
        asyncio.run(dsn.delete_range(1, BOSS, "2026-11-14", "2026-11-14", expect=3))
    assert ei.value.code == "changed" and len(snaps["be"].rows) == 8
    for a, b in (("2026-11-15", "2026-11-14"), ("11-14", "2026-11-14"), ("2026-11-14", "")):
        with pytest.raises(dsn.SnapshotError) as ei:
            asyncio.run(dsn.delete_range(1, BOSS, a, b))
        assert ei.value.code == "bad"
    with pytest.raises(dsn.SnapshotError):
        asyncio.run(dsn.delete_range(1, BOSS, "2026-11-14", "2026-11-14", ["users"]))
    assert asyncio.run(dsn.delete_range(1, BOSS, "2026-11-14", "2026-11-14"))["deleted"] == 4
    assert {r["enterprise_id"] for r in snaps["be"].rows} == {2} and len(snaps["be"].rows) == 4       # 企业 2 的一份没少
    assert asyncio.run(dsn.delete_range(1, BOSS, "2026-11-14", "2026-11-14")) == {"deleted": 0}
    assert asyncio.run(dsn.verify(2)) == {"ok": True, "checked": 4, "problems": []}                   # 企业 2 看不到企业 1 的删除记录


def test_快照输入_删掉后说没有这一天(snaps, audit):
    _take([13, 14])
    asyncio.run(dsn.delete_range(1, BOSS, "2026-11-14", "2026-11-14"))
    with pytest.raises(dsn.SnapshotError) as ei:
        asyncio.run(dsn.payload(1, "inventory", "2026-11-14"))
    assert ei.value.code == "not_found"
    assert asyncio.run(dsn.payload(1, "inventory", "latest"))["snapshot"]["date"] == "2026-11-13"


# ═══════════════ 按客户名称整份删 ═══════════════
def _with_customers(snaps: Any) -> None:
    snaps["state"]["rows"]["customers"] = [{"customer_id": "C1", "customer_name": "华东 贸易有限公司"},
                                           {"customer_id": "C2", "customer_name": "北方商行"}]
    snaps["state"]["rows"]["orders"] = [{"order_id": "O1", "customer_id": "C2", "customer_name": "北方商行", "total_amount": 9}]


def test_按客户名称_含他的整份删_不含的留着_名称不落记录(snaps, audit):
    _with_customers(snaps)
    _take([12, 13])
    snaps["state"]["rows"]["customers"] = [{"customer_id": "C2", "customer_name": "北方商行"}]       # 14 号起客户表里没有他了
    _take([14])
    pv = asyncio.run(dsn.preview_customer(1, " 华东贸易有限公司 "))                                    # 空白不同也认
    assert pv == {"scanned": 6, "count": 2, "unreadable": 0, "from": "2026-11-12", "to": "2026-11-13"}
    out = asyncio.run(dsn.erase_customer(1, BOSS, "华东贸易有限公司", expect=2))
    assert out["deleted"] == 2 and out["unreadable"] == 0
    left = {(r["dataset"], r["snap_date"].day) for r in snaps["be"].rows}
    assert ("customers", 12) not in left and ("customers", 13) not in left and ("customers", 14) in left
    assert ("orders", 12) in left and ("inventory", 12) in left                                       # 订单里没有他、库存不扫：都留着
    assert {e["reason"] for e in snaps["be"].erasures} == {"privacy"}
    for r in snaps["be"].rows:                                                                         # 剩下的每一份里都没有他了
        raw = dsn.unseal(r["content_enc"])
        assert raw is not None and "华东" not in raw.decode("utf-8")
    ev, kw = audit[-1]
    assert ev == "data_snapshot_deleted" and kw["reason"] == "privacy" and kw["count"] == 2 and len(kw["name_fp"]) == 16
    assert "华东" not in stable([kw, snaps["be"].erasures])                                           # 留痕与删除记录里没有名称原文
    assert asyncio.run(dsn.verify(1))["ok"] is True
    assert asyncio.run(dsn.preview_customer(1, "华东贸易有限公司"))["count"] == 0


def test_按客户编号也认_名称只差一个字不认_太短不查(snaps, audit):
    _with_customers(snaps)
    _take([13])
    assert asyncio.run(dsn.preview_customer(1, "c2"))["count"] == 2                                   # 客户表 + 订单都有 C2
    assert asyncio.run(dsn.preview_customer(1, "华东贸易"))["count"] == 0                             # 不是完全一样：不认（不做模糊匹配）
    with pytest.raises(dsn.SnapshotError) as ei:
        asyncio.run(dsn.preview_customer(1, "华"))
    assert ei.value.code == "bad"
    none = asyncio.run(dsn.erase_customer(1, BOSS, "查无此人公司"))
    assert none["deleted"] == 0 and audit[-1][1]["count"] == 0 and len(snaps["be"].rows) == 4       # 没找到也留一笔「查过」


def test_解不开的一起删_份数对不上不删(snaps, audit):
    _with_customers(snaps)
    _take([12, 13])
    broken = next(r for r in snaps["be"].rows if r["dataset"] == "orders" and r["snap_date"].day == 12)
    broken["content_sha256"] = "0" * 64                                                               # 这一份对不上指纹：没法证明里面没有他
    pv = asyncio.run(dsn.preview_customer(1, "华东贸易有限公司"))
    assert pv["count"] == 2 and pv["unreadable"] == 1
    with pytest.raises(dsn.SnapshotError) as ei:
        asyncio.run(dsn.erase_customer(1, BOSS, "华东贸易有限公司", expect=2))
    assert ei.value.code == "changed" and len(snaps["be"].rows) == 8
    out = asyncio.run(dsn.erase_customer(1, BOSS, "华东贸易有限公司", expect=3))
    assert out["deleted"] == 3 and out["unreadable"] == 1
    assert {(r["dataset"], r["snap_date"].day) for r in snaps["be"].rows} == {
        ("inventory", 12), ("inventory", 13), ("prices", 12), ("prices", 13), ("orders", 13)}


def test_名称指纹_带钥匙_没钥匙不出(snaps, monkeypatch):
    a, b = dsn.name_fp("华东贸易"), dsn.name_fp(" 华东 贸易 ")
    assert a == b and len(a) == 16 and a != dsn.name_fp("华东贸易2")
    import hashlib
    assert a != hashlib.sha256("华东贸易".encode()).hexdigest()[:16]                                  # 不是无盐摘要
    from poc_pharma.shared import field_crypto
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    field_crypto._reset_for_test()
    assert dsn.name_fp("华东贸易") == ""


def test_删除记录按批汇总_不含内容(snaps, audit):
    _with_customers(snaps)
    _take([12, 13, 14])
    asyncio.run(dsn.delete_range(1, BOSS, "2026-11-12", "2026-11-13", ["inventory"]))
    asyncio.run(dsn.erase_customer(1, BOSS, "北方商行"))
    log = asyncio.run(dsn.erasure_log(1))
    assert [(x["reason"], x["count"], x["from"], x["to"]) for x in log] == [
        ("privacy", 6, "2026-11-12", "2026-11-14"), ("boss", 2, "2026-11-12", "2026-11-13")]
    assert "北方" not in stable(log) and all(set(x) == {"batch", "reason", "by_uid", "count", "from", "to", "at"} for x in log)
    assert asyncio.run(dsn.erasure_log(2)) == []


# ═══════════════ 触发器 / 三保险 / 接口 ═══════════════
def test_触发器第二版_三保险_迁移0070_schema_代码自愈同一份():
    from poc_pharma.db import migrate
    from poc_pharma.shared import ddl_guard
    from poc_pharma.tests.unit.test_release_1373_supply_upgrade import _facts
    mig = (PKG / "db/migrations/0070_data_snapshot_erasures.sql").read_text(encoding="utf-8")
    schema = (PKG / "db/schema.sql").read_text(encoding="utf-8")
    want: set[Any] = set()
    for st in dsn._DDL_ERASE:
        want |= _facts(st)
    got_mig: set[Any] = set()
    for st in ddl_guard.split_statements(mig):
        got_mig |= _facts(st)
    got_schema: set[Any] = set()
    for st in ddl_guard.split_statements(schema):
        got_schema |= _facts(st)
    assert want == got_mig and want <= got_schema
    assert "0070_data_snapshot_erasures.sql" not in migrate.CENTRAL_ONLY_FILES and "@central-only" not in mig.split("\n", 1)[0]
    fn = dsn._DDL_ERASE[-1]
    assert "cannot be changed" in fn and "cannot be truncated" in fn                                 # 不能改 / 不能清空：照旧
    assert fn.index("OLD.expires_at > now()") < fn.index("FROM data_snapshot_erasures e WHERE e.snap_id = OLD.snap_id")
    assert "IF NOT EXISTS (SELECT 1 FROM data_snapshot_erasures" in fn                               # 没有删除记录的提前删除照旧拒
    # 旧的 0049 那一份一字不动、排在前面执行；新函数排在最后（覆盖旧函数）；schema.sql 里新函数也在旧函数之后
    assert "data_snapshot_erasures" not in " ".join(dsn._DDL)
    src = inspect.getsource(dsn._PgBackend._ensure)
    assert "_DDL + _DDL_ERASE" in src
    assert schema.rindex("without an erasure record") > schema.rindex("cannot be deleted before they expire';")
    erase = inspect.getsource(dsn._PgBackend.erase)
    assert "async with conn.transaction():" in erase and "FOR UPDATE" in erase                       # 先记后删·同一个事务
    assert erase.index("INSERT INTO data_snapshot_erasures") < erase.index("DELETE FROM data_snapshots")
    assert erase.count("enterprise_id IS NOT DISTINCT FROM $1") == 2                                  # 查与删都按企业


def test_接口_只老板加再验身_先预览后确认():
    from poc_pharma import compute_lib_api as api
    for fn in (api.compute_snapshots_delete, api.compute_snapshots_erase_customer):
        src = inspect.getsource(fn)
        assert "Depends(_boss_only_stepup)" in src and "if not body.confirm:" in src and "expect=body.expect" in src
    src = inspect.getsource(api.compute_snapshots_erase_customer)
    assert "_rate_limit(" in src and "log_decision" not in src                                        # 名称不在接口层留痕（模块里只记指纹）
    assert '"erasures": erasures' in inspect.getsource(api.compute_snapshots_list)
    from poc_pharma.shared import enterprise_wipe
    assert "data_snapshot_erasures" not in enterprise_wipe.RETAIN                                     # 删除记录随企业清除一起删（上面没有触发器）
