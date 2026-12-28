# ruff: noqa: N802
"""统一 CRM 模型 + 七家适配器（HubSpot / Salesforce / Zoho / Pipedrive / Dynamics 365 / 纷享销客 / 销售易）——行为锁。零真
网络：channels.base._TRANSPORT 换成 httpx.MockTransport，对方响应全是按官方文档形状写的替身。

覆盖：统一模型（金额 Decimal 字符串 / 日期 / 阶段归一 / 编号白名单 / 手机号邮箱规范与打码）· 每家：读五类（或只读三类）→ 统一记录 +
关联 + 翻页游标 + 增量参数 + 客户自定义字段原样保留 · 写跟进 / 建任务 / 改商机的请求形状（各家官方字段）· 只读的两家与 Dynamics 改阶段
一律拒 · 429 按 Retry-After 退避重试 · 余量头见底先放慢 · 弃用头 / 410 / 「版本不支持」码 → 平台改接口信号 · Salesforce 额度九成就停 ·
翻页链接跨主机一律拒（令牌不带去别处）。
"""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from poc_pharma.channels import base
from poc_pharma.shared import crm_adapters as ca
from poc_pharma.shared import crm_model as cm


class Net:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.routes: list[tuple[str, str, Any]] = []

    def on(self, method: str, frag: str, resp: Any) -> None:
        """resp: (status, body) / (status, body, headers) / 可调用(call)->那些 / 列表（依次回）。"""
        self.routes.insert(0, (method, frag, resp))

    async def handler(self, req: httpx.Request) -> httpx.Response:
        raw = await req.aread()
        call: dict[str, Any] = {"method": req.method, "url": str(req.url), "host": req.url.host, "path": req.url.path,
                                "params": dict(req.url.params), "headers": dict(req.headers), "raw": raw}
        ct = req.headers.get("content-type", "")
        if "json" in ct and raw:
            call["json"] = json.loads(raw)
        elif raw:
            from urllib.parse import parse_qs
            call["form"] = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        self.calls.append(call)
        for m, frag, resp in self.routes:
            if m == req.method and frag in str(req.url):
                r = resp
                if isinstance(r, list):
                    r = r.pop(0) if len(r) > 1 else r[0]
                if callable(r):
                    r = r(call)
                st, body = r[0], r[1]
                hdrs = r[2] if len(r) > 2 else {}
                return httpx.Response(st, json=body, headers=hdrs) if body is not None else httpx.Response(st, headers=hdrs)
        return httpx.Response(404, json={"error": "no route"})


@pytest.fixture()
def net(monkeypatch: pytest.MonkeyPatch) -> Net:
    n = Net()
    monkeypatch.setattr(base, "_TRANSPORT", httpx.MockTransport(n.handler))
    slept: list[float] = []

    async def _nosleep(s: float) -> None:
        slept.append(s)
    monkeypatch.setattr(ca, "_sleep", _nosleep)
    n.slept = slept  # type: ignore[attr-defined]
    return n


def C(p: str, base_url: str = "", **extra: Any) -> ca.Conn:
    return ca.Conn(p, "TOKEN-xyz", base_url, dict(extra))


# ── 统一模型 ──────────────────────────────────────────────────────────────────
def test_统一模型_金额日期阶段编号与个人信息() -> None:
    assert cm.amount_str("1,288.5") == "1288.50" and cm.amount_str(12) == "12.00" and cm.amount_str("abc") is None
    assert cm.amount_str(True) is None and cm.amount_str("NaN") is None
    assert cm.date_str("2026-11-30T08:00:00Z") == "2026-11-30" and cm.date_str("nope") == ""
    assert cm.to_ts("2026-11-16T08:00:00.000+0000") == cm.to_ts("2026-11-16T08:00:00Z")
    assert cm.to_ts(1763280000000) == 1763280000.0
    assert cm.stage_state("Closed Won") == "won" and cm.stage_state("closedlost") == "lost"
    assert cm.stage_state("Negotiation") == "open" and cm.stage_state("") == "unknown"
    assert cm.stage_state("x", won=False, closed=True) == "lost"
    assert cm.ext_id("006ABC") == "006ABC" and cm.ext_id("../etc") == "" and cm.ext_id("a b") == ""
    assert cm.canon_phone("138 0013 8000") == "8613800138000" and cm.canon_phone("12") == ""
    assert cm.mask_phone("+86 138-0013-8000") == "861****8000" and cm.mask_email("Wang.Li@Acme.com") == "w***@acme.com"
    assert cm.record("deal", "../x", "n") is None and cm.record("weird", "1", "n") is None
    rec = cm.deal("D1", "大单", stage="Closed Won", amount="1000", close_date="2026-12-01T00:00:00Z", company_id="C1")
    assert rec and rec["fields"]["stage_state"] == "won" and rec["fields"]["amount"] == "1000.00"
    assert rec["refs"] == {"company": "C1"} and rec["custom"] == {}


def test_自定义字段_原样保留_截长_键名白名单() -> None:
    raw = {"Region__c": "华南", "Score__c": 88, "Tags__c": ["a", "b"], "Empty__c": "", "bad key": "x",
           "Long__c": "长" * 900}
    got = cm.custom_of(raw, ["Region__c", "Score__c", "Tags__c", "Empty__c", "bad key", "Long__c", "Missing__c"])
    assert got["Region__c"] == "华南" and got["Score__c"] == "88" and got["Tags__c"] == '["a","b"]'
    assert "Empty__c" not in got and "bad key" not in got and len(got["Long__c"]) == cm.CUSTOM_VALUE_MAX
    many = {f"F{i}__c": str(i) for i in range(80)}
    assert len(cm.custom_of(many, list(many))) == cm.CUSTOM_MAX
    assert cm.with_custom(None, raw, ["Region__c"]) is None


def test_七家都有适配器_国内两家只读() -> None:
    assert set(ca.ADAPTERS) == set(cm.PROVIDERS)
    assert ca.ADAPTERS["fxiaoke"].writes == frozenset() and ca.ADAPTERS["xiaoshouyi"].writes == frozenset()
    assert ca.ADAPTERS["fxiaoke"].reads == ("company", "contact", "deal")
    for p in ("hubspot", "salesforce", "zoho", "pipedrive", "dynamics"):
        assert ca.ADAPTERS[p].writes == frozenset(cm.WRITE_ACTIONS) and ca.ADAPTERS[p].reads == cm.KINDS
    assert ca.ADAPTERS["dynamics"].deal_stage_writable is False


# ── HubSpot ──────────────────────────────────────────────────────────────────
async def test_hubspot_全量列表_增量搜索_关联_阶段名_自定义属性(net: Net) -> None:
    hs = ca.HubSpot()
    c = C("hubspot", "https://api.hubapi.com", stage_map={"appointmentscheduled": "已约见"},
          custom_fields={"deal": ["region_x"]})
    net.on("GET", "/crm/v3/objects/deals", (200, {"results": [{
        "id": "901", "updatedAt": "2026-11-15T10:00:00Z",
        "properties": {"dealname": "华康续约", "dealstage": "appointmentscheduled", "amount": "128000",
                       "closedate": "2026-12-31T00:00:00Z", "region_x": "华南"},
        "associations": {"companies": {"results": [{"id": "501"}]}, "contacts": {"results": [{"id": "601"}]}}}],
        "paging": {"next": {"after": "NEXT1"}}}))
    recs, nxt = await hs.fetch(c, "deal", None, None)
    assert nxt == "NEXT1" and recs[0]["fields"]["stage"] == "已约见" and recs[0]["fields"]["stage_id"] == "appointmentscheduled"
    assert recs[0]["refs"] == {"company": "501", "contact": "601"} and recs[0]["custom"] == {"region_x": "华南"}
    q = net.calls[-1]["params"]
    assert "region_x" in q["properties"] and q["associations"] == "companies,contacts"
    assert net.calls[-1]["headers"]["authorization"] == "Bearer TOKEN-xyz"
    net.on("POST", "/crm/v3/objects/contacts/search", (200, {"results": [{
        "id": "601", "properties": {"firstname": "立", "lastname": "王", "email": "w@x.com", "mobilephone": "13800138000",
                                    "jobtitle": "采购"}}]}))
    recs, nxt = await hs.fetch(c, "contact", 1763200000.0, None)
    body = net.calls[-1]["json"]
    assert body["filterGroups"][0]["filters"][0] == {"propertyName": "lastmodifieddate", "operator": "GTE",
                                                     "value": "1763200000000"}
    assert recs[0]["pii"] == {"email": "w@x.com", "phone": "13800138000"} and nxt is None


async def test_hubspot_活动四种对象依次翻_游标(net: Net) -> None:
    hs = ca.HubSpot()
    net.on("GET", "/crm/v3/objects/notes", (200, {"results": [{"id": "1", "properties": {
        "hs_note_body": "<p>客户要<b>样品</b></p>", "hs_timestamp": "2026-11-10T00:00:00Z"}}]}))
    recs, nxt = await hs.fetch(C("hubspot"), "activity", None, None)
    assert recs[0]["fields"]["type"] == "note" and recs[0]["fields"]["body"] == "客户要样品" and nxt == "1:"
    net.on("GET", "/crm/v3/objects/calls", (200, {"results": []}))
    _, nxt = await hs.fetch(C("hubspot"), "activity", None, nxt)
    assert nxt == "2:"


async def test_hubspot_写跟进_建任务_改商机_官方字段与关联编号(net: Net) -> None:
    hs = ca.HubSpot()
    net.on("POST", "/crm/v3/objects/calls", (201, {"id": "C77"}))
    ext = await hs.write(C("hubspot"), "log_activity", {"type": "call", "subject": "回访", "body": "确认采购",
                                                         "at": 1763280000, "refs": {"company": "501", "deal": "901"}})
    j = net.calls[-1]["json"]
    assert ext == "C77" and j["properties"]["hs_call_title"] == "回访" and j["properties"]["hs_call_status"] == "COMPLETED"
    ids = sorted(a["types"][0]["associationTypeId"] for a in j["associations"])
    assert ids == [182, 206]
    net.on("POST", "/crm/v3/objects/tasks", (201, {"id": "T1"}))
    await hs.write(C("hubspot"), "create_task", {"subject": "寄样", "due": "2026-11-30", "refs": {"contact": "601"}})
    j = net.calls[-1]["json"]
    assert j["properties"]["hs_timestamp"] == "2026-11-30T09:00:00Z" and j["properties"]["hs_task_status"] == "NOT_STARTED"
    assert j["associations"][0]["types"][0]["associationTypeId"] == 204
    net.on("PATCH", "/crm/v3/objects/deals/901", (200, {"id": "901"}))
    await hs.write(C("hubspot"), "update_deal", {"deal_id": "901", "stage_value": "closedwon", "amount": "150000.00"})
    assert net.calls[-1]["json"] == {"properties": {"dealstage": "closedwon", "amount": "150000.00"}}
    with pytest.raises(ca.CrmError):
        await hs.write(C("hubspot"), "update_deal", {"deal_id": "901"})


async def test_hubspot_自定义属性_元数据只取客户自己加的(net: Net) -> None:
    net.on("GET", "/crm/v3/properties/companies", (200, {"results": [
        {"name": "name", "hubspotDefined": True}, {"name": "my_tier", "hubspotDefined": False},
        {"name": "bad name", "hubspotDefined": False}, {"name": "x_score"}]}))
    assert await ca.HubSpot().custom_fields(C("hubspot"), "company") == ["my_tier", "x_score"]
    assert await ca.HubSpot().custom_fields(C("hubspot"), "activity") == []


# ── Salesforce ───────────────────────────────────────────────────────────────
async def test_salesforce_SOQL_增量_翻页_自定义字段_额度九成停(net: Net, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SALESFORCE_API_VERSION", raising=False)
    sf = ca.Salesforce()
    c = C("salesforce", "https://acme.my.salesforce.com", custom_fields={"deal": ["Region__c", "Bad;Drop"]})
    net.on("GET", "/services/data/v62.0/query", (200, {"records": [{
        "Id": "006000000000001AAA", "Name": "大单", "StageName": "Closed Won", "Amount": 5000, "IsWon": True,
        "IsClosed": True, "AccountId": "001000000000001AAA", "CloseDate": "2026-12-01", "Region__c": "华东",
        "LastModifiedDate": "2026-11-15T08:00:00.000+0000"}], "nextRecordsUrl": "/services/data/v62.0/query/01gX-2000"},
        {"Sforce-Limit-Info": "api-usage=10/15000"}))
    recs, nxt = await sf.fetch(c, "deal", 1763200000.0, None)
    q = net.calls[-1]["params"]["q"]
    assert "FROM Opportunity WHERE LastModifiedDate > 2025-" in q or "LastModifiedDate > 20" in q
    assert "Region__c" in q and "Bad;Drop" not in q
    assert recs[0]["fields"]["stage_state"] == "won" and recs[0]["custom"] == {"Region__c": "华东"}
    assert nxt == "/services/data/v62.0/query/01gX-2000"
    with pytest.raises(ca.CrmError):
        await sf.fetch(c, "deal", None, "https://evil.test/x")
    net.on("GET", "/services/data/v62.0/query", (200, {"records": []}, {"Sforce-Limit-Info": "api-usage=14000/15000"}))
    with pytest.raises(ca.CrmError) as e:
        await sf.fetch(c, "company", None, None)
    assert e.value.kind == "rate"


async def test_salesforce_写任务_事件_改商机(net: Net) -> None:
    sf = ca.Salesforce()
    c = C("salesforce", "https://acme.my.salesforce.com")
    net.on("POST", "/sobjects/Task", (201, {"id": "00T000000000001AAA", "success": True}))
    await sf.write(c, "log_activity", {"type": "call", "subject": "回访", "body": "b", "at": 1763280000,
                                       "refs": {"contact": "003000000000001AAA", "deal": "006000000000001AAA"}})
    j = net.calls[-1]["json"]
    assert j["TaskSubtype"] == "Call" and j["Status"] == "Completed" and j["WhoId"].startswith("003")
    assert j["WhatId"].startswith("006")
    net.on("POST", "/sobjects/Event", (201, {"id": "00U000000000001AAA"}))
    await sf.write(c, "log_activity", {"type": "meeting", "subject": "拜访", "refs": {"company": "001000000000001AAA"}})
    assert net.calls[-1]["json"]["DurationInMinutes"] == 30
    net.on("PATCH", "/sobjects/Opportunity/006000000000001AAA", (204, None))
    await sf.write(c, "update_deal", {"deal_id": "006000000000001AAA", "stage": "Negotiation", "close_date": "2026-12-20"})
    assert net.calls[-1]["json"] == {"StageName": "Negotiation", "CloseDate": "2026-12-20"}


# ── Zoho / Pipedrive / Dynamics ──────────────────────────────────────────────
async def test_zoho_字段必填_改过才取_翻页记号_写备注挂父记录(net: Net) -> None:
    z = ca.Zoho()
    c = C("zoho", "https://www.zohoapis.eu", custom_fields={"company": ["Tier_X"]})
    net.on("GET", "/crm/v8/Accounts", (200, {"data": [{"id": "6001", "Account_Name": "Acme", "Website": "https://acme.eu/x",
                                                        "Owner": {"name": "Lee"}, "Tier_X": "A"}],
                                              "info": {"more_records": True, "next_page_token": "PT2"}}))
    recs, nxt = await z.fetch(c, "company", 1763200000.0, None)
    call = net.calls[-1]
    assert "Tier_X" in call["params"]["fields"] and call["headers"]["if-modified-since"].startswith("20")
    assert call["headers"]["authorization"] == "Zoho-oauthtoken TOKEN-xyz"
    assert recs[0]["fields"]["domain"] == "acme.eu" and recs[0]["custom"] == {"Tier_X": "A"} and nxt == "PT2"
    net.on("GET", "/crm/v8/Deals", (204, None))
    assert await z.fetch(c, "deal", 1.0, None) == ([], None)
    with pytest.raises(ca.CrmError):        # 备注必须挂在某条记录上
        await z.write(c, "log_activity", {"type": "note", "body": "x", "refs": {}})
    net.on("POST", "/crm/v8/Notes", (201, {"data": [{"code": "SUCCESS", "details": {"id": "N1"}}]}))
    assert await z.write(c, "log_activity", {"type": "note", "subject": "s", "body": "x", "refs": {"deal": "7001"}}) == "N1"
    assert net.calls[-1]["json"]["data"][0]["Parent_Id"] == {"module": {"api_name": "Deals"}, "id": "7001"}
    net.on("PUT", "/crm/v8/Deals/7001", (200, {"data": [{"code": "INVALID_DATA", "details": {}}]}))
    with pytest.raises(ca.CrmError):
        await z.write(c, "update_deal", {"deal_id": "7001", "stage": "Won"})


async def test_pipedrive_最近改动增量_自定义字段是40位键_写活动(net: Net) -> None:
    pd = ca.Pipedrive()
    c = C("pipedrive", "https://acme.pipedrive.com", stage_map={"3": "Proposal"})
    hexk = "a" * 40
    net.on("GET", "/api/v1/recents", (200, {"success": True, "data": [
        {"item": "deal", "id": 9, "data": {"id": 9, "title": "PD 大单", "status": "open", "stage_id": 3, "value": 99,
                                           "currency": "MYR", "org_id": {"value": 5, "name": "Acme"}, hexk: "VIP",
                                           "update_time": "2026-11-15 08:00:00"}}],
        "additional_data": {"pagination": {"more_items_in_collection": False}}}))
    recs, nxt = await pd.fetch(c, "deal", 1763200000.0, None)
    assert net.calls[-1]["params"]["items"] == "deal" and " " in net.calls[-1]["params"]["since_timestamp"]
    assert recs[0]["fields"]["stage"] == "Proposal" and recs[0]["refs"] == {"company": "5"} and recs[0]["custom"] == {hexk: "VIP"}
    assert recs[0]["updated_at"] == cm.to_ts("2026-11-15T08:00:00Z") and nxt is None
    net.on("POST", "/api/v1/activities", (201, {"success": True, "data": {"id": 31}}))
    await pd.write(c, "log_activity", {"type": "call", "subject": "回访", "refs": {"deal": "9", "company": "5"}})
    j = net.calls[-1]["json"]
    assert j["done"] == 1 and j["type"] == "call" and j["deal_id"] == 9 and j["org_id"] == 5
    with pytest.raises(ca.CrmError):
        await pd.write(c, "log_activity", {"type": "note", "body": "x", "refs": {}})


async def test_dynamics_查询注解_翻页同主机_改阶段不支持(net: Net) -> None:
    d = ca.Dynamics()
    c = C("dynamics", "https://acme.crm5.dynamics.com")
    net.on("GET", "/api/data/v9.2/tasks", (200, {"value": [{
        "activityid": "aaaaaaaa-1111-2222-3333-444444444444", "subject": "寄样", "statecode": 0,
        "_regardingobjectid_value": "bbbbbbbb-1111-2222-3333-444444444444",
        "_regardingobjectid_value@Microsoft.Dynamics.CRM.lookuplogicalname": "opportunity",
        "modifiedon": "2026-11-15T00:00:00Z"}],
        "@odata.nextLink": "https://acme.crm5.dynamics.com/api/data/v9.2/tasks?$skiptoken=x"}))
    recs, nxt = await d.fetch(c, "task", 1763200000.0, None)
    assert recs[0]["refs"] == {"deal": "bbbbbbbb-1111-2222-3333-444444444444"} and nxt and nxt.startswith("https://acme")
    assert "modifiedon gt" in net.calls[-1]["params"]["$filter"]
    assert "lookuplogicalname" in net.calls[-1]["headers"]["prefer"]
    with pytest.raises(ca.CrmError):
        await d.fetch(c, "task", None, "https://evil.example.com/api/data/v9.2/tasks?x")
    with pytest.raises(ca.CrmError) as e:
        await d.write(c, "update_deal", {"deal_id": "bbbbbbbb-1111-2222-3333-444444444444", "stage": "Close"})
    assert e.value.kind == "unsupported"
    net.on("POST", "/api/data/v9.2/phonecalls", (204, None, {
        "OData-EntityId": "https://acme.crm5.dynamics.com/api/data/v9.2/phonecalls(cccccccc-1111-2222-3333-444444444444)"}))
    ext = await d.write(c, "log_activity", {"type": "call", "subject": "回访",
                                            "refs": {"deal": "bbbbbbbb-1111-2222-3333-444444444444"}})
    assert ext == "cccccccc-1111-2222-3333-444444444444"
    assert net.calls[-1]["json"]["regardingobjectid_opportunity_phonecall@odata.bind"] == \
        "/opportunities(bbbbbbbb-1111-2222-3333-444444444444)"


# ── 国内两家（客户自建应用·只读）────────────────────────────────────────────────
async def test_纷享销客_换企业凭证_查询_只读(net: Net) -> None:
    fx = ca.Fxiaoke()
    net.on("POST", "/cgi/corpAccessToken/get/V2", (200, {"errorCode": 0, "corpAccessToken": "CAT", "corpId": "CORP1",
                                                         "expiresIn": 7200}))
    tok, corp, exp = await fx.token({"app_id": "a", "app_secret": "s", "permanent_code": "p"}, fx.DEFAULT_BASE)
    assert (tok, corp, exp) == ("CAT", "CORP1", 7200) and net.calls[-1]["json"]["permanentCode"] == "p"
    net.on("POST", "/cgi/crm/v2/data/query", (200, {"errorCode": 0, "data": {"dataList": [
        {"_id": "X1", "name": "纷享客户", "owner": ["u1"], "region__c": "西南"}]}}))
    recs, nxt = await fx.fetch(ca.Conn("fxiaoke", "CAT", fx.DEFAULT_BASE, {"corp_id": "CORP1", "open_user_id": "FSUID"}),
                               "company", None, None)
    j = net.calls[-1]["json"]
    assert j["corpId"] == "CORP1" and j["currentOpenUserId"] == "FSUID" and j["data"]["dataObjectApiName"] == "AccountObj"
    assert recs[0]["name"] == "纷享客户" and recs[0]["custom"] == {"region__c": "西南"} and nxt is None
    with pytest.raises(ca.CrmError):
        await fx.write(ca.Conn("fxiaoke", "CAT", fx.DEFAULT_BASE), "log_activity", {})
    net.on("POST", "/cgi/corpAccessToken/get/V2", (200, {"errorCode": 20016}))
    with pytest.raises(ca.CrmError) as e:
        await fx.token({}, fx.DEFAULT_BASE)
    assert e.value.kind == "auth"


async def test_销售易_密码模式换令牌_xoql查询(net: Net) -> None:
    x = ca.Xiaoshouyi()
    net.on("POST", "/auc/oauth2/token", (200, {"access_token": "XAT"}))
    assert (await x.token({"client_id": "c", "client_secret": "s", "username": "u", "password": "p"}))[0] == "XAT"
    assert net.calls[-1]["form"]["grant_type"] == "password"
    net.on("POST", "/rest/data/v2.0/query/xoql", (200, {"code": "200", "data": {"records": [
        {"id": 1, "opportunityName": "易单", "money": 300, "customItem1__c": "Y"}]}}))
    recs, _ = await x.fetch(ca.Conn("xiaoshouyi", "XAT", x.DEFAULT_BASE), "deal", 1763200000.0, None)
    assert "updatedAt >" in net.calls[-1]["form"]["xoql"] and recs[0]["fields"]["amount"] == "300.00"
    assert recs[0]["custom"] == {"customItem1__c": "Y"}


# ── 限流 / 平台改接口 ──────────────────────────────────────────────────────────
async def test_429按RetryAfter退避重试_用尽才算限流_余量见底放慢(net: Net) -> None:
    hs = ca.HubSpot()
    net.on("GET", "/crm/v3/objects/companies", [(429, {"category": "RATE_LIMITS"}, {"Retry-After": "7"}),
                                               (200, {"results": []}, {"X-HubSpot-RateLimit-Remaining": "2"})])
    assert await hs.fetch(C("hubspot"), "company", None, None) == ([], None)
    assert net.slept == [7.0, 1.0]                                  # type: ignore[attr-defined]
    net.on("GET", "/crm/v3/objects/contacts", (429, {}, {"Retry-After": "999"}))
    with pytest.raises(ca.CrmError) as e:
        await hs.fetch(C("hubspot"), "contact", None, None)
    assert e.value.kind == "rate" and max(net.slept) == ca.RETRY_WAIT_MAX   # type: ignore[attr-defined]
    assert len([c for c in net.calls if "contacts" in c["path"]]) == ca.RETRY_429 + 1


async def test_弃用头_410_版本不支持码_都收集成平台改接口信号(net: Net) -> None:
    notices: list[dict[str, str]] = []
    tok = ca.API_NOTICES.set(notices)
    try:
        net.on("GET", "/crm/v3/objects/companies", (200, {"results": []}, {"Deprecation": "@1767225600",
                                                                          "Sunset": "Fri, 01 Jan 2027 00:00:00 GMT"}))
        await ca.HubSpot().fetch(C("hubspot"), "company", None, None)
        net.on("GET", "/services/data/v62.0/query", (410, [{"errorCode": "UNSUPPORTED_API_VERSION"}]))
        with pytest.raises(ca.CrmError) as e:
            await ca.Salesforce().fetch(C("salesforce", "https://acme.my.salesforce.com"), "company", None, None)
        assert e.value.kind == "gone"
    finally:
        ca.API_NOTICES.reset(tok)
    kinds = [n["kind"] for n in notices]
    assert kinds[0] == "deprecated" and "gone" in kinds and "TOKEN" not in json.dumps(notices)


async def test_401是授权失效_网络异常不带网址(net: Net, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    net.on("GET", "/api/v1/users/me", (401, {"error": "unauthorized"}))
    with pytest.raises(ca.CrmError) as e:
        await ca.Pipedrive().probe(C("pipedrive", "https://acme.pipedrive.com"))
    assert e.value.kind == "auth"

    async def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("https://x.test/?access_token=SECRET", request=req)
    monkeypatch.setattr(base, "_TRANSPORT", httpx.MockTransport(boom))
    with pytest.raises(ca.CrmError) as e:
        await ca.HubSpot().probe(C("hubspot"))
    assert e.value.kind == "network" and "SECRET" not in capsys.readouterr().out
