"""短信渠道（阿里云短信·只按审核过的模板发·营销短信有退订 / 夜间不发 / 退订名单跳过）。

覆盖：阿里云 RPC 签名算法 / 手机号规范化与指纹（不存明文）/ 模板登记（营销模板没退订字样不收）/ 没配凭证或关着 → 未开通（不调外部）/
确认卡令牌（换内容 / 过期不认）/ Nova 风控命中先审批不发 / **价格红线回归：短信原文出现受管制品名 + 价格直接拒发** /
营销只老板、只在白天、退订名单跳过 / 每号每天与每企业每天上限 / 失败分类 / 上行退订（令牌校验·回复 R 进名单）/ 号码不进日志 / 三保险 DDL。
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from fastapi import HTTPException

from poc_pharma.channels import sms_api
from poc_pharma.shared import sms
from poc_pharma.tests.unit._b6_fakes import env as env  # noqa: PLC0414 - 夹具按名字注入

CFG = {"ALIYUN_SMS_ACCESS_KEY_ID": "LTAIkey", "ALIYUN_SMS_ACCESS_KEY_SECRET": "secret123", "SMS_SIGN_NAME": "阿克米"}
TPLS = [{"code": "SMS_100001", "kind": "notify", "name": "发货通知", "params": ["name", "order"],
         "text": "${name}您好，您的订单${order}已发货。"},
        {"code": "SMS_200002", "kind": "marketing", "name": "新品上架", "params": ["item"],
         "text": "新品${item}上架，欢迎选购，拒收请回复R"},
        {"code": "SMS_300003", "kind": "marketing", "name": "没写退订", "params": [], "text": "全场八折"}]
BOSS = {"role": "boss", "account": "boss@acme", "user_id": 1}
MGR = {"role": "manager", "account": "li@acme", "user_id": 2}


class OptConn:
    def __init__(self) -> None:
        self.rows: set[tuple[int, str]] = set()

    async def execute(self, sql: str, *a: Any) -> str:
        if sql.startswith("INSERT INTO sms_optout"):
            self.rows.add((a[1], a[0]))
        elif sql.startswith("DELETE FROM sms_optout"):
            self.rows.discard((a[0], a[1]))
        return "OK"

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        return [{"phone_hash": h} for (e, h) in self.rows if e == a[0] and h in a[1]]

    async def fetchval(self, sql: str, *a: Any) -> int:
        return len([1 for (e, _h) in self.rows if e == a[0]])


@pytest.fixture()
def s(env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma.channels import base
    from poc_pharma.shared import approval_gate, compute_guard, tenant
    from poc_pharma.tests.unit._b6_fakes import FakeRedisH
    for k in (*CFG, "SMS_TEMPLATES", "FF_SMS", "SMS_UPLINK_TOKEN", "SMS_PER_PHONE_DAY", "SMS_DAILY_CAP"):
        monkeypatch.delenv(k, raising=False)
    env.use(CFG, {"SMS_TEMPLATES": json.dumps(TPLS, ensure_ascii=False)})
    sms._daily.clear()
    monkeypatch.setitem(base._redis_box, "r", FakeRedisH())      # 每天上限 / 令牌用过 记进缓存库

    async def _names() -> set[str]:                               # 宽名单：默认只有品类名
        return {"处方药"}
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    monkeypatch.setattr(sms, "_DDL_DONE", True)
    conn = OptConn()

    @asynccontextmanager
    async def gc() -> Any:
        yield conn
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", gc)
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def own() -> int:
        return 4
    monkeypatch.setattr(tenant, "own_eid", own)
    rec: dict[str, list[Any]] = {"submit": []}

    async def submit(*a: Any, **k: Any) -> int:
        rec["submit"].append((a, k))
        return 77

    async def consume(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(approval_gate, "submit", submit)
    monkeypatch.setattr(approval_gate, "consume_approved", consume)
    monkeypatch.setattr(sms, "marketing_hours_ok", lambda now=None: True)
    env.net.on("dysmsapi.aliyuncs.com", 200, {"Code": "OK", "BizId": "b1"})
    env.conn, env.rec = conn, rec  # type: ignore[attr-defined]
    return env


def test_rpc_signature_matches_spec() -> None:
    params = {"AccessKeyId": "testid", "Action": "SendSms", "Format": "JSON", "PhoneNumbers": "13800000000",
              "SignName": "阿里云", "SignatureMethod": "HMAC-SHA1", "SignatureNonce": "n1", "SignatureVersion": "1.0",
              "Timestamp": "2026-11-15T00:00:00Z", "Version": "2017-05-25"}
    q = sms.signed_query(params, "testsecret")
    canon = "&".join(f"{quote(k, safe='~')}={quote(v, safe='~')}" for k, v in sorted(params.items()))
    sts = "GET&%2F&" + quote(canon, safe="~")
    want = base64.b64encode(hmac.new(b"testsecret&", sts.encode(), hashlib.sha1).digest()).decode()
    assert parse_qs(q)["Signature"][0] == want and "SignName=%E9%98%BF%E9%87%8C%E4%BA%91" in q


def test_phone_and_templates(s: Any) -> None:
    assert sms.normalize_phone("+86 138-0000-1234") == "13800001234" and sms.normalize_phone("12345") == ""
    assert sms.phone_hash("13800001234") != "13800001234" and len(sms.phone_hash("13800001234")) == 64
    codes = [t["code"] for t in sms.templates()]
    assert codes == ["SMS_100001", "SMS_200002"]                                  # 营销模板没写退订 → 不收
    assert sms.render(sms.templates()[0], {"name": "王先生", "order": "A1"}) == "【阿克米】王先生您好，您的订单A1已发货。"
    assert sms.is_unsubscribe(" R ") and sms.is_unsubscribe("退订") and not sms.is_unsubscribe("好的谢谢")


async def test_not_configured_no_external_calls(s: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMS_SIGN_NAME")
    with pytest.raises(HTTPException) as e:
        await sms_api.sms_preview(sms_api.SmsBody(template_code="SMS_100001", phones=["13800001234"],
                                                  params={"name": "a", "order": "b"}), MGR)
    assert e.value.detail == sms_api.MSG["off"] and not s.net.calls


async def _preview(body: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    return await sms_api.sms_preview(sms_api.SmsBody(**body), user)


async def test_preview_send_notify(s: Any, capsys: pytest.CaptureFixture[str]) -> None:
    body = {"template_code": "SMS_100001", "phones": ["13800001234", "+8613800001234", "13900002222", "bad"],
            "params": {"name": "王先生", "order": "A1"}}
    p = await _preview(body, MGR)
    assert p["count"] == 2 and not p["rx_blocked"] and not p["risk"]["hit"] and "A1" in p["text"]
    r = await sms_api.sms_send(sms_api.SmsSendBody(**body, token=p["token"]), MGR)
    assert r["status"] == "done" and r["sent"] == 2
    urls = [u for (_m, u, _p, _h) in s.net.calls if "dysmsapi" in u]
    q = {k: v[0] for k, v in parse_qs(urlsplit(urls[0]).query).items()}
    assert q["TemplateCode"] == "SMS_100001" and json.loads(q["TemplateParam"]) == {"name": "王先生", "order": "A1"}
    out = capsys.readouterr().out
    assert "13800001234" not in out and "13900002222" not in out                 # 号码不进日志
    changed = {**body, "params": {"name": "王先生", "order": "A2"}}
    with pytest.raises(HTTPException) as e:                                       # 换了内容：旧确认作废
        await sms_api.sms_send(sms_api.SmsSendBody(**changed, token=p["token"]), MGR)
    assert e.value.detail == sms_api.MSG["token_bad"]
    old = sms_api.make_token("x", now=0)
    assert not sms_api.check_token(old, "x")
    with pytest.raises(HTTPException) as e:                                       # 同一张令牌用完作废
        await sms_api.sms_send(sms_api.SmsSendBody(**body, token=p["token"]), MGR)
    assert e.value.detail == sms_api.MSG["token_bad"]


async def test_rx_price_blocks_send(s: Any) -> None:
    """价格红线回归：参数里写了受管制品名 + 价格 → 确认卡标出来，发送直接拒（参数原样给运营商，抹不掉就不发）。"""
    from poc_pharma.shared import compute_guard, kb_tool

    async def names() -> set[str]:
        return {"安眠宁片"}
    s.mp.setattr(kb_tool, "_rx_product_names", names)
    s.mp.setattr(compute_guard, "restricted_names", names)
    body = {"template_code": "SMS_100001", "phones": ["13800001234"], "params": {"name": "安眠宁片", "order": "¥99"}}
    p = await _preview(body, MGR)
    assert p["rx_blocked"]
    with pytest.raises(HTTPException) as e:
        await sms_api.sms_send(sms_api.SmsSendBody(**body, token=p["token"]), MGR)
    assert e.value.detail == sms_api.MSG["rx_blocked"]
    assert not [c for c in s.net.calls if "dysmsapi" in c[1]]


async def test_risk_hit_goes_to_approval(s: Any) -> None:
    body = {"template_code": "SMS_100001", "phones": ["13800001234"], "params": {"name": "王总", "order": "返点5个点"}}
    p = await _preview(body, MGR)
    assert p["risk"]["hit"]
    r = await sms_api.sms_send(sms_api.SmsSendBody(**body, token=p["token"]), MGR)
    assert r["status"] == "approval" and r["ticket"] == 77
    (args, kw), = s.rec["submit"]
    assert args[0].startswith("outbound:sms:") and args[1] == "outbound" and kw["payload"]["kind"] == "sms"
    assert not [c for c in s.net.calls if "dysmsapi" in c[1]]


async def test_marketing_rules(s: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"template_code": "SMS_200002", "phones": ["13800001234", "13900002222"], "params": {"item": "维C片"}}
    with pytest.raises(HTTPException) as e:
        await _preview(body, MGR)
    assert e.value.detail == sms_api.MSG["marketing_boss"]
    await sms_api.sms_optout(sms_api.OptoutBody(phone="13900002222"), BOSS)
    assert ("13900002222" not in str(s.conn.rows))                                # 名单只存指纹
    p = await _preview(body, BOSS)
    assert p["optout_skipped"] == 1
    r = await sms_api.sms_send(sms_api.SmsSendBody(**body, token=p["token"]), BOSS)
    assert r["sent"] == 1 and r["skipped_optout"] == 1
    monkeypatch.setattr(sms, "marketing_hours_ok", lambda now=None: False)
    with pytest.raises(HTTPException) as e:
        await _preview(body, BOSS)
    assert e.value.detail == sms_api.MSG["marketing_hours"]


def test_marketing_hours_real() -> None:
    real = sms.marketing_hours_ok
    assert real(dt.datetime(2026, 11, 15, 10, 0)) and not real(dt.datetime(2026, 11, 15, 22, 0))
    assert not real(dt.datetime(2026, 11, 15, 7, 59))


async def test_caps_and_failures(s: Any) -> None:
    s.use({"SMS_PER_PHONE_DAY": "1"})
    body = {"template_code": "SMS_100001", "phones": ["13800001234"], "params": {"name": "a", "order": "b"}}
    for want_sent in (1, 0):
        p = await _preview(body, MGR)
        r = await sms_api.sms_send(sms_api.SmsSendBody(**body, token=p["token"]), MGR)
        assert r["sent"] == want_sent
    assert r["skipped_cap"] == 1
    s.net.on("dysmsapi.aliyuncs.com", 200, {"Code": "isv.MOBILE_NUMBER_ILLEGAL"})
    body2 = {**body, "phones": ["13700003333"]}
    p = await _preview(body2, MGR)
    r = await sms_api.sms_send(sms_api.SmsSendBody(**body2, token=p["token"]), MGR)
    assert r["failed"] == {"rejected": 1}


def test_uplink_unsubscribe(s: Any) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.router.routes.extend(sms_api.router.routes)
    c = TestClient(app)
    body = json.dumps([{"phone_number": "13800001234", "content": "R"}, {"phone_number": "13900002222", "content": "好的"}])
    assert c.post("/sms/uplink?token=x", content=body).status_code == 404       # 没配令牌 = 没开
    s.use({"SMS_UPLINK_TOKEN": "uplink-tok"})
    assert c.post("/sms/uplink?token=wrong", content=body).status_code == 403
    r = c.post("/sms/uplink?token=uplink-tok", content=body)
    assert r.status_code == 200 and r.json() == {"code": 0, "msg": "ok"}
    assert {h for (_e, h) in s.conn.rows} == {sms.phone_hash("13800001234")}


def test_ddl_three_way() -> None:
    from pathlib import Path

    from poc_pharma.shared import ddl_guard
    root = Path(__file__).resolve().parents[2]

    def norm(sql: str) -> set[str]:
        return {" ".join(x.split()) for x in ddl_guard.split_statements(sql) if "sms_optout" in x}
    want = norm(sms.DDL)
    assert want and want <= norm((root / "db/migrations/0040_sms_optout.sql").read_text(encoding="utf-8"))
    assert want <= norm((root / "db/schema.sql").read_text(encoding="utf-8"))


def test_backend_texts_have_en_ms() -> None:
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _cjk, _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    miss = [m for m in sms_api.MSG.values() if _cjk(m) and (m not in en or m not in ms)]
    assert not miss, miss
