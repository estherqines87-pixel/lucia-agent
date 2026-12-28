"""端到端深度健康探测测试。

deep_check 真摸 DB/Redis(+LLM)；probe_and_alert 失败才报、Redis 去重；全程 best-effort 绝不抛。
挡的雷=「容器活着但哑了」(进程在·依赖断/Claude 不通)。
"""
from __future__ import annotations

from poc_pharma.shared import health_probe


async def test_deep_check_all_ok(monkeypatch):
    async def ok():
        return True, ""
    monkeypatch.setattr(health_probe, "_check_db", ok)
    monkeypatch.setattr(health_probe, "_check_redis", ok)
    monkeypatch.setattr(health_probe, "_check_llm", ok)
    res = await health_probe.deep_check(check_llm=True)
    assert res["ok"] is True and res["db"] and res["redis"] and res["llm"]
    assert "ms" in res


async def test_deep_check_skips_llm_by_default(monkeypatch):
    async def ok():
        return True, ""

    async def boom():
        raise AssertionError("不该被调用")

    monkeypatch.setattr(health_probe, "_check_db", ok)
    monkeypatch.setattr(health_probe, "_check_redis", ok)
    monkeypatch.setattr(health_probe, "_check_llm", boom)   # check_llm=False 不该调 LLM
    res = await health_probe.deep_check()                    # 默认不查 LLM
    assert res["ok"] is True and res["llm"] is None


async def test_deep_check_db_down(monkeypatch):
    async def ok():
        return True, ""

    async def bad():
        return False, "ConnectionError"

    monkeypatch.setattr(health_probe, "_check_db", bad)
    monkeypatch.setattr(health_probe, "_check_redis", ok)
    res = await health_probe.deep_check(check_llm=False)
    assert res["ok"] is False and res["db"] is False
    assert res["detail"]["db"] == "ConnectionError"


async def test_probe_and_alert_fires_once(monkeypatch):
    # LLM 不通 → 告警一次；去重放行第一次、挡住第二次
    async def ok():
        return True, ""

    async def llm_bad():
        return False, "APIError"

    monkeypatch.setattr(health_probe, "_check_db", ok)
    monkeypatch.setattr(health_probe, "_check_redis", ok)
    monkeypatch.setattr(health_probe, "_check_llm", llm_bad)

    allow = {"first": True}

    async def fake_should_alert(key, window_secs=1800):
        v = allow["first"]
        allow["first"] = False
        return v

    sent = []

    async def fake_notify(text):
        sent.append(text)
        return True

    monkeypatch.setattr(health_probe, "_should_alert", fake_should_alert)
    import poc_pharma.shared.ops_notify as on
    monkeypatch.setattr(on, "notify_oncall", fake_notify)

    r1 = await health_probe.probe_and_alert(check_llm=True)
    r2 = await health_probe.probe_and_alert(check_llm=True)
    # #2 新契约:llm 失败=中央的事,不再拖垮 ok(防升级体检误杀回滚)——但告警必须照发
    assert r1["ok"] is True and r1["llm"] is False
    assert r2["ok"] is True and r2["llm"] is False
    assert len(sent) == 1                       # 去重：同故障只报一次
    # 客户可见告警=人话·零内部术语（不泄 db/redis/llm/detail/异常名/实例名）
    for leak in ("llm", "db", "redis", "detail", "APIError", "实例", "BadRequest"):
        assert leak not in sent[0], f"告警泄露内部术语「{leak}」：{sent[0]}"
    assert "恢复" in sent[0] or "自检" in sent[0]   # 仍是一条有意义的告警


async def test_probe_and_alert_silent_when_ok(monkeypatch):
    async def ok():
        return True, ""
    monkeypatch.setattr(health_probe, "_check_db", ok)
    monkeypatch.setattr(health_probe, "_check_redis", ok)
    monkeypatch.setattr(health_probe, "_check_llm", ok)
    sent = []
    import poc_pharma.shared.ops_notify as on
    monkeypatch.setattr(on, "notify_oncall", lambda t: sent.append(t))
    res = await health_probe.probe_and_alert(check_llm=True)
    assert res["ok"] is True and sent == []     # 正常→不报警


async def test_probe_never_raises(monkeypatch):
    async def boom():
        raise RuntimeError("db blew up")
    monkeypatch.setattr(health_probe, "_check_db", boom)
    res = await health_probe.probe_and_alert(check_llm=False)   # 探测内部炸也不抛
    assert res["ok"] is False


async def test_should_alert_edge_triggered_no_spam(monkeypatch):
    """边沿触发去重：持续故障只报一次，不再每窗刷屏。"""
    store: dict = {}

    class _FakeRedis:
        async def set(self, k, v, nx=False, ex=None):
            if nx and k in store:
                return False
            store[k] = v
            return True

        async def expire(self, k, secs):
            return k in store

    async def _r():
        return _FakeRedis()

    from poc_pharma.shared import webauth
    monkeypatch.setattr(webauth, "_get_redis", _r)

    # 同一故障 key 连报 5 次：只有第一次返回 True（报），其余持续故障续命→静默
    results = [await health_probe._should_alert("local:llm") for _ in range(5)]
    assert results == [True, False, False, False, False], f"边沿触发失败：{results}"
