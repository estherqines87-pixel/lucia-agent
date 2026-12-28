# ruff: noqa: N802
"""删账户时他共享给全公司的算法保留：改挂到老板名下继续用；私有的、停用了的照旧随账户删。

- 共享 + 还在用的 → 归到本企业在职老板名下（算法编号、版本、程序指纹都不变）→ 别人用它的定时重算照常取得到程序；
- 私有的 / 停用的 → 删；老板名下已有同名算法 → 转过来的换名字（不撞唯一约束）；
- 找不到老板的那家：共享的先原样留着（不删·每天补删那一趟再试），私有的照删；
- 留痕 `compute_algo_handover` + 告诉那位老板；别的企业的老板不会被挂上；返回值只数删掉的。
"""
from __future__ import annotations

import hashlib
import inspect
from typing import Any

import pytest

from poc_pharma.shared import compute_algos as al
from poc_pharma.shared import compute_runs as cr

CODE = "import lucia\nprint('total', 3)\n"
U = {7: {"user_id": 7, "role": "boss", "enterprise_id": 1}, 8: {"user_id": 8, "role": "manager", "enterprise_id": 1},
     9: {"user_id": 9, "role": "sales", "enterprise_id": 1}, 10: {"user_id": 10, "role": "manager", "enterprise_id": 1},
     12: {"user_id": 12, "role": "boss", "enterprise_id": 2}}


@pytest.fixture
def lib(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    runs, algos = cr.MemBackend(), al.MemBackend()
    algos.bosses = {1: 7, 2: 12}
    monkeypatch.setattr(cr, "_backend", runs)
    monkeypatch.setattr(al, "_backend", algos)
    st: dict[str, Any] = {"runs": runs, "algos": algos, "sent": [], "audit": []}
    import poc_pharma.shared.secretary_outbox as so

    async def _notify(text: str, from_agent: str = "team", eid: Any = None, **kw: Any) -> bool:
        st["sent"].append((text, kw.get("to_uid"), eid))
        return True
    monkeypatch.setattr(so, "notify_secretary", _notify)
    monkeypatch.setattr(al, "_audit", lambda event, **kw: st["audit"].append((event, kw)))
    yield st
    field_crypto._reset_for_test()


async def _save(lib: dict[str, Any], uid: int, name: str, *, share: bool = False, code: str = CODE) -> dict[str, Any]:
    rid = cr.new_run_id()
    row = cr.make_row(run_id=rid, eid=U[uid]["enterprise_id"], uid=uid, agent="cockpit", conv_hash="h", status="ok",
                      purpose="汇总", code=code, code_sha256=hashlib.sha256(code.encode()).hexdigest(),
                      inputs=[], outputs={"source": "code"}, static_hits=[], rx_context=False, names_available=True,
                      res={"rc": 0})
    await lib["runs"].insert(row)
    return await al.save_from_run(U[uid], rid, name, share=share)


async def test_共享的转到老板名下_私有的和停用的照删_编号不变(lib: dict[str, Any]) -> None:
    shared = await _save(lib, 8, "周销售分析", share=True)
    shared2 = await _save(lib, 8, "周销售分析", share=True)            # 同名第二版
    private = await _save(lib, 8, "我自己的草稿")
    stopped = await _save(lib, 8, "停用的共享", share=True)
    assert await al.archive(U[8], stopped["id"]) is True
    other = await _save(lib, 10, "别人的", share=True)
    assert await al.forget_user(8) == 2                              # 只数删掉的：私有 1 + 停用 1
    rows = lib["algos"].rows
    assert set(rows) == {shared["id"], shared2["id"], other["id"]}
    for a in (shared, shared2):
        r = rows[a["id"]]
        assert r["owner_uid"] == 7 and r["scope"] == "company" and r["name"] == "周销售分析"
        assert r["version"] == a["version"] and r["code_sha256"] == hashlib.sha256(CODE.encode()).hexdigest()
    assert rows[other["id"]]["owner_uid"] == 10                      # 别人的不动
    assert private["id"] not in rows and stopped["id"] not in rows
    ev, kw = lib["audit"][-1]
    assert ev == "compute_algo_handover" and kw == {"eid": 1, "from_uid": 8, "to_uid": 7, "count": 2}
    assert len(lib["sent"]) == 1 and lib["sent"][0][1] == 7 and lib["sent"][0][2] == 1 and "2 个算法" in lib["sent"][0][0]
    assert await al.forget_user(8) == 0 and len(lib["sent"]) == 1     # 再跑一遍（每天补删）：什么都不动、不重复通知


async def test_别人用它的定时重算不停_员工照常能用_老板能管(lib: dict[str, Any]) -> None:
    from poc_pharma.shared import compute_schedules as cs
    shared = await _save(lib, 8, "周销售分析", share=True)
    code0, title0, _s = await cs._program(U[10], f"algo:{shared['id']}")
    await al.forget_user(8)
    code1, title1, _s = await cs._program(U[10], f"algo:{shared['id']}")   # 另一位经理的定时重算取程序：编号没变、指纹没变
    assert code1 == code0 == CODE and title1 == title0
    assert (await al.for_run(U[9], shared["id"]))[0] == CODE               # 员工照常用
    assert (await al.code_of(U[7], shared["id"]))["code"] == CODE          # 现在归老板：老板看得到原文、能停用
    assert await al.archive(U[7], shared["id"]) is True
    with pytest.raises(al.AlgoError):
        await al.for_run(U[12], shared["id"])                              # 别的企业照旧看不到


async def test_老板已有同名_转过来的换名字(lib: dict[str, Any]) -> None:
    await _save(lib, 7, "周销售分析")
    a = await _save(lib, 8, "周销售分析", share=True)
    b = await _save(lib, 8, "周销售分析", share=True)
    await al.forget_user(8)
    rows = lib["algos"].rows
    assert rows[a["id"]]["name"] == rows[b["id"]]["name"] == "周销售分析（转入）"       # 同名的几版一起换成同一个名字
    assert (rows[a["id"]]["version"], rows[b["id"]]["version"]) == (1, 2)
    keys = [(r["enterprise_id"], r["owner_uid"], r["name"], r["version"]) for r in rows.values()]
    assert len(keys) == len(set(keys))                                     # 唯一约束（企业 × 归属 × 名字 × 版本）不撞
    long = "名" * al.NAME_MAX
    assert al.handover_name(long, {long}) == "名" * (al.NAME_MAX - 4) + "（转入）"
    assert len(al.handover_name(long, {long})) == al.NAME_MAX
    assert al.handover_name("甲", {"甲", "甲（转入）"}) == "甲（转入2）" and al.handover_name("乙", {"甲"}) == "乙"


async def test_找不到老板_共享的先留着_私有的照删_不挂到别家老板(lib: dict[str, Any]) -> None:
    lib["algos"].bosses = {2: 12}                                          # 企业 1 此刻没有在职老板
    shared = await _save(lib, 8, "周销售分析", share=True)
    await _save(lib, 8, "草稿")
    assert await al.forget_user(8) == 1
    r = lib["algos"].rows[shared["id"]]
    assert r["owner_uid"] == 8 and r["enterprise_id"] == 1 and lib["sent"] == []     # 原样留着·没挂到企业 2 的老板
    lib["algos"].bosses[1] = 7                                             # 之后有老板了：补删那一趟转过去
    assert await al.forget_user(8) == 0 and lib["algos"].rows[shared["id"]]["owner_uid"] == 7


async def test_通知送不到不影响转移(lib: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.shared.secretary_outbox as so

    async def _boom(*a: Any, **k: Any) -> bool:
        raise RuntimeError("down")
    monkeypatch.setattr(so, "notify_secretary", _boom)
    shared = await _save(lib, 8, "周销售分析", share=True)
    assert await al.forget_user(8) == 0 and lib["algos"].rows[shared["id"]]["owner_uid"] == 7


def test_真库那一份_同一个事务_只挂在职老板_不是本人() -> None:
    src = inspect.getsource(al._PgBackend.handover_user)
    assert "async with conn.transaction():" in src and "FOR UPDATE" in src
    assert "scope='company' AND archived_at IS NULL" in src
    assert "role='boss'" in src and "COALESCE(status, 'active')='active'" in src and "user_id <> $2" in src
    assert "enterprise_id IS NOT DISTINCT FROM $1" in src                  # 老板按算法所在企业找
    assert src.index("UPDATE compute_algos SET owner_uid") < src.index("DELETE FROM compute_algos WHERE owner_uid=$1")
    life = inspect.getsource(__import__("poc_pharma.shared.account_lifecycle", fromlist=["x"]))
    assert "compute_algos.forget_user(uid)" in life and '("compute", "compute_algos", "forget_user")' in life
