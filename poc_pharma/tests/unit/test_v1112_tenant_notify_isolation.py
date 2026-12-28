"""全链路审查·多企业隔离与通知这一路的行为锁（中央开着 FF_MULTI_TENANT=1）。

① 托管企业的通知不进中央全局渠道（WorkBuddy/秘书汇报/企微群/企微私信/值班群）·Esther 按企业取
② 通知按人投递 to_uid（只给那个人看·员工能看/删/清自己的）
③ 老板专属五类经理看不到·新账号已读水位从当前最新起算
④ 去重键分企业/分人
⑤ 办成事播报：老板通道节流·安静时段跟 clock.tz()
⑥ 托管企业不能写中央对外客服库·清库/删库要再验身
⑦ 托管企业不能碰中央飞书凭证/群/台账·单租户换凭证要再验身
⑧ 上线/下线按企业存
⑨ 红线名单：托管下加词/复核收归服务商·删要再验身
⑩ 台账链接不给托管企业
⑪⑭ 诊断包拒·系统状态只给本企业
⑫ 托管下客服预算由服务商统一管理
⑬ 客服名额通知跳上线页·闲置账号日期按本地时区
单租户（客户机）逐字节不变的地方都有对照断言。
"""
from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import pathlib
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from poc_pharma.shared import secretary_outbox as so

ROOT = pathlib.Path(__file__).resolve().parents[3]


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = str(v)
        return True

    async def getdel(self, k):
        return self.kv.pop(k, None)

    async def incr(self, k):
        self.kv[k] = str(int(self.kv.get(k, 0)) + 1)
        return int(self.kv[k])

    async def expire(self, k, ttl):
        return True

    async def lpush(self, k, v):
        self.lists.setdefault(k, []).insert(0, v)

    async def ltrim(self, k, a, b):
        self.lists[k] = self.lists.get(k, [])[a:b + 1]

    async def lrange(self, k, a, b):
        lst = self.lists.get(k, [])
        return lst[a:] if b == -1 else lst[a:b + 1]

    async def lrem(self, k, count, v):
        lst = self.lists.get(k, [])
        if v in lst:
            lst.remove(v)
            return 1
        return 0

    async def delete(self, k):
        self.kv.pop(k, None)
        self.lists.pop(k, None)
        return 1

    async def rpop(self, k):
        lst = self.lists.get(k, [])
        return lst.pop() if lst else None


@pytest.fixture
def fr(monkeypatch):
    r = _FakeRedis()

    async def _r():
        return r

    monkeypatch.setattr(so, "_get_redis", _r)
    r.wecom: list[str] = []   # type: ignore[attr-defined]

    async def _wc(text, from_agent):
        r.wecom.append(text)   # type: ignore[attr-defined]

    async def _dm(text, from_agent):
        r.wecom.append("dm:" + text)   # type: ignore[attr-defined]

    monkeypatch.setattr(so, "_push_wecom", _wc)
    monkeypatch.setattr(so, "_push_wecom_dm", _dm)
    return r


@pytest.fixture
def multi(monkeypatch):
    """中央多租户：FF_MULTI_TENANT=1、没钉 INSTANCE_ENTERPRISE_ID、中央自家企业 = 1。"""
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", "1")


@pytest.fixture
def single(monkeypatch):
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID", raising=False)


def _no_stepup_db(monkeypatch):
    from poc_pharma.shared import stepup

    async def _mode(user):
        return "password"

    monkeypatch.setattr(stepup, "mode_for", _mode)


BOSS7 = {"role": "boss", "user_id": 71, "enterprise_id": 7, "account": "b7"}
MGR7 = {"role": "manager", "user_id": 72, "enterprise_id": 7}
EMP7 = {"role": "sales", "user_id": 73, "enterprise_id": 7}


# ── ① 托管企业通知不进中央全局渠道 ─────────────────────────────────────────

async def test_managed_enterprise_notice_skips_central_global_channels(fr, multi, monkeypatch):
    """托管企业（7）的通知：只进它自己的桶，中央 WorkBuddy 原队列 / 秘书汇报 / 企微一律不推。"""
    monkeypatch.setenv("FF_SECRETARY_REPORT", "1")
    assert await so.notify_secretary("华康 9 折审批待批", "orchestrator", eid=7) is True
    assert so._KEY not in fr.lists                      # 中央 WorkBuddy 原队列一条都没有
    assert len(fr.lists[so._KEY + ":7"]) == 1           # 7 自己的 Esther 桶
    assert len(fr.lists[so._KEY_DASH + ":7"]) == 1      # 7 自己的桌面通知
    assert not any(k.startswith(so._KEY_REPORT) for k in fr.lists)
    assert fr.wecom == []


async def test_home_enterprise_notice_reaches_central_global_channels(fr, multi, monkeypatch):
    """中央自家企业（1）的通知照旧进全局渠道（秘书汇报/企微群/企微私信）。"""
    monkeypatch.setenv("FF_SECRETARY_REPORT", "1")
    assert await so.notify_secretary("自家进展", "Aria", eid=1) is True
    assert len(fr.lists[so._KEY + ":1"]) == 1
    assert len(fr.lists[so._KEY_REPORT + ":1"]) == 1
    assert fr.wecom == ["自家进展", "dm:自家进展"]


async def test_no_home_configured_or_unknown_eid_is_fail_closed(fr, multi, monkeypatch):
    """没配中央自家企业 → 全局渠道一律不推；归属不明（eid=None）→ 什么都不推、返回 False。"""
    assert await so.notify_secretary("没归属", "运维", eid=None) is False
    assert fr.lists == {} and fr.wecom == []
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID")
    assert await so.notify_secretary("自家但没配", "Aria", eid=1) is True
    assert fr.wecom == []


async def test_single_tenant_keys_and_channels_unchanged(fr, single, monkeypatch):
    """单租户：键名、全局渠道、去重键与原来逐字节一致。"""
    monkeypatch.setenv("FF_SECRETARY_REPORT", "1")
    assert await so.notify_secretary("出图完成了", "Aria") is True
    assert set(fr.lists) == {so._KEY, so._KEY_DASH, so._KEY_REPORT, so._KEY_LOG}
    assert fr.wecom == ["出图完成了", "dm:出图完成了"]
    old = "secretary:dedup:" + hashlib.sha1("Aria|出图完成了".encode()).hexdigest()[:16]
    assert old in fr.kv


async def test_workbuddy_endpoint_drains_home_bucket_only(fr, multi, monkeypatch):
    """/api/secretary/updates（全局秘书令牌）多租户下只取中央自家那一桶。"""
    from poc_pharma import dashboard_api
    monkeypatch.setenv("SECRETARY_TOKEN", "S3")
    await so.notify_secretary("别家的", "Iris", eid=7)
    await so.notify_secretary("自家的", "Iris", eid=1)
    out = await dashboard_api.secretary_updates(x_secretary_token="S3")
    assert [u["text"] for u in out["updates"]] == ["自家的"]
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID")
    assert await so.drain_workbuddy() == []


async def test_esther_check_my_updates_takes_own_enterprise_bucket(fr, multi, monkeypatch):
    """别家老板问 Esther「有我的消息吗」取不走别家（中央）的通知——按提问人企业那一桶取。（合并 后这条只给老板本人：这里以七号
    企业老板的身份问。）"""
    from poc_pharma.agents.secretary.capabilities import team_relay
    from poc_pharma.shared import caller_identity as ci
    from poc_pharma.shared.kb_tool import current_chat_id

    async def _boss():
        return ci.BOSS, {"user_id": 73, "enterprise_id": 7}
    monkeypatch.setattr(ci, "caller", _boss)
    await so.notify_secretary("中央自家的", "Iris", eid=1)
    await so.notify_secretary("七号自家的", "Iris", eid=7)
    tok = current_chat_id.set("dash:7:73")
    try:
        got = await team_relay.check_my_updates()
    finally:
        current_chat_id.reset(tok)
    assert [u["text"] for u in got["updates"]] == ["七号自家的"]
    assert len(fr.lists[so._KEY + ":1"]) == 1          # 中央那条原样还在


async def test_report_to_boss_only_drains_home_report_queue(fr, multi, monkeypatch):
    """秘书主动汇报（私信本机老板）多租户下只汇报中央自家企业；没配自家企业 → 不汇报。"""
    from poc_pharma.feishu import group_post
    sent: list = []

    async def _dm(persona, oid, text):
        sent.append(text)
        return True

    monkeypatch.setattr(group_post, "dm_as_persona", _dm)
    monkeypatch.setenv("FF_SECRETARY_REPORT", "1")
    monkeypatch.setenv("SECRETARY_BOSS_OPEN_ID", "ou_boss")
    await so.notify_secretary("别家折扣 8 折", "Aria", eid=7)
    await so.notify_secretary("自家出图好了", "Aria", eid=1)
    assert await so.report_to_boss() is True
    assert "自家出图好了" in sent[0] and "8 折" not in sent[0]
    monkeypatch.delenv("CENTRAL_HOME_ENTERPRISE_ID")
    assert await so.report_to_boss() is False
    src = (ROOT / "poc_pharma/agents/orchestrator/scheduled_jobs.py").read_text(encoding="utf-8")
    seg = src[src.index("async def secretary_report"):][:900]
    assert "home_eid_sync() is None" in seg


async def test_notify_oncall_webhook_only_for_home_enterprise(fr, multi, monkeypatch):
    """值班群 webhook（FEISHU_ONCALL_WEBHOOK）多租户下只发中央自家企业的。"""
    from poc_pharma.shared import http_client, ops_notify
    posted: list = []

    class _Resp:
        status_code = 200

    class _C:
        async def post(self, url, json=None, timeout=None):
            posted.append(json["content"]["text"])
            return _Resp()

    monkeypatch.setattr(http_client, "get_client", lambda: _C())
    monkeypatch.setenv("FEISHU_ONCALL_WEBHOOK", "https://hook.example/x")
    assert await ops_notify.notify_oncall("别家告警", eid=7) is True   # 进了 7 自己的通知中心
    assert posted == []
    await ops_notify.notify_oncall("自家告警", eid=1)
    assert posted == ["自家告警"]


# ── ② 通知按人投递 ─────────────────────────────────────────────────────────

def test_notify_secretary_signature_backward_compatible():
    """接口形状：text, from_agent, eid 位置参数照旧；dedup / to_uid / audience 只能按名字传。"""
    sig = inspect.signature(so.notify_secretary)
    ps = sig.parameters
    assert list(ps)[:3] == ["text", "from_agent", "eid"]
    for k in ("dedup", "to_uid", "audience"):
        assert ps[k].kind is inspect.Parameter.KEYWORD_ONLY
    assert ps["to_uid"].default is None and ps["eid"].default is None


async def test_to_uid_item_only_visible_to_that_person(fr, multi):
    """点名给 73 号的：73 看得到；老板、经理、别的员工都看不到。"""
    await so.notify_secretary("你提交的审批 #5 已批准", "orchestrator", eid=7, to_uid=73)
    await so.notify_secretary("全企业通知", "Nova", eid=7)
    assert [d["text"] for d in await so.center_history(eid=7, viewer=EMP7)] == ["你提交的审批 #5 已批准"]
    for v in (BOSS7, MGR7):
        assert [d["text"] for d in await so.center_history(eid=7, viewer=v)] == ["全企业通知"]
    assert await so.center_history(eid=7, viewer={"role": "sales", "user_id": 99}) == []


async def test_to_uid_item_skips_boss_channels(fr, multi, monkeypatch):
    """点名到人的不进老板的 WorkBuddy/Esther 桶/企微，只进那个人的轻提示桶与通知中心。"""
    monkeypatch.setenv("FF_SECRETARY_REPORT", "1")
    assert await so.notify_secretary("给你的", "Nova", eid=1, to_uid=11) is True
    assert set(fr.lists) == {so._KEY_DASH + ":1:u11", so._KEY_LOG + ":1"}
    assert fr.wecom == []
    rec = json.loads(fr.lists[so._KEY_LOG + ":1"][0])
    assert rec["to_uid"] == 11 and "aud" not in rec


async def test_invalid_to_uid_is_not_broadcast(fr, single):
    """to_uid 传了却不是正整数 → 不发（绝不退化成全企业广播）。"""
    for bad in ("abc", 0, -3):
        assert await so.notify_secretary("x", "Nova", to_uid=bad) is False
    assert fr.lists == {}


async def test_employee_endpoints_see_mark_delete_clear_own_items(fr, multi):
    """员工能在通知中心看到/标已读/删/清自己的；删不到全企业的；老板清空不动员工的个人通知。"""
    from poc_pharma import dashboard_api as d
    await so.notify_secretary("给员工 73", "Nova", eid=7, to_uid=73)
    await so.notify_secretary("全企业", "Nova", eid=7)
    got = await d.dashboard_notify_center(user=EMP7)
    assert [i["text"] for i in got["items"]] == ["给员工 73"] and got["unread"] == 1
    assert (await d.dashboard_notify_center_read(user=EMP7))["ok"] is True
    shared_id = next(json.loads(v)["id"] for v in fr.lists[so._KEY_LOG + ":7"]
                     if json.loads(v)["text"] == "全企业")
    assert (await d.dashboard_notify_center_delete(d.NotifyCenterDeleteBody(id=shared_id), user=EMP7))["ok"] is False
    assert (await d.dashboard_notify_center_clear(user=BOSS7))["ok"] is True
    left = [json.loads(v)["text"] for v in fr.lists[so._KEY_LOG + ":7"]]
    assert left == ["给员工 73"]                         # 老板清空只清他看得见的
    assert (await d.dashboard_notify_center_clear(user=EMP7))["ok"] is True
    assert fr.lists[so._KEY_LOG + ":7"] == []


async def test_toast_queue_split_by_viewer(fr, single):
    """轻提示队列按人取：员工只取自己的；经理取公共的；老板另取老板专属。"""
    from poc_pharma import dashboard_api as d
    await so.notify_secretary("公共一条", "Nova")
    await so.notify_secretary("积分余额不足：当前剩余 1,000 积分", "运维")   # 老板专属
    await so.notify_secretary("给 3 号", "Nova", to_uid=3)
    emp = {"role": "sales", "user_id": 3}
    assert [u["text"] for u in (await d.dashboard_notifications(user=emp))["updates"]] == ["给 3 号"]
    mgr = {"role": "manager", "user_id": 2}
    assert [u["text"] for u in (await d.dashboard_notifications(user=mgr))["updates"]] == ["公共一条"]
    boss = {"role": "boss", "user_id": 1}
    texts = [u["text"] for u in (await d.dashboard_notifications(user=boss))["updates"]]
    assert texts and "积分余额不足" in texts[0]


# ── ③ 老板专属通知 + 新账号水位 ─────────────────────────────────────────────

@pytest.mark.parametrize("text,who", [
    ("⚠️ 员工行为告警｜张三\n类别：导出（重）", "运维"),
    ("⚠️ 查价异常｜李四 今天查价 300 次", "运维"),
    ("有 2 个员工账号超过 90 天没登录了：\n· 王五（139****9000）", "Esther"),
    ("✅ 审批单 #8 已批准：该成员的账户已删除（个人资料与登录信息已清除）", "orchestrator"),
    ("Aria报告：长期目标已达成 ✅", "sales"),
    ("🪫 积分余额不足：当前剩余 1,800 积分。请及时到后台「我的订阅」充值", "运维"),
    ("系统发现本企业的 AI 用量在短时间内异常激增，为保护贵司积分，已临时放缓", "secretary"),
    ("对外客服今天的咨询名额已用完（今日 30 次·约 900 积分）", "concierge"),
])
async def test_boss_only_types_hidden_from_manager(fr, single, text, who):
    """五类（员工监控告警/闲置账号/账户删除/长期目标/积分与充值）只给老板，经理看不到。"""
    await so.notify_secretary(text, who)
    assert len(await so.center_history(viewer={"role": "boss", "user_id": 1})) == 1
    assert await so.center_history(viewer={"role": "manager", "user_id": 2}) == []


@pytest.mark.parametrize("text", [
    "📋 新审批单 #39｜client｜改价须经老板审批\n内容：把华康的协议价改成 ¥42.00",
    "💰 价格更新：维C泡腾片 正常价 ¥18.00",
    "Aria 已出好产品图：维C泡腾片",
    "草稿「新品短片」没能在员工电脑上接着出片：要改用服务器出片吗？大约扣 25 积分",
])
async def test_normal_notices_still_visible_to_manager(fr, single, text):
    """审批/价格/出图/出片这类照旧老板与经理都看得到（带「积分」的出片通知也不算老板专属）。"""
    await so.notify_secretary(text, "Nova")
    assert len(await so.center_history(viewer={"role": "manager", "user_id": 2})) == 1


async def test_legacy_items_without_aud_reclassified_on_read(fr, single):
    """改版前落下的历史（没有 aud 字段）读时按类型补判：老板专属的不再漏给经理。"""
    fr.lists[so._KEY_LOG] = [json.dumps({"id": 1, "ts": so._now_ts(), "from": "sales",
                                         "text": "Aria报告：长期目标卡住了"})]
    assert await so.center_history(viewer={"role": "manager", "user_id": 2}) == []
    assert len(await so.center_history(viewer={"role": "boss", "user_id": 1})) == 1


async def test_explicit_audience_overrides_classifier(fr, single):
    """调用方显式 audience=all 时以调用方为准（类型判定只是兜底）。"""
    await so.notify_secretary("积分规则调整说明", "Nova", audience="all")
    assert len(await so.center_history(viewer={"role": "manager", "user_id": 2})) == 1


async def test_new_account_read_mark_seeded_to_latest(fr, single):
    """新账号开户把已读水位钉在当前最新——一登录不是满屏未读；老账号已有水位不动。"""
    for i in range(5):
        await so.notify_secretary(f"旧通知 {i}", "Nova")
    assert await so.center_read_mark_seed(42) is True
    assert await so.center_read_mark(42) == 5
    fr.kv["notify:center:read:7"] = "2"
    assert await so.center_read_mark_seed(7) is True
    assert await so.center_read_mark(7) == 2
    src = (ROOT / "poc_pharma/shared/webauth.py").read_text(encoding="utf-8")
    seg = src[src.index("async def create_user"):src.index("async def rotate_invite_code")]
    assert "center_read_mark_seed(row[\"user_id\"])" in seg


# ── ④ 去重键分企业 ─────────────────────────────────────────────────────────

async def test_dedup_scoped_by_enterprise_and_person(fr, multi):
    """同一段话：A 企业与 B 企业、发给张三与发给李四，互不吞。"""
    assert await so.notify_secretary("今日晨报已生成", "Atlas", eid=7)
    assert await so.notify_secretary("今日晨报已生成", "Atlas", eid=8)
    assert len(fr.lists[so._KEY_DASH + ":7"]) == 1 and len(fr.lists[so._KEY_DASH + ":8"]) == 1
    await so.notify_secretary("审批 #3 已批准", "Nova", eid=7, to_uid=73)
    await so.notify_secretary("审批 #3 已批准", "Nova", eid=7, to_uid=74)
    assert len(fr.lists[so._KEY_DASH + ":7:u73"]) == 1 and len(fr.lists[so._KEY_DASH + ":7:u74"]) == 1


# ── ⑤ 办成事播报 ──────────────────────────────────────────────────────────

async def test_team_feed_boss_channel_throttled_with_summary(monkeypatch, single):
    """老板通道节流：窗口内第一件当场报，其余攒着，下一次报时带上「还办成了 N 件」。"""
    from poc_pharma.shared import team_feed
    r = _FakeRedis()

    async def _gr():
        return r

    monkeypatch.setattr(team_feed, "_get_redis", _gr)
    notes: list[str] = []

    async def _notify(text, from_agent="team", **kw):
        notes.append(text)
        return True

    monkeypatch.setattr(so, "notify_secretary", _notify)
    monkeypatch.setattr(team_feed, "_quiet_now", lambda: True)   # 不进群，只看老板通道
    for _ in range(3):
        await team_feed._announce("sales", "generate_quotation")
    assert len(notes) == 1
    r.kv.pop("feed:boss:local:sales")                           # 窗口到期
    await team_feed._announce("sales", "generate_quotation")
    assert len(notes) == 2 and "还办成了 2 件" in notes[1]


async def test_team_feed_quiet_hours_follow_clock_tz(monkeypatch):
    """安静时段按 clock.tz()（APP_TIMEZONE）判，不再写死吉隆坡。"""
    from poc_pharma.shared import clock, team_feed
    seen: list = []
    utc = UTC

    class _DT(datetime):
        @classmethod
        def now(cls, tz=None):
            seen.append(tz)
            return datetime(2026, 1, 1, 23, 0, tzinfo=tz)

    monkeypatch.setattr(clock, "tz", lambda: utc)
    monkeypatch.setattr(team_feed, "datetime", _DT)
    assert team_feed._quiet_now() is True and seen == [utc]
    src = (ROOT / "poc_pharma/shared/team_feed.py").read_text(encoding="utf-8")
    assert "Asia/Kuala_Lumpur" not in src


async def test_team_feed_multi_tenant_routes_by_enterprise_skips_central_group(monkeypatch, multi):
    """多租户：托管企业办成的事只报给它自己的老板，不播进中央自家的飞书团队群。"""
    from poc_pharma.agents.orchestrator import standup
    from poc_pharma.shared import team_feed
    from poc_pharma.shared.kb_tool import current_chat_id
    r = _FakeRedis()

    async def _gr():
        return r

    monkeypatch.setattr(team_feed, "_get_redis", _gr)
    calls: list = []

    async def _notify(text, from_agent="team", eid=None, **kw):
        calls.append(eid)
        return True

    posted: list = []

    async def _post(persona, chat_id, text):
        posted.append(text)

    monkeypatch.setattr(so, "notify_secretary", _notify)
    monkeypatch.setattr(standup, "_post_as", _post)
    monkeypatch.setattr(team_feed, "_quiet_now", lambda: False)
    tok = current_chat_id.set("dash:7:73")
    try:
        await team_feed._announce("sales", "generate_contract")
    finally:
        current_chat_id.reset(tok)
    assert calls == [7] and posted == []


# ── ⑥ 中央对外客服库 + 再验身 ────────────────────────────────────────────

async def test_hosted_enterprise_cannot_write_concierge_kb(multi):
    """上传 / 捞回 / 主题页处置 指向对外客服库 → 多租户一律 403。"""
    from poc_pharma import dashboard_api as d
    with pytest.raises(HTTPException) as e1:
        await d.kb_upload(files=[], scope="concierge_kb", sensitivity="", user=BOSS7)
    with pytest.raises(HTTPException) as e2:
        await d.kb_restore_source(d.KbRestoreSourceBody(scope="concierge_kb", source_name="a"), user=BOSS7)
    with pytest.raises(HTTPException) as e3:
        await d.kb_topic_page_action(d.TopicPageActionBody(scope="concierge_kb", topic="t", action="mark_poor"),
                                     user=BOSS7)
    assert e1.value.status_code == e2.value.status_code == e3.value.status_code == 403


async def test_kb_wizard_confirm_hosted_rejects_public_and_scopes_internal(monkeypatch, multi):
    """建库向导：托管下「对外公开」不入中央客服库（如实报原因），「对内」落本企业 internal:{eid}。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.db import db_client
    from poc_pharma.shared import kb_intake_status, kb_wizard, knowledge_base, rx_scrub

    class _Conn:
        async def fetchrow(self, sql, *a):
            return {"status": "pending", "enterprise_id": 7}

        async def execute(self, sql, *a):
            return "UPDATE 1"

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()

    async def _load(conn, job_id):
        return [{"name": "外.pdf", "scope": "对外公开", "text": "公开", "faqs": []},
                {"name": "内.pdf", "scope": "对内", "text": "内部", "faqs": []}]

    targets: list[str] = []

    async def _ingest(target, name, text, **kw):
        targets.append(target)
        return {"chunks": 1}

    async def _same(t):
        return t

    async def _rec(*a, **k):
        return None

    monkeypatch.setattr(db_client, "get_connection", _gc)
    monkeypatch.setattr(kb_wizard, "_load", _load)
    monkeypatch.setattr(knowledge_base, "ingest_document_whole", _ingest)
    monkeypatch.setattr(rx_scrub, "scrub_text", _same)
    monkeypatch.setattr(kb_intake_status, "record", _rec)
    from poc_pharma.shared import soul_builder
    monkeypatch.setattr(soul_builder, "fire_and_forget", lambda *a, **k: None)
    r = await d.kb_wizard_confirm(5, d.KbWizardConfirmBody(), user=BOSS7)
    assert targets == ["internal:7"]
    assert r["ingested"] == 1 and r["rejected"][0]["name"] == "外.pdf"
    assert "服务商" in r["rejected"][0]["issues"][0]


async def test_kb_clear_requires_recent_reauth(monkeypatch, single):
    """清空整库 = 高危：没在 10 分钟内验过身 → 428；验过 → 放行。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import knowledge_base
    _no_stepup_db(monkeypatch)
    done: list = []

    async def _clear(sc):
        done.append(sc)
        return {"ok": True}

    async def _del(*a, **k):
        return None

    monkeypatch.setattr(knowledge_base, "clear_scope", _clear)
    monkeypatch.setattr(d, "_kb_del_original", _del)
    user = {"role": "boss", "user_id": 1}
    with pytest.raises(HTTPException) as ei:
        await d.kb_clear_scope(d.KbClearBody(), user=user)
    assert ei.value.status_code == 428 and done == []
    import time
    await d.kb_clear_scope(d.KbClearBody(), user={**user, "reauth_at": time.time()})
    assert done == ["internal"]


async def test_kb_source_delete_reauth_only_on_multi_tenant(monkeypatch, single):
    """删单份资料：单租户不变（不要求再验身）；多租户下仍允许的删除要再验身。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import knowledge_base
    _no_stepup_db(monkeypatch)

    async def _ds(sc, name):
        return {"ok": True}

    async def _del(*a, **k):
        return None

    monkeypatch.setattr(knowledge_base, "delete_source", _ds)
    monkeypatch.setattr(d, "_kb_del_original", _del)
    assert (await d.kb_delete_source(scope="", name="a", user={"role": "boss", "user_id": 1}))["ok"]
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    with pytest.raises(HTTPException) as ei:
        await d.kb_delete_source(scope="", name="a", user=BOSS7)
    assert ei.value.status_code == 428


# ── ⑦ 中央飞书 ─────────────────────────────────────────────────────────────

async def test_hosted_enterprise_cannot_touch_central_feishu(multi):
    """飞书规格 / 拉群 / 换凭证 / 一键建台账：多租户一律 403（先拒，不必白验身）。"""
    from poc_pharma import dashboard_api as d
    for call in (lambda: d.feishu_setup_info(user=BOSS7),
                 lambda: d.feishu_team_chat(user=BOSS7),
                 lambda: d.feishu_save_credentials(d.FeishuCredentialsBody(items=[]), user=BOSS7),
                 lambda: d.ledgers_seed_all(user=BOSS7)):
        with pytest.raises(HTTPException) as ei:
            await call()
        assert ei.value.status_code == 403


async def test_feishu_credentials_require_reauth_single_tenant(monkeypatch, single):
    """单租户换飞书凭证要再验身（428 + X-QK-Reauth）。"""
    from poc_pharma import dashboard_api as d
    _no_stepup_db(monkeypatch)
    with pytest.raises(HTTPException) as ei:
        await d.feishu_save_credentials(d.FeishuCredentialsBody(items=[]), user={"role": "boss", "user_id": 1})
    assert ei.value.status_code == 428 and ei.value.headers.get("X-QK-Reauth") == "1"
    api = (ROOT / "frontend/src/api.ts").read_text(encoding="utf-8")
    for path in ("/api/dashboard/feishu/credentials", "/api/dashboard/kb/clear", "/api/dashboard/redline/terms?term=",
                 "/api/dashboard/kb/sources?scope=", "/api/dashboard/kb/topic-pages/action"):
        line = next(ln for ln in api.splitlines() if path in ln and "req(" in ln)
        assert "withReauth(" in line, path


# ── ⑧ 上线/下线按企业 ──────────────────────────────────────────────────────

class _GLRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, nx=False, ex=None):
        self.kv[k] = v
        return True


@pytest.fixture
def glr(monkeypatch):
    from poc_pharma.shared import go_live
    r = _GLRedis()

    async def _r():
        return r

    monkeypatch.setattr(go_live, "_redis", _r)
    monkeypatch.setitem(go_live._CACHE, "online", True)
    return r


async def test_go_live_offline_is_per_enterprise_on_multi_tenant(glr, multi):
    """托管企业 7 点下线：只写它自己的键，中央全局键与本机缓存（飞书 bot/公网客服）都不动。"""
    from poc_pharma.shared import go_live
    r = await go_live.set_online(False, 7)
    assert r["ok"] and glr.kv == {"settings:go_live_online:7": "0"}
    assert go_live.is_online() is True
    assert await go_live.online_for(7) is False and await go_live.online_for(8) is True
    await go_live.set_online(False, 1)                    # 中央自家企业下线 → 本机渠道跟着下线
    assert go_live.is_online() is False
    assert "settings:go_live_online" not in glr.kv


async def test_go_live_unknown_enterprise_refused_on_multi_tenant(glr, multi):
    """归属不明 → 拒绝（绝不落到全局键把整个中央带下线）。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import go_live
    r = await go_live.set_online(False, None)
    assert r["ok"] is False and glr.kv == {}
    with pytest.raises(HTTPException) as ei:
        await d.go_live_set(d.GoLiveBody(online=False), user={"role": "boss", "user_id": 9})
    assert ei.value.status_code == 400


async def test_go_live_single_tenant_global_key_unchanged(glr, single):
    """单租户：沿用原全局键。"""
    from poc_pharma.shared import go_live
    await go_live.set_online(False, 3)
    assert glr.kv == {"settings:go_live_online": "0"} and go_live.is_online() is False
    assert await go_live.online_for_session("pub:abc") is False


async def test_concierge_online_follows_session_enterprise(glr, multi):
    """对外客服判在线：公网访客会话归中央自家企业；dash 会话按那家企业。refresh 读自家企业的键。"""
    from poc_pharma.shared import go_live
    glr.kv["settings:go_live_online:1"] = "0"
    assert await go_live.online_for_session("pub:x.y") is False
    assert await go_live.online_for_session("dash:7:1") is True
    await go_live.refresh()
    assert go_live.is_online() is False
    src = (ROOT / "poc_pharma/agents/concierge/agent.py").read_text(encoding="utf-8")
    assert "await go_live.online_for_session(session_id)" in src


# ── ⑨ 红线名单 ─────────────────────────────────────────────────────────────

async def test_redline_add_and_review_vendor_managed_on_multi_tenant(multi):
    """托管下加词 / 复核：判定在价格红线里没法按企业分 → 收归服务商，如实说明（价格红线文件零改动）。"""
    from poc_pharma import dashboard_api as d
    with pytest.raises(HTTPException) as ei:
        await d.redline_add(d.RedlineAddBody(term="精神类"), user=BOSS7)
    assert ei.value.status_code == 403 and "服务商" in str(ei.value.detail)
    with pytest.raises(HTTPException) as e2:
        await d.redline_mark_reviewed(d.RedlineReviewBody(term="精神类"), user=MGR7)
    assert e2.value.status_code == 403


async def test_redline_list_flags_vendor_managed_on_multi_tenant(monkeypatch, multi):
    """托管下名单照样能看，回执标 vendor_managed（界面据此收起增删）。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import redline_levels, rx_categories

    async def _lt():
        return {"defaults": ["受管制品类"], "extra": []}

    async def _lv(terms):
        return {}

    monkeypatch.setattr(rx_categories, "list_terms", _lt)
    monkeypatch.setattr(redline_levels, "levels_for", _lv)
    r = await d.redline_list(user=BOSS7)
    assert r["vendor_managed"] is True and "服务商" in r["managed_note"]


async def test_redline_remove_requires_reauth(monkeypatch, single):
    """删红线词 = 削弱保护 → 要再验身。"""
    from poc_pharma import dashboard_api as d
    _no_stepup_db(monkeypatch)
    with pytest.raises(HTTPException) as ei:
        await d.redline_remove(term="精神类", user={"role": "boss", "user_id": 1})
    assert ei.value.status_code == 428


# ── ⑩ 台账链接 ─────────────────────────────────────────────────────────────

async def test_ledger_links_blank_for_hosted_dash_session(monkeypatch, multi):
    """托管企业的网页会话拿不到台账链接（链接带中央的 app_token）；中央自家/飞书会话照常。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.feishu import ledger_links
    from poc_pharma.feishu import workspace as ws
    from poc_pharma.shared.kb_tool import current_chat_id
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "bascnCENTRAL")
    tok = current_chat_id.set("dash:7:73")
    try:
        assert ws.ledger_base_url() == ""
        assert "bascnCENTRAL" not in ledger_links.ledger_link("报价表")
        assert "暂不可用" in ledger_links.ledger_footer("报价表")
    finally:
        current_chat_id.reset(tok)
    tok = current_chat_id.set("dash:1:5")
    try:
        assert "bascnCENTRAL" in ws.ledger_base_url()
    finally:
        current_chat_id.reset(tok)
    assert "bascnCENTRAL" in ws.ledger_base_url()          # 飞书/定时任务（非网页会话）
    assert await d.dashboard_ledgers(user=BOSS7) == {"ledgers": [], "specials": [], "base": ""}


def test_ledger_links_single_tenant_unchanged(monkeypatch, single):
    from poc_pharma.feishu import workspace as ws
    from poc_pharma.shared.kb_tool import current_chat_id
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "bascnX")
    tok = current_chat_id.set("dash:7:73")
    try:
        assert ws.ledger_base_url().endswith("/base/bascnX")
    finally:
        current_chat_id.reset(tok)


# ── ⑪⑭ 诊断包 / 系统状态 ──────────────────────────────────────────────────

async def test_diag_bundle_denied_on_multi_tenant(multi):
    from poc_pharma import dashboard_api as d
    for call in (lambda: d.diag_bundle_download(user=BOSS7),
                 lambda: d.diag_bundle_upload(d.DiagUploadBody(consent=True), user=BOSS7)):
        with pytest.raises(HTTPException) as ei:
            await call()
        assert ei.value.status_code == 403


async def test_system_status_hosted_shows_own_not_central_feishu(monkeypatch, multi):
    """托管企业的系统状态：不探中央飞书、不给中央客服地址；上线状态按本企业。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import feishu_provision, go_live

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        class _C:
            async def fetchval(self, sql):
                return 1
        yield _C()

    async def _boom():
        raise AssertionError("不该探中央飞书")

    async def _on(eid):
        return eid == 7

    monkeypatch.setattr(d.db_client, "get_connection", _gc)
    monkeypatch.setattr(feishu_provision, "unified_status", _boom)
    monkeypatch.setattr(go_live, "online_for", _on)
    monkeypatch.setenv("PUBLIC_KEFU_URL", "https://kefu.central.example")
    r = await d.system_status(user=BOSS7)
    assert r["feishu_configured"] is False and r["feishu_live"] is False
    assert r["kefu_url"] == "" and r["wecom_on"] is False and r["online"] is True


# ── ⑫ 客服预算 ─────────────────────────────────────────────────────────────

async def test_kefu_budget_vendor_managed_on_multi_tenant(multi):
    """托管下客服每日预算由服务商统一管理：查看只回说明（不回中央用量），修改 403。"""
    from poc_pharma import kefu_budget_api as k
    got = await k.get_kefu_budget(user=BOSS7)
    assert got["managed"] is True and "服务商" in got["note"] and "usage" not in got
    with pytest.raises(HTTPException) as ei:
        await k.set_kefu_budget(k.KefuBudgetBody(points_cap=1), user=BOSS7)
    assert ei.value.status_code == 403


async def test_kefu_quota_notice_goes_to_home_enterprise(monkeypatch, multi):
    """中央公网客服名额到顶的通知 → 只告诉中央自家企业（不再无处可投/抄错人）。"""
    from poc_pharma.shared import kefu_budget
    got: list = []

    async def _ns(text, from_agent="team", eid=None, **kw):
        got.append(eid)
        return True

    monkeypatch.setattr(so, "notify_secretary", _ns)
    kefu_budget.reset_memory()

    async def _no_redis():
        raise RuntimeError("down")

    monkeypatch.setattr(kefu_budget, "_get_redis", _no_redis)
    await kefu_budget._notify_once("0", {}, {"calls": 3, "points": 9})
    assert got == [1]


# ── ⑬ 通知路由 / 日期 ──────────────────────────────────────────────────────

def test_kefu_quota_notice_routes_to_golive_page():
    """客服名额到顶的通知不因「积分」二字跳「我的订阅」——去上线页（网页客服状态在那）。"""
    from poc_pharma.shared import notify_format as nf
    p = nf.present("对外客服今天的咨询名额已用完（今日 30 次·约 900 积分），新来的客户只会收到「请留言」。", "concierge")
    assert p["target"] == "golive" and p["kind"] == "system"
    ts = (ROOT / "frontend/src/notifyFormat.ts").read_text(encoding="utf-8")
    assert '/对外客服[^\\n]{0,30}(?:名额|预算)/.test(text)) return ["system", "golive"]' in ts
    assert ts.index('"golive"]') < ts.index('return ["system", "billing"]')
    app = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    assert 'golive: "系统上线"' in app


def test_account_watch_dates_use_local_timezone(monkeypatch):
    """闲置账号提醒里的日期：库里 UTC 时间先转应用时区再取日期（不差一天）。"""
    from poc_pharma.shared import account_watch
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Kuala_Lumpur")
    utc_late = datetime(2026, 1, 1, 20, 0, tzinfo=UTC)   # 吉隆坡已是 1 月 2 日凌晨 4 点
    line = account_watch._line({"name": "张三", "account": "13900009000", "last_login_at": utc_late})
    assert "最后登录 2026-01-02" in line
    line2 = account_watch._line({"name": "李四", "account": "a@b.com", "created_at": utc_late})
    assert "2026-01-02 开的账号" in line2
