"""对话剪辑第 1 处：稿子正在等老板确认（审批中 pending）时，改之前先问一句。

锁住：
① 审批中的稿子：edit / undo 不带 confirm_withdraw → 不写库（一个字节都不动）、不撤单，抛 NeedsConfirmError（409·原话「这条正在等老板确认，
   改了要重新确认，确定改吗？」）；带 confirm_withdraw → 改并撤单（与以前「改了就撤」同一结果）。
② 改了等于没改 → 不问、不写；操作本身不合法 → 先说不合法的原因（不先问）；打开时还是草稿、写库前一刻被提交了 → 照样先问、不撤单。
③ 不在审批中的稿子（草稿 / 已批准 / 被拦…）：带不带 confirm_withdraw 结果逐字一致（行为一字不变）。
④ Aria：edit_video / undo_video_edit 回 needs_confirm + question（不是 error·不改不撤）；员工确认后 confirm_withdraw=true 才改；
   只认真正的 true（字符串 "true" 不算）；工具描述写清「原话问、不能替员工确认」；schema 只加 confirm_withdraw（不进 required），
   create_short_video / submit_for_publish 不动（旧锁照跑）。
⑤ 端点：不带确认 409 + 原话；带了才改。界面：剪辑描述面板点改 / 撤回先弹 uiConfirm（项目统一确认框），确定后才带 confirm_withdraw；
   后端先问的 409 也补问一次；审批中面板不再整块禁用。
不调真实 AI；成片模块用替身。
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import video_edit_api
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import video_edit as ve
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_chatedit as t1

mem = cc.mem
tickets = cc.tickets
actor = cc.actor
withdrawn = t1.withdrawn
EMP, BOSS = cc.EMP, cc.BOSS
ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
ASK = "这条正在等老板确认，改了要重新确认，确定改吗？"
EXAMPLE = t1.EXAMPLE


async def _pending(**kw: Any) -> dict[str, Any]:
    """一条正在等老板确认的短视频草稿（审批单号 100）。"""
    d = await t1._vdraft(**kw)
    cs._backend.rows[d["id"]].update(status="pending", guard={"ok": True}, approval_id=100, content_hash="locked")
    return await cs.get(7, d["id"])


def test_问的那一句_原话() -> None:
    assert ve.MSG["needs_confirm"] == ASK
    assert issubclass(ve.NeedsConfirmError, cs.ContentError) and ve.NeedsConfirmError.status == 409
    assert ve.NeedsConfirmError.code == "needs_confirm"


# ═══ ① 审批中：不带确认 = 一个字节都不动；带确认 = 改并撤单 ═══════════════════════
async def test_审批中_不带确认_不写库不撤单_带确认才改并撤单(mem: cc.MemBackend, withdrawn: list) -> None:
    d = await _pending()
    before = copy.deepcopy(mem.rows[d["id"]])
    with pytest.raises(ve.NeedsConfirmError, match=ASK):
        await ve.edit(EMP, 7, d["id"], EXAMPLE)
    with pytest.raises(ve.NeedsConfirmError):
        await ve.edit(EMP, 7, d["id"], EXAMPLE, preview=True)
    assert mem.rows[d["id"]] == before and withdrawn == [], "没带确认：不写库、不撤单、不排预览"
    res = await ve.edit(EMP, 7, d["id"], EXAMPLE, confirm_withdraw=True)
    row = await cs.get(7, d["id"])
    assert res["changed"] and res["rev"] == 1 and row["status"] == "draft" and row["guard"] is None
    assert withdrawn == [(7, 100)], "确认之后：改了、审批单撤回"


async def test_审批中_撤回上一步也先问(mem: cc.MemBackend, withdrawn: list) -> None:
    d = await t1._vdraft()
    await ve.edit(EMP, 7, d["id"], [{"op": "set_aspect", "aspect": "1:1"}])
    mem.rows[d["id"]].update(status="pending", approval_id=101, content_hash="locked")
    before = copy.deepcopy(mem.rows[d["id"]])
    for kw in ({}, {"to_rev": 0}):
        with pytest.raises(ve.NeedsConfirmError, match=ASK):
            await ve.undo(EMP, 7, d["id"], **kw)
    assert mem.rows[d["id"]] == before and withdrawn == []
    r = await ve.undo(EMP, 7, d["id"], confirm_withdraw=True)
    row = await cs.get(7, d["id"])
    assert r["rev"] == 2 and r["back_to"] == 0 and row["status"] == "draft" and withdrawn == [(7, 101)]


async def test_审批中_改了等于没改不问_不合法先说原因(mem: cc.MemBackend, withdrawn: list) -> None:
    d = await _pending()
    before = copy.deepcopy(mem.rows[d["id"]])
    same = await ve.edit(EMP, 7, d["id"], [{"op": "set_aspect", "aspect": "9:16"}])
    assert same["changed"] is False and mem.rows[d["id"]] == before, "改了等于没改：不问、不写、不撤"
    with pytest.raises(ve.EditError, match="剪完只剩"):
        await ve.edit(EMP, 7, d["id"], [{"op": "trim", "shot": 1, "head_sec": 9}])
    with pytest.raises(ve.EditError, match="没有可以撤回的修改"):
        await ve.undo(EMP, 7, d["id"])
    assert mem.rows[d["id"]] == before and withdrawn == []


async def test_打开时是草稿_写库前一刻被提交了_照样先问不撤单(mem: cc.MemBackend, withdrawn: list,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    d = await t1._vdraft()
    real = ve._write
    flipped: list[int] = []

    async def _racy(user: dict[str, Any], dd: dict[str, Any], new: dict[str, Any], ops: list[str]) -> Any:
        if not flipped:      # 第一次写之前：库里刚被别人提交成审批中（带条件的写入会失败 → 重读重算）
            flipped.append(1)
            mem.rows[dd["id"]].update(status="pending", approval_id=102, content_hash="locked")
        return await real(user, dd, new, ops)

    monkeypatch.setattr(ve, "_write", _racy)
    with pytest.raises(ve.NeedsConfirmError):
        await ve.edit(EMP, 7, d["id"], EXAMPLE)
    row = await cs.get(7, d["id"])
    assert row["status"] == "pending" and ve.rev_of(row) == 0 and withdrawn == []


# ═══ ③ 不在审批中：带不带 confirm_withdraw 一字不变 ════════════════════════════
@pytest.mark.parametrize("status", ["draft", "ready", "blocked", "approved", "rejected"])
async def test_不在审批中_行为一字不变(mem: cc.MemBackend, withdrawn: list, status: str) -> None:
    rows = []
    for flag in (False, True):
        d = await t1._vdraft()
        mem.rows[d["id"]].update(status=status)
        res = await ve.edit(EMP, 7, d["id"], EXAMPLE, confirm_withdraw=flag)
        await ve.edit(EMP, 7, d["id"], [{"op": "set_caption", "shot": 1, "text": "再改一句"}], confirm_withdraw=flag)
        u = await ve.undo(EMP, 7, d["id"], confirm_withdraw=flag)
        row = await cs.get(7, d["id"])
        rows.append((res["changed"], res["rev"], u["rev"], u["back_to"], row["status"], row["video"]["spec"],
                     [h["ops"] for h in row["video"]["edit"]["history"]]))
    assert rows[0] == rows[1], f"{status}：带不带确认结果一致"
    assert rows[0][4] == "draft" and withdrawn == [], "不是审批中：没有单可撤"


# ═══ ④ Aria 工具 ═══════════════════════════════════════════════════════════
async def test_Aria_审批中先回needs_confirm_员工确认后才改(mem: cc.MemBackend, actor: dict, withdrawn: list) -> None:
    from poc_pharma.agents.sales.capabilities import chat_edit as ce
    d = await _pending()
    before = copy.deepcopy(mem.rows[d["id"]])
    r = await ce.edit_video(d["id"], EXAMPLE)
    assert r["ok"] is False and r["needs_confirm"] is True and r["question"] == ASK and r["draft_id"] == d["id"]
    assert "error" not in r, "不是报错：描述里「返回 error 不要重复调用」不能挡住确认后的那一次"
    assert "原话" in r["note"] and "confirm_withdraw=true" in r["note"] and "替员工确认" in r["note"]
    no = await ce.edit_video(d["id"], EXAMPLE, confirm_withdraw="true")      # type: ignore[arg-type]
    assert no.get("needs_confirm") is True, "只认真正的 true（字符串不算确认）"
    assert mem.rows[d["id"]] == before and withdrawn == [], "第一次调用：不改、不撤单"
    ok = await ce.edit_video(d["id"], EXAMPLE, preview=False, confirm_withdraw=True)
    assert ok["ok"] and ok["changed"] and ok["rev"] == 1 and ok["status"] == "draft" and withdrawn == [(7, 100)]
    assert "回到草稿" in ok["note"] and "老板重新确认" in ok["note"]


async def test_Aria_撤回也先问(mem: cc.MemBackend, actor: dict, withdrawn: list) -> None:
    from poc_pharma.agents.sales.capabilities import chat_edit as ce
    d = await t1._vdraft()
    await ce.edit_video(d["id"], [{"op": "set_aspect", "aspect": "1:1"}], preview=False)
    mem.rows[d["id"]].update(status="pending", approval_id=103, content_hash="locked")
    before = copy.deepcopy(mem.rows[d["id"]])
    r = await ce.undo_video_edit(d["id"])
    assert r["ok"] is False and r["needs_confirm"] is True and r["question"] == ASK
    assert mem.rows[d["id"]] == before and withdrawn == []
    u = await ce.undo_video_edit(d["id"], confirm_withdraw=True)
    assert u["ok"] and u["back_to"] == 0 and withdrawn == [(7, 103)]


async def test_Aria_不在审批中_一次就改(mem: cc.MemBackend, actor: dict, withdrawn: list) -> None:
    from poc_pharma.agents.sales.capabilities import chat_edit as ce
    d = await t1._vdraft()
    r = await ce.edit_video(d["id"], EXAMPLE, preview=False)
    assert r["ok"] and r["changed"] and "needs_confirm" not in r and withdrawn == []


def _tools() -> dict[str, dict[str, Any]]:
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    return {t["name"]: t for t in SALES_TOOLS}


def test_工具描述_原话问_不能替员工确认_schema只加确认项() -> None:
    t = _tools()
    for n in ("edit_video", "undo_video_edit"):
        desc = t[n]["description"]
        assert "needs_confirm" in desc and "question 原话问员工" in desc and "confirm_withdraw=true" in desc, n
        assert "不能自己替员工确认" in desc and "员工明确说确定改之后" in desc, n
        assert '"' not in desc and "本描述不构成执行许可" in desc, n
        prop = t[n]["input_schema"]["properties"]["confirm_withdraw"]
        assert prop["type"] == "boolean" and "needs_confirm" in prop["description"] and "首次调用不传" in prop["description"]
        assert "confirm_withdraw" not in t[n]["input_schema"]["required"], "首次调用不传"
    assert t["edit_video"]["input_schema"]["required"] == ["draft_id", "ops"]
    assert t["undo_video_edit"]["input_schema"]["required"] == ["draft_id"]
    assert set(t["undo_video_edit"]["input_schema"]["properties"]) == {"draft_id", "to_rev", "confirm_withdraw"}
    assert set(t["edit_video"]["input_schema"]["properties"]) == {"draft_id", "ops", "base_rev", "preview",
                                                                 "confirm_withdraw"}
    assert "confirm_withdraw" not in t["render_video_edit"]["input_schema"]["properties"], "出片不改内容：不涉及"
    assert t["edit_video"]["input_schema"]["properties"]["confirm_withdraw"] is not \
        t["undo_video_edit"]["input_schema"]["properties"]["confirm_withdraw"], "两份 schema 不共用同一个字典"


async def test_工具分发_带确认参数走得通(mem: cc.MemBackend, actor: dict, withdrawn: list) -> None:
    from poc_pharma.agents.sales.tool_runner import run_tool
    d = await _pending()
    r = await run_tool("edit_video", {"draft_id": d["id"], "ops": EXAMPLE, "preview": False})
    assert r.get("needs_confirm") is True and withdrawn == []
    r2 = await run_tool("edit_video", {"draft_id": d["id"], "ops": EXAMPLE, "preview": False, "confirm_withdraw": True})
    assert r2["ok"] and r2["changed"] and withdrawn == [(7, 100)]


# ═══ ⑤ 端点与界面 ════════════════════════════════════════════════════════════
async def test_端点_不带确认409原话_带了才改(mem: cc.MemBackend, withdrawn: list) -> None:
    d = await _pending()
    before = copy.deepcopy(mem.rows[d["id"]])
    ops = [video_edit_api.EditOpBody(**o) for o in EXAMPLE]
    with pytest.raises(HTTPException) as ei:
        await video_edit_api.post_edit(d["id"], video_edit_api.EditBody(ops=ops, base_rev=0), user=EMP)
    assert ei.value.status_code == 409 and ei.value.detail == ASK
    with pytest.raises(HTTPException) as ei:
        await video_edit_api.post_undo(d["id"], video_edit_api.EditUndoBody(), user=EMP)
    assert ei.value.status_code == 400, "没有可撤回的：先说不合法的原因"
    assert mem.rows[d["id"]] == before and withdrawn == []
    r = await video_edit_api.post_edit(d["id"], video_edit_api.EditBody(ops=ops, base_rev=0, confirm_withdraw=True),
                                       user=EMP)
    assert r["changed"] and r["draft"]["status"] == "draft" and withdrawn == [(7, 100)]
    mem.rows[d["id"]].update(status="pending", approval_id=104, content_hash="locked")
    with pytest.raises(HTTPException) as ei:
        await video_edit_api.post_undo(d["id"], video_edit_api.EditUndoBody(), user=EMP)
    assert ei.value.status_code == 409 and ei.value.detail == ASK
    u = await video_edit_api.post_undo(d["id"], video_edit_api.EditUndoBody(confirm_withdraw=True), user=EMP)
    assert u["back_to"] == 0 and withdrawn == [(7, 100), (7, 104)]


def test_请求体进OpenAPI_前端类型带上确认项() -> None:
    spec = json.loads((ROOT / "frontend" / "openapi.json").read_text(encoding="utf-8"))
    for s in ("EditBody", "EditUndoBody"):
        p = spec["components"]["schemas"][s]["properties"]["confirm_withdraw"]
        assert p["type"] == "boolean" and p.get("default") is False, s
    gen = (SRC / "api-types.gen.ts").read_text(encoding="utf-8")
    for s in ("EditBody", "EditUndoBody"):
        seg = gen[gen.index(f"        {s}: {{"):]
        seg = seg[:seg.index("\n        };")]
        assert "confirm_withdraw: boolean;" in seg, s   # 有默认值的字段生成为必填（前端恒带布尔值）


def test_界面_审批中点改先弹确认框_确定后才带确认() -> None:
    src = (SRC / "VideoEdit.tsx").read_text(encoding="utf-8")
    cc_tsx = (SRC / "ContentCenter.tsx").read_text(encoding="utf-8")
    m = re.search(r'export const PENDING_ASK = "([^"]+)";', src)
    assert m and m.group(1) == ve.MSG["needs_confirm"], "界面问的那一句与后端逐字一致（后端 409 detail 据此识别）"
    assert 'import { uiConfirm } from "./confirm";' in src, "复用项目统一的确认框（confirm.tsx·替换原生 window.confirm）"
    send = src[src.index("const send = async"):src.index("const op1 =")]
    i_ask = send.index("uiConfirm(t(PENDING_ASK))")
    i_post = send.index("contentApi.edit(cur.id, body)")
    assert i_ask < i_post and "confirm_withdraw: pend }" in send, "先问，确定了才带确认发出（不是审批中 = false）"
    assert "isPendingAsk(e0)" in send and "confirm_withdraw: true }" in send, "后端先问的 409：补问一次再发"
    undo = src[src.index("const undo = async"):src.index("if (!d || (!ed && !err)) return null;")]
    assert undo.index("uiConfirm(t(PENDING_ASK))") < undo.index("contentApi.editUndo(d.id, ub)")
    assert "confirm_withdraw: pend }" in undo and "isPendingAsk(e0)" in undo
    assert "canEdit={canEdit && !pending}" not in cc_tsx and \
        "<VideoEditPanel d={d} demo={demo} toast={toast} canEdit={canEdit} " in cc_tsx, "审批中面板不再整块禁用（点改先问）"
    assert not re.search(r"window\.confirm", src), "不用原生确认框"


def test_词典_问的那一句英马都有() -> None:
    en, ms = t1._keys("i18n_en.ts"), t1._keys("i18n_ms.ts")
    assert ASK in en and ASK in ms
