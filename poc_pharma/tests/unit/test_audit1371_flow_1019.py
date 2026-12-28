"""「发布流程组」修复锁（审计 → 修 → 打包）。

R1  自动发布进行中不许手动标记（接口 409 + 写入条件带「没在发布中」·界面按钮同步）；收尾按平台逐键合并、不覆盖已标的已发布、
    按合并后的各平台状态重算总状态（不再依赖「仍是已批准」→ 不会卡死在「发布中」）
Y6  每个平台发完立即落库；中途重启的恢复先查适配器的「已发出」记录；先理顺再记结束，理不顺下次补偿再试
Y7  幂等键只取「这个平台会露出的内容 + 它自己的选项」——去掉 TikTok / 改 TikTok 选项，Facebook 不重发、结果未知占位仍有效
Y5  老板当场改 TikTok 选项：安全闸报告的指纹一起换，确认 + 发布全链审查员 0 次
Y8  批准后认领前出错 / 重启 / 指纹对不上 → 草稿退出「待老板确认」（不会永远 409），通知说清楚「请重新提交」
Y9  只能在预览里确认 = 硬边界：单子上要有老板在预览里确认的指纹；命令行只许驳回；查不到单子类型一律拒批
Y12 发布那一步只有平台明确拒绝才算没发出去；临时错误 / 维护 / 认不出 = 结果未知；IG/Threads 查容器已 PUBLISHED 直接定论
G19 「已执行」没记上不误报中断；暂未执行一小时内只通知一次；G20 批准超过 24 小时没开始的不补发
其余：通知来源写代号、执行失败固定人话、诊断文案、审批表建表语句不带开发史叫法、TikTok 留着的签名地址真能拉、图集张数按中转上限
全部替身（内存草稿库 / 假平台 / 假审批表），零真网络、零真库。
"""
from __future__ import annotations

import contextlib
import copy
import json
import re
import sys
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import content_api
from poc_pharma.channels import diagnose, publish_meta, publish_tiktok
from poc_pharma.shared import approval_gate, notify_format
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import publish_approval as pa
from poc_pharma.tests.unit import test_content_center_1018 as cc_t

# 复用三份既有测试的夹具（内存草稿库 / 假审批单 / 真中央 broker + 假平台）
mem = cc_t.mem
tickets = cc_t.tickets
notes = cc_t.notes
marks = cc_t.marks
EMP, BOSS = cc_t.EMP, cc_t.BOSS
_new, _row = cc_t._new, cc_t._row


class _SweepConn:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows, self.sql = rows, ""

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        self.sql = sql
        return self.rows


def _sweep_rows(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]) -> _SweepConn:
    conn = _SweepConn(rows)

    @contextlib.asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield conn

    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _gc)
    return conn


def _started(row: dict[str, Any]) -> dict[str, Any]:
    """审批单 payload 里带「开始执行」标记（模拟执行到一半进程被重启）。"""
    p = json.loads(row["payload"])
    p["exec_started_at"] = "2026-10-19T01:00:00+00:00"
    return {**row, "payload": json.dumps(p)}


def _publishing(row: dict[str, Any], chans: dict[str, Any]) -> None:
    row.update(status="approved", results={"publishing": True, "channels": copy.deepcopy(chans)})


# ═══════════════════ R1 发布中不许标记 / 收尾按平台合并 ═══════════════════
async def test_R1_自动发布进行中_不许标记已发布_界面也不给按钮(mem: Any, tickets: list, notes: list,
                                                     marks: dict) -> None:
    d = await _new(channels=["facebook", "douyin"])
    await pa.submit(EMP, d["id"])
    row = mem.rows[d["id"]]
    _publishing(row, {"facebook": {"state": "publishing"}, "douyin": {"state": "manual"}})
    assert content_api.view(row, EMP)["can"]["mark_published"] is False
    with pytest.raises(HTTPException) as ei:
        await content_api.mark_published(d["id"], content_api.MarkPublishedBody(channels=["douyin"]), user=EMP)
    assert ei.value.status_code == 409 and ei.value.detail == content_api.MSG["mark_publishing"]
    assert mem.rows[d["id"]]["results"]["channels"]["douyin"] == {"state": "manual"}
    assert mem.rows[d["id"]]["status"] == "approved"


async def test_R1_标记的写入条件_读完之后发布开始了就不写(mem: Any, tickets: list, notes: list, marks: dict,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """接口先读后写：读到时没在发布、写的那一刻已经在发布 → 带条件的写入落空 → 409，绝不把发布中的各平台结果整份盖掉。"""
    d = await _new(channels=["facebook", "douyin"])
    await pa.submit(EMP, d["id"])
    row = mem.rows[d["id"]]
    row.update(status="approved", results={"channels": {"facebook": {"state": "failed"}, "douyin": {"state": "manual"}}})
    stale = copy.deepcopy(row)
    _publishing(row, {"facebook": {"state": "publishing"}, "douyin": {"state": "manual"}})   # 新一轮发布开始了
    real_get = mem.get
    n = {"i": 0}

    async def _get(eid: int, did: int) -> dict[str, Any] | None:
        n["i"] += 1
        return copy.deepcopy(stale) if n["i"] == 1 else await real_get(eid, did)
    monkeypatch.setattr(mem, "get", _get)
    with pytest.raises(HTTPException) as ei:
        await content_api.mark_published(d["id"], content_api.MarkPublishedBody(channels=["douyin"]), user=EMP)
    assert ei.value.status_code == 409 and ei.value.detail == content_api.MSG["changed_mark"]
    assert mem.rows[d["id"]]["results"]["channels"]["facebook"] == {"state": "publishing"}, "发布中的结果没被盖掉"
    assert mem.rows[d["id"]]["results"]["publishing"] is True


@pytest.mark.parametrize(("fb_ok", "status_mid", "want"), [
    (False, "partially_published", "partially_published"),   # 自动平台失败：员工标的「已发布」不能被盖回 manual
    (True, "approved", "published"),                          # 状态还没跟上：按合并后的各平台状态重算
])
async def test_R1_收尾按平台合并_不覆盖已标的已发布_按合并后的状态重算_不卡发布中(
        mem: Any, tickets: list, notes: list, marks: dict, monkeypatch: pytest.MonkeyPatch,
        fb_ok: bool, status_mid: str, want: str) -> None:
    d = await _new(channels=["facebook", "douyin"])
    await pa.submit(EMP, d["id"])

    async def _fb(draft: dict[str, Any]) -> dict[str, Any]:
        r = mem.rows[draft["id"]]            # 发布进行中另一处写进来「抖音已手动发布」（旧版标记接口就会这样）
        r["results"]["channels"]["douyin"] = {"state": "published", "manual": True, "by": "小陈"}
        r["status"] = status_mid
        return {"ok": True, "post_id": "fb_1"} if fb_ok else {"ok": False, "error": "x", "kind": "token_invalid"}
    monkeypatch.setitem(pa.ADAPTERS, "facebook", _fb)
    await pa._run(_row(100, mem.rows[d["id"]]), approved=True, by="王老板")
    cur = mem.rows[d["id"]]
    ch = cur["results"]["channels"]
    assert ch["douyin"]["state"] == "published" and ch["douyin"]["manual"] is True
    assert ch["facebook"]["state"] == ("published" if fb_ok else "failed")
    assert cur["results"]["publishing"] is False, "发布中锁一定解开"
    assert cur["status"] == want


# ═══════════════════ Y6 逐平台落库 / 中途重启的恢复 ═══════════════════
async def test_Y6_每个平台发完立即落库_不等全部跑完(mem: Any, tickets: list, notes: list, marks: dict,
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    d = await _new(channels=["facebook", "threads"])
    await pa.submit(EMP, d["id"])
    seen: dict[str, Any] = {}

    async def _fb(draft: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "post_id": "fb_1", "link": "https://www.facebook.com/fb_1"}

    async def _th(draft: dict[str, Any]) -> dict[str, Any]:
        seen.update(copy.deepcopy(mem.rows[draft["id"]]["results"]["channels"]))
        return {"ok": True, "post_id": "th_1"}
    monkeypatch.setitem(pa.ADAPTERS, "facebook", _fb)
    monkeypatch.setitem(pa.ADAPTERS, "threads", _th)
    await pa._run(_row(100, mem.rows[d["id"]]), approved=True, by="王老板")
    assert seen["facebook"]["state"] == "published" and seen["facebook"]["post_id"] == "fb_1", "Facebook 的结果已落库"
    assert seen["threads"]["state"] == "publishing"
    cur = mem.rows[d["id"]]
    assert cur["status"] == "published" and cur["results"]["publishing"] is False


async def test_Y6_中途重启_恢复时先查已发出记录_发了的标已发布_没记录的才算结果未知(
        mem: Any, tickets: list, notes: list, marks: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    d = await _new(channels=["facebook", "threads", "douyin"])
    await pa.submit(EMP, d["id"])
    row = mem.rows[d["id"]]
    _publishing(row, {"facebook": {"state": "publishing"}, "threads": {"state": "publishing"},
                      "douyin": {"state": "manual"}})

    async def _fb_done(draft: dict[str, Any]) -> dict[str, Any] | None:
        return {"post_id": "5001_9", "link": "https://www.facebook.com/5001_9", "at": "2026-10-19T01:00:05+00:00",
                "platform": "facebook"}

    async def _none(draft: dict[str, Any]) -> dict[str, Any] | None:
        return None
    monkeypatch.setitem(pa.DONE_LOOKUPS, "facebook", _fb_done)
    monkeypatch.setitem(pa.DONE_LOOKUPS, "threads", _none)
    conn = _sweep_rows(monkeypatch, [_started(_row(100, row))])
    assert await pa.sweep_unexecuted() == 1
    cur = mem.rows[d["id"]]
    ch = cur["results"]["channels"]
    assert ch["facebook"]["state"] == "published" and ch["facebook"]["post_id"] == "5001_9", "发出去了就是已发布"
    assert ch["threads"]["state"] == "failed" and ch["threads"]["kind"] == "result_unknown"
    assert ch["douyin"] == {"state": "manual"}
    assert cur["results"]["publishing"] is False and cur["status"] == "partially_published"
    assert marks[100] == {"exec_error": "执行中断"} and any("执行中断" in x for x in notes)
    assert "age_s" in conn.sql


async def test_Y6_解锁没成功_不记结束不通知_下次补偿再理(mem: Any, tickets: list, notes: list, marks: dict,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    d = await _new(channels=["facebook"])
    await pa.submit(EMP, d["id"])
    row = mem.rows[d["id"]]
    _publishing(row, {"facebook": {"state": "publishing"}})

    async def _none(draft: dict[str, Any]) -> dict[str, Any] | None:
        return None
    monkeypatch.setitem(pa.DONE_LOOKUPS, "facebook", _none)
    _sweep_rows(monkeypatch, [_started(_row(100, row))])
    real_update = mem.update

    async def _down(*a: Any, **k: Any) -> Any:
        raise RuntimeError("db down")
    monkeypatch.setattr(mem, "update", _down)
    n0 = len(notes)
    await pa.sweep_unexecuted()
    assert 100 not in marks and len(notes) == n0, "没理顺：不记 exec_error（否则补偿巡检再也不碰它）、不通知"
    assert mem.rows[d["id"]]["results"]["publishing"] is True
    monkeypatch.setattr(mem, "update", real_update)
    await pa.sweep_unexecuted()
    cur = mem.rows[d["id"]]
    assert cur["results"]["publishing"] is False and cur["status"] == "failed"
    assert marks[100] == {"exec_error": "执行中断"} and len(notes) == n0 + 1


# ═══════════════════ Y7 幂等键只看本平台内容 ═══════════════════
def test_Y7_幂等键只取本平台会露出的内容和它自己的选项() -> None:
    d = {"eid": 7, "id": 3, "kind": "post", "title": "t", "body": "b", "hashtags": ["x"], "lang": "zh",
         "media": [{"sha256": "a" * 64}], "video": {}, "channels": ["facebook", "tiktok"],
         "platform_opts": {"tiktok": cs.norm_tiktok_opts({"privacy_level": "SELF_ONLY"})}}
    fb = publish_meta.platform_fingerprint(d, "facebook")
    assert publish_meta.platform_fingerprint({**d, "channels": ["facebook"]}, "facebook") == fb, "去掉 TikTok"
    other = {"tiktok": cs.norm_tiktok_opts({"privacy_level": "PUBLIC_TO_EVERYONE"})}
    assert publish_meta.platform_fingerprint({**d, "platform_opts": other}, "facebook") == fb, "改 TikTok 选项"
    assert publish_meta.platform_fingerprint({**d, "body": "b2"}, "facebook") != fb, "正文变了才是新内容"
    assert publish_meta.platform_fingerprint({**d, "media": []}, "facebook") != fb
    assert publish_meta.run_key("facebook", d).startswith("pubmeta:7:3:facebook:")
    t0 = publish_tiktok.run_key(d)
    assert publish_tiktok.run_key({**d, "channels": ["tiktok", "douyin"]}) == t0
    assert publish_tiktok.run_key({**d, "platform_opts": other}) != t0, "TikTok 自己的选项变了 = 新内容"
    assert t0.startswith("pubtt:7:3:")


# ═══════════════════ Y5 当场改选项不再调审查员 ═══════════════════
async def test_Y5_当场改选项_安全闸报告的指纹同一条更新里一起换(mem: Any) -> None:
    d = await _new(channels=["douyin"])
    row = mem.rows[d["id"]]
    row.update(status="pending", approval_id=100, content_hash="old",
               guard={"ok": True, "body_hash": "old", "review": {"state": "pass", "suggestion": ""}})
    out = await cs.rebind_pending_opts(7, d["id"], {"tiktok": {"privacy_level": "SELF_ONLY"}}, ticket=100,
                                       old_hash="old", new_hash="new", results_patch={})
    assert out is not None and out["content_hash"] == "new"
    assert out["guard"]["body_hash"] == "new" and out["guard"]["review"]["state"] == "pass"
    row.update(content_hash="old2", guard={"ok": True, "body_hash": "别的指纹"})
    out2 = await cs.rebind_pending_opts(7, d["id"], {"tiktok": {"privacy_level": "SELF_ONLY"}}, ticket=100,
                                        old_hash="old2", new_hash="new2", results_patch={})
    assert out2 is not None and out2["guard"]["body_hash"] == "别的指纹", "不是这份内容的报告不乱改"
    assert await cs.rebind_pending_opts(7, d["id"], {}, ticket=999, old_hash="new2", new_hash="x",
                                        results_patch={}) is None, "单号对不上什么都不写"
    assert mem.rows[d["id"]]["guard"]["body_hash"] == "别的指纹"


# ═══════════════════ Y8 认领前出错不再卡死 ═══════════════════
async def test_Y8_认领前出错_草稿退出待确认_可以重新提交_通知不露异常原文(
        mem: Any, tickets: list, notes: list, marks: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    d = await _new()
    await pa.submit(EMP, d["id"])
    real_verified = pa._verified

    async def _boom(payload: dict[str, Any], *, ticket: int, eid: Any) -> dict[str, Any]:
        raise RuntimeError("asyncpg postgres://secret@db 连接断了")
    monkeypatch.setattr(pa, "_verified", _boom)
    await pa._run(_row(100, mem.rows[d["id"]]), approved=True, by="王老板")
    cur = mem.rows[d["id"]]
    assert cur["status"] == "draft" and cur["approval_id"] is None, "不再停在「待老板确认」（单子已批准=永远 409）"
    assert marks[100]["exec_error"] == "执行失败"
    assert "secret" not in notes[-1] and "RuntimeError" not in notes[-1] and "已退回草稿，请重新提交" in notes[-1]
    monkeypatch.setattr(pa, "_verified", real_verified)
    again = await pa.submit(EMP, d["id"])
    assert again.get("pending_approval") and again["ticket_id"] == 101


async def test_Y8_单子与草稿指纹对不上_批了也不执行_草稿退出待确认(mem: Any, tickets: list, notes: list,
                                                     marks: dict) -> None:
    """当场改选项时单子换了指纹、草稿没写进去且没换回 → 单子与草稿不一致；老板再确认被批准后执行前核对拦下、草稿退回。"""
    d = await _new()
    await pa.submit(EMP, d["id"])
    row = mem.rows[d["id"]]
    r = _row(100, row, h="f" * 64)
    p = json.loads(r["payload"])
    p["previewed_hash"] = row["content_hash"]
    r["payload"] = json.dumps(p)
    await pa._run(r, approved=True, by="王老板")
    cur = mem.rows[d["id"]]
    assert cur["status"] == "draft" and cur["approval_id"] is None
    assert marks[100]["exec_error"].startswith("内容已改动") and not notes[-1].startswith("✅")


# ═══════════════════ Y9 只能在预览里确认 = 硬边界 ═══════════════════
async def test_Y9_不是在预览里确认的单_一律不执行_补偿巡检也一样(mem: Any, tickets: list, notes: list, marks: dict,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    async def _fb(draft: dict[str, Any]) -> dict[str, Any]:
        calls.append(int(draft["id"]))
        return {"ok": True, "post_id": "x"}
    monkeypatch.setitem(pa.ADAPTERS, "facebook", _fb)
    a = await _new(channels=["facebook", "douyin"], title="A")
    await pa.submit(EMP, a["id"])
    # 命令行 / 旧审批台 / 回滚旧版批过的单：单子上没有「老板在预览里确认的指纹」
    await pa._run(_row(100, mem.rows[a["id"]], previewed=False), approved=True, by="王老板")
    assert calls == [] and mem.rows[a["id"]]["status"] == "draft" and mem.rows[a["id"]]["approval_id"] is None
    assert marks[100]["exec_error"] == "需老板在内容中心预览里确认"
    assert "内容中心预览里确认" in notes[-1] and "已退回草稿" in notes[-1] and not notes[-1].startswith("✅")
    b = await _new(channels=["facebook"], title="B")
    await pa.submit(EMP, b["id"])
    rb = _row(101, mem.rows[b["id"]])
    pb = json.loads(rb["payload"])
    pb["previewed_hash"] = "0" * 64                    # 预览确认的不是这一份
    rb["payload"] = json.dumps(pb)
    await pa._run(rb, approved=True, by="王老板")
    assert calls == [] and mem.rows[b["id"]]["status"] == "draft"
    c = await _new(channels=["facebook"], title="C")
    await pa.submit(EMP, c["id"])
    _sweep_rows(monkeypatch, [_row(102, mem.rows[c["id"]], previewed=False)])
    await pa.sweep_unexecuted()
    assert calls == [] and marks[102]["exec_error"] == "需老板在内容中心预览里确认"


async def test_Y9_预览里确认_先把老板看到的最终指纹写进单子再批_写不进就不批(
        mem: Any, tickets: list, notes: list, marks: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    d = await _new()
    await pa.submit(EMP, d["id"])
    h = mem.rows[d["id"]]["content_hash"]
    order: list[tuple[Any, ...]] = []

    async def _prev(ticket: int, content_hash: str, by: str) -> bool:
        order.append(("previewed", ticket, content_hash, by))
        return True

    async def _decide(ticket: int, *, approved: bool, by: str, comment: str = "", eid: Any = None) -> None:
        order.append(("decide", ticket, approved))
        return None
    monkeypatch.setattr(pa, "mark_previewed", _prev)
    monkeypatch.setattr(approval_gate, "decide", _decide)
    with pytest.raises(HTTPException):
        await content_api.decide_draft(d["id"], content_api.DecideBody(action="approve", content_hash=h), user=BOSS)
    assert order == [("previewed", 100, h, "王老板"), ("decide", 100, True)]
    order.clear()

    async def _no(ticket: int, content_hash: str, by: str) -> bool:
        order.append(("previewed",))
        return False
    monkeypatch.setattr(pa, "mark_previewed", _no)
    with pytest.raises(HTTPException) as ei:
        await content_api.decide_draft(d["id"], content_api.DecideBody(action="approve", content_hash=h), user=BOSS)
    assert ei.value.status_code == 409 and order == [("previewed",)], "写不进单子 = 不批"
    order.clear()
    with pytest.raises(HTTPException):
        await content_api.decide_draft(d["id"], content_api.DecideBody(action="reject"), user=BOSS)
    assert order == [("decide", 100, False)], "驳回不需要预览确认"


async def test_Y9_预览确认写单子的SQL_只认本类单且仍待批(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, tuple[Any, ...]]] = []

    class _C:
        async def fetchval(self, sql: str, *a: Any) -> int:
            seen.append((sql, a))
            return 5

    @contextlib.asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield _C()

    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _gc)
    assert await pa.mark_previewed(5, "h" * 64, "王老板") is True
    sql, args = seen[0]
    assert "status='PENDING'" in sql and "agent=$5" in sql and "previewed_hash" in sql and "previewed_by" in sql
    assert args[0] == 5 and args[1] == "h" * 64 and args[2] == "王老板" and args[4] == "content_pub"
    assert await pa.mark_previewed(0, "h", "x") is False and await pa.mark_previewed(5, "", "x") is False


async def test_Y9_命令行只能驳回发布单_查不到单子类型不批(monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    from poc_pharma.scripts import approval_admin
    monkeypatch.setattr(approval_admin, "load_dotenv", lambda *a, **k: None)   # 别把本机 .env 读进测试进程
    decided: list[tuple[int, bool]] = []
    kind: dict[str, Any] = {"k": "content_pub"}

    async def _agent_of(ticket: int, eid: Any = None) -> str | None:
        return kind["k"]

    async def _decide(ticket: int, *, approved: bool, by: str, comment: str = "", eid: Any = None) -> dict[str, Any]:
        decided.append((ticket, approved))
        return {"ticket_id": ticket, "agent": str(kind["k"] or ""), "status": "APPROVED" if approved else "REJECTED",
                "created_at": datetime.now(UTC), "task_text": "t", "decided_by": by, "comment": comment}

    async def _drain(timeout: float = 900.0) -> None:
        return None
    monkeypatch.setattr(approval_gate, "agent_of", _agent_of)
    monkeypatch.setattr(approval_gate, "decide", _decide)
    monkeypatch.setattr(pa, "drain", _drain)
    monkeypatch.setattr(sys, "argv", ["approval_admin", "approve", "7"])
    assert await approval_admin.main() == 1 and decided == []
    assert "内容中心" in capsys.readouterr().out
    kind["k"] = None                                   # 查询出错
    assert await approval_admin.main() == 1 and decided == []
    assert approval_gate.LOOKUP_FAILED in capsys.readouterr().out
    kind["k"] = "content_pub"
    monkeypatch.setattr(sys, "argv", ["approval_admin", "reject", "7", "--comment", "先不发"])
    assert await approval_admin.main() == 0 and decided == [(7, False)], "驳回不受限"
    kind["k"] = "sales"
    monkeypatch.setattr(sys, "argv", ["approval_admin", "approve", "8"])
    assert await approval_admin.main() == 0 and decided[-1] == (8, True), "别的单照常能批"


async def test_Y9_查不到单子类型_通用审批台与飞书都拒批_按企业查(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api
    from poc_pharma import main as main_mod
    from poc_pharma.shared import rbac, tenant
    decided: list[Any] = []
    asked: list[tuple[int, Any]] = []

    async def _decide(*a: Any, **k: Any) -> None:
        decided.append(a)
        return None

    async def _none(ticket: int, eid: Any = None) -> str | None:
        asked.append((ticket, eid))
        return None
    monkeypatch.setattr(approval_gate, "decide", _decide)
    monkeypatch.setattr(approval_gate, "agent_of", _none)
    with pytest.raises(HTTPException) as ei:
        await dashboard_api.approvals_decide(dashboard_api.ApprovalDecideBody(ticket=9, action="approve"),
                                             user={"role": "boss", "name": "王老板", "enterprise_id": 7})
    assert ei.value.status_code == 409 and ei.value.detail == approval_gate.LOOKUP_FAILED and decided == []
    assert asked == [(9, 7)]
    sent: list[str] = []

    async def _reply(fc: Any, chat_id: str, text: str, **k: Any) -> None:
        sent.append(text)

    async def _eid(**k: Any) -> int:
        return 7
    monkeypatch.setattr(main_mod, "_send_reply", _reply)
    monkeypatch.setattr(rbac, "role_of", lambda oid: "boss")
    monkeypatch.setattr(rbac, "name_of", lambda oid: "王老板")
    monkeypatch.setattr(tenant, "current_eid", _eid)
    await main_mod._do_feishu_approval({"client": None}, "oc_1", "ou_boss", True, 9, "")
    assert decided == [] and sent and approval_gate.LOOKUP_FAILED in sent[-1] and asked[-1] == (9, 7)


async def test_Y9_单子类型查询出错回None_多租户只认本企业(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    seen: list[tuple[str, tuple[Any, ...]]] = []

    class _C:
        async def fetchrow(self, sql: str, *a: Any) -> dict[str, Any]:
            seen.append((sql, a))
            return {"agent": "content_pub"}

    @contextlib.asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield _C()

    async def _multi() -> bool:
        return True
    monkeypatch.setattr(approval_gate, "_schema_ready", True)
    monkeypatch.setattr(approval_gate, "get_connection", _gc)
    monkeypatch.setattr(tenant, "is_multi_tenant", _multi)
    assert await approval_gate.agent_of(3, eid=7) == "content_pub"
    assert "enterprise_id=$2" in seen[-1][0] and seen[-1][1] == (3, 7)
    assert await approval_gate.agent_of(3) == "", "多租户无法归属：当没有这张单"

    @contextlib.asynccontextmanager
    async def _down():  # type: ignore[no-untyped-def]
        raise RuntimeError("db down")
        yield None
    monkeypatch.setattr(approval_gate, "get_connection", _down)
    assert await approval_gate.agent_of(3, eid=7) is None, "出错=None（调用方拒批），不再当成「不是发布单」放过去"


# ═══════════════════ G19 / G20 补偿巡检 ═══════════════════
async def test_G19_其实执行完了只是已执行没记上_补偿补记_不误报中断(mem: Any, tickets: list, notes: list,
                                                     marks: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    d = await _new()
    await pa.submit(EMP, d["id"])
    row = mem.rows[d["id"]]
    row.update(status="approved", results={"channels": {"douyin": {"state": "manual"},
                                                        "xiaohongshu": {"state": "manual"}}})
    _sweep_rows(monkeypatch, [_started(_row(100, row))])
    n0 = len(notes)
    assert await pa.sweep_unexecuted() == 1
    assert marks[100].get("executed_at") and "exec_error" not in marks[100] and len(notes) == n0


async def test_G19_开始标记写不进_一小时内只通知一次(mem: Any, tickets: list, notes: list,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pa, "_DEFER_NOTIFIED", {})
    d = await _new()
    await pa.submit(EMP, d["id"])

    async def _fail(ticket: int, **f: Any) -> bool:
        return False
    monkeypatch.setattr(pa, "_mark", _fail)
    r = _row(9100, mem.rows[d["id"]])
    for _ in range(3):
        await pa._run(r, approved=True, by="王老板")
    assert len([n for n in notes if "暂未执行" in n]) == 1


async def test_G19_中断标记写不进_先不通知_下次写进去再通知一次(mem: Any, tickets: list, notes: list,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[int, dict[str, Any]] = {}
    ok = {"v": False}

    async def _mark(ticket: int, **f: Any) -> bool:
        if "exec_error" in f and not ok["v"]:
            return False
        store.setdefault(ticket, {}).update(f)
        return True
    monkeypatch.setattr(pa, "_mark", _mark)
    d = await _new()
    await pa.submit(EMP, d["id"])
    _sweep_rows(monkeypatch, [_started(_row(100, mem.rows[d["id"]]))])
    n0 = len(notes)
    await pa.sweep_unexecuted()
    assert len(notes) == n0 and 100 not in store
    ok["v"] = True
    await pa.sweep_unexecuted()
    assert store[100] == {"exec_error": "执行中断"} and len([n for n in notes[n0:] if "执行中断" in n]) == 1


async def test_G20_批准超过24小时还没开始_不补发_退回草稿_通知(mem: Any, tickets: list, notes: list, marks: dict,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    async def _fb(draft: dict[str, Any]) -> dict[str, Any]:
        calls.append(int(draft["id"]))
        return {"ok": True, "post_id": "x"}
    monkeypatch.setitem(pa.ADAPTERS, "facebook", _fb)
    a = await _new(channels=["facebook"], title="A")
    await pa.submit(EMP, a["id"])
    b = await _new(channels=["facebook"], title="B")
    await pa.submit(EMP, b["id"])
    old = {**_row(100, mem.rows[a["id"]]), "age_s": pa.SWEEP_MAX_AGE_S + 60}
    fresh = {**_row(101, mem.rows[b["id"]]), "age_s": 3600}
    _sweep_rows(monkeypatch, [old, fresh])
    assert await pa.sweep_unexecuted() == 2
    assert calls == [b["id"]], "只补跑 24 小时以内的"
    assert mem.rows[a["id"]]["status"] == "draft" and marks[100] == {"exec_error": "批准后超过时限未执行"}
    assert any("超过 24 小时" in n and "不会自动发布" in n for n in notes)
    assert mem.rows[b["id"]]["status"] == "published"


# ═══════════════════ 其余：通知来源 / 文案 / 建表语句 / 签名地址 / 图集张数 ═══════════════════
async def test_发布通知来源写代号_通知中心显示内容中心(mem: Any, tickets: list, marks: dict,
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def _notify(text: str, from_agent: str = "team", eid: Any = None) -> bool:
        seen.append(from_agent)
        return True
    from poc_pharma.shared import secretary_outbox
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)
    d = await _new()
    await pa.submit(EMP, d["id"])
    await pa._run(_row(100, mem.rows[d["id"]]), approved=True, by="王老板")
    assert seen == ["content_pub"] and notify_format.agent_display(seen[0]) == "内容中心"


def test_诊断文案_审查员建议不拦_不露中央叫法() -> None:
    assert "建议修改" not in diagnose.KINDS["review_pending"][0]
    for k in diagnose.PUBLISH_KINDS:
        assert "中央" not in "".join(diagnose.KINDS[k][:2]), k
    for k, v in diagnose.PUBLISH_TEXT.items():
        assert "中央" not in "".join(v), k
    assert "服务商的素材中转" in diagnose.PUBLISH_TEXT["webhook_failed"][1]
    assert diagnose.publish_rejected("content_rejected") and not diagnose.publish_rejected("network")
    assert not diagnose.publish_rejected("other") and not diagnose.publish_rejected("platform_error")


def test_审批表建表语句不带开发史叫法() -> None:
    assert not re.search(r"Day\d+", approval_gate._SCHEMA_SQL)


def test_Y14_TikTok图集张数按TikTok上限与中转上限取小() -> None:
    assert publish_tiktok.PHOTO_LIMIT == min(publish_tiktok.PHOTO_MAX, publish_tiktok.RELAY_MAX_FILES) == 35
    assert publish_tiktok.RELAY_MAX_FILES >= publish_tiktok.PHOTO_MAX, "提示文字写的是 35 张：中转上限不能比它小"
    opts = {"tiktok": cs.norm_tiktok_opts({"privacy_level": "SELF_ONLY"})}

    def _imgs(n: int) -> dict[str, Any]:
        return {"kind": "post", "title": "t", "body": "b", "platform_opts": opts,
                "media": [{"kind": "image", "w": 1080, "h": 1080} for _ in range(n)]}
    assert publish_tiktok.MSG["too_many_photos"] in publish_tiktok.option_problems(_imgs(publish_tiktok.PHOTO_LIMIT + 1))
    assert publish_tiktok.MSG["too_many_photos"] not in publish_tiktok.option_problems(_imgs(publish_tiktok.PHOTO_LIMIT))


async def test_带条件写入的SQL_真的带上results键条件(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, tuple[Any, ...]]] = []

    class _C:
        async def execute(self, sql: str, *a: Any) -> None:
            calls.append((sql, a))

        async def fetchrow(self, sql: str, *a: Any) -> None:
            calls.append((sql, a))
            return None

    @contextlib.asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield _C()

    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _gc)
    monkeypatch.setattr(cs, "_DDL_DONE", True)
    chans = {"douyin": {"state": "manual"}}
    assert await cs._PgBackend().update(7, 1, {"results": {"channels": {}}}, merge_results=True,
                                        expect_results={"publishing": None, "channels": chans}) is None
    sql, args = [c for c in calls if "UPDATE content_drafts" in c[0]][0]
    assert "eid=$2" in sql
    assert "(results -> $4::text IS NULL OR results -> $4::text = 'null'::jsonb)" in sql
    assert "results -> $5::text = $6::jsonb" in sql
    assert args[3] == "publishing" and args[4] == "channels" and json.loads(args[5]) == chans
