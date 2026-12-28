"""C2（业务全景·信息不一致）测试用替身：C1 的 shared/bizview 在别的工作区并行实现，这里只照共同规矩里的接口签名做一个内存版。

只实现 C2 用到的：enabled / facts / current_state / authority_for / record_assertion / add_company_rule（+ 可选 changed_entities）。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest


def ts(day: int, hour: int = 10) -> float:
    return datetime(2026, 11, day, hour, 0, tzinfo=UTC).timestamp()


class FakeBizview:
    def __init__(self) -> None:
        self.on: dict[int, bool] = {}
        self.rows: list[dict[str, Any]] = []
        self.states: dict[tuple[int, int], dict[str, Any]] = {}
        self.auth: dict[str, list[str]] = {}
        self.rules: list[tuple[int, dict[str, Any], int]] = []
        self.recorded: list[dict[str, Any]] = []
        self.fail_record = False
        self.seq = 0

    # ── 接口 ──
    def enabled(self, eid: int) -> bool:
        return self.on.get(int(eid), True)

    async def facts(self, eid: int, entity_id: int, field: str | None = None) -> list[dict[str, Any]]:
        out = [r for r in self.rows if r["eid"] == eid and r["entity_id"] == entity_id
               and (field is None or r["field"] == field)]
        return sorted(out, key=lambda r: r["as_of"], reverse=True)

    async def current_state(self, eid: int, entity_id: int) -> dict[str, Any]:
        return dict(self.states.get((eid, entity_id), {}))

    def authority_for(self, eid: int, field: str) -> list[str]:
        return list(self.auth.get(field, ["doc", "erp", "lucia", "crm", "chat"]))

    async def record_assertion(self, eid: int, *, source: str, source_ref: str, entity_kind: str, entity_key: dict,
                               field: str, value: Any, as_of: float | None = None, evidence: dict | None = None,
                               confidence: float | None = None, tainted: bool = False,
                               by_uid: int | None = None) -> int | None:
        if self.fail_record:
            return None
        rec = {"source": source, "source_ref": source_ref, "entity_kind": entity_kind, "entity_key": entity_key,
               "field": field, "value": value, "as_of": as_of, "evidence": evidence or {}, "by_uid": by_uid,
               "tainted": tainted}
        self.recorded.append(rec)
        ent = int(entity_key.get("entity_id") or 0)
        self.add(eid, ent, field, source, value, as_of or 0, evidence=evidence or {}, by_uid=by_uid)
        return self.seq

    async def add_company_rule(self, eid: int, rule: dict, *, by_uid: int) -> int:
        self.rules.append((eid, rule, by_uid))
        return len(self.rules)

    # ── 造数据 ──
    def add(self, eid: int, entity_id: int, field: str, source: str, value: Any, as_of: float, **kw: Any) -> None:
        self.seq += 1
        self.rows.append({"id": self.seq, "eid": eid, "entity_id": entity_id, "field": field, "source": source,
                          "value": value, "as_of": as_of, "entity_kind": kw.pop("entity_kind", "project"), **kw})


@pytest.fixture
def fake_bv(monkeypatch):
    """装上替身 bizview + 内存 biz_store + 价格红线名单替身（默认没有受管制品）+ 后台不让路。"""
    from poc_pharma.shared import biz_store, bizview_conflicts, bizview_flow, compute_guard
    fb = FakeBizview()
    monkeypatch.setattr(bizview_conflicts, "bv", lambda: fb)
    biz_store.use_memory()
    names: dict[str, Any] = {"v": {"受管制类"}}

    async def _names():
        return names["v"]
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    fb.names = names   # type: ignore[attr-defined]

    async def _allowed(task=""):
        return True
    from poc_pharma.shared import bg_quota
    monkeypatch.setattr(bg_quota, "background_allowed", _allowed)
    bizview_flow.set_flow_for_tests(bizview_flow.GENERIC_FLOW)
    from poc_pharma.shared import compute_metrics
    monkeypatch.setattr(compute_metrics, "_backend", compute_metrics.MemBackend())
    yield fb
    bizview_flow.set_flow_for_tests(None)
    biz_store.use_postgres()
