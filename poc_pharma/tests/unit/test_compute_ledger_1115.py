# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；复用计算沙箱测试的假环境（fixture 按名字导入会被当成重定义）
"""计算结果写回飞书台账行为锁。

- 先弹确认卡（复用对话控制系统：只认发起人·只执行一次·10 分钟·按钮不经 AI）；Nova / Esther 的 lucia_action 提议不了；
- 只老板 / 经理能确认；只写本企业（托管企业 / 没接飞书 → 不弹卡、如实说）；写进单独的「计算结果·名字」表，不碰业务台账；
- **受管制品类的价格不写**：快照是置空后的，真写之前按此刻名单再扫一遍；名单读不到 → 不写；
- 新表按列推断类型；老表只写已有的文字 / 数字列；每批 500 行。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import compute_api as ca
from poc_pharma import sys_actions_api as sa
from poc_pharma.shared import compute_guard as g
from poc_pharma.shared import compute_ledger as cl
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_compute_sandbox_1107 import (  # noqa: F401
    _R,
    NAMES,
    _live,
    _res,
    _table_bytes,
    env,
    pipeline,
)

BOSS = {"user_id": 7, "enterprise_id": 1, "role": "boss", "name": "老王", "account": "u7"}
SALES = {**BOSS, "user_id": 9, "role": "sales"}


class _R2(_R):
    def __init__(self) -> None:
        super().__init__()
        self.lists: dict[str, list[Any]] = {}

    async def rpush(self, k, v):
        self.lists.setdefault(k, []).append(v)

    async def lrange(self, k, a, b):
        return list(self.lists.get(k, []))


class _FC:
    """假飞书：记下建表与写入。"""

    def __init__(self, tables: dict[str, Any] | None = None, fields: dict[str, Any] | None = None) -> None:
        self.tables = tables or {}
        self.fields = fields or {}
        self.created: list[tuple[str, list[dict[str, Any]]]] = []
        self.writes: list[list[dict[str, Any]]] = []

    async def write_bitable_records(self, app, tid, recs):
        self.writes.append(list(recs))
        return {"code": 0}


@pytest.fixture
def led(monkeypatch):
    r = _R2()

    async def _gr():
        return r
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    monkeypatch.setattr(sa, "_redis", _gr)
    monkeypatch.setattr(cl, "on", lambda eid: True)
    from poc_pharma.feishu import ledger_tables
    from poc_pharma.feishu import workspace as ws
    monkeypatch.setattr(ledger_tables, "write_allowed", lambda eid=None: True)
    monkeypatch.setattr(ws, "ledger_app_token", lambda: "app1")
    fc = _FC()

    async def _list_tables(f, app):
        return [{"name": n, "table_id": t} for n, t in fc.tables.items()]

    async def _create(f, app, name, fields):
        fc.created.append((name, fields))
        fc.tables[name] = "tblNEW"
        return "tblNEW"

    async def _fields(f, app, tid):
        return fc.fields
    monkeypatch.setattr(ledger_tables, "_list_tables", _list_tables)
    monkeypatch.setattr(ledger_tables, "_create_table", _create)
    monkeypatch.setattr(ledger_tables, "_list_fields", _fields)
    import poc_pharma.feishu.client as fcm
    monkeypatch.setattr(fcm, "FeishuClient", lambda **k: fc)
    state: dict[str, Any] = {"names": NAMES}

    async def _names():
        return state["names"]
    monkeypatch.setattr(g, "restricted_names", _names)
    r.kv["sysact:caps:dash:1:7:main"] = "1"
    return {"r": r, "fc": fc, "state": state}


def _gt(rows=None):
    gt, info = g.guard_table({"columns": ["产品", "数量", "金额"],
                              "rows": rows or [["管制品A", 3, 384.0], ["维C", 5, 195.0]], "fmt": "xlsx"}, NAMES)
    return gt, info["cells_hidden"]


def _card(r: _R2) -> dict[str, Any]:
    cid = r.lists["sysact:turn:dash:1:7:main"][-1]
    return json.loads(r.kv[f"sysact:card:{cid}"])


def test_表格里带台账名才算请求_名字要合规():
    tb = json.dumps({"kind": "table", "columns": ["a"], "rows": [[1]], "ledger": {"name": "月度汇总"}}).encode()
    assert cl.ledger_request(tb) == "月度汇总"
    assert cl.ledger_request(_table_bytes(["a"], [[1]])) is None
    bad = json.dumps({"kind": "table", "ledger": {"name": "../../x"}}).encode()
    assert cl.ledger_request(bad) is None


def test_弹确认卡_快照是置空后的_卡片说清写到哪(led):
    gt, hidden = _gt()
    msg = asyncio.run(cl.propose(BOSS, "dash:1:7:main", "月度汇总", gt, hidden))
    assert "确认卡" in msg and "别说已经写好" in msg
    card = _card(led["r"])
    assert card["action"] == cl.ACTION and card["kind"] == "confirm" and card["uid"] == 7
    assert any("计算结果·月度汇总" in x for x in card["lines"]) and any("已置空 1 处" in x for x in card["lines"])
    snap = json.loads(led["r"].kv[f"compute:ledger:{card['params']['snap']}"])
    assert snap["rows"][0] == ["管制品A", 3, None] and "384" not in stable(snap)


def test_不弹卡的几种情况_如实说(led, monkeypatch):
    gt, hidden = _gt()
    assert "老板或经理" in asyncio.run(cl.propose(SALES, "dash:1:9:main", "x", gt, hidden))
    monkeypatch.setattr(cl, "on", lambda eid: False)
    assert "关了" in asyncio.run(cl.propose(BOSS, "dash:1:7:main", "x", gt, hidden))
    monkeypatch.setattr(cl, "on", lambda eid: True)
    from poc_pharma.feishu import ledger_tables
    monkeypatch.setattr(ledger_tables, "write_allowed", lambda eid=None: False)
    assert "没接入飞书台账" in asyncio.run(cl.propose(BOSS, "dash:1:7:main", "x", gt, hidden))
    monkeypatch.setattr(ledger_tables, "write_allowed", lambda eid=None: True)
    big = {"columns": ["a"], "rows": [[i] for i in range(cl.MAX_ROWS + 1)]}
    assert "超过写回台账的上限" in asyncio.run(cl.propose(BOSS, "dash:1:7:main", "x", big, 0))
    led["r"].kv["sysact:caps:dash:1:7:main"] = "0"
    assert "显示不了确认卡" in asyncio.run(cl.propose(BOSS, "dash:1:7:main", "x", gt, hidden))


def test_确认后真写_新表按列推断类型_受管制行金额不写(led):
    gt, hidden = _gt()
    asyncio.run(cl.propose(BOSS, "dash:1:7:main", "月度汇总", gt, hidden))
    card = _card(led["r"])
    res = asyncio.run(cl.write(BOSS, card["params"]))
    fc = led["fc"]
    assert res == {"ok": True, "table": "计算结果·月度汇总", "rows": 2, "created": True}
    name, fields = fc.created[0]
    assert name == "计算结果·月度汇总" and {f["field_name"]: f["type"] for f in fields} == {"产品": 1, "数量": 2, "金额": 2}
    assert fc.writes == [[{"产品": "管制品A", "数量": 3}, {"产品": "维C", "数量": 5, "金额": 195.0}]]
    assert f"compute:ledger:{card['params']['snap']}" not in led["r"].kv                  # 只执行一次


def test_真写之前按此刻名单再扫一遍_名单读不到不写(led):
    gt, hidden = _gt([["新管制品B", 2, 50.0], ["维C", 5, 195.0]])          # 计算时 B 还不是受管制品
    asyncio.run(cl.propose(BOSS, "dash:1:7:main", "汇总", gt, hidden))
    card = _card(led["r"])
    led["state"]["names"] = None
    res = asyncio.run(cl.write(BOSS, card["params"]))
    assert res["ok"] is False and "读不到受管制品名单" in res["error"] and not led["fc"].writes
    led["state"]["names"] = NAMES | {"新管制品B"}                          # 之后被标成受管制品
    res = asyncio.run(cl.write(BOSS, card["params"]))
    assert res["ok"] and led["fc"].writes[0][0] == {"产品": "新管制品B", "数量": 2}


def test_老表追加_只写已有的文字数字列_别人点不了_过期了说清(led):
    led["fc"].tables["计算结果·汇总"] = "tblOLD"
    led["fc"].fields = {"产品": {"type": 1}, "数量": {"type": 2}, "日期": {"type": 5}}
    gt, hidden = g.guard_table({"columns": ["产品", "数量", "日期", "备注"], "rows": [["维C", 5, "2026-01-01", "x"]],
                                "fmt": "xlsx"}, NAMES)[0], 0
    asyncio.run(cl.propose(BOSS, "dash:1:7:main", "汇总", gt, hidden))
    card = _card(led["r"])
    assert asyncio.run(cl.write({**BOSS, "user_id": 8}, card["params"]))["ok"] is False
    res = asyncio.run(cl.write(BOSS, card["params"]))
    assert res["ok"] and res["created"] is False and "日期" in res["note"] and "备注" in res["note"]
    assert led["fc"].writes == [[{"产品": "维C", "数量": 5}]] and not led["fc"].created
    assert "过期" in asyncio.run(cl.write(BOSS, card["params"]))["error"]


def test_分批写_每批500行(led):
    rows = [[f"品{i}", i] for i in range(1200)]
    gt = {"columns": ["产品", "数量"], "rows": rows, "fmt": "xlsx"}
    asyncio.run(cl.propose(BOSS, "dash:1:7:main", "大表", gt, 0))
    res = asyncio.run(cl.write(BOSS, _card(led["r"])["params"]))
    assert res["rows"] == 1200 and [len(w) for w in led["fc"].writes] == [500, 500, 200]


def test_确认接口_只认发起人与老板经理_业务拒绝回400可再点(led, monkeypatch):
    gt, hidden = _gt()
    asyncio.run(cl.propose(BOSS, "dash:1:7:main", "汇总", gt, hidden))
    card = _card(led["r"])
    with pytest.raises(HTTPException) as ei:
        asyncio.run(sa.confirm_card(card["id"], user={**BOSS, "user_id": 8}))
    assert ei.value.status_code == 403
    led["state"]["names"] = None
    with pytest.raises(HTTPException) as ei:
        asyncio.run(sa.confirm_card(card["id"], user=BOSS))
    assert ei.value.status_code == 400 and f"sysact:done:{card['id']}" not in led["r"].kv
    led["state"]["names"] = NAMES
    ok = asyncio.run(sa.confirm_card(card["id"], user=BOSS))
    assert ok["ok"] and ok["result"]["rows"] == 2


def test_确认卡种类_lucia_action提议不了():
    from poc_pharma.shared import sys_action_tool as t
    assert cl.ACTION in sa.COMPUTE_SPECS and cl.ACTION not in sa.SPECS and cl.ACTION not in sa.ARGUS_SPECS
    assert cl.ACTION not in t.LUCIA_ACTION_SCHEMA["input_schema"]["properties"]["action"]["enum"]
    assert sa.COMPUTE_SPECS[cl.ACTION].roles == sa.BIZ


def test_主流程_save_table带台账名_附件照给_对话里弹卡(pipeline, led):
    tb = json.dumps({"kind": "table", "fmt": "xlsx", "columns": ["产品", "数量"], "rows": [["维C", 3]],
                     "ledger": {"name": "月度汇总"}}, ensure_ascii=False).encode()
    pipeline["result"] = _res("ok", [({"name": "汇总.table.json", "kind": "table", "size": len(tb)}, tb)])
    out = asyncio.run(ca.run_compute(ca._Body(chat_id="dash:1:7:main", agent="cockpit", code="import lucia\nprint(1)",
                                              purpose="写回")))
    assert [f["name"] for f in out["files"]] == ["汇总.xlsx"] and any("确认卡" in n for n in out["notes"])
    assert _card(led["r"])["action"] == cl.ACTION


def test_开关与描述():
    from poc_pharma.shared import compute_tool as ct
    from poc_pharma.shared import runtime_flags as rf
    assert cl.FLAG in rf.TOGGLEABLE and cl.FLAG in rf._DEFAULT_ON and sa.FLAG_NAMES["计算结果写回台账"] == cl.FLAG
    assert "ledger=台账名" in ct.COMPUTE_SCHEMA["description"]
