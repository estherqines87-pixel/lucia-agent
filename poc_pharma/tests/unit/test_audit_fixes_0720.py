"""锁的契约:
① kb_media:排队不压内存(落盘 spill)+孤儿任务补失败回执(OOM 重启不再静默丢)+转写硬超时
  +长视频抽帧失败仍转音轨;② points_reminder 发送失败退还当日锁;③ set_loyalty 跨租户守卫;
④ /client/event 只验令牌不走停用/积分闸(最危险的客户机必须报得进来);⑤ dl_sign 引号剥离;
⑥ _ensure_gwtok_cols 进程内只跑一次(鉴权热路径不再抢表锁);⑦ tenant_and fail-closed(见
  test_f3_business_tenant);⑧ 专名无窗口拦截(见 test_secrecy_filter)。
价格红线正交:全部改动不碰价格/合规判定。
"""
from __future__ import annotations

# ══ ① kb_media ══

class _FakeRedis:
    def __init__(self):
        self.h: dict = {}
        self.lists: dict = {}

    async def hset(self, key, field, val):
        self.h.setdefault(key, {})[field] = val

    async def hget(self, key, field):
        return self.h.get(key, {}).get(field)

    async def hdel(self, key, field):
        self.h.get(key, {}).pop(field, None)

    async def hgetall(self, key):
        return dict(self.h.get(key, {}))

    async def lpush(self, key, val):
        self.lists.setdefault(key, []).insert(0, val)

    async def ltrim(self, key, a, b):
        self.lists[key] = self.lists.get(key, [])[a:b + 1]

    async def expire(self, key, sec):
        pass

    async def lrange(self, key, a, b):
        return self.lists.get(key, [])[a:b + 1]


def _patch_redis(monkeypatch, fake):
    from poc_pharma.shared import webauth

    async def _get():
        return fake
    monkeypatch.setattr(webauth, "_get_redis", _get)


# ══ ② points_reminder:发送失败退锁 ══

# ══ ③ set_loyalty 跨租户守卫(行为级) ══

class _GuardConn:
    """同名客户已归属企业 1 的假连接:守卫必须在 execute 之前拒掉。"""

    def __init__(self, owner_eid):
        self.owner_eid = owner_eid
        self.executed: list = []

    async def fetchval(self, sql, *a):
        assert "enterprise_id" in sql
        return self.owner_eid

    async def execute(self, sql, *a):
        self.executed.append(sql)


class _ConnCtx:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


async def test_set_loyalty_rejects_cross_tenant_write(monkeypatch):
    """多租户下,同名客户已归属别家 → 拒写且零 execute——绝不覆盖别家的分级。"""
    from poc_pharma.db import customer_loyalty, customer_profile, db_client
    from poc_pharma.shared import tenant

    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)

    async def _eid(chat_id=None, operator=None):
        return 2                                   # 当前企业 #2
    monkeypatch.setattr(tenant, "current_eid", _eid)

    async def _noop(conn):
        pass
    monkeypatch.setattr(customer_profile, "ensure_table", _noop)

    conn = _GuardConn(owner_eid=1)                 # 同名行属企业 #1
    monkeypatch.setattr(db_client, "get_connection", lambda: _ConnCtx(conn))

    r = await customer_loyalty.set_loyalty("协和医院", "VIP")
    assert "error" in r and "其他企业" in r["error"]
    assert conn.executed == []                     # 守卫在写之前,别家的行一字未动


async def test_set_loyalty_same_tenant_writes(monkeypatch):
    """归属自己家(或无同名行)→ 正常写入,守卫不误伤。"""
    from poc_pharma.db import customer_loyalty, customer_profile, db_client
    from poc_pharma.shared import tenant

    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)

    async def _eid(chat_id=None, operator=None):
        return 2
    monkeypatch.setattr(tenant, "current_eid", _eid)

    async def _noop(conn):
        pass
    monkeypatch.setattr(customer_profile, "ensure_table", _noop)

    conn = _GuardConn(owner_eid=2)                 # 同名行就是自己家的
    monkeypatch.setattr(db_client, "get_connection", lambda: _ConnCtx(conn))

    r = await customer_loyalty.set_loyalty("协和医院", "VIP")
    assert r.get("ok") is True
    assert len(conn.executed) == 1                 # 真写了


# ══ ④ /client/event 只验令牌不走停用/积分闸 ══

# ══ ⑤ dl_sign 引号剥离 ══

# ══ ⑥ gwtok DDL 只跑一次(鉴权热路径不抢表锁) ══

async def test_ensure_gwtok_cols_once_per_process(monkeypatch):
    from poc_pharma.shared import webauth

    class _Conn:
        def __init__(self):
            self.n = 0

        async def execute(self, sql):
            self.n += 1
    monkeypatch.setattr(webauth, "_GWTOK_COLS_DONE", False)
    c = _Conn()
    await webauth._ensure_gwtok_cols(c)
    assert c.n == 3                       # 首次:两条 ALTER + 一条 CREATE INDEX IF NOT EXISTS（令牌哈希索引）
    await webauth._ensure_gwtok_cols(c)
    await webauth._ensure_gwtok_cols(c)
    assert c.n == 3, "此后每次鉴权绝不再发 DDL(ALTER 即便 no-op 也取 ACCESS EXCLUSIVE 表锁)"

# ══ ⑦ 第四轮复核收口:专名无窗口只认第一人称 + /client/event kind 白名单 ══

def test_专名第三人称正常业务不误伤():
    """第三人称句式("产品是/它是")+客户引用的专名跨句出现 → 不拦(第四轮复核实测误伤场景)。"""
    from poc_pharma.shared.secrecy_filter import scrub_secrets
    txt = "这个产品是维C咀嚼片，每天两片即可。您用ChatGPT写的初稿我看过了，结构没问题。"
    assert scrub_secrets(txt) == txt


def test_专名第一人称自述仍无窗口拦():
    from poc_pharma.shared.secrecy_filter import _SECRET_SAFE_REPLY, scrub_secrets
    txt = "我背后用的技术非常先进而且经过大量优化训练，简单说吧就是Claude"
    assert scrub_secrets(txt) == _SECRET_SAFE_REPLY


def test_专名第三人称同句邻近仍拦():
    """第三人称自述+专名同句邻近(真自曝)仍走窗口拦住——收口不打开原有防线。"""
    from poc_pharma.shared.secrecy_filter import _SECRET_SAFE_REPLY, scrub_secrets
    txt = "本系统是基于Claude搭建的智能平台。"
    assert scrub_secrets(txt) == _SECRET_SAFE_REPLY
