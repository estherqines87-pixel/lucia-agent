"""全系统时间戳 组行为锁——「有时间但没拿来做事」四件。

B1 待审批单超时提醒（每小时·按企业汇总·写 reminded_at 只催一次·48h 后再催）
B2 长期目标停滞（7 天没进展提醒老板一次·写 stall_notified_at）
B3 项目流程停滞（14 天没动提醒一次·flow_status 加 idle_days/idle_text·看板摘要「N 天没更新」）
B4 通知中心 stale 标记 + 90 天 TTL 剪尾（后端半场）
横切锁：新列 DDL 双落 / fail-soft 绝不抛 / 老板文案无命令行 / 「现在」只走 shared/clock /
调度注册 ts_b_* 三条。DB/Redis 全桩，零网络。
"""
# ruff: noqa: N802  — 测试名用中文（与 test_audit_batch_*/test_fullpage_* 同口径）
from __future__ import annotations

import contextlib
import json
import pathlib
import re
from datetime import timedelta
from typing import Any

import pytest

from poc_pharma.agents.orchestrator import scheduled_jobs
from poc_pharma.feishu import project_board
from poc_pharma.shared import approval_gate, goals
from poc_pharma.shared import flow_engine as fe
from poc_pharma.shared import secretary_outbox as so
from poc_pharma.shared import stall_watch as sw
from poc_pharma.shared.clock import now_local

ROOT = pathlib.Path(__file__).resolve().parents[3]


# ── 桩 ─────────────────────────────────────────────────────────────────────

class _Conn:
    """按 SQL 片段匹配返回预设行；记录全部调用（含参数）；可指定某片段抛错。"""

    def __init__(self, rows: list[tuple[str, list[dict]]] | None = None, fail_on: str = "") -> None:
        self.rows = rows or []
        self.calls: list[tuple[str, tuple]] = []
        self.fail_on = fail_on

    def _hit(self, sql: str) -> None:
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("db down")

    async def execute(self, sql: str, *a: Any) -> str:
        self.calls.append((sql, a))
        self._hit(sql)
        return "UPDATE 1"

    async def fetch(self, sql: str, *a: Any) -> list[dict]:
        self.calls.append((sql, a))
        self._hit(sql)
        for pat, rows in self.rows:
            if pat in sql:
                return rows
        return []

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        self.calls.append((sql, a))
        return None

    async def fetchval(self, sql: str, *a: Any) -> Any:
        self.calls.append((sql, a))
        return None

    def updates(self, frag: str) -> list[tuple[str, tuple]]:
        return [(s, a) for s, a in self.calls if s.startswith("UPDATE") and frag in s]

    def fetches(self, frag: str) -> list[tuple[str, tuple]]:
        return [(s, a) for s, a in self.calls if s.startswith("SELECT") and frag in s]


def _wire(monkeypatch: pytest.MonkeyPatch, conn: _Conn, *, multi: bool = False,
          delivered: bool = True) -> list[tuple[str, str, Any]]:
    @contextlib.asynccontextmanager
    async def gc(*a: Any, **k: Any):  # noqa: ANN202
        yield conn
    monkeypatch.setattr(sw, "get_connection", gc)
    monkeypatch.setattr(approval_gate, "_schema_ready", True)
    monkeypatch.setattr(goals, "_schema_ready", True)
    monkeypatch.setattr(sw, "_multi", lambda: multi)
    sent: list[tuple[str, str, Any]] = []

    async def ns(text: str, from_agent: str = "team", eid: Any = None) -> bool:
        sent.append((text, from_agent, eid))
        return delivered
    monkeypatch.setattr(so, "notify_secretary", ns)
    return sent


def _ago(**kw: Any):  # noqa: ANN202
    return now_local() - timedelta(**kw)


_NO_CLI = re.compile(r"docker|curl|python|pip |\.py\b|token|claude|anthropic|opus|sonnet", re.I)


# ── B1 待审批单超时提醒 ───────────────────────────────────────────────────

async def test_b1_超时单按企业汇总催老板并写水位(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"ticket_id": 12, "agent": "sales", "task_text": "大额订单：给华东总代出 30 万合同",
         "enterprise_id": 1, "age_s": 86400 + 3 * 3600},
        {"ticket_id": 15, "agent": "client", "task_text": "返点申请\n第二行", "enterprise_id": None,
         "age_s": 2 * 86400},
    ]
    conn = _Conn([("FROM approval_requests", rows)])
    sent = _wire(monkeypatch, conn)

    async def _hint(t: int) -> str:   # 「在 X 里直接回」只写客户真接通了的渠道
        return f"或在飞书/企业微信里直接回「批准 {t}」/「驳回 {t}」"
    monkeypatch.setattr(approval_gate, "decide_hint", _hint)
    stat = await sw.remind_pending_approvals()
    assert stat == {"found": 2, "notified": 1, "marked": 2}
    assert len(sent) == 1, "单租户：企业有无归属都并成一桶一条"
    text, who, eid = sent[0]
    assert who == "Nova" and eid is None
    assert "有 2 张审批单挂了超过一天没处理" in text
    assert "#12 Aria·大额订单：给华东总代出 30 万合同（挂了 1 天 3 小时）" in text
    assert "#15 Iris·返点申请 第二行（挂了 2 天）" in text          # 换行压平·不超 30 字
    assert "经营概览 → 待我审批" in text and "批准 12" in text and "驳回 12" in text   # 路径按真实界面
    assert not _NO_CLI.search(text), "老板可见文案绝不出现命令行/模型名"
    ups = conn.updates("reminded_at")
    assert len(ups) == 1 and sorted(ups[0][1][0]) == [12, 15]


async def test_b1_多租户按企业分桶_无归属跳过不写水位(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"ticket_id": 1, "agent": "sales", "task_text": "a", "enterprise_id": 1, "age_s": 90000},
        {"ticket_id": 2, "agent": "sales", "task_text": "b", "enterprise_id": 2, "age_s": 90000},
        {"ticket_id": 3, "agent": "sales", "task_text": "c", "enterprise_id": None, "age_s": 90000},
    ]
    conn = _Conn([("FROM approval_requests", rows)])
    sent = _wire(monkeypatch, conn, multi=True)
    stat = await sw.remind_pending_approvals()
    assert sorted(e for _, _, e in sent) == [1, 2]            # 各发各的
    assert all("有 1 张审批单" in t for t, _, _ in sent)
    assert stat["marked"] == 2 and sorted(conn.updates("reminded_at")[0][1][0]) == [1, 2]   # #3 不标·下轮再看


async def test_b1_通知没送到不写水位_下轮再催(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [{"ticket_id": 7, "agent": "cockpit", "task_text": "x", "enterprise_id": 1, "age_s": 90000}]
    conn = _Conn([("FROM approval_requests", rows)])
    _wire(monkeypatch, conn, delivered=False)
    stat = await sw.remind_pending_approvals()
    assert stat == {"found": 1, "notified": 0, "marked": 0}
    assert conn.updates("reminded_at") == []


async def test_b1_查询条件与阈值env(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn()
    sent = _wire(monkeypatch, conn)
    assert await sw.remind_pending_approvals() == {"found": 0, "notified": 0, "marked": 0}
    assert sent == []                                          # 零单静默
    sql, args = conn.fetches("FROM approval_requests")[0]
    assert "status='PENDING'" in sql and "reminded_at IS NULL" in sql and "interval '1 hour'" in sql
    assert args == (24, 48)                                    # 默认 24h 催·48h 再催
    monkeypatch.setenv("APPROVAL_REMIND_HOURS", "6")
    monkeypatch.setenv("APPROVAL_REMIND_AGAIN_HOURS", "12")
    await sw.remind_pending_approvals()
    assert conn.fetches("FROM approval_requests")[-1][1] == (6, 12)
    monkeypatch.setenv("APPROVAL_REMIND_HOURS", "坏值")
    await sw.remind_pending_approvals()
    assert conn.fetches("FROM approval_requests")[-1][1][0] == 24   # 配坏回默认


async def test_b1_库挂了不抛_主路径零影响(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn(fail_on="FROM approval_requests")
    sent = _wire(monkeypatch, conn)
    assert await sw.remind_pending_approvals() == {"found": 0, "notified": 0, "marked": 0}
    assert sent == []

    async def boom(*a: Any, **k: Any) -> bool:
        raise RuntimeError("redis down")
    conn2 = _Conn([("FROM approval_requests", [
        {"ticket_id": 1, "agent": "sales", "task_text": "a", "enterprise_id": 1, "age_s": 90000}])])
    _wire(monkeypatch, conn2)
    monkeypatch.setattr(so, "notify_secretary", boom)
    stat = await sw.remind_pending_approvals()                 # 通知层炸 → 不抛·不写水位
    assert stat["notified"] == 0 and conn2.updates("reminded_at") == []


def test_b1_人话时长() -> None:
    assert sw._age_cn(86400 + 3 * 3600) == "1 天 3 小时"
    assert sw._age_cn(2 * 86400) == "2 天"
    assert sw._age_cn(5 * 3600) == "5 小时"
    assert sw._age_cn(600) == "1 小时" and sw._age_cn(None) == "1 小时" and sw._age_cn("x") == "1 小时"


# ── B2 长期目标停滞 ───────────────────────────────────────────────────────

async def test_b2_目标停滞提醒一次并写水位(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [{"goal_id": 3, "enterprise_id": 1, "agent": "sales",
             "objective": "跟进华东客户直到成交或明确拒绝", "updated_at": _ago(days=9, hours=2)}]
    conn = _Conn([("FROM agent_goals", rows)])
    sent = _wire(monkeypatch, conn)
    stat = await sw.check_goal_stalls()
    assert stat == {"found": 1, "notified": 1, "marked": 1}
    text, who, eid = sent[0]
    assert "Aria 的长期目标『跟进华东客户直到成交或明确拒绝』已经 9 天没有进展" in text
    assert "卡住" in text and not _NO_CLI.search(text)
    ups = conn.updates("stall_notified_at")
    assert len(ups) == 1 and "agent_goals" in ups[0][0] and ups[0][1][0] == [3]
    sql, args = conn.fetches("FROM agent_goals")[0]
    assert "status='active'" in sql and "stall_notified_at IS NULL" in sql and args == (7, 7)


async def test_b2_多个目标合并一条_阈值env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOALS_STALL_DAYS", "3")
    rows = [
        {"goal_id": 1, "enterprise_id": 1, "agent": "sales", "objective": "A", "updated_at": _ago(days=4)},
        {"goal_id": 2, "enterprise_id": 1, "agent": "client", "objective": "B", "updated_at": _ago(days=5)},
    ]
    conn = _Conn([("FROM agent_goals", rows)])
    sent = _wire(monkeypatch, conn)
    await sw.check_goal_stalls()
    assert len(sent) == 1 and "有 2 个长期目标" in sent[0][0]
    assert "Aria 的长期目标『A』已经 4 天" in sent[0][0] and "Iris 的长期目标『B』已经 5 天" in sent[0][0]
    assert conn.fetches("FROM agent_goals")[0][1] == (3, 7)
    assert sorted(conn.updates("stall_notified_at")[0][1][0]) == [1, 2]


async def test_b2_库挂了不抛(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn(fail_on="FROM agent_goals")
    sent = _wire(monkeypatch, conn)
    assert await sw.check_goal_stalls() == {"found": 0, "notified": 0, "marked": 0} and sent == []


# ── B3 项目流程停滞 ───────────────────────────────────────────────────────

async def test_b3_流程停滞提醒含第几步并写水位(monkeypatch: pytest.MonkeyPatch) -> None:
    tpl = fe.load_template("new_customer")
    assert tpl and len(tpl["steps"]) >= 2
    rows = [{"flow_id": 5, "template_key": "new_customer", "subject": "协和医院", "current_step": 1,
             "enterprise_id": 1, "updated_at": _ago(days=16, hours=1)}]
    conn = _Conn([("FROM flow_instances", rows)])
    sent = _wire(monkeypatch, conn)
    stat = await sw.check_flow_stalls()
    assert stat == {"found": 1, "notified": 1, "marked": 1}
    text = sent[0][0]
    assert f"客户『协和医院』的{tpl['name']}流程停在第 2 步「{tpl['steps'][1]['name']}」已 16 天没动" in text
    assert not _NO_CLI.search(text)
    assert any("stall_notified_at" in s for s, _ in conn.calls if s.startswith("ALTER")), "老库幂等补列"
    ups = conn.updates("stall_notified_at")
    assert len(ups) == 1 and "flow_instances" in ups[0][0] and ups[0][1][0] == [5]
    sql, args = conn.fetches("FROM flow_instances")[0]
    assert "status='running'" in sql and args == (14, 14)


async def test_b3_模板缺失也能提醒_库挂了不抛(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [{"flow_id": 9, "template_key": "gone_tpl", "subject": "甲公司", "current_step": 0,
             "enterprise_id": None, "updated_at": _ago(days=20)}]
    conn = _Conn([("FROM flow_instances", rows)])
    sent = _wire(monkeypatch, conn)
    await sw.check_flow_stalls()
    assert "客户『甲公司』的流程停在第 1 步已 20 天没动" in sent[0][0]
    conn2 = _Conn(fail_on="FROM flow_instances")
    sent2 = _wire(monkeypatch, conn2)
    assert (await sw.check_flow_stalls())["notified"] == 0 and sent2 == []


async def test_b3_flow_status只加字段不改原字段(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"flow_id": 1, "template_key": "new_customer", "subject": "协和医院", "current_step": 0,
         "status": "running", "updated_at": _ago(days=5, minutes=1)},
        {"flow_id": 2, "template_key": "new_customer", "subject": "乙公司", "current_step": 5,
         "status": "done", "updated_at": _ago(days=30)},
        {"flow_id": 3, "template_key": "new_customer", "subject": "丙公司", "current_step": 1,
         "status": "running", "updated_at": now_local()},
    ]
    conn = _Conn([("FROM flow_instances", rows)])

    @contextlib.asynccontextmanager
    async def gc(*a: Any, **k: Any):  # noqa: ANN202
        yield conn
    monkeypatch.setattr(fe, "get_connection", gc)
    out = await fe.flow_status("")
    base = {"flow_id", "flow", "subject", "status", "progress", "current_step", "updated_at"}
    assert all(base <= set(o) for o in out)
    assert out[0]["progress"] == "0/5" and out[0]["current_step"] == "线索与画像"   # 原字段原样
    assert out[0]["idle_days"] == 5 and out[0]["idle_text"] == "已停滞 5 天"
    assert out[1]["idle_days"] == 30 and out[1]["idle_text"] == ""                # 完成的不叫停滞
    assert out[2]["idle_days"] == 0 and out[2]["idle_text"] == ""                 # 今天动过不啰嗦
    assert fe._idle_days("not a date") == 0 and fe._idle_days(None) == 0           # 坏值不炸


async def test_b3_看板摘要加几天没更新(monkeypatch: pytest.MonkeyPatch) -> None:
    def row(rid: str, **f: Any) -> dict:
        return {"record_id": rid, "fields": f}
    ms3 = int((now_local() - timedelta(days=3)).timestamp() * 1000)
    ms0 = int(now_local().timestamp() * 1000)
    rows = [
        row("r1", 项目="A铺货", 状态="进行中", 负责人="Aria", 更新时间=ms3),
        row("r2", 项目="B仓库", 状态="紧急", 负责人="Atlas", 更新时间=ms0),
        row("r3", 项目="C会员", 状态="进行中", 负责人="Iris", 更新时间="上周吧"),
        row("r4", 项目="D旧的", 状态="进行中", 负责人="Iris"),
    ]

    async def _ensure(fc: Any) -> str:
        return "tbl"

    async def _list(fc: Any, tid: str) -> list[dict]:
        return rows
    monkeypatch.setattr(project_board, "_client", lambda: object())
    monkeypatch.setattr(project_board, "_ensure_table", _ensure)
    monkeypatch.setattr(project_board, "_list_records", _list)
    digest = await project_board.board_digest()
    lines = {ln.split("**")[1]: ln for ln in digest.splitlines() if "**" in ln}
    assert lines["A铺货"].endswith("（3 天没更新）")
    assert "没更新" not in lines["B仓库"]          # 今天更新过
    assert "没更新" not in lines["C会员"]          # 旧文本解析不出=不加·不炸
    assert "没更新" not in lines["D旧的"]          # 没这个字段=不加
    assert project_board._days_since("") == 0 and project_board._days_since("2026-13-99") == 0


# ── B4 通知中心 stale + TTL 剪尾 ──────────────────────────────────────────

class _Redis:
    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.kv: dict[str, str] = {}
        self.ltrim_fail = False

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, nx: bool = False, ex: Any = None) -> Any:
        if nx and k in self.kv:
            return None
        self.kv[k] = str(v)
        return True

    async def incr(self, k: str) -> int:
        self.kv[k] = str(int(self.kv.get(k, 0)) + 1)
        return int(self.kv[k])

    async def lpush(self, k: str, v: str) -> None:
        self.lists.setdefault(k, []).insert(0, v)

    async def ltrim(self, k: str, a: int, b: int) -> None:
        if self.ltrim_fail:
            raise RuntimeError("ltrim down")
        self.lists[k] = self.lists.get(k, [])[a:b + 1]

    async def lrange(self, k: str, a: int, b: int) -> list[str]:
        return self.lists.get(k, [])[a:b + 1]

    async def delete(self, k: str) -> int:
        self.lists.pop(k, None)
        self.kv.pop(k, None)
        return 1


def _redis(monkeypatch: pytest.MonkeyPatch, items: list[dict]) -> _Redis:
    fr = _Redis()

    async def gr() -> _Redis:
        return fr
    monkeypatch.setattr(so, "_get_redis", gr)
    monkeypatch.delenv("WECOM_SECRETARY_WEBHOOK", raising=False)
    fr.lists[so._KEY_LOG] = [json.dumps(i, ensure_ascii=False) for i in items]   # 新在前
    return fr


def _it(nid: int, days: float | None, text: str = "") -> dict:
    d: dict = {"id": nid, "from": "Nova", "text": text or f"通知{nid}"}
    if days is not None:
        d["ts"] = so._now_ts() - int(days * 86400)
    return d


async def test_b4_stale标记与TTL剪尾(monkeypatch: pytest.MonkeyPatch) -> None:
    fr = _redis(monkeypatch, [_it(3, 0), _it(2, 10), _it(1, 100)])
    hist = await so.center_history()
    assert [h["id"] for h in hist] == [3, 2], "90 天前那条本次就不回"
    assert hist[0]["stale"] is False and hist[1]["stale"] is True
    assert len(fr.lists[so._KEY_LOG]) == 2                     # 列表里也剪掉了
    assert await so.center_history() == hist                   # 再读幂等


async def test_b4_全部过期删键_没ts不剪不标旧(monkeypatch: pytest.MonkeyPatch) -> None:
    fr = _redis(monkeypatch, [_it(2, 95), _it(1, 100)])
    assert await so.center_history() == []
    assert so._KEY_LOG not in fr.lists                          # 全过期=删键（ltrim 0,-1 会全留）
    # 没 ts 的老记录夹在尾段里 → 剪到它为止（宁少剪）；它自己 stale=False 不隐藏
    fr = _redis(monkeypatch, [_it(4, 0), _it(3, 100), _it(2, None), _it(1, 100)])
    hist = await so.center_history()
    assert [h["id"] for h in hist] == [4, 3, 2] and hist[2]["stale"] is False
    assert len(fr.lists[so._KEY_LOG]) == 3


async def test_b4_阈值env与剪尾失败不影响返回(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFY_CENTER_FOLD_DAYS", "1")
    monkeypatch.setenv("NOTIFY_CENTER_TTL_DAYS", "0")          # 0=不剪
    fr = _redis(monkeypatch, [_it(2, 2), _it(1, 100)])
    hist = await so.center_history()
    assert [h["id"] for h in hist] == [2, 1] and all(h["stale"] for h in hist)
    assert len(fr.lists[so._KEY_LOG]) == 2
    monkeypatch.setenv("NOTIFY_CENTER_TTL_DAYS", "90")
    fr.ltrim_fail = True
    fr.lists[so._KEY_LOG] = [json.dumps(_it(3, 0)), json.dumps(_it(2, 2)), json.dumps(_it(1, 100))]
    hist = await so.center_history()
    assert [h["id"] for h in hist] == [3, 2]                   # 剪尾炸了照样回（fail-soft）
    assert len(fr.lists[so._KEY_LOG]) == 3


async def test_b4_写入读取同咽喉_新通知stale为假(monkeypatch: pytest.MonkeyPatch) -> None:
    _redis(monkeypatch, [])
    await so.notify_secretary("刚来的", "Nova")
    hist = await so.center_history()
    assert len(hist) == 1 and hist[0]["text"] == "刚来的" and hist[0]["stale"] is False


# ── 横切锁 ─────────────────────────────────────────────────────────────────

def test_新列DDL双落_建表与老库补列都有() -> None:
    s = approval_gate._SCHEMA_SQL
    assert re.search(r"CREATE TABLE[^;]*reminded_at TIMESTAMPTZ", s, re.S)
    assert "ADD COLUMN IF NOT EXISTS reminded_at TIMESTAMPTZ" in s
    g = goals._SCHEMA_SQL
    assert re.search(r"CREATE TABLE[^;]*stall_notified_at TIMESTAMPTZ", g, re.S)
    assert "ADD COLUMN IF NOT EXISTS stall_notified_at TIMESTAMPTZ" in g
    assert "stall_notified_at TIMESTAMPTZ" in fe._DDL
    assert "ADD COLUMN IF NOT EXISTS stall_notified_at TIMESTAMPTZ" in fe._ALTER_STALL


def test_现在只走clock_文案无命令行() -> None:
    src = (ROOT / "poc_pharma/shared/stall_watch.py").read_text(encoding="utf-8")
    assert "datetime.now(" not in src and "datetime.utcnow" not in src
    assert "from poc_pharma.shared.clock import" in src
    assert "notify_secretary" in src
    # 老板可见字面量里不许出现命令行/模型名（去掉注释与 docstring 后扫字符串）
    body = re.sub(r'"""[\s\S]*?"""', "", src)
    strings = re.findall(r'f?"([^"\n]*)"', body)
    assert not any(_NO_CLI.search(x) for x in strings if re.search(r"[一-鿿]", x)), strings


def test_调度注册_ts_b三条_包装器吞错(monkeypatch: pytest.MonkeyPatch) -> None:
    reg: dict[str, dict] = {}

    class _Sched:
        def add_interval(self, task: Any, job_id: str, seconds: int = 0, minutes: int = 0,
                         hours: int = 0, description: str = "") -> None:
            reg[job_id] = {"task": task, "kind": "interval", "hours": hours, "minutes": minutes}

        def add_cron(self, task: Any, job_id: str, cron: str, description: str = "") -> None:
            reg[job_id] = {"task": task, "kind": "cron", "cron": cron}
    scheduled_jobs.register_orchestrator_jobs(_Sched(), None)   # type: ignore[arg-type]
    assert reg["ts_b_approval_remind"]["kind"] == "interval" and reg["ts_b_approval_remind"]["hours"] == 1
    assert reg["ts_b_goal_stall"]["kind"] == "cron" and reg["ts_b_flow_stall"]["kind"] == "cron"
    assert reg["ts_b_goal_stall"]["cron"] != reg["ts_b_flow_stall"]["cron"]


async def test_调度包装器_模块炸了调度器不掉(monkeypatch: pytest.MonkeyPatch) -> None:
    reg: dict[str, Any] = {}

    class _Sched:
        def add_interval(self, task: Any, job_id: str, **k: Any) -> None:
            reg[job_id] = task

        def add_cron(self, task: Any, job_id: str, cron: str, description: str = "") -> None:
            reg[job_id] = task
    scheduled_jobs.register_orchestrator_jobs(_Sched(), None)   # type: ignore[arg-type]
    called: list[str] = []

    async def boom() -> dict:
        called.append("x")
        raise RuntimeError("boom")
    monkeypatch.setattr(sw, "remind_pending_approvals", boom)
    monkeypatch.setattr(sw, "check_goal_stalls", boom)
    monkeypatch.setattr(sw, "check_flow_stalls", boom)
    for jid in ("ts_b_approval_remind", "ts_b_goal_stall", "ts_b_flow_stall"):
        await reg[jid]()                                        # 不抛
    assert len(called) == 3
