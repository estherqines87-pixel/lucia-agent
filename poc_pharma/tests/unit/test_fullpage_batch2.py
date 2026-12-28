"""②③④⑤——确定性直显 / 分诊 / 报价新客户 / 深研联网。

锁的契约：
② 数据按钮绝不丢给 AI：积分全部流水 / 市场观察直读 / kefu 地址 都有确定性端点，
   字段照脱敏口径（积分流水绝不带 tokens/模型名）；
③ 分诊：花名册 cockpit 必须认领市场调研族；跟进话术按钮点名 Aria（不再让 Iris 踢皮球）；
④ 交付流程：老板填的项目名直落 flow 主体（POST /flows 确定性建流程）+ 人工推进端点；
⑤ 报价单新客户：给名字就出单（ID → 名字唯一命中 → 新客户标准价三级解析），
   价格红线正交（lookup_price 传 None 走基础档、rx_excluded 逻辑一字未动）；
   深研联网 lane：默认关=行为零变化；开=web 材料并入综合、失败静默回落纯本地。
"""
from __future__ import annotations

import inspect

# ── ② 确定性端点存在且口径干净 ──────────────────────────────────────────────

def _dash_src() -> str:
    import poc_pharma.dashboard_api as d
    return inspect.getsource(d)


def test_积分全部流水端点_脱敏口径():
    src = _dash_src()
    assert '"/api/dashboard/points-ledger"' in src
    seg = src[src.index("async def my_points_ledger"):][:1600]
    assert "recent_ledger" in seg           # 复用白名单脱敏账本（reason 白名单·无 tokens/模型）
    assert "tokens" not in seg.replace("绝不带 tokens", "")   # 端点代码不碰原始 token 字段


def test_市场观察直读端点存在():
    src = _dash_src()
    assert '"/api/dashboard/market-watch"' in src
    seg = src[src.index("async def dashboard_market_watch"):][:900]
    assert "list_market_watch" in seg
    assert '{"items": [], "count": 0}' in seg   # 读不到 → 诚实空，不 500


def test_系统状态带kefu地址():
    src = _dash_src()
    seg = src[src.index("async def system_status"):][:4000]   # 多了托管企业分支，窗口放宽
    assert "kefu_url" in seg and "PUBLIC_KEFU_URL" in seg


# ── ③ 分诊路由 ──────────────────────────────────────────────────────────────

def test_花名册_cockpit认领市场调研族():
    import poc_pharma.dashboard_api as d
    roster = d._ROSTER
    for w in ("市场调研", "竞品动态", "机会池"):
        assert w in roster, f"cockpit 必须认领「{w}」（原来没人管→全派给 Iris）"
    # 跟进话术归 Aria（sales 行）——Iris 自己都说这是 Aria 的专长
    sales_seg = roster[roster.index("sales="):roster.index("client=")]
    assert "跟进话术" in sales_seg


def test_快路径关键词含调研族():
    from poc_pharma.feishu.colleague import classify_domain
    assert classify_domain("帮我调研一下吉隆坡的连锁零售超市") == "cockpit"
    assert classify_domain("记一下竞品出新品了") == "cockpit"
    assert classify_domain("机会池里有什么") == "cockpit"


# ── ④ 交付流程确定性 ────────────────────────────────────────────────────────

def test_flows端点_直落主体与人工推进():
    src = _dash_src()
    assert '@router.post("/api/dashboard/flows")' in src
    seg = src[src.index("async def dashboard_flow_start"):][:1200]
    assert "create_flow" in seg and "body.subject" in seg   # 名字直落，不经 AI 转述（Pydantic 化后取法=body.subject）
    assert '@router.post("/api/dashboard/flows/advance")' in src
    seg2 = src[src.index("async def dashboard_flow_advance"):][:900]
    assert "manual_advance" in seg2


# ── ⑤a 报价单新客户 ────────────────────────────────────────────────────────

async def test_报价单_新客户给名字直接出单(monkeypatch, tmp_path):
    from poc_pharma.agents.sales.capabilities import quotation_gen as qg

    async def _no_cust(cid, eid=None):
        return None

    async def _no_cust_by_name(name, limit=5, eid=None):
        return []

    async def _prod(pid, eid=None):
        return {"product_id": pid, "product_name": "维C泡腾片", "spec": "60片", "category": "OTC"}

    async def _price(pid, cid=None, **k):
        assert cid is None, "新客户取价必须传 None（不挂任何协议/VIP 档）"
        return {"applicable_price": 25.0, "is_prescription": False}

    def _pdf(data, path):
        path.write_bytes(b"%PDF fake")

    async def _no_bitable(**k):
        return {}

    monkeypatch.setattr(qg, "fetch_customer_by_id", _no_cust)
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "fetch_customers_by_name", _no_cust_by_name)
    monkeypatch.setattr(qg, "fetch_product_by_id", _prod)
    monkeypatch.setattr(qg, "lookup_price", _price)
    monkeypatch.setattr(qg, "generate_quotation_pdf", _pdf)
    import poc_pharma.agents.sales.capabilities.quotation_to_bitable as qtb
    monkeypatch.setattr(qtb, "record_quotation_to_bitable", _no_bitable)

    r = await qg.generate_quotation("Alex", ["P00102"], [100], output_dir=tmp_path)
    assert "error" not in r, r
    assert r["is_new_customer"] is True
    assert r["customer_name"] == "Alex"
    assert r["total_amount"] == 2500.0
    assert "建档" in r["new_customer_note"]      # 提示走 Iris 建档，而不是卡老板要 ID


async def test_报价单_名字唯一命中挂回老客户(monkeypatch, tmp_path):
    from poc_pharma.agents.sales.capabilities import quotation_gen as qg

    async def _no_cust(cid, eid=None):
        return None

    async def _by_name(name, limit=5, eid=None):
        return [{"customer_id": "C00143", "customer_name": "康民大药房", "tier": "A"}]

    async def _prod(pid, eid=None):
        return {"product_id": pid, "product_name": "维C泡腾片", "spec": "60片", "category": "OTC"}

    captured = {}

    async def _price(pid, cid=None, **k):
        captured["cid"] = cid
        return {"applicable_price": 20.0, "is_prescription": False}

    def _pdf(data, path):
        path.write_bytes(b"%PDF fake")

    async def _no_bitable(**k):
        return {}

    monkeypatch.setattr(qg, "fetch_customer_by_id", _no_cust)
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "fetch_customers_by_name", _by_name)
    monkeypatch.setattr(qg, "fetch_product_by_id", _prod)
    monkeypatch.setattr(qg, "lookup_price", _price)
    monkeypatch.setattr(qg, "generate_quotation_pdf", _pdf)
    import poc_pharma.agents.sales.capabilities.quotation_to_bitable as qtb
    monkeypatch.setattr(qtb, "record_quotation_to_bitable", _no_bitable)

    r = await qg.generate_quotation("康民", ["P00102"], [10], output_dir=tmp_path)
    assert "error" not in r and "is_new_customer" not in r
    assert captured["cid"] == "C00143"      # 名字唯一命中 → 老客户档案照挂（协议价通路不变）


def test_报价价格红线段一字未动():
    """rx_excluded/is_prescription 处理与 lookup_price 调用结构仍在（价格红线零接触锁）。"""
    from poc_pharma.agents.sales.capabilities import quotation_gen as qg
    src = inspect.getsource(qg)
    assert 'if unit_price is None or price_info.get("is_prescription"):' in src
    assert 'rx_excluded.append(str(product["product_name"]))' in src
    assert "受管制/敏感品类，未列入报价单价格" in src


# ── ⑤b 深研联网 lane ────────────────────────────────────────────────────────

async def test_深研联网_默认关零变化(monkeypatch):
    from poc_pharma.shared import deep_research as dr
    monkeypatch.delenv("FF_RESEARCH_WEB", raising=False)
    assert dr._web_enabled() is False       # 默认关——没点亮前行为与 逐字节一致


async def test_深研联网_失败静默回落(monkeypatch):
    from poc_pharma.shared import deep_research as dr

    class _BoomClient:
        class messages:  # noqa: N801
            @staticmethod
            async def create(**k):
                raise RuntimeError("network down")

    text, urls, resp = await dr._web_search(_BoomClient(), "马来西亚市场", ["规模"])
    assert text == "" and urls == [] and resp is None   # 外网 lane 崩了绝不拖垮本地主链


def test_深研联网_出口有价格红线文本清洗():
    from poc_pharma.shared import deep_research as dr
    src = inspect.getsource(dr.research)
    assert "rx_scrub" in src and "scrub_text" in src, \
        "web 材料无结构化 Rx 标记，出口必须补文本侧清洗（任何路径 0 价·第一红线）"
    # 清洗只在联网材料出现时追加——纯本地路径行为不变
    assert "if web_material:" in src


def test_深研联网_成本闸与工具形态():
    from poc_pharma.shared import deep_research as dr
    src = inspect.getsource(dr._web_search)
    assert '"max_uses": _WEB_MAX_USES' in src       # 每次深研限次（成本闸）
    assert "web_search" in src
    # 计费在主流程收口处做（线程 loop 里落库必崩）——锁在 research 源码上
    src2 = inspect.getsource(dr.research)
    assert 'log_cache_usage(_web_resp, "deep_research_web")' in src2


# ── ①' 数据层 eid=None 上下文解析（真根因第二层·回填后实测仍查空时抓到）───────

async def test_db层_eid为None按operator上下文解析(monkeypatch):
    """把 tenant_and(None) 从「无过滤」改成 AND FALSE 后，.so 工具层不传 eid 的调用在多租户栈上产品/价格/客户全查空——
    db_client 七个 fetch_* 必须先经 _resolve_eid。"""
    import inspect as _i

    from poc_pharma.db import db_client as dbc
    for fn in ("fetch_product_by_id", "fetch_products_by_name", "fetch_price_by_product",
               "fetch_customer_by_id", "fetch_vip_price", "fetch_customer_by_name",
               "fetch_customers_by_filter"):
        src = _i.getsource(getattr(dbc, fn))
        assert "eid = await _resolve_eid(eid)" in src, f"{fn} 漏接上下文解析"


async def test_db层_resolve_eid三态(monkeypatch):
    from poc_pharma.db import db_client as dbc
    from poc_pharma.shared import operator_context, tenant

    # 显式 eid → 原样
    assert await dbc._resolve_eid(7) == 7

    # None + operator 上下文 → current_eid 解析
    async def _ce(chat_id=None, operator=None):
        assert operator == "boss@x.com"
        return 3

    monkeypatch.setattr(tenant, "current_eid", _ce)
    tok = operator_context.current_operator.set("boss@x.com")
    try:
        assert await dbc._resolve_eid(None) == 3
    finally:
        operator_context.current_operator.reset(tok)


def test_归属解析双认openid与account():
    """enterprise_id_of 是归属解析总咽喉（CDK 门/积分闸/current_eid 全走它）——只认 open_id
    时网页端账号全解析不出=多租户数据层恒 fail-closed（真根因第三层）。"""
    import inspect as _i

    from poc_pharma.shared import webauth
    src = _i.getsource(webauth.enterprise_id_of)
    assert "OR account=$1" in src


async def test_报价单_歧义与笔误绝不静默当新客户(monkeypatch, tmp_path):
    """多家命中→列候选追问（不同客户价格档不同，不能猜）；像客户编号的输入查不到=笔误→报错，绝不造一个叫 C0143 的假新客户按标
    准价出单。"""
    from poc_pharma.agents.sales.capabilities import quotation_gen as qg

    async def _no_cust(cid, eid=None):
        return None

    async def _two(name, limit=5, eid=None):
        return [{"customer_id": "C1", "customer_name": "康民大药房", "tier": "A"},
                {"customer_id": "C2", "customer_name": "康民商贸", "tier": "B"}]

    monkeypatch.setattr(qg, "fetch_customer_by_id", _no_cust)
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "fetch_customers_by_name", _two)
    r = await qg.generate_quotation("康民", ["P00102"], [10], output_dir=tmp_path)
    assert "error" in r and "多家客户" in r["error"] and "康民商贸" in r["error"]

    r2 = await qg.generate_quotation("C0143", ["P00102"], [10], output_dir=tmp_path)
    assert "error" in r2 and "不存在" in r2["error"]


# ── 15 findings 行为锁（/code-review 1704fe1..HEAD·全收全修）────────────

def test_终审F1_归属解析接chat_id权威线():
    import inspect as _i

    from poc_pharma.db import db_client as dbc
    src = _i.getsource(dbc._resolve_eid)
    assert "current_chat_id" in src, "未绑飞书的网页用户 operator 恒空——必须认 dash:{eid} 权威线"


def test_终审F2_readiness只在多租户按企业列过滤():
    import inspect as _i

    from poc_pharma.shared import go_live
    src = _i.getsource(go_live.readiness)
    assert "is_multi_tenant()" in src
    assert src.index("is_multi_tenant()") < src.index("enterprise_id = $1"),         "单租户新装机无 enterprise_id 列（迁移不自动跑）——按列查会把老板永久卡在上线页"


async def test_终审F4_ensure_table自愈拆旧全局唯一():
    import inspect as _i

    from poc_pharma.db import team_assets
    src = _i.getsource(team_assets.ensure_table)
    assert "DROP CONSTRAINT IF EXISTS team_assets_kind_title_key" in src,         "OTA 老库还挂旧 UNIQUE(kind,title)——新判重键找不到冲突走真 INSERT 必撞=资产存不进"
    src2 = _i.getsource(team_assets.save_team_asset_db)
    assert "is_multi_tenant_sync" in src2, "多租户无归属必须拒写（NULL 桶=读不到的写黑洞）"


def test_终审F6_晨报SUM带COALESCE():
    import inspect as _i

    from poc_pharma.agents.cockpit.capabilities import morning_briefing as mb
    src = _i.getsource(mb.generate_morning_briefing)
    assert "COALESCE(SUM(stock), 0)" in src, "零行时 SUM=NULL → f-string ':,' TypeError=晨报难产"


def test_终审F8_多租户scheduler开关拒改():
    src = _dash_src()
    seg = src[src.index("async def set_flag"):][:2600]
    assert "_scheduler_only" in seg and "FF_MORNING_STANDUP" in seg,         "定时任务恒走全局层——多租户写企业覆盖=面板显示已关任务却照跑照扣积分（UI 撒谎）"


def test_终审F9_负结果短缓存():
    from poc_pharma.shared import tenant
    assert tenant._OP_EID_NEG_TTL < tenant._OP_EID_TTL,         "一次 DB 瞬断的 None 不能缓存 60s（=整分钟全线查空后无痕自愈）"


def test_终审F10_市场观察多租户fail_closed():
    src = _dash_src()
    seg = src[src.index("async def dashboard_market_watch"):][:1200]
    assert "is_multi_tenant" in seg, "实例级飞书台账无企业列——多租户直读=A 家情报给 B 家看"


def test_终审F12_投射端流水诚实标注上限():
    src = _dash_src()
    seg = src[src.index("async def my_points_ledger"):][:2200]
    assert '"capped": capped' in seg, "中央账本只回 50 条——绝不能包装成「全部流水」误导对账"


def test_终审F13_kefu不兜底localhost():
    src = _dash_src()
    seg = src[src.index("async def system_status"):][:3000]
    assert "localhost:8106" not in seg, "网页访问者的 localhost 是他自己的电脑——未配置就诚实给空"


async def test_终审F5_解析助手三态(monkeypatch):
    from poc_pharma.db import db_client as dbc

    async def _no_id(cid, eid=None):
        return None

    async def _two(name, limit=5, eid=None):
        return [{"customer_name": "康民大药房", "customer_id": "C1"},
                {"customer_name": "康民商贸", "customer_id": "C2"}]

    monkeypatch.setattr(dbc, "fetch_customer_by_id", _no_id)
    monkeypatch.setattr(dbc, "fetch_customers_by_name", _two)
    row, why = await dbc.resolve_customer_ref("康民")
    assert row is None and "多家客户" in why
    row, why = await dbc.resolve_customer_ref("C0143")
    assert row is None and "不存在" in why
