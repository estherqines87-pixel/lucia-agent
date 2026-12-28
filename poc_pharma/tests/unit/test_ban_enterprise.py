"""#191 永久封禁（停用产品化）行为锁。

锁的契约：
① webauth.ban_enterprise = 单一真相级联——status='banned' + token 三列全清 + 隧道列清
   + 硬件指纹入 gw:decom:watch + 作废该企业未兑开通码 + log_decision 留痕；幂等。
② banned 是终态单向门：set_enterprise_status 设不进也翻不出；开通/boot-code/CDK 都不是解封后门。
③ 全通道关死：网关 /config/points、/points/redeem、/update/manifest、/provision/bootstrap、
   网页登录、厂商 boot-code 对 banned 一律拒。
"""

from __future__ import annotations

import fnmatch

from poc_pharma.shared import webauth


class _Ctx:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


class _Conn:
    """假 asyncpg 连接：SELECT 回预置企业行，UPDATE 记账。"""

    def __init__(self, ent: dict | None):
        self.ent = ent
        self.executed: list[tuple[str, tuple]] = []

    async def execute(self, q, *a):
        self.executed.append((q, a))

    async def fetchrow(self, q, *a):
        self.executed.append((q, a))
        if q.strip().startswith("UPDATE"):
            return self.ent
        return self.ent


class _FakeRedis:
    def __init__(self, store: dict | None = None):
        self.store = store or {}
        self.hashes: dict = {}
        self.deleted: list = []

    async def get(self, k):
        return self.store.get(k)

    async def delete(self, k):
        self.deleted.append(k)
        self.store.pop(k, None)

    async def hset(self, key, field, val):
        self.hashes.setdefault(key, {})[field] = val

    async def scan_iter(self, match=None):
        for k in list(self.store):
            if match is None or fnmatch.fnmatch(k, match):
                yield k


def _wire(monkeypatch, conn, redis=None):
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda: _Ctx(conn))
    monkeypatch.setattr(webauth, "_GWTOK_COLS_DONE", True)
    fr = redis or _FakeRedis()

    async def _r():
        return fr

    monkeypatch.setattr(webauth, "_get_redis", _r)
    return fr


# ── ① 级联单一真相 ──────────────────────────────────────────────


# ── ② 终态单向门：改不进、翻不出、开不回来 ──────────────────────


async def test_开通按钮不是解封后门(monkeypatch):
    conn = _Conn({"enterprise_id": 7, "status": "banned", "gateway_token": None,
                  "gateway_token_enc": "", "points_balance": 0, "paid_until": None})
    _wire(monkeypatch, conn)
    res = await webauth.provision_existing_enterprise(7)
    assert "error" in res and "封禁" in res["error"]
    assert not [q for q, _ in conn.executed if q.strip().startswith("UPDATE")]


async def test_enterprise_active_banned为假(monkeypatch):
    async def _st(eid):
        return "banned"

    monkeypatch.setattr(webauth, "enterprise_status", _st)
    assert not await webauth.enterprise_active(7)


# ── CDK 不能自助复活/不烧封禁客户的码 ──────────────────────────


def test_cdk兑码SQL_banned不翻active():
    import inspect

    from poc_pharma.shared import points
    src = inspect.getsource(points.redeem_cdk)
    assert "IN ('suspended','banned')" in src, "CDK 兑码 CASE 必须把 banned 也钉死（否则兑码=自助解封）"


async def test_cdk兑码_封禁企业拒兑不烧码(monkeypatch):
    from poc_pharma.shared import points

    class _TxConn(_Conn):
        def transaction(self):
            return _Ctx(self)

        async def fetchrow(self, q, *a):
            self.executed.append((q, a))
            if "FROM cdk_codes" in q:   # CDK = 积分码（tier_months=0·面额 10000 积分）
                return {"tier_months": 0, "points": 10000, "status": "unused"}
            if "FROM enterprises" in q:
                return {"points_balance": 0, "points_grace_until": None, "status": "banned"}
            return None

    conn = _TxConn(None)
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda: _Ctx(conn))
    res = await points.redeem_cdk("QK-TEST", 7)
    assert "error" in res and "终止" in res["error"]
    # 码没被烧掉（没有任何 UPDATE 落库）
    assert not [q for q, _ in conn.executed if q.strip().startswith("UPDATE")]


# ── ③ 网关全通道关死 ────────────────────────────────────────────


def _patch_banned_ent(monkeypatch):
    ent = {"enterprise_id": 7, "status": "banned"}

    async def _by_tok(tok):
        return ent if tok == "good" else None

    monkeypatch.setattr(webauth, "get_enterprise_by_gateway_token", _by_tok)
    return ent


# ── 前端契约：服务方后台有封禁入口与终态展示 ─────────────────────────
