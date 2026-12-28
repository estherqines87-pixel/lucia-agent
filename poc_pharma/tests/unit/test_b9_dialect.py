# ruff: noqa: N802
"""更多方言——方言段不再交普通话专用模型（保留第一遍结果）、配了方言引擎才交它、企业勾选只一种时才强制。"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from poc_pharma.shared import dialect_asr as da


def test_标签认方言_大小写与中文都认_env可补() -> None:
    assert da.dialect_of("Cantonese") == "cantonese" and da.dialect_of("四川话") == "sichuan"
    assert da.dialect_of("Chinese") == "" and da.dialect_of("") == ""


def test_路由_方言保留第一遍_配了引擎才交它(monkeypatch: pytest.MonkeyPatch) -> None:
    assert da.route("Chinese") == ""
    assert da.route("Minnan") == "keep_first"
    monkeypatch.setenv("KB_ASR_DIALECT_ENGINE", "dialect-x")
    assert da.route("Minnan") == "dialect_engine"
    monkeypatch.setenv("KB_ASR_DIALECT_TAGS", '{"sichuan": ["szw"]}')
    assert da.dialect_of("SZW") == "sichuan"


class _R:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any) -> bool:
        self.kv[k] = v
        return True


def test_企业勾选_只一种才强制_热词带上(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import recognition_corrections as rc
    from poc_pharma.shared import webauth
    r = _R()

    async def _gr() -> _R:
        return r

    async def _hot(eid: Any, kind: str = "asr", limit: int = 100) -> list[str]:
        return ["罗索洛芬钠片"]
    monkeypatch.setattr(webauth, "_get_redis", _gr)
    monkeypatch.setattr(rc, "hot_terms", _hot)
    monkeypatch.setattr(da, "flag_on", lambda eid: True)
    assert asyncio.run(da.set_dialects(1, ["cantonese", "bogus", "cantonese"])) == ["cantonese"]
    h = asyncio.run(da.hint(1))
    assert h == {"lang": "yue", "dialects": ["cantonese"], "hot_terms": ["罗索洛芬钠片"]}
    asyncio.run(da.set_dialects(1, ["cantonese", "sichuan"]))
    assert asyncio.run(da.hint(1))["lang"] == "", "勾了多种不强制（免得普通话也按方言转）"
