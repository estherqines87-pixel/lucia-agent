# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；复用计算沙箱 / 写回台账测试的假环境（fixture 按名字导入会被当成重定义）
"""（scratchpad/nine/findings/xa_cross.md）：各条新出口对受管制品的抹价口径不一致——有的整份判定 + 抹价格写法与裸数字，有
的只抹带货币符号的写法、只藏含品名那一行。收拢成 compute_guard.rx_hit / mask_price / guard_texts / outbound_ok，各处改
用它。每条对应一个审计编号：先复现审计场景（修复前红），修复后绿。所有名单 / 外部服务一律替身，不连库、不调外部。
"""
from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from poc_pharma.shared import compute_guard as g
from poc_pharma.tests.unit.test_b5_chart_restore import eng  # noqa: F401
from poc_pharma.tests.unit.test_b5_table_restore import _png, _table_image, engines  # noqa: F401
from poc_pharma.tests.unit.test_b6_email import MGR, _drafted, mail_env  # noqa: F401
from poc_pharma.tests.unit.test_compute_ledger_1115 import _card, led  # noqa: F401
from poc_pharma.tests.unit.test_compute_sandbox_1107 import env, pipeline  # noqa: F401
from poc_pharma.tests.unit.test_r2_doc_cloud_gate import gate  # noqa: F401

NAMES = {"管制品A", "国药准字H001", "P0099", "受管制品类"}
PH = g.PLACEHOLDER


def _names_fn(val: Any):
    async def _f() -> Any:
        return set(val) if isinstance(val, set) else val
    return _f


@pytest.fixture
def names_now(monkeypatch: pytest.MonkeyPatch):
    """此刻的宽名单（可在测试里改 box["v"] 模拟「名单后来加了品名」）。"""
    box: dict[str, Any] = {"v": set(NAMES)}

    async def _f() -> Any:
        v = box["v"]
        return set(v) if isinstance(v, set) else v
    monkeypatch.setattr(g, "restricted_names", _f)
    # rx_scrub 认产品名那条线也替身（不连库）
    from poc_pharma.shared import kb_tool

    async def _rx() -> set[str]:
        return {"管制品A"}
    monkeypatch.setattr(kb_tool, "_rx_product_names", _rx)
    return box


# ═══════════════ 统一函数本身 ═══════════════
def test_统一函数_命中抹价格写法与裸数字_规格编号保留() -> None:
    assert g.mask_price("一盒 128 块", NAMES) == f"一盒 {PH} 块"
    assert g.mask_price("管制品A 10mg 128", NAMES) == f"管制品A 10mg {PH}"
    assert g.mask_price("规格 10 mg，编号 H001，A12", NAMES) == "规格 10 mg，编号 H001，A12"
    assert g.mask_price("国药准字H001 售 88", NAMES) == f"国药准字H001 售 {PH}"
    assert g.mask_price("SKU12 price128", NAMES) == f"SKU12 price{PH}"    # 紧贴 1~3 个字母才算编号
    for s in ("¥128.00", "单价：128", "99USD", "128yuan", "RM128", "0.5g/片 35元"):
        assert "128" not in g.mask_price(s, NAMES) and "35" not in g.mask_price(s, NAMES), s


def test_统一函数_整份判定_一问一答_名单读不到当命中_没命中原样() -> None:
    out, hit = g.guard_texts(["管制品A 什么价？", "一盒 128 块"], NAMES)
    assert hit and out[1] == f"一盒 {PH} 块" and out[0] == "管制品A 什么价？"
    out, hit = g.guard_texts(["一盒 128 块"], None)
    assert hit and "128" not in out[0]
    out, hit = g.guard_texts(["普通品 什么价？", "一盒 128 块"], NAMES)
    assert not hit and out == ["普通品 什么价？", "一盒 128 块"]
    out, hit = g.guard_texts(["10mg | 128"], NAMES, context=["管制品A价格表.jpg"])     # context 只参与判定
    assert hit and out == [f"10mg | {PH}"]


async def test_统一函数_对外发出判定_与短信同口径(names_now: dict) -> None:
    assert await g.outbound_ok("您好，管制品A 的资料请见附件")
    assert not await g.outbound_ok("您好，管制品A 一盒 128 块")
    assert not await g.outbound_ok("一盒 128 块", context=["Re: 管制品A 询价"])    # 品名在主题、数字在正文
    assert await g.outbound_ok("普通品一盒 128 块", context=["Re: 询价"])
    names_now["v"] = None
    assert not await g.outbound_ok("您好")                                       # 名单读不到 → 不能发


# ═══════════════ xa biz_llm.scrub（面谈转写 / 纪要 / 客户资料建议）═══════════════
async def test_xa红1_scrub_一问一答_没货币符号的报价也抹() -> None:
    from poc_pharma.shared import biz_llm
    out = await biz_llm.scrub(["管制品A 什么价？", "一盒 128 块，量大 120"], names=set(NAMES))
    assert "128" not in out[1] and "120" not in out[1] and PH in out[1], out
    # 名单读不到：裸数字也抹（原来只抹价格写法）
    out = await biz_llm.scrub(["一盒 128 块"], names=None)
    assert "128" not in out[0]
    # 规格 / 日期 / 说话人编号保留；没命中 → 与原来一样
    notes = {"title": "管制品A 10mg 沟通", "by_speaker": [{"speaker": "说话人1", "points": ["报 128 块"]}],
             "todos": [{"text": "寄样品", "due": "2026-11-20"}]}
    got = await biz_llm.scrub(notes, names=set(NAMES))
    assert got["title"] == "管制品A 10mg 沟通" and got["by_speaker"][0]["speaker"] == "说话人1"
    assert got["todos"][0]["due"] == "2026-11-20" and "128" not in _vis(got)
    plain = {"a": "普通产品", "b": "一盒 128 块"}
    assert await biz_llm.scrub(plain, names=set(NAMES)) == plain
    # context 只参与判定：纪要里没写品名、转写里写了 → 纪要也抹
    got = await biz_llm.scrub({"summary": "客户问价，报价 128 块"}, names=set(NAMES), context=["管制品A 怎么卖"])
    assert "128" not in got["summary"]


@pytest.fixture
def fm_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, names_now: dict):
    from poc_pharma.shared import biz_llm, biz_store, field_crypto
    biz_store.use_memory()
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    field_crypto._reset_for_test()

    async def _notify(*_a: Any, **_k: Any) -> bool:
        return True
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    segs = [{"speaker": "说话人1", "start": 0, "end": 5, "text": "管制品A 你们什么价？"},
            {"speaker": "说话人2", "start": 6, "end": 9, "text": "一盒 128 块，量大可以谈"}]
    mod = types.ModuleType("poc_pharma.shared.diarize")

    async def diarize(audio_path: str, *, enterprise_id: int) -> list[dict[str, Any]]:
        return [dict(s) for s in segs]
    mod.diarize = diarize   # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.diarize", mod)
    import poc_pharma.shared as pkg
    monkeypatch.setattr(pkg, "diarize", mod, raising=False)
    box: dict[str, Any] = {"res": {"title": "沟通", "summary": "客户问价，报价 128 块", "todos": [], "issues": [],
                                   "customer": {"name": "某诊所", "suggest": {"price_sensitivity": "嫌 128 贵"}}}}

    async def _structure(eid: Any, system: str, material: str, **_k: Any) -> dict[str, Any]:
        box["material"] = material
        return box["res"]
    monkeypatch.setattr(biz_llm, "structure", _structure)
    monkeypatch.delenv("FF_FACE_MEETING", raising=False)
    p = tmp_path / "rec.m4a"
    p.write_bytes(b"x")
    yield {"path": str(p), "store": biz_store.store(), "box": box, "names": names_now}
    biz_store.use_postgres()
    sys.modules.pop("poc_pharma.shared.diarize", None)


_SALES = {"user_id": 5, "enterprise_id": 7, "role": "sales", "account": "li", "name": "小李", "open_id": ""}


def _vis(x: Any) -> str:
    """转文字查「价格数字没留下」前先去掉 *_at 时间字段——时间的微秒部分会偶然含 99 / 128（CI 偶发红：summarized_at「…
    25.002998」）。"""
    def _strip(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: _strip(w) for k, w in v.items() if not str(k).endswith("_at")}
        if isinstance(v, list):
            return [_strip(w) for w in v]
        return v
    return str(_strip(x))


async def test_xa红1_面谈转写一问一答_落库与纪要都不留价(fm_env: dict) -> None:
    from poc_pharma.shared import face_meeting as fm
    did = await fm_env["store"].insert(fm.KIND, 7, {"names": {}}, status="processing", owner_uid=5)
    await fm.process(7, 5, did, fm_env["path"])
    doc = await fm.get_for(_SALES, did)
    full = fm.view(doc, full=True)
    assert full["status"] == "ready", full
    assert "128" not in _vis(doc["data"]), "转写第 2 段「一盒 128 块」与纪要「报价 128 块」都不许原样落库"
    assert full["segments"][1]["speaker"] == "说话人2" and "量大可以谈" in full["segments"][1]["text"]


async def test_xa红1_详情与重新整理读出时按此刻名单再跑(fm_env: dict) -> None:
    from poc_pharma import face_meeting_api as api
    from poc_pharma.shared import face_meeting as fm
    # 落库那一刻名单里还没有「新管制品」→ 原样落库（模拟名单后来加了品名 / 修复前落的库）
    fm_env["names"]["v"] = {"管制品A"}
    did = await fm_env["store"].insert(fm.KIND, 7, {"names": {}}, status="processing", owner_uid=5)
    fm_env["box"]["res"] = {"title": "新管制品 沟通", "summary": "新管制品 一盒 99 块", "todos": [], "issues": []}

    async def diarize(audio_path: str, *, enterprise_id: int) -> list[dict[str, Any]]:
        return [{"speaker": "说话人1", "start": 0, "end": 3, "text": "新管制品 什么价"},
                {"speaker": "说话人2", "start": 4, "end": 6, "text": "一盒 99 块"}]
    sys.modules["poc_pharma.shared.diarize"].diarize = diarize   # type: ignore[attr-defined]
    await fm.process(7, 5, did, fm_env["path"])
    assert "99" in str((await fm.get_for(_SALES, did))["data"]), "前提：落库那一刻没命中"
    fm_env["names"]["v"] = {"管制品A", "新管制品"}               # 名单此刻加了品名
    got = await api.get_meeting(did, user=_SALES)
    assert "99" not in _vis(got["segments"]) and "99" not in _vis(got["notes"]) and "99" not in got["summary"], got
    lst = await api.list_meetings(user=_SALES)
    assert "99" not in _vis(lst["items"]), lst
    ren = await fm.rename_speakers(_SALES, did, {"说话人1": "我"})
    assert "99" not in _vis(ren["segments"])
    # 重新整理：库里那份按此刻名单再抹并写回；交模型的材料也已抹过
    fm_env["box"]["res"] = {"title": "沟通", "summary": "报价 99 块", "todos": [], "issues": []}
    assert await fm.summarize(7, 5, did)
    assert "99" not in fm_env["box"]["material"] and "99" not in _vis((await fm.get_for(_SALES, did))["data"])


async def test_xa红1_客户资料建议与面谈一起判(fm_env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import face_meeting as fm
    did = await fm_env["store"].insert(fm.KIND, 7, {"names": {}}, status="processing", owner_uid=5)
    await fm.process(7, 5, did, fm_env["path"])
    seen: dict[str, Any] = {}

    async def _card(user: Any, action: str, params: dict, title: str, lines: list) -> dict:
        seen.update(params)
        return {"id": "c1"}
    monkeypatch.setattr(sa, "propose_card", _card)
    await fm.propose_profile(_SALES, did, "某诊所", {"price_sensitivity": "觉得 128 偏贵"})
    assert "128" not in _vis(seen["fields"]), "面谈谈的是受管制品：建议里的价格数字也不许进客户资料"


# ═══════════════ xa 写回台账：内部价格列放宽 + 用到价格数据只许老板确认 ═══════════════
def test_xa黄4_内部价格列放宽_出厂日期等非价格列照写() -> None:
    from poc_pharma.shared import compute_ledger as cl
    cols = ["产品", "出厂单价", "出厂含税价", "出廠價", "工厂价", "厂价", "ex-works", "EXW", "供货价", "结算价", "拿货价",
            "采购单价", "harga kilang", "出厂日期", "进货量", "批发价", "数量"]
    kept, rows, dropped = cl.drop_internal(cols, [list(range(len(cols)))])
    assert kept == ["产品", "出厂日期", "进货量", "批发价", "数量"], kept
    assert len(dropped) == len(cols) - 5 and rows == [[0, 13, 14, 15, 16]]





_BOSS = {"user_id": 7, "enterprise_id": 1, "role": "boss", "name": "老王", "account": "u7"}
_MGR = {"user_id": 8, "enterprise_id": 1, "role": "manager", "name": "李经理", "account": "u8"}


def test_xa黄4_用到价格数据_经理不弹卡_老板弹卡且真写前再核(led: dict) -> None:
    import asyncio
    import json

    from poc_pharma.shared import compute_ledger as cl
    gt = {"columns": ["产品", "批发价", "数量"], "rows": [["维C", 12.0, 5]], "fmt": "xlsx"}
    msg = asyncio.run(cl.propose(_MGR, "dash:1:8:main", "价格汇总", gt, 0, price_inputs=True))
    assert "老板本人" in msg and "sysact:turn:dash:1:8:main" not in led["r"].lists
    # 没用到价格数据：经理照旧能弹卡（逐字不变）
    asyncio.run(cl.propose(_MGR, "dash:1:7:main", "销量汇总", gt, 0))
    # 老板：弹卡、快照记下「用到价格数据」；快照被经理拿去确认 → 拒（兜修复前的旧卡与绕路）
    msg = asyncio.run(cl.propose(_BOSS, "dash:1:7:main", "价格汇总", gt, 0, price_inputs=True))
    card = _card(led["r"])
    snap = json.loads(led["r"].kv[f"compute:ledger:{card['params']['snap']}"])
    assert snap.get("price_inputs") is True
    snap["uid"] = 8
    led["r"].kv["compute:ledger:mgrsnap12345"] = json.dumps(snap, ensure_ascii=False)
    res = asyncio.run(cl.write(_MGR, {"snap": "mgrsnap12345", "name": "价格汇总"}))
    assert res["ok"] is False and "老板本人" in res["error"]
    res = asyncio.run(cl.write(_BOSS, card["params"]))
    assert res["ok"]


def test_xa黄4_主流程_live_prices_经理写回不弹卡(pipeline: dict, led: dict, env: dict,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import json

    from poc_pharma import compute_api as ca
    from poc_pharma.shared import compute_datasets as cds
    from poc_pharma.tests.unit.test_compute_sandbox_1107 import _live, _res

    async def _build(name: str, eid: Any) -> dict[str, Any]:
        return {"dataset": name, "as_of": "x", "rows": [{"product_id": "P2", "wholesale_price": 5.0}], "rx_hidden": 0}
    monkeypatch.setattr(cds, "build", _build)
    _live(env, "dash:1:8:main")
    tb = json.dumps({"kind": "table", "fmt": "xlsx", "columns": ["产品", "批发价"], "rows": [["维C", 5.0]],
                     "ledger": {"name": "价格汇总"}}, ensure_ascii=False).encode()
    pipeline["result"] = _res("ok", [({"name": "汇总.table.json", "kind": "table", "size": len(tb)}, tb)])
    out = asyncio.run(ca.run_compute(ca._Body(chat_id="dash:1:8:main", agent="cockpit", code="import lucia\nprint(1)",
                                              purpose="写回", inputs=["live:prices"])))
    assert out["ok"], out
    assert [f["name"] for f in out["files"]] == ["汇总.xlsx"] and any("老板本人" in n for n in out["notes"]), out
    assert "sysact:turn:dash:1:8:main" not in led["r"].lists


# ═══════════════ xa 「我的计算记录」列表：用途对非老板清洗 ═══════════════
@pytest.fixture
def mine_runs(monkeypatch: pytest.MonkeyPatch, names_now: dict):
    import asyncio

    from cryptography.fernet import Fernet

    from poc_pharma.shared import compute_runs as cr
    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    be = cr.MemBackend()
    monkeypatch.setattr(cr, "_backend", be)
    rows = (("管制品A 单价 128 元那批", False), ("管制品A\n一盒 96 块", False), ("汇总这批 77 盒的毛利", True),
            ("普通品 汇总 30 盒", False))
    for i, (purpose, rx) in enumerate(rows):
        asyncio.run(be.insert(cr.make_row(run_id=cr.new_run_id(), eid=1, uid=9, agent="cockpit", conv_hash=f"h{i}",
                                          status="ok", purpose=purpose, code="print(1)", code_sha256="x", inputs=[],
                                          outputs={}, static_hits=[], rx_context=rx, names_available=True, res={})))
    yield names_now
    field_crypto._reset_for_test()


def test_xa黄5_我的计算记录_非老板用途清洗_老板原样(mine_runs: dict) -> None:
    import asyncio

    from poc_pharma import compute_lib_api as api
    got = asyncio.run(api.compute_runs_mine(50, {"user_id": 9, "role": "sales", "enterprise_id": 1}))
    ps = sorted(x["purpose"] for x in got["items"])
    joined = "\n".join(ps)
    assert "128" not in joined and "96" not in joined, ps          # 品名与价格在不同行也抹
    assert "77" not in joined, "这次计算涉及受管制品（rx 标记）：用途里的数字也抹"
    assert "普通品 汇总 30 盒" in ps, "没涉及受管制品的照常"
    boss = asyncio.run(api.compute_runs_mine(50, {"user_id": 9, "role": "boss", "enterprise_id": 1}))
    assert any("128" in x["purpose"] for x in boss["items"])
    mine_runs["v"] = None                                          # 名单读不到 → 从严
    got = asyncio.run(api.compute_runs_mine(50, {"user_id": 9, "role": "manager", "enterprise_id": 1}))
    assert not any(ch.isdigit() for x in got["items"] for ch in x["purpose"])


# ═══════════════ xa 表格还原：文件名 + 表格外页面文字一起判 ═══════════════


def _xlsx_vals(raw: bytes) -> str:
    import io

    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(raw))
    return "\n".join(str(c.value) for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None)


async def test_xa黄6_文件名写受管制品_表格里规格价格_整表按受管制藏(engines: dict) -> None:
    from poc_pharma.shared import table_restore as tr
    engines["text"] = ("<table><tr><td>规格</td><td>价格</td><td>图片</td></tr>"
                       "<tr><td>10mg</td><td>128</td><td></td></tr>"
                       "<tr><td>20mg</td><td>230</td><td>x</td></tr></table>")
    engines["names"] = {"管制品A"}
    r = await tr.restore("管制品A价格表 128元.jpg", _png(_table_image()), eid=1)
    assert r["ok"] and r["rx"] is True and r["pictures"] == 0, r
    vals = _xlsx_vals(r["xlsx"])
    assert "128" not in vals and "230" not in vals and "10mg" in vals, vals
    assert "128" not in r["summary"] and "230" not in r["summary"] and "10mg" in r["summary"]
    assert "128" not in r["name"], "文件名里直接写的价格也不进输出文件名"


async def test_xa黄6_表格外页面标题写受管制品_转置表钱类行也藏_没钱类表头纯数字藏(engines: dict) -> None:
    from poc_pharma.shared import table_restore as tr
    engines["names"] = {"管制品A"}
    engines["text"] = ("管制品A 二〇二六年报价\n<table><tr><td>项目</td><td>华东</td><td>华南</td></tr>"
                       "<tr><td>单价</td><td>128</td><td>126</td></tr>"
                       "<tr><td>数量</td><td>3</td><td>4</td></tr></table>")
    r = await tr.restore("scan.png", _png(_table_image()), eid=1)
    vals = _xlsx_vals(r["xlsx"])
    assert "128" not in vals and "126" not in vals, "钱类行（单价）在整份命中时也藏"
    engines["text"] = ("页脚：管制品A\n<table><tr><td>a</td><td>b</td></tr><tr><td>10mg</td><td>99</td></tr></table>")
    r = await tr.restore("scan.png", _png(_table_image()), eid=1)
    assert "99" not in _xlsx_vals(r["xlsx"]), "认不出钱类列时第 2 列起的纯数字都藏"


async def test_xa黄6_没命中_与原来一样(engines: dict) -> None:
    from poc_pharma.shared import table_restore as tr
    engines["names"] = {"管制品A"}
    engines["text"] = ("普通品报价\n<table><tr><td>规格</td><td>价格</td><td>图片</td></tr>"
                       "<tr><td>10mg</td><td>128</td><td></td></tr><tr><td>20mg</td><td>230</td><td>x</td></tr></table>")
    r = await tr.restore("普通品价格表.jpg", _png(_table_image()), eid=1)
    assert r["hidden"] == 0 and "128" in _xlsx_vals(r["xlsx"]) and "128" in r["summary"] and r["pictures"] == 1
    assert r["name"] == "普通品价格表_还原.xlsx"


# ═══════════════ xa 手写：整份宽名单判 + 抹价格写法与裸数字 + 给同事的结果带受管制标记 ═══════════════
@pytest.fixture
def hw_eng(monkeypatch: pytest.MonkeyPatch, names_now: dict):
    from poc_pharma.shared import doc_vision
    st: dict[str, Any] = {"hand": {"ok": True, "lines": [{"text": "管制品A", "unsure": False},
                                                          {"text": "一盒 128，10mg 规格", "unsure": False}]},
                          "ocr": "管制品A\n一盒 128，10mg 规格"}

    async def _true(*_a: Any, **_k: Any) -> bool:
        return True

    async def _false(*_a: Any, **_k: Any) -> bool:
        return False

    async def _post(path: str, body: dict[str, Any], **kw: Any) -> Any:
        return st["hand"]

    async def _task(_img: Any, task: str) -> str:
        return st["ocr"]
    monkeypatch.setattr(doc_vision, "local_ready", _true)
    monkeypatch.setattr(doc_vision, "cloud_allowed", _false)
    monkeypatch.setattr(doc_vision, "kbv_post", _post)
    monkeypatch.setattr(doc_vision, "local_task", _task)
    monkeypatch.setattr(doc_vision, "billing_ok", _true)
    st["names"] = names_now
    return st


async def test_xa黄7_手写_品名与价格分两行_价格裸数字都抹_规格保留(hw_eng: dict) -> None:
    from poc_pharma.shared import handwriting as hw
    r = await hw.read("白板.jpg", _png(_table_image()), eid=1)
    assert r["ok"] and r["rx"] is True
    assert "128" not in r["text"] and "10mg" in r["text"] and PH in r["text"], r["text"]
    assert "128" not in _vis(r["lines"])
    hw_eng["names"]["v"] = None                     # 名单读不到 → 从严
    hw_eng["hand"] = {"ok": True, "lines": [{"text": "普通品 一盒 66", "unsure": False}]}
    hw_eng["ocr"] = "普通品 一盒 66"
    r = await hw.read("白板.jpg", _png(_table_image()), eid=1)
    assert "66" not in r["text"] and r["rx"] is True
    hw_eng["names"]["v"] = set(NAMES)               # 没命中 → 原样、不带标记
    r = await hw.read("白板.jpg", _png(_table_image()), eid=1)
    assert "66" in r["text"] and r["rx"] is False


async def test_xa黄7_手写_文件名写受管制品也算_给同事的结果带受管制标记(hw_eng: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.doc_api as api
    from poc_pharma.shared import handwriting as hw
    hw_eng["hand"] = {"ok": True, "lines": [{"text": "一盒 128", "unsure": False}]}
    hw_eng["ocr"] = "一盒 128"
    r = await hw.read("管制品A 报价.jpg", _png(_table_image()), eid=1)
    assert "128" not in r["text"] and r["rx"] is True

    async def _resolve(_u: Any, _r: str) -> tuple[str, bytes]:
        return "管制品A 报价.jpg", _png(_table_image())
    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    monkeypatch.setattr(api, "resolve_upload", _resolve)
    out = await api.run_action({"user_id": 1, "enterprise_id": 1, "role": "boss", "conv": "c"}, "handwriting",
                               "upload:latest")
    assert out["ok"] and out.get("is_prescription") is True and "128" not in out["summary"], out


# ═══════════════ xa 单据只走云端：退云前认出的整页字并进价格红线判定 ═══════════════


async def test_xa黄8_只走云端_退云前认出的品名并进价格红线_金额不进台账(gate: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import doc_fields as df
    from poc_pharma.shared import doc_vision as dv
    from poc_pharma.tests.unit.test_r2_doc_cloud_gate import _png as png0

    async def _cloud_extract(img: Any, doc_type: str) -> Any:
        return {"fields": {"seller_name": "甲公司", "total": "¥1280.00"}, "unsure": []}
    monkeypatch.setattr(df, "_cloud_extract", _cloud_extract)
    gate["local"], gate["tess"], gate["names"] = False, "发票 管制品A 10盒", {"管制品A"}
    r = await df.extract("票.png", png0(), "invoice", eid=1)
    assert r["ok"] and r["engine"] == "cloud", r
    total = next(f for f in r["result"]["fields"] if f["key"] == "total")
    assert "1280" not in _vis(total["value"]) and r["result"].get("rx_hit") is True, total
    # 对照：整页字里没有受管制名 → 金额照常
    gate["tess"] = "普通发票"
    r = await df.extract("票.png", png0(), "invoice", eid=1)
    total = next(f for f in r["result"]["fields"] if f["key"] == "total")
    assert "1280" in str(total["value"])
    # cloud_ok 照旧只回能不能上云
    assert await dv.cloud_ok(1, [], ocr_text="普通") is True


# ═══════════════ xa 邮件发出前与短信同一判定 ═══════════════
async def test_xa黄9_人改的草稿_受管制品加裸数字_确认卡标拦_发送拒(mail_env: Any) -> None:
    from fastapi import HTTPException

    from poc_pharma.channels import email_api
    mid = await _drafted(mail_env)
    await email_api.email_edit(mid, email_api.EmailDraftBody(draft="安眠宁片 128/盒，欢迎订购"), MGR)
    p = await email_api.email_preview(mid, MGR)
    assert p["rx_blocked"] is True
    with pytest.raises(HTTPException) as ei:
        await email_api.email_send(mid, email_api.EmailSendBody(token=p["token"]), MGR)
    assert ei.value.status_code == 409 and ei.value.detail == email_api.MSG["rx_blocked"]
    assert not mail_env.rec["sent"], "没发出去"
    # 改稿去掉数字 → 能发；普通品带价照常
    await email_api.email_edit(mid, email_api.EmailDraftBody(draft="安眠宁片 的价格请联系同事确认"), MGR)
    p = await email_api.email_preview(mid, MGR)
    assert p["rx_blocked"] is False
    assert (await email_api.email_send(mid, email_api.EmailSendBody(token=p["token"]), MGR))["status"] == "sent"


async def test_xa黄9_名单读不到_一律不能发(mail_env: Any) -> None:
    from fastapi import HTTPException

    from poc_pharma.channels import email_api

    async def _none() -> None:
        return None
    mail_env.mp.setattr(g, "restricted_names", _none)
    mid = await _drafted(mail_env)
    p = await email_api.email_preview(mid, MGR)
    assert p["rx_blocked"] is True
    with pytest.raises(HTTPException):
        await email_api.email_send(mid, email_api.EmailSendBody(token=p["token"]), MGR)
    assert not mail_env.rec["sent"]


def test_xa黄9_前端确认卡显示拦截并禁用发送_文案三语() -> None:
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[3] / "frontend" / "src"
    src = (root / "EmailInbox.tsx").read_text(encoding="utf-8")
    msg = "邮件里出现了受管制品类和价格（或数字），不能发送，请把数字删掉或改稿后再发"
    assert "card.rx_blocked" in src and f't("{msg}")' in src and "disabled={busy || card.rx_blocked}" in src
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        assert f'"{msg}":' in (root / f).read_text(encoding="utf-8")
    from poc_pharma.channels import email_api
    assert email_api.MSG["rx_blocked"] == msg


# ═══════════════ xa 图表还原 9~12 个系列：不抛错、每个还原出来的系列都过价格红线 ═══════════════
async def test_xa黄10_十个系列_不抛错_只还原前八个_都过价格红线(eng: dict) -> None:
    from poc_pharma.shared import chart_restore as cr
    eng["names"] = {"管制品A"}
    eng["raw"] = {"ok": True, "chart_type": "bar", "title": "各品单价", "unit": "元", "labeled": True,
                  "x_labels": ["管制品A", "维C"],
                  "series": [{"name": f"{m}月单价", "values": [100 + m, 10 + m]} for m in range(1, 11)]}
    eng["ocr"] = " ".join(str(v) for m in range(1, 11) for v in (100 + m, 10 + m))
    r = await cr.restore("图.png", _png(_table_image()), eid=1)
    assert r["ok"] and r["charts"] == 1, r
    assert any("只还原了前 8 个" in n for n in r["notes"]), r["notes"]
    for m in range(1, 11):
        assert str(100 + m) not in r["summary"], (m, r["summary"])        # 受管制品那一列：一个都不出
    assert "11" in r["summary"] and "18" in r["summary"] and "19" not in r["summary"]    # 普通品前 8 个系列照常、后 2 个不还原
    spec = cr.normalize(eng["raw"])
    assert spec is not None and len(spec["series"]) == 8 and spec["series_dropped"] == 2


# ═══════════════ xa 计算报告：品名只在摘要、价格在某节正文 ═══════════════
def test_xa黄11_摘要写品名_某节正文写裸价_两种成品都不出价(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.tests.unit.test_fix1374_r1_compute import _report, _texts
    rep = _report({"title": "月度分析", "summary": "本期重点：管制品A",
                   "sections": [{"heading": "价格", "text": "一盒 128 块，规格 10mg"},
                                {"heading": "说明", "text": "环比 3%"}]}, NAMES, monkeypatch)
    assert len(rep["files"]) == 2
    for txt in _texts(rep):
        assert "128" not in txt and "3%" not in txt, txt
        assert "10mg" in txt and "管制品A" in txt          # 规格与品名照常，只藏数字
    # 品名只在某一节（不在标题 / 摘要）→ 照旧按节判：别的节普通品的裸数量照常
    rep = _report({"sections": [{"heading": "管制品A", "text": "库存 3"}, {"heading": "维C", "text": "销量 77"}]},
                  NAMES, monkeypatch)
    for txt in _texts(rep):
        assert "库存 3" not in txt and "77" in txt
