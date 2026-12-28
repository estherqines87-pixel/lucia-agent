# ruff: noqa: N802
"""公司规矩都要生效（老板：「规矩类的不能按照前多少条生效啊」）。

原来：每轮只带前 20 条 / 1000 字以内的规矩，超出的标「暂不生效」。现在：
① 定成规矩的都生效——上限放大到 100 条 / 6000 字，每轮全部带给同事（没有别的截断）；
② 到了上限就不让再加（新建 / 把别的记忆升成规矩 / 把规矩改长），当场拒绝并说清现状、上限、怎么办——不再悄悄不生效；
③ 存量兜底：库里已经超出上限的（上限被调小 / 直接改库）仍按「整条算、放不下的和后面的不带」并在界面标出来；它们照旧参与冲突比对；
④ 设置页告诉老板代价（只说积分）；
⑤ 记忆与规矩比对：说同一类事的规矩多于一批（6 条）时，按相关程度排好、分批把每一条都交给判断引擎比过（原来只比前 6 条）；
   每轮问引擎的次数上限不变；
⑥ 记忆把关总闸关（MEMORY_GUARD=0）时一切与原来逐字节相同。
全部替身（不连库、不调模型）。
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

import pytest

from poc_pharma.shared import auto_memory as am
from poc_pharma.shared import memory_guard as mg
from poc_pharma.tests.unit.test_d1_memory_guard import _items, _mem
from poc_pharma.tests.unit.test_d1_memory_guard import (
    g as g,  # noqa: F401, PLC0414 - 复用 D1 专测的夹具
)
from poc_pharma.tests.unit.test_i18n_coverage_1013 import _keys

ROOT = pathlib.Path(__file__).resolve().parents[3]
_REAL_RULE_ROWS = am.rule_rows                 # 夹具会把它换成替身；测「全部生效」要用真的（全部规矩 → 生效的那一段）
BOSS = {"role": "boss", "user_id": 1}


def _rules(n: int, *, size: int = 0, start: int = 1) -> list[dict[str, Any]]:
    """n 条规矩；size > 0 时每条正好 size 个字。"""
    out = []
    for i in range(start, start + n):
        c = f"规矩第{i}条：报价之前必须先查现价"
        if size:
            c = (f"{i:03d}" + "规" * size)[:size]
        out.append({"id": i, "kind": "rule", "content": c})
    return out


class _CM:
    def __init__(self, conn: Any) -> None:
        self.conn = conn

    async def __aenter__(self) -> Any:
        return self.conn

    async def __aexit__(self, *a: Any) -> bool:
        return False


class _Conn:
    """只记下写了什么：INSERT / UPDATE 各一张单子；dup＝同内容的已有条目（没有 = None）。"""

    def __init__(self, dup: Any = None) -> None:
        self.dup, self.writes = dup, []

    async def execute(self, q: str, *a: Any) -> str:
        self.writes.append(("execute", " ".join(q.split())[:40], a))
        return "UPDATE 1"

    async def fetchrow(self, q: str, *a: Any) -> Any:
        if "INSERT INTO auto_memories" in q:
            self.writes.append(("insert", a[1], a))
            return {"id": 900}
        return self.dup


@pytest.fixture
def db(g: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    import poc_pharma.db.db_client as dbc
    conn = _Conn()
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM(conn))
    monkeypatch.setattr(am, "_DDL_DONE", True)
    g["conn"] = conn
    return g


def _wrote_rule(conn: _Conn) -> bool:
    return any(w[0] == "insert" or "SET kind='rule'" in str(w[1]) or "SET content" in str(w[1]) for w in conn.writes)


# ═════════════════════ ① 定成规矩的都生效 ═════════════════════
def test_上限是100条6000字_读口比上限多留一截() -> None:
    assert (am._INJECT_N_RULES, am._INJECT_CAP_RULES) == (100, 6000)
    assert am._RULES_READ_MAX >= 2 * am._INJECT_N_RULES            # 存量超限时设置页也列得全
    assert am._CLIP <= am._INJECT_CAP_RULES                         # 单条再长也放得进


async def test_30条规矩_全部在生效列表里_全部进注入块_没有被截(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    rows = _rules(30)
    g["rule_rows"] = rows
    monkeypatch.setattr(am, "rule_rows", _REAL_RULE_ROWS)
    assert am.rules_in_effect(rows) == rows                         # 30 条全部生效（原来只有前 20 条）
    assert [r["id"] for r in await am.rule_rows(None)] == list(range(1, 31))
    monkeypatch.setattr(am, "_enabled", lambda: False)              # 「自动记忆」关着也照带（F4 定的）
    am.reset()
    await am.prime("sales", "dash:1:7:c1")
    text = am.context_block()[0]["text"]
    assert text == am._HEAD_RULES + "；".join(r["content"] for r in rows)        # 逐字：块首 + 30 条，一条不少、没有截断
    for r in rows:
        assert r["content"] in text
    am.reset()


async def test_30条规矩_和企业记忆一起带_规矩单独成块排最前(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    rows = _rules(30)
    g["rule_rows"] = rows
    monkeypatch.setattr(am, "rule_rows", _REAL_RULE_ROWS)
    monkeypatch.setattr(am, "_enabled", lambda: True)

    async def _allowed(chat_id: Any = None) -> bool:
        return False

    async def _list(eid: Any, limit: int = 100, **kw: Any) -> list[dict[str, Any]]:
        return [{**_mem(3, rows[2]["content"], "company"), "kind": "rule"}, _mem(600, "公司统一口径叫 Lucia", "company")]
    monkeypatch.setattr(am, "personal_allowed", _allowed)
    monkeypatch.setattr(am, "list_memories", _list)
    am.reset()
    await am.prime("sales", "dash:1:7:c1")
    rules_line, mem_line = am.context_block()[0]["text"].split("\n")
    assert rules_line == am._HEAD_RULES + "；".join(r["content"] for r in rows)   # 规矩块在最前、30 条都在
    assert mem_line == f"{am._HEAD_COMPANY}公司统一口径叫 Lucia（2026-11-19）"    # 已成块的规矩不在「企业记忆」里重复
    am.reset()


def test_满载100条6000字_全部生效_块里一个字不少() -> None:
    rows = _rules(100, size=59)                                     # 100 × 59 + 99 个分隔 = 5999 字
    use = am.rules_usage(rows)
    assert use == {"count": 100, "chars": 5999, "max_count": 100, "max_chars": 6000}
    assert am.rules_in_effect(rows) == rows
    block = am._rules_block(rows)
    assert len(block) - len(am._HEAD_RULES) == 5999 and block.endswith(rows[-1]["content"])


async def test_设置页列表_30条规矩没有一条标暂不生效(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma import dashboard_api
    rows = _rules(30)
    g["rule_rows"] = rows

    async def _list(eid: Any = None, limit: int = 100, **kw: Any) -> list[dict[str, Any]]:
        return [_mem(600, "周五开周会", "company")]

    async def _eid(user: dict[str, Any]) -> Any:
        return None

    async def _keys_for(user: dict[str, Any]) -> list[str]:
        return ["u:1"]
    monkeypatch.setattr(am, "list_memories", _list)
    monkeypatch.setattr(am, "owner_keys_for_user", _keys_for)
    monkeypatch.setattr(dashboard_api, "_auto_mem_eid", _eid)
    items = (await dashboard_api.dashboard_auto_memory(user=BOSS))["items"]
    by = {int(i["id"]): i for i in items}
    assert set(range(1, 31)) <= set(by) and not [i for i in by.values() if i.get("over_cap")]


async def test_比对用的规矩清单_30条都在(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    rows = _rules(30)
    g["rule_rows"] = rows
    monkeypatch.setattr(am, "rule_rows", _REAL_RULE_ROWS)

    async def _list(eid: Any = None, limit: int = 100, **kw: Any) -> list[dict[str, Any]]:
        return []
    monkeypatch.setattr(am, "list_memories", _list)
    mg.reset_caches()
    texts = {r["text"] for r in await mg.company_rules(None) if r["src"] == "memory"}
    assert {r["content"] for r in rows} <= texts


# ═════════════════════ ② 到了上限就不让再加 ═════════════════════
def test_到条数上限_再加被拒_提示里有现状与上限() -> None:
    rows = _rules(100, size=20)
    msg = am.rule_add_error(rows, "合同发出前必须先给法务看")
    for must in ("加不进去", "现在有 100 条", "共 2099 字", "上限是 100 条、6000 字", "合并成一条", "删掉不用的"):
        assert must in msg, must
    assert am.rule_add_error(rows[:99], "合同发出前必须先给法务看") == ""         # 第 100 条还加得进


def test_到字数上限_再加被拒_刚好放得下的放行() -> None:
    rows = _rules(20, size=299)                                     # 20 × 299 + 19 = 5999 字
    assert am.rules_usage(rows)["chars"] == 5999
    msg = am.rule_add_error(rows, "报价之前必须先查现价")
    assert "现在有 20 条" in msg and "共 5999 字" in msg and "上限是 100 条、6000 字" in msg
    rows = _rules(20, size=280)                                     # 5619 字；再加 1 + 380 个字 = 6000 → 正好放得下
    assert am.rule_add_error(rows, "规" * 380) == "" and am.rule_add_error(rows, "规" * 381) != ""
    assert am.rule_add_error([], "规" * 300) == ""


async def test_新建规矩_到上限直接拒绝_什么都不写(db: Any) -> None:
    db["rule_rows"] = _rules(100, size=20)
    with pytest.raises(ValueError, match="现在有 100 条.*上限是 100 条、6000 字"):
        await am.add_company_rule("合同发出前必须先给法务看", None)
    assert db["conn"].writes == []                                  # 没有产生任何「暂不生效」的规矩
    db["rule_rows"] = _rules(99, size=20)
    assert await am.add_company_rule("合同发出前必须先给法务看", None) == 900
    assert any(w[0] == "insert" and w[1] == "合同发出前必须先给法务看" for w in db["conn"].writes)


async def test_把已有的公司级记忆升成规矩_同样算新加_已经是规矩的同一句不算(db: Any) -> None:
    db["rule_rows"] = _rules(100, size=20)
    db["conn"].dup = {"id": 777}                                    # 同内容已有、但还不是规矩：升成规矩 = 多一条
    with pytest.raises(ValueError, match="加不进去"):
        await am.add_company_rule("合同发出前必须先给法务看", None)
    assert not _wrote_rule(db["conn"])
    db["conn"].dup = {"id": 5}                                      # 同内容已经是规矩（编号 5 在清单里）：不算新加，照常刷新
    assert await am.add_company_rule("合同发出前必须先给法务看", None) == 5
    assert _wrote_rule(db["conn"])


async def test_核对不了上限_规矩读不到_不写(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _none(eid: Any) -> Any:
        return None
    monkeypatch.setattr(am, "_rules_fresh", _none)
    with pytest.raises(ValueError, match="暂时读不到"):
        await am.add_company_rule("合同发出前必须先给法务看", None)
    assert db["conn"].writes == []
    assert await am.rule_room_error(None, "合同发出前必须先给法务看") == am.RULE_CAP_UNREADABLE_MSG


async def test_读不到的判法_读口失败计数变了就算读不到(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    async def _flaky(eid: Any = None, *, fresh: bool = False) -> list[dict[str, Any]]:
        am._read_failed()                                           # 真的读口读不到时：回上一次的 / 空，并记一次读失败
        return []
    monkeypatch.setattr(am, "rule_rows_all", _flaky)
    assert await am._rules_fresh(None) is None
    g["rule_rows"] = _rules(3)
    monkeypatch.setattr(am, "rule_rows_all", _all_stub(g))
    assert await am._rules_fresh(None) == _rules(3)


def _all_stub(st: Any) -> Any:
    async def _all(eid: Any = None, *, fresh: bool = False) -> list[dict[str, Any]]:
        return list(st["rule_rows"])
    return _all


async def test_老板点定成公司规矩_到上限_拒绝并说人话_这条还在待处理_没有调用新建(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    added: list[str] = []

    async def _add(content: str, eid: Any = None, *, source: str = "boss") -> int:
        added.append(content)
        return 501
    monkeypatch.setattr(am, "add_company_rule", _add)
    await mg.divert_practices("sales", "以后客户问交期都说下周能到", _items("客户问交期都说下周能到"))
    (pid,) = g["be"].bp
    g["rule_rows"] = _rules(100, size=20)
    with pytest.raises(mg.GuardError) as ei:
        await mg.decide_practice(None, pid, "adopt", by_uid=1, text="客户问交期必须先查排产再答")
    for must in ("现在有 100 条", "共 2099 字", "上限是 100 条、6000 字", "合并成一条"):
        assert must in str(ei.value), must
    assert g["be"].bp[pid]["status"] == "pending" and added == []
    g["rule_rows"] = _rules(40, size=20)                            # 老板整理之后：加得进去，而且没有「暂不生效」
    out = await mg.decide_practice(None, pid, "adopt", by_uid=1, text="客户问交期必须先查排产再答")
    assert out == {"ok": True, "status": "adopted", "memory_id": 501} and added == ["客户问交期必须先查排产再答"]


async def test_把规矩改长到超出字数上限_不保存_改短永远放行_别的记忆不受影响(db: Any) -> None:
    db["rule_rows"] = _rules(19, size=299) + [{"id": 20, "kind": "rule", "content": "规" * 300}]   # 19×299 + 300 + 19 = 6000 字，正好满
    assert am.rules_usage(db["rule_rows"])["chars"] == 6000
    assert await am.update_memory(3, "规" * 300, None, allow_rules=True) is False      # 多 1 个字就超了
    assert db["conn"].writes == []
    assert await am.update_memory(3, "规" * 299, None, allow_rules=True) is True       # 不变长：放行
    assert await am.update_memory(3, "合同必须先给法务看", None, allow_rules=True) is True   # 改短：放行
    n = len(db["conn"].writes)
    assert await am.update_memory(600, "叫我老王", None, allow_rules=True) is True      # 编号 600 不是规矩：不看规矩上限
    assert len(db["conn"].writes) == n + 1
    assert am.rule_edit_error(_rules(20, size=299), 3, "规" * 300) == ""               # 5999 - 299 + 300 = 6000：正好不超
    db["rule_rows"] = _rules(20, size=299) + [{"id": 21, "kind": "rule", "content": "规"}]   # 6001 字：存量已超
    assert am.rule_edit_error(db["rule_rows"], 3, "规" * 300).startswith("这样改之后公司规矩共 6002 字，超过上限 6000 字")
    assert am.rule_edit_error(db["rule_rows"], 3, "规" * 100) == ""                    # 已经超了也能改短
    assert am.rule_edit_error(db["rule_rows"], 999, "规" * 300) == ""                  # 不是规矩


async def test_设置页编辑规矩_超出上限_回人话原因_没有去改(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma import dashboard_api
    from poc_pharma.dashboard_api import AutoMemoryUpdateBody
    g["rule_rows"] = _rules(20, size=299) + [{"id": 21, "kind": "rule", "content": "规"}]
    called: list[int] = []

    async def _upd(mid: int, content: str, eid: Any = None, **kw: Any) -> bool:
        called.append(mid)
        return True

    async def _eid(user: dict[str, Any]) -> Any:
        return None

    async def _keys_for(user: dict[str, Any]) -> list[str]:
        return ["u:1"]
    monkeypatch.setattr(am, "update_memory", _upd)
    monkeypatch.setattr(am, "owner_keys_for_user", _keys_for)
    monkeypatch.setattr(dashboard_api, "_auto_mem_eid", _eid)
    out = await dashboard_api.dashboard_auto_memory_update(AutoMemoryUpdateBody(id=3, content="规" * 300), user=BOSS)
    assert out["ok"] is False and "超过上限 6000 字" in out["reason"] and "没有保存" in out["reason"] and called == []
    out = await dashboard_api.dashboard_auto_memory_update(AutoMemoryUpdateBody(id=3, content="合同必须先给法务看"), user=BOSS)
    assert out == {"ok": True} and called == [3]


# ═════════════════════ ③ 存量兜底：库里已经超出上限的 ═════════════════════
async def test_存量超限_仍按整条算_放不下的和后面的不带_设置页标出来_再加被拒(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma import dashboard_api
    monkeypatch.setattr(am, "_INJECT_N_RULES", 5)                   # 把上限调小来造「存量超限」
    monkeypatch.setattr(am, "_INJECT_CAP_RULES", 100)
    rows = _rules(8, size=30)                                       # 每条 30 字：3 条 = 92 字，第 4 条放不下
    live = am.rules_in_effect(rows)
    assert [r["id"] for r in live] == [1, 2, 3]
    block = am._rules_block(live)
    assert block == am._HEAD_RULES + "；".join(r["content"] for r in live)         # 整条算：没有半句
    g["rule_rows"] = rows

    async def _list(eid: Any = None, limit: int = 100, **kw: Any) -> list[dict[str, Any]]:
        return []

    async def _eid(user: dict[str, Any]) -> Any:
        return None

    async def _keys_for(user: dict[str, Any]) -> list[str]:
        return ["u:1"]
    monkeypatch.setattr(am, "list_memories", _list)
    monkeypatch.setattr(am, "owner_keys_for_user", _keys_for)
    monkeypatch.setattr(dashboard_api, "_auto_mem_eid", _eid)
    items = (await dashboard_api.dashboard_auto_memory(user=BOSS))["items"]
    assert sorted(int(i["id"]) for i in items if i.get("over_cap")) == [4, 5, 6, 7, 8]
    msg = await am.rule_room_error(None, "报价之前必须先查现价")
    assert "现在有 8 条" in msg and "共 247 字" in msg and "上限是 5 条、100 字" in msg   # 现状已经比上限多：照实说
    front = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    assert "m.over_cap" in front and "超出容量 · 暂不生效" in front


async def test_存量超限_暂不生效的规矩照旧参与冲突比对(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(am, "_INJECT_N_RULES", 2)
    rows = _rules(2) + [{"id": 3, "kind": "rule", "content": "合同发出前必须先给法务看"}]
    g["rule_rows"] = rows
    monkeypatch.setattr(am, "rule_rows", _REAL_RULE_ROWS)
    assert [r["id"] for r in await am.rule_rows(None)] == [1, 2]    # 第 3 条不带给同事

    async def _list(eid: Any = None, limit: int = 100, **kw: Any) -> list[dict[str, Any]]:
        return [{**_mem(3, "合同发出前必须先给法务看", "company"), "kind": "rule"}]
    monkeypatch.setattr(am, "list_memories", _list)
    mg.reset_caches()
    keep = await mg.filter_conflicts(None, [_mem(50, "发合同前不给法务看")], kind="memory", owner="u:7")
    assert keep == [] and len(g["be"].cf) == 1                      # 但和它冲突的个人记忆照旧被拦下（保持现状）


# ═════════════════════ ④ 告诉老板代价 + 文案 ═════════════════════
COST = "公司规矩会带给每位 AI 同事的每一次回答：条数越多，每次回答越慢、消耗的积分也越多。建议把意思相近的合并成一条。"


def test_设置页有代价说明_只说积分_三语_写死20条的文案没了() -> None:
    app = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    review = (ROOT / "frontend/src/MemoryReview.tsx").read_text(encoding="utf-8")
    assert f't("{COST}")' in app and f't("{COST}")' in review
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    assert COST in en and COST in ms
    low = COST.lower()
    for bad in ("token", "claude", "anthropic", "openai", "gpt", "模型", "美元", "$"):
        assert bad not in low
    for f in ("LiquidApp.tsx", "MemoryReview.tsx", "i18n_en.ts", "i18n_ms.ts"):
        text = (ROOT / "frontend/src" / f).read_text(encoding="utf-8")
        assert "最多带 20 条" not in text and "合计 1000 字" not in text and "前 20 条" not in text, f
    blob = json.dumps([(ROOT / "frontend/src" / f).read_text(encoding="utf-8") for f in ("i18n_en.ts", "i18n_ms.ts")])
    assert "1,000 characters" not in blob and "20 company rules" not in blob


def _pattern(key: str) -> re.Pattern[str]:
    """前端词典的句型匹配（i18n.ts 的 _pats）：{n} / {d} 只认数字，别的占位认任意文字。"""
    parts = re.split(r"(\{\w+\})", key)
    src = "".join(("(\\d[\\d,.]*)" if p in ("{n}", "{d}") else "(.+?)") if re.fullmatch(r"\{\w+\}", p) else re.escape(p)
                  for p in parts)
    return re.compile(f"^{src}$")


def test_到上限的三句话_英马词典里有句型_真的提示匹配得上() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for tpl in (am.RULE_CAP_ADD_MSG, am.RULE_CAP_EDIT_MSG, am.RULE_CAP_UNREADABLE_MSG):
        assert tpl in en and tpl in ms, tpl
        assert len(tpl) <= 200 and "\n" not in tpl
    add = am.rule_add_error(_rules(100, size=20), "合同发出前必须先给法务看")
    edit = am.rule_edit_error(_rules(20, size=299) + [{"id": 21, "kind": "rule", "content": "规"}], 3, "规" * 300)
    assert _pattern(am.RULE_CAP_ADD_MSG).match(add) and _pattern(am.RULE_CAP_EDIT_MSG).match(edit)
    assert len(add) <= 400 and len(edit) <= 400                    # 前端只对 400 字以内的句子认句型
    for msg in (add, edit, am.RULE_CAP_UNREADABLE_MSG):
        assert "{" not in msg


# ═════════════════════ ⑤ 记忆与规矩比对：每一条都比到 ═════════════════════
def _judge_rules(n: int) -> list[dict[str, Any]]:
    """n 条都在说「合同」这类事、规则层比不出结论的规矩（要交判断引擎）。"""
    out = [mg._rule(mg.BASELINE_RULE, "baseline")]
    out += [mg._rule(f"合同第{i}类条款的写法一律参照模板第{i}节", "memory") for i in range(1, n + 1)]
    return [r for r in out if r]


def _watch_judge(monkeypatch: pytest.MonkeyPatch, bad: str = "") -> list[list[str]]:
    """判断引擎替身：记下每次带了哪几条规矩；bad 在这一批里 → 回它的下标（冲突），否则都不冲突。"""
    from poc_pharma.shared import judge_slots
    calls: list[list[str]] = []

    async def _jc(memory: str, rules: list[str]) -> Any:
        calls.append(list(rules))
        return [rules.index(bad)] if bad and bad in rules else []
    monkeypatch.setattr(judge_slots, "memory_rule_conflict", _jc)
    return calls


async def test_20条说同一类事的规矩_分批都比到_每轮问引擎的次数不超过原来的上限(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    rules = _judge_rules(20)
    mg._RULES[None] = (1e18, rules)
    calls = _watch_judge(monkeypatch)
    row = _mem(1, "合同先发出去再说，他负责对接这位客户")
    assert mg.check_by_rule(row["content"], rules)[0] == "unsure"
    assert (mg.JUDGE_MAX_PER_TURN, mg.JUDGE_RULES_MAX) == (4, 6)
    assert await mg.filter_conflicts(None, [row], kind="memory", owner="u:7") == [row]
    assert len(calls) == 4 and all(len(c) <= 6 for c in calls)      # 一轮最多问 4 次、一次最多 6 条
    seen = [t for c in calls for t in c]
    want = {r["text"] for r in rules if r["topics"] & mg.topics(row["content"])}
    assert len(want) == 20 and set(seen) == want and len(seen) == 20    # 20 条每一条都交给引擎比过，没有重复
    assert await mg.filter_conflicts(None, [row], kind="memory", owner="u:7") == [row]
    assert len(calls) == 4                                          # 都比过、都不冲突：不再问


async def test_规矩多到一轮问不完_下一轮接着问_问完之前照常带上(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    rules = _judge_rules(40)                                        # 40 条 = 7 批，一轮只能问 4 批
    mg._RULES[None] = (1e18, rules)
    calls = _watch_judge(monkeypatch)
    row = _mem(1, "合同先发出去再说，他负责对接这位客户")
    assert await mg.filter_conflicts(None, [row], kind="memory", owner="u:7") == [row]
    assert len(calls) == 4 and len({t for c in calls for t in c}) == 24
    assert await mg.filter_conflicts(None, [row], kind="memory", owner="u:7") == [row]
    assert len(calls) == 7                                          # 第二轮只问剩下的 3 批
    seen = [t for c in calls for t in c]
    assert len(seen) == 40 and len(set(seen)) == 40
    assert await mg.filter_conflicts(None, [row], kind="memory", owner="u:7") == [row] and len(calls) == 7


async def test_冲突的那条规矩排在第6条之后_也比得出来(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """原来只拿前 6 条说同一类事的规矩去问——排在后面的规矩实际上不参与比对。"""
    rules = _judge_rules(30)
    bad = rules[-1]["text"]                                          # 按原来的先后排在最后一条
    mg._RULES[None] = (1e18, rules)
    calls = _watch_judge(monkeypatch, bad=bad)
    row = _mem(1, "合同先发出去再说，他负责对接这位客户")
    keep = [row]
    for _ in range(3):
        keep = await mg.filter_conflicts(None, [row], kind="memory", owner="u:7")
        if not keep:
            break
    assert keep == [] and any(bad in c for c in calls)
    (rec,) = g["be"].cf.values()
    assert rec["rule_text"] == bad and rec["via"] == "judge"


def test_说同一类事的规矩按相关程度排_说得最近的那条排在头一批() -> None:
    rules = _judge_rules(12) + [mg._rule("合同发给客户之前先让负责对接的人过一遍", "memory")]
    text = "合同发给客户之前他负责对接"
    res, _hit, first = mg.check_by_rule(text, rules)
    assert res == "unsure" and len(first) == 6 and first[0]["text"] == "合同发给客户之前先让负责对接的人过一遍"
    _res, _hit, every = mg.check_by_rule(text, rules, all_cands=True)
    assert len(every) == 13 and every[:6] == first
    few = _judge_rules(5)                                           # 不多于一批：先后不动（一次就都问到）
    assert mg.check_by_rule("合同先发出去再说", few, all_cands=True)[2] == few[1:]


async def test_好几条记忆都要问_一轮合计仍不超过4次_各先问一批(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    rules = _judge_rules(20)
    mg._RULES[None] = (1e18, rules)
    from poc_pharma.shared import judge_slots
    asked: list[str] = []

    async def _jc(memory: str, rules_: list[str]) -> Any:
        asked.append(memory)
        return []
    monkeypatch.setattr(judge_slots, "memory_rule_conflict", _jc)
    rows = [_mem(i, f"合同先发出去再说，他负责对接第{i}位客户") for i in range(1, 7)]
    assert await mg.filter_conflicts(None, rows, kind="memory", owner="u:7") == rows
    assert len(asked) == 4 and len(set(asked)) == 4                 # 4 次分给 4 条记忆，各一批（不是一条记忆占满）


async def test_某一批引擎没给出结论_过一阵从这一批接着问_已经比过的不重问(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    rules = _judge_rules(12)                                        # 2 批
    mg._RULES[None] = (1e18, rules)
    from poc_pharma.shared import judge_slots
    calls: list[list[str]] = []
    state = {"fail_second": True}

    async def _jc(memory: str, rules_: list[str]) -> Any:
        calls.append(list(rules_))
        return None if (state["fail_second"] and len(calls) == 2) else []
    monkeypatch.setattr(judge_slots, "memory_rule_conflict", _jc)
    row = _mem(1, "合同先发出去再说，他负责对接这位客户")
    assert await mg.filter_conflicts(None, [row], kind="memory", owner="u:7") == [row]
    assert len(calls) == 2
    assert await mg.filter_conflicts(None, [row], kind="memory", owner="u:7") == [row] and len(calls) == 2   # 一阵子内不反复问
    state["fail_second"] = False
    for k in list(mg._VERDICTS):                                    # 过了「没结论」的等待时间
        mg._VERDICTS[k] = (mg._VERDICTS[k][0], -1e9)
    assert await mg.filter_conflicts(None, [row], kind="memory", owner="u:7") == [row]
    assert len(calls) == 3 and calls[2] == calls[1]                 # 只重问没结论的那一批；不重问


# ═════════════════════ ⑥ 记忆把关总闸关：与原来逐字节相同 ═════════════════════
async def test_总闸关_规矩条目照旧只是企业记忆里的一条_拼法与截法和原来一样_规矩读口一次都不碰(g: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setenv("MEMORY_GUARD", "0")
    monkeypatch.setattr(am, "_enabled", lambda: True)
    rows = [{**_mem(i, f"规矩第{i}条：报价之前必须先查现价", "company"), "kind": "rule"} for i in range(1, 31)]

    async def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("总闸关着不该读规矩")

    async def _allowed(chat_id: Any = None) -> bool:
        return False

    async def _list(eid: Any, limit: int = 100, **kw: Any) -> list[dict[str, Any]]:
        return rows[:limit]
    monkeypatch.setattr(am, "rule_rows", _boom)
    monkeypatch.setattr(am, "rule_rows_all", _boom)
    monkeypatch.setattr(am, "personal_allowed", _allowed)
    monkeypatch.setattr(am, "list_memories", _list)
    am.reset()
    await am.prime("sales", "dash:1:7:c1")
    text = am.context_block()[0]["text"]
    assert (am._INJECT_N, am._INJECT_CAP) == (12, 700)              # 企业记忆那一块的容量没动
    want = am._HEAD_COMPANY + "；".join(f"{r['content']}（2026-11-19）" for r in rows[:am._INJECT_N])[:am._INJECT_CAP]
    assert am._HEAD_RULES not in text and text == want             # 原来的拼法：最近 12 条、700 字处截，没有规矩块
    am.reset()


async def test_总闸关_新建与编辑都不核上限_不读规矩(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORY_GUARD", "0")

    async def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("总闸关着不该读规矩")
    monkeypatch.setattr(am, "rule_rows_all", _boom)
    monkeypatch.setattr(am, "_rules_fresh", _boom)
    assert await am.rule_room_error(None, "合同发出前必须先给法务看") == ""
    assert await am.rule_edit_room_error(3, "规" * 300, None) == ""
    assert await am.add_company_rule("合同发出前必须先给法务看", None) == 900
    assert await am.update_memory(3, "规" * 300, None, allow_rules=True) is True
