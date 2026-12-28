"""每条对应审计编号（B 逆向/C 左向/E 前向/F 后向）。原则：能跑行为的跑行为，跑不了的锁源码形状。
"""
from __future__ import annotations

import contextlib
import os
import pathlib
import types

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


async def _ret(v):
    return v


# ── E-1 中央发布链认识别镜像 ────────────────────────────────────────────────
# ── E-2 存量客户：宿主脚本随镜像自更新 + 同版本补装识别镜像 ───────────────────
def test_E2_同版本时清单仍给出本版识别镜像_版本不同绝不给() -> None:
    from poc_pharma.shared import release_manifest as rm
    man = {"version": "1.3.69", "images": {"amd64": {"url": "u", "sha256": "s"}},
           "kbv_images": {"amd64": {"url": "https://x/k.tar.gz", "sha256": "k" * 64}}}

    rm_verify = rm.verify_manifest   # 绕过验签：只测判定分支
    rm.verify_manifest = lambda payload, pub: man   # type: ignore[assignment]
    try:
        same = rm.decide_update("1.3.69", {}, b"", "amd64", now_ts=0)
        assert same["update"] is False and same["kbv_url"] == "https://x/k.tar.gz" and same["kbv_sha256"] == "k" * 64
        newer = rm.decide_update("1.3.70", {}, b"", "amd64", now_ts=0)
        assert newer["update"] is False and "kbv_url" not in newer
    finally:
        rm.verify_manifest = rm_verify   # type: ignore[assignment]


# ── F-8 OTA 验收看全栈 ───────────────────────────────────────────────────────
# ── E-3 价格表结构启动自愈 ──────────────────────────────────────────────────
def test_E3_main启动自愈价格表结构() -> None:
    assert "ensure_price_schema as _eps" in _src("poc_pharma/main.py")


# ── E-4 / E-13 模型下载磁盘预检·没配中央不开 ───────────────────────────────
def test_E4_磁盘不够不下载_状态waiting带人话(monkeypatch, tmp_path) -> None:
    from poc_pharma.shared import model_fetch as mf
    manifest = {"files": [{"path": "kbvision/a.gguf", "size": 10 * (1 << 30), "sha256": "x" * 64, "model": "a"}]}
    monkeypatch.setattr(mf, "fetch_manifest", lambda transport=None: {"manifest": manifest})
    monkeypatch.setattr(mf, "files_for", lambda m, tier: list(m["files"]))
    monkeypatch.setattr(mf, "is_current", lambda root, f, st: False)
    monkeypatch.setattr(mf, "local_tier", lambda: "standard")
    monkeypatch.setattr(mf.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=1 << 30, total=0, used=0))
    called = []
    monkeypatch.setattr(mf, "download_file", lambda *a, **k: called.append(1))
    s = mf.sync(str(tmp_path), "standard")
    assert s["state"] == "waiting" and "磁盘空间不足" in s["error"] and not called


def test_E13_没配中央地址不启动下载循环(monkeypatch) -> None:
    from poc_pharma.shared import model_fetch as mf
    for k in ("MODELS_REMOTE_URL", "SOUL_REMOTE_URL", "ANTHROPIC_BASE_URL", "FF_MODEL_FETCH"):
        monkeypatch.delenv(k, raising=False)
    assert mf.enabled() is False
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.test")
    assert mf.enabled() is True


# ── B-1 / C-2 放行窗只对同一句话 ────────────────────────────────────────────
class _FakeRedis:
    def __init__(self, v):
        self.v = v

    async def get(self, k):
        return self.v


class _FakeConn:
    def __init__(self, text):
        self.text = text

    async def fetchrow(self, sql, *a):
        return {"task_text": self.text}


def _conn_cm(text):
    @contextlib.asynccontextmanager
    async def _cm():
        yield _FakeConn(text)
    return _cm


async def test_B1_放行窗核对原话_换一件事不放(monkeypatch) -> None:
    from poc_pharma.shared import approval_gate as ag
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", lambda: _ret(_FakeRedis(b"77")))
    monkeypatch.setattr(ag, "get_connection", _conn_cm("【改价】把 P001 批发价改成 50 元"))
    assert await ag.grace_matches("oc_1", "【改价】把 P001 批发价改成 50 元") is True
    assert await ag.grace_matches("oc_1", "【改价】把 P001 批发价改成 50元") is True     # 经办人重敲略有出入也认
    assert await ag.grace_matches("oc_1", "【改价】把 P002 批发价改成 1 元") is False     # 蹭窗：另一件事
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", lambda: _ret(_FakeRedis(None)))
    assert await ag.grace_matches("oc_1", "【改价】把 P001 批发价改成 50 元") is False   # 没窗


async def test_B1_改价门_窗开着但不是那句话_照常走审批(monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from poc_pharma.agents.client.capabilities import price_admin as cap
    from poc_pharma.shared import approval_gate as ag
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "grace_matches", AsyncMock(return_value=False))
    # consume_approved 命中的是「放行窗」而不是同文核销 → 不算放行
    monkeypatch.setattr(ag, "consume_approved", AsyncMock(return_value={"ticket_id": 0, "grace": True}))
    monkeypatch.setattr(cap, "_actor", lambda: ("ou_sales", "sales", "小张"))
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_kind", AsyncMock(return_value=""))
    submitted = {}

    async def _submit(chat_id, agent, task, reason, **kw):
        submitted.update(task=task)
        return 99
    monkeypatch.setattr(ag, "submit", _submit)
    r = await cap._gate("【改价】把 P002 批发价改成 1 元")
    assert r is not None and r.get("status") in ("pending_approval", "needs_approval", "refused") or submitted
    assert submitted.get("task") == "【改价】把 P002 批发价改成 1 元" or r.get("status") == "refused"


def test_B1_毛利闸同样只认同一句话() -> None:
    m = _src("poc_pharma/shared/margin_gate.py")
    assert 'not _ok.get("grace") or await approval_gate.grace_matches(chat_id, task)' in m
    c = _src("poc_pharma/agents/client/capabilities/price_admin.py")
    assert "await _grace_open(chat_id, task)" in c and "grace_matches" in c


# ── B-4 / B-5 出厂价只给老板经理 ───────────────────────────────────────────
async def test_B5_护栏文案对非老板不带出厂价数字(monkeypatch) -> None:
    from poc_pharma.db import price_admin as pa
    monkeypatch.setattr(pa, "_resolve_eid", AsyncMockLike(None))
    monkeypatch.setattr(pa, "current_price", AsyncMockLike({"factory_price": 32.0, "wholesale_price": 40.0,
                                                           "retail_price": 50.0, "vip_price": 38.0}))
    w = await pa.change_warnings("P001", {"wholesale_price": 1.0}, hide_factory=True)
    assert any("低于出厂价（亏本）" in x for x in w) and not any("32" in x for x in w)
    w2 = await pa.change_warnings("P001", {"factory_price": 5.0}, hide_factory=True)
    assert any("出厂价变动" in x for x in w2) and not any("32" in x for x in w2)
    w3 = await pa.agreement_warnings("P001", 10.0, hide_factory=True)
    assert any("低于出厂价（亏本）" in x for x in w3) and not any("32" in x for x in w3)
    w4 = await pa.change_warnings("P001", {"wholesale_price": 1.0})   # 老板：照旧带数
    assert any("32" in x for x in w4)


class AsyncMockLike:
    def __init__(self, v):
        self.v = v

    async def __call__(self, *a, **k):
        return self.v


def test_B4_预演与护栏按角色裁剪已接线() -> None:
    pw = _src("poc_pharma/agents/cockpit/capabilities/price_watch.py")
    assert '_rbac.role_of(_subj) not in ("boss", "manager")' in pw and "factory = None" in pw
    c = _src("poc_pharma/agents/client/capabilities/price_admin.py")
    assert c.count("hide_factory=_hide_factory()") == 2


# ── B-2 送判断模型前抹受管制品价格 ─────────────────────────────────────────
async def test_B2_知识库片段送判断模型前过价格红线清洗(monkeypatch) -> None:
    from poc_pharma.shared import judge, judge_slots
    monkeypatch.setenv("FF_JEV", "1")
    monkeypatch.setattr(judge, "enabled", lambda slot: True)
    seen = {}

    async def _scrub(text):
        seen["in"] = text
        return text.replace("¥88", "[价格已隐去]")
    monkeypatch.setattr("poc_pharma.shared.rx_scrub.scrub_text", _scrub)

    async def _ask(facts, questions, slot=""):
        seen["facts"] = facts
        return types.SimpleNamespace(ok=False)   # 没接上=落点静默；这里只看送出去的材料
    monkeypatch.setattr(judge, "ask", _ask)
    await judge_slots.kb_sufficient("它多少钱", "受管制品 批发价 ¥88")
    assert "¥88" not in seen["facts"]["检索到的资料"] and "[价格已隐去]" in seen["facts"]["检索到的资料"]
    seen.clear()
    await judge_slots.selftest_answerable("它多少钱", "受管制品 批发价 ¥88")
    assert "¥88" not in seen["facts"]["检索到的资料"]


# ── C-4 计费上下文 ──────────────────────────────────────────────────────────
# ── C-5 海外通道群聊标记 ─────────────────────────────────────────────────────
def test_C5_海外通道群聊打群标记() -> None:
    r = _src("poc_pharma/channels/router.py")
    assert 'await _col.mark_chat_kind(chat_id, "group")' in r and "if msg.is_group:" in r


# ── F-2 / F-9 先出方案回执 ───────────────────────────────────────────────────
def test_F2_方案回执_后端出_前端只认回执() -> None:
    d = _src("poc_pharma/dashboard_api.py")
    assert 'out["plan_only"] = True' in d and d.count('done_frame["plan_only"] = True') == 2
    assert "plan_degraded = True" in d and 'if r.status_code == 422 and _plan_kw(url, plan_only):' in d
    f = _src("frontend/src/LiquidChat.tsx")
    assert f.count("done?.plan_only !== true") == 1 and f.count("d?.plan_only !== true") == 1
    for lang in ("i18n_en.ts", "i18n_ms.ts"):
        assert "当前服务版本不支持「先出方案」" in _src(f"frontend/src/{lang}")


# ── F-4 / F-5 新前端配旧后端 ────────────────────────────────────────────────
def test_F5_通知只读一条_旧后端不发请求_新后端回显id() -> None:
    a = _src("frontend/src/api.ts")
    assert 'if (id && !(await api.backendAtLeast("1.3.69"))) return { ok: true, local: true };' in a
    assert "backendAtLeast: async (v: string)" in a and "_verCmp(" in a
    d = _src("poc_pharma/dashboard_api.py")
    assert 'return {"ok": await secretary_outbox.center_mark_one(user.get("user_id"), nid), "id": nid}' in d


def test_F4_上传密级旧后端不生效时如实提醒_两壳同款() -> None:
    d = _src("poc_pharma/dashboard_api.py")
    assert '"sensitivity": _sens' in d
    seg = 'r && r.sensitivity === undefined && kbUpLevel !== "内部"'
    assert seg in _src("frontend/src/LiquidModules.tsx") and seg in _src("frontend/src/ModuleDetail.tsx")


# ── F-1 回滚整理脚本 ────────────────────────────────────────────────────────
# ── B-7 / B-8 / E-9 / E-11 ──────────────────────────────────────────────────
def test_B7_价格变更CSV防公式注入() -> None:
    p = _src("poc_pharma/price_api.py")
    assert "w.writerow([_cell(x) for x in line])" in p and '("=", "+", "-", "@", "\\t", "\\r")' in p


# ══════════ G 侧向 / D 右向 / A 正向 ══════════

async def test_G6_带凭证的404不算扫描(monkeypatch) -> None:
    import poc_pharma.main as m
    from poc_pharma.shared import abuse_guard
    noted = []
    monkeypatch.setattr(abuse_guard, "note_nowait", lambda *a, **k: noted.append((a, k)))

    async def _banned(**k):
        return False
    monkeypatch.setattr(abuse_guard, "is_banned", _banned)
    monkeypatch.setattr(abuse_guard, "client_ip", lambda req: "1.2.3.4")

    async def _404(_req):
        return types.SimpleNamespace(status_code=404)
    hdr = {"cf-connecting-ip": "1.2.3.4", "x-session-token": "tok"}
    req = types.SimpleNamespace(headers=hdr, url=types.SimpleNamespace(path="/api/dashboard/not-exist"), cookies={})
    await m._abuse_guard_mw(req, _404)
    assert noted == []   # 新网页配旧后端：带会话的 404 不计数（否则全公司同一出口 IP 80 次即封 30 分钟）
    req2 = types.SimpleNamespace(headers={"cf-connecting-ip": "1.2.3.4"}, url=types.SimpleNamespace(path="/wp-login.php"), cookies={})
    await m._abuse_guard_mw(req2, _404)
    assert noted   # 扫描器照计


async def test_D2_判断模型熔断_连续超时后不再干等(monkeypatch) -> None:
    from poc_pharma.shared import judge
    monkeypatch.setattr(judge, "enabled", lambda slot: True)
    judge._BREAKER.update(fails=0, until=0.0)

    async def _slow(payload, timeout):
        raise TimeoutError()
    monkeypatch.setattr(judge, "_post", _slow)
    for _ in range(3):
        v = await judge.ask("x", {"q": judge.noul("a", true="t", false="f")}, slot="kb", timeout=0.01)
        assert v.ok is False
    import time as _t
    t0 = _t.monotonic()
    v = await judge.ask("x", {"q": judge.noul("a", true="t", false="f")}, slot="kb", timeout=0.01)
    assert v.error == "circuit" and _t.monotonic() - t0 < 0.05
    judge._BREAKER.update(fails=0, until=0.0)


def test_D3_小内存宿主不下模型() -> None:
    from poc_pharma.shared import model_store
    assert model_store.tier_for(8 * 1024, -1) == "off" and model_store.tier_for(16 * 1024, 4 * 1024) == "off"
    assert model_store.tier_for(16 * 1024, -1) == "standard" and "off" in model_store.TIERS


async def test_A1_续办带回产出物_飞书真发文件(monkeypatch) -> None:
    from poc_pharma.shared import approval_gate as ag
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")

    async def ask(url, message, chat_id, operator="", web_uid=""):
        return "报价单已生成", [{"name": "报价单.pdf", "mime": "application/pdf", "b64": "aGVsbG8="}]
    monkeypatch.setattr(ag, "_ask_agent", ask)
    monkeypatch.setattr(ag, "_status_of", lambda t: _ret("CONSUMED"))
    row = {"ticket_id": 7, "agent": "sales", "chat_id": "oc_feishu", "task_text": "给华康出报价单", "requester": "ou_x"}
    r = await ag.resume_after_approval(row)
    assert r["resumed"] and r["attachments"][0]["name"] == "报价单.pdf"
    sent = []

    async def _send(persona, chat_id, path, name):
        sent.append((persona, chat_id, name, os.path.getsize(path)))
        return True
    monkeypatch.setattr("poc_pharma.feishu.group_post.send_file_as_persona", _send)
    texts = []

    async def _post(persona, chat_id, text):
        texts.append(text)
        return True
    monkeypatch.setattr("poc_pharma.feishu.group_post.post_as_persona", _post)
    assert await ag.notify_requester(row, approved=True, by="老板") is True
    # 飞书回执用会话所属机器人发；没记过是哪个机器人 → 先试单子所属同事（Aria）的，再 Nova
    assert sent == [("sales", "oc_feishu", "报价单.pdf", 5)] and "没发出来" not in texts[0]
    # dash 会话放不下文件：如实告诉经办人怎么拿（回执只给发起人本人）
    got = {}

    async def _ns(text, **kw):
        got[kw.get("to_uid")] = text
        return True
    monkeypatch.setattr("poc_pharma.shared.secretary_outbox.notify_secretary", _ns)
    await ag.notify_requester({**row, "chat_id": "dash:1:4:main"}, approved=True, by="老板")
    assert "生成了 1 份文件" in got[4]


async def test_A2_续办那轮跳过复述确认护栏(monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from poc_pharma.agents.client.capabilities import price_admin as cap
    from poc_pharma.shared import approval_gate as ag
    monkeypatch.setattr(ag, "has_approved", AsyncMock(return_value=True))
    monkeypatch.setattr(cap.pa, "change_warnings", AsyncMock(return_value=["批发价 ¥1.00 低于出厂价（亏本）"]))
    monkeypatch.setattr(cap, "_gate", AsyncMock(return_value=None))
    monkeypatch.setattr(cap, "_resolve_product", AsyncMock(return_value=({"product_id": "P1", "product_name": "甲", "category": "普通"}, "")))
    monkeypatch.setattr(cap, "_rx_blocked", AsyncMock(return_value=False))
    monkeypatch.setattr(cap, "_actor", lambda: ("ou_s", "sales", "小张"))
    monkeypatch.setattr(cap.pa, "add_price", AsyncMock(return_value={"ok": True, "row": {"price_id": 9}}))
    monkeypatch.setattr(cap, "_emit", AsyncMock(return_value=None))
    r = await cap.set_product_price("P1", wholesale_price=1.0, confirm=False)
    assert r.get("status") == "ok", r   # 老板已批过这句话 → 不再 needs_confirm


def test_A3_A4_A5_A9_A10_A11_面板改价钩子_恢复日_流式捞回_文案() -> None:
    p = _src("poc_pharma/price_api.py")
    assert p.count("price_events.on_bulk_price_change(") == 2 and p.count("price_events.on_price_changed(") == 2
    assert "async def on_bulk_price_change(" in _src("poc_pharma/shared/price_events.py")
    from datetime import date

    from poc_pharma.db.db_client import is_off_shelf
    assert is_off_shelf({"status": "off_shelf", "off_shelf_until": date(2026, 10, 20)}, date(2026, 10, 20)) is False
    assert is_off_shelf({"status": "off_shelf", "off_shelf_until": date(2026, 10, 20)}, date(2026, 10, 19)) is True
    sb = _src("poc_pharma/shared/service_base.py")
    assert sb.count('_am.set_query(request.message or "")') == 2   # 非流式 + 流式
    mf = _src("poc_pharma/shared/model_fetch.py")
    assert 'os.getenv("ANTHROPIC_BASE_URL")' not in mf
    assert "明天起" not in _src("poc_pharma/agents/client/capabilities/price_admin.py")
    assert "明天起" not in _src("poc_pharma/agents/client/tool_runner.py")
    assert 'who = _actor()[2] or "老板批准·自动续办"' in _src("poc_pharma/agents/client/capabilities/price_agreements.py")
    pa = _src("poc_pharma/db/price_admin.py")
    assert "CURRENT_DATE" not in pa.split("async def set_agreement_min_qty")[1].split("async def agreement_min_qty")[0]
