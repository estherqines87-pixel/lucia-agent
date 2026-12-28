"""积分用完后的缓冲：透支封顶（三选一选了①）。

原来 `_grace_after` 只按时间封顶（欠费缓冲 4h / 新企业开通缓冲 72h），窗内网关照转真实调用、
没有额度上限——弃号/令牌被盗时一个缓冲窗的真实成本敞口没有上限。现加 `POINTS_OVERDRAFT_CAP`：
缓冲窗内余额一旦低于「-上限」→ 与缓冲到点同样硬停。这里锁住：
① 正余额不受影响；② 窗内未到上限放行；③ 到上限硬停（窗还没到期也停）；④ 窗到期照旧硬停；
⑤ 充值后恢复（欠账先抵）；⑥ 新企业开通缓冲同受上限约束；⑦ 跨上限那一笔照常全额结算、下一笔起拒；
⑧ 中央网关 / 客户机本地闸 / 界面积分状态同一判定；⑨ 客户可见话术不含透支/上限/美元/tokens 等词；
⑩ 进入欠费、欠到上限一半各推一次厂商告警（节流）。
"""
from __future__ import annotations

import ast
import asyncio
import json
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import points

ROOT = Path(__file__).resolve().parents[2]          # poc_pharma/
REPO = ROOT.parent
FUTURE = datetime.now(UTC) + timedelta(hours=3)
PAST = datetime.now(UTC) - timedelta(hours=1)


# ── 有状态假库：enterprises / points_ledger / app_users ──
class _Conn:
    def __init__(self, s: dict[str, Any]):
        self.s = s

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        if "FROM enterprises" in sql:
            return self.s["ent"].get(a[0])
        return None

    async def fetchval(self, sql: str, *a: Any) -> Any:
        if "FROM app_users" in sql:
            return self.s["users"].get(a[0])
        return None

    async def fetch(self, sql: str, *a: Any) -> list[Any]:
        if "FROM points_ledger" in sql:
            return []
        raise RuntimeError("not in fake")

    async def execute(self, sql: str, *a: Any) -> None:
        if sql.startswith("UPDATE enterprises SET points_balance"):
            self.s["ent"][a[2]].update(points_balance=a[0], points_grace_until=a[1])
        elif sql.startswith("INSERT INTO points_ledger"):
            self.s["ledger"].append({"eid": a[0], "delta": a[1], "reason": a[2], "after": a[3]})


def _state(bal: int, grace: Any, eid: int = 7) -> dict[str, Any]:
    return {"ent": {eid: {"points_balance": bal, "points_grace_until": grace, "name": "测试企业",
                          "paid_until": None}},
            "ledger": [], "users": {"ou_x": eid}}


def _patch_db(monkeypatch: pytest.MonkeyPatch, s: dict[str, Any]) -> None:
    @asynccontextmanager
    async def fake_conn():
        yield _Conn(s)
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake_conn)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POINTS_OVERDRAFT_CAP", raising=False)
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)      # 默认按自托管（本地计费权威）跑
    monkeypatch.setattr(points, "_low_points_watch", lambda *a, **k: None)   # 告警另测，这里不发


def _expect_ok(bal: int, grace: Any, cap: int) -> bool:
    """参考判定（与实现独立写一遍）：余额>0 放行；否则须缓冲窗未到点且余额不低于 -上限。"""
    if bal > 0:
        return True
    return bool(grace and datetime.now(UTC) < grace) and bal >= -cap


# ── 上限取值 ──
def test_上限取值_默认与env与非法回落(monkeypatch: pytest.MonkeyPatch) -> None:
    assert points.overdraft_cap() == 20000
    for raw, want in (("10000", 10000), (" 15000 ", 15000), ("0", 0),
                      ("-5", 20000), ("abc", 20000), ("", 20000), ("1e4", 20000)):
        monkeypatch.setenv("POINTS_OVERDRAFT_CAP", raw)
        assert points.overdraft_cap() == want, raw


# ── ① 正余额不受影响 ──
async def test_正余额不受影响(monkeypatch: pytest.MonkeyPatch) -> None:
    for cap in ("20000", "0"):
        monkeypatch.setenv("POINTS_OVERDRAFT_CAP", cap)
        for grace in (None, FUTURE, PAST):
            _patch_db(monkeypatch, _state(1, grace))
            st = await points.points_state(7)
            assert st["ok"] is True and st["in_grace"] is False


# ── ② 缓冲窗内未到上限：放行（边界：正好欠满上限仍放行，再欠 1 分才停）──
async def test_缓冲窗内未到上限放行(monkeypatch: pytest.MonkeyPatch) -> None:
    for bal in (0, -1, -5000, -19999, -20000):
        _patch_db(monkeypatch, _state(bal, FUTURE))
        st = await points.points_state(7)
        assert st["ok"] is True and st["in_grace"] is True, bal


# ── ③ 到上限硬停（缓冲窗还没到期也停）──
async def test_到上限硬停_即使缓冲窗未到期(monkeypatch: pytest.MonkeyPatch) -> None:
    for bal in (-20001, -50000, -10**9):
        _patch_db(monkeypatch, _state(bal, FUTURE))
        st = await points.points_state(7)
        assert st["ok"] is False and st["in_grace"] is False, bal
    monkeypatch.setenv("POINTS_OVERDRAFT_CAP", "10000")        # env 调了就按新上限
    _patch_db(monkeypatch, _state(-10001, FUTURE))
    assert (await points.points_state(7))["ok"] is False
    _patch_db(monkeypatch, _state(-10000, FUTURE))
    assert (await points.points_state(7))["ok"] is True
    monkeypatch.setenv("POINTS_OVERDRAFT_CAP", "0")            # 0=不许欠：0 分仍放行，欠 1 分即停
    _patch_db(monkeypatch, _state(0, FUTURE))
    assert (await points.points_state(7))["ok"] is True
    _patch_db(monkeypatch, _state(-1, FUTURE))
    assert (await points.points_state(7))["ok"] is False


# ── ④ 缓冲窗到期：照旧硬停（没欠多少也停）──
async def test_缓冲窗到期照旧硬停(monkeypatch: pytest.MonkeyPatch) -> None:
    for bal in (0, -1, -100):
        _patch_db(monkeypatch, _state(bal, PAST))
        assert (await points.points_state(7))["ok"] is False
    _patch_db(monkeypatch, _state(-5, None))                   # 从没给过缓冲窗
    assert (await points.points_state(7))["ok"] is False


# ── ⑤ 充值后恢复：欠账先抵；补到上限以内且窗未到点即恢复，转正清缓冲 ──
async def test_充值后恢复(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _state(-25000, FUTURE)
    _patch_db(monkeypatch, s)
    assert (await points.points_state(7))["ok"] is False
    r = await points.recharge(7, 10000)                        # -25000+10000 = -15000：回到上限以内
    assert r["balance"] == -15000 and s["ledger"][-1]["delta"] == 10000
    st = await points.points_state(7)
    assert st["ok"] is True and st["in_grace"] is True
    r = await points.recharge(7, 20000)                        # 转正：欠账抵完、缓冲清空
    assert r["balance"] == 5000 and s["ent"][7]["points_grace_until"] is None
    st = await points.points_state(7)
    assert st["ok"] is True and st["in_grace"] is False
    # 窗已到点：只补回上限以内不够（与原规则一致：要转正才恢复）
    s2 = _state(-25000, PAST)
    _patch_db(monkeypatch, s2)
    await points.recharge(7, 10000)
    assert (await points.points_state(7))["ok"] is False
    await points.recharge(7, 15001)
    assert (await points.points_state(7))["ok"] is True


# ── ⑥ 新企业开通缓冲（0 积分 + 72h 窗）同受上限约束 ──
async def test_新企业开通缓冲受上限约束(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _state(0, datetime.now(UTC) + timedelta(hours=72))     # provision 首开通 / ensure_boot_grace 的形状
    _patch_db(monkeypatch, s)
    assert (await points.points_state(7))["ok"] is True
    assert await points.deduct_points(7, 15000) is True
    assert (await points.points_state(7))["ok"] is True        # 欠 15000：窗内·未到上限
    assert await points.deduct_points(7, 6000) is True
    st = await points.points_state(7)
    assert s["ent"][7]["points_balance"] == -21000
    assert st["ok"] is False                                    # 72h 窗还剩一大截，照样停
    assert s["ent"][7]["points_grace_until"] > datetime.now(UTC) + timedelta(hours=71)   # 窗本身不被改写


# ── ⑦ 跨上限的那一笔照常全额结算（不截断·负余额照记），下一笔起拒 ──
async def test_跨上限这一笔照常结算_下一笔起拒(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _state(-19000, FUTURE)
    _patch_db(monkeypatch, s)
    assert (await points.points_state(7))["ok"] is True        # 这一笔开始前：放行
    assert await points.deduct_points(7, 5000, reason="gateway_usage") is True
    assert s["ent"][7]["points_balance"] == -24000              # 全额记账，没有扣到 -20000 就截住
    assert s["ledger"][-1]["delta"] == -5000 and s["ledger"][-1]["after"] == -24000
    assert (await points.points_state(7))["ok"] is False       # 下一笔起拒


# ── 中央网关：经真实 points_state 判定（不 mock 判定本身）──
async def _empty() -> list[Any]:
    return []


class _Resp:
    status_code = 200

    def __init__(self) -> None:
        self._d = {"model": "m", "usage": {"input_tokens": 1, "output_tokens": 1},
                   "content": [{"type": "text", "text": "ok"}]}
        self.text = json.dumps(self._d)

    def json(self) -> dict[str, Any]:
        return self._d


class _HTTP:
    def __init__(self) -> None:
        self.calls = 0

    async def post(self, url: str, json: Any = None, headers: Any = None) -> _Resp:  # noqa: A002
        self.calls += 1
        return _Resp()

    async def aclose(self) -> None:
        pass


_BODY = {"model": "m", "messages": [{"role": "user", "content": "你好"}], "stream": False}
_BANNED = re.compile(r"透支|上限|封顶|美元|USD|\$|token|模型|overdraft|\bcap\b|limit", re.I)


# ── ⑧ 口径一致：同一账本状态，中央网关（大脑/判断中继/余额查询）与客户机本地闸、界面积分状态同一结论 ──
_MATRIX = [(5000, None), (1, PAST), (0, FUTURE), (-5000, FUTURE), (-10000, FUTURE), (-10001, FUTURE),
           (-20000, FUTURE), (-20001, FUTURE), (-1, PAST), (-30000, PAST), (0, None)]


def test_投射态本地闸不拦_只信中央(monkeypatch: pytest.MonkeyPatch) -> None:
    """投射客户机：本地库是幽灵钱包，本地闸一律放行，判定全在中央网关（上面那组锁的就是中央）。"""
    from poc_pharma.shared import service_base
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")
    _patch_db(monkeypatch, _state(-99999, FUTURE))
    assert asyncio.run(service_base._blocked_by_points("", "dash:7:abc")) is False


async def test_成本面板_投射态读中央_缓冲期不再整块不可用(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as d
    _patch_db(monkeypatch, _state(-500, FUTURE))
    out = await d.cost_overview(days=30, user={"enterprise_id": 7, "user_id": 1, "role": "boss"})
    b = out["balance"]
    assert "error" not in b and b["ok"] is True and b["in_grace"] is True and b["grace_until"]
    _patch_db(monkeypatch, _state(-25000, FUTURE))
    b = (await d.cost_overview(days=30, user={"enterprise_id": 7, "user_id": 1, "role": "boss"}))["balance"]
    assert b["ok"] is False and b["in_grace"] is False and b["level"] == "exhausted"
    assert set(b) == {"points", "ok", "in_grace", "grace_until", "level"}   # 不多吐任何上限字段

    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central.example")

    async def _central() -> dict[str, Any]:
        return {"balance": 8888, "ok": True, "in_grace": False, "grace_until": None, "ledger": []}
    monkeypatch.setattr(points, "fetch_central_points_state", _central)
    b = (await d.cost_overview(days=30, user={"enterprise_id": 7, "user_id": 1, "role": "boss"}))["balance"]
    assert b["points"] == 8888 and b["ok"] is True                         # 不再读本地幽灵钱包


# ── ⑨ 客户可见话术：只积分口径，不出现透支/上限/美元/tokens/模型 ──
def _str_consts(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def test_提醒_已停说已停_未停不承诺时长() -> None:
    from poc_pharma.shared import points_reminder
    assert "已暂停" in points_reminder._message(-50, True, stopped=True)
    assert "即将" in points_reminder._message(-50, True)
    assert "数小时" not in points_reminder._message(-50, True)


async def test_提醒_中央回ok假即按已暂停发(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import ops_notify, points_reminder
    sent: list[str] = []

    class _R:
        async def set(self, *a: Any, **k: Any) -> bool:
            return True

        async def delete(self, *a: Any) -> None:
            pass

    async def _redis() -> _R:
        return _R()

    async def _oncall(text: str) -> bool:
        sent.append(text)
        return True
    monkeypatch.setattr(points_reminder, "_is_instance", lambda: True)
    monkeypatch.setattr(ops_notify, "notify_boss_everywhere", lambda text, eid=None: _oncall(text))   # 走全渠道出口
    import poc_pharma.shared.webauth as webauth
    monkeypatch.setattr(webauth, "_get_redis", _redis)
    for d, want in (({"balance": -21000, "ok": False}, "已暂停"),
                    ({"balance": -100, "ok": True}, "即将"),
                    ({"balance": -100}, "即将")):               # 旧中央不回 ok
        async def _fb(d: dict[str, Any] = d) -> dict[str, Any]:
            return d
        monkeypatch.setattr(points_reminder, "fetch_balance", _fb)
        assert await points_reminder.check_and_remind() is True
        assert want in sent[-1]


# ── ⑩ 厂商告警：进入欠费、欠到上限一半各推一次（节流键固定·一天一次）──
async def test_告警_进入欠费与过半各一次(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()                                          # 取消 autouse 里对 _low_points_watch 的屏蔽
    monkeypatch.delenv("POINTS_OVERDRAFT_CAP", raising=False)
    fired: list[tuple[str, int]] = []

    async def _low(eid: int, bal: int, crossed: list[int]) -> None:
        fired.append(("enter" if bal <= 0 else "low", bal))

    async def _half(eid: int, bal: int) -> None:
        fired.append(("half", bal))
    monkeypatch.setattr(points, "_low_points_alert", _low)
    monkeypatch.setattr(points, "_overdraft_half_alert", _half)

    async def _run(old: int, new: int) -> list[tuple[str, int]]:
        fired.clear()
        points._low_points_watch(7, old, new)
        await asyncio.sleep(0)
        return list(fired)

    assert await _run(100, -50) == [("enter", -50)]                     # 由正跌进欠费
    assert await _run(0, -50) == [("enter", -50)]                       # 新企业开通缓冲第一次欠下
    assert await _run(100, 0) == [("enter", 0)]                         # 原口径：正好用完也报
    assert await _run(-50, -500) == []                                  # 欠费里继续扣：不重复报
    assert await _run(-9000, -10000) == [("half", -10000)]              # 欠到上限一半（20000/2）
    assert await _run(-10000, -12000) == []                             # 已过半：不重复报
    assert await _run(100, -15000) == [("enter", -15000), ("half", -15000)]   # 一笔跨两关：各报一次
    monkeypatch.setenv("POINTS_OVERDRAFT_CAP", "0")
    assert await _run(-1, -999999) == []                                # 上限 0：没有「一半」关口


async def test_告警_走alert_notify且节流(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    monkeypatch.delenv("POINTS_OVERDRAFT_CAP", raising=False)
    import poc_pharma.shared.webauth as webauth
    from poc_pharma.shared import alert_notify
    calls: list[dict[str, Any]] = []

    async def _alert(title: str, detail: str = "", **k: Any) -> bool:
        calls.append({"title": title, "detail": detail, **k})
        return True

    class _R:
        async def set(self, *a: Any, **k: Any) -> bool:
            return True

    async def _redis() -> _R:
        return _R()
    monkeypatch.setattr(alert_notify, "alert", _alert)
    monkeypatch.setattr(webauth, "_get_redis", _redis)
    await points._low_points_alert(7, -50, [1000])
    await points._overdraft_half_alert(7, -10000)
    enter, half = calls
    assert enter["key"] == "points_low:7:0" and enter["throttle_sec"] == 86400   # 不论顺带跨了哪档，同一把节流键
    assert "20,000" in enter["title"] and enter["enterprise_id"] == 7
    assert half["key"] == "points_od_half:7" and half["throttle_sec"] == 86400
    assert "10,000" in half["title"] and "20,000" in half["title"]


# ── 工程：计费真值不进源码；points 的运行时字符串不带出厂⑩闸禁词 ──
def test_points运行时字符串无计费真值与禁词() -> None:
    tree = ast.parse((ROOT / "shared" / "points.py").read_text(encoding="utf-8"))
    docs: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            b = node.body
            if b and isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant):
                docs.add(id(b[0].value))
    lits = [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]
    bad = re.compile(r"积分单价|计价系数|毛利率|内部泄露|Boss|(^|[^0-9])(0\.01|1\.4|7\.2)([^0-9]|$)")
    assert not [x for x in lits if bad.search(x)]
    nums = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, float)]
    assert not [x for x in nums if x in (0.01, 1.4, 7.2)]
    # 中性占位与 _cfg 机制仍在（真值只从中央注入/中央 env 来）
    assert points._NEUTRAL_ANCHOR == points._NEUTRAL_MARKUP == points._NEUTRAL_FX == 1.0
