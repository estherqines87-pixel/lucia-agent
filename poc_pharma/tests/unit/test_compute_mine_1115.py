# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""员工看自己的计算记录（原来只有老板能看）。

- 每个人只看自己的（企业号 + 账号都对上）；别人的、别的企业的看不到；不含程序原文；
- 看自己那次的程序原文要再验身；不是本人的一律「不在了」（不说是别人的）；没钥匙没存原文 → 410；
- 老板在安全值守页照旧看全企业的；我的计算记录里也能「存进算法库」（同一个保存接口·只认本人成功的那次）。
"""
from __future__ import annotations

import asyncio
import hashlib
import pathlib

import pytest
from fastapi import HTTPException

from poc_pharma import compute_lib_api as api
from poc_pharma.shared import compute_runs as cr

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


@pytest.fixture
def runs(monkeypatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    be = cr.MemBackend()
    monkeypatch.setattr(cr, "_backend", be)
    from poc_pharma.shared import compute_guard as g

    async def _names() -> set[str]:
        return {"管制品A"}
    # 受管制名单用替身（原来非老板那几条会去连本机库、读不到 = 从严 → 用途里的数字被隐藏）
    monkeypatch.setattr(g, "restricted_names", _names)
    ids = {}
    for uid, eid, code in ((9, 1, "print('nine')"), (8, 1, "print('eight')"), (9, 2, "print('other ent')")):
        rid = cr.new_run_id()
        asyncio.run(be.insert(cr.make_row(run_id=rid, eid=eid, uid=uid, agent="cockpit", conv_hash="h", status="ok",
                                          purpose=f"用途{uid}", code=code, code_sha256=hashlib.sha256(code.encode()).hexdigest(),
                                          inputs=[], outputs={"source": "code", "points": 0}, static_hits=[], rx_context=False,
                                          names_available=True, res={"rc": 0, "wall_s": 1.5, "cpu_s": 0.8})))
        ids[(uid, eid)] = rid
    return {"be": be, "ids": ids}


def test_只看自己的_别人和别的企业看不到_不含原文(runs):
    mine = asyncio.run(api.compute_runs_mine(50, {"user_id": 9, "role": "sales", "enterprise_id": 1}))
    assert [x["run_id"] for x in mine["items"]] == [runs["ids"][(9, 1)]]
    assert "code" not in mine["items"][0] and mine["items"][0]["purpose"] == "用途9" and mine["items"][0]["wall_ms"] == 1500
    assert mine["retention_days"] == 30
    boss = asyncio.run(api.compute_runs_mine(50, {"user_id": 7, "role": "boss", "enterprise_id": 1}))
    assert boss["items"] == []                                                    # 「我的」对老板也只是他自己的
    with pytest.raises(HTTPException) as ei:
        asyncio.run(api.compute_runs_mine(50, {"role": "boss", "enterprise_id": 1, "legacy": True}))
    assert ei.value.status_code == 403


def test_看自己的原文_别人的一律不在了(runs):
    me = {"user_id": 9, "role": "sales", "enterprise_id": 1, "reauth_at": 9e12}
    got = asyncio.run(api.compute_runs_mine_code(runs["ids"][(9, 1)], me))
    assert got["code"] == "print('nine')"
    for rid in (runs["ids"][(8, 1)], runs["ids"][(9, 2)], "c_" + "0" * 20, "../etc"):
        with pytest.raises(HTTPException) as ei:
            asyncio.run(api.compute_runs_mine_code(rid, me))
        assert ei.value.status_code == 404 and "别人" not in str(ei.value.detail)


def test_没钥匙没存原文_说清楚(runs, monkeypatch):
    from poc_pharma.shared import field_crypto
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    field_crypto._reset_for_test()
    rid = cr.new_run_id()
    asyncio.run(runs["be"].insert(cr.make_row(run_id=rid, eid=1, uid=9, agent="cockpit", conv_hash="h", status="ok",
                                              purpose="p", code="print(1)", code_sha256="x", inputs=[], outputs={},
                                              static_hits=[], rx_context=False, names_available=True, res={})))
    with pytest.raises(HTTPException) as ei:
        asyncio.run(api.compute_runs_mine_code(rid, {"user_id": 9, "role": "sales", "enterprise_id": 1}))
    assert ei.value.status_code == 410


def test_接口_看原文要再验身_界面两种模式同一个组件():
    src = (PKG / "compute_lib_api.py").read_text(encoding="utf-8")
    assert "async def compute_runs_mine(limit: int = 50, user: dict[str, Any] = Depends(current_user))" in src
    assert "async def compute_runs_mine_code(run_id: str, user: dict[str, Any] = Depends(_user_stepup))" in src
    fe = (ROOT / "frontend/src/ComputeRuns.tsx").read_text(encoding="utf-8")
    assert "mine ? await api.computeRunsMine(50) : await api.argusComputeRuns(50)" in fe
    assert "mine ? await api.computeRunCodeMine(r.run_id) : await api.argusComputeCode(r.run_id)" in fe
    assert "api.computeAlgoSave(r.run_id, algoName.trim())" in fe and "window.prompt" not in fe and "prompt(" not in fe
    hub = (ROOT / "frontend/src/ComputeHub.tsx").read_text(encoding="utf-8")
    assert '<ComputeRuns demo={demo} notify={notify} mine />' in hub
    apits = (ROOT / "frontend/src/api.ts").read_text(encoding="utf-8")
    assert "withReauth(() => req(`/api/dashboard/compute/runs/mine/${encodeURIComponent(runId)}/code`" in apits
