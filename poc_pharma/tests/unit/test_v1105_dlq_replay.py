"""台账死信补写：存进死信的是当时拼好的字段，坏链接「https://.feishu.cn」原样重放必然再失败 → 重放前先修；失败记次数；后
台每小时自动补写最近 7 天、试过不到 5 次的；给老板的话与实际一致（会在后台自动补写）。"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.feishu import bitable_dlq


def test_repair_broken_doc_links() -> None:
    recs = [{"fields": {"文档": {"link": "https://.feishu.cn/docx/AbC", "text": "经营建议"},
                        "备注": "见 https://.larksuite.com/docx/X?x=1", "数量": 3,
                        "好链接": "https://acme.feishu.cn/docx/Y"}}]
    out = bitable_dlq.repair_records(recs)
    f = out[0]["fields"]
    assert f["文档"]["link"] == "https://www.feishu.cn/docx/AbC"
    assert f["备注"] == "见 https://www.larksuite.com/docx/X?x=1"
    assert f["好链接"] == "https://acme.feishu.cn/docx/Y", "带子域名的好链接不动"
    assert f["数量"] == 3
    assert recs[0]["fields"]["文档"]["link"] == "https://.feishu.cn/docx/AbC", "不改动入参"


def test_repair_matches_fixed_doc_url(monkeypatch) -> None:
    """修出来的域名与 docs.doc_url 修好后的拼法一致（没配子域名 → www）。"""
    from poc_pharma.feishu import docs
    monkeypatch.setattr(docs, "TENANT_SUBDOMAIN", "")
    monkeypatch.delenv("FEISHU_DOMAIN", raising=False)
    good = docs.doc_url("Z1")
    assert bitable_dlq.repair_records("https://.feishu.cn/docx/Z1") == good


class _Conn:
    def __init__(self, rows: list[dict[str, Any]], lock_ok: bool = True) -> None:
        self.rows = rows
        self.lock_ok = lock_ok
        self.updates: list[tuple[str, tuple]] = []

    async def fetch(self, q: str, *a: Any):
        self.fetch_sql = q
        self.fetch_args = a
        return [r for r in self.rows if r.get("replayed_at") is None][: a[0]]

    async def fetchval(self, q: str, *a: Any):
        if "pg_try_advisory_lock" in q:
            return self.lock_ok
        return 0

    async def execute(self, q: str, *a: Any):
        self.updates.append((q, a))
        if "replayed_at=NOW()" in q:
            for r in self.rows:
                if r["dlq_id"] == a[0]:
                    r["replayed_at"] = "now"
        return "OK"


class _Acq:
    def __init__(self, c: _Conn) -> None:
        self.c = c

    async def __aenter__(self):
        return self.c

    async def __aexit__(self, *a):
        return False


@pytest.fixture
def dlq(monkeypatch):
    rows = [
        {"dlq_id": 1, "app_token": "app", "table_id": "t1", "error": "1254069",
         "records": [{"fields": {"链接": "https://.feishu.cn/docx/A"}}], "created_at": None, "replayed_at": None},
        {"dlq_id": 2, "app_token": "app", "table_id": "t2", "error": "boom",
         "records": '[{"fields": {"x": 1}}]', "created_at": None, "replayed_at": None},
    ]
    conn = _Conn(rows)
    monkeypatch.setattr(bitable_dlq, "_schema_ready", True)
    monkeypatch.setattr(bitable_dlq, "get_connection", lambda: _Acq(conn))
    sent: list[tuple[str, Any]] = []

    class _FC:
        def __init__(self, **k: Any) -> None:
            pass

        async def write_bitable_records(self, app, table, recs):
            assert bitable_dlq._replaying.get() is True, "重放期间不再入死信"
            if table == "t2":
                raise RuntimeError("飞书拒绝")
            sent.append((table, recs))
            return True

    from poc_pharma.feishu import client
    monkeypatch.setattr(client, "FeishuClient", _FC)
    return conn, sent


async def test_replay_repairs_then_marks(dlq) -> None:
    conn, sent = dlq
    res = await bitable_dlq.replay()
    assert res == {"pending": 2, "replayed": 1, "failed": 1}
    assert sent == [("t1", [{"fields": {"链接": "https://www.feishu.cn/docx/A"}}])], "重放的是修好的字段"
    fails = [a for q, a in conn.updates if "attempts=COALESCE(attempts,0)+1" in q]
    assert fails and fails[0][0] == 2 and "飞书拒绝" in fails[0][1], "失败记次数和错误"


async def test_replay_all_tries_everything_once(dlq) -> None:
    conn, sent = dlq
    res = await bitable_dlq.replay_all(batch=1)
    assert res["replayed"] == 1 and res["failed"] == 1 and res["pending"] == 2


async def test_auto_replay_filters_age_and_attempts(dlq) -> None:
    conn, _ = dlq
    await bitable_dlq._auto_replay_once()
    assert "make_interval" in conn.fetch_sql and "attempts" in conn.fetch_sql
    assert conn.fetch_args[1:] == (bitable_dlq.AUTO_MAX_AGE_DAYS, bitable_dlq.AUTO_MAX_ATTEMPTS)


async def test_loop_off_switch(monkeypatch) -> None:
    monkeypatch.setenv("BITABLE_DLQ_AUTO_SEC", "0")
    await bitable_dlq.replay_loop()   # 立即返回，不进循环


def test_boss_message_matches_behaviour() -> None:
    import inspect
    src = inspect.getsource(bitable_dlq.capture)
    assert "会在后台自动补写" in src and "正在后台补录" not in src
    assert "replay_loop" in open(__import__("poc_pharma.main", fromlist=["x"]).__file__, encoding="utf-8").read()


async def test_busy_when_other_replay_running(dlq) -> None:
    """后台自动补写和人工补录脚本互斥：另一处在补 → 这趟跳过、一条都不写（批量写入非幂等·同时跑会重复行）。"""
    conn, sent = dlq
    conn.lock_ok = False
    assert (await bitable_dlq.replay())["busy"] == 1
    assert (await bitable_dlq.replay_all())["busy"] == 1
    assert sent == [] and not [q for q, _a in conn.updates if "replayed_at=NOW()" in q]


async def test_lock_released_after_replay(dlq) -> None:
    conn, _ = dlq
    await bitable_dlq.replay()
    assert any("pg_advisory_unlock" in q for q, _a in conn.updates)


async def test_credentials_from_setup_assistant(monkeypatch) -> None:
    """配置助手接入的客户凭证存在缓存库、不在 env——自动补写也要认（原来只看 env＝这类客户永远不跑）。"""
    from poc_pharma.shared import feishu_provision
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)

    async def _cred():
        return {"app_id": "cli_x", "app_secret": "s"}
    monkeypatch.setattr(feishu_provision, "primary_credentials", _cred)
    assert await bitable_dlq._has_feishu_credentials() is True

    async def _none():
        return None
    monkeypatch.setattr(feishu_provision, "primary_credentials", _none)
    assert await bitable_dlq._has_feishu_credentials() is False


async def test_dismissed_never_replayed_or_counted(dlq) -> None:
    conn, _ = dlq
    await bitable_dlq.pending(10)
    assert "dismissed_at IS NULL" in conn.fetch_sql, "自动补写 / 补写命令都不碰「不补写」的"
    await bitable_dlq._auto_replay_once()
    assert "dismissed_at IS NULL" in conn.fetch_sql
    assert "ADD COLUMN IF NOT EXISTS dismissed_at" in bitable_dlq._SCHEMA_SQL
    from poc_pharma.scripts import data_reconcile
    q = [sql for name, sql in data_reconcile.CHECKS if "bitable_dlq" in sql] if hasattr(data_reconcile, "CHECKS") else []
    src = (bitable_dlq.__file__.replace("feishu/bitable_dlq.py", "scripts/data_reconcile.py"))
    text = open(src, encoding="utf-8").read()
    assert "(to_jsonb(b) ->> 'dismissed_at') IS NULL" in text, "对账不把「不补写」算成积压（列没建也不报错）"
    assert q == [] or all("dismissed_at" in sql for sql in q)


async def test_dismiss_marks_only_pending_before_cutoff_and_keeps_rows(dlq) -> None:
    import datetime as dt
    conn, _ = dlq
    cut = dt.datetime(2026, 11, 6, tzinfo=dt.UTC)
    await bitable_dlq.dismiss(cut, "老板定：不补写")
    q, a = conn.updates[-1]
    assert q.startswith("UPDATE bitable_dlq SET dismissed_at=NOW()") and "DELETE" not in q
    assert "replayed_at IS NULL" in q and "created_at < $1" in q and a == (cut, "老板定：不补写")
    await bitable_dlq.undismiss()
    q2, _ = conn.updates[-1]
    assert "dismissed_at=NULL" in q2 and "replayed_at IS NULL" in q2
