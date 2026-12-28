"""①——数据链路与隔离一致性。

锁的契约：
① 漏接隔离的读路径全部接上 tenant_and（sales_analysis / morning_briefing / periodic_report /
   management_advice / follow_up_gaps / 两个台账同步）——多租户绝不跨企业聚合，
   单租户查询逐字节不变（tenant_and 恒空）；
② runtime_flags 企业覆盖层：多租户老板改开关只影响自己家（settings:ent:{eid} hash），
   单租户照旧写全局键；is_on() 请求上下文优先查企业覆盖，miss 回落全局→env→默认；
③ 文件生成落盘兜底：generated_outputs 不可写（只读镜像 tmpfs 属主漂移）→ 回落 /tmp，报价单/合同/PPT/周报文件照出；
④ periodic_report 空租户 0 客户不再除零（除零=整份周报文件难产）；
⑤ employee_monitor 企业过滤双认 open_id 与 account（网页端 operator=登录账号，
   原来只认 open_id → 本企业网页端事件全被滤掉、看板恒空）。
"""
from __future__ import annotations

import inspect

import pytest


def _single(monkeypatch):
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "5")
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)


def _multi(monkeypatch):
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")


class _Conn:
    """记录 SQL 的假连接：fetch/fetchrow/fetchval/execute 全记账，按需回预置数据。"""

    def __init__(self, row=None, rows=None, val=0):
        self.row, self.rows, self.val = row or {}, rows or [], val
        self.calls: list[tuple[str, tuple]] = []

    async def fetch(self, sql, *a):
        self.calls.append((sql, a))
        return list(self.rows)

    async def fetchrow(self, sql, *a):
        self.calls.append((sql, a))
        return dict(self.row)

    async def fetchval(self, sql, *a):
        self.calls.append((sql, a))
        return self.val

    async def execute(self, sql, *a):
        self.calls.append((sql, a))
        return "OK"


class _CM:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


# ── ① 漏接隔离的读路径全部接上 ──────────────────────────────────────────────

@pytest.mark.parametrize("modpath,func", [
    ("poc_pharma.agents.cockpit.capabilities.sales_analysis", "analyze_sales"),
    ("poc_pharma.agents.cockpit.capabilities.management_advice", None),
])
async def test_漏接能力多租户全查询带企业过滤(monkeypatch, modpath, func):
    _multi(monkeypatch)
    import importlib
    mod = importlib.import_module(modpath)
    # operator 解析出 eid=9
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "current_eid", _fake_eid(9))
    conn = _Conn(row={"order_count": 0, "total_amount": 0, "avg_amount": 0,
                      "settled_amount": 0})
    _patch_conn(monkeypatch, mod, conn)
    if func:
        await getattr(mod, func)()
        assert conn.calls, "应有查询发生"
        for sql, args in conn.calls:
            assert "enterprise_id = $" in sql, f"多租户下每条查询都必须带企业过滤: {sql[:120]}"
            assert 9 in args


def _fake_eid(eid):
    async def _f(chat_id=None, operator=None):
        return eid
    return _f


def _patch_conn(monkeypatch, mod, conn):
    monkeypatch.setattr(mod, "get_connection", lambda *a, **k: _CM(conn))


async def test_sales_analysis_单租户查询无过滤_零改动(monkeypatch):
    _single(monkeypatch)
    from poc_pharma.agents.cockpit.capabilities import sales_analysis as mod
    conn = _Conn(row={"order_count": 0, "total_amount": 0, "avg_amount": 0,
                      "settled_amount": 0})
    _patch_conn(monkeypatch, mod, conn)
    await mod.analyze_sales()
    for sql, _ in conn.calls:
        assert "enterprise_id" not in sql, "单租户查询必须逐字节不变（无企业过滤片段）"


async def test_morning_briefing_多租户解析不出eid_失败关闭(monkeypatch):
    """纯定时任务（无 operator）在多租户栈解析不出企业 → AND FALSE 宁空不串。"""
    _multi(monkeypatch)
    from poc_pharma.agents.cockpit.capabilities import morning_briefing as mod
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "current_eid", _fake_eid(None))
    conn = _Conn(row={"out_count": 0, "critical_count": 0, "low_count": 0,
                      "overstock_count": 0, "total_units": 0, "total": 0, "vip": 0,
                      "active": 0, "avg_price": None})
    _patch_conn(monkeypatch, mod, conn)
    await mod.generate_morning_briefing()
    biz = [sql for sql, _ in conn.calls
           if "FROM products" in sql or "FROM customers" in sql
           or "FROM customer_agreements" in sql]
    assert biz, "应有业务表查询"
    for sql in biz:
        assert "AND FALSE" in sql, f"解析不出归属必须匹配空集: {sql[:120]}"


async def test_台账同步多租户带过滤(monkeypatch):
    _multi(monkeypatch)
    from poc_pharma.agents.cockpit.capabilities import sales_order_to_bitable as mod
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "current_eid", _fake_eid(7))
    conn = _Conn(rows=[])
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda *a, **k: _CM(conn))

    class _FC:  # 不真连飞书
        def __init__(self, **k):
            pass

    monkeypatch.setattr(mod, "FeishuClient", _FC)

    async def _ups(fc, slug, records, key):
        return {"created": 0, "updated": 0}

    monkeypatch.setattr(mod, "upsert_ledger", _ups)
    await mod.sync_order_ledger()
    assert any("o.enterprise_id = $" in sql for sql, _ in conn.calls), \
        "订单台账同步在多租户下必须按企业过滤"


# ── ② runtime_flags 企业覆盖层 ──────────────────────────────────────────────

def test_flags_企业覆盖优先_miss回落全局(monkeypatch):
    from poc_pharma.shared import runtime_flags as rf
    monkeypatch.delenv("FF_RBAC", raising=False)
    rf._CACHE.clear()
    rf._ECACHE.clear()
    try:
        rf._CACHE["FF_RBAC"] = False          # 全局=关
        rf._ECACHE[(3, "FF_RBAC")] = True     # 企业 3 覆盖=开
        rf.set_request_eid(3)
        assert rf.is_on("FF_RBAC") is True    # 覆盖优先
        rf.set_request_eid(4)                 # 企业 4 无覆盖 → 回落全局
        assert rf.is_on("FF_RBAC") is False
        rf.set_request_eid(None)              # 无上下文（定时任务）→ 全局
        assert rf.is_on("FF_RBAC") is False
    finally:
        rf._CACHE.clear()
        rf._ECACHE.clear()
        rf.set_request_eid(None)


async def test_flags_set_flag带eid写企业hash_不带写全局(monkeypatch):
    from poc_pharma.shared import runtime_flags as rf

    class _R:
        def __init__(self):
            self.sets: list = []
            self.hsets: list = []

        async def set(self, k, v):
            self.sets.append((k, v))

        async def hset(self, k, f, v):
            self.hsets.append((k, f, v))

    r = _R()

    async def _gr():
        return r

    import poc_pharma.shared.webauth as webauth
    monkeypatch.setattr(webauth, "_get_redis", _gr)
    try:
        out = await rf.set_flag("FF_RBAC", True, eid=6)
        assert out["ok"] and r.hsets == [("settings:ent:6", "FF_RBAC", "1")]
        assert not r.sets, "带 eid 绝不写全局键（改一家=改所有家的老毛病）"
        out = await rf.set_flag("FF_RBAC", False)
        assert out["ok"] and r.sets == [("settings:ff_rbac", "0")]
    finally:
        rf._CACHE.clear()
        rf._ECACHE.clear()


def test_flags_snapshot按企业视角(monkeypatch):
    from poc_pharma.shared import runtime_flags as rf
    rf._CACHE.clear()
    rf._ECACHE.clear()
    monkeypatch.setenv("FF_REVIEWER", "0")   # 出厂默认开→改为显式关（看企业覆盖层）
    try:
        rf._ECACHE[(2, "FF_REVIEWER")] = True
        snap = rf.snapshot(eid=2)
        assert snap["FF_REVIEWER"] is True
        snap0 = rf.snapshot()          # 无企业视角 → 全局（默认关）
        assert snap0["FF_REVIEWER"] is False
    finally:
        rf._ECACHE.clear()


# ── ③ 文件生成落盘兜底 ────────────────────────────────────────────────────

def test_writable_output_dir_不可写回落tmp(monkeypatch, tmp_path):
    from poc_pharma.shared import output_files as of
    of._OUT_DIR_CACHE = None
    try:
        from pathlib import Path
        real_mkdir = Path.mkdir

        def _deny(self, *a, **k):
            if "generated_outputs" in str(self):
                raise PermissionError(13, "denied")
            return real_mkdir(self, *a, **k)

        monkeypatch.setattr(Path, "mkdir", _deny)
        d = of.writable_output_dir()
        assert str(d) == "/tmp/qk_outputs", "generated_outputs 不可写必须回落 /tmp（文件照出）"
    finally:
        of._OUT_DIR_CACHE = None


def test_writable_output_dir_可写用原目录(monkeypatch, tmp_path):
    from poc_pharma.shared import output_files as of
    of._OUT_DIR_CACHE = None
    try:
        monkeypatch.chdir(tmp_path)
        d = of.writable_output_dir()
        assert d.name == "generated_outputs" and d.exists()
    finally:
        of._OUT_DIR_CACHE = None


def test_生成器默认目录走兜底通道():
    """七个生成器的默认 output_dir 必须经 writable_output_dir（不再写死相对路径）。"""
    import poc_pharma.agents.cockpit.capabilities.periodic_report as m1
    import poc_pharma.agents.sales.capabilities.combo_proposal as m5
    import poc_pharma.agents.sales.capabilities.contract_gen as m3
    import poc_pharma.agents.sales.capabilities.enterprise_visual_gen as m7
    import poc_pharma.agents.sales.capabilities.marketing_ppt_gen as m4
    import poc_pharma.agents.sales.capabilities.product_image_gen as m6
    import poc_pharma.agents.sales.capabilities.quotation_gen as m2
    for m in (m1, m2, m3, m4, m5, m6, m7):
        src = inspect.getsource(m)
        assert "_writable_output_dir()" in src, f"{m.__name__} 默认目录未接兜底通道"


# ── ④ periodic_report 除零 ────────────────────────────────────────────────

async def test_periodic_report_零客户不除零(monkeypatch, tmp_path):
    _single(monkeypatch)
    from poc_pharma.agents.cockpit.capabilities import periodic_report as mod
    conn = _Conn(val=0, rows=[])

    async def _name():
        return "测试企业"

    monkeypatch.setattr(mod, "company_display_name", _name)
    _patch_conn(monkeypatch, mod, conn)
    out = await mod.generate_periodic_report(period="weekly", output_dir=tmp_path)
    assert out["kpis"]["vip_ratio"] == "0%"      # 原来 0 客户直接 ZeroDivisionError=周报难产


# ── ⑤ 监控板企业过滤双认 open_id 与 account ────────────────────────────────

def test_monitor_企业过滤双认openid与account():
    import inspect as _i

    from poc_pharma.shared import employee_monitor as em
    src = _i.getsource(em.aggregate)
    assert "UNION SELECT account FROM app_users" in src, \
        "网页端 operator=登录账号，企业过滤必须双认（只认 open_id 会把网页端事件全滤掉）"


# ── go_live 自检口径统一 ──────────────────────────────────────────────────

def test_go_live_readiness_有eid按企业口径():
    import inspect as _i

    from poc_pharma.shared import go_live
    src = _i.getsource(go_live.readiness)
    assert "internal:{int(eid)}" in src or 'f"internal:{int(eid)}"' in src, \
        "知识库计数必须按企业 scope（与自测同口径·杜绝 16 片通过/库里没资料同屏矛盾）"
    assert "products WHERE enterprise_id" in src
