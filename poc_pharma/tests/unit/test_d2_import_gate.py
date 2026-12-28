# ruff: noqa: N802
"""（没配加密钥匙就不能导入导出文件）+ D2-4（导入日期格式：自动 / 日月年 / 月日年）——行为锁。

D2-3：进销存 / 财务导出文件导入的每个入口（上传预览·**落盘之前**／改列对应／确认导入／续跑）没钥匙一律拒、给人话（409）；
      界面一进来就知道（vendors 回 can_import / no_key_note）；与官方接口令牌「没钥匙拒存」同口径。撤销不受影响（那是往回收）。
D2-4：`01/02/2026` 这种写法不再默认当日/月/年：自动判得出（同一批里出现过 > 12 的那一段）就用判定结果并告诉人；
      判不出 / 两种都出现 → 不猜、要求人选；选定后读不通的那一格留空（不换读法）。经营提醒导入与进销存导入同一处实现（date_fmt）。
"""
from __future__ import annotations

import inspect
from datetime import date
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma.shared import date_fmt
from poc_pharma.shared import erp_batches as eb
from poc_pharma.shared import erp_import as ei
from poc_pharma.tests.unit.test_c4_erp_batches import BOSS, _stage, _Up
from poc_pharma.tests.unit.test_c4_erp_batches import (
    env as env,  # noqa: F401 (夹具·里面把「有钥匙」当已配)
)

SALES = "单据号,单据日期,客户名称,存货编码,存货名称,数量,单价,价税合计\n"


def _sales(*dates: str) -> bytes:
    return (SALES + "".join(f"XS{i:03d},{d},华东客户,P001,维C咀嚼片,10,12.5,125\n" for i, d in enumerate(dates, 1))).encode()


# ═══════════════ D2-3 没钥匙拒收 ═══════════════
def test_钥匙判定_没配为假_配了为真_判不出从严(monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    field_crypto._reset_for_test()
    assert ei.encryption_ready() is False
    with pytest.raises(ei.NoKeyError) as e:
        ei.require_key()
    assert str(e.value) == ei.NO_KEY_MSG and "加密钥匙" in ei.NO_KEY_MSG
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    try:
        assert ei.encryption_ready() is True
        ei.require_key()
    finally:
        monkeypatch.delenv("CONVO_ENC_KEY")
        field_crypto._reset_for_test()

    def _boom() -> bool:
        raise RuntimeError("x")
    monkeypatch.setattr(field_crypto, "encryption_on", _boom)
    assert ei.encryption_ready() is False


def test_人话里不出环境变量名_模型名_英文() -> None:
    for bad in ("CONVO_ENC_KEY", "env", "key", "Fernet", "token"):
        assert bad not in ei.NO_KEY_MSG


async def test_上传预览_没钥匙_落盘之前就拒_一个字节都不写(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma import recognition_api as ra
    monkeypatch.setattr(ei, "encryption_ready", lambda: False)
    monkeypatch.setattr(ra, "_rate_limit", _noop)
    spooled: list[int] = []

    async def _spool(*a: Any, **k: Any) -> Any:
        spooled.append(1)
        raise AssertionError("没钥匙不该走到落盘")
    monkeypatch.setattr(ei, "spool_upload", _spool)

    class _F:
        filename = "导出.csv"
        read_calls = 0

        async def read(self, n: int = -1) -> bytes:
            _F.read_calls += 1
            return b""
    with pytest.raises(HTTPException) as e:
        await ra.erp_preview(file=_F(), user=BOSS)   # type: ignore[arg-type]
    assert e.value.status_code == 409 and e.value.detail == ei.NO_KEY_MSG
    assert (e.value.headers or {}).get("X-QK-Need") == "enc_key"
    assert spooled == [] and _F.read_calls == 0, "拒收发生在读上传内容与落盘之前"
    src = inspect.getsource(ra.erp_preview)
    assert src.index("encryption_ready()") < src.index("spool_upload("), "钥匙检查必须排在落盘之前"


async def _noop(*a: Any, **k: Any) -> None:
    return None


async def test_改列对应_确认导入_续跑_没钥匙都拒_界面一进来就知道(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma import erp_api
    monkeypatch.setattr(erp_api, "_rate_limit", _noop)
    tok, _pv = await _stage(_sales("2026-11-01"))
    monkeypatch.setattr(ei, "encryption_ready", lambda: False)
    v = await erp_api.erp_vendors(user=BOSS)
    assert v["can_import"] is False and v["no_key_note"] == ei.NO_KEY_MSG
    for call in (erp_api.erp_remap(erp_api.ErpRemapBody(token=tok), user=BOSS),
                 erp_api.erp_import_commit(erp_api.ErpImportBody(token=tok), user=BOSS),
                 erp_api.erp_batch_resume(1, user=BOSS)):
        with pytest.raises(HTTPException) as e:
            await call
        assert e.value.status_code == 409 and e.value.detail == ei.NO_KEY_MSG
    assert env["bv"].rows == [] and eb._backend.rows == {}, "没钥匙：不建批次、一条都不记"   # type: ignore[attr-defined]
    # 接口层被绕过（别的调用方直接调）也一样拒：模块自己再判一次
    with pytest.raises(eb.ErpImportError) as e2:
        await eb.start_file_import(BOSS, token=tok, kind="", vendor="", edition="", mapping=None, wait=True)
    assert e2.value.code == "no_key" and e2.value.message == ei.NO_KEY_MSG
    monkeypatch.setattr(ei, "encryption_ready", lambda: True)
    v = await erp_api.erp_vendors(user=BOSS)
    assert v["can_import"] is True and v["no_key_note"] == ""


async def test_钥匙后来被拿掉_不续跑_但能撤销(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    tok, _pv = await _stage(_sales("2026-11-01", "2026-11-02"))
    res = await eb.start_file_import(BOSS, token=tok, kind="", vendor="", edition="", mapping=None, wait=True)
    bid = res["batch"]["id"]
    monkeypatch.setattr(ei, "encryption_ready", lambda: False)
    with pytest.raises(eb.ErpImportError) as e:
        await eb.resume(BOSS, bid, wait=True)
    assert e.value.code == "no_key"
    out = await eb.revoke(BOSS, bid)
    assert out.get("ok") is True, "撤销是往回收，不受钥匙影响"


# ═══════════════ D2-4 日期格式（共用实现 date_fmt）═══════════════
def test_扫描_判得出_判不出_两种都有_没有这种写法() -> None:
    assert date_fmt.scan(["2026-11-01", "20261102", "2026年11月3日"]) | {} == {
        "slash": 0, "detected": "", "conflict": False, "need_choice": False, "sample": "", "proof": "",
        "proof_dmy": "", "proof_mdy": ""}
    a = date_fmt.scan(["01/02/2026", "25/01/2026"])
    assert a["detected"] == "dmy" and not a["need_choice"] and a["proof"] == "25/01/2026"
    b = date_fmt.scan(["01/02/2026", "01/25/2026"])
    assert b["detected"] == "mdy" and not b["need_choice"]
    c = date_fmt.scan(["01/02/2026", "03/04/2026"])
    assert c["detected"] == "" and c["need_choice"] and c["sample"] == "01/02/2026"
    d = date_fmt.scan(["25/01/2026", "01/25/2026"])
    assert d["conflict"] and d["need_choice"] and d["detected"] == ""
    assert date_fmt.scan(["13/13/2026", "01/02/2026"])["need_choice"], "两段都 > 12 的坏格子不能当依据"


def test_读日期_选了哪种按哪种_读不通留空不换读法_不会看错的写法不受影响() -> None:
    assert date_fmt.parse("01/02/2026", "dmy") == date(2026, 2, 1)
    assert date_fmt.parse("01/02/2026", "mdy") == date(2026, 1, 2)
    assert date_fmt.parse("01/02/2026", "") is None, "没选也判不出 → 不猜"
    assert date_fmt.parse("25/01/2026", "") == date(2026, 1, 25) and date_fmt.parse("01/25/2026", "") == date(2026, 1, 25)
    assert date_fmt.parse("25/01/2026", "mdy") is None, "选了月日年却出现 25/01：留空，绝不偷偷按日月年读"
    assert date_fmt.parse("01/25/2026", "dmy") is None
    assert date_fmt.parse("31/02/2026", "dmy") is None
    for order in ("", "dmy", "mdy"):
        assert date_fmt.parse("2026-11-01", order) == date(2026, 11, 1)
        assert date_fmt.parse("2026/11/1 08:30", order) == date(2026, 11, 1)
        assert date_fmt.parse("20261101", order) == date(2026, 11, 1)
        assert date_fmt.parse("2026年11月1日", order) == date(2026, 11, 1)
    assert date_fmt.iso("1.2.2026", "dmy") == "2026-02-01" and date_fmt.iso("乱写", "dmy") == ""


def test_人选与判定_选了的优先_自动判得出就提示_判不出要求人选() -> None:
    amb = date_fmt.scan(["01/02/2026"])
    r = date_fmt.resolve("auto", amb)
    assert r["need_choice"] and r["order"] == "" and "请先选好日期格式" in r["note"] and "01/02/2026" in r["note"]
    assert date_fmt.resolve("mdy", amb) == {"order": "mdy", "by": "chosen", "need_choice": False,
                                            "note": "这份表的日期按你选的「月/日/年」读。"}
    det = date_fmt.scan(["01/02/2026", "01/25/2026"])
    r = date_fmt.resolve("auto", det)
    assert r["order"] == "mdy" and r["by"] == "detected" and "月/日/年" in r["note"] and "01/25/2026" in r["note"]
    assert date_fmt.resolve("dmy", det)["order"] == "dmy", "人明确选了的照人选的（读不通的格子留空）"
    assert date_fmt.resolve("乱填", amb)["need_choice"], "不认识的选项当自动"
    none = date_fmt.scan(["2026-11-01"])
    assert date_fmt.view("auto", none)["needed"] is False and not date_fmt.view("auto", none)["need_choice"]
    con = date_fmt.resolve("auto", date_fmt.scan(["25/01/2026", "01/25/2026"]))
    assert con["need_choice"] and "两种写法都有" in con["note"]


async def test_进销存预览_带日期格式这一块_美国导出判成月日年(env: dict[str, Any]) -> None:  # noqa: F811
    _tok, pv = await _stage(_sales("01/02/2026", "01/25/2026"))
    df = pv["date_format"]
    assert df["needed"] and df["detected"] == "mdy" and df["order"] == "mdy" and df["by"] == "detected" and not df["need_choice"]
    _tok, pv = await _stage(_sales("01/02/2026", "03/04/2026"))
    assert pv["date_format"]["need_choice"] and pv["date_format"]["order"] == ""
    _tok, pv = await _stage(_sales("2026-11-01"))
    assert pv["date_format"]["needed"] is False


async def test_进销存导入_判不出又没选_不导_选了才导_日期记成不会看错的写法(env: dict[str, Any]) -> None:  # noqa: F811
    raw = _sales("01/02/2026", "03/04/2026")
    tok, _pv = await _stage(raw)
    with pytest.raises(eb.ErpImportError) as e:
        await eb.start_file_import(BOSS, token=tok, kind="", vendor="", edition="", mapping=None, wait=True)
    assert e.value.code == "date_format" and "请先选好日期格式" in e.value.message
    assert env["bv"].rows == [] and eb._backend.rows == {}, "不建批次、不记"   # type: ignore[attr-defined]
    res = await eb.start_file_import(BOSS, token=tok, kind="", vendor="", edition="", mapping=None, wait=True,
                                     date_format="mdy")
    assert res["date_format"]["order"] == "mdy" and res["date_format"]["by"] == "chosen"
    od = [r for r in env["bv"].rows if r["field"] == "order_date"]
    assert [r["value"] for r in od] == ["2026-01-02", "2026-03-04"], "美国导出：01/02/2026 = 1 月 2 日"
    assert all(r["as_of"] for r in od), "选定格式后时间也有了（原来这种写法时间一律留空）"
    import datetime as dt
    assert dt.datetime.fromtimestamp(od[0]["as_of"], dt.UTC).date() == date(2026, 1, 2)


async def test_进销存导入_同一份表按日月年读_结果正好相反(env: dict[str, Any]) -> None:  # noqa: F811
    tok, _pv = await _stage(_sales("01/02/2026", "03/04/2026"))
    await eb.start_file_import(BOSS, token=tok, kind="", vendor="", edition="", mapping=None, wait=True, date_format="dmy")
    assert [r["value"] for r in env["bv"].rows if r["field"] == "order_date"] == ["2026-02-01", "2026-04-03"]


async def test_进销存导入_自动判得出就直接用_读不通的那格原样留着(env: dict[str, Any]) -> None:  # noqa: F811
    tok, _pv = await _stage(_sales("01/02/2026", "01/25/2026"))
    res = await eb.start_file_import(BOSS, token=tok, kind="", vendor="", edition="", mapping=None, wait=True)
    assert res["date_format"]["by"] == "detected"
    assert [r["value"] for r in env["bv"].rows if r["field"] == "order_date"] == ["2026-01-02", "2026-01-25"]
    env["bv"].rows.clear()
    tok, _pv = await _stage(_sales("01/02/2026", "01/25/2026"))
    await eb.start_file_import(BOSS, token=tok, kind="", vendor="", edition="", mapping=None, wait=True, date_format="dmy")
    od = [r for r in env["bv"].rows if r["field"] == "order_date"]
    assert od[0]["value"] == "2026-02-01" and od[1]["value"] == "01/25/2026" and od[1]["as_of"] is None, \
        "人选了日月年：01/25 读不通 → 原样留着、时间留空，绝不换读法"


async def test_进销存导入_表里没有这种写法_与原来逐字节一样(env: dict[str, Any]) -> None:  # noqa: F811
    its_old, _ = eb.assertions_for("sales", {"order_no": "X1", "date": "2026-11-01", "customer": "甲"}, restricted=False)
    its_new, _ = eb.assertions_for("sales", {"order_no": "X1", "date": "2026-11-01", "customer": "甲"}, restricted=False,
                                   date_order="mdy")
    assert its_old == its_new
    amb, _ = eb.assertions_for("sales", {"order_no": "X1", "date": "01/02/2026", "customer": "甲"}, restricted=False)
    od = next(i for i in amb if i["field"] == "order_date")
    assert od["value"] == "01/02/2026" and od["as_of"] is None, "没定格式（官方接口等老路径）照旧不猜"


async def test_续跑沿用这一批定下的日期格式(env: dict[str, Any]) -> None:  # noqa: F811
    tok, _pv = await _stage(_sales("01/02/2026", "03/04/2026"))
    res = await eb.start_file_import(BOSS, token=tok, kind="", vendor="", edition="", mapping=None, wait=True,
                                     date_format="mdy")
    meta = await eb._meta_get(3, res["batch"]["id"])
    assert meta and meta["date_order"] == "mdy"
    src = inspect.getsource(eb._run_file)
    assert 'date_order=str(meta.get("date_order") or "")' in src


def test_经营提醒导入_同一处实现_判不出要求人选_选了按选的读() -> None:
    from poc_pharma.shared import insights_data as idata
    head = "单据日期,客户名称,存货名称,数量,金额\n"
    amb = (head + "01/02/2026,甲,维C,10,100\n03/04/2026,乙,维C,5,50\n").encode()
    with pytest.raises(idata.InsightDateFormatError) as e:
        idata.parse("sales", "销售.csv", amb)
    assert "请先选好日期格式" in str(e.value) and isinstance(e.value, idata.InsightImportError)
    rows, info = idata.parse("sales", "销售.csv", amb, date_format="mdy")
    assert [r["row_date"] for r in rows] == [date(2026, 1, 2), date(2026, 3, 4)] and info["date_format"]["by"] == "chosen"
    rows, _ = idata.parse("sales", "销售.csv", amb, date_format="dmy")
    assert [r["row_date"] for r in rows] == [date(2026, 2, 1), date(2026, 4, 3)]
    us = (head + "01/02/2026,甲,维C,10,100\n01/25/2026,乙,维C,5,50\n").encode()
    rows, info = idata.parse("sales", "销售.csv", us)
    assert [r["row_date"] for r in rows] == [date(2026, 1, 2), date(2026, 1, 25)], "原来第一行会被读成 2 月 1 日（读反）"
    assert info["date_format"]["by"] == "detected" and "月/日/年" in info["date_format"]["note"]
    iso = (head + "2026-11-01,甲,维C,10,100\n").encode()
    rows, info = idata.parse("sales", "销售.csv", iso)
    assert rows[0]["row_date"] == date(2026, 11, 1) and info["date_format"]["needed"] is False
    src = inspect.getsource(idata._row) + inspect.getsource(idata.parse) + inspect.getsource(ei.date_view) \
        + inspect.getsource(eb.as_of)
    assert src.count("date_fmt.") >= 5, "两处导入都走 date_fmt（同一处实现）"


async def test_经营提醒导入接口_判不出回409_带上选择再传(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import insights_api as api
    from poc_pharma.shared import insights_data as idata
    seen: dict[str, Any] = {}

    async def _imp(eid: Any, user: Any, dataset: str, name: str, raw: bytes, *, date_format: str = "auto") -> dict[str, Any]:
        seen["df"] = date_format
        if date_format == "auto":
            raise idata.InsightDateFormatError("请先选好日期格式再导入。")
        return {"ok": True}
    monkeypatch.setattr(idata, "import_file", _imp)
    monkeypatch.setattr(api, "_rate_limit", _noop)
    monkeypatch.setattr(api, "_scan_or_422", _noop)
    monkeypatch.setattr(api, "_on", lambda eid: None)
    user = {"user_id": 1, "enterprise_id": 7, "role": "boss"}
    with pytest.raises(HTTPException) as e:
        await api.insights_import(dataset="sales", file=_UpF(b"x"), date_format="auto", user=user)   # type: ignore[arg-type]
    assert e.value.status_code == 409 and (e.value.headers or {}).get("X-QK-Need") == "date_format"
    assert (await api.insights_import(dataset="sales", file=_UpF(b"x"), date_format="mdy", user=user)) == {"ok": True}  # type: ignore[arg-type]
    assert seen["df"] == "mdy"


class _UpF(_Up):
    filename = "销售.csv"


def test_老口径调用方不受影响_读业务全景里的日期照旧() -> None:
    from poc_pharma.shared import insights_data as idata
    assert idata._date("01/11/2026") == date(2026, 11, 1), "不是导入文件的调用方（读业务全景 / 单据识别）保持原行为"
    assert idata._date("01/25/2026") == date(2026, 1, 25)
    assert idata._date("01/11/2026", "mdy") == date(2026, 1, 11)


# ═══════════════ 前端：提示三语 + 两处导入界面都有「日期格式」═══════════════
def test_提示文案三语齐全_两处界面都接了日期格式与没钥匙提示() -> None:
    import pathlib

    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    need = [ei.NO_KEY_MSG, eb.MSG["date_format"], *date_fmt.MSG.values(), *date_fmt.ORDER_CN.values(), "日期格式", "自动"]
    miss = [s for s in need if s not in en or s not in ms]
    assert not miss, miss
    src = pathlib.Path(__file__).resolve().parents[3] / "frontend" / "src"
    erp = (src / "ErpImport.tsx").read_text(encoding="utf-8")
    assert "meta.can_import === false" in erp and "no_key_note" in erp, "没钥匙：一进来就说清楚、不让选文件"
    assert "pv.date_format?.need_choice" in erp and 'date_format: dateFmt' in erp, "判不出时不让点确认导入、选了随请求带上"
    ins = (src / "BizInsights.tsx").read_text(encoding="utf-8")
    assert "insightsApi.importFile(ds, f, dateFmt)" in ins and "DATE_FMTS" in ins
    api = (src / "api.ts").read_text(encoding="utf-8") + (src / "insightsApi.ts").read_text(encoding="utf-8")
    assert api.count("date_format") >= 4
