# ruff: noqa: N802
"""自动催收邮件出厂开——会给客户的客户发邮件，所以每一道保险都有锁：

① 只有企业接了自己的邮箱才发（没接 / 多企业托管环境 → 一封不发、也不发提醒）；
② 只发给人发过一次、记下了邮箱的客户；14 天内不重复；每天封顶；
③ 所催金额达到大额审批线（按系统里的应收合计·`risk_check` 一字不改）/ 金额显示不出来 → 每封先审批；批了下一轮才发、只发一次；
   没批不重复建单；被驳回按 14 天规矩；自动起的稿之后由人点发送也绕不过；
④ 每封发出前问自动化熔断（暂停 / 到上限 / 企业调严成要审批 / 判不了 → 不发），发完记 AI 工作日志；
⑤ 首封提醒 + 24 小时可关窗口：第一轮只告诉老板「何时发给谁、去哪关」、一封不发；提醒没送到 → 窗口不起算；
   窗口里关掉 → 一封不发；关了再开 → 重新提醒重新等；
⑥ 开关出厂开、进升级提醒（写明会给客户发邮件、去哪关）；动作登记进自动化分级表；Argus 数据去向有这一行。
"""
from __future__ import annotations

import hashlib
import inspect
from datetime import timedelta
from typing import Any

import pytest

from poc_pharma.shared import biz_store, insights
from poc_pharma.shared import insights_dunning as dn
from poc_pharma.tests.unit._stable import stable

BOSS = {"user_id": 1, "enterprise_id": 7, "role": "boss", "name": "王总"}


def _row(key: str, customer: str, total: str | None, *, priority: str = "high", days: int = 120) -> dict[str, Any]:
    return {"key": key, "customer": customer, "total": total, "hidden": total is None, "max_days": days,
            "bucket": "90+" if days > 90 else "31-60", "count": 2, "priority": priority,
            "refs": [{"ref": "F1", "days": days, "amount": total}]}


SMALL = _row("甲", "甲贸易", "1200.00")
BIG = _row("乙", "乙实业", "180000.00")
HIDDEN = _row("丙", "丙商行", None)
LOW = _row("丁", "丁小店", "300.00", priority="low", days=10)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    insights._LOCAL.clear()
    st: dict[str, Any] = {"rows": [SMALL], "ready": True, "sent": [], "tickets": {}, "next_ticket": 100, "boss_notes": [],
                          "notes": [], "bosses": 1, "breaker": (True, ""), "worklog": [], "audit": [], "rx_ok": True,
                          "send_ok": True, "submits": 0}
    from poc_pharma.shared import approval_gate, biz_llm, compute_guard, field_crypto, insights_data

    async def _snap(eid: Any, *, today: Any = None) -> dict[str, Any]:
        return {"aging": {"customers": list(st["rows"])}}
    monkeypatch.setattr(insights, "snapshot", _snap)

    async def _name(eid: Any) -> str:
        return "某某公司"
    monkeypatch.setattr(insights_data, "enterprise_name", _name)

    async def _paid(eid: Any, customer: str, refs: list[str]) -> str:
        return ""
    monkeypatch.setattr(insights_data, "bizview_paid", _paid)

    async def _structure(*a: Any, **k: Any) -> Any:
        return None                                              # AI 不可用 → 固定模板（金额不带货币符号）
    monkeypatch.setattr(biz_llm, "structure", _structure)

    async def _ok(text: str, *, context: Any = ()) -> bool:
        return bool(st["rx_ok"])
    monkeypatch.setattr(compute_guard, "outbound_ok", _ok)
    monkeypatch.setattr(dn, "channel_ready", lambda: bool(st["ready"]))
    from poc_pharma.channels import email_box

    async def _send(msg: Any) -> tuple[bool, str]:
        st["sent"].append(msg)
        return (True, "") if st["send_ok"] else (False, "network")
    monkeypatch.setattr(email_box, "send", _send)
    monkeypatch.setattr(email_box, "mailbox", lambda: "ar@ourco.com")

    # 审批单替身：submit 同会话同文字的待批单复用；consume 只认 APPROVED 且文字一样、核销成 CONSUMED
    async def _submit(cid: str, agent: str, task: str, reason: str, payload: Any = None, requester_uid: Any = None) -> int:
        st["submits"] += 1
        for tid, t in st["tickets"].items():
            if t["cid"] == cid and t["task"] == task and t["status"] == "PENDING":
                return tid
        st["next_ticket"] += 1
        st["tickets"][st["next_ticket"]] = {"cid": cid, "task": task, "reason": reason, "status": "PENDING",
                                            "uid": requester_uid, "payload": payload}
        return st["next_ticket"]

    async def _consume(cid: str, task: str) -> Any:
        for tid, t in st["tickets"].items():
            if t["cid"] == cid and t["task"] == task and t["status"] == "APPROVED":
                t["status"] = "CONSUMED"
                return {"ticket_id": tid, "task": task}
        return None

    async def _get(ticket_id: int, eid: Any = None) -> Any:
        t = st["tickets"].get(int(ticket_id))
        return {"ticket_id": ticket_id, "status": t["status"]} if t else None
    monkeypatch.setattr(approval_gate, "submit", _submit)
    monkeypatch.setattr(approval_gate, "consume_approved", _consume)
    monkeypatch.setattr(approval_gate, "get_request", _get)

    monkeypatch.setattr(field_crypto, "encryption_on", lambda: True)
    monkeypatch.setattr(field_crypto, "encrypt", lambda s: "enc:" + s[::-1])
    monkeypatch.setattr(field_crypto, "decrypt", lambda s: s[4:][::-1])

    async def _boss(eid: Any) -> dict[str, Any]:
        return {"user_id": 1, "name": "王总", "account": "w"}
    monkeypatch.setattr(dn, "_boss", _boss)

    async def _notify(eid: Any, text: str) -> int:
        st["notes"].append(text)
        return 1

    async def _notify_bosses(eid: Any, text: str) -> int:
        st["boss_notes"].append(text)
        return int(st["bosses"])
    monkeypatch.setattr(insights, "notify", _notify)
    monkeypatch.setattr(insights, "notify_bosses", _notify_bosses)

    async def _pts(eid: Any) -> bool:
        return False
    monkeypatch.setattr(insights, "_points_ok", _pts)

    async def _brk(eid: Any) -> tuple[bool, str]:
        return st["breaker"]
    monkeypatch.setattr(dn, "_breaker_ok", _brk)

    async def _wl(eid: Any, boss_uid: Any, row: dict[str, Any], *, ok: bool) -> None:
        st["worklog"].append((row.get("customer"), ok))
    monkeypatch.setattr(dn, "_worklog", _wl)
    monkeypatch.setattr(dn, "_audit", lambda event, **kw: st["audit"].append((event, kw)))
    for k in ("FF_DUNNING_AUTO_SEND", "DUNNING_AUTO_FIRST_WAIT_H", "DUNNING_AUTO_DAILY_CAP", "APPROVAL_AMOUNT_CNY",
              "PRICE_CURRENCY"):
        monkeypatch.delenv(k, raising=False)
    yield st
    biz_store.use_postgres()


async def _contacts(*keys: str) -> None:
    for k in keys:
        assert await dn.remember_contact(7, k, f"pay@{hashlib.md5(k.encode()).hexdigest()[:6]}.com") is True


async def _open_window(eid: int = 7) -> None:
    """把首封提醒的窗口拨到已过（模拟 24 小时过去）。"""
    doc = await dn._auto_doc(eid)
    assert doc is not None
    d = dict(doc["data"])
    d["send_after"] = (dn._now() - timedelta(minutes=1)).isoformat()
    await biz_store.store().update(dn.AUTO_KIND, eid, doc["id"], {"data": d})


async def _round(st: dict[str, Any]) -> dict[str, Any]:
    # 自动催收要看应收数据新旧——夹具默认「刚导入的应收余额表」；要测旧数据的用例自己设 st["ar"]
    ar = st.get("ar") or {"source": "imported", "as_of": dn._now().isoformat()}
    return await dn.auto_round(7, {"aging": {"customers": list(st["rows"])}, "ar": ar})


# ═══════════════ ⑥ 出厂开 + 升级提醒 + 登记 ═══════════════
def test_开关出厂开_进升级提醒_写明会给客户发邮件和去哪关(env: Any) -> None:
    from poc_pharma.shared import action_risk, runtime_flags, upgrade_notices
    from poc_pharma.sys_actions_api import FLAG_NAMES
    assert "FF_DUNNING_AUTO_SEND" in runtime_flags._DEFAULT_ON and "FF_DUNNING_AUTO_SEND" in runtime_flags.TOGGLEABLE
    assert dn.auto_on(7) is True
    row = next(r for r in upgrade_notices.NEW_DEFAULTS_1375 if r[0] == "FF_DUNNING_AUTO_SEND")
    assert FLAG_NAMES[row[1]] == "FF_DUNNING_AUTO_SEND"                       # 名字 = 开关的界面名
    for must in ("给欠款客户发催收邮件", "接入了自己的邮箱", "亲手发过一次", "大额审批线", "24 小时", "积分"):
        assert must in row[2], must
    assert "可关" in row[3] and "权限开关" in row[3]
    assert action_risk.platform_level(dn.AUTO_ACTION) == "medium" and action_risk.category_of(dn.AUTO_ACTION) == "external_msg"
    assert action_risk.adjustable(dn.AUTO_ACTION) is True                    # 企业可以调严成「一键审批」


# ═══════════════ ① 没接邮箱一封不发 ═══════════════
async def test_没接自己的邮箱_一封不发_也不发首封提醒(env: Any) -> None:
    await _contacts("甲")
    env["ready"] = False
    assert await _round(env) == {"skipped": "off"}
    assert env["sent"] == [] and env["boss_notes"] == [] and await dn._auto_doc(7) is None


def test_接入自己的邮箱的判定_单企业实例加配齐加钥匙_多企业托管永远不算() -> None:
    from poc_pharma.channels import email_api
    src = inspect.getsource(email_api.runnable)
    assert "(not _multi())" in src and "email_box.configured()" in src and "email_box.enabled()" in src
    assert "creds.encryption_ready()" in src
    assert "email_api.runnable()" in inspect.getsource(dn.channel_ready)
    auto = inspect.getsource(dn.auto_round)
    assert auto.index("channel_ready()") < auto.index("_auto_candidates(") < auto.index("_first_notice_gate(")


# ═══════════════ ⑤ 首封提醒 + 24 小时窗口 ═══════════════
async def test_首封提醒_先只告诉老板何时发给谁去哪关_一封不发_满24小时才发(env: Any) -> None:
    await _contacts("甲")
    r = await _round(env)
    assert r["skipped"] == "first_notice" and env["sent"] == [] and env["notes"] == []
    text = env["boss_notes"][0]
    for must in ("自动催收已开", "首封最早在", "甲贸易（pa•••@", "大额审批线", "每天最多 5 封", "权限开关", "自动发送催收消息",
                 "一封都不会发"):
        assert must in text, must
    assert "pay@" not in text                                                 # 邮箱打码
    doc = await dn._auto_doc(7)
    gap = (dn.datetime.fromisoformat(doc["data"]["send_after"]) - dn.datetime.fromisoformat(doc["data"]["notice_at"]))
    assert gap == timedelta(hours=24)
    assert (await dn.auto_state(7))["waiting"] is True
    r = await _round(env)                                                     # 窗口里再跑：不发、也不重复提醒
    assert r["skipped"] == "window" and env["sent"] == [] and len(env["boss_notes"]) == 1
    await _open_window()
    r = await _round(env)
    assert r == {"sent": 1, "held": 0} and len(env["sent"]) == 1
    assert env["sent"][0]["Auto-Submitted"] == "auto-generated" and env["worklog"] == [("甲贸易", True)]
    assert "这一轮发出 1 封" in env["notes"][0]
    assert any(e == "dunning_auto_first_notice" for e, _k in env["audit"])


async def test_提醒没送到任何一位老板_窗口不起算_不发(env: Any) -> None:
    await _contacts("甲")
    env["bosses"] = 0
    for _ in range(3):
        assert (await _round(env))["skipped"] == "notice_failed"
    assert env["sent"] == [] and await dn._auto_doc(7) is None
    assert any(e == "dunning_auto_notice_failed" for e, _k in env["audit"])
    env["bosses"] = 2                                                         # 之后送到了：从这一刻起算 24 小时
    assert (await _round(env))["skipped"] == "first_notice" and env["sent"] == []


async def test_窗口里关掉_一封不发_再打开_重新提醒重新等(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _contacts("甲")
    assert (await _round(env))["skipped"] == "first_notice"
    monkeypatch.setenv("FF_DUNNING_AUTO_SEND", "0")                           # 老板在 24 小时里关掉
    await _open_window()                                                      # 就算时间过了
    assert await _round(env) == {"skipped": "off"} and env["sent"] == []
    await dn.auto_off_seen(7)                                                 # 经营提醒那一轮看到关着
    assert (await dn._auto_doc(7))["data"] == {}
    monkeypatch.setenv("FF_DUNNING_AUTO_SEND", "1")                           # 以后再打开
    r = await _round(env)
    assert r["skipped"] == "first_notice" and len(env["boss_notes"]) == 2 and env["sent"] == []
    assert "insights_dunning.auto_off_seen(eid)" in inspect.getsource(insights._run)


def test_等待时间_默认24小时_只能调得更长(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DUNNING_AUTO_FIRST_WAIT_H", raising=False)
    assert dn.first_wait_hours() == 24
    for raw, want in (("1", 24), ("0", 24), ("48", 48), ("x", 24), ("100000", 720)):
        monkeypatch.setenv("DUNNING_AUTO_FIRST_WAIT_H", raw)
        assert dn.first_wait_hours() == want


# ═══════════════ ② 只发给记过邮箱的 / 14 天 / 每天封顶 ═══════════════
async def test_没记过邮箱的_低优先级的_不发_连提醒都不起(env: Any) -> None:
    env["rows"] = [SMALL, LOW]
    await _contacts("丁")                                                     # 只有低优先级那位记过邮箱
    assert await _round(env) == {"sent": 0, "held": 0}
    assert env["boss_notes"] == [] and env["sent"] == []


async def test_14天内不重复_每天封顶(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    env["rows"] = [_row(f"k{i}", f"客户{i}", "100.00") for i in range(4)]
    await _contacts(*(f"k{i}" for i in range(4)))
    monkeypatch.setenv("DUNNING_AUTO_DAILY_CAP", "2")
    await _round(env)
    await _open_window()
    assert await _round(env) == {"sent": 2, "held": 0}                        # 每天最多 2 封
    assert await _round(env) == {"sent": 0, "held": 0} and len(env["sent"]) == 2
    insights._LOCAL.clear()                                                   # 第二天
    assert await _round(env) == {"sent": 2, "held": 0}                        # 剩下两位
    insights._LOCAL.clear()
    assert await _round(env) == {"sent": 0, "held": 0} and len(env["sent"]) == 4   # 14 天内都催过了


# ═══════════════ ③ 大额线：每封先审批（risk_check 一字不改）═══════════════
def test_模板稿金额不带货币符号_risk_check认不出_所以另按系统数字判() -> None:
    from poc_pharma.shared.risk_control import risk_check
    subj, body = dn.template_text("zh", dn.facts_of(BIG, "某某公司"))
    assert "180000.00" in body and risk_check(f"{subj}\n{body}")[0] is False   # 现状：risk_check 不命中（一字没改）
    assert "达到大额审批线（¥50,000）" in dn.amount_hold_reason(7, dn.facts_of(BIG, "x"))
    assert dn.amount_hold_reason(7, dn.facts_of(SMALL, "x")) == ""
    assert dn.amount_hold_reason(7, dn.facts_of(_row("z", "z", "50000.00"), "x")) != ""     # 等于线也算
    assert dn.amount_hold_reason(7, dn.facts_of(_row("z", "z", "49999.99"), "x")) == ""
    assert "显示不出来" in dn.amount_hold_reason(7, dn.facts_of(HIDDEN, "x"))               # 金额被藏：先审批
    assert "显示不出来" in dn.amount_hold_reason(7, {"total": "abc"})


def test_大额线跟企业调低的线走_外币折算宁可高估(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import risk_line
    monkeypatch.setattr(risk_line, "effective", lambda base, eid=None: 10000.0)
    assert dn.amount_line(7) == 10000.0 and dn.amount_hold_reason(7, {"total": "12000.00"}) != ""
    monkeypatch.undo()
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")                               # 马币实例：30,000 马币 ≈ 5 万多人民币
    assert dn.amount_cny({"total": "30000"}) == pytest.approx(30000 * 1.7)
    assert dn.amount_hold_reason(7, {"total": "30000"}) != "" and dn.amount_hold_reason(7, {"total": "20000"}) == ""
    monkeypatch.setenv("PRICE_CURRENCY", "XYZ")                               # 不认识的币种：按表里最大的汇率算（宁严）
    assert dn.amount_cny({"total": "10000"}) >= 10000 * 9.5
    src = inspect.getsource(dn.amount_cny) + inspect.getsource(dn.amount_line)
    assert "risk_check" not in src                                            # 不碰风控判定·只读阈值与汇率常量


async def test_大额_先落审批单不发_没批不重复建单_批了下一轮自动发_只发一次(env: Any) -> None:
    env["rows"] = [BIG]
    await _contacts("乙")
    await _round(env)
    await _open_window()
    assert await _round(env) == {"sent": 0, "held": 1} and env["sent"] == []
    (tid, t), = env["tickets"].items()
    assert t["cid"].startswith("outbound:dunning:") and "达到大额审批线" in t["reason"] and "·自动发送〕" in t["task"]
    assert "内容核对码「" in t["task"] and t["uid"] == 1
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    assert doc["status"] == "approval" and doc["data"]["auto_draft"] is True and doc["data"]["ticket"] == tid
    insights._LOCAL.clear()
    n = env["submits"]
    assert await _round(env) == {"sent": 0, "held": 0}                        # 还没批：等着·不重起草·不再建单
    assert env["submits"] == n and len(env["tickets"]) == 1 and env["sent"] == []
    old = {**doc["data"], "at": "2026-01-01T00:00:00+00:00"}                  # 老板拖了很久没批（超过 14 天）
    await biz_store.store().update(dn.KIND, 7, doc["id"], {"data": old})
    insights._LOCAL.clear()
    assert await _round(env) == {"sent": 0, "held": 0}                        # 照样等着：不重起草、不叠第二张单
    assert env["submits"] == n and (await dn.get(7, doc["id"]))["status"] == "approval"
    t["status"] = "APPROVED"                                                  # 老板批了
    assert await _round(env) == {"sent": 1, "held": 0} and len(env["sent"]) == 1
    assert t["status"] == "CONSUMED" and (await dn.get(7, doc["id"]))["status"] == "sent"
    insights._LOCAL.clear()
    assert await _round(env) == {"sent": 0, "held": 0} and len(env["sent"]) == 1   # 只发一次


async def test_金额显示不出来_也先审批(env: Any) -> None:
    env["rows"] = [HIDDEN]
    await _contacts("丙")
    await _round(env)
    await _open_window()
    assert await _round(env) == {"sent": 0, "held": 1} and env["sent"] == []
    assert "显示不出来" in next(iter(env["tickets"].values()))["reason"]


async def test_被驳回_14天内不再起草不再建单_金额变了的旧批准不算(env: Any) -> None:
    env["rows"] = [BIG]
    await _contacts("乙")
    await _round(env)
    await _open_window()
    await _round(env)
    t = next(iter(env["tickets"].values()))
    t["status"] = "REJECTED"
    insights._LOCAL.clear()
    assert await _round(env) == {"sent": 0, "held": 0} and len(env["tickets"]) == 1 and env["sent"] == []
    t["status"] = "APPROVED"                                                  # 批是批了，但这期间应收合计变了
    env["rows"] = [_row("乙", "乙实业", "200000.00")]
    insights._LOCAL.clear()
    assert await _round(env) == {"sent": 0, "held": 0} and env["sent"] == []  # 批的是旧数字那一封：不发


async def test_自动起的稿_人来点发送也绕不过金额线_人自己重新起草也同口径(env: Any) -> None:
    env["rows"] = [BIG]
    await _contacts("乙")
    await _round(env)
    await _open_window()
    await _round(env)
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    p = await dn.preview(7, BOSS, doc["id"], "boss@client.com")
    assert p["risk"]["hit"] is True and "达到大额审批线" in p["risk"]["reason"]
    r = await dn.send(7, BOSS, doc["id"], "boss@client.com", p["token"])
    assert r["status"] == "approval" and env["sent"] == []                    # 人点也要先批（收件人不同 = 另一张单）
    d2 = await dn.draft(7, BOSS, "乙", use_ai=False)                           # 人自己重新起草：新的一版、不带自动标
    assert not (await dn.get(7, d2["id"]))["data"].get("auto_draft")
    p2 = await dn.preview(7, BOSS, d2["id"], "boss@client.com")
    # （第 1 条）：人自己起的稿也按系统里的应收合计判大额审批线
    assert p2["risk"]["hit"] is True and "催收邮件：所催应收合计" in p2["risk"]["reason"]


async def test_风控词命中照旧走审批_价格红线不过不发(env: Any) -> None:
    await _contacts("甲")
    await _round(env)
    await _open_window()
    env["rx_ok"] = False
    assert await _round(env) == {"sent": 0, "held": 0} and env["sent"] == []  # 受管制名 + 数字：不发（DunningError 跳过）
    src = inspect.getsource(dn.send)
    assert src.index("outbound_ok") < src.index("outbound_approval.gate") < src.index("email_box.send")
    assert "force_reason=force" in src


async def test_对外发送闸_强制理由只会多拦_不传逐字节同原来(env: Any) -> None:
    from poc_pharma.shared import outbound_approval
    assert await outbound_approval.gate("dunning", 1, "您好，请核对账目。", uid=1) == {"ok": True}
    g = await outbound_approval.gate("dunning", 1, "您好，请核对账目。", uid=1, force_reason="自动催收：达到大额审批线")
    assert g["ok"] is False and g["reason"] == "自动催收：达到大额审批线" and g["ticket"] in env["tickets"]
    hit = await outbound_approval.gate("dunning", 2, "上次说的特批返点下月结算。", uid=1, force_reason="别的理由")
    assert hit["ok"] is False and "别的理由" not in hit["reason"]              # risk_check 命中时用它自己的理由
    src = inspect.getsource(outbound_approval.gate)
    assert src.index("hit, reason = risk_check(full)") < src.index("if not hit and force_reason:")


async def test_审批回执_自动催收那一封说系统会自己发_人工的逐字不变(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import outbound_approval, secretary_outbox
    got: list[tuple[str, Any]] = []

    async def _n(text: str, *a: Any, **k: Any) -> bool:
        got.append((text, k.get("to_uid")))
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _n)
    auto_task = outbound_approval.approval_text("主题\n正文", "催收邮件·收件人 pa•••@x.com·自动发送")
    man_task = outbound_approval.approval_text("主题\n正文", "催收邮件·收件人 pa•••@x.com")
    base = {"payload": {"kind": "dunning"}, "requester_uid": 1, "ticket_id": 5}
    await outbound_approval.on_decided({**base, "task_text": auto_task}, approved=True, by="x")
    await outbound_approval.on_decided({**base, "task_text": auto_task}, approved=False, by="x")
    await outbound_approval.on_decided({**base, "task_text": man_task}, approved=True, by="x")
    assert "自动催收邮件（审批单 #5）已获批准，系统会在下一次经营检查时自动发出这一封（只发一次）" in got[0][0] and got[0][1] == 1
    assert got[1][0] == "自动催收邮件（审批单 #5）未获批准，这一封不会发出。"
    assert got[2][0] == ("你提交的对外催收邮件（审批单 #5）已获批准，请回到「经营提醒」找到这一封，再点一次「发送」；"
                         "内容如有改动需要重新审批。")


# ═══════════════ ④ 熔断 + 工作日志 ═══════════════
async def test_熔断暂停或到上限或企业调严_这一轮不发_恢复后照发(env: Any) -> None:
    await _contacts("甲")
    await _round(env)
    await _open_window()
    env["breaker"] = (False, "「对外消息」这一类自动操作已暂停")
    r = await _round(env)
    assert r == {"sent": 0, "held": 0, "paused": "「对外消息」这一类自动操作已暂停"} and env["sent"] == []
    assert await biz_store.store().list(dn.KIND, 7) == []                     # 连稿都不起
    env["breaker"] = (True, "")
    assert await _round(env) == {"sent": 1, "held": 0}


async def test_熔断问的是登记过的动作_判不了就不发_发完记工作日志(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import action_risk, ai_worklog
    seen: list[Any] = []

    async def _begin(eid: Any, key: str) -> dict[str, Any]:
        seen.append((eid, key))
        return {"allowed": False, "reason": "这件事要老板一键审批，不能自动办"}
    monkeypatch.setattr(action_risk, "begin", _begin)
    assert await dn._breaker_ok(7) == (False, "这件事要老板一键审批，不能自动办") and seen == [(7, "dunning_auto_send")]

    async def _boom(eid: Any, key: str) -> dict[str, Any]:
        raise RuntimeError("down")
    monkeypatch.setattr(action_risk, "begin", _boom)
    assert (await dn._breaker_ok(7))[0] is False
    rec: list[Any] = []

    async def _record(eid: Any, key: str, **kw: Any) -> int:
        rec.append((eid, key, kw))
        return 1
    monkeypatch.setattr(ai_worklog, "record", _record)
    await dn._worklog(7, 1, SMALL, ok=True)
    eid, key, kw = rec[0]
    assert (eid, key) == (7, "dunning_auto_send") and kw["ok"] is True and "甲贸易" in kw["summary"] and kw["owner_uid"] == 1
    assert kw["actor"] in ai_worklog.ACTORS                                     # 经办者是花名册里的名字（界面不出内部代号）
    assert "1200" not in stable(kw["summary"] + kw["why"])                     # 工作日志里不放金额
    auto = inspect.getsource(dn.auto_round)
    assert auto.index("_breaker_ok(eid)") < auto.index("draft(eid, user") < auto.index("send(eid, user, did")
    assert auto.index("with insights._bill_to(eid):") < auto.index("draft(eid, user")     # 后台起草按企业记账、算后台


# ═══════════════ Argus 数据去向 ═══════════════
def test_Argus数据去向_有催收邮件这一行() -> None:
    from poc_pharma.shared import argus_egress as eg
    d = next(x for x in eg.DESTS if x["key"] == "dunning")
    assert set(d["protections"]) == {"dunning_confirm", "dunning_auto"} and d["deidentified"] is False
    for pid in ("dunning_confirm", "dunning_auto"):
        assert pid in eg.PROTECTIONS and not any(w in eg.PROTECTIONS[pid] for w in ("模型", "token", "美元"))
