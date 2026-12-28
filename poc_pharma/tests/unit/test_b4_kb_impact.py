"""知识库影响预演。

锁住：① 新资料只切片算向量、不写库；② 新片段挤进前 5 的问题标「会变」、没挤进的不变；③ 机密资料如实说不改变回答；
④ 自测没命中的题自动带上；⑤ 摘录过 rx_scrub（价格红线回归）；⑥ 不走二审、不记命中次数；⑦ 只老板。"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma.shared import kb_impact
from poc_pharma.shared import knowledge_base as kb

VOCAB = ["退货", "运费", "发票", "保修", "售后", "账期"]


def _vec(text: str) -> list[float]:
    v = [float(text.count(w)) for w in VOCAB] + [0.01]
    n = sum(x * x for x in v) ** 0.5
    return [x / n for x in v]


@pytest.fixture(autouse=True)
def _world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr("poc_pharma.shared.embeddings.embed_texts", lambda ts: [_vec(t) for t in ts])
    monkeypatch.setattr("poc_pharma.shared.embeddings.embed_query", _vec)
    old = [{"chunk_id": 1, "source_name": "旧售后说明.pdf", "chunk_idx": 0, "text": "保修一年，售后电话见官网", "emb": _vec("保修 售后")},
           {"chunk_id": 2, "source_name": "开票须知.docx", "chunk_idx": 0, "text": "发票在发货后开具", "emb": _vec("发票")}]
    writes: list[str] = []

    async def _arr(scope: str, qv: list[float]) -> list[dict[str, Any]]:
        from poc_pharma.shared.embeddings import rank_by_cosine
        return [{"chunk_id": old[i]["chunk_id"], "source_name": old[i]["source_name"], "chunk_idx": 0, "text": old[i]["text"],
                 "vector_score": round(float(s), 4)} for i, s in rank_by_cosine(qv, [o["emb"] for o in old])]
    monkeypatch.setattr(kb, "_search_array", _arr)

    class _Conn:
        async def fetch(self, sql: str, *a: Any) -> list[Any]:
            if "INSERT" in sql or "UPDATE" in sql:
                writes.append(sql)
            return [{"source_name": "退货政策.docx", "sensitivity": "internal"}] if a and a[1] == "退货政策.docx" else []

    class _Ctx:
        async def __aenter__(self) -> _Conn:
            return _Conn()

        async def __aexit__(self, *a: Any) -> bool:
            return False
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", lambda: _Ctx())

    async def _last(eid: Any) -> dict[str, Any]:
        return {"misses": [{"q": "账期多久", "expected": "x", "got": []}]}
    monkeypatch.setattr("poc_pharma.shared.kb_self_test.last_result", _last)

    async def _names() -> list[str]:
        return ["演示受管制品"]
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _names)
    return {"writes": writes}


async def test_会变与不变_只算不写(_world: dict[str, Any]) -> None:
    text = "退货政策\n七天无理由退货，退货运费由买家承担。\n\n账期：月结 30 天；账期从开票日算；超过账期要另批。"
    r = await kb_impact.preview("internal", "退货政策.docx", text, ["怎么退货", "发票什么时候开"], eid=1)
    by = {x["question"]: x for x in r["results"]}
    assert by["怎么退货"]["changes"] is True and by["怎么退货"]["after"][0] == "退货政策.docx" and by["怎么退货"]["new_rank"] == 1
    assert by["发票什么时候开"]["changes"] is False
    assert "账期多久" in by and by["账期多久"]["changes"] is True                 # 自测没命中的题自动带上
    assert any("同名" in n for n in r["notes"]) and any("精排" in n for n in r["notes"])
    assert _world["writes"] == []


async def test_机密_不改变回答() -> None:
    r = await kb_impact.preview("internal", "机密退货.docx", "退货 退货 运费", ["怎么退货"], eid=1, sensitivity="confidential")
    assert r["changed_n"] == 0 and any("机密" in n for n in r["notes"])


async def test_价格红线_摘录抹价() -> None:
    r = await kb_impact.preview("internal", "价表.docx", "退货说明：演示受管制品 退货按 ¥30.00 元 结算", ["怎么退货"], eid=1)
    hit = next(x for x in r["results"] if x["question"] == "怎么退货")
    assert hit["changes"] and "30.00" not in hit["excerpt"]


async def test_空资料_没问题如实拒(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(kb_impact.ImpactError):
        await kb_impact.preview("internal", "x", "  ", ["q"], eid=1)

    async def _none(eid: Any) -> None:
        return None
    monkeypatch.setattr("poc_pharma.shared.kb_self_test.last_result", _none)
    with pytest.raises(kb_impact.ImpactError):
        await kb_impact.preview("internal", "x", "退货", [], eid=1)


def test_不走二审_不记命中() -> None:
    src = inspect.getsource(kb_impact)
    assert "kb.search(" not in src and "_after_hits" not in src and "reranker" not in src.split('"""', 2)[2]


def test_接口只老板() -> None:
    from poc_pharma import preview_api
    src = inspect.getsource(preview_api.preview_kb_impact)
    assert "_boss_only" in src and "isolation_center.require(user)" in src
