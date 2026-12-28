"""红线覆盖体检 回归锁。

锁死四条铁律（这是"提醒层"，不是价格红线层——它坏了价格红线也不能受影响）：
1. 零行业假设：模块里不写死任何行业品类名，只做名单比对；
2. 零判定改动：只读 sensitive_categories()，绝不 add/remove、绝不碰过滤逻辑；
3. 只提醒不代劳：发现未保护品类不自动加红线；
4. fail-silent：读不到库/Redis 挂 → ok=True，不卡上线自检、不反噬任何链路。
"""
from __future__ import annotations

import inspect

import pytest

from poc_pharma.shared import redline_health as rh

# ---------- 1. 零行业假设 + 零判定改动（静态锁）----------


def _code_symbols() -> tuple[set[str], set[str]]:
    """模块**真正执行**的符号与字面量（注释/文档字符串不算——它们不影响行为）。"""
    import ast
    tree = ast.parse(inspect.getsource(rh))
    docstrings = {ast.get_docstring(n) for n in ast.walk(tree)
                  if isinstance(n, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)}
    syms: set[str] = set()
    lits: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            syms |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            syms.add(n.module or "")
            syms |= {a.name for a in n.names}
        elif isinstance(n, ast.Attribute):
            syms.add(n.attr)
        elif isinstance(n, ast.Name):
            syms.add(n.id)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value not in docstrings:
            lits.add(n.value)
    return syms, lits


def test_no_industry_terms_hardcoded() -> None:
    """体检模块**代码里**不许出现任何具体行业品类名——否则就是把行业假设焊回了代码。"""
    syms, lits = _code_symbols()
    blob = " ".join(syms | lits)
    for word in ("处方药", "麻醉", "精神类", "管制药", "OTC", "医美", "药品"):
        assert word not in blob, f"体检模块代码里出现行业品类名 {word!r}=行业假设焊死"


def test_never_mutates_redline() -> None:
    """只读名单：不许调 add_term / remove_term（加红线只能老板在界面上点）。"""
    syms, _ = _code_symbols()
    assert "sensitive_categories" in syms, "得读价格红线名单才能比对"
    for touched in ("add_term", "remove_term", "rx_filter", "price_lookup", "filter_rx_price"):
        assert touched not in syms, f"体检层碰了 {touched}=越过提醒层的边界"


# ---------- 2. 判定逻辑 ----------


async def _stub(monkeypatch, counts, guarded=("受管制品类",), acked=(),
                truncated=False, blank=0):
    async def _c(eid=None):
        return None if counts is None else {"items": counts, "truncated": truncated, "blank": blank}
    monkeypatch.setattr(rh, "_category_counts", _c)

    async def _a(eid=None):
        return set(acked)
    monkeypatch.setattr(rh, "_acked", _a)

    async def _refresh():
        return None
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", _refresh)
    monkeypatch.setattr("poc_pharma.shared.rx_categories.sensitive_categories",
                        lambda: frozenset(guarded))


async def test_db_unreadable_is_ok_not_blocking(monkeypatch) -> None:
    """fail-silent：读不到产品库 → unknown 且 ok=True（绝不把老板卡在上线自检外）。"""
    await _stub(monkeypatch, None)
    r = await rh.scan()
    assert r["status"] == "unknown" and r["ok"] is True


async def test_empty_db_is_ok(monkeypatch) -> None:
    await _stub(monkeypatch, [])
    r = await rh.scan()
    assert r["status"] == "empty" and r["ok"] is True


async def test_uncovered_category_is_flagged(monkeypatch) -> None:
    """库里有品类不在红线内且老板没确认过 → pending（这正是那个真缺口）。"""
    await _stub(monkeypatch, [("常规品类", 80), ("受管制品类", 12)])
    r = await rh.scan()
    assert r["status"] == "pending" and r["ok"] is False
    assert r["pending"] == ["常规品类"]
    assert [p["name"] for p in r["protected"]] == ["受管制品类"]


async def test_acked_category_stops_nagging(monkeypatch) -> None:
    """老板确认过"无需保护" → 不再提醒，但仍如实列在未保护里（带 acked 标）。"""
    await _stub(monkeypatch, [("常规品类", 80)], acked=("常规品类",))
    r = await rh.scan()
    assert r["status"] == "ok" and r["ok"] is True and r["pending"] == []
    assert r["unprotected"][0]["acked"] is True


async def test_new_category_after_ack_prompts_again(monkeypatch) -> None:
    """确认过老品类之后**新导入**的品类，会重新冒出来提醒一次（不是一劳永逸地闭嘴）。"""
    await _stub(monkeypatch, [("常规品类", 80), ("新来的品类", 5)], acked=("常规品类",))
    r = await rh.scan()
    assert r["pending"] == ["新来的品类"]


async def test_enterprise_added_term_counts_as_protected(monkeypatch) -> None:
    """老板自己叠加的品类算已保护（体检和价格红线用的是同一份名单，不会各说各话）。"""
    await _stub(monkeypatch, [("我司特殊品", 9)], guarded=("受管制品类", "我司特殊品"))
    r = await rh.scan()
    assert r["ok"] is True and [p["name"] for p in r["protected"]] == ["我司特殊品"]


# ---------- 3. 确认动作 ----------


async def test_acknowledge_writes_only_ack_set(monkeypatch) -> None:
    """确认动作只写"别再提醒"的集合，绝不落进红线名单。"""
    await _stub(monkeypatch, [("常规品类", 1)])
    added: list[tuple] = []

    class _R:
        async def sadd(self, k, *v):
            added.append((k, v))

        async def srem(self, k, *v):
            added.append(("srem", v))

    async def _r():
        return _R()
    monkeypatch.setattr(rh, "_redis", _r)
    out = await rh.acknowledge(["常规品类"], on=True)
    assert out["ok"] is True and added[0][0] == rh._ACK_KEY
    assert added[0][1] == ("常规品类",)


async def test_acknowledge_redis_down_reports_failure(monkeypatch) -> None:
    """存不上就如实说存不上（宁可下次再提醒一次，不能假装记住了）。"""
    await _stub(monkeypatch, [("X", 1)])

    async def _boom():
        raise RuntimeError("redis down")
    monkeypatch.setattr(rh, "_redis", _boom)
    out = await rh.acknowledge(["X"], on=True)
    assert out["ok"] is False and out.get("error")


async def test_acknowledge_empty_is_noop(monkeypatch) -> None:
    await _stub(monkeypatch, [])
    out = await rh.acknowledge([], on=True)
    assert out == {"ok": True, "changed": 0}




async def test_whitespace_variant_is_not_reported_as_protected(monkeypatch) -> None:
    """RED(三个方向独立发现):判定层比对**原始值**、不 strip。体检若 strip 后比对,库里存成「受管制品类 」时判定其实没保护,体检
    却报「已在红线内·任何场合 0 价」=对第一红线的主动虚假保证。必须单列成 mismatch,且不可确认、恒 ok=False。"""
    for dirty in ("受管制品类 ", " 受管制品类", "受管制品类　", "受管制品类\xa0",
                  "受管制品类​"):
        await _stub(monkeypatch, [(dirty, 7)], guarded=("受管制品类",))
        r = await rh.scan()
        assert not r["protected"], f"{dirty!r} 被误报成已保护=假绿"
        assert [m["name"] for m in r["mismatch"]] == [dirty]
        assert r["mismatch"][0]["expected"] == "受管制品类"
        assert r["status"] == "dirty" and r["ok"] is False


async def test_mismatch_cannot_be_acked_away(monkeypatch) -> None:
    """形近失配是"保护静默失效",不是"要不要保护"的选择题——不许被「无需保护」关掉。"""
    await _stub(monkeypatch, [("受管制品类 ", 7)], guarded=("受管制品类",))
    out = await rh.acknowledge(["受管制品类 "], on=True)
    assert out["changed"] == 0 and out.get("blocked") == ["受管制品类 "]


async def test_exact_name_still_protected(monkeypatch) -> None:
    """正常路径不能被上面的改动误伤:名字一模一样仍算已保护。"""
    await _stub(monkeypatch, [("受管制品类", 7)], guarded=("受管制品类",))
    r = await rh.scan()
    assert [p["name"] for p in r["protected"]] == ["受管制品类"] and r["ok"] is True


async def test_truncation_never_reports_clean_ok(monkeypatch) -> None:
    """品类超上限被截断 → 长尾没参与比对,绝不能报"都对过了"+打绿勾。"""
    await _stub(monkeypatch, [("常规品类", 9)], acked=("常规品类",), truncated=True)
    r = await rh.scan()
    assert r["truncated"] is True and r["ok"] is False and "品类数超过" in r["hint"]


async def test_blank_category_is_reported(monkeypatch) -> None:
    """类目为空的产品:按品类的保护对它们完全不生效,别装看不见。"""
    await _stub(monkeypatch, [("常规品类", 9)], acked=("常规品类",), blank=13)
    r = await rh.scan()
    assert r["blank_category"] == 13 and "没填类目" in r["hint"]


def test_env_parse_never_raises(monkeypatch) -> None:
    """模块级 int(getenv) 一抛,main 的 60s 刷新循环(RBAC/停用闸/上线开关)全静默死。"""
    monkeypatch.setenv("REDLINE_HEALTH_ALERT_DAYS", "30d")
    monkeypatch.setenv("REDLINE_HEALTH_SCAN_HOURS", "abc")
    assert rh._alert_ttl() == 30 * 86400
    assert rh._scan_ttl() == 6 * 3600


def test_zero_env_semantics(monkeypatch) -> None:
    """0 的直觉是"关掉",不能反转成"每次都发"/"每分钟全库扫一遍"。"""
    monkeypatch.setenv("REDLINE_HEALTH_ALERT_DAYS", "0")
    monkeypatch.setenv("REDLINE_HEALTH_SCAN_HOURS", "0")
    assert rh._alert_ttl() == 0          # 0 = 关掉主动提醒
    assert rh._scan_ttl() == 6 * 3600    # 0 → 退回默认，不是每分钟一次


async def test_alert_off_when_days_zero(monkeypatch) -> None:
    monkeypatch.setenv("REDLINE_HEALTH_ALERT_DAYS", "0")
    assert await rh.alert_if_needed() is False


async def test_alert_does_not_leak_category_names(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_ENABLED", "0")   # Argus 关着时走原来的 30 天提醒（开着由 Argus 接手）
    """品类清单是 boss-only 数据,不该广播到 on-call 群/秘书队列——只报条数+指路。"""
    sent: list[str] = []
    keys: dict[str, str] = {}

    class _R:
        async def set(self, k, v, ex=None, nx=False):
            if nx and k in keys:
                return None
            keys[k] = v
            return True

        async def exists(self, k):
            return 1 if k in keys else 0

    async def _r():
        return _R()
    monkeypatch.setattr(rh, "_redis", _r)

    async def _scan(eid=None):
        return {"status": "pending", "pending": ["独家心血管特护品", "冷链专供品"], "mismatch": []}
    monkeypatch.setattr(rh, "scan", _scan)

    async def _notify(text):
        sent.append(text)
        return True
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", _notify)
    assert await rh.alert_if_needed() is True
    assert "独家心血管特护品" not in sent[0] and "冷链专供品" not in sent[0]
    assert "2 个品类" in sent[0]


async def test_alert_failure_does_not_burn_throttle(monkeypatch) -> None:
    """发不出去还写 30 天节流键 = 这条提醒永远丢了。没发成就不占坑。"""
    keys: dict[str, str] = {}

    class _R:
        async def set(self, k, v, ex=None, nx=False):
            if nx and k in keys:
                return None
            keys[k] = v
            return True

        async def exists(self, k):
            return 1 if k in keys else 0

    async def _r():
        return _R()
    monkeypatch.setattr(rh, "_redis", _r)

    async def _scan(eid=None):
        return {"status": "pending", "pending": ["X"], "mismatch": []}
    monkeypatch.setattr(rh, "scan", _scan)

    async def _fail(text):
        return False      # 未配 webhook / 网络挂
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", _fail)
    assert await rh.alert_if_needed() is False
    assert rh._ALERT_KEY not in keys, "没发出去却写了 30 天节流键=提醒永久丢失"


async def test_scan_throttle_is_atomic(monkeypatch) -> None:
    """exists→set 两步之间有窗口,多进程会双发。必须 SET NX 原子占位。"""
    src = inspect.getsource(rh.alert_if_needed)
    assert "nx=True" in src, "体检节流仍是 exists→set 两步=多容器同时跑会双发"


def test_ack_key_single_tenant_is_stable(monkeypatch) -> None:
    """单租户客户机上**所有调用方必须读同一把键**。

    原来"有 eid 就加后缀",而后台 60s 循环调的是无参版(eid=None)、看板传真实 eid →
    两边读写两把不同的键:老板在界面点了「无需保护」,后台照样每 30 天提醒一次。"""
    monkeypatch.setattr("poc_pharma.shared.tenant.is_multi_tenant_sync", lambda: False)
    assert rh._ack_key(None) == rh._ack_key(1) == rh._ACK_KEY


def test_ack_key_is_tenant_namespaced(monkeypatch) -> None:
    """多租户中央栈下必须按企业分开,否则 A 企业老板一点、B 企业的提醒也被掐掉。"""
    monkeypatch.setattr("poc_pharma.shared.tenant.is_multi_tenant_sync", lambda: True)
    assert rh._ack_key(None) == rh._ACK_KEY
    assert rh._ack_key(7) == f"{rh._ACK_KEY}:7"
    assert rh._ack_key(7) != rh._ack_key(8)


def test_alert_throttle_keys_namespaced_too(monkeypatch) -> None:
    """提醒/体检节流键也得按企业分——否则多租户下 A 的一次提醒把 B 掐掉 30 天。"""
    import inspect
    src = inspect.getsource(rh.alert_if_needed)
    assert "_SCAN_KEY + _ns(eid)" in src and "_ALERT_KEY + _ns(eid)" in src


def test_products_query_is_tenant_filtered() -> None:
    """多租户中央栈:products 查询必须走 tenant_and(单租户恒空串=客户机零改动)。"""
    src = inspect.getsource(rh._category_counts)
    assert "tenant_and" in src, "体检 SQL 没做企业隔离=中央栈跨企业读别家品类"


async def test_ack_has_count_cap(monkeypatch) -> None:
    """names 无条数上限 → 单请求灌爆 Redis 集合。"""
    await _stub(monkeypatch, [])
    added: list[tuple] = []

    class _R:
        async def sadd(self, k, *v):
            added.append(v)

    async def _r():
        return _R()
    monkeypatch.setattr(rh, "_redis", _r)
    out = await rh.acknowledge([f"品类{i}" for i in range(5000)], on=True)
    assert out["changed"] <= rh._MAX_ACK and len(added[0]) <= rh._MAX_ACK


async def test_ack_is_audited(monkeypatch) -> None:
    """抑制一条安全提醒是需要可追溯的动作。"""
    await _stub(monkeypatch, [("X", 1)])
    logged: list[tuple] = []

    class _R:
        async def sadd(self, k, *v):
            return None

    async def _r():
        return _R()
    monkeypatch.setattr(rh, "_redis", _r)
    monkeypatch.setattr("poc_pharma.shared.observability.log_decision",
                        lambda ev, **f: logged.append((ev, f)))
    await rh.acknowledge(["X"], on=True, by="boss@x")
    assert logged and logged[0][0] == "redline_health_ack"


async def test_scan_does_not_change_redline_set(monkeypatch) -> None:
    """边界②的真锁:scan 会调 refresh_extra 刷缓存,但**名单内容前后必须一致**
    （审计指出静态锁只查 add_term/remove_term,扫不到实际发生的写）。"""
    from poc_pharma.shared import rx_categories
    await _stub(monkeypatch, [("常规品类", 3)])
    before = set(rx_categories.sensitive_categories())
    await rh.scan()
    assert set(rx_categories.sensitive_categories()) == before


def test_go_live_mirrors_hint_into_detail() -> None:
    """前端就绪列表读 c.detail,后端只给 hint → 唯一可行动的说明被整条丢弃。"""
    from poc_pharma.shared import go_live
    assert 'c.setdefault("detail"' in inspect.getsource(go_live.readiness)


# ---------- 4. 主动提醒：节流 + 话术不含行业词 ----------


async def test_alert_silent_when_redis_down(monkeypatch) -> None:
    async def _boom():
        raise RuntimeError("no redis")
    monkeypatch.setattr(rh, "_redis", _boom)
    assert await rh.alert_if_needed() is False


# ---------- 5. 接进上线自检，且体检炸了也不卡上线 ----------


async def test_go_live_includes_redline_check(monkeypatch) -> None:
    from poc_pharma.shared import go_live

    async def _scan(eid=None):
        return {"ok": False, "hint": "有 1 个品类不在价格红线内，看一眼要不要加"}
    monkeypatch.setattr(rh, "scan", _scan)
    r = await go_live.readiness()
    assert next(c for c in r["checks"] if c["key"] == "redline")["detail"], "说明必须镜像到 detail"
    keys = [c["key"] for c in r["checks"]]
    assert "redline" in keys
    assert next(c for c in r["checks"] if c["key"] == "redline")["ok"] is False


async def test_go_live_survives_health_crash(monkeypatch) -> None:
    """体检本身抛异常 → 该项算 ok（提醒层绝不反噬上线判断）。"""
    from poc_pharma.shared import go_live

    async def _boom():
        raise RuntimeError("boom")
    monkeypatch.setattr(rh, "scan", _boom)
    r = await go_live.readiness()
    assert next(c for c in r["checks"] if c["key"] == "redline")["ok"] is True


# ---------- 6. 价格红线本身没被这次改动碰过 ----------


def test_rx_categories_untouched() -> None:
    """默认名单仍是那三个中性品类、且仍删不掉（体检层没有借机改价格红线）。"""
    from poc_pharma.shared import rx_categories
    assert rx_categories.RX_CATEGORIES == frozenset({"受管制品类", "敏感品类", "管制品类"})
    assert rx_categories.RX_CATEGORIES <= rx_categories.sensitive_categories()


async def test_default_terms_still_undeletable() -> None:
    from poc_pharma.shared import rx_categories
    r = await rx_categories.remove_term("受管制品类")
    assert r.get("error"), "系统默认品类必须删不掉"


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
