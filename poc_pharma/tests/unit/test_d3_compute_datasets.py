# ruff: noqa: N802
"""D3-5 计算工具四个系统数据集在对话里可用：`compute_sandbox` 入参写法（给模型看的 pattern）原来不含
live:inventory / customers / orders / prices（后端 `compute_api.INPUT_RE` 认）→ 模型写了会被自己的入参写法挡住。

- 模型侧写法认四个 live: 与它们的快照写法；后端认的系统数据集写法，模型侧都写得出来（业务全景 live:biz… 仍是按轮追加）；
- 模型侧能写的，后端都认（不会出现「模型写得出、后端当 bad_input」）；
- 权限照后端原样：员工写了 = dataset_forbidden；老板 / 经理拿到；受管制品类价格在数据层就是空的（价格红线）。
"""
from __future__ import annotations

import re

import pytest

from poc_pharma import compute_api as ca
from poc_pharma.shared import compute_datasets as cds
from poc_pharma.shared import compute_tool as ct

PAT = ct.COMPUTE_SCHEMA["input_schema"]["properties"]["inputs"]["items"]["pattern"]
SYS = ("inventory", "customers", "orders", "prices")


def test_模型侧写法_认四个系统数据集与快照写法() -> None:
    for n in SYS:
        assert re.match(PAT, f"live:{n}"), n
        assert re.match(PAT, f"snapshot:latest:{n}") and re.match(PAT, f"snapshot:2026-10-31:{n}"), n
    assert set(SYS) == set(cds.DATASETS)                     # 数据集名单变了这把锁要跟着看
    for bad in ("live:users", "live:orders ", "live:", "live:orders:1", "snapshot:yesterday:orders",
                "snapshot:2026-10-31:users", "live:bizorders", "file:/etc/passwd"):
        assert not re.match(PAT, bad), bad


def test_模型侧能写的后端都认_后端认的系统数据集模型侧都写得出() -> None:
    samples = ["upload:all", "upload:latest", "upload:" + "a" * 32, "output:" + "f" * 32, "kb:12", "data:3",
               *(f"live:{n}" for n in SYS), *(f"snapshot:latest:{n}" for n in SYS),
               *(f"snapshot:2026-01-31:{n}" for n in SYS)]
    for s in samples:
        assert re.match(PAT, s) and ca.INPUT_RE.match(s), s
    for n in SYS:                                            # 这四个在 cds.REF_RE（后端解析）里也认
        assert cds.parse_ref(f"live:{n}") == ("live", "", n)
    for n in cds.BIZ_DATASETS:                               # 业务全景数据集：后端认、模型侧只在本轮有时才追加
        assert ca.INPUT_RE.match(f"live:{n}") and not re.match(PAT, f"live:{n}")
        t = ct._with_datasets(ct.COMPUTE_SCHEMA, [n])
        p2 = t["input_schema"]["properties"]["inputs"]["items"]["pattern"]
        assert re.match(p2, f"live:{n}") and re.match(p2, "live:orders") and re.match(p2, "upload:all")
    assert PAT == ct.COMPUTE_SCHEMA["input_schema"]["properties"]["inputs"]["items"]["pattern"]   # 原对象没被改


def test_工具说明_写了怎么读_写了只给老板经理() -> None:
    d = ct.COMPUTE_SCHEMA["description"]
    assert "live:inventory" in d and "live:prices" in d and "lucia.dataset(" in d and "只有老板和经理能用" in d
    assert '\\"' not in d                                    # 工具描述不用转义引号
    desc = ct.COMPUTE_SCHEMA["input_schema"]["properties"]["inputs"]["description"]
    assert "live:" in desc and "老板和经理" in desc


@pytest.mark.parametrize("role,ok", [("boss", True), ("manager", True), ("staff", False), ("", False)])
async def test_权限照后端原样_只老板经理(monkeypatch: pytest.MonkeyPatch, role: str, ok: bool) -> None:
    async def _build(name: str, eid: object) -> dict:
        rows = [{"product_id": "P9", "category": "受管制品类", "retail_price": 12.0, "wholesale_price": 9.0,
                 "vip_price": 8.0, "factory_price": 5.0}]
        if name == "prices":
            rows, _n = cds.guard_prices(rows, frozenset({"受管制品类"}))
        return {"dataset": name, "as_of": "2026-11-20T09:00:00", "rows": rows, "rx_hidden": 1}
    monkeypatch.setattr(cds, "build", _build)
    user = {"user_id": 3, "enterprise_id": 1, "role": role}
    if not ok:
        with pytest.raises(ca._InputError) as ei:
            await ca.resolve_datasets(user, ["live:prices"])
        assert ei.value.code == "dataset_forbidden"
        return
    got = await ca.resolve_datasets(user, ["live:prices", "live:orders"])
    assert [g["file"] for g in got] == ["dataset_prices.json", "dataset_orders.json"]
    import json
    row = json.loads(got[0]["raw"])["rows"][0]              # 价格红线：受管制品类价格在数据层就是空的
    assert row["retail_price"] is None and row["factory_price"] is None and row["is_prescription"] is True
