"""照开源版说明从头装一遍抓到的五处：都是替身测不出来的。"""
from __future__ import annotations

import re
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from poc_pharma import dashboard_api as da
from poc_pharma.db import db_client
from poc_pharma.shared import edition, legacy_schema, llm_retry, tenant

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    rows: list[dict] = []

    class _C:
        async def fetch(self, *_a: object) -> list[dict]:
            return list(rows)

    @asynccontextmanager
    async def _conn():  # type: ignore[no-untyped-def]
        yield _C()
    monkeypatch.setattr(db_client, "get_connection", _conn)
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    for k, v in (("_OWN_EID", None), ("_MODE", "empty"), ("_OWN_EID_RESOLVED", False)):
        monkeypatch.setattr(tenant, k, v)
    return rows


async def test_first_enterprise_is_recognised_without_restart(db: list[dict]) -> None:
    assert await tenant.own_eid() is None
    db.append({"enterprise_id": 7})
    assert await tenant.own_eid() == 7
    db.append({"enterprise_id": 8})
    assert await tenant.own_eid() == 7          # 认出来之后照旧缓存


async def test_register_page_opens_on_create_only_when_nothing_is_there(db: list[dict], monkeypatch: pytest.MonkeyPatch) -> None:
    assert "setup_needed" not in await da.client_version()          # 商业版不带
    monkeypatch.setattr(edition, "is_community", lambda: True)
    assert (await da.client_version())["setup_needed"] is True
    db.append({"enterprise_id": 7})
    assert "setup_needed" not in await da.client_version()


async def test_unreachable_database_is_not_called_empty(monkeypatch: pytest.MonkeyPatch, db: list[dict]) -> None:
    monkeypatch.setattr(tenant, "_MODE", None)

    def _boom() -> None:
        raise OSError("db down")
    monkeypatch.setattr(db_client, "get_connection", _boom)
    assert await tenant.nothing_registered() is False


def test_bad_key_says_so_in_community_only(monkeypatch: pytest.MonkeyPatch) -> None:
    exc = RuntimeError("Error code: 401 - authentication_error: invalid x-api-key")
    assert llm_retry._account_level_fallback(exc) == llm_retry._MAINTENANCE_FALLBACK
    monkeypatch.setattr(edition, "is_community", lambda: True)
    got = llm_retry._account_level_fallback(exc) or ""
    assert ".env" in got and "维护" not in got


def test_late_columns_are_in_fresh_schema_too() -> None:
    schema = re.sub(r"\s+", " ", (ROOT / "poc_pharma/db/schema.sql").read_text(encoding="utf-8"))
    for ddl in legacy_schema.LATE_COLUMNS_DDL:
        assert ddl + ";" in schema and ddl in legacy_schema.DDL, ddl
