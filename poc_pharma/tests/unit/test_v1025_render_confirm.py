"""锁（本机出片断开后改派）。

规则：① 先等同一台电脑 REASSIGN_S；② 还没回来 → 别的合格电脑（不花积分·不问）；③ 都没有、服务器有原片 → 要扣积分时（hosted 且计费
总开关开着）停在「等员工确认」+ 通知草稿主人（大约扣 N 积分·N 按这条规格用 compute_billing 估）；员工点「用服务器出片」才交服务器并照常扣分；
点「继续等」或不理 → 继续等，期间原来那台回来 / 任何合格电脑上线照常自动接单；④ 最多等 WAIT_MAX_S 标失败提示重新出片。
私有化 / 计费总开关关着 = 不扣分 → 不问、直接交服务器（与以前逐字节同一条路）。

反证：没确认绝不交服务器、绝不扣分、绝不叫成片循环；确认时积分不够 → 402 照现有提示拦下（也不扣分、不出片）。
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import content_api, dashboard_api
from poc_pharma.shared import compute_billing as cb
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import local_render as lr
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_local_render as base

mem = cc.mem
env = base.env
EMP, EMP2, BOSS = cc.EMP, cc.EMP2, cc.BOSS
SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
rnd = base.rnd


async def _disconnected(env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch,
                        seen: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """派给员工电脑 → 领单 → 合盖（租约过期）→ 等够 REASSIGN_S 还没回来。服务器手上有全部原片（图片在服务器上）。"""
    base.fake_server_render(monkeypatch, seen, duration=60.0)
    a = await base.new_agent(EMP, "小陈的笔记本")
    d = await base.img_draft(EMP, title="新品短片")
    await cj.queue_render(7, d["id"], {"res": "1080p", "end_card": None})
    row = await base.claim_and_run(mem)
    assert rnd(row)["where"] == "desktop"
    await lr.accept(a["agent"], row["id"], rnd(row)["job"])
    env["clock"][0] += lr.LEASE_S + 1
    await lr.reap_once()                                   # → 等同一台回来
    env["clock"][0] += lr.REASSIGN_S + 1
    await lr.reap_once()                                   # → 没有别的电脑 → 要扣分 → 先问
    return a, await cs.get(7, row["id"])


def _offline(env: dict[str, Any], a: dict[str, Any]) -> None:
    env["agents"].rows[a["agent_id"]]["seen_at"] = 0.0


# ══ ③ 停在等确认：没确认绝不交服务器、绝不扣分 ════════════════════════════
async def test_没确认_绝不交服务器_绝不扣分_一直等到最长等待标失败(env: dict[str, Any], mem: cc.MemBackend,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    a, row = await _disconnected(env, mem, monkeypatch, seen)
    r = rnd(row)
    assert r["state"] == "running" and r["where"] == "wait" and r["wait_reason"] == "confirm"
    assert r["confirm_why"] == "offline" and r["confirm_wait"] is False
    kicks0 = len(env["kicks"])
    for _ in range(60):                                    # 不理它：收回循环跑很多轮、时间一直往前走
        env["clock"][0] += lr.WAIT_MAX_S / 50
        _offline(env, a)
        await lr.reap_once()
        r = rnd(await cs.get(7, row["id"]))
        if r["state"] != "running":
            break
        assert r["wait_reason"] == "confirm" and r.get("target") != "server"
    assert len(env["kicks"]) == kicks0, "没确认：一次都没叫成片循环"
    assert await mem.claim_render(cj._claim_stamp()) is None, "没确认：队列里没有交给服务器的活"
    assert seen == [] and env["ledger"].deducted == [], "没确认：服务器没出片、一分没扣"
    assert r["state"] == "failed" and r["error"] == lr.MSG["confirm_timeout"]
    assert len(env["notes"]) == 1, "只通知一次（收回循环每轮都看这条，不能每 15 秒推一条）"


async def test_通知草稿主人_带估算积分_估算与真扣同一公式(env: dict[str, Any], mem: cc.MemBackend,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _disconnected(env, mem, monkeypatch)
    r = rnd(row)
    rspec, _s, _p = await lr.build_job(row)
    n = int(cb.points_float(cb.render_cost_usd(rspec, lr.expected_duration(rspec))) + 0.999999)
    assert r["est_points"] == max(1, n) and r["est_points"] == await cb.estimate_render(7, rspec, lr.expected_duration(rspec))
    text, src, eid = env["notes"][0]
    assert src == "content_pub" and eid == 7, "来源=内容中心·按企业分桶"
    assert text == lr.MSG["confirm_notify"].replace("{x}", "新品短片").replace("{n}", str(r["est_points"]))


async def test_员工确认用服务器出片_才交服务器_照常扣分(env: dict[str, Any], mem: cc.MemBackend,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    a, row = await _disconnected(env, mem, monkeypatch, seen)
    assert env["ledger"].deducted == []
    out = await lr.confirm_server(7, row["id"], "server", by="小陈")
    assert out["next"] == "server"
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "queued" and r["target"] == "server" and r["confirmed_by"] == "小陈"
    row2 = await base.claim_and_run(mem)
    assert rnd(row2)["state"] == "done" and len(seen) == 1, "target=server：服务器出，不再派给电脑"
    assert [x[2:] for x in env["ledger"].deducted] == [("compute_render", "视频出片")]


async def test_确认时积分不够_照现有提示拦下_不交服务器不扣分(env: dict[str, Any], mem: cc.MemBackend,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    a, row = await _disconnected(env, mem, monkeypatch, seen)
    env["ledger"].ok = False
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.confirm_server(7, row["id"], "server")
    assert ei.value.status == 402 and str(ei.value) == cb.MSG["no_points_render"]
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "running" and r["wait_reason"] == "confirm", "还在等确认（充值后可以再点）"
    assert seen == [] and env["ledger"].deducted == []
    env["ledger"].ok = True
    assert (await lr.confirm_server(7, row["id"], "server"))["next"] == "server"


async def test_继续等_原来那台回来自动接着出_不问不扣(env: dict[str, Any], mem: cc.MemBackend,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _disconnected(env, mem, monkeypatch)
    assert (await lr.confirm_server(7, row["id"], "wait"))["next"] == "wait"
    r = rnd(await cs.get(7, row["id"]))
    assert r["wait_reason"] == "confirm" and r["confirm_wait"] is True
    env["clock"][0] += 1800
    await lr.beat(EMP, a["agent"], {})                     # 半小时后开机
    await lr.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["where"] == "desktop" and r["agent"] == a["agent_id"] and r["attempt"] == 2
    assert env["ledger"].deducted == []


async def test_不理它_别的合格电脑上线_照常自动接单(env: dict[str, Any], mem: cc.MemBackend,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _disconnected(env, mem, monkeypatch)
    env["clock"][0] += 600
    _offline(env, a)
    b = await base.new_agent(EMP, "台式机")                # 另一台合格电脑上线
    await lr.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["where"] == "desktop" and r["agent"] == b["agent_id"] and env["ledger"].deducted == []
    with pytest.raises(lr.LocalRenderError) as ei:         # 已经有电脑接了：再点确认 = 不用确认了
        await lr.confirm_server(7, row["id"], "server")
    assert ei.value.status == 409 and str(ei.value) == lr.MSG["confirm_gone"]


async def test_拒单_领单超时_也先问_界面说法不同(env: dict[str, Any], mem: cc.MemBackend,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    base.fake_server_render(monkeypatch)
    a = await base.new_agent(EMP)
    d = await base.img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await base.claim_and_run(mem)
    env["clock"][0] += lr.ACCEPT_S + 1                      # 派了没人领
    _offline(env, a)
    await lr.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["wait_reason"] == "confirm" and r["confirm_why"] == "other"


# ══ 不扣分的形态：不问、直接交服务器（零变化）══════════════════════════════
async def test_私有化_断开等够了_不问_直接交服务器_不扣分(env: dict[str, Any], mem: cc.MemBackend,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_RENDER", "desktop_first")
    base.fake_server_render(monkeypatch)
    a = await base.new_agent(EMP)
    d = await base.img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await base.claim_and_run(mem)
    monkeypatch.setenv("FF_MULTI_TENANT", "0")              # 私有化
    await lr.accept(a["agent"], row["id"], rnd(row)["job"])
    env["clock"][0] += lr.LEASE_S + 1
    await lr.reap_once()
    env["clock"][0] += lr.REASSIGN_S + 1
    await lr.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "queued" and r["target"] == "server" and "est_points" not in r and env["notes"] == []
    assert env["ledger"].state_calls == 0, "私有化：钱包碰都不碰"


async def test_计费总开关关着_不问_直接交服务器(env: dict[str, Any], mem: cc.MemBackend,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPUTE_BILLING", "0")
    a, row = await _disconnected(env, mem, monkeypatch)
    r = rnd(row)
    assert r["state"] == "queued" and r["target"] == "server" and env["notes"] == []


# ══ 端点 ═══════════════════════════════════════════════════════════════════
def _client(user: dict[str, Any]) -> TestClient:
    app = FastAPI()
    app.include_router(content_api.router)

    async def _u() -> dict[str, Any]:
        return user

    app.dependency_overrides[dashboard_api.current_user] = _u
    return TestClient(app)


async def test_端点_确认_继续等_别人的草稿404_不在等确认409_积分不够402(env: dict[str, Any], mem: cc.MemBackend,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _disconnected(env, mem, monkeypatch)
    did = row["id"]
    u = f"/api/content/drafts/{did}/render/server"
    assert _client(EMP2).post(u, json={"choice": "server"}).status_code == 404, "别人的草稿：不暴露存在"
    assert _client(EMP).post(u, json={"choice": "evil"}).status_code == 400
    env["ledger"].ok = False
    r = _client(EMP).post(u, json={"choice": "server"})
    assert r.status_code == 402 and r.json()["detail"] == cb.MSG["no_points_render"]
    assert r.headers.get("X-QK-402") == "points", "积分不足（不是断供）：前端不弹全屏拦截"
    env["ledger"].ok = True
    r = _client(EMP).post(u, json={"choice": "wait"})
    assert r.status_code == 200 and r.json()["next"] == "wait"
    v = r.json()["render"]
    assert v["wait_reason"] == "confirm" and v["confirm_wait"] is True and "confirm_by" not in v and "agent" not in v
    r = _client(BOSS).post(u, json={"choice": "server"})   # 老板也看得到这条草稿：也能替员工点
    assert r.status_code == 200 and r.json()["next"] == "server" and r.json()["render"]["state"] == "queued"
    assert "confirmed_by" not in r.json()["render"]
    r = _client(EMP).post(u, json={"choice": "server"})
    assert r.status_code == 409 and r.json()["detail"] == lr.MSG["confirm_gone"]


# ══ 静态锁：钩子位置 / 前端按钮 / 三语 ═══════════════════════════════════════
def test_交服务器之前先问_钩子在_reconsider里_按计费判定() -> None:
    src = inspect.getsource(lr._reconsider)
    i_bill, i_ask, i_srv = src.index("compute_billing.billable"), src.index("_ask_server("), src.index("_to_server(draft)")
    assert i_bill < i_ask < i_srv, "要扣分 → 先问；不扣分才直接交服务器"
    reap = inspect.getsource(lr.reap_once)
    conf = reap[reap.index('r.get("wait_reason") == "confirm"'):]
    conf = conf[:conf.index("else:   # no_agent")]
    assert "_to_server" not in conf and "_reconsider" not in conf, "等确认期间收回循环绝不交服务器"
    assert "confirm_timeout" in conf and "_assign" in conf


def test_前端_草稿里有确认按钮_三语齐全() -> None:
    s = (SRC / "ContentCenter.tsx").read_text(encoding="utf-8")
    assert 'v.render?.wait_reason === "confirm"' in s and "contentApi.renderServer(d.id, choice)" in s
    assert 't("用服务器出片")' in s and 't("继续等")' in s
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    assert "/render/server" in api
    import re
    keys = {n: set(re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', (SRC / n).read_text(encoding="utf-8"), re.M))
            for n in ("i18n_en.ts", "i18n_ms.ts")}
    for k in ("confirm_ask", "confirm_ask_other", "confirm_waiting", "confirm_notify", "confirm_timeout", "confirm_gone"):
        for n, ks in keys.items():
            assert lr.MSG[k] in ks, (n, k)
    for k in ("用服务器出片", "继续等", "已改用服务器出片，出好后这里会自动更新", "好的，继续等电脑重新上线"):
        for n, ks in keys.items():
            assert k in ks, (n, k)
