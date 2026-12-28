# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""定期数据快照（每天 / 每月存一份不能改的副本，查历史数字）。

- 每天一份（已存就跳过）；每月 1 号另存月末快照（日期记上个月最后一天）；没配加密钥匙不存；开关出厂关；
- 内容 gzip 后加密存，存指纹与上一份指纹；校验能查出「被改过」「接不上（中间被删 / 换过）」；
- 数据库触发器：拒改、拒提前删、拒清空（DDL 三保险）；
- 计算里 snapshot:<日期|latest>:<数据集> 拿到那一份（只老板经理·指纹对不上不给）；受管制品类价格在快照里本来就是空的（价格红线）；
- 下载 CSV 要再验身（防公式前缀）；到期清理只删过期的；main 循环到点才存、只存开了开关的企业。
"""
from __future__ import annotations

import asyncio
import json
import pathlib
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from poc_pharma.shared import compute_datasets as cds
from poc_pharma.shared import data_snapshots as dsn
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, res  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


@pytest.fixture
def snaps(monkeypatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    be = dsn.MemBackend()
    monkeypatch.setattr(dsn, "_backend", be)
    state: dict[str, Any] = {"rows": {"inventory": [{"product_id": "P1", "stock": 5}], "orders": [{"order_id": "O1", "total_amount": 9}],
                                      "customers": [{"customer_id": "C1"}],
                                      "prices": [{"product_id": "P9", "category": "受管制品类", "retail_price": 12.0}]}}

    async def _build(name, eid):
        rows = [dict(r) for r in state["rows"][name]]
        if name == "prices":
            rows, _n = cds.guard_prices(rows, frozenset({"受管制品类"}))
        return {"dataset": name, "as_of": "2026-11-15T01:30:00", "rows": rows, "rx_hidden": 0}
    monkeypatch.setattr(cds, "build", _build)
    return {"be": be, "state": state}


def test_每天一份_已存就跳过_1号另存月末(snaps):
    assert asyncio.run(dsn.take(1, date(2026, 11, 14))) == {"daily": 4, "monthly": 0, "failed": 0}
    assert asyncio.run(dsn.take(1, date(2026, 11, 14))) == {"daily": 0, "monthly": 0, "failed": 0}
    got = asyncio.run(dsn.take(1, date(2026, 12, 1)))
    assert got == {"daily": 4, "monthly": 4, "failed": 0}
    monthly = [r for r in snaps["be"].rows if r["period"] == "monthly"]
    assert {r["snap_date"] for r in monthly} == {date(2026, 11, 30)}
    assert all(r["expires_at"] - r["created_at"] > timedelta(days=900) for r in monthly)


def test_没钥匙不存_内容加密存_指纹连成链(snaps, monkeypatch):
    asyncio.run(dsn.take(1, date(2026, 11, 13)))
    asyncio.run(dsn.take(1, date(2026, 11, 14)))
    inv = sorted((r for r in snaps["be"].rows if r["dataset"] == "inventory"), key=lambda r: r["snap_date"])
    # 查带引号的 "P1"：明文 JSON 里品号带引号、base64 密文里永远没有引号（原来查裸 P1，随机密文约 5% 碰巧含 P1 → 偶发红）
    assert inv[0]["content_enc"].startswith("enc:") and '"P1"' not in inv[0]["content_enc"]
    assert inv[1]["prev_sha256"] == dsn.link(inv[0]) and inv[0]["prev_sha256"] == ""
    assert inv[1]["content_sha256"] == inv[0]["content_sha256"]           # 两天内容一样：靠日期进环才分得开
    from poc_pharma.shared import field_crypto
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    field_crypto._reset_for_test()
    assert asyncio.run(dsn.take(1, date(2026, 11, 15))) == {"daily": 0, "monthly": 0, "failed": 0}


def test_校验_能查出被改过与接不上(snaps):
    for d in (13, 14, 15):
        asyncio.run(dsn.take(1, date(2026, 11, d)))
    assert asyncio.run(dsn.verify(1)) == {"ok": True, "checked": 12, "problems": []}
    inv = sorted((r for r in snaps["be"].rows if r["dataset"] == "inventory"), key=lambda r: r["snap_date"])
    inv[1]["content_enc"] = dsn.seal(b'{"rows":[{"product_id":"P1","stock":999}]}')     # 有人绕过触发器改了内容
    out = asyncio.run(dsn.verify(1))
    assert out["ok"] is False and any("对不上（被改过）" in p for p in out["problems"])
    snaps["be"].rows.remove(inv[1])                                                    # 有人删掉中间一份
    out = asyncio.run(dsn.verify(1))
    assert any("接不上前一份" in p for p in out["problems"])


def test_计算输入_按日期或最近一份_指纹对不上不给(snaps):
    asyncio.run(dsn.take(1, date(2026, 11, 13)))
    snaps["state"]["rows"]["inventory"] = [{"product_id": "P1", "stock": 7}]
    asyncio.run(dsn.take(1, date(2026, 11, 14)))
    a = asyncio.run(dsn.payload(1, "inventory", "2026-11-13"))
    b = asyncio.run(dsn.payload(1, "inventory", "latest"))
    assert a["rows"][0]["stock"] == 5 and b["rows"][0]["stock"] == 7 and b["snapshot"]["date"] == "2026-11-14"
    with pytest.raises(dsn.SnapshotError) as ei:
        asyncio.run(dsn.payload(1, "inventory", "2026-01-01"))
    assert ei.value.code == "not_found"
    with pytest.raises(dsn.SnapshotError):
        asyncio.run(dsn.payload(2, "inventory", "latest"))                             # 别的企业看不到
    r = next(x for x in snaps["be"].rows if x["snap_date"] == date(2026, 11, 14) and x["dataset"] == "inventory")
    r["content_sha256"] = "0" * 64
    with pytest.raises(dsn.SnapshotError) as ei:
        asyncio.run(dsn.payload(1, "inventory", "2026-11-14"))
    assert ei.value.code == "broken"


def test_价格红线_价格快照里受管制品类本来就是空价_进计算带标记(snaps, cpipe):
    asyncio.run(dsn.take(1, date(2026, 11, 14)))
    p = asyncio.run(dsn.payload(1, "prices", "latest"))
    assert p["rows"][0]["retail_price"] is None and p["rows"][0]["is_prescription"] is True
    cpipe["result"] = res("ok")
    out = go(code="import lucia\nprint(lucia.dataset('prices'))", inputs=["snapshot:latest:prices"])
    assert out["ok"] and out["is_prescription"] is True
    sent = json.loads(cpipe["jobs"][-1]["inputs"][0][1])
    assert sent["rows"][0]["retail_price"] is None and cpipe["jobs"][-1]["inputs"][0][0] == "dataset_prices.json"


def test_对话里快照输入_员工拿不到_没有那天说人话(snaps, cpipe):
    cpipe["result"] = res("ok")
    cpipe["env"]["caps"][(1, "user:9")] = True
    assert go("dash:1:9:main", code="import lucia\nprint(1)", inputs=["snapshot:latest:orders"])["code"] == "dataset_forbidden"
    out = go(code="import lucia\nprint(1)", inputs=["snapshot:2026-01-01:orders"])
    assert out["code"] == "snapshot_not_found" and "还没有这一天的数据快照" in out["message"]


def test_到期清理只删过期的_清单不带内容(snaps):
    asyncio.run(dsn.take(1, date(2026, 11, 14)))
    snaps["be"].rows[0]["expires_at"] = datetime.now(UTC) - timedelta(seconds=1)
    assert asyncio.run(snaps["be"].purge()) == 1 and len(snaps["be"].rows) == 3
    items = asyncio.run(dsn.list_for(1))
    assert len(items) == 3 and all("content_enc" not in x for x in items) and items[0]["fingerprint"]


def test_CSV_防公式前缀():
    out = dsn.to_csv({"rows": [{"name": "=HYPERLINK(1)", "n": 1}, {"name": "ok", "n": None}]}).decode("utf-8-sig")
    assert "'=HYPERLINK(1)" in out and out.splitlines()[0] == "name,n"


def test_main循环_到点才存_只存开了开关的(snaps, monkeypatch):
    from poc_pharma.shared import clock, tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def _own():
        return 1
    monkeypatch.setattr(tenant, "own_eid", _own)
    monkeypatch.setattr(clock, "now_local", lambda: datetime(2026, 11, 15, 1, 10))
    monkeypatch.setattr(dsn, "enabled", lambda eid: True)
    assert asyncio.run(dsn.tick())["daily"] == 0                                        # 01:10 还没到
    monkeypatch.setattr(clock, "now_local", lambda: datetime(2026, 11, 15, 1, 45))
    monkeypatch.setattr(dsn, "enabled", lambda eid: False)
    assert asyncio.run(dsn.tick())["daily"] == 0                                        # 开关关着
    monkeypatch.setattr(dsn, "enabled", lambda eid: True)
    assert asyncio.run(dsn.tick())["daily"] == 4


def test_开关出厂关_接口下载要再验身_清单只给老板经理():
    from poc_pharma.shared import runtime_flags
    assert "FF_DATA_SNAPSHOTS" in runtime_flags.TOGGLEABLE and "FF_DATA_SNAPSHOTS" not in runtime_flags._DEFAULT_ON
    src = (PKG / "compute_lib_api.py").read_text(encoding="utf-8")
    assert "async def compute_snapshots_csv(snap_id: int, user: dict[str, Any] = Depends(_user_stepup))" in src
    assert "async def compute_snapshots_list(user: dict[str, Any] = Depends(_biz_viewer))" in src
    assert "data_snapshots as _dsnap" in (PKG / "main.py").read_text(encoding="utf-8")
