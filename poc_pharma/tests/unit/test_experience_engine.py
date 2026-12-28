"""经验沉淀引擎：喂成交/流失→洞察+条目→确认沉淀。价格红线/解析/容错/锁/幂等。

钉死：①空记录→不调LLM ②有记录→出报告+条目存draft ③价格红线过filter ④确认→报告进KB+条目进资产+标confirmed
⑤LLM失败不落draft可重试 ⑥锁被占提示稍候 ⑦JSON解析(含```围栏/坏JSON兜底)。
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest

from poc_pharma.shared import experience_engine as ee


@pytest.fixture(autouse=True)
def _fast_lock(monkeypatch):
    async def _ok(eid):
        return True

    async def _noop(eid):
        return None
    monkeypatch.setattr(ee, "_acquire_lock", _ok)
    monkeypatch.setattr(ee, "_release_lock", _noop)


class FakeConn:
    def __init__(self, *, fetchval=None, fetchrow=None, fetch=None, execute_ret="UPDATE 1"):
        self._fetchval = list(fetchval or [])
        self._fetchrow = list(fetchrow or [])
        self._fetch = list(fetch or [])
        self.execute_ret = execute_ret
        self.executed: list[tuple] = []

    async def fetchval(self, sql, *a):
        return self._fetchval.pop(0) if self._fetchval else None

    async def fetchrow(self, sql, *a):
        return self._fetchrow.pop(0) if self._fetchrow else None

    async def fetch(self, sql, *a):
        return self._fetch.pop(0) if self._fetch else []

    async def execute(self, sql, *a):
        self.executed.append((sql, a))
        return self.execute_ret


def _patch_conn(monkeypatch, conn) -> None:
    @asynccontextmanager
    async def fake():
        yield conn
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake)


class FakeBlock:
    def __init__(self, t):
        self.type = "text"
        self.text = t


class FakeResp:
    def __init__(self, t):
        self.content = [FakeBlock(t)]


class FakeClient:
    def __init__(self, reply, boom=False):
        self.reply, self.boom, self.calls = reply, boom, 0

        class _M:
            async def create(_s, **k):  # noqa: ANN001
                self.calls += 1
                if self.boom:
                    raise RuntimeError("api down")
                return FakeResp(self.reply)
        self.messages = _M()


_GOOD_JSON = json.dumps({
    "report_md": "## 转化洞察\n成交客户通常第3次沟通后问售后；流失客户在报价后不回。",
    "items": [{"type": "话术", "title": "开场确认需求", "content": "您好，先确认下您大概要哪类、多少量"},
              {"type": "避坑", "title": "别急着报价", "content": "需求没确认前别报价"}],
}, ensure_ascii=False)


# ---------------- 解析 ----------------

def test_parse_干净JSON() -> None:
    report, items = ee._parse(_GOOD_JSON)
    assert "转化洞察" in report and len(items) == 2 and items[0]["type"] == "话术"


def test_parse_带围栏() -> None:
    report, items = ee._parse("```json\n" + _GOOD_JSON + "\n```")
    assert "转化洞察" in report and len(items) == 2


def test_parse_坏JSON_兜底整段当报告() -> None:
    report, items = ee._parse("这不是JSON只是一段普通文字")
    assert report == "这不是JSON只是一段普通文字" and items == []


# ---------------- analyze ----------------

async def test_空记录_不调LLM(monkeypatch) -> None:
    c = FakeClient(_GOOD_JSON)
    r = await ee.analyze([], [], anthropic_client=c)
    assert "error" in r and c.calls == 0


async def test_有记录_出报告条目存draft(monkeypatch) -> None:
    conn = FakeConn(fetchval=[77])   # INSERT RETURNING id
    _patch_conn(monkeypatch, conn)
    c = FakeClient(_GOOD_JSON)
    r = await ee.analyze(["客户A成交：聊了3次"], ["客户B流失：报价后没回"], anthropic_client=c)
    assert r["report_id"] == 77 and r["won"] == 1 and r["lost"] == 1
    assert len(r["items"]) == 2 and "转化洞察" in r["report"]
    assert c.calls == 1


async def test_价格红线_报告与条目过filter(monkeypatch) -> None:
    conn = FakeConn(fetchval=[1])
    _patch_conn(monkeypatch, conn)
    seen = {"n": 0}
    import poc_pharma.shared.rx_filter as rxf
    monkeypatch.setattr(rxf, "filter_rx_price", lambda t, x: (seen.__setitem__("n", seen["n"] + 1) or t))
    await ee.analyze(["成交记录"], [], anthropic_client=FakeClient(_GOOD_JSON))
    assert seen["n"] >= 1   # 报告 + 每条条目都过了价格红线


async def test_LLM失败_不落draft可重试(monkeypatch) -> None:
    conn = FakeConn()
    _patch_conn(monkeypatch, conn)
    r = await ee.analyze(["x"], ["y"], anthropic_client=FakeClient("", boom=True))
    assert "error" in r and conn.executed == []


async def test_提炼中_提示稍候(monkeypatch) -> None:
    async def _busy(eid):
        return False
    monkeypatch.setattr(ee, "_acquire_lock", _busy)
    c = FakeClient(_GOOD_JSON)
    r = await ee.analyze(["x"], [], anthropic_client=c)
    assert "note" in r and c.calls == 0


# ---------------- confirm 沉淀 ----------------

async def test_确认沉淀_进KB进资产标confirmed(monkeypatch) -> None:
    # get_report 读到一条 draft
    row = {"id": 5, "enterprise_id": 1, "title": "转化洞察", "won_count": 1, "lost_count": 1,
           "report_enc": "plain:v1:报告正文", "status": "draft",
           "items_enc": "plain:v1:" + json.dumps([{"type": "话术", "title": "t", "content": "c"}],
                                                  ensure_ascii=False),
           "created_at": None, "confirmed_at": None}
    conn = FakeConn(fetchrow=[row])
    _patch_conn(monkeypatch, conn)
    ingested, assets = {}, {"n": 0}

    async def _fake_ingest(scope, source_name, text, **k):
        ingested.update(scope=scope, source_name=source_name, text=text)
        return {"chunks": 1}

    async def _fake_save(**k):
        assets["n"] += 1
        return {"ok": True}
    import poc_pharma.db.team_assets as ta
    import poc_pharma.shared.knowledge_base as kb
    monkeypatch.setattr(kb, "ingest_document", _fake_ingest)
    monkeypatch.setattr(ta, "save_team_asset_db", _fake_save)
    r = await ee.confirm_report(5, enterprise_id=1, confirmed_by="boss")
    assert r["ok"] and r["assets_saved"] == 1
    # 行为锁：KB 正文由**条目重建**（干净经验体），不再吞含流程元话术的报告原文
    assert ingested.get("text") == "【话术】t\nc"
    assert "报告正文" not in ingested.get("text", "")
    sqls = " ".join(s for s, _ in conn.executed)
    assert "status='confirmed'" in sqls                # 标已沉淀


async def test_确认已沉淀的_幂等(monkeypatch) -> None:
    row = {"id": 5, "enterprise_id": 1, "title": "t", "won_count": 0, "lost_count": 0,
           "report_enc": "plain:v1:r", "status": "confirmed", "items_enc": "plain:v1:[]",
           "created_at": None, "confirmed_at": None}
    conn = FakeConn(fetchrow=[row])
    _patch_conn(monkeypatch, conn)
    r = await ee.confirm_report(5, enterprise_id=1)
    assert r.get("already") is True


async def test_确认不存在的_报错(monkeypatch) -> None:
    conn = FakeConn(fetchrow=[None])
    _patch_conn(monkeypatch, conn)
    r = await ee.confirm_report(999, enterprise_id=1)
    assert "error" in r


# ---------------- 自动语料 ----------------

def test_label_成交() -> None:
    assert ee._label("聊得挺好，客户说那就下单了，发我地址") == "won"


def test_label_流失() -> None:
    assert ee._label("客户说太贵了，再看看吧") == "lost"


def test_label_其他() -> None:
    assert ee._label("你好，请问你们是做什么的") == "other"


def test_label_都有看末尾() -> None:
    # 先成交信号、末尾流失信号 → 末尾代表走向 → lost
    assert ee._label("一开始说要下单，后来又说算了再看看") == "lost"
    # 先犹豫、末尾成交 → won
    assert ee._label("本来说再看看，聊完决定下单了") == "won"


async def test_pull_corpus_分桶(monkeypatch) -> None:
    async def _fake_recent(eid, **k):
        return [{"id": 1, "text": "客户下单了"}, {"id": 2, "text": "太贵了再看看"},
                {"id": 3, "text": "随便问问"}]
    import poc_pharma.db.conversation_store as cstore
    monkeypatch.setattr(cstore, "recent_dialogues", _fake_recent)
    r = await ee.pull_corpus(1)
    assert len(r["won"]) == 1 and len(r["lost"]) == 1 and r["other"] == 1 and r["total"] == 3


async def test_analyze_from_history_空_报错带统计(monkeypatch) -> None:
    async def _empty(eid, **k):
        return [{"id": 1, "text": "随便聊聊"}]   # 全 other
    import poc_pharma.db.conversation_store as cstore
    monkeypatch.setattr(cstore, "recent_dialogues", _empty)
    r = await ee.analyze_from_history(1, anthropic_client=FakeClient(_GOOD_JSON))
    assert "error" in r and r["pulled"]["total"] == 1


async def test_analyze_from_history_有数据_提炼并带pulled(monkeypatch) -> None:
    async def _recent(eid, **k):
        return [{"id": 1, "text": "客户下单了"}, {"id": 2, "text": "太贵了算了"}]
    import poc_pharma.db.conversation_store as cstore
    monkeypatch.setattr(cstore, "recent_dialogues", _recent)
    conn = FakeConn(fetchval=[5])
    _patch_conn(monkeypatch, conn)
    r = await ee.analyze_from_history(1, anthropic_client=FakeClient(_GOOD_JSON), created_by="b")
    assert r.get("report_id") == 5 and r["pulled"]["won"] and r["pulled"]["lost"]


# ── F1 复审整改：经验报告 by-id 多租户 fail-closed──

async def test_get_report_多租户无归属拒(monkeypatch) -> None:
    """多租户 + eid=None(legacy token) → get_report 拒，绝不按 id 枚举读别家经验报告。"""
    from poc_pharma.shared import experience_engine as ee
    from poc_pharma.shared import tenant

    async def _multi():
        return True
    monkeypatch.setattr(tenant, "is_multi_tenant", _multi)
    # 不打桩 DB：应在查库前就返回 None
    r = await ee.get_report(123, enterprise_id=None)
    assert r is None


async def test_delete_report_多租户无归属拒删(monkeypatch) -> None:
    from poc_pharma.shared import experience_engine as ee
    from poc_pharma.shared import tenant

    async def _multi():
        return True
    monkeypatch.setattr(tenant, "is_multi_tenant", _multi)
    ok = await ee.delete_report(123, enterprise_id=None)
    assert ok is False
