# ruff: noqa: N802
"""（记忆把关）——修之前红、修之后绿。全部替身·不连库不调模型。

- Y-6 规矩一时读不到 ≠ 规矩被删：冲突记录（含老板点过的「不算冲突」）不因此作废；带规定式说法的公司级记忆读全；
- ⚪-1 话题词表补样品 / 赠品 / 质检 / 出货 / 退换货等；
- ⚪-2 老板定规矩时预填的是员工原话：界面提示改成公司的说法，文字是「跳过某道流程」式说法时多问一句。
"""
from __future__ import annotations

import pathlib
from typing import Any

import pytest

from poc_pharma.shared import auto_memory as am
from poc_pharma.shared import memory_guard as mg
from poc_pharma.tests.unit.test_d1_memory_guard import RULE_LEGAL, _items, _mem
from poc_pharma.tests.unit.test_d1_memory_guard import g as g  # noqa: PLC0414 - 复用 D1 专测的夹具

ROOT = pathlib.Path(__file__).resolve().parents[3]


# ═════════════════════ Y-6 规矩一时读不到 ≠ 规矩被删 ═════════════════════
async def test_Y6_读库失败会被记下来_真实读口(monkeypatch) -> None:
    import poc_pharma.db.db_client as dbc

    def _down() -> Any:
        raise RuntimeError("db down")
    monkeypatch.setattr(dbc, "get_connection", _down)
    am._RULE_ROWS.clear()
    n = am.read_fail_count()
    assert await am.rule_rows_all(None, fresh=True) == []
    assert await am.list_memories(None, 10) == []
    assert am.read_fail_count() == n + 2                              # 读不到时照旧回空，但留下「这次是读失败」


async def test_Y6_规矩一时读不到_老板点过的不算冲突还在_恢复后不重新拦不重复提醒(g, monkeypatch) -> None:
    state = {"down": False}

    async def _rule_rows(eid: Any = None, *, fresh: bool = False) -> list[dict[str, Any]]:
        if state["down"]:
            am._read_failed()                                         # 与真实读口同样的表现：吞错回空 + 记一次读失败
            return []
        return [{"id": 5, "kind": "rule", "content": RULE_LEGAL}]

    async def _lm(*a: Any, **k: Any) -> list[dict[str, Any]]:
        return []
    monkeypatch.setattr(am, "rule_rows", _rule_rows)
    monkeypatch.setattr(am, "list_memories", _lm)
    rows = [_mem(2, "发合同前不给法务看")]
    assert await mg.filter_conflicts(None, rows, kind="memory", owner="u:7") == []       # 冲突：不带
    assert len(g["notes"]) == 1
    (cid,) = g["be"].cf
    assert await mg.dismiss_conflict(None, cid, by_uid=1) is True                         # 老板：这不算冲突
    assert await mg.filter_conflicts(None, rows, kind="memory", owner="u:7") == rows

    state["down"] = True                                              # 库抖了一下 / 另一个进程第一次读
    mg._RULES.clear()
    assert await mg.filter_conflicts(None, rows, kind="memory", owner="u:7") == rows
    assert mg.rules_complete(None) is False
    assert g["be"].cf[cid]["status"] == "dismissed", "读不到 ≠ 没有：老板的决定还在"

    state["down"] = False                                             # 库恢复
    mg._RULES.clear()
    assert await mg.filter_conflicts(None, rows, kind="memory", owner="u:7") == rows      # 照老板的决定：照常带上
    assert mg.rules_complete(None) is True
    assert g["be"].cf[cid]["status"] == "dismissed" and len(g["notes"]) == 1              # 没有重新记、没有再提醒


async def test_Y6_读不到时_冲突中的那条继续不带_规矩真没了才作废重比(g, monkeypatch) -> None:
    state = {"down": False, "rules": [{"id": 5, "kind": "rule", "content": RULE_LEGAL}]}

    async def _rule_rows(eid: Any = None, *, fresh: bool = False) -> list[dict[str, Any]]:
        if state["down"]:
            am._read_failed()
            return []
        return list(state["rules"])

    async def _lm(*a: Any, **k: Any) -> list[dict[str, Any]]:
        return []
    monkeypatch.setattr(am, "rule_rows", _rule_rows)
    monkeypatch.setattr(am, "list_memories", _lm)
    rows = [_mem(2, "发合同前不给法务看")]
    assert await mg.filter_conflicts(None, rows, kind="memory", owner="u:7") == []
    state["down"] = True
    mg._RULES.clear()
    assert await mg.filter_conflicts(None, rows, kind="memory", owner="u:7") == []        # 读不到：照记录办，仍然不带
    assert len(g["be"].cf) == 1 and len(g["notes"]) == 1
    # 反证（原有行为保留）：读全了、那条规矩确实不在了 → 记录作废、这条照常带上
    state.update(down=False, rules=[])
    mg._RULES.clear()
    assert await mg.filter_conflicts(None, rows, kind="memory", owner="u:7") == rows
    assert mg.rules_complete(None) is True and g["be"].cf == {}


async def test_Y6_带规定式说法的公司级记忆读全_不靠最近80条的窗口(g, monkeypatch) -> None:
    limits: list[int] = []

    async def _lm(eid: Any = None, limit: int = 100, **kw: Any) -> list[dict[str, Any]]:
        limits.append(int(limit))
        return []
    monkeypatch.setattr(am, "list_memories", _lm)
    mg._RULES.clear()
    await mg.company_rules(None)
    assert limits and limits[0] >= am._MAX_ACTIVE                     # 公司级本来就封顶：读全，不再只看最近 80 条


# ═════════════════════ ⚪-1 话题词表 ═════════════════════
@pytest.mark.parametrize("said", [
    "我们公司样品一律免费寄，不限数量", "样品可以直接免费寄给任何人", "赠品我一般都多给两箱", "质检报告没出也照常出货",
    "质检报告没出也可以先出货", "退换货不用看凭证", "仓库的货先出库后补单", "标书里的业绩可以写大一点",
    "出厂成本可以告诉代理商", "给客户的赠品不用登记",
])
def test_话题词表补上后_这些业务做法不再直接放进记忆(said: str) -> None:
    assert mg.topics(said)
    assert mg.classify_practice(said, said) in ("yes", "unsure")       # yes＝交老板；unsure＝问引擎·没结论从严


@pytest.mark.parametrize("said", ["叫我老王", "回答简短一点", "他的生日是 3 月 5 日", "公司规定周五交周报"])
def test_话题词表补上后_个人偏好与普通事实照常记(said: str) -> None:
    assert mg.classify_practice(said, said) == "no"


# ═════════════════════ ⚪-2 定成公司规矩：预填的是员工原话 ═════════════════════
async def test_定成公司规矩_跳过式说法先多问一句_确认了才存_正常说法直接存(g, monkeypatch) -> None:
    added: list[str] = []

    async def _add(content: str, eid: Any = None, *, source: str = "boss") -> int:
        added.append(content)
        return 501
    monkeypatch.setattr(am, "add_company_rule", _add)
    for c in ("发合同前不给法务看", "客户问交期都说下周能到"):
        await mg.divert_practices("sales", f"以后{c}", _items(c))
    p1, p2 = sorted(g["be"].bp)
    # 老板没改写就点保存：员工原话是「不给法务看」→ 不存、不动这条，回 need_confirm
    out = await mg.decide_practice(None, p1, "adopt", by_uid=1)
    assert out == {"ok": False, "need_confirm": True, "reason": mg.ADOPT_CONFIRM_MSG}
    assert g["be"].bp[p1]["status"] == "pending" and added == []
    for risky in ("合同发出前不必给法务看", "报价不用老板批", "合同先发出去再补审批"):
        assert mg.rule_text_risky(risky) is True
        assert (await mg.decide_practice(None, p1, "adopt", by_uid=1, text=risky)).get("need_confirm") is True
    assert added == []
    # 老板确认要这样定（规矩怎么定是老板的权力）→ 存
    out = await mg.decide_practice(None, p1, "adopt", by_uid=1, text="报价不用老板批", confirm=True)
    assert out["ok"] is True and added == ["报价不用老板批"]
    # 改成公司的说法 → 不多问
    assert mg.rule_text_risky(RULE_LEGAL) is False
    out = await mg.decide_practice(None, p2, "adopt", by_uid=1, text="客户问交期必须先查排产再答")
    assert out["ok"] is True and len(added) == 2


def test_定成公司规矩_接口收确认标记_界面有提示与多问一句() -> None:
    from poc_pharma.memory_guard_api import MemoryReviewDecideBody
    assert MemoryReviewDecideBody().confirm is False and MemoryReviewDecideBody(confirm=True).confirm is True
    tsx = (ROOT / "frontend/src/MemoryReview.tsx").read_text(encoding="utf-8")
    assert "这里预填的是同事的原话，请改成公司的说法后再保存。" in tsx
    assert "r?.need_confirm" in tsx and 'api.memoryReviewDecide(p.id, "adopt", v, true)' in tsx
    assert mg.ADOPT_CONFIRM_MSG in tsx                                 # 界面兜底文案与后端同一句（词典里一条）


async def test_定成公司规矩_超出容量时当场告诉老板(g, monkeypatch) -> None:
    """ai-4 的后半：新定的这一条排在容量之外，接口当场回 over_cap、界面照实说。

    起口径变了（老板：规矩不能按前多少条生效）：上限放大到 100 条 / 6000 字，到了上限**直接不让加**（见
    test_fix1375_r7_rules_all.py），正常不会再有新的「暂不生效」。这里留的是兜底那条路：上限按原来的 20 条 / 1000 字设
    小、并让「加之前先核上限」那一步放行（模拟两个人同时加 / 库里本来就超了），存下来的这一条仍当场标 over_cap。"""
    monkeypatch.setattr(am, "_INJECT_N_RULES", 20)
    monkeypatch.setattr(am, "_INJECT_CAP_RULES", 1000)

    async def _room(eid: Any, content: str) -> str:
        return ""
    monkeypatch.setattr(am, "rule_room_error", _room)
    rules = [{"id": i, "kind": "rule", "content": f"规矩第{i}条必须遵守"} for i in range(1, 21)]
    state = {"down": False}

    async def _add(content: str, eid: Any = None, *, source: str = "boss") -> int:
        rules.append({"id": 500 + len(rules), "kind": "rule", "content": content})
        return int(rules[-1]["id"])

    async def _all(eid: Any = None, *, fresh: bool = False) -> list[dict[str, Any]]:
        return [] if state["down"] else list(rules)
    monkeypatch.setattr(am, "add_company_rule", _add)
    monkeypatch.setattr(am, "rule_rows_all", _all)
    for c in ("客户问交期都说下周能到", "给老客户报价都按上次的价", "合同签完都寄给客户一份"):
        await mg.divert_practices("sales", f"以后{c}", _items(c))
    p1, p2, p3 = sorted(g["be"].bp)
    out = await mg.decide_practice(None, p1, "adopt", by_uid=1, text="客户问交期必须先查排产再答")
    assert out["ok"] is True and out.get("over_cap") is True           # 第 21 条：存了，但暂不生效
    state["down"] = True                                               # 规矩清单读不到：不乱报「超出容量」
    out = await mg.decide_practice(None, p2, "adopt", by_uid=1, text="给老客户报价必须先查现价")
    assert out["ok"] is True and "over_cap" not in out
    state["down"] = False
    del rules[:10]                                                     # 精简之后：新定的在容量以内
    out = await mg.decide_practice(None, p3, "adopt", by_uid=1, text="合同签完必须寄给客户一份")
    assert out["ok"] is True and "over_cap" not in out
    tsx = (ROOT / "frontend/src/MemoryReview.tsx").read_text(encoding="utf-8")
    assert "r?.over_cap" in tsx and "这一条暂不生效" in tsx
