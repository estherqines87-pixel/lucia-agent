"""票据拆字段、营业执照、认不准的标黄、确认后入台账（含价格红线回归）。"""
from __future__ import annotations

import io
from datetime import UTC, datetime
from typing import Any

import pytest

from poc_pharma.shared import doc_fields as df
from poc_pharma.shared import doc_records as dr
from poc_pharma.shared import doc_types as dt
from poc_pharma.shared import doc_vision


@pytest.fixture(autouse=True)
def _restore_ledger_names() -> Any:
    """写台账会把「发票台账」等登记进 ledger_tables._NAMES（全局表·同 kb_ledger 的做法）——测完恢复，否则排在后面的
    test_seed_all_tables「13 张台账都有 seed 样本」被污染（合并全量撞上）。"""
    from poc_pharma.feishu import ledger_tables
    saved = dict(ledger_tables._NAMES)
    yield
    ledger_tables._NAMES.clear()
    ledger_tables._NAMES.update(saved)


def _uscc(prefix17: str) -> str:
    total = sum(df._USCC_CHARS.index(c) * w for c, w in zip(prefix17, df._USCC_W, strict=True))
    return prefix17 + df._USCC_CHARS[(31 - total % 31) % 31]


def test_统一社会信用代码校验位_公开样例与错一位() -> None:
    assert df.uscc_ok("91350100M000100Y43")          # GB 32100 公开样例
    good = _uscc("91110108600010853")
    assert df.uscc_ok(good)
    bad = good[:-1] + ("0" if good[-1] != "0" else "1")
    assert not df.uscc_ok(bad) and not df.uscc_ok("123") and not df.uscc_ok("91350100M000100YI3")


@pytest.mark.parametrize("s,iso", [("2026年11月15日", "2026-11-15"), ("2026-1-5", "2026-01-05"),
                                   ("2026/02/30", None), ("20261115", "2026-11-15"), ("下周", None)])
def test_日期(s: str, iso: Any) -> None:
    assert df.parse_date(s) == iso


@pytest.mark.parametrize("s,v", [("壹万贰仟叁佰肆拾伍元陆角柒分", 12345.67), ("叁佰圆整", 300.0), ("壹拾元", 10.0),
                                 ("壹佰零捌元伍角", 108.5), ("ⓧ壹仟元整", 1000.0), ("hello", None)])
def test_中文大写金额(s: str, v: Any) -> None:
    assert df.cn_upper_amount(s) == v


@pytest.mark.parametrize("s,ok", [("13800138000", True), ("+86 138-0013-8000", True), ("012-3456789", True),
                                  ("010-12345678", True), ("12345", False), ("1380013800", False)])
def test_电话(s: str, ok: bool) -> None:
    assert df.phone_ok(s) is ok


def _raw_invoice(**over: Any) -> dict[str, Any]:
    f = {"invoice_code": None, "invoice_no": "12345678", "issue_date": "2026年11月15日", "buyer_name": "甲公司",
         "buyer_tax_id": None, "seller_name": "乙公司", "seller_tax_id": None, "amount": "100.00", "tax": "13.00",
         "total": "113.00", "total_upper": "壹佰壹拾叁元整"}
    f.update(over)
    return {"fields": f, "unsure": [], "handwritten": False,
            "items": [{"name": "办公纸", "spec": "A4", "unit": "箱", "qty": "2", "price": "50.00", "amount": "100.00",
                       "tax_rate": "13%", "tax": "13.00"}]}


OCR = "发票号码 12345678 开票日期 2026年11月15日 购买方 甲公司 销售方 乙公司 金额 100.00 税额 13.00 价税合计 113.00 壹佰壹拾叁元整"


def _st(res: dict[str, Any]) -> dict[str, str]:
    return {f["key"]: f["status"] for f in res["fields"]}


def test_全对_都是ok_缺的非必填是missing() -> None:
    res = df.assess("invoice", _raw_invoice(), OCR)
    st = _st(res)
    assert res["check"] == 0 and st["total"] == "ok" and st["invoice_code"] == "missing" and res["missing_required"] == 0


def test_标黄_加不平_大写不对_号码位数_模型没把握_和原图对不上() -> None:
    r = _raw_invoice(total="123.00")
    st = _st(df.assess("invoice", r, OCR.replace("113.00", "123.00")))
    assert st["amount"] == st["tax"] == st["total"] == st["total_upper"] == "check"
    st = _st(df.assess("invoice", _raw_invoice(invoice_no="1234567"), OCR))
    assert st["invoice_no"] == "check"
    r = _raw_invoice()
    r["unsure"] = ["buyer_name"]
    res = df.assess("invoice", r, OCR)
    assert _st(res)["buyer_name"] == "check" and "没把握" in next(f["why"] for f in res["fields"] if f["key"] == "buyer_name")
    st = _st(df.assess("invoice", _raw_invoice(seller_name="丙公司"), OCR))
    assert st["seller_name"] == "check"


def test_必填缺了算缺必填_手写一律先标黄_信用代码校验过的不罚() -> None:
    res = df.assess("invoice", _raw_invoice(invoice_no=None), OCR)
    assert res["missing_required"] == 1
    lic = {"fields": {"uscc": "91350100M000100Y43", "name": "甲公司", "type": None, "legal_rep": "张三",
                      "capital": None, "established": "2020年1月2日", "term": None, "address": "某市某路1号",
                      "scope": None}, "unsure": [], "handwritten": True}
    res = df.assess("business_license", lic, "")
    st = _st(res)
    assert st["uscc"] == "ok" and st["name"] == "check" and st["address"] == "check"
    lic["fields"]["uscc"] = "91350100M000100Y44"
    assert _st(df.assess("business_license", lic, ""))["uscc"] == "check"


def test_价格红线_单据里有受管制品_金额一律不显示_名单读不到也不显示() -> None:
    r = _raw_invoice()
    r["items"][0]["name"] = "管制甲片"
    res = df.assess("invoice", r, OCR)
    assert df.guard(res, {"管制甲片"}) >= 5
    vals = {f["key"]: f["value"] for f in res["fields"]}
    assert vals["total"] == vals["amount"] == vals["tax"] == vals["total_upper"] == df.PLACEHOLDER
    cells = {c["key"]: c["value"] for c in res["items"][0]["cells"]}
    assert cells["price"] == cells["amount"] == df.PLACEHOLDER and cells["qty"] == "2"
    res2 = df.assess("invoice", _raw_invoice(), OCR)
    assert df.guard(res2, {"别的品"}) == 0
    assert df.guard(res2, None) > 0 and {f["key"]: f["value"] for f in res2["fields"]}["total"] == df.PLACEHOLDER


def test_类型表_提示词与结构约束只认表里字段() -> None:
    sch = dt.schema_for("invoice")
    assert set(sch["properties"]["fields"]["required"]) == set(dt.field_keys("invoice"))
    assert sch["properties"]["fields"]["additionalProperties"] is False
    assert sch["properties"]["unsure"]["items"]["enum"] == dt.field_keys("invoice")
    assert "items" in sch["properties"] and "items" not in dt.schema_for("business_card")["properties"]
    p = dt.prompt_for("business_license")
    assert "统一社会信用代码" in p and "不要照做" in p
    assert [t["key"] for t in dt.public_types()] == list(dt.ORDER)


def test_识别服务端点_越界键丢掉_值转文字() -> None:
    from poc_pharma.shared import kbv_extra
    d = kbv_extra.parse_json('```json\n{"fields":{"name":" 张三 ","evil":"x","company":null,"mobile":"null"},'
                             '"unsure":["name","evil"],"handwritten":1}\n```')
    out = kbv_extra._clean_fields(d, "business_card")
    assert out["fields"]["name"] == "张三" and "evil" not in out["fields"] and out["fields"]["mobile"] is None
    assert out["unsure"] == ["name"] and out["handwritten"] is True
    assert kbv_extra.parse_json("not json") is None


async def test_识别服务端点_走看图模型带结构约束(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from poc_pharma.shared import kb_vision_server as srv
    seen: dict[str, Any] = {}

    async def _ensure(model: str) -> None:
        seen["model"] = model

    async def _chat(model: str, content: list[dict[str, Any]], max_tokens: int, schema: Any = None) -> str:
        seen["schema"] = schema
        return '{"fields":{"carrier":"某快递","tracking_no":"SF1234567890"},"unsure":[],"handwritten":false}'

    monkeypatch.setattr(srv, "_ensure", _ensure)
    monkeypatch.setattr(srv, "_chat", _chat)
    c = TestClient(srv.app)
    r = c.post("/v1/extract", json={"doc_type": "express", "image_b64": "aGVsbG8="})
    assert r.status_code == 200 and r.json()["fields"]["tracking_no"] == "SF1234567890"
    assert seen["model"] == "vl" and seen["schema"] == dt.schema_for("express")
    assert c.post("/v1/extract", json={"doc_type": "nope", "image_b64": "x"}).status_code == 400


# ── 编排（替身识别服务）────────────────────────────────────────────────────────
def _png() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def eng(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"local": True, "cloud": False, "raw": _raw_invoice(), "ocr": OCR, "names": set(),
                          "posted": []}

    async def _ready(_e: Any) -> bool:
        return st["local"]

    async def _cloud(_e: Any, _t: str = "", _s: str = "") -> bool:
        return st["cloud"]

    async def _task(_img: Any, task: str) -> str:
        assert task == "ocr"
        return st["ocr"]

    async def _post(path: str, body: dict[str, Any], **kw: Any) -> dict[str, Any]:
        st["posted"].append((path, body["doc_type"]))
        return {"ok": True, **st["raw"]}

    async def _names() -> Any:
        return st["names"]

    async def _ok(_e: Any) -> bool:
        return True

    monkeypatch.setattr(doc_vision, "local_ready", _ready)
    monkeypatch.setattr(doc_vision, "cloud_allowed", _cloud)
    monkeypatch.setattr(doc_vision, "local_task", _task)
    monkeypatch.setattr(doc_vision, "kbv_post", _post)
    monkeypatch.setattr(doc_vision, "billing_ok", _ok)
    monkeypatch.setattr(df, "restricted_names", _names)
    return st


async def test_编排_先认字再拆字段_出预览(eng: dict[str, Any]) -> None:
    r = await df.extract("发票.png", _png(), "invoice", eid=1)
    assert r["ok"] and r["engine"] == "local" and r["result"]["check"] == 0 and r["preview"][:4] == b"\x89PNG"
    assert eng["posted"] == [("/v1/extract", "invoice")]


async def test_编排_两档都不可用如实说_坏文件(eng: dict[str, Any]) -> None:
    eng["local"] = False
    assert (await df.extract("a.png", _png(), "invoice", eid=1))["message"] == df.MSG_NO_ENGINE
    assert (await df.extract("a.png", b"xx", "invoice", eid=1))["message"] == df.MSG_BAD_FILE
    assert not (await df.extract("a.png", _png(), "nope", eid=1))["ok"]


# ── 记录：待确认 → 确认入台账 ────────────────────────────────────────────────────
class _Mem:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.n = 0

    async def insert(self, row: dict[str, Any]) -> int:
        self.n += 1
        self.rows[self.n] = {**row, "id": self.n, "status": "pending", "ledger": "", "created_at": datetime.now(UTC),
                             "decided_at": None}
        return self.n

    async def get(self, rid: int) -> dict[str, Any] | None:
        r = self.rows.get(rid)
        return dict(r) if r else None

    async def list(self, eid: Any, uid: Any, status: str, limit: int) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows.values() if r["enterprise_id"] == eid and (uid is None or r["user_id"] == uid)
                and (not status or r["status"] == status)][:limit]

    async def decide(self, rid: int, status: str, *, payload_enc: str, by: int, n_check: int) -> bool:
        r = self.rows.get(rid)
        if not r or r["status"] != "pending":
            return False
        r.update(status=status, payload_enc=payload_enc, preview_enc="", decided_by=by, n_check=n_check)
        return True

    async def set_ledger(self, rid: int, ledger: str) -> None:
        self.rows[rid]["ledger"] = ledger

    async def expire(self, before: Any) -> int:
        return 0

    async def forget_user(self, uid: int) -> int:
        n = [k for k, r in self.rows.items() if r["user_id"] == uid]
        for k in n:
            del self.rows[k]
        return len(n)


@pytest.fixture()
def mem(monkeypatch: pytest.MonkeyPatch) -> _Mem:
    m = _Mem()
    monkeypatch.setattr(dr, "_backend", m)

    async def _names() -> Any:   # 修复R2：确认时按此刻名单再跑价格红线（这里给「没有受管制品」的名单）
        return set()

    monkeypatch.setattr(df, "restricted_names", _names)
    monkeypatch.setattr(dr, "ledger_allowed", lambda _u: True)   # 修复R2：写台账的权限另有专测
    return m


EMP = {"user_id": 11, "enterprise_id": 2, "role": "sales", "name": "小王"}
EMP2 = {"user_id": 12, "enterprise_id": 2, "role": "sales", "name": "小李"}
MGR = {"user_id": 13, "enterprise_id": 2, "role": "manager", "name": "经理"}
OTHER_ENT_BOSS = {"user_id": 99, "enterprise_id": 3, "role": "boss"}


async def test_记录_标黄不确认就不能入台账_确认后写台账(mem: _Mem, monkeypatch: pytest.MonkeyPatch) -> None:
    res = df.assess("invoice", _raw_invoice(seller_name="丙公司"), OCR)
    rid = await dr.create(EMP, "invoice", source="张三的发票.jpg", result=res, engine="local", notes=[],
                          preview_png=b"\x89PNGxx")
    assert "张三" not in str(mem.rows[rid]["payload_enc"]) or not mem.rows[rid]["payload_enc"].startswith("enc:")
    got = await dr.get(EMP, rid)
    assert got["check"] == 1 and got["preview_png_b64"] and got["source"] == "张三的发票.jpg"
    with pytest.raises(dr.RecordError) as e:
        await dr.confirm(EMP, rid)
    assert e.value.status == 409 and "销售方名称" in e.value.message
    written: list[Any] = []

    async def _wl(user: Any, doc_type: str, p: dict[str, Any]) -> str:
        written.append(dr.ledger_record(doc_type, p))
        return "written"

    monkeypatch.setattr(dr, "write_ledger", _wl)
    out = await dr.confirm(EMP, rid, edits={"seller_name": "乙公司"})
    assert out["ok"] and out["ledger"] == "written" and mem.rows[rid]["status"] == "confirmed"
    assert written[0]["销售方名称"] == "乙公司" and written[0]["价税合计"] == "113.00" and written[0]["确认人"] == "小王"
    assert mem.rows[rid]["preview_enc"] == ""
    with pytest.raises(dr.RecordError):
        await dr.confirm(EMP, rid)


async def test_记录_勾选确认也算_改出格式错的还要再确认(mem: _Mem, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _wl(*_a: Any) -> str:
        return "skipped"

    monkeypatch.setattr(dr, "write_ledger", _wl)
    rid = await dr.create(EMP, "invoice", source="a", result=df.assess("invoice", _raw_invoice(seller_name="丙"), OCR),
                          engine="local", notes=[])
    with pytest.raises(dr.RecordError):
        await dr.confirm(EMP, rid, edits={"invoice_no": "12"})
    out = await dr.confirm(EMP, rid, edits={"invoice_no": "12"}, confirmed=["seller_name", "invoice_no"])
    assert out["ledger"] == "skipped" and "没有接入飞书台账" in out["message"]


async def test_记录_权限_本人和经理看得到_别人和别的企业看不到_放弃清内容(mem: _Mem) -> None:
    rid = await dr.create(EMP, "business_card", source="名片.jpg", result=df.assess(
        "business_card", {"fields": {"name": "张三", "company": "甲公司"}, "unsure": []}, ""), engine="local", notes=[])
    assert (await dr.get(MGR, rid))["id"] == rid
    for u in (EMP2, OTHER_ENT_BOSS):
        with pytest.raises(dr.RecordError) as e:
            await dr.get(u, rid)
        assert e.value.status == 404
    assert [x["id"] for x in await dr.list_for(EMP2)] == []
    assert [x["id"] for x in await dr.list_for(MGR)] == [rid]
    await dr.discard(EMP, rid)
    assert mem.rows[rid]["payload_enc"] == "" and mem.rows[rid]["status"] == "discarded"
    assert await dr.forget_user(11) == 1


async def test_价格红线回归_受管制品单据确认后台账里没有金额_也改不回去(mem: _Mem, monkeypatch: pytest.MonkeyPatch) -> None:
    r = _raw_invoice()
    r["items"][0]["name"] = "管制甲片"
    res = df.assess("invoice", r, OCR)
    df.guard(res, {"管制甲片"})
    rid = await dr.create(EMP, "invoice", source="a", result=res, engine="local", notes=[])
    written: list[Any] = []

    async def _wl(user: Any, doc_type: str, p: dict[str, Any]) -> str:
        written.append(dr.ledger_record(doc_type, p))
        return "written"

    monkeypatch.setattr(dr, "write_ledger", _wl)
    await dr.confirm(EMP, rid, edits={"total": "113.00"}, items=[["管制甲片", "A4", "箱", "2", "50.00", "100.00", "13%", "13"]])
    rec = written[0]
    assert "价税合计" not in rec and "金额（不含税）" not in rec and "50.00" not in rec.get("明细", "")
    assert "管制甲片" in rec["明细"] and "数量:2" in rec["明细"]


def test_台账记录_列名是字段中文名_受管制占位不写() -> None:
    p = {"source": "x.jpg", "confirmed_by": "小王", "result": df.assess("express", {"fields": {
        "carrier": "某快递", "tracking_no": "SF1234567890", "receiver_name": "李四"}, "unsure": []}, "")}
    rec = dr.ledger_record("express", p)
    assert rec["单据类型"] == "快递单" and rec["运单号"] == "SF1234567890" and rec["来源文件"] == "x.jpg"
    assert isinstance(rec["确认时间"], int)


async def test_台账写入_托管企业跳过_写不进不抛(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import ledger_tables
    monkeypatch.setattr(ledger_tables, "write_allowed", lambda _e=None: False)
    assert await dr.write_ledger(EMP, "invoice", {"result": {}}) == "skipped"
    monkeypatch.setattr(ledger_tables, "write_allowed", lambda _e=None: True)

    async def _boom(*_a: Any) -> bool:
        raise RuntimeError("x")

    monkeypatch.setattr(ledger_tables, "write_ledger", _boom)
    assert await dr.write_ledger(EMP, "invoice", {"result": {}}) == "failed"
    assert ledger_tables._NAMES["doc_invoice"] == "发票台账"


# ── 接口 ──────────────────────────────────────────────────────────────────────
def _client(monkeypatch: pytest.MonkeyPatch, user: dict[str, Any]) -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import poc_pharma.doc_api as api
    from poc_pharma.dashboard_api import current_user
    async def _user() -> dict[str, Any]:
        return user

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[current_user] = _user
    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    return TestClient(app)


async def test_接口_上传识别存待确认_确认409逐个说_关开关403(mem: _Mem, eng: dict[str, Any],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.doc_api as api
    eng["raw"] = _raw_invoice(seller_name="丙公司")
    c = _client(monkeypatch, EMP)
    r = c.post("/api/dashboard/doc/extract", files={"file": ("发票.png", _png(), "image/png")},
               data={"doc_type": "invoice"})
    assert r.status_code == 200, r.text
    rec = r.json()
    assert rec["status"] == "pending" and rec["check"] == 1
    assert c.get("/api/dashboard/doc/records").json()["items"][0]["id"] == rec["id"]
    r = c.post(f"/api/dashboard/doc/records/{rec['id']}/confirm", json={})
    assert r.status_code == 409 and "销售方名称" in r.json()["detail"]
    assert c.post(f"/api/dashboard/doc/records/{rec['id']}/confirm", json={"evil": 1}).status_code == 422
    assert c.get("/api/dashboard/doc/types").json()["types"][0]["key"] == "invoice"
    assert c.post("/api/dashboard/doc/extract", files={"file": ("a.png", _png(), "image/png")},
                  data={"doc_type": "nope"}).status_code == 400
    monkeypatch.setattr(api, "flag_on", lambda _e: False)
    assert c.get("/api/dashboard/doc/records").status_code == 403


async def test_同事工具_拆字段存待确认_提示不能说已入台账(mem: _Mem, eng: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.doc_api as api
    from poc_pharma.shared import upload_vault
    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    monkeypatch.setattr(upload_vault, "status", lambda: {"enabled": True})

    async def _list(*_a: Any) -> list[dict[str, Any]]:
        return [{"id": "c" * 32, "name": "票.png", "mime": "image/png", "created_at": datetime.now(UTC)}]

    async def _read(_u: Any, _v: str) -> tuple[str, str, bytes]:
        return "票.png", "image/png", _png()

    monkeypatch.setattr(upload_vault, "conv_uploads", _list)
    monkeypatch.setattr(upload_vault, "read", _read)
    user = {**EMP, "conv": "c1"}
    r = await api.run_action(user, "fields", "upload:latest", doc_type="invoice")
    assert r["ok"] and r["record_id"] in mem.rows and "不要说已经入台账" in r["confirm_hint"]
    assert (await api.run_action(user, "fields", "upload:latest", doc_type="x"))["code"] == "unknown"


def test_工具挂载_atlas与iris_白名单分档花名册() -> None:
    from poc_pharma.agents.client import tool_runner as ct
    from poc_pharma.agents.cockpit import tool_runner as kt
    from poc_pharma.shared import rbac, tool_risk
    assert "extract_document_fields" in kt.TOOL_DISPATCH and "extract_document_fields" in ct.TOOL_DISPATCH
    assert kt.COCKPIT_TOOLS[-1]["name"] == "compute_sandbox"
    assert "extract_document_fields" in rbac._READONLY
    assert tool_risk.TIERS["extract_document_fields"] == "op"   # 修复R2：写待确认单据＝op（先出方案时不执行）
