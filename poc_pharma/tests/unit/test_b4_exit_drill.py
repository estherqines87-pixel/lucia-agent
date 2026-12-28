"""客户退订演练。

锁住：① 完整演练只对演示企业（真实企业 403·一行不删）；② 导出调的是「数据一键导出」同一个函数、清点后临时文件删掉；
③ 删完核对一行不剩才算通过；④ 演练完重建老板账号 + 重新灌数据；⑤ 真实企业只出删除预演、绝不删；⑥ 每次记演练记录；⑦ 权限。"""
from __future__ import annotations

import inspect
import zipfile
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import drill_runs, exit_drill


class _Tx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *a: Any) -> bool:
        return False


class World:
    def __init__(self) -> None:
        self.rows = {"products": 8, "orders": 30, "app_users": 1, "kb_chunks": 3}
        self.demo = {901}
        self.sql: list[str] = []

    def transaction(self) -> _Tx:
        return _Tx()

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        if "information_schema" in sql:
            return [{"table_name": t, "column_name": "chat_id" if t == "kb_chunks" else "enterprise_id"}
                    for t in (*self.rows, "points_ledger")]
        return []

    async def fetchval(self, sql: str, *a: Any) -> Any:
        if "FROM demo_enterprises" in sql:
            return 1 if int(a[0]) in self.demo else None
        if sql.startswith("SELECT count(*)"):
            return self.rows.get(sql.split('"')[1], 0)
        return None

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        if "FROM app_users" in sql:
            return {"user_id": 5, "account": "x"}
        if "INSERT INTO app_users" in sql:
            return {"user_id": 6}
        return None

    async def execute(self, sql: str, *a: Any) -> str:
        self.sql.append(sql)
        if sql.startswith("DELETE FROM"):
            t = sql.split('"')[1]
            n = self.rows.pop(t, 0)
            return f"DELETE {n}"
        return "OK"


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    w = World()

    class _Ctx:
        async def __aenter__(self) -> World:
            return w

        async def __aexit__(self, *a: Any) -> bool:
            return False
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", lambda: _Ctx())
    zp = tmp_path / "exp.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("README.txt", "x")
        z.writestr("知识库/原件/a.pdf", b"%PDF")
        z.writestr("自动记忆.json", "[]")
    calls: list[dict[str, Any]] = []

    class _Resp:
        path = str(zp)

    async def _export(user: dict[str, Any]) -> Any:
        calls.append(user)
        return _Resp()
    monkeypatch.setattr("poc_pharma.dashboard_api.export_all_data", _export)
    return {"w": w, "zip": zp, "calls": calls}


async def test_完整演练_导出_真删_核对_重建(world: dict[str, Any]) -> None:
    r = await exit_drill.rehearse(901, by="vendor")
    assert r["status"] == "passed", r
    steps = {s["step"]: s for s in r["steps"]}
    assert steps["export"]["ok"] and steps["export"]["files"] == 3 and steps["export"]["sections"]["知识库"] == 1
    assert world["calls"][0]["enterprise_id"] == 901 and world["calls"][0]["role"] == "boss"   # 同一个导出函数·演示企业老板身份
    assert not world["zip"].exists()                                                        # 临时导出包清点后删掉
    assert steps["verify"]["ok"] and steps["verify"]["residual"] == []
    assert steps["reseed"]["ok"] and r["boss_account"].endswith("@demo.invalid") and r["boss_password"]
    assert any(t["table"] == "points_ledger" for t in r["retained"])
    runs = await drill_runs.list_runs(901, "exit")
    assert runs and runs[0]["status"] == "passed" and "boss_password" not in str(runs[0])


async def test_真实企业_完整演练被拒_一行不删(world: dict[str, Any]) -> None:
    from poc_pharma.shared import enterprise_wipe
    with pytest.raises(enterprise_wipe.NotDemoError):
        await exit_drill.rehearse(1)
    assert not any(s.startswith("DELETE") for s in world["w"].sql) and world["calls"] == []


async def test_真实企业_删除预演只读(world: dict[str, Any]) -> None:
    r = await exit_drill.plan_only(1, by="boss")
    assert r["mode"] == "plan" and r["rows"] == 42 and "不会删除" in r["note"]
    assert not any(s.startswith("DELETE") for s in world["w"].sql)
    assert (await drill_runs.list_runs(1, "exit"))[0]["summary"]["mode"] == "plan"


def test_迁移_schema_代码自愈同一份() -> None:
    pkg = Path(__file__).resolve().parents[2]
    mig = (pkg / "db/migrations/0060_drill_runs.sql").read_text(encoding="utf-8")
    sch = (pkg / "db/schema.sql").read_text(encoding="utf-8")
    for col in ("kind", "summary", "created_by"):
        assert col in mig and col in sch and col in drill_runs.DDL[0]
    assert "ddl_guard.run(conn, DDL" in inspect.getsource(drill_runs._PgBackend._ensure)
