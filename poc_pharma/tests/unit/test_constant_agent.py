"""常态Agent（隐形设备代理）测试：能力注册表/任务分发/机器身份/杂活/飞书能力。

钉死：
  1. run_task 统一兜底——未知能力/未就绪桩/handler 抛错都返回结构化失败，绝不炸调用方。
  2. 机器身份复用防护层（attestation），best-effort（取不到不炸）。
  3. kb_onboarding 杂活 = 常态Agent 能力；onboarding 委托它、行为不变。
  4. feishu_config 能力：校验失败不存；校验通过才存 + 热生效。
"""
from __future__ import annotations

from poc_pharma.shared import constant_agent as ca


async def test_capabilities_骨架六项_就绪状态():
    caps = {c["name"]: c for c in ca.capabilities()}
    assert set(caps) >= {"kb_onboarding", "feishu_config", "ops_selfheal",
                         "auto_update", "env_probe", "data_rollup"}
    assert caps["kb_onboarding"]["ready"] and caps["feishu_config"]["ready"]
    assert caps["auto_update"]["ready"] and caps["ops_selfheal"]["ready"]  # 接线
    assert not caps["env_probe"]["ready"]      # 仍是预留桩


async def test_run_task_未知能力():
    r = await ca.run_task("不存在的能力")
    assert not r["ok"] and "未知" in r["error"]


async def test_run_task_预留桩_礼貌拒绝():
    r = await ca.run_task("env_probe")             # 仍是预留桩
    assert not r["ok"] and "就绪" in r["error"]


async def test_run_task_handler抛错兜底(monkeypatch):
    async def _boom(params):
        raise RuntimeError("boom")
    ca.register("_test_boom", _boom, ready=True, desc="测试")
    try:
        r = await ca.run_task("_test_boom")
        assert not r["ok"] and r["capability"] == "_test_boom"
        assert r["error"] == "RuntimeError"          # 不炸穿，结构化返回
    finally:
        ca._CAPS.pop("_test_boom", None)


async def test_run_task_留痕(monkeypatch):
    async def _ok(params):
        return {"ok": True, "note": "done"}
    ca.register("_test_ok", _ok, ready=True)
    try:
        await ca.run_task("_test_ok")
        assert ca._LAST["_test_ok"]["ok"] and ca._LAST["_test_ok"]["note"] == "done"
    finally:
        ca._CAPS.pop("_test_ok", None)
        ca._LAST.pop("_test_ok", None)


# ── kb_onboarding 杂活能力 ──

def _mock_kb(monkeypatch, sources: list[str], chunks: int = 3):
    import poc_pharma.shared.knowledge_base as kb

    async def _ensure():
        return None

    async def _list(scope):
        return [{"source_name": n, "chunk_count": chunks} for n in sources] if scope == "internal" else []

    monkeypatch.setattr(kb, "ensure_kb_schema", _ensure)
    monkeypatch.setattr(kb, "list_sources", _list)


async def test_kb_onboarding_真数分类核实(monkeypatch):
    _mock_kb(monkeypatch, ["a.pdf", "b.pdf"])
    r = await ca.run_task("kb_onboarding")
    assert r["ok"]
    res = r["result"]
    assert res["total"] == 2 and res["internal"] == 2 and res["bad"] == 0


async def test_kb_onboarding_坏片计入bad(monkeypatch):
    _mock_kb(monkeypatch, ["a.pdf"], chunks=0)   # 没切片=没真入库
    r = await ca.run_task("kb_onboarding")
    assert r["result"]["bad"] == 1


# ── feishu_config 能力 ──

async def test_feishu_config_校验失败不存(monkeypatch):
    from poc_pharma.shared import feishu_provision as fp

    async def _val(app_id, secret):
        return False, "飞书拒绝了该凭证"

    saved = {"n": 0}

    async def _save(*a, **k):
        saved["n"] += 1
        return True

    monkeypatch.setattr(fp, "validate_credentials", _val)
    monkeypatch.setattr(fp, "save_credentials", _save)
    r = await ca.run_task("feishu_config", {"role": "sales", "app_id": "cli_x", "app_secret": "s" * 20})
    assert not r["ok"] and saved["n"] == 0        # 没校验过 → 绝不存


async def test_feishu_config_校验通过_存并热生效(monkeypatch):
    from poc_pharma.shared import feishu_provision as fp

    hit = {"save": 0, "notify": 0}

    async def _val(app_id, secret):
        return True, ""

    async def _save(role, app_id, secret, vtoken=""):
        hit["save"] += 1
        return True

    async def _notify():
        hit["notify"] += 1

    monkeypatch.setattr(fp, "validate_credentials", _val)
    monkeypatch.setattr(fp, "save_credentials", _save)
    monkeypatch.setattr(fp, "notify_change", _notify)
    r = await ca.run_task("feishu_config", {"role": "sales", "app_id": "cli_x", "app_secret": "s" * 20})
    assert r["ok"] and hit["save"] == 1 and hit["notify"] == 1   # 存+热生效各一次


# ── 厂商侧自检端点（仅厂商可见·客户不可见）──
