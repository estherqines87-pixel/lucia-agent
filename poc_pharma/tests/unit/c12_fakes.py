"""C12 数据中枢单测共用替身：业务视图（shared/bizview·C1 实现）按共同规矩签名做一个内存版。

只实现 C12 会调的：enabled / entities / facts / current_state / authority_for / add_company_rule；
可选能力（fx_rates / pending_candidates / decide_pending / FIELDS）只在测试显式打开时才挂上（getattr 拿不到 = C1 没提供）。
"""
from __future__ import annotations

from typing import Any


class FakeBizview:
    def __init__(self) -> None:
        self.on = True
        self.ents: dict[str, list[dict[str, Any]]] = {}
        self.fact_map: dict[int, list[dict[str, Any]]] = {}
        self.rules: list[tuple[int, dict[str, Any], int]] = []
        self.calls: list[tuple[str, Any]] = []
        self.fail_entities = False
        self.viewers: list[Any] = []

    # ── 共同规矩里的签名 ──
    def enabled(self, eid: int) -> bool:
        return self.on

    async def entities(self, eid: int, kind: str, *, legal_entity: str | None = None, updated_since: float | None = None,
                       limit: int = 500, cursor: str | None = None, viewer: Any = None) -> dict[str, Any]:
        self.calls.append(("entities", kind))
        self.viewers.append(viewer)
        if self.fail_entities:
            raise RuntimeError("boom")
        rows = [r for r in self.ents.get(kind, []) if legal_entity is None or r.get("legal_entity") == legal_entity]
        start = int(cursor or 0)
        page = rows[start:start + limit]
        nxt = str(start + limit) if start + limit < len(rows) else None
        return {"items": [dict(r) for r in page], "next": nxt}

    async def facts(self, eid: int, entity_id: int, field: str | None = None) -> list[dict[str, Any]]:
        self.calls.append(("facts", entity_id))
        fs = list(self.fact_map.get(int(entity_id), []))
        return [f for f in fs if field is None or f.get("field") == field]

    async def current_state(self, eid: int, entity_id: int) -> dict[str, Any]:
        for rows in self.ents.values():
            for r in rows:
                if r["entity_id"] == entity_id:
                    return dict(r.get("current") or {})
        return {}

    def authority_for(self, eid: int, field: str) -> list[str]:
        return ["erp", "lucia", "doc", "human", "crm", "chat"]

    async def add_company_rule(self, eid: int, rule: dict[str, Any], *, by_uid: int) -> int:
        self.rules.append((eid, rule, by_uid))
        return len(self.rules)

    # ── 便捷 ──
    def add(self, kind: str, entity_id: int, name: str, current: dict[str, Any], *, legal_entity: str | None = None,
            updated_at: float | None = None) -> dict[str, Any]:
        row = {"entity_id": entity_id, "kind": kind, "names": [name], "legal_entity": legal_entity,
               "current": current, "updated_at": updated_at}
        self.ents.setdefault(kind, []).append(row)
        return row

    def fact(self, entity_id: int, field: str, value: Any, source: str, as_of: float, *, tainted: bool = False,
             **extra: Any) -> None:
        self.fact_map.setdefault(int(entity_id), []).append(
            {"field": field, "value": value, "source": source, "as_of": as_of, "tainted": tainted, **extra})


def install(monkeypatch: Any, fake: Any) -> Any:
    from poc_pharma.shared import datahub_common as dc
    monkeypatch.setattr(dc, "bizview", lambda: fake)
    return fake


class Resp:
    def __init__(self, text: str) -> None:
        self.content = [type("B", (), {"text": text})()]
        self.usage = type("U", (), {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0,
                                    "cache_creation_input_tokens": 0})()


class FakeLLM:
    """messages.create 的替身：记下每次请求，回给定的文字。"""

    def __init__(self, text: str = '{"items": []}') -> None:
        self.text = text
        self.reqs: list[dict[str, Any]] = []
        self.messages = self

    async def create(self, **kw: Any) -> Resp:
        self.reqs.append(kw)
        return Resp(self.text)
