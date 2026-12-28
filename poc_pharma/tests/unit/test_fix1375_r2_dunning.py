# ruff: noqa: N802
"""复查后的补修 R2 · 自动催收（复查报告 authz_ops / 、审计 reliability ⚪ W-1）。

复查的复现（「问题存在时通过」的写法）改写成锁（修之前红、修之后绿）：
- 上一轮留下等审批 / 等重试的那一封，真正发出前和起草时一样再问一次「别的系统是不是显示已经付了」——已付 → 不发、这份稿
        放弃、留一句原因、告诉人；应收数据太旧的那道闸对这一封同样成立；
- ① 对方明确且永久的拒收（5xx）→ 不重试；对方临时拒绝（4xx）→ 有限次重试；
        ② 正文交出去之后连接才断（对方可能已收到）→ 不重试、按自动催过一次计；
        ③ 一封稿试满放弃 → 这位客户的自动催收停下来、只告诉老板一次（哪位、原因类别、去哪处理），不再每 14 天重来一轮；
           有人亲手发过一次（确认卡发送 / 「我已发出」）才重新开始；
        ④ 自己这个邮箱的问题（登录失败 / 连不上 / 还没轮到收件人就断了）→ 整轮暂停，不记到任何客户头上、不停任何客户，
           只告诉老板一次；之后每轮开头先探一次，通了自动继续；
- W-1：自动轮真正发之前再读一次这位客户最新的催收稿——挑人之后被人动过（刚发了一封 / 重新起草）→ 这一轮不碰他。
全部替身（邮箱 / 审批 / 熔断 / 业务全景），没连真库、真邮箱。
"""
from __future__ import annotations

import inspect
import smtplib
from datetime import timedelta
from email.message import EmailMessage
from typing import Any

import pytest

from poc_pharma.channels import email_box
from poc_pharma.shared import biz_store, insights, insights_data
from poc_pharma.shared import insights_dunning as dn
from poc_pharma.tests.unit.test_d3_dunning_auto import (
    BIG,
    BOSS,
    _contacts,
    _open_window,
    _round,
    _row,
)
from poc_pharma.tests.unit.test_d3_dunning_auto import env as env  # noqa: F401, PLC0414
from poc_pharma.tests.unit.test_i18n_coverage_1013 import _keys


@pytest.fixture
def box(env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """在 D3 的夹具上加两样：邮箱替身可以回任意一种结果（box["res"]）；工作日志替身认「结果不确定」。"""
    env["res"] = None

    async def _send(msg: Any) -> Any:
        env["sent"].append(msg)
        if env["res"] is not None:
            return env["res"]
        return (True, "") if env["send_ok"] else (False, "network")
    monkeypatch.setattr(email_box, "send", _send)

    async def _wl(eid: Any, boss_uid: Any, row: dict[str, Any], **kw: Any) -> None:
        env["worklog"].append((row.get("customer"), kw))
    monkeypatch.setattr(dn, "_worklog", _wl)
    env["probe"], env["probes"] = (True, ""), 0

    async def _probe() -> tuple[bool, str]:
        env["probes"] += 1
        return env["probe"]
    monkeypatch.setattr(dn, "_mailbox_probe", _probe, raising=False)   # raising=False：反跑旧代码时夹具本身不报错
    return env


def _res(spec: Any) -> Any:
    """参数表里只放简单的描述（收集测试时不构造对象）：两个值的元组原样用；(类别, 阶段, 拒绝码) → 带阶段的发送结果。"""
    if len(spec) == 2:
        return spec
    why, stage, code = spec
    return email_box.SendResult(False, why, stage=stage, code=code)


async def _ready(st: Any, *keys: str) -> None:
    await _contacts(*keys)
    assert (await _round(st))["skipped"] == "first_notice"
    await _open_window()


async def _days_later(days: int) -> None:
    """过了这么多天：催收稿上的时间往前拨、每天的名额重新算。"""
    for doc in await biz_store.store().list(dn.KIND, 7, limit=50):
        d = dict(doc["data"])
        for k in ("sent_at", "at", "failed_at"):
            if d.get(k):
                d[k] = (dn._now() - timedelta(days=days)).isoformat()
        await biz_store.store().update(dn.KIND, 7, doc["id"], {"data": d})
    insights._LOCAL.clear()


async def _contact_data(key: str) -> dict[str, Any]:
    return dict(((await dn._contact_doc(7, key)) or {}).get("data") or {})


def _says_paid(monkeypatch: pytest.MonkeyPatch, answer: str = "paid") -> None:
    async def _paid(eid: Any, customer: str, refs: list[str]) -> str:
        return answer
    monkeypatch.setattr(insights_data, "bizview_paid", _paid)


# ═══════════════ 留存稿发出前再问「是不是已经付了」 ═══════════════
async def test_6_等审批的那一封_批准后发出前别的系统显示已付_不发_稿子放弃留说明_告诉人(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """复查 test_1 的改写：审批期间业务全景（银行流水 / 进销存）显示这位客户已经付了。"""
    box["rows"] = [BIG]
    await _ready(box, "乙")
    assert await _round(box) == {"sent": 0, "held": 1}
    (tid,) = box["tickets"]
    box["tickets"][tid]["status"] = "APPROVED"
    _says_paid(monkeypatch)
    with pytest.raises(dn.DunningError):                       # 人此刻去起草会被拦
        await dn.draft(7, BOSS, "乙", use_ai=False)
    notes = len(box["notes"])
    r = await _round(box)
    assert r == {"sent": 0, "held": 0, "dropped": 1} and box["sent"] == []      # 自动轮同样不发
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    assert doc["status"] == "discarded" and doc["data"]["dropped_why"] == "paid_elsewhere" and doc["data"]["dropped_at"]
    assert box["tickets"][tid]["status"] == "APPROVED"          # 审批单没被核销（没有发任何东西）
    assert len(box["notes"]) == notes + 1
    note = box["notes"][-1]
    for must in ("没有发", "已放弃", "乙实业（", "别的系统显示可能已经付款", "先核对"):
        assert must in note, must
    assert "催收自动发送：这一轮发出" not in note               # 一封都没发，不说「这一轮发出 0 封」
    assert ("dunning_auto_dropped_paid", {"eid": 7, "id": doc["id"], "was": "approval"}) in box["audit"]
    insights._LOCAL.clear()
    assert await _round(box) == {"sent": 0, "held": 0} and box["sent"] == [] and len(box["notes"]) == notes + 1


async def test_6_失败重试的那一封_重试前别的系统显示已付_不再重试(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """复查 test_2 的改写。"""
    await _ready(box, "甲")
    box["send_ok"] = False
    assert (await _round(box)).get("retry_in_min") and len(box["sent"]) == 1
    _says_paid(monkeypatch)
    box["send_ok"] = True
    r = await _round(box)
    assert r == {"sent": 0, "held": 0, "dropped": 1} and len(box["sent"]) == 1   # 没有第二次交给邮箱
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    assert doc["status"] == "discarded" and doc["data"]["dropped_why"] == "paid_elsewhere"
    assert (await _contact_data("甲")).get("auto_n") is None    # 没发成 → 不计次数


async def test_6_对照_没有来源说已付_留存稿照常发(box: Any) -> None:
    box["rows"] = [BIG]
    await _ready(box, "乙")
    await _round(box)
    (tid,) = box["tickets"]
    box["tickets"][tid]["status"] = "APPROVED"
    assert await _round(box) == {"sent": 1, "held": 0} and len(box["sent"]) == 1


async def test_6_问不了业务全景_这一轮不发这一封_稿子留着下轮再看(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _ready(box, "甲")
    box["send_ok"] = False
    await _round(box)

    async def _boom(eid: Any, row: dict[str, Any]) -> bool:
        raise RuntimeError("库不通")
    monkeypatch.setattr(dn, "paid_elsewhere", _boom)
    box["send_ok"] = True
    assert await _round(box) == {"sent": 0, "held": 0} and len(box["sent"]) == 1
    assert (await biz_store.store().list(dn.KIND, 7))[0]["status"] == "failed"


async def test_6_留存稿这一支_应收数据太旧同样一封不发(box: Any) -> None:
    """核对（修之前就成立）：数据新旧那道闸在挑人之后、任何发送之前，等重试 / 等审批的那一封都过不去。"""
    await _ready(box, "甲")
    box["send_ok"] = False
    await _round(box)
    box["send_ok"] = True
    box["ar"] = {"source": "imported", "as_of": (dn._now() - timedelta(days=20)).isoformat()}
    r = await _round(box)
    assert r["skipped"] == "stale_data" and len(box["sent"]) == 1
    box["ar"] = {"source": "imported", "as_of": ""}             # 读不出更新时间 = 当作太旧
    assert (await _round(box))["skipped"] == "stale_data" and len(box["sent"]) == 1


def test_6_起草与自动轮发留存稿用的是同一个已付判断_闸的先后() -> None:
    assert "await paid_elsewhere(eid, row)" in inspect.getsource(dn.draft)
    auto = inspect.getsource(dn.auto_round)
    assert 'await paid_elsewhere(eid, c["row"])' in auto and "insights_data.bizview_paid" in inspect.getsource(dn.paid_elsewhere)
    # 数据太旧 → 整轮返回，在逐位发送的循环之前；留存稿的已付判断与「被人动过」判断都在真正发送（send）之前
    assert auto.index("_stale_gate(eid, age)") < auto.index("for c in cands:")
    assert auto.index("for c in cands:") < auto.index('c["seen"]') < auto.index("paid_elsewhere(") < auto.index("await send(")


# ═══════════════ ① 对方明确拒收不重试 ═══════════════
async def test_7_对方服务器拒收_不重试_这位客户停止自动催_告诉老板原因和去哪处理(box: Any) -> None:
    await _ready(box, "甲")
    box["res"] = (False, "rejected")
    told = len(box["boss_notes"])
    r = await _round(box)
    assert r == {"sent": 0, "held": 0} and "retry_in_min" not in r and len(box["sent"]) == 1     # 不排重试
    stop = (await _contact_data("甲"))["auto_stop"]
    assert stop["why"] == "rejected" and stop["tries"] == 1 and stop["told"] is True
    assert len(box["boss_notes"]) == told + 1
    note = box["boss_notes"][-1]
    for must in ("催收邮件没发出去", "甲贸易（pa•••@", "对方的邮箱服务器拒收", "没有再试", "核对收件邮箱",
                 "不再自动重试", "直到有人亲手给他发过一次", "「经营提醒」页的「应收」栏", "手动发送一次"):
        assert must in note, must
    box["res"] = None
    for _ in range(4):                                          # 邮箱好了也不再自动试；过多少个 14 天都一样
        await _days_later(15)
        assert await _round(box) == {"sent": 0, "held": 0}
    assert len(box["sent"]) == 1 and len(box["boss_notes"]) == told + 1          # 只告诉一次


# ═══════════════ ③ 试满放弃后不再每 14 天重来一轮 ═══════════════
async def test_7_发送过程中连接中断_试满3次停下来_60天里不再交给邮箱_只告诉老板一次(box: Any) -> None:
    """复查 test_3 的改写：原来 60 天里交给邮箱服务器 12 次。（到了收件人那一步之后才断的——不是自己邮箱连不上那一种）"""
    await _ready(box, "甲")
    box["res"] = email_box.SendResult(False, "network", stage="rcpt")
    told = len(box["boss_notes"])
    for _cycle in range(4):                                     # 4 个 15 天
        for _ in range(dn.send_attempts() + 2):
            await _round(box)
        await _days_later(15)
    assert len(box["sent"]) == dn.send_attempts() == 3          # 一共只试了 3 次
    stop = (await _contact_data("甲"))["auto_stop"]
    assert stop["why"] == "network" and stop["tries"] == 3 and stop["told"] is True
    assert len(box["boss_notes"]) == told + 1
    note = box["boss_notes"][-1]
    for must in ("甲贸易（pa•••@", "连续 3 次发送失败", "发送过程中连接中断", "直到有人亲手给他发过一次"):
        assert must in note, must
    assert "14 天内也不会再自动催" not in note                   # 原来那句「14 天后再来」不再出现


@pytest.mark.parametrize("spec,kind,must", [
    (("rejected", "rcpt", 452), "busy", "连续 3 次被对方的邮箱服务器暂时拒收"),
    (("other", "rcpt", 0), "other", "连续 3 次发送失败（原因不明"),
])
async def test_7_原因类别写进给老板的那一条(box: Any, spec: Any, kind: str, must: str) -> None:
    await _ready(box, "甲")
    box["res"] = _res(spec)
    for _ in range(3):
        insights._LOCAL.clear()
        await _round(box)
    assert (await _contact_data("甲"))["auto_stop"]["why"] == kind
    assert must in box["boss_notes"][-1]


async def test_7_人亲手发过一次_自动催收才重新开始(box: Any) -> None:
    await _ready(box, "甲")
    box["res"] = (False, "rejected")
    await _round(box)
    assert (await _contact_data("甲")).get("auto_stop")
    box["res"] = None
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    to = await dn._contact(7, "甲")
    p = await dn.preview(7, BOSS, doc["id"], to)
    assert (await dn.send(7, BOSS, doc["id"], to, p["token"]))["status"] == "sent"     # 老板核对邮箱后亲手发了一封
    assert "auto_stop" not in await _contact_data("甲")
    assert await _round(box) == {"sent": 0, "held": 0}          # 人刚发过：14 天内不催
    await _days_later(15)
    assert await _round(box) == {"sent": 1, "held": 0}          # 之后自动催收重新开始
    assert (await _contact_data("甲"))["auto_n"] == 1


async def test_7_点了我已发出也算人接手_付清过或换一批单据不解除(box: Any) -> None:
    await _ready(box, "甲")
    box["res"] = (False, "rejected")
    await _round(box)
    cdoc = await dn._contact_doc(7, "甲")
    assert await dn._count_reset(7, "甲", "not_in_receivables", cdoc) is False       # 从应收里消失过：不解除（邮箱的问题还在）
    assert await dn._count_reset(7, "甲", "new_documents", cdoc) is False
    assert (await _contact_data("甲")).get("auto_stop")
    box["rows"] = [_row("甲", "甲贸易", "900.00")]              # 欠的换了一批、金额也变了：照样不自动催
    box["rows"][0]["refs"] = [{"ref": "F9", "days": 120, "amount": "900.00"}]
    await _days_later(15)
    assert await _round(box) == {"sent": 0, "held": 0} and len(box["sent"]) == 1
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    await dn.mark_sent(7, BOSS, doc["id"])                      # 人自己复制发出去了，点「我已发出」
    assert "auto_stop" not in await _contact_data("甲")


async def test_7_通知没送到老板_下一轮补说_送到之后不再说(box: Any) -> None:
    await _ready(box, "甲")
    box["res"] = (False, "rejected")
    box["bosses"] = 0                                           # 这一刻通知一位老板都没送到
    await _round(box)
    assert (await _contact_data("甲"))["auto_stop"]["told"] is False
    box["bosses"] = 1
    n = len(box["boss_notes"])
    assert await _round(box) == {"sent": 0, "held": 0}
    assert len(box["boss_notes"]) == n + 1 and "对方的邮箱服务器拒收" in box["boss_notes"][-1]
    assert (await _contact_data("甲"))["auto_stop"]["told"] is True
    assert await _round(box) == {"sent": 0, "held": 0} and len(box["boss_notes"]) == n + 1
    assert len(box["sent"]) == 1


async def test_7_放弃那一刻没记上_下一轮挑人时按稿子上的失败次数补记(box: Any) -> None:
    await _ready(box, "甲")
    box["send_ok"] = False
    for _ in range(3):
        insights._LOCAL.clear()
        await _round(box)
    cdoc = await dn._contact_doc(7, "甲")
    d = dict(cdoc["data"])
    d.pop("auto_stop")                                          # 模拟：试满的那一刻进程被停，「停」没记上
    await biz_store.store().update(dn.CONTACT_KIND, 7, cdoc["id"], {"data": d})
    box["send_ok"] = True
    await _days_later(15)
    n = len(box["boss_notes"])
    assert await _round(box) == {"sent": 0, "held": 0} and len(box["sent"]) == 3
    assert (await _contact_data("甲"))["auto_stop"]["why"] == "network" and len(box["boss_notes"]) == n + 1


# ═══════════════ ② 正文交出去之后才断开 = 可能已送达 ═══════════════
async def test_7_数据交出后断开_不重试_按自动催过一次计_两次封顶(box: Any) -> None:
    await _ready(box, "甲")
    box["res"] = email_box.SendResult(False, "network", True)
    r = await _round(box)
    assert r == {"sent": 0, "held": 0, "unsure": 1} and "retry_in_min" not in r
    assert (await _contact_data("甲"))["auto_n"] == 1            # 可能已送达：算一次
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    assert doc["status"] == "failed" and doc["data"]["unsure"] is True and "sent_at" not in doc["data"]
    note = box["notes"][-1]
    for must in ("发送结果不确定", "甲贸易（pa•••@", "对方可能已经收到", "已按自动催过一次计"):
        assert must in note, must
    assert box["worklog"][-1] == ("甲贸易", {"ok": False, "unsure": True})
    for _ in range(3):                                          # 同一天、几轮：不重试
        insights._LOCAL.clear()
        assert await _round(box) == {"sent": 0, "held": 0}
    assert len(box["sent"]) == 1
    await _days_later(15)
    assert (await _round(box)).get("unsure") == 1 and (await _contact_data("甲"))["auto_n"] == 2   # 14 天后第二次，又是不确定
    for _ in range(3):
        await _days_later(15)
        assert await _round(box) == {"sent": 0, "held": 0}      # 到 2 次：不再自动催，只提醒人跟进
    assert len(box["sent"]) == 2 and "auto_stop" not in await _contact_data("甲")
    assert any("催收需要人工跟进" in n for n in box["notes"])


async def test_7_确定没发出的连接中断_照旧重试_不计次数(box: Any) -> None:
    """对照：到了收件人那一步连接断了（正文没交出去）= 确定没发出，F3 的有限次重试不变。"""
    await _ready(box, "甲")
    box["res"] = email_box.SendResult(False, "network", False, stage="rcpt")
    assert await _round(box) == {"sent": 0, "held": 0, "retry_in_min": 30}
    assert (await _contact_data("甲")).get("auto_n") is None
    box["res"] = None
    insights._LOCAL.clear()
    assert await _round(box) == {"sent": 1, "held": 0} and (await _contact_data("甲"))["auto_n"] == 1


async def test_7_人点发送碰上结果不确定_照实说可能已送达_不说成没发成功(box: Any) -> None:
    d = await dn.draft(7, BOSS, "甲", use_ai=False)
    box["res"] = email_box.SendResult(False, "network", True)
    p = await dn.preview(7, BOSS, d["id"], "ap@jia.com")
    r = await dn.send(7, BOSS, d["id"], "ap@jia.com", p["token"])
    assert r["status"] == "failed" and r["unsure"] is True and r["kind"] == "network"
    assert r["note"] == dn.MSG["send_unsure"] and "对方可能已经收到" in r["note"]
    box["res"] = None                                           # 人确认对方没收到，再发一次：照常
    p = await dn.preview(7, BOSS, d["id"], "ap@jia.com")
    assert (await dn.send(7, BOSS, d["id"], "ap@jia.com", p["token"]))["status"] == "sent"
    assert "unsure" not in (await dn.get(7, d["id"]))["data"]


# ═══════════════ ④ 自己这个邮箱的问题：整轮暂停，不按客户停 ═══════════════
FIVE = ("甲", "乙", "丙", "丁", "戊")


def _five_rows() -> list[dict[str, Any]]:
    return [_row(k, f"{k}贸易", "1200.00") for k in FIVE]


async def _no_one_touched() -> None:
    for k in FIVE:
        cd = await _contact_data(k)
        assert "auto_stop" not in cd and not cd.get("auto_n") and not cd.get("capped_told"), (k, cd)


@pytest.mark.parametrize("spec,word", [
    (("auth", "login", 0), "公司邮箱登录失败"),
    (("network", "login", 0), "连不上公司邮箱的发信服务器"),
    (("network", "mail", 0), "连不上公司邮箱的发信服务器"),      # 还没轮到收件人就断了
    (("rejected", "mail", 553), "没有接受这次发信"),              # 发件地址被自己的发信服务器拒了
    ((False, "auth"), "公司邮箱登录失败"),                        # 不带阶段的登录失败也算
])
async def test_7_邮箱自己的故障_一轮里5位客户一个都不被停_老板只收到一条_修好后下一轮照常发(box: Any, spec: Any, word: str) -> None:
    box["rows"] = _five_rows()
    await _ready(box, *FIVE)
    box["res"] = _res(spec)
    told, notes = len(box["boss_notes"]), len(box["notes"])
    r = await _round(box)
    assert r["sent"] == 0 and r["held"] == 0 and r["mailbox_down"] in ("auth", "network", "other")
    assert len(box["sent"]) == 1                                # 只试了第一位：后面的都会是同一个结果，不再试
    await _no_one_touched()                                     # 没有任何一位被停、被计次数
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    assert doc["status"] == "failed" and doc["data"]["fail_n"] == 0 and doc["data"]["fail_class"] == "mailbox"
    assert len(box["boss_notes"]) == told + 1 and len(box["notes"]) == notes
    note = box["boss_notes"][-1]
    for must in ("自动催收先停一下", word, "邮箱恢复后系统会自动继续", "不用逐位客户重新操作"):
        assert must in note, must
    assert "auto_stop" not in note and "直到有人亲手" not in note
    # 故障持续：每轮开头只探一次、一位客户都不试、不重复通知、谁都不被停——多少轮都一样
    box["probe"] = (False, "auth")
    for _ in range(6):
        insights._LOCAL.clear()
        r = await _round(box)
        assert r["skipped"] == "mailbox_down" and "sent" not in r
    assert box["probes"] == 6 and len(box["sent"]) == 1 and len(box["boss_notes"]) == told + 1
    await _no_one_touched()
    # 修好了：下一轮探通 → 自动继续，5 位照常发（留着的那一封重发·没有人要逐位手动恢复）
    box["probe"], box["res"] = (True, ""), None
    insights._LOCAL.clear()
    assert await _round(box) == {"sent": 5, "held": 0}
    assert len(box["sent"]) == 6 and len(await biz_store.store().list(dn.KIND, 7)) == 5
    for k in FIVE:
        assert (await _contact_data(k))["auto_n"] == 1
    assert "mailbox_down" not in (await dn._auto_doc(7))["data"]
    n = box["probes"]
    insights._LOCAL.clear()
    assert await _round(box) == {"sent": 0, "held": 0} and box["probes"] == n      # 没有故障记号就不探


async def test_7_邮箱故障的通知没送到_下一轮补说_送到后不再说(box: Any) -> None:
    await _ready(box, "甲")
    box["res"] = email_box.SendResult(False, "auth", stage="login")
    box["bosses"] = 0
    await _round(box)
    assert (await dn._auto_doc(7))["data"]["mailbox_down"]["told"] is False
    box["bosses"], box["probe"] = 1, (False, "auth")
    n = len(box["boss_notes"])
    assert (await _round(box))["skipped"] == "mailbox_down"
    assert len(box["boss_notes"]) == n + 1 and (await dn._auto_doc(7))["data"]["mailbox_down"]["told"] is True
    assert (await _round(box))["skipped"] == "mailbox_down" and len(box["boss_notes"]) == n + 1


async def test_7_连不上的头几次把下一次检查提前_登录失败不提前(box: Any) -> None:
    """登录失败不短间隔重试：拿错的密码反复登录可能把邮箱锁掉。连不上的只提前头几次（不超过重试次数上限）。"""
    await _ready(box, "甲")
    box["res"] = email_box.SendResult(False, "network", stage="login")
    assert (await _round(box)).get("retry_in_min") == 30
    box["probe"] = (False, "network")
    outs = [await _round(box) for _ in range(4)]
    assert [o.get("retry_in_min") for o in outs] == [30, None, None, None]
    box["probe"] = (True, "")
    box["res"] = email_box.SendResult(False, "auth", stage="login")
    insights._LOCAL.clear()
    r = await _round(box)
    assert r["mailbox_down"] == "auth" and "retry_in_min" not in r
    box["probe"] = (False, "auth")
    assert "retry_in_min" not in await _round(box)


async def test_7_邮箱故障不突破原有保险_数据太旧不探不发_到2次的不发_发前仍问已付(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    box["rows"] = [_row("甲", "甲贸易", "1200.00"), _row("乙", "乙贸易", "1200.00")]
    await _ready(box, "甲", "乙")
    box["res"] = email_box.SendResult(False, "auth", stage="login")
    assert (await _round(box))["mailbox_down"] == "auth"        # 甲那一封留着等邮箱恢复
    box["res"] = None
    # ① 邮箱恢复了，但应收数据太旧：整轮不发、也不探
    box["ar"] = {"source": "imported", "as_of": (dn._now() - timedelta(days=20)).isoformat()}
    insights._LOCAL.clear()
    assert (await _round(box))["skipped"] == "stale_data" and box["probes"] == 0 and len(box["sent"]) == 1
    box["ar"] = None
    # ② 乙已经自动催过 2 次：邮箱恢复后也不再发给他
    cdoc = await dn._contact_doc(7, "乙")
    await biz_store.store().update(dn.CONTACT_KIND, 7, cdoc["id"], {"data": {**cdoc["data"], "auto_n": 2, "auto_refs": ["F1"]}})
    # ③ 甲留着的那一封：发之前别的系统显示已付 → 不发
    _says_paid(monkeypatch)
    insights._LOCAL.clear()
    r = await _round(box)
    assert r == {"sent": 0, "held": 0, "dropped": 1} and len(box["sent"]) == 1 and box["probes"] == 1
    assert (await _contact_data("乙"))["auto_n"] == 2 and "auto_stop" not in await _contact_data("甲")


async def test_7_老板批过的那一封碰上邮箱故障_批准不白用_恢复后直接发(box: Any) -> None:
    box["rows"] = [BIG]
    await _ready(box, "乙")
    assert await _round(box) == {"sent": 0, "held": 1}
    (tid,) = box["tickets"]
    box["tickets"][tid]["status"] = "APPROVED"
    box["res"] = email_box.SendResult(False, "auth", stage="login")
    n_submit = box["submits"]
    assert (await _round(box))["mailbox_down"] == "auth"
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    assert doc["data"]["approved_carry"]["ticket"] == tid and doc["data"]["fail_n"] == 0
    box["res"] = None
    insights._LOCAL.clear()
    assert await _round(box) == {"sent": 1, "held": 0} and box["submits"] == n_submit and len(box["tickets"]) == 1


async def test_7_人点发送碰上邮箱故障_不算这份稿的失败次数(box: Any) -> None:
    d = await dn.draft(7, BOSS, "甲", use_ai=False)
    box["res"] = email_box.SendResult(False, "network", stage="login")
    for _ in range(4):
        p = await dn.preview(7, BOSS, d["id"], "ap@jia.com")
        r = await dn.send(7, BOSS, d["id"], "ap@jia.com", p["token"])
        assert r["status"] == "failed" and r["class"] == "mailbox" and r["fail_n"] == 0 and r["note"] == dn.MSG["send_failed"]


# ═══════════════ 对方临时拒绝（4xx）有限次重试；永久拒收（5xx）直接停；都只管这一位 ═══════════════
async def test_7_对方临时拒绝_有限次重试_试满才按客户停_同一轮别的客户照常发(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    box["rows"] = [_row("甲", "甲贸易", "1200.00"), _row("乙", "乙贸易", "1200.00")]
    await _ready(box, "甲", "乙")
    busy = email_box.SendResult(False, "rejected", stage="rcpt", code=452)

    async def _send(msg: Any) -> Any:
        box["sent"].append(msg)
        return busy if msg["To"] == box["to_jia"] else (True, "")
    box["to_jia"] = await dn._contact(7, "甲")
    monkeypatch.setattr(email_box, "send", _send)               # 按收件人分：只有甲的邮箱在拒
    r = await _round(box)
    assert r == {"sent": 1, "held": 0, "retry_in_min": 30}      # 乙照常发出；甲排重试；没有整轮暂停
    assert "auto_stop" not in await _contact_data("甲") and (await _contact_data("甲")).get("auto_n") is None
    outs = []
    for _ in range(2):
        insights._LOCAL.clear()
        outs.append(await _round(box))
    assert [o.get("retry_in_min") for o in outs] == [30, None]  # 第 3 次仍被拒：不再重试
    stop = (await _contact_data("甲"))["auto_stop"]
    assert stop["why"] == "busy" and stop["tries"] == 3
    assert "暂时拒收" in box["boss_notes"][-1] and "甲贸易（" in box["boss_notes"][-1] and "乙贸易" not in box["boss_notes"][-1]
    assert len([m for m in box["sent"] if m["To"] == box["to_jia"]]) == 3
    assert (await dn._auto_doc(7))["data"].get("mailbox_down") is None


async def test_7_对方临时拒绝后恢复_重试成功_只计一次(box: Any) -> None:
    await _ready(box, "甲")
    box["res"] = email_box.SendResult(False, "rejected", stage="data", code=451)
    assert await _round(box) == {"sent": 0, "held": 0, "retry_in_min": 30}
    box["res"] = None
    insights._LOCAL.clear()
    assert await _round(box) == {"sent": 1, "held": 0} and (await _contact_data("甲"))["auto_n"] == 1


async def test_7_对方永久拒收_直接停这一位_同一轮别的客户照常发(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    box["rows"] = [_row("甲", "甲贸易", "1200.00"), _row("乙", "乙贸易", "1200.00")]
    await _ready(box, "甲", "乙")
    box["to_jia"] = await dn._contact(7, "甲")
    gone = email_box.SendResult(False, "rejected", stage="rcpt", code=550)

    async def _send(msg: Any) -> Any:
        box["sent"].append(msg)
        return gone if msg["To"] == box["to_jia"] else (True, "")
    monkeypatch.setattr(email_box, "send", _send)
    r = await _round(box)
    assert r == {"sent": 1, "held": 0}                          # 不排重试、不整轮暂停
    assert (await _contact_data("甲"))["auto_stop"]["why"] == "rejected" and (await _contact_data("乙"))["auto_n"] == 1
    assert "对方的邮箱服务器拒收" in box["boss_notes"][-1]


# ── 邮箱出口：哪一种失败算「可能已送达」（用真的 smtplib 发送流程·不连网）──
class _FakeSMTP(smtplib.SMTP):
    def __init__(self, mode: str) -> None:
        super().__init__(local_hostname="localhost")            # 不给地址 = 不连接
        self.mode = mode

    def ehlo_or_helo_if_needed(self) -> None:
        return None

    def mail(self, sender: str, options: Any = ()) -> tuple[int, bytes]:
        if self.mode == "drop_before_data":
            raise smtplib.SMTPServerDisconnected("gone")
        return (553, b"sender not allowed") if self.mode == "sender_refused" else (250, b"ok")

    def rcpt(self, recip: str, options: Any = ()) -> tuple[int, bytes]:
        if self.mode == "drop_at_rcpt":
            raise smtplib.SMTPServerDisconnected("gone")
        if self.mode == "rcpt_busy":
            return 452, b"mailbox full"
        return (550, b"no such user") if self.mode == "rcpt_refused" else (250, b"ok")

    def data(self, msg: Any) -> tuple[int, bytes]:
        if self.mode == "drop_after_data":
            raise smtplib.SMTPServerDisconnected("gone")
        if self.mode == "timeout_after_data":
            raise TimeoutError
        if self.mode == "odd_after_data":
            raise ValueError("unexpected")
        if self.mode == "data_busy":
            return 451, b"try again later"
        return (554, b"rejected") if self.mode == "data_refused" else (250, b"ok")

    def rset(self) -> tuple[int, bytes]:
        return 250, b"ok"

    def quit(self) -> tuple[int, bytes]:
        return 221, b"bye"

    def close(self) -> None:
        return None


@pytest.mark.parametrize("mode,want,stage,code,cls", [
    ("ok", (True, "", False), "", 0, ""),
    ("drop_before_data", (False, "network", False), "mail", 0, "mailbox"),     # 还没轮到收件人就断了：自己邮箱的问题
    ("sender_refused", (False, "rejected", False), "mail", 553, "mailbox"),    # 发件地址被自己的发信服务器拒了：同上
    ("drop_at_rcpt", (False, "network", False), "rcpt", 0, "retry"),           # 到了收件人那一步才断：有限次重试
    ("rcpt_refused", (False, "rejected", False), "rcpt", 550, "perm"),         # 对方明确且永久拒收（5xx）：不重试
    ("rcpt_busy", (False, "rejected", False), "rcpt", 452, "temp"),            # 对方临时拒绝（4xx）：有限次重试
    ("data_refused", (False, "rejected", False), "data", 554, "perm"),
    ("data_busy", (False, "rejected", False), "data", 451, "temp"),
    ("drop_after_data", (False, "network", True), "data", 0, "unsure"),        # 正文交出去之后才断：对方可能已经收到
    ("timeout_after_data", (False, "network", True), "data", 0, "unsure"),
    ("odd_after_data", (False, "other", True), "data", 0, "unsure"),
])
async def test_7_邮箱出口_失败类别不变_另带阶段拒绝码与是否已交出正文(
        monkeypatch: pytest.MonkeyPatch, mode: str, want: tuple[bool, str, bool], stage: str, code: int, cls: str) -> None:
    monkeypatch.setattr(email_box, "_smtp_login", lambda cfg: _FakeSMTP(mode))
    monkeypatch.setattr(email_box, "current_cfg", lambda: {})
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "ar@ourco.com", "pay@example.com", "x"
    msg.set_content("hello")
    res = await email_box.send(msg)
    ok, why = res                                               # 原来的两个值的写法照旧能用
    assert (ok, why, res.handed_over) == want and res == (want[0], want[1])
    assert (res.stage, res.code) == (stage, code)
    assert res.mailbox_fault is (cls == "mailbox") and res.temporary is (cls == "temp")
    if not ok:
        assert dn._fail_class(res) == cls                       # 催收按它分四种处理


async def test_7_登录阶段失败_恒为确定没发出(monkeypatch: pytest.MonkeyPatch) -> None:
    def _login(cfg: Any) -> Any:
        raise smtplib.SMTPAuthenticationError(535, b"bad")
    monkeypatch.setattr(email_box, "_smtp_login", _login)
    monkeypatch.setattr(email_box, "current_cfg", lambda: {})
    res = await email_box.send(EmailMessage())
    assert tuple(res) == (False, "auth") and res.handed_over is False
    assert res.stage == "login" and res.mailbox_fault is True and dn._fail_class(res) == "mailbox"
    probe = await email_box.probe_send()                        # 探测：只登录、不发任何东西，失败类别同一套
    assert tuple(probe) == (False, "auth") and probe.stage == "login"

    import ssl
    for exc in (ConnectionRefusedError(), TimeoutError(), ssl.SSLError("handshake failed"), smtplib.SMTPConnectError(421, b"busy")):
        def _conn(cfg: Any, exc: Exception = exc) -> Any:
            raise exc
        monkeypatch.setattr(email_box, "_smtp_login", _conn)
        res = await email_box.send(EmailMessage())
        assert tuple(res) == (False, "network") and res.handed_over is False, exc
        assert res.stage == "login" and res.mailbox_fault is True and dn._fail_class(res) == "mailbox", exc
        assert tuple(await email_box.probe_send()) == (False, "network")

    quits = {"n": 0}

    class _Ok:
        def quit(self) -> None:
            quits["n"] += 1

        def send_message(self, msg: Any) -> None:
            raise AssertionError("探测不许发任何东西")
    monkeypatch.setattr(email_box, "_smtp_login", lambda cfg: _Ok())
    assert tuple(await email_box.probe_send()) == (True, "") and quits["n"] == 1


def test_7_没带阶段信息的结果_登录失败算自己邮箱的问题_拒收按永久_其余有限次重试() -> None:
    """只有测试替身会回不带阶段的两个值；真的出口每次都带。按从严的一边归类。"""
    assert dn._fail_class((False, "auth")) == "mailbox"
    assert dn._fail_class((False, "rejected")) == "perm"         # 读不出拒绝码：不重试
    assert dn._fail_class((False, "network")) == "retry" and dn._fail_class((False, "other")) == "retry"
    assert dn._fail_class(email_box.SendResult(False, "rejected", stage="rcpt", code=421)) == "temp"
    assert dn._fail_class(email_box.SendResult(False, "rejected", stage="rcpt", code=0)) == "perm"


def test_7_另两处发信的写法没受影响() -> None:
    """邮件回复 / 自动回执仍按两个值取（失败类别四种一个字没变），不认「可能已送达」这个新标记。"""
    from poc_pharma.channels import email_api, email_receipt
    assert "ok, why = await email_box.send(msg)" in inspect.getsource(email_api)
    assert "ok, why = await email_box.send(msg)" in inspect.getsource(email_receipt)
    src = inspect.getsource(email_box.send)
    for kind in ('"auth"', '"rejected"', '"network"', '"other"'):
        assert kind in src


# ═══════════════ W-1 自动轮与人工撞上同一位客户 ═══════════════
async def test_W1_自动轮挑完人之后人工刚好发了同一位_自动轮不再发(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """审计 reliability test_r4::test_A 的改写：原来同一位客户一分钟内收到两封（还发去了不同的地址）。"""
    await _ready(box, "甲")
    done = {"n": 0}

    async def _brk(eid: Any) -> tuple[bool, str]:
        if not done["n"]:                                       # 自动轮轮到这位客户之前的空档里，经理在页面上点了发送
            done["n"] = 1
            d = await dn.draft(7, BOSS, "甲", use_ai=False)
            p = await dn.preview(7, BOSS, d["id"], "pay@human.com")
            assert (await dn.send(7, BOSS, d["id"], "pay@human.com", p["token"]))["status"] == "sent"
        return True, ""
    monkeypatch.setattr(dn, "_breaker_ok", _brk)
    r = await _round(box)
    assert r == {"sent": 0, "held": 0} and [m["To"] for m in box["sent"]] == ["pay@human.com"]
    assert ("dunning_auto_skip_touched", {"eid": 7}) in box["audit"]
    assert (await _contact_data("甲")).get("auto_n") is None
    insights._LOCAL.clear()
    assert await _round(box) == {"sent": 0, "held": 0} and len(box["sent"]) == 1     # 之后按 14 天规矩


async def test_W1_挑完人之后人刚重新起草了一份_自动轮不盖掉也不发(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _ready(box, "甲")
    done = {"n": 0}

    async def _brk(eid: Any) -> tuple[bool, str]:
        if not done["n"]:
            done["n"] = 1
            d = await dn.draft(7, BOSS, "甲", use_ai=False)
            await dn.edit(7, BOSS, d["id"], "人改过的主题", "人改过的正文")
        return True, ""
    monkeypatch.setattr(dn, "_breaker_ok", _brk)
    assert await _round(box) == {"sent": 0, "held": 0} and box["sent"] == []
    doc = (await biz_store.store().list(dn.KIND, 7))[0]
    assert doc["status"] == "draft" and doc["data"]["text"] == "人改过的正文" and not doc["data"].get("auto_draft")


async def test_W1_留存稿被人放弃了_自动轮不再发它(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _ready(box, "甲")
    box["send_ok"] = False
    await _round(box)
    box["send_ok"] = True
    doc = (await biz_store.store().list(dn.KIND, 7))[0]

    async def _brk(eid: Any) -> tuple[bool, str]:
        cur = await dn.get(7, doc["id"])
        if cur["status"] == "failed":
            await dn.discard(7, doc["id"])                      # 轮到它之前，人把这份稿放弃了
        return True, ""
    monkeypatch.setattr(dn, "_breaker_ok", _brk)
    assert await _round(box) == {"sent": 0, "held": 0} and len(box["sent"]) == 1


async def test_W1_对照_没人动过_照常发_读不出最新稿时不发(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _ready(box, "甲")
    real = dn._latest
    calls = {"n": 0}

    async def _flaky(eid: Any, key: str) -> Any:
        calls["n"] += 1
        if calls["n"] >= 2:                                     # 挑人时读得到，发之前那一次读不出
            raise RuntimeError("库不通")
        return await real(eid, key)
    monkeypatch.setattr(dn, "_latest", _flaky)
    assert await _round(box) == {"sent": 0, "held": 0} and box["sent"] == []
    monkeypatch.setattr(dn, "_latest", real)
    assert await _round(box) == {"sent": 1, "held": 0} and len(box["sent"]) == 1


# ═══════════════ 给人看的新句子都有英 / 马译文 ═══════════════
def test_新增的通知与提示_英马词典里都有_句型按行拆得开() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    texts = [*dn.STOP_NOTE.values(), *dn.ROUND_NOTE.values(), *dn.MAILBOX_NOTE.values(), dn.MSG["send_unsure"]]
    miss = [t for t in texts if t not in en or t not in ms]
    assert not miss, miss
    for t in texts:
        assert "\n" not in t and len(t) <= 200                  # 前端按行拆开逐句认句型（一行 400 字以内才认）
    text = dn.stopped_text([{"row": {"customer": "甲贸易"}, "to": "pay@a.com", "why": "rejected", "tries": 1},
                            {"row": {"customer": "乙实业"}, "to": "ap@b.com", "why": "network", "tries": 3, "approved": True}])
    lines = text.split("\n")
    assert lines[0] == dn.STOP_NOTE["head"] and lines[-2] == dn.STOP_NOTE["how"] and len(lines) == 5
    assert lines[1].startswith("甲贸易（pa•••@a.com）：对方的邮箱服务器拒收")
    assert lines[2].startswith("乙实业（ap•••@b.com）：连续 3 次发送失败（发送过程中连接中断")
    assert lines[-1] == dn.STOP_NOTE["carry"].replace("{n}", str(dn.CARRY_DAYS))


def test_给客户与老板的文字里没有模型名厂商名() -> None:
    blob = "".join([*dn.STOP_NOTE.values(), *dn.ROUND_NOTE.values(), *dn.MAILBOX_NOTE.values(), dn.MSG["send_unsure"]]).lower()
    for bad in ("claude", "anthropic", "openai", "gpt", "token", "opus", "sonnet"):
        assert bad not in blob
