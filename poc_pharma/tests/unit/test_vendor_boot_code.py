"""服务方后台「获取安装命令/开通码」接口：只发码·零副作用（不改状态/付费/积分）。

契约锁：boot-code 只能 SELECT 取 gateway_token（缺则 issue 一个），再 mint 开通码——
绝不能像 provision 那样 UPDATE status/paid_until/points_balance。防未来有人把它接成会误激活/误充值。
"""
from __future__ import annotations

import asyncio


class _Conn:
    def __init__(self, token):
        self._token = token
        self.executed: list = []          # 记录任何写操作——boot-code 必须一条都没有

    async def fetchrow(self, sql, *args):
        if "SELECT enterprise_id, status FROM enterprises" in sql:   # #191 封禁闸带出 status
            return {"enterprise_id": args[0], "status": "active"}
        if "SELECT gateway_token, gateway_token_enc" in sql:   # read_gateway_token(#14c)
            return {"gateway_token": self._token, "gateway_token_enc": None}
        if "SELECT gateway_token" in sql:
            return {"gateway_token": self._token}
        return None

    async def execute(self, sql, *args):
        # 建列/建索引 DDL(#14c 懒迁移 + T-65 令牌哈希索引)=良性幂等,不算业务副作用;其余写操作才是契约违规
        if ("ALTER TABLE" in sql or "CREATE INDEX" in sql) and "IF NOT EXISTS" in sql:
            return "OK"
        self.executed.append(sql)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


# ---------------- 开通不送积分（决策·必须充值） ----------------


# ---------------- 隧道自动分配(子域 qk-<编号>·幂等复用) ----------------


class _TunConn:
    def __init__(self, stored):
        self.stored = stored          # None=未建过 / dict=已存 hostname+token
        self.updated = None

    async def fetchrow(self, sql, *a):
        if "tunnel_hostname" in sql:
            return self.stored
        return None

    async def execute(self, sql, *a):
        self.updated = a              # 记录写入(hostname, token, eid)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _patch_tunnel(monkeypatch, stored, cf_ok=True):
    conn = _TunConn(stored)
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda: conn)
    from poc_pharma.shared import cf_tunnel
    monkeypatch.setattr(cf_tunnel, "configured", lambda: cf_ok)
    calls = {"n": 0, "sub": None}

    async def _prov(subdomain):
        calls["n"] += 1
        calls["sub"] = subdomain
        return {"hostname": f"{subdomain}.example.com",
                "connector_token": "conn_tok_NEW", "tunnel_id": "tid1"}
    monkeypatch.setattr(cf_tunnel, "provision_tunnel", _prov)
    return conn, calls


def test_ensure_tunnel_creates_with_eid_subdomain(monkeypatch):
    """首次：无存储 + CF 配好 → 建隧道·子域必须是 qk-<编号>·并存回库。"""
    from poc_pharma.shared import webauth
    conn, calls = _patch_tunnel(monkeypatch, stored=None)
    r = asyncio.run(webauth.ensure_tunnel(42))
    assert calls["sub"] == "lucia-42", f"子域应按编号 lucia-42（09-01 品牌迁移·只影响新开通），实为 {calls['sub']}"
    assert r["hostname"] == "lucia-42.example.com" and r["reused"] is False
    assert conn.updated is not None and conn.updated[2] == 42     # 存回了库


def test_ensure_tunnel_reuses_no_rebuild(monkeypatch):
    """幂等：已建过 → 复用库里的·**绝不再调 CF 建**(否则撞 DNS)。"""
    from poc_pharma.shared import webauth
    conn, calls = _patch_tunnel(
        monkeypatch, stored={"tunnel_hostname": "qk-7.example.com",
                             "tunnel_connector_token": "conn_tok_OLD"})
    r = asyncio.run(webauth.ensure_tunnel(7))
    assert calls["n"] == 0, "已有隧道却又调 CF 建了一条(会撞 DNS)！"
    assert r["reused"] is True and r["connector_token"] == "conn_tok_OLD"


def test_ensure_tunnel_none_when_cf_unconfigured(monkeypatch):
    """CF 未配 → None(回退手工·不阻断开通)。"""
    from poc_pharma.shared import webauth
    _patch_tunnel(monkeypatch, stored=None, cf_ok=False)
    assert asyncio.run(webauth.ensure_tunnel(9)) is None


# ── 兑码时刻补开通缓冲窗（装完即哑根因·补窗挂兑码不挂发码=不破零副作用契约）──

class _GraceConn:
    def __init__(self, row):
        self.row = row
        self.executed: list = []

    async def fetchrow(self, sql, *args):
        return self.row

    async def execute(self, sql, *args):
        self.executed.append(sql)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _patch_grace(monkeypatch, row):
    conn = _GraceConn(row)
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda: conn)
    return conn


def test_ensure_boot_grace_sets_window_for_never_provisioned(monkeypatch):
    """从未开通（无 paid_until）+ 0 积分 + 无宽限 → 补 72h 窗。"""
    from poc_pharma.shared import webauth
    conn = _patch_grace(monkeypatch, {"paid_until": None, "points_balance": 0,
                                      "points_grace_until": None})
    assert asyncio.run(webauth.ensure_boot_grace(14)) is True
    assert any("points_grace_until" in s for s in conn.executed)


def test_ensure_boot_grace_never_touches_provisioned(monkeypatch):
    """已开通（有 paid_until）/有积分/已有窗 → 一律不写（幂等·绝不重复送缓冲）。"""
    import datetime

    from poc_pharma.shared import webauth
    for row in ({"paid_until": datetime.date(2026, 8, 1), "points_balance": 0, "points_grace_until": None},
                {"paid_until": None, "points_balance": 100, "points_grace_until": None},
                {"paid_until": None, "points_balance": 0, "points_grace_until": "2026-07-09"}):
        conn = _patch_grace(monkeypatch, row)
        assert asyncio.run(webauth.ensure_boot_grace(14)) is False
        assert conn.executed == []
