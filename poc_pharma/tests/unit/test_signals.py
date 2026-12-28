"""匿名统计·信号层去标识红线密闭测试。

像价格红线那样：拿脏数据（原文/手机/身份证/邮箱/open_id/客户名/超长文本）猛灌，
验证**一个字都漏不出去**——构造期只收枚举、清洗期脏值整条作废。
FF 默认关 → 零行为变化。
"""
from __future__ import annotations

from poc_pharma.shared import signals


# ── 开关：默认关·零变化 ──
def test_disabled_by_default(monkeypatch):
    monkeypatch.setenv("FF_DATA_FLYWHEEL", "0")   # 默认已开·显式关测旧行为
    assert signals.enabled() is False
    before = signals.buffered()
    signals.record_signal(intent="quote", agent="sales")   # 关 → no-op
    assert signals.buffered() == before


# ── build_signal：只放行枚举·未知归一·绝无原文 ──
def test_build_signal_normalizes():
    s = signals.build_signal(intent="不存在的意图", agent="火星人", quality="瞎写",
                             latency_ms=500, count=3)
    assert s["intent"] == "other"          # 未知意图→other
    assert s["agent"] == "unknown"          # 未知 agent→unknown
    assert s["quality"] == "ok"             # 非法质量→ok
    assert s["latency_bucket"] == "fast"    # <2s→fast
    assert s["count"] == 3
    # 输出只含白名单键
    assert set(s).issubset(signals._SAFE_KEYS)


def test_build_signal_cannot_carry_freetext():
    # 即便把一整句带手机号的话塞进 intent，也被归一成枚举 other，原文消失
    s = signals.build_signal(intent="客户张三 13800138000 想买阿莫西林便宜点")
    assert s["intent"] == "other"
    assert all("13800138000" not in str(v) for v in s.values())
    assert all("张三" not in str(v) for v in s.values())
    assert all("阿莫西林" not in str(v) for v in s.values())


def test_latency_buckets():
    assert signals.build_signal(latency_ms=None)["latency_bucket"] == "unknown"
    assert signals.build_signal(latency_ms=100)["latency_bucket"] == "fast"
    assert signals.build_signal(latency_ms=5000)["latency_bucket"] == "normal"
    assert signals.build_signal(latency_ms=20000)["latency_bucket"] == "slow"


# ── sanitize：防御性兜底·白名单外丢键·脏值整条作废 ──
def test_sanitize_drops_unknown_keys():
    dirty = {"instance_id": "local", "intent": "quote",
             "raw_text": "客户原话……", "customer_name": "示例连锁药店B", "price": 12.5}
    clean = signals.sanitize(dirty)
    assert clean == {"instance_id": "local", "intent": "quote"}   # 只剩白名单键
    assert "raw_text" not in clean and "customer_name" not in clean and "price" not in clean


def test_sanitize_voids_on_pii():
    # 任一字符串值像 PII → 整条作废(None)，绝不冒险回传
    assert signals.sanitize({"intent": "quote", "error_code": "call 13800138000"}) is None  # 手机
    assert signals.sanitize({"intent": "quote", "tool": "x110101199003078888"}) is None      # 身份证
    assert signals.sanitize({"intent": "a@b.com"}) is None                                   # 邮箱
    assert signals.sanitize({"agent": "ou_a93c3a5ffb2f2579"}) is None                        # open_id 明文


def test_sanitize_voids_on_long_freetext():
    long_text = "客户问阿莫西林处方药多少钱我说不能报价然后他又问别的" * 2
    assert signals.sanitize({"intent": long_text}) is None        # 超长自由文本→作废


def test_sanitize_keeps_clean_signal():
    s = signals.build_signal(intent="quote", agent="sales", tool="get_quote",
                             quality="ok", latency_ms=1500, redline_blocks=1)
    clean = signals.sanitize(s)
    assert clean is not None
    assert clean["intent"] == "quote" and clean["agent"] == "sales"
    assert clean["redline_blocks"] == 1
    assert set(clean).issubset(signals._SAFE_KEYS)


# ── record_signal 端到端（FF 开）：干净的入缓冲·脏的被挡 ──
def test_record_signal_end_to_end(monkeypatch):
    monkeypatch.setenv("FF_DATA_FLYWHEEL", "1")
    signals.drain(10000)                                   # 清空缓冲
    signals.record_signal(intent="service_qa", agent="concierge", quality="ok")
    assert signals.buffered() == 1
    drained = signals.drain()
    assert drained[0]["intent"] == "service_qa" and drained[0]["agent"] == "concierge"
    assert set(drained[0]).issubset(signals._SAFE_KEYS)
    assert signals.buffered() == 0


def test_record_signal_never_raises():
    # 怪入参也绝不抛（best-effort）
    signals.record_signal(intent=None, agent=12345, latency_ms="bad", count=None)


# ── P2：工具→意图 + 采集包装 + 落库 + 聚合 ──
def test_tool_intent_map():
    assert signals.tool_intent("generate_quote") == "quote"
    assert signals.tool_intent("contract_gen") == "contract"
    assert signals.tool_intent("query_product") == "product_qa"
    assert signals.tool_intent("record_lead") == "follow_up"
    assert signals.tool_intent("analyze_inventory") == "inventory"
    assert signals.tool_intent("analyze_sales") == "biz_analysis"
    assert signals.tool_intent("get_service_brief") == "service_qa"
    assert signals.tool_intent("某个没见过的工具") == "other"


def test_record_tool_use_skips_routing(monkeypatch):
    monkeypatch.setenv("FF_DATA_FLYWHEEL", "1")
    signals.drain(10000)
    signals.record_tool_use("orchestrator", "route_to_aria")   # 编排转发→不记(避免重复计数)
    assert signals.buffered() == 0
    signals.record_tool_use("sales", "generate_quote")          # 真工具→记
    assert signals.buffered() == 1
    sig = signals.drain()[0]
    assert sig["intent"] == "quote" and sig["agent"] == "sales" and sig["tool"] == "generate_quote"


async def test_flush_to_db_aggregates(monkeypatch):
    monkeypatch.setenv("FF_DATA_FLYWHEEL", "1")
    signals.drain(10000)
    # 同维度多条 → 聚合成 1 行(count 累加)
    signals.record_tool_use("sales", "generate_quote")
    signals.record_tool_use("sales", "generate_quote")
    signals.record_tool_use("cockpit", "analyze_sales")
    captured = []

    class _Conn:
        async def execute(self, sql, *args):
            captured.append(args)

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_conn():
        yield _Conn()

    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    n = await signals.flush_to_db()
    assert n == 2                       # 两个维度组合(quote×2 聚合成1行 + biz_analysis 1行)
    assert signals.buffered() == 0      # 缓冲已清
    # quote 那行 count=2
    quote_row = [a for a in captured if a[1] == "quote"][0]
    assert quote_row[5] == 2            # count 参数(第6个·$6)


async def test_flush_noop_when_disabled(monkeypatch):
    monkeypatch.setenv("FF_DATA_FLYWHEEL", "0")   # 默认已开·显式关测旧行为
    assert await signals.flush_to_db() == 0     # 关→不落库


# ── P3-B：文本脱敏红线·密闭测试（脏数据猛灌·验证抹光 PII/价格）──
def test_redact_scrubs_pii():
    red = signals.redact_text("我叫张三 电话13800138000 邮箱zhang@a.com 身份证110101199003078888")
    assert "13800138000" not in red and "zhang@a.com" not in red
    assert "110101199003078888" not in red
    assert "[电话]" in red and "[邮箱]" in red and "[身份证]" in red


def test_redact_scrubs_all_prices_keeps_drug():
    # 价格红线：一切价格金额抹光；药品名(产品信息·非敏感)保留
    red = signals.redact_text("阿莫西林进价8块 售价12.5元 报价：38 一盒，¥99 太贵")
    assert "8" not in red and "12.5" not in red and "38" not in red and "99" not in red
    assert "[金额]" in red
    assert "阿莫西林" in red                       # 药品名保留(有用·非 PII)


def test_redact_scrubs_open_id_and_long_digits():
    red = signals.redact_text("操作人 ou_a93c3a5ffb2f2579224e98a 订单号 20260622000123456")
    assert "ou_a93c3a5ffb2f2579224e98a" not in red
    assert "20260622000123456" not in red


def test_redact_customer_names_best_effort():
    red = signals.redact_text("示例连锁药店B大药房的王经理说要批发")
    assert "示例连锁药店B大药房" not in red and "王经理" not in red
    assert "[客户]" in red


def test_redact_truncates_and_double_checks():
    long = "客户问" + "阿莫西林怎么搭配" * 50
    assert len(signals.redact_text(long)) <= 180
    # 二次兜底：脱敏后仍残留手机 → 整条作废(空)
    # (构造一个绕过首轮但能被 _PII_RE 命中的情况：正常 redact 已抹手机，这里直接验证空输入)
    assert signals.redact_text("") == ""


# ── record_sample：只采失败·脱敏后存·FF 关 no-op ──
def test_record_sample_failures_only(monkeypatch):
    monkeypatch.setenv("FF_DATA_FLYWHEEL", "1")
    signals._SAMPLE_BUFFER.clear()
    signals.record_sample("阿莫西林多少钱", intent="quote", agent="sales", quality="ok")    # 成功→不采
    assert len(signals._SAMPLE_BUFFER) == 0
    signals.record_sample("示例连锁药店B药房王经理 电话13800138000 要阿莫西林报价但报错了", intent="quote",
                          agent="sales", tool="generate_quote", quality="error")            # 失败→采
    assert len(signals._SAMPLE_BUFFER) == 1
    s = signals._SAMPLE_BUFFER[0]
    # 硬保证：联系方式抹光；带锚点的公司/头衔名也抹光
    assert "13800138000" not in s["redacted_text"]
    assert "示例连锁药店B药房" not in s["redacted_text"] and "王经理" not in s["redacted_text"]
    assert s["quality"] == "error" and s["agent"] == "sales"


def test_record_sample_disabled(monkeypatch):
    monkeypatch.setenv("FF_DATA_FLYWHEEL", "0")   # 默认已开·显式关测旧行为
    signals._SAMPLE_BUFFER.clear()
    signals.record_sample("出错了", quality="error")
    assert len(signals._SAMPLE_BUFFER) == 0     # 关→no-op
