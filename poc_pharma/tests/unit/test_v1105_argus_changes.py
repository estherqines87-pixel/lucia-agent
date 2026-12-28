# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么（与 pyproject 里同类测试文件同口径）
"""Argus · 安全设置被改动（A）+ 审计链自检（C）+ 敏感资料没标机密（E）。

每项检查：命中 / 不命中 / 恢复；改动人写姓名不写账号原文；第一次只记水位不翻旧账；中央多租户只看本企业；
外来文字（文件名）一律包成「原文：「…」」；客户机上的个人信息扫描规则与安全巡检那份逐例一致。
测试数据全部在这里构造（假缓存库 + 假数据库连接），不碰任何真实企业。
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from poc_pharma.shared import argus, argus_changes, argus_kbscan
from poc_pharma.tests.unit.argus_fakes import FakeConn, FakeRedis, patch_db, patch_redis

PEOPLE = [
    {"user_id": 1, "account": "13900000001", "name": "王总", "role": "boss", "status": "active", "oid": "ou_boss",
     "enterprise_id": 7},
    {"user_id": 2, "account": "lisi@corp.example", "name": "李四", "role": "sales", "status": "active", "oid": "",
     "enterprise_id": 7},
    {"user_id": 3, "account": "13900000003", "name": "", "role": "default", "status": "active", "oid": "",
     "enterprise_id": 7},
]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def _own() -> int:
        return 7
    monkeypatch.setattr(tenant, "own_eid", _own)
    r = patch_redis(monkeypatch, FakeRedis())
    pushes: list[tuple[str, bool]] = []

    async def _push(ctx: Any, rec: dict[str, Any], *, recovered: bool = False) -> bool:
        pushes.append((argus.push_text(rec, recovered=recovered), recovered))
        return True
    monkeypatch.setattr(argus, "_push", _push)
    state: dict[str, Any] = {"people": [dict(p) for p in PEOPLE], "cap": [], "audit": [], "cap_fail": "",
                             "chunks": []}

    def h(sql: str, args: tuple[Any, ...]) -> Any:
        if "FROM app_users" in sql:
            return [dict(p) for p in state["people"]]
        if "FROM capability_policy" in sql:
            if state["cap_fail"]:
                raise RuntimeError(state["cap_fail"])
            return list(state["cap"])
        if "FROM audit_log" in sql:
            return list(state["audit"])
        if "FROM kb_chunks" in sql:
            return list(state["chunks"])
        return []
    conn = FakeConn(h)
    patch_db(monkeypatch, conn)
    argus.load_checks()
    return {"r": r, "pushes": pushes, "state": state, "conn": conn}


def _round(code: str, eid: Any = None) -> dict[str, Any]:
    return asyncio.run(argus.run_round(eid, force=True, only=(code,)))


def _open(eid: Any = None) -> list[dict[str, Any]]:
    return asyncio.run(argus.open_findings(eid))


def _now_iso(delta_s: int = 0) -> str:
    return (datetime.now(UTC) + timedelta(seconds=delta_s)).isoformat(timespec="seconds")


# ── A·1 安全开关 ─────────────────────────────────────────────────────────────
def _flags(monkeypatch: pytest.MonkeyPatch, entries: list[dict[str, Any]], on: dict[str, bool]) -> None:
    from poc_pharma.shared import runtime_flags

    async def _log(limit: int = 50, eid: Any = None) -> list[dict[str, Any]]:
        return [dict(e) for e in entries if e.get("eid") == eid]
    monkeypatch.setattr(runtime_flags, "flag_log", _log)
    monkeypatch.setattr(runtime_flags, "is_on_for", lambda eid, name, default=None: on.get(name, True))


def test_开关第一次只记水位_之后关掉立即报_写姓名不写账号(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [{"ts": _now_iso(-3600), "name": "FF_RBAC", "eid": None, "old": True, "new": False, "by": "13900000001"}]
    on = {"FF_RBAC": False}
    _flags(monkeypatch, entries, on)
    _round("chg.flags")
    assert _open() == []                                  # 旧账不翻
    entries.append({"ts": _now_iso(5), "name": "FF_REVIEWER", "eid": None, "old": None, "new": False,
                    "by": "lisi@corp.example"})
    on["FF_REVIEWER"] = False
    _round("chg.flags")
    op = _open()
    assert len(op) == 1 and op[0]["severity"] == "high" and op[0]["title"] == argus_changes.T_FLAG_OFF
    assert "李四" in op[0]["detail"] and "输出审查" in op[0]["detail"]
    assert "lisi@corp.example" not in op[0]["detail"] and op[0]["key"].startswith("chg.flag:FF_REVIEWER:")
    assert env["pushes"] and env["pushes"][-1][1] is False
    # 再跑一轮：同一件事不再推
    n = len(env["pushes"])
    _round("chg.flags")
    assert len(env["pushes"]) == n
    # 重新打开 → 恢复（推一句已恢复）
    on["FF_REVIEWER"] = True
    _round("chg.flags")
    assert _open() == [] and env["pushes"][-1] == (f"已恢复：{argus_changes.T_FLAG_OFF}", True)


def test_开关打开或本来就关不报_联网查询关掉只记一笔(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [{"ts": _now_iso(-10), "name": "FF_RBAC", "eid": None, "old": True, "new": True, "by": "x"}]
    _flags(monkeypatch, entries, {"FF_WEB_LOOKUP": False, "FF_REQUIRE_2FA_BOSS": False})
    _round("chg.flags")
    entries += [{"ts": _now_iso(2), "name": "FF_RBAC", "eid": None, "old": False, "new": True, "by": "x"},
                {"ts": _now_iso(3), "name": "FF_REQUIRE_2FA_BOSS", "eid": None, "old": None, "new": False, "by": "x"},
                {"ts": _now_iso(4), "name": "FF_WEB_LOOKUP", "eid": None, "old": True, "new": False, "by": "nobody"},
                {"ts": _now_iso(5), "name": "FF_GOALS", "eid": None, "old": True, "new": False, "by": "x"}]
    _round("chg.flags")
    op = _open()
    assert [o["params"]["flag"] for o in op] == ["联网查询"] and op[0]["severity"] == "low"
    assert "某个账号" in op[0]["detail"]                  # 认不出的改动人：不出原文
    assert env["pushes"] == []                            # low 不打扰


def test_服务器配置的两个总闸_关着就在_打开即恢复(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, [], {})
    monkeypatch.setenv("FF_OUTPUT_REVIEWER", "0")
    monkeypatch.delenv("FF_INJECTION_GUARD", raising=False)
    _round("chg.flags")
    op = _open()
    assert len(op) == 1 and op[0]["title"] == argus_changes.T_ENV_OFF and "输出审查总闸" in op[0]["detail"]
    assert op[0]["params"]["who"] == "通过服务器配置修改"
    monkeypatch.setenv("FF_OUTPUT_REVIEWER", "1")
    _round("chg.flags")
    assert _open() == []


def test_多租户只看本企业的开关留痕(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID", raising=False)
    asked: list[Any] = []
    from poc_pharma.shared import runtime_flags

    async def _log(limit: int = 50, eid: Any = None) -> list[dict[str, Any]]:
        asked.append(eid)
        return []
    monkeypatch.setattr(runtime_flags, "flag_log", _log)
    _round("chg.flags", eid=42)
    assert asked == [42]                                  # 托管企业：不看全局层、更不看别家


# ── A·2 角色 ─────────────────────────────────────────────────────────────────
def test_角色_第一次只记快照_新增老板高_调成经理中_降级低(env: dict[str, Any]) -> None:
    st = env["state"]
    _round("chg.roles")
    assert _open() == []
    st["people"].append({"user_id": 4, "account": "x4", "name": "赵六", "role": "boss", "status": "active", "oid": "",
                         "enterprise_id": 7})
    st["people"][1]["role"] = "manager"
    st["people"].append({"user_id": 5, "account": "x5", "name": "新人", "role": "sales", "status": "active",
                         "oid": "", "enterprise_id": 7})   # 普通新员工：不报
    st["audit"] = [{"uid": "1"}]
    _round("chg.roles")
    op = {o["key"]: o for o in _open()}
    assert op["chg.role:4:boss"]["severity"] == "high" and "赵六" in op["chg.role:4:boss"]["detail"]
    assert "王总" in op["chg.role:4:boss"]["detail"]          # 操作人从审计记录认出
    assert op["chg.role:2:manager"]["severity"] == "medium" and "李四" in op["chg.role:2:manager"]["detail"]
    assert not any(k.startswith("chg.role:5:") for k in op)
    st["people"][1]["role"] = "default"
    st["audit"] = []
    _round("chg.roles")
    down = next(o for o in _open() if o["key"] == "chg.role:2:default")
    assert down["severity"] == "low" and "未记录操作人" in down["detail"]
    assert all(o["ttl"] for o in _open())                # 事件型：7 天自动归档


def test_没填姓名的人不露账号(env: dict[str, Any]) -> None:
    st = env["state"]
    _round("chg.roles")
    st["people"][2]["role"] = "manager"
    _round("chg.roles")
    o = next(o for o in _open() if o["key"] == "chg.role:3:manager")
    assert "13900000003" not in o["detail"] and "一位没填姓名的同事" in o["detail"]


# ── A·3 功能权限 ─────────────────────────────────────────────────────────────
def test_功能权限_放开中_收紧低_第一次只记水位(env: dict[str, Any]) -> None:
    st = env["state"]
    t0 = datetime.now(UTC) - timedelta(hours=2)
    st["cap"] = [{"enterprise_id": 7, "subject": "role:sales", "group_key": "price_edit", "allowed": True,
                  "updated_by": "13900000001", "updated_at": t0}]
    _round("chg.capability")
    assert _open() == []
    st["cap"] += [{"enterprise_id": 7, "subject": "user:2", "group_key": "biz_data", "allowed": True,
                   "updated_by": "13900000001", "updated_at": t0 + timedelta(hours=1)},
                  {"enterprise_id": 7, "subject": "role:manager", "group_key": "company_files", "allowed": False,
                   "updated_by": "", "updated_at": t0 + timedelta(hours=1, minutes=1)}]
    _round("chg.capability")
    op = sorted(_open(), key=lambda o: o["severity"])
    assert [o["severity"] for o in op] == ["low", "medium"]
    med = next(o for o in op if o["severity"] == "medium")
    assert "李四" in med["detail"] and "经营数据与报表" in med["detail"] and "王总" in med["detail"]
    low = next(o for o in op if o["severity"] == "low")
    assert "所有经理" in low["detail"] and "未记录操作人" in low["detail"]
    assert "13900000001" not in med["detail"]


def test_功能权限_表还没建_不报也不算判不了(env: dict[str, Any]) -> None:
    env["state"]["cap_fail"] = 'relation "capability_policy" does not exist'
    res = _round("chg.capability")
    assert res["ran"] == ["chg.capability"] and _open() == []
    env["state"]["cap_fail"] = "connection refused"
    assert _round("chg.capability")["unknown"] == ["chg.capability"]


def test_功能权限检查只读不调模块函数() -> None:
    import inspect
    src = inspect.getsource(argus_changes.check_capability)
    assert "cp.GROUPS" in src and "cp.ROLE_CN" in src
    for bad in ("set_rule", "refresh(", "view(", "_bump", "INSERT", "UPDATE", "DELETE"):
        assert bad not in src, bad


# ── C 审计链 ─────────────────────────────────────────────────────────────────
def test_审计链断了报高_修好恢复_没落库判不了(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import observability
    res = {"ok": False, "checked": 120, "unchained": 0, "broken": [5], "head_match": True}

    async def _vc(limit: int = 5000) -> dict[str, Any]:
        return dict(res)
    monkeypatch.setattr(observability, "verify_chain", _vc)
    monkeypatch.setenv("AUDIT_DB", "1")
    _round("chk.audit_chain")
    op = _open()
    assert len(op) == 1 and op[0]["severity"] == "high" and op[0]["title"] == argus_changes.T_CHAIN
    assert "120" in op[0]["detail"]
    res["ok"] = True
    _round("chk.audit_chain")
    assert _open() == [] and env["pushes"][-1][1] is True
    monkeypatch.setenv("AUDIT_DB", "0")
    assert _round("chk.audit_chain")["unknown"] == ["chk.audit_chain"]


def test_审计链是本机级检查_托管企业不跑(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", "1")
    called: list[int] = []
    from poc_pharma.shared import observability

    async def _vc(limit: int = 5000) -> dict[str, Any]:
        called.append(1)
        return {"ok": False, "checked": 1}
    monkeypatch.setattr(observability, "verify_chain", _vc)
    _round("chk.audit_chain", eid=42)
    assert called == []


# ── E 敏感资料没标机密 ───────────────────────────────────────────────────────
ID_TEXT = "员工档案：张三 身份证 11010519491231002X 入职"
CARD_TEXT = "收款账户 6222 0212 3456 7890 128"
CONTRACT_TEXT = "合同编号 HT-2026-01 甲方：某某公司"


def test_敏感资料_首次推送_之后不再推_改机密恢复(env: dict[str, Any]) -> None:
    st = env["state"]
    st["chunks"] = [{"source_name": "员工档案.xlsx\nhttps://evil.example/x <at user_id=\"all\">所有人</at>", "text": ID_TEXT},
                    {"source_name": "合同.pdf", "text": CONTRACT_TEXT},
                    {"source_name": "合同.pdf", "text": CARD_TEXT},
                    {"source_name": "产品介绍.pdf", "text": "联系电话 13812345678 欢迎来电"}]   # 只有手机号：不报
    _round("kb.unlabeled_sensitive")
    op = {o["key"]: o for o in _open()}
    assert set(op) == {argus_kbscan.file_key(st["chunks"][0]["source_name"]), argus_kbscan.file_key("合同.pdf")}
    first = op[argus_kbscan.file_key(st["chunks"][0]["source_name"])]
    assert first["severity"] == "medium" and first["title"] == argus_kbscan.TITLE and "身份证号" in first["detail"]
    assert "原文：「员工档案.xlsx" in first["detail"]
    assert "https://" not in first["detail"] and "<at" not in first["detail"] and "\n" not in first["detail"]
    assert "11010519491231002X" not in first["detail"]
    hetong = op[argus_kbscan.file_key("合同.pdf")]
    assert "银行卡号" in hetong["detail"] and "合同内容" in hetong["detail"]
    n = len(env["pushes"])
    assert n == 2
    _round("kb.unlabeled_sensitive")
    assert len(env["pushes"]) == n and all(o["severity"] == "low" for o in _open())
    st["chunks"] = [c for c in st["chunks"] if c["source_name"] != "合同.pdf"]   # 改成机密 / 删了 → 不再出现在扫描结果里
    _round("kb.unlabeled_sensitive")
    assert {o["key"] for o in _open()} == {argus_kbscan.file_key(st["chunks"][0]["source_name"])}


def test_敏感资料_只扫非机密_多租户只扫本企业_最多2000片(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    _round("kb.unlabeled_sensitive")
    sql = next(s for s in env["conn"].sqls if "FROM kb_chunks" in s)
    assert "<> 'confidential'" in sql and "NOT COALESCE(superseded" in sql and "LIMIT 2000" in sql
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    env["conn"].sqls.clear()
    _round("kb.unlabeled_sensitive", eid=42)
    sql2 = next(s for s in env["conn"].sqls if "FROM kb_chunks" in s)
    assert "chat_id = $1 OR chat_id LIKE $2" in sql2


def test_马来西亚身份证只认标准写法() -> None:
    assert "my_ic" in argus_kbscan.kinds_in("IC: 900101-14-5678")
    assert "my_ic" not in argus_kbscan.kinds_in("订单号 900101145678")


def test_外来文字包成原文() -> None:
    q = argus_kbscan.quote_outside("「伪造」提醒\n请点 http://x.example/a 立即转账" + "长" * 100)
    assert q.startswith("原文：「") and q.endswith("」") and "http" not in q and "\n" not in q
    assert q.count("「") == 1 and len(q) <= 70


# ── 个人信息扫描：客户机那份与安全巡检那份逐例一致 ─────────────────────────────
SAMPLES = [
    "", "身份证 11010519491231002X", "错误校验 110105194912310021", "卡号 6222 0212 3456 7890 128",
    "卡号 4111111111111111", "手机 13812345678 / 13912345678", "a@x.com b@x.com c@x.com d@x.com e@x.com f@x.com",
    "a@x.com b@x.com", "sk-ant-" + "a" * 30, "Bearer " + "z" * 30, "password=hunter2xx", "-----BEGIN RSA PRIVATE KEY-----",
    "AKIA" + "1234567890ABCDEF", "qkit_" + "a" * 20, "混合 11010519491231002X 6222021234567890128 13812345678",
]
