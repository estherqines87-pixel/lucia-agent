"""测试单不进列表/计数、测试通知不显示、审批通知里的处理路径是真实界面、客户名为占位时不建交付流程、冒烟只在测试企业里跑。"""
from __future__ import annotations

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]


def test_审批单测试标记_建列与三种列表查询都排除():
    src = (ROOT / "poc_pharma" / "shared" / "approval_gate.py").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS is_test BOOLEAN DEFAULT FALSE" in src
    i = src.index("async def list_requests")
    # 老板侧原因只出中文那一行；读出口统一把 jsonb 列（measure / payload）解析成字典
    body = src[i:src.index("return [_boss_view(decode_row(dict(r))) for r in rows]", i)]
    # 三种查询（某一状态 / 全部待批 / 最近已决）共用同一个 cols 起头，排除条件写在 cols 里一处
    assert body.count("NOT COALESCE(is_test, FALSE)") == 1 and "WHERE NOT COALESCE(is_test, FALSE)\")" in body
    assert body.count("conn.fetch(") == 2 and body.count("{cols}") == 3


def test_审批通知处理路径是真实界面():
    for f in ("approval_gate.py", "stall_watch.py"):
        s = (ROOT / "poc_pharma" / "shared" / f).read_text(encoding="utf-8")
        assert "管理监控 → 待我审批" not in s and "「经营概览 → 待我审批」" in s, f
    app = (ROOT / "frontend" / "src" / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert '"经营概览"' in app and 't("待我审批")' in app


async def test_测试通知不显示(monkeypatch):
    from poc_pharma.shared import secretary_outbox as so
    items = [json.dumps({"id": 2, "text": "真通知", "ts": 9e9}, ensure_ascii=False),
             json.dumps({"id": 1, "text": "测试通知", "ts": 9e9, "test": True}, ensure_ascii=False)]

    class _R:
        async def lrange(self, k, a, b):
            return items

        async def ltrim(self, *a):
            return True

    async def _r():
        return _R()

    async def _sfx(eid):
        return ""
    monkeypatch.setattr(so, "_get_redis", _r)
    monkeypatch.setattr(so, "_eid_sfx", _sfx)
    out = await so.center_history(limit=10)
    assert [d["id"] for d in out] == [2]


async def test_客户名是占位时不建流程():
    from poc_pharma.shared import flow_engine
    for subj in ("<UNKNOWN>", "UNKNOWN", "未命名客户", "  "):
        r = await flow_engine.create_flow("project_delivery", subj)
        assert "问清楚是哪个客户" in r["error"], subj
