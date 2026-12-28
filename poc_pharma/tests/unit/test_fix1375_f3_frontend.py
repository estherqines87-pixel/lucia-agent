# ruff: noqa: N802
"""界面照实说（审计 frontend Y2 / Y6）。

- Y2：催收状态读不到 ≠ 「没接邮箱」「没有催收稿」——后端出错回 null（不回空对象），前端写「暂时读不到」、不出起草按钮；
        打开催收稿读取失败显示「暂时读不到 + 重试」，不出「起草」主按钮；
- Y6：「没有数据」≠「没有问题」——没有库存 / 应收 / 任何数据来源时空态如实说；有来源没读到时不说「没有」；
        冲突页空态不再说「都对得上」（那句只改文案·不动逻辑）。
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

FE = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _r(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


# ═══════════════ Y2 后端：读不到回 null ═══════════════
async def _overview(monkeypatch: pytest.MonkeyPatch, state_for: Any) -> dict[str, Any]:
    from poc_pharma import insights_api as api
    from poc_pharma.shared import insights, insights_data, insights_dunning

    async def _none(*a: Any, **k: Any) -> None:
        return None

    async def _snap(eid: Any, **k: Any) -> dict[str, Any]:
        return {"today": "2026-11-20", "names_ok": True, "sources": {"imported_receivables": 2}, "errors": [],
                "restock": {"items": [], "note": ""}, "aging": {"buckets": [], "customers": [{"key": "甲"}]},
                "purchases": {"items": []}, "ar": {"source": "imported", "as_of": "2026-11-19T00:00:00+00:00"}}

    async def _last(eid: Any) -> str:
        return "2026-11-20T00:00:00"

    async def _list(*a: Any, **k: Any) -> list[Any]:
        return []
    monkeypatch.setattr(api, "_on", lambda eid: None)
    monkeypatch.setattr(insights, "ensure_scheduled", _none)
    monkeypatch.setattr(insights, "snapshot", _snap)
    monkeypatch.setattr(insights, "last_run_at", _last)
    monkeypatch.setattr(insights, "list_alerts", _list)
    monkeypatch.setattr(insights_data, "list_batches", _list)
    monkeypatch.setattr(insights, "_auto_send_on", lambda eid: True)
    monkeypatch.setattr(insights_dunning, "state_for", state_for)
    return await api.insights_overview({"user_id": 1, "enterprise_id": 7, "role": "boss"})


async def test_Y2_催收状态读取出错_回null_不回空对象(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom(eid: Any, aging: Any, ar: Any = None) -> dict[str, Any]:
        raise ConnectionError("db hiccup")
    out = await _overview(monkeypatch, _boom)
    assert out["dunning"] is None and out["aging"]["customers"] == [{"key": "甲"}]     # 其余四栏照常


async def test_Y2_读得到时带着应收数据的来源与新旧(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def _ok(eid: Any, aging: Any, ar: Any = None) -> dict[str, Any]:
        seen["ar"] = ar
        return {"channel_ready": True, "auto": True, "drafts": {}}
    out = await _overview(monkeypatch, _ok)
    assert out["dunning"]["channel_ready"] is True and seen["ar"]["source"] == "imported"


async def test_Y2_state_for给界面的自动状态里有数据新旧与次数上限(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import biz_store
    from poc_pharma.shared import insights_dunning as dn
    biz_store.use_memory()
    try:
        monkeypatch.setattr(dn, "channel_ready", lambda: True)
        monkeypatch.setattr(dn, "auto_on", lambda eid: True)
        st = await dn.state_for(7, {"customers": []}, {"source": "imported", "as_of": "2026-01-01T00:00:00+00:00"})
        assert st["auto_state"]["data"]["stale"] is True and st["auto_state"]["data"]["source"] == "imported"
        assert st["auto_state"]["max_per_customer"] == 2
    finally:
        biz_store.use_postgres()


# ═══════════════ Y2 前端三态 ═══════════════
def test_Y2_总览里催收状态是null_写暂时读不到_不出起草按钮() -> None:
    s = _r("BizInsights.tsx")
    assert "const dunErr = !demo && data.dunning == null;" in s
    assert 'const d = dunErr ? undefined : data.dunning?.drafts?.[c.key];' in s
    assert 'why={dunErr ? t("催收状态暂时读不到")' in s
    assert "right={!dunErr && (c.priority !== \"low\" || d) ?" in s      # 读不到时每位客户都不出「起草催收」
    i_fail = s.index("催收状态暂时读不到：哪些客户已经有催收稿")
    i_mail = s.index('t("本企业还没接入邮箱：起草后复制内容自己发给客户，发完点「我已发出」")')
    assert s.rfind("{dunErr ? <LoadFail", 0, i_fail) != -1 and i_fail < i_mail      # 「没接邮箱」那句只在读到之后才说


def test_Y2_打开催收稿读取失败_显示读不到加重试_不出起草主按钮() -> None:
    s = _r("BizInsights.tsx")
    sheet = s[s.index("function DunningSheet("):]
    assert ".catch(() => undefined)" not in sheet                      # 原来读取失败被吞掉 → 弹层像是从没起草过
    assert ".catch((e: any) => setLoadErr(e || {}))" in sheet
    i_fail, i_draft = sheet.index("{loadErr ? <LoadFail onRetry={fetchDraft}"), sheet.index('t("起草（按积分）")')
    assert i_fail < sheet.index(": loading ? <QsSkelRow") < i_draft     # 读不到 / 还在读：都走不到起草按钮
    assert "useState(!demo && !!item.id)" in sheet                      # 有稿号的：一打开先是「读取中」


# ═══════════════ Y6 没有数据 ≠ 没有问题 ═══════════════
def test_Y6_三栏空态_没有数据与读不全都照实说() -> None:
    s = _r("BizInsights.tsx")
    for must in ('const noStock = !src.imported_inventory && !src.lucia_products;',
                 'const noAr = !src.imported_receivables && !src.bizview_receivables && !src.lucia_orders;',
                 'const partial = (data.unreadable || []).length > 0;',
                 '还没有库存数据：导入库存表', '还没有应收数据：导入应收余额表', '还没有可以检查的数据：'):
        assert must in s, must
    ar = s[s.index('{tab === "ar" &&'):s.index('{tab === "purchase" &&')]
    assert ar.index("partial ? PARTIAL") < ar.index("noAr ?") < ar.index('t("现在没有未结清的应收")')
    assert "{!(custs.length === 0 && (noAr || partial)) &&" in ar       # 没数据时不摆四个「0.00 · 0 笔」
    rs = s[s.index('{tab === "restock" &&'):s.index('{tab === "ar" &&')]
    assert rs.index("partial ? PARTIAL") < rs.index("noStock ?") < rs.index('t("按现在的销售速度，最近 7 天内没有需要补的货")')
    al = s[s.index('{tab === "alerts" &&'):s.index('{tab === "restock" &&')]
    assert al.index("partial ? PARTIAL") < al.index("noData ?") < al.index('t("这次检查没有发现异常")')


def test_Y6_冲突页空态不再说都对得上_只改了文案() -> None:
    s = _r("BizConflicts.tsx")
    assert "都对得上" not in s
    assert 't("现在没有要处理的不一致。系统只比对已经进到业务全景的数据——还没有接入数据来源时，这里会一直是空的。")' in s


def test_新文案都进了英马词典() -> None:
    en, ms = _r("i18n_en.ts"), _r("i18n_ms.ts")
    for key in ("有数据来源这次没读到（见上面的提示），这里可能不完整，先不要当成没有问题",
                "还没有可以检查的数据：导入销售明细、应收或库存，或在 Lucia 里有订单之后，才查得出异常",
                "还没有库存数据：导入库存表（或在 Lucia 里有在售产品的库存）之后，才能给补货建议",
                "还没有应收数据：导入应收余额表（或在 Lucia 里有订单）之后，才看得到账龄",
                "催收状态暂时读不到",
                "自动发送催收邮件开着，但应收数据已经 {n} 天没更新（超过 {d} 天），所以先不自动发；更新应收数据后自动继续",
                "这份催收稿暂时读不到（它可能在等审批或已经发出）。请重试；读到之前先不要重新起草，免得重复催。",
                "现在没有要处理的不一致。系统只比对已经进到业务全景的数据——还没有接入数据来源时，这里会一直是空的。"):
        assert f'"{key}":' in en and f'"{key}":' in ms, key


def test_自动发送说明_数据太旧时照实说先不发() -> None:
    s = _r("BizInsights.tsx")
    note = s[s.index("function autoSendNote("):s.index("function Thresholds(")]
    assert 'if (dt?.stale && dt.source && dt.source !== "none")' in note
    assert note.index("dt?.stale") < note.index("if (st.waiting)")
    from poc_pharma.shared import insights_dunning as dn
    assert "data=data_age(ar)" in inspect.getsource(dn.state_for)
