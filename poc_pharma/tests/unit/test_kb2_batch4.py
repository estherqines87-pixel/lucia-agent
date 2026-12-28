"""锁死契约:
1. 行业岗位:本行业的追加岗只在本行业实例出现;通用 8 岗永远都在;get_job 认行业岗。
2. 企业自定义:合并=默认-下架+自定义(同key覆盖);配置库故障→回落默认包(招聘不停摆)。
3. 留痕。
4. 简历音视频:parse_resume 接 kb_media 同一根转写管道(契约锁)。
5. 红线提议:只提议不直接加(人工确认);LLM 垃圾/失败→空,绝不乱加。
"""
from __future__ import annotations

import contextlib
import inspect
import json

import pytest

from poc_pharma.shared import custom_jobs, job_templates, redline_intake

# ---------- 行业岗位包 ----------

def test_industry_jobs_only_for_own_industry(monkeypatch) -> None:
    monkeypatch.setenv("JINNANG_INDUSTRY", "pharma_wholesale")
    keys = {j["key"] for j in job_templates.list_jobs()}
    assert "pharma_rep" in keys and "edu_consult" not in keys   # 医药实例看不到教育岗
    monkeypatch.setenv("JINNANG_INDUSTRY", "edu_training")
    keys = {j["key"] for j in job_templates.list_jobs()}
    assert "edu_consult" in keys and "pharma_rep" not in keys
    assert "sales" in keys                                      # 通用岗永远在


def test_get_job_finds_industry_job(monkeypatch) -> None:
    monkeypatch.setenv("JINNANG_INDUSTRY", "medaes_clinic")
    job = job_templates.get_job("medaes_consult")
    assert job["title"] == "医美咨询师"
    dims = dict(job["dimensions"])
    assert "合规与风险意识" in dims                              # 行业维度真在打分里


def test_generic_industry_no_extra(monkeypatch) -> None:
    monkeypatch.setenv("JINNANG_INDUSTRY", "generic_business")
    keys = {j["key"] for j in job_templates.list_jobs()}
    assert not any(k.startswith(("pharma_", "edu_", "medaes_")) for k in keys)


# ---------- 企业自定义岗(假连接) ----------

class _Conn:
    def __init__(self, rows: list | None = None) -> None:
        self.executed: list[tuple[str, tuple]] = []
        self.rows = rows or []

    async def execute(self, sql: str, *args):
        self.executed.append((sql, args))

    async def fetch(self, sql: str, *args):
        return self.rows

    def transaction(self):
        @contextlib.asynccontextmanager
        async def _tx():
            yield self
        return _tx()


def _patch(monkeypatch: pytest.MonkeyPatch, conn: _Conn) -> None:
    @contextlib.asynccontextmanager
    async def _get(dsn=None):
        yield conn
    monkeypatch.setattr(custom_jobs, "get_connection", _get)
    monkeypatch.setattr(custom_jobs, "_schema_ready", False)


async def test_merged_hides_default_and_adds_custom(monkeypatch) -> None:
    monkeypatch.setenv("JINNANG_INDUSTRY", "generic_business")
    conn = _Conn(rows=[
        {"key": "sales", "job_json": "{}", "hidden": True},                       # 下架默认销售岗
        {"key": "my_role", "hidden": False, "job_json": json.dumps(
            {"title": "供应链专员", "summary": "s", "dimensions": [["经验", 60], ["稳定性", 40]]})},
    ])
    _patch(monkeypatch, conn)
    jobs = await custom_jobs.merged_jobs(1)
    assert "sales" not in jobs                     # 本企业下架
    assert jobs["my_role"]["title"] == "供应链专员" and jobs["my_role"]["custom"]
    assert "cs" in jobs                            # 其他默认岗还在


async def test_merged_falls_back_on_db_failure(monkeypatch) -> None:
    monkeypatch.setenv("JINNANG_INDUSTRY", "generic_business")

    @contextlib.asynccontextmanager
    async def _boom(dsn=None):
        raise RuntimeError("db down")
        yield
    monkeypatch.setattr(custom_jobs, "get_connection", _boom)
    monkeypatch.setattr(custom_jobs, "_schema_ready", False)
    jobs = await custom_jobs.merged_jobs(1)
    assert "sales" in jobs                         # 回落默认包·招聘不停摆


async def test_upsert_normalizes_dimensions(monkeypatch) -> None:
    conn = _Conn()
    _patch(monkeypatch, conn)
    r = await custom_jobs.upsert_job(1, "k1", {"title": "岗", "dimensions": []})
    assert r["ok"] and sum(w for _, w in r["dimensions"]) == 100   # 空维度→均衡兜底



async def test_decide_validates_and_scopes() -> None:
    from poc_pharma.shared import resume_screener
    r = await resume_screener.decide_candidate(1, "随便写", enterprise_id=1)
    assert "未知决定" in r.get("error", "")
    src = inspect.getsource(resume_screener.decide_candidate)
    assert "b.enterprise_id=$4" in src             # 限本企业(join batch)
    assert "log_decision" in src                   # 留痕


def test_parse_resume_wired_to_media_pipeline() -> None:
    from poc_pharma.shared import resume_screener
    src = inspect.getsource(resume_screener.parse_resume)
    assert "kb_media" in src and "media_to_text" in src   # 音视频简历走同一根转写管道


# ---------- 红线多模态提议 ----------

class _FakeMsg:
    def __init__(self, text: str) -> None:
        self.content = [type("B", (), {"type": "text", "text": text})()]


class _Client:
    def __init__(self, reply: str) -> None:
        self._reply = reply
        self.messages = self

    async def create(self, **kw):
        return _FakeMsg(self._reply)


async def test_propose_terms_clean_and_dedup() -> None:
    """双角度识别改版:两个角度各问一遍取并集,同名去重(旧接口仍只回词)。"""
    c = _Client(json.dumps({"items": [
        {"term": "麻黄碱类", "quote": "凭资质采购", "sure": True},
        {"term": "麻黄碱类", "quote": "重复项", "sure": True},
        {"term": "  ", "quote": "", "sure": True},
        {"term": "曲马多", "quote": "价格面议", "sure": False}]}))
    assert await redline_intake.propose_terms("材料内容", client=c) == ["麻黄碱类", "曲马多"]


async def test_propose_carries_quote_and_splits_unsure() -> None:
    """识别质量:每条必须带原文出处;拿不准的单独一组,不许混进「有把握」。"""
    c = _Client(json.dumps({"items": [
        {"term": "麻黄碱类", "quote": "本品凭资质采购,价格面议", "sure": True},
        {"term": "某某片", "quote": "疑似管制", "sure": False}]}))
    r = await redline_intake.propose("材料内容", client=c, source="清单.pdf")
    assert [x["term"] for x in r["sure"]] == ["麻黄碱类"]
    assert [x["term"] for x in r["unsure"]] == ["某某片"]
    assert r["sure"][0]["quote"] and r["sure"][0]["source"] == "清单.pdf"


async def test_propose_union_takes_safer_side() -> None:
    """两角度并集:任一角度说「有把握」就算有把握(宁可多保护,方向落在安全侧)。"""
    c = _Client(json.dumps({"items": [{"term": "X品", "quote": "证据", "sure": True}]}))
    r = await redline_intake.propose("材料", client=c)
    assert [x["term"] for x in r["sure"]] == ["X品"] and r["angles"] == 2


async def test_propose_terms_garbage_returns_empty() -> None:
    c = _Client("不是JSON的垃圾")
    assert await redline_intake.propose_terms("材料内容", client=c) == []


def test_redline_extract_only_proposes() -> None:
    """端点契约:只提议,绝不直接 add_term(人工逐条确认才生效)。"""
    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.redline_extract_file)
    assert "redline_intake.propose(" in src, "端点必须走识别入口"
    assert "add_term" not in src, "端点绝不能直接写红线——必须老板逐条确认"


# ---------- 深研单独买断 SKU(全链契约锁) ----------

async def test_research_allowed_non_projection_true(monkeypatch) -> None:
    """非投射(中央/开发机)→ True(向后兼容·与 experience_allowed 同口径)。"""
    from poc_pharma.shared import soul_evolution
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    assert await soul_evolution.research_allowed() is True


async def test_research_endpoint_points_exhausted_402_not_403(monkeypatch) -> None:
    """深研端点：积分用尽 → 402（X-QK-402: points），不再有「未开通 403」。"""
    import pytest
    from fastapi import HTTPException

    import poc_pharma.dashboard_api as api
    from poc_pharma.shared import points
    monkeypatch.setattr(points, "is_projection_client", lambda: False)

    async def _broke(eid):
        return {"ok": False, "balance": -1, "in_grace": False}
    monkeypatch.setattr(points, "points_state", _broke)
    with pytest.raises(HTTPException) as ei:
        await api.kb_research(api.KbResearchBody(query="竞品"), {"enterprise_id": 3, "role": "boss"})
    assert ei.value.status_code == 402 and ei.value.headers.get("X-QK-402") == "points"


# ---------- 收尾三尾巴(自查缺口补齐·契约锁) ----------

def test_research_auto_deposit_wired() -> None:
    """深研成果自动沉淀(偷摸沉淀):research 成功路径必须挂沉淀钩子,用研究沉淀独立前缀(检索不再按付费档位过滤)。"""
    from poc_pharma.shared import deep_research
    src = inspect.getsource(deep_research.research)
    # C后:研究沉淀改用**独立前缀**归深研 SKU 门(只买深研的客户自己的成果反而搜不到)
    assert "ingest_document" in src and "RESEARCH_KB_PREFIX" in src


def test_evolve_refreshes_topic_pages(monkeypatch) -> None:
    """「进化」必须顺带维护主题页(蒸馏的触发器·失败不影响吸收主流程)。"""
    from poc_pharma.shared import deposit_review
    src = inspect.getsource(deposit_review.evolve_all)
    assert "_refresh_topic_pages" in src
    src2 = inspect.getsource(deposit_review._refresh_topic_pages)
    assert "distill_topic" in src2 and "_EVOLVE_PAGE_CAP" in src2   # 有蒸馏+有上限(积分可控)


def test_sweep_remind_is_soft() -> None:
    """温和提醒:只提醒绝不自动扣——reserve 只回布尔,sweep 记时间戳,无任何自动跑逻辑。"""
    from poc_pharma.shared import deposit_review
    assert "sweep_remind" in inspect.getsource(deposit_review.reserve_status)
    assert "last_sweep" in inspect.getsource(deposit_review.sweep)


# ---------- 试用期

# ---------- 核实补漏三件(抓出) ----------

def test_manual_analyze_points_gate_and_billing_g1() -> None:
    """G1 改写（计费只按积分）：手动「提炼经验」不再过买断门，改过积分闸，并且**必须钉计费上下文**——原来这里漏了
    _set_billing_ctx：提炼那次模型调用 operator/chat_id 双空，托管（多租户中央）一分没扣。"""
    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.experience_analyze)
    assert "_evolution_gate" not in src
    assert src.index("_points_gate(user)") < src.index("_set_billing_ctx(user)") < src.index("experience_engine")


async def test_update_items_g2(monkeypatch) -> None:
    """G2(改一下再入):改条目走价格红线过滤+只许改未沉淀报告+限本企业。"""
    from poc_pharma.shared import experience_engine as ee
    src = inspect.getsource(ee.update_report_items)
    assert "filter_rx_price" in src and "confirmed" in src
    import poc_pharma.dashboard_api as api
    assert hasattr(api, "experience_update_items")


def test_kb_restore_ui_channel_g3() -> None:
    """G3(捞回界面通道):老板端点存在且走 scope 解析+restore_source。"""
    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.kb_restore_source)
    assert "restore_source" in src and "_kb_scope" in src
