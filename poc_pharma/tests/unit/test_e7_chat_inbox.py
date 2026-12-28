# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""（中央英文实测）：批准后自动续办的那一轮回到原会话（不刷新 / 刷新后都看得到）。

原来续办的回复只进服务端对话记录（hub_transcript）与通知；网页 / 桌面对话中枢的会话是前端存的（本机 + 云同步），
原会话里看不到。现在（复用现有云同步，不另起推送）：
- 续办办成了 → approval_gate._hub_note_resume 顺带给发起人本人记一条「待并入」（shared/chat_inbox）：同事回复（再过一遍价格红线
  文本侧）+ 文件按引用（upload_vault·只本人能取）+「审批单 #N 批准后自动续办」标记；
- GET /api/dashboard/chat-sync 有待并入的才多 inbox 键；?only=inbox 只给这几条（收到新通知 / 窗口回到前台时前端轻量拉）；
- 前端 chatInbox.mergeInbox 按条目编号并进对应会话（两个外壳同一份）：重复拉不重复；删过的会话不复活；
- 只给会话本人；服务器记着删过的会话不记、不给；前端推墓碑时连带删；删账户连带删（当场 + 每天补删）；
- 应急总闸 CHAT_RESUME_INBOX=0 = 与改前一样。
- 加密存：消息正文用 field_crypto（CONVO_ENC_KEY）加密入库；没钥匙 → 不记；换了钥匙解不开 / 不是加密串 → 不给。
"""
from __future__ import annotations

import inspect
import json
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import chat_inbox as ci
from poc_pharma.shared import field_crypto as fc
from poc_pharma.shared import hub_transcript as ht

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
CHAT = "dash:18:7:c49"
USER = {"user_id": 7, "enterprise_id": 18, "role": "sales", "account": "13800000007"}
REF = {"id": "a" * 32, "name": "Quotation_SampleTrading.pdf", "mime": "application/pdf", "size": 9, "days": 90}


KEY = __import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key().decode()   # 测试时现生成的钥匙


def _seal(obj: Any) -> str:
    return fc.encrypt(json.dumps(obj, ensure_ascii=False))


def _plain(blob: str) -> Any:
    assert blob.startswith("enc:v1:"), "待并入条目加密存"
    return json.loads(fc.decrypt(blob))


@pytest.fixture
def box(monkeypatch):
    monkeypatch.setenv("CONVO_ENC_KEY", KEY)
    fc._reset_for_test()
    mem = ci.use_memory()
    hmem = ht.MemBackend()
    monkeypatch.setattr(ht, "_backend", hmem)
    monkeypatch.delenv("CHAT_RESUME_INBOX", raising=False)
    stored: list[tuple[Any, ...]] = []

    async def _store(user: dict[str, Any], name: str, mime: str, raw: bytes, conv: str) -> dict[str, Any] | None:
        stored.append((user, name, mime, raw, conv))
        return dict(REF, name=name, size=len(raw))
    from poc_pharma.shared import upload_vault
    monkeypatch.setattr(upload_vault, "store_output", _store)
    yield mem, hmem, stored
    ci.use_postgres()
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    fc._reset_for_test()


def _row(t: int = 55, chat: str = CHAT, agent: str = "sales") -> dict[str, Any]:
    return {"ticket_id": t, "chat_id": chat, "agent": agent, "task_text": "这单再让 5 个点，特批一下", "decided_by": "老王"}


def _out(reply: str = "已按批准的 5% 出了新报价单。", atts: list[Any] | None = None, resumed: bool = True) -> dict[str, Any]:
    return {"resumed": resumed, "reply": reply, "attachments": atts or [], "state": "done" if resumed else "not_run"}


# ══════════════ 记 ══════════════
async def test_续办办成_给发起人本人记一条_文件按引用(box):
    mem, _h, stored = box
    import base64
    att = {"name": "报价单_示例贸易.pdf", "mime": "application/pdf", "b64": base64.b64encode(b"%PDF-1.4 x").decode()}
    assert await ci.add_resume(_row(), _out(atts=[att, {"name": "过大.pdf", "too_large": True}]))
    assert len(mem.rows) == 1
    r = mem.rows[0]
    assert (r["enterprise_id"], r["user_id"], r["conv_id"], r["mid"]) == (18, 7, "c49", "apv55")
    msg = _plain(r["msg"])
    assert "已按批准" not in r["msg"] and "报价单_示例贸易" not in r["msg"], "库里看不到回复原文与文件名"
    assert msg == {"role": "ai", "agent": "aria", "text": "已按批准的 5% 出了新报价单。", "resume": {"t": 55},
                   "atts": [{"name": "报价单_示例贸易.pdf", "mime": "application/pdf", "size": 10,
                             "ref": dict(REF, name="报价单_示例贸易.pdf", size=10)}]}
    assert "b64" not in r["msg"], "文件内容不进待并入条目（只留引用）"
    assert stored[0][0] == {"enterprise_id": 18, "user_id": 7} and stored[0][4] == "c49", "文件存给会话本人、挂在原会话"
    assert not await ci.add_resume(_row(), _out()), "同一张单只记一次"


@pytest.mark.parametrize("row, out", [
    (_row(), _out(resumed=False)),                         # 没办成（没核销 / 被拦）
    (_row(), _out(reply="   ")),                           # 没有回复
    (_row(chat="oc_feishu_group"), _out()),                # 飞书等渠道发起的单：回执照旧按渠道发
    (_row(chat="dash:18:7:main"), _out()),                 # 老界面混在一起的会话号
    (_row(chat="dash:18:7:sys:api1"), _out()),             # 系统会话
    ({"chat_id": CHAT, "agent": "sales"}, _out()),         # 没单号
])
async def test_不该记的几种(box, row, out):
    assert not await ci.add_resume(row, out) and box[0].rows == []


async def test_删过的会话不记_读不出删除记录也不记_总闸关不记(box, monkeypatch):
    mem, hmem, _ = box
    hmem.deleted[(7, "c49")] = (18, datetime.now(UTC))
    assert not await ci.add_resume(_row(), _out())

    async def boom(eid: int, uid: int) -> dict[str, Any]:
        raise RuntimeError("db down")
    hmem.deleted.clear()
    monkeypatch.setattr(hmem, "deleted_map", boom)
    assert not await ci.add_resume(_row(), _out()), "宁可只在通知里看到，也不往可能删过的会话里塞"
    monkeypatch.undo()
    monkeypatch.setattr(ht, "_backend", hmem)
    monkeypatch.setenv("CHAT_RESUME_INBOX", "0")
    assert not await ci.add_resume(_row(), _out()) and mem.rows == []


async def test_没钥匙不记_换了钥匙解不开的不给(box, monkeypatch):
    mem, _h, stored = box
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    fc._reset_for_test()
    import base64
    att = {"name": "q.pdf", "mime": "application/pdf", "b64": base64.b64encode(b"%PDF").decode()}
    assert not await ci.add_resume(_row(), _out(atts=[att])) and mem.rows == [] and stored == [], \
        "没钥匙：不记、文件也不存（照 upload_vault 没钥匙就不存那一边·不退化成明文）"
    monkeypatch.setenv("CONVO_ENC_KEY", KEY)
    fc._reset_for_test()
    assert await ci.add_resume(_row(), _out())
    assert len(await ci.pull(USER)) == 1
    from cryptography.fernet import Fernet
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())   # 换了钥匙
    fc._reset_for_test()
    assert await ci.pull(USER) == [], "解不开的当没有（不把占位话术给前端）"
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    fc._reset_for_test()
    assert await ci.pull(USER) == [], "没钥匙：一条都不给"


async def test_回复再过一遍价格红线文本侧(box, monkeypatch):
    from poc_pharma.shared import rx_scrub
    seen: list[str] = []

    async def _scrub(text: str) -> str:
        seen.append(text)
        return text.replace("镇静剂X ¥12.00", "镇静剂X【依规不显示】")
    monkeypatch.setattr(rx_scrub, "scrub_text", _scrub)
    await ci.add_resume(_row(), _out(reply="镇静剂X ¥12.00"))
    assert seen == ["镇静剂X ¥12.00"] and _plain(box[0].rows[0]["msg"])["text"] == "镇静剂X【依规不显示】"


# ══════════════ 给 ══════════════
async def test_只给会话本人_删过的会话不给_过期不给_坏条目跳过(box):
    mem, hmem, _ = box
    now = int(time.time() * 1000)
    mem.rows += [
        {"enterprise_id": 18, "user_id": 7, "conv_id": "c49", "mid": "apv55", "msg": _seal({"text": "a"}), "created_ms": now},
        {"enterprise_id": 18, "user_id": 7, "conv_id": "cgone", "mid": "apv56", "msg": _seal({"text": "b"}), "created_ms": now},
        {"enterprise_id": 18, "user_id": 7, "conv_id": "c49", "mid": "apv57", "msg": fc.encrypt("not json"), "created_ms": now},
        {"enterprise_id": 18, "user_id": 7, "conv_id": "c49", "mid": "apv61", "msg": json.dumps({"text": "明文"}),
         "created_ms": now},                                          # 没加密的一律不认
        {"enterprise_id": 18, "user_id": 7, "conv_id": "c49", "mid": "apv58", "msg": _seal({"text": "old"}),
         "created_ms": now - 31 * 86400_000},
        {"enterprise_id": 18, "user_id": 8, "conv_id": "c49", "mid": "apv59", "msg": _seal({"text": "别人的"}), "created_ms": now},
        {"enterprise_id": 19, "user_id": 7, "conv_id": "c49", "mid": "apv60", "msg": _seal({"text": "别家企业"}),
         "created_ms": now},
    ]
    hmem.deleted[(7, "cgone")] = (18, datetime.now(UTC))
    got = await ci.pull(USER)
    assert [g["id"] for g in got] == ["apv55"] and got[0] == {"id": "apv55", "conv": "c49", "ts": now, "msg": {"text": "a"}}
    for who in ({**USER, "role": "vendor"}, {**USER, "legacy": True}, {"user_id": 7}, {}):
        assert await ci.pull(who) == []


async def test_读不出删除记录_这次一条都不给(box, monkeypatch):
    mem, hmem, _ = box
    await ci.add_resume(_row(), _out())

    async def boom(eid: int, uid: int) -> dict[str, Any]:
        raise RuntimeError("db down")
    monkeypatch.setattr(hmem, "deleted_map", boom)
    assert await ci.pull(USER) == []


async def test_墓碑连带删_删账户连带删(box):
    mem, _h, _ = box
    await ci.add_resume(_row(55), _out())
    await ci.add_resume(_row(56, chat="dash:18:7:c50"), _out())
    await ci.add_resume(_row(57, chat="dash:18:8:c49"), _out())
    later = int(time.time() * 1000) + 1000
    assert await ci.forget_convs(18, 7, {"c49": later, "bad": "x"}) == 1
    assert sorted(r["mid"] for r in mem.rows) == ["apv56", "apv57"]
    assert await ci.forget_convs(18, 7, {"c50": 1}) == 0, "删除时刻早于这条 = 不动（墓碑在前、条目在后的不会有：服务器不记删过的会话）"
    assert await ci.forget_user(7) == 1 and [r["mid"] for r in mem.rows] == ["apv57"]


# ══════════════ 接线：续办 / 云同步接口 / 删账户 ══════════════
async def test_续办链路_resume_after_approval_顺带记进原会话(box, monkeypatch):
    async def _ask(url: str, message: str, chat_id: str, operator: str = "", web_uid: str = "") -> tuple[str, list[Any]]:
        return "Done: new quotation with the approved 5% off.", []

    async def _status(t: int) -> str:
        return "CONSUMED"

    async def _none(*a: Any, **k: Any) -> Any:
        return None
    monkeypatch.setattr(ag, "_ask_agent", _ask)
    monkeypatch.setattr(ag, "_status_of", _status)
    monkeypatch.setattr(ag, "_ticket_mark", _none)
    monkeypatch.setattr(ag, "_mark_payload", _none)
    monkeypatch.setattr(ag, "_worklog_resume", _none)
    monkeypatch.setenv("FF_CONVO_CONTINUITY", "0")
    res = await ag.resume_after_approval(dict(_row(), requester_uid=7, enterprise_id=18))
    assert res["state"] == "done"
    got = await ci.pull(USER)
    assert got and got[0]["msg"]["text"] == "Done: new quotation with the approved 5% off." and got[0]["msg"]["resume"] == {"t": 55}
    src = inspect.getsource(ag._hub_note_resume)
    assert src.index("_chat_inbox_resume(row, out)") < src.index("_ht.enabled()"), "对话连续性关着也照样回到原会话"


async def test_云同步接口_有待并入才多一个键_只要这几条的轻量拉(box, monkeypatch):
    from poc_pharma import dashboard_api as da

    class _Conn:
        async def execute(self, *a: Any) -> str:
            return "OK"

        async def fetchrow(self, sql: str, *a: Any) -> Any:
            return {"data": '{"v":2,"convs":[],"dels":{}}', "updated_at": 5}

    class _CM:
        async def __aenter__(self) -> _Conn:
            return _Conn()

        async def __aexit__(self, *a: Any) -> bool:
            return False
    monkeypatch.setattr(da.db_client, "get_connection", lambda: _CM())
    plain = await da.conversations_pull(user=dict(USER))
    assert plain == {"data": '{"v":2,"convs":[],"dels":{}}', "updated_at": 5}, "没有待并入：回包与改前一样"
    await ci.add_resume(_row(), _out())
    full = await da.conversations_pull(user=dict(USER))
    assert full["data"] and [x["id"] for x in full["inbox"]] == ["apv55"]
    light = await da.conversations_pull(only="inbox", user=dict(USER))
    assert set(light) == {"inbox"} and light["inbox"][0]["conv"] == "c49"

    class _Bad:
        async def __aenter__(self) -> Any:
            raise ConnectionError("db down")

        async def __aexit__(self, *a: Any) -> bool:
            return False
    monkeypatch.setattr(da.db_client, "get_connection", lambda: _Bad())
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        await da.conversations_pull(user=dict(USER))
    assert e.value.status_code == 503, "库故障照旧 503（不伪装成从没同步过）"
    assert "chat_inbox.forget_convs(eid, uid, eff)" in inspect.getsource(da._hub_sync_dels)


def test_删账户_当场连带与每天补删():
    from poc_pharma.shared import account_lifecycle as al
    assert "chat_inbox.forget_user(uid)" in inspect.getsource(al.execute_deletion)
    assert ("inbox", "chat_inbox", "forget_user") in al._COMPENSATE_STEPS
    assert '"inbox": 0' in inspect.getsource(al.compensate_once)


def test_建表走ddl_guard_语句含唯一键():
    assert "ddl_guard.run(conn, _DDL" in inspect.getsource(ci._PgBackend._ensure)
    assert "UNIQUE (user_id, mid)" in ci._DDL[0] and ci.KEEP_DAYS == 30 and ci.PER_USER_MAX == 50


# ══════════════ 前端：两个外壳同一套 ══════════════
_NODE_CHECK = r"""
import { mergeInbox, cleanInboxMsg, convKey } from "__SRC__";
const now = 1_800_000_000_000;
const ID = "a".repeat(32);
const base = [
  { id: "c49", title: "示例贸易报价", agent: "team", updated: now - 5000, msgs: [{ role: "user", text: "这单再让 5 个点" }] },
  { id: "c50", title: "别的", agent: "team", updated: now - 1000, msgs: [] },
];
const item = { id: "apv55", conv: "c49", ts: now - 100, msg: { role: "user", agent: "aria", text: "已按批准的 5% 出了新报价单", resume: { t: 55 },
  atts: [{ name: "q.pdf", mime: "application/pdf", size: 9, ref: { id: ID, name: "q.pdf", mime: "application/pdf", size: 9, days: 90 } },
         { name: "坏引用", ref: { id: "../../etc" } }, { name: "没引用.pdf", b64: "QUJD" }], extra: "<script>" } };
const out = {};
const m1 = mergeInbox(base, [item], {}, now);
out.first = m1[0];
out.order = m1.map((c) => c.id);
out.again = mergeInbox(m1, [item], {}, now) === m1;
out.empty = mergeInbox(base, [], {}, now) === base && mergeInbox(base, null, {}, now) === base;
out.dead = mergeInbox(base, [item], { c49: now - 999999 }, now) === base;
out.deadDash = mergeInbox([{ id: "c-49", msgs: [], updated: 1 }], [item], { "c-49": 5 }, now).length;
out.created = mergeInbox(base, [{ ...item, id: "apv56", conv: "cnew" }], {}, now).find((c) => c.id === "cnew");
out.tooOld = mergeInbox(base, [{ ...item, id: "apv57", conv: "cold", ts: now - 8 * 86400000 }], {}, now) === base;
out.bad = mergeInbox(base, [{ id: "x y", conv: "c49", ts: now, msg: { text: "a" } }, { id: "apv1", conv: "c49", ts: 0, msg: { text: "a" } },
  { id: "apv2", conv: "c49", ts: now, msg: { text: "   " } }, { id: "apv3", conv: "../x", ts: now, msg: { text: "a" } }, null], {}, now) === base;
out.key = convKey("c-49_x");
out.agentBad = cleanInboxMsg({ text: "x", agent: "<img>" }, "apv9").agent;
console.log(JSON.stringify(out));
"""


def test_前端合并_去重_墓碑不复活_缺会话只建近7天的_node真跑(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node")
    js = tmp_path / "check.mjs"
    js.write_text(_NODE_CHECK.replace("__SRC__", (SRC / "chatInbox.ts").as_uri()), encoding="utf-8")
    run = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    out = json.loads(run.stdout.strip().splitlines()[-1])
    first = out["first"]
    assert first["id"] == "c49" and out["order"] == ["c49", "c50"], "并进去的会话更新时间往前提"
    last = first["msgs"][-1]
    assert last == {"role": "ai", "agent": "aria", "text": "已按批准的 5% 出了新报价单", "sid": "apv55", "resume": {"t": 55},
                    "atts": [{"name": "q.pdf", "mime": "application/pdf", "size": 9,
                              "ref": {"id": "a" * 32, "name": "q.pdf", "mime": "application/pdf", "size": 9, "days": 90}}]}
    assert first["msgs"][0] == {"role": "user", "text": "这单再让 5 个点"}, "原来的消息一条不动"
    assert out["again"] and out["empty"] and out["dead"] and out["tooOld"] and out["bad"]
    assert out["deadDash"] == 1, "墓碑按服务器写法比对（c-49 ≙ c49）：删过的不复活"
    assert out["created"]["msgs"][0]["sid"] == "apv56" and out["created"]["title"] == "已按批准的 5% 出了新报价单"
    assert out["key"] == "c49x" and out["agentBad"] == "nova"


def test_前端_两个外壳都接上_挂载时并_收到通知与回到前台时轻量拉_显示续办标记():
    for f in ("LiquidChat.tsx", "ChatHub.tsx"):
        s = (SRC / f).read_text(encoding="utf-8")
        assert 'import { mergeInbox } from "./chatInbox";' in s, f
        assert "mergeInbox(mergeConvs(cs, remote, dl), r?.inbox, dl)" in s, f
        assert "if (!r?.data) { if (r?.inbox) setConvs((cs) => mergeInbox(cs, r.inbox, getDels()));" in s, f
        assert 'window.addEventListener("qk-notify-new", pullInbox);' in s and 'window.addEventListener("focus", onFocus);' in s, f
        assert "api.convsInbox()" in s and 'tf("审批单 #{n} 批准后自动续办", { n: m.resume.t })' in s, f
        assert "resume?: { t: number };" in s and "sid?: string;" in s, f
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    assert 'convsInbox: () => req("/api/dashboard/chat-sync?only=inbox"),' in api
    nw = (SRC / "NotifyWatcher.tsx").read_text(encoding="utf-8")
    assert 'if (got) { try { window.dispatchEvent(new CustomEvent("qk-notify-new"));' in nw, "旧外壳也广播新通知"
    for d in ("i18n_en.ts", "i18n_ms.ts"):
        assert '"审批单 #{n} 批准后自动续办": "' in (SRC / d).read_text(encoding="utf-8"), d
