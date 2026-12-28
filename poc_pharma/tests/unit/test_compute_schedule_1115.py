# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""定时重算（含系统数据集 live:…）。

- 时间：每天 / 每周 / 每月（没有 31 号的月份取最后一天）·一定在「之后」；
- 创建＝确认并锁定程序指纹：只有老板 / 经理、只认能用的算法 / 模板、输入只许系统数据集、开关关着不让建、每人 10 个；
- 每次跑按发起人身份重新判：停用 → 暂停并告诉老板；不是老板经理了 / 能力被收回 / 算法停用 / 程序变了 → 暂停并告诉本人；
  开关关着只跳过不暂停；连续 3 次没算成 → 暂停；成功 → 文件存进本人的加密生成文件库、通知中心点名给本人；
- 数据集：经营数据只给老板经理；受管制品类价格在数据层就是空的（价格红线回归）；对话里 live: 输入的文件名与读法；
- 不调 AI；三保险（0038）；删账户连带删；开关进白名单出厂开。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import pathlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from poc_pharma import compute_api as ca
from poc_pharma.shared import compute_algos as al
from poc_pharma.shared import compute_datasets as cds
from poc_pharma.shared import compute_schedules as cs
from poc_pharma.shared import compute_templates as ctpl
from poc_pharma.tests.unit.compute_fakes_b3 import (  # noqa: F401
    cenv,
    cpipe,
    go,
    real_agent,
    res,
    table_bytes,
)

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
BOSS = {"user_id": 7, "role": "boss", "enterprise_id": 1, "status": "active", "name": "王总"}
MGR = {"user_id": 8, "role": "manager", "enterprise_id": 1, "status": "active", "name": "李经理"}
SALES = {"user_id": 9, "role": "sales", "enterprise_id": 1, "status": "active"}


# ═══════════════ 时间 ═══════════════
def test_下一次时间_每天每周每月_一定在之后(monkeypatch):
    from datetime import timezone

    from poc_pharma.shared import clock
    monkeypatch.setattr(clock, "tz", lambda: timezone(timedelta(hours=8)))
    after = datetime(2026, 11, 15, 6, 30, tzinfo=timezone(timedelta(hours=8)))       # 周日 06:30
    assert cs.next_run("daily", 7, None, None, after) == datetime(2026, 11, 14, 23, 0, tzinfo=UTC)
    assert cs.next_run("daily", 6, None, None, after) == datetime(2026, 11, 15, 22, 0, tzinfo=UTC)     # 今天 6 点已过 → 明天
    assert cs.next_run("weekly", 7, 0, None, after) == datetime(2026, 11, 15, 23, 0, tzinfo=UTC)       # 下周一 07:00
    assert cs.next_run("monthly", 7, None, 31, after) == datetime(2026, 11, 29, 23, 0, tzinfo=UTC)     # 11 月没 31 号 → 30 号
    feb = datetime(2027, 2, 1, 8, tzinfo=timezone(timedelta(hours=8)))
    assert cs.next_run("monthly", 7, None, 31, feb).day == 27                                          # 2/28 07:00 本地 = 2/27 23:00 UTC


# ═══════════════ 夹具 ═══════════════
@pytest.fixture
def sched(cpipe, monkeypatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto, secretary_outbox, upload_vault
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    be, algos = cs.MemBackend(), al.MemBackend()
    monkeypatch.setattr(cs, "_backend", be)
    monkeypatch.setattr(al, "_backend", algos)
    monkeypatch.setattr(cs, "enabled", lambda eid: True)
    owners = {7: dict(BOSS), 8: dict(MGR), 9: dict(SALES)}

    async def _owner(r):
        return owners.get(int(r["owner_uid"]))
    monkeypatch.setattr(cs, "_owner", _owner)
    built: list[str] = []

    async def _build(name, eid):
        built.append(name)
        rows = cpipe.get("dataset_rows", [{"区域": "东", "金额": 100}, {"区域": "西", "金额": 50}])
        return {"dataset": name, "as_of": "2026-11-15T07:00:00", "rows": rows, "rx_hidden": 0}
    monkeypatch.setattr(cds, "build", _build)
    stored: list[tuple[str, int]] = []

    async def _store_output(user, filename, mime, raw, conv):
        stored.append((filename, int(user["user_id"])))
        return {"id": "o" * 32, "name": filename, "mime": mime, "size": len(raw), "days": 90}
    monkeypatch.setattr(upload_vault, "store_output", _store_output)
    notes: list[dict[str, Any]] = []

    async def _notify(text, from_agent="team", eid=None, **kw):
        notes.append({"text": text, "from": from_agent, **kw})
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)

    async def _names():
        return {"管制品A"}
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _names)
    return {"be": be, "algos": algos, "owners": owners, "built": built, "stored": stored, "notes": notes, "pipe": cpipe}


def _algo(sched, uid=8, code="import lucia\nprint(len(lucia.dataset('orders')['rows']))\n", **kw) -> str:
    from poc_pharma.shared import compute_runs as cr
    rid = cr.new_run_id()
    row = cr.make_row(run_id=rid, eid=1, uid=uid, agent="cockpit", conv_hash="h", status="ok", purpose="周报", code=code,
                      code_sha256=hashlib.sha256(code.encode()).hexdigest(), inputs=[], outputs={"source": "code"},
                      static_hits=[], rx_context=False, names_available=True, res={"rc": 0})
    asyncio.run(sched["pipe"]["env"]["mem"].insert(row))
    return asyncio.run(al.save_from_run(sched["owners"][uid] | {"enterprise_id": 1}, rid, kw.get("name", "周报"),
                                        share=kw.get("share", False)))["id"]


def _create(user, **kw):
    args = {"name": "每周销售", "program": "tpl:pareto", "inputs": ["live:orders"], "cadence": "weekly", "hour": 7,
            "weekday": 0} | kw
    return asyncio.run(cs.create(user, **args))


# ═══════════════ 创建 ═══════════════
def test_创建_锁定程序指纹_只有老板经理_输入只许系统数据集(sched):
    s = _create(MGR)
    row = sched["be"].rows[s["id"]]
    assert row["code_sha256"] == ctpl.sha("pareto") and row["status"] == "active" and s["fingerprint"] == ctpl.sha("pareto")[:12]
    with pytest.raises(cs.ScheduleError) as ei:
        _create(SALES)
    assert ei.value.code == "forbidden"
    for bad in (["upload:latest"], ["data:1"], ["snapshot:2026-10-31:orders"], []):
        with pytest.raises(cs.ScheduleError) as ei:
            _create(MGR, inputs=bad)
        assert ei.value.code == "bad_inputs", bad
    assert _create(MGR, inputs=["snapshot:latest:inventory"], name="快照")["inputs"] == ["snapshot:latest:inventory"]
    for prog, code in (("shell:x", "bad_program"), ("algo:a_ffffffffffffffff", "program_not_found")):
        with pytest.raises(cs.ScheduleError) as ei:
            _create(MGR, program=prog)
        assert ei.value.code == code


def test_创建_开关关着不让建_每人10个(sched, monkeypatch):
    monkeypatch.setattr(cs, "enabled", lambda eid: False)
    with pytest.raises(cs.ScheduleError) as ei:
        _create(MGR)
    assert ei.value.code == "disabled"
    monkeypatch.setattr(cs, "enabled", lambda eid: True)
    monkeypatch.setattr(cs, "MAX_PER_USER", 2)
    _create(MGR, name="a")
    _create(MGR, name="b")
    with pytest.raises(cs.ScheduleError) as ei:
        _create(MGR, name="c")
    assert ei.value.code == "too_many"


def test_列表_老板看全企业_经理看自己的(sched):
    _create(MGR, name="经理的")
    _create(BOSS, name="老板的")
    assert {x["name"] for x in asyncio.run(cs.list_for(BOSS))} == {"经理的", "老板的"}
    assert {x["name"] for x in asyncio.run(cs.list_for(MGR))} == {"经理的"}


# ═══════════════ 跑一次 ═══════════════
def _table_res(rows):
    tb = table_bytes(["区域", "金额"], rows)
    return res("ok", [({"name": "按区域.table.json", "kind": "table", "size": len(tb)}, tb)])


def test_跑一次_按发起人身份_文件存本人库_通知点名给本人_不调AI(sched, monkeypatch):
    s = _create(MGR)
    sched["pipe"]["result"] = _table_res([["东", 100], ["西", 50]])
    called = []
    monkeypatch.setattr("poc_pharma.shared.llm_client.get_client", lambda *a, **k: called.append(1), raising=False)
    st = asyncio.run(cs.run_one(sched["be"].rows[s["id"]]))
    assert st == "ok" and not called
    job = sched["pipe"]["jobs"][-1]
    assert job["code"] == ctpl.code("pareto").encode()
    names = [n for n, _b in job["inputs"]]
    assert names == ["dataset_orders.json", "_lucia_params.json"]
    row = sched["be"].rows[s["id"]]
    assert row["last_status"] == "ok" and row["last_files"][0]["name"] == "按区域.xlsx" and row["fail_count"] == 0
    assert sched["stored"] == [("按区域.xlsx", 8)]
    n = sched["notes"][-1]
    assert n["to_uid"] == 8 and n["from"] == "compute" and "「每周销售」算好了" in n["text"]
    assert "合计自检" in row["last_summary"]                      # 系统数据对得上（数据集也是系统数据）
    assert run_meta_ok(sched)
    run = [r for r in sched["pipe"]["env"]["mem"].rows.values() if r["outputs"].get("sched_id")][0]
    assert run["outputs"]["sched_id"] == s["id"] and run["user_id"] == 8


@pytest.mark.parametrize("change,reason,to_boss", [
    ("disabled", "已停用", True), ("demoted", "不是老板 / 经理", False), ("nocap", "能力被收回", False),
])
def test_身份变了就暂停并通知(sched, monkeypatch, change, reason, to_boss):
    s = _create(MGR)
    if change == "disabled":
        sched["owners"][8]["status"] = "disabled"
    elif change == "demoted":
        sched["owners"][8]["role"] = "sales"
    else:
        sched["pipe"]["env"]["caps"][(1, "role:manager")] = False
    st = asyncio.run(cs.run_one(sched["be"].rows[s["id"]]))
    row = sched["be"].rows[s["id"]]
    assert st == "paused" and row["status"] == "paused" and reason in row["paused_reason"]
    n = sched["notes"][-1]
    assert (n.get("audience") == "boss") is to_boss and (n.get("to_uid") == 8) is (not to_boss)
    assert not sched["pipe"]["jobs"]


def test_开关关着只跳过不暂停(sched, monkeypatch):
    s = _create(MGR)
    monkeypatch.setattr(cs, "enabled", lambda eid: False)
    assert asyncio.run(cs.run_one(sched["be"].rows[s["id"]])) == "skipped"
    assert sched["be"].rows[s["id"]]["status"] == "active" and not sched["pipe"]["jobs"]


def test_算法停用或程序变了就暂停(sched):
    aid = _algo(sched)
    s = _create(MGR, program=f"algo:{aid}")
    asyncio.run(al.archive(MGR, aid))
    assert asyncio.run(cs.run_one(sched["be"].rows[s["id"]])) == "paused"
    s2 = _create(MGR, name="模板的")
    sched["be"].rows[s2["id"]]["code_sha256"] = "0" * 64                   # 模拟模板升级后指纹对不上
    assert asyncio.run(cs.run_one(sched["be"].rows[s2["id"]])) == "paused"
    assert "不一样了" in sched["be"].rows[s2["id"]]["paused_reason"]
    with pytest.raises(cs.ScheduleError) as ei:                              # 恢复也不行：要重新建
        asyncio.run(cs.set_status(MGR, s2["id"], "resume"))
    assert ei.value.code == "program_changed"


def test_连续3次没算成就暂停(sched):
    s = _create(MGR)
    sched["pipe"]["result"] = res("Traceback\nKeyError: 'x'", rc=1)
    for i in range(3):
        st = asyncio.run(cs.run_one(sched["be"].rows[s["id"]]))
    assert st == "paused" and sched["be"].rows[s["id"]]["fail_count"] == 3
    assert "连续 3 次没算成" in sched["notes"][-1]["text"]


def test_受管制品涉及时通知里不带数字(sched):
    s = _create(MGR)
    sched["pipe"]["dataset_rows"] = [{"产品": "管制品A", "金额": 100}]
    sched["pipe"]["result"] = res("管制品A 合计 100 元")
    assert asyncio.run(cs.run_one(sched["be"].rows[s["id"]])) == "ok"
    t = sched["notes"][-1]["text"]
    assert "已依规隐藏" in t and "100" not in t


def test_到点才跑_跑完推到下一次_暂停删除恢复(sched):
    s = _create(MGR)
    sched["pipe"]["result"] = res("ok")
    row = sched["be"].rows[s["id"]]
    row["next_run_at"] = datetime.now(UTC) - timedelta(minutes=1)
    assert asyncio.run(cs.tick()) == 1 and row["next_run_at"] > datetime.now(UTC)
    assert asyncio.run(cs.tick()) == 0
    assert asyncio.run(cs.set_status(MGR, s["id"], "pause")) and row["status"] == "paused"
    assert asyncio.run(cs.set_status(SALES, s["id"], "pause")) is False
    assert asyncio.run(cs.set_status(MGR, s["id"], "resume")) and row["status"] == "active"
    with pytest.raises(cs.ScheduleError):                                    # 老板能暂停 / 删除，恢复只认本人
        asyncio.run(cs.set_status(BOSS, s["id"], "pause")) and asyncio.run(cs.set_status(BOSS, s["id"], "resume"))
    assert asyncio.run(cs.set_status(BOSS, s["id"], "delete")) and row["status"] == "stopped"
    assert asyncio.run(cs.list_for(BOSS)) == []


# ═══════════════ 数据集 ═══════════════
def test_价格红线_价格数据集里受管制品类一律空价并打标_名单读不到全部置空():
    rows = [{"product_id": "P1", "category": "受管制品类", "wholesale_price": 10.0, "retail_price": 12.0, "vip_price": 9.0,
             "factory_price": 6.0},
            {"product_id": "P2", "category": "保健品", "wholesale_price": 5.0, "retail_price": 6.0, "vip_price": 4.0,
             "factory_price": 3.0}]
    out, n = cds.guard_prices([dict(r) for r in rows], frozenset({"受管制品类"}))
    assert n == 1 and all(out[0][c] is None for c in cds._PRICE_COLS) and out[0]["is_prescription"] is True
    assert out[0]["compliance_note"] and out[1]["retail_price"] == 6.0 and "is_prescription" not in out[1]
    out, n = cds.guard_prices([dict(r) for r in rows], None)
    assert n == 2 and all(r[c] is None for r in out for c in cds._PRICE_COLS)


def test_价格红线_价格数据集进计算_带标记出口接管(cpipe, monkeypatch):
    async def _build(name, eid):
        rows, _n = cds.guard_prices([{"product_id": "P1", "product_name": "管制品A", "category": "受管制品类",
                                      "retail_price": 12.0}], frozenset({"受管制品类"}))
        return {"dataset": name, "as_of": "x", "rows": rows, "rx_hidden": 1}
    monkeypatch.setattr(cds, "build", _build)
    cpipe["result"] = res("done")
    out = go(code="import lucia\nprint(lucia.dataset('prices'))", inputs=["live:prices"])
    assert out["ok"] and out["is_prescription"] is True
    sent = json.loads(cpipe["jobs"][-1]["inputs"][0][1])
    assert sent["rows"][0]["retail_price"] is None


def test_对话里用数据集_只给老板经理_文件名固定(cpipe, monkeypatch):
    async def _build(name, eid):
        return {"dataset": name, "as_of": "x", "rows": [{"a": 1}], "rx_hidden": 0}
    monkeypatch.setattr(cds, "build", _build)
    cpipe["result"] = res("ok")
    cpipe["env"]["caps"][(1, "user:9")] = True
    bad = go("dash:1:9:main", code="import lucia\nprint(1)", inputs=["live:orders"])
    assert bad["ok"] is False and bad["code"] == "dataset_forbidden"
    ok = go("dash:1:8:main", code="import lucia\nprint(1)", inputs=["live:orders", "live:inventory"])
    assert ok["ok"] and [n for n, _b in cpipe["jobs"][-1]["inputs"]] == ["dataset_orders.json", "dataset_inventory.json"]
    assert go(code="import lucia\nprint(1)", inputs=["live:salaries"])["code"] == "bad_input"


def test_真作业代理_lucia读数据集_上传清单不混进数据集(real_agent):
    payload = json.dumps({"dataset": "orders", "rows": [{"a": 1}, {"a": 2}]}).encode()
    r = real_agent.run("import lucia\nprint(len(lucia.dataset('orders')['rows']))\nprint(lucia.uploads())\n",
                       [("dataset_orders.json", payload), ("a.csv", b"x\n1\n")])
    lines = r.header["stdout"].splitlines()
    assert lines[0] == "2" and "a.csv" in lines[1] and "dataset_orders" not in lines[1]
    r = real_agent.run(ctpl.code("pareto"), [("dataset_orders.json", json.dumps(
        {"rows": [{"产品": "甲", "金额": 3}, {"产品": "乙", "金额": 1}]}, ensure_ascii=False).encode()),
        ("_lucia_params.json", b'{"_lang":"zh"}')])
    assert r.header["rc"] == 0, r.header["stdout"]


# ═══════════════ 接线 ═══════════════
def test_接口_创建与恢复要再验身_员工拿不到():
    src = (PKG / "compute_lib_api.py").read_text(encoding="utf-8")
    assert "async def compute_schedules_create(body: ScheduleBody, user: dict[str, Any] = Depends(_user_stepup))" in src
    assert "async def compute_schedules_resume(sid: str, user: dict[str, Any] = Depends(_user_stepup))" in src
    assert src.index('"/api/dashboard/compute/schedules/{sid}/resume"') < src.index('"/api/dashboard/compute/schedules/{sid}/{action}"')


def test_开关出厂开_删账户连带删_main循环():
    from poc_pharma.shared import runtime_flags
    assert "FF_COMPUTE_SCHEDULE" in runtime_flags.TOGGLEABLE and "FF_COMPUTE_SCHEDULE" in runtime_flags._DEFAULT_ON
    src = (PKG / "shared/account_lifecycle.py").read_text(encoding="utf-8")
    assert "compute_schedules.forget_user(uid)" in src and '("compute", "compute_schedules", "forget_user")' in src
    assert "compute_schedules as _csch" in (PKG / "main.py").read_text(encoding="utf-8")


def run_meta_ok(sched) -> bool:
    """出了表格的那次运行，来源 / 定时编号 / 说明照样记进运行记录（曾被表格文件元数据的同名变量冲掉）。"""
    run = [r for r in sched["pipe"]["env"]["mem"].rows.values() if r["outputs"].get("sched_id")][0]
    return run["outputs"]["source"] == "tpl:pareto" and run["outputs"]["explain"].startswith("怎么算的：按")


def test_ca引用():
    assert ca.INPUT_RE.match("live:orders") and not ca.INPUT_RE.match("live:salary")
