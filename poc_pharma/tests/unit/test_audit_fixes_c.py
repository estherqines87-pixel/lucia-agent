"""C·逻辑正确 回归锁。

锁死:
1. 取代链不自噬(AI 沉淀件既不发起判定、也不进候选池)
2. 「进化」只吸三轮全过的(reviewed);一条没过→整份转收件箱
3. scope 口径统一 fail-closed(多租户派生不出 → 匹配空,绝不落共享库)
4. 主题页命中率(核心词匹配·文件名去噪)
6. 主题页轮转重蒸(老页不会永远轮不到)
7. 积分预告口径=真命中数
"""
from __future__ import annotations

import inspect

# ---------- 1. 取代链不自噬 ----------

def test_supersession_excludes_own_deposits() -> None:
    from poc_pharma.shared import kb_supersession, knowledge_base
    # 入口:沉淀件不发起判定
    ing = inspect.getsource(knowledge_base.ingest_document)
    assert 'kind not in ("experience", "research")' in ing, "AI 沉淀件仍会发起取代判定=自噬"
    # 候选池:沉淀件不当候选
    cand = inspect.getsource(kb_supersession._similar_candidates)
    assert "NOT IN ('experience','research')" in cand, "沉淀件仍在候选池=会吃掉客户真实资料"


# ---------- 2. 进化只吸过审的 ----------

def test_evolve_only_absorbs_reviewed() -> None:
    from poc_pharma.shared import deposit_review
    src = inspect.getsource(deposit_review.evolve_all)
    assert 'r.get("reviewed")' in src, "「进化」仍会吞未经审核的手动 draft"
    rs = inspect.getsource(deposit_review.reserve_status)
    assert 'r.get("reviewed")' in rs, "储备计数口径必须与 evolve 一致"


def test_split_report_sends_unreviewed_to_inbox() -> None:
    from poc_pharma.shared import deposit_review
    src = inspect.getsource(deposit_review._split_report)
    assert "reviewed=TRUE" in src and "status='inbox'" in src, \
        "一条都没过时,未过审的正文仍留 draft=会被进化吸走(fail-to-human 漏气)"


async def test_evolve_skips_unreviewed_draft(monkeypatch) -> None:
    from poc_pharma.shared import deposit_review as dr

    async def _reports(eid, limit=100, status=None):
        return [{"id": 1, "status": "draft", "reviewed": False},   # 手动提炼·未过审
                {"id": 2, "status": "draft", "reviewed": True}]    # 三轮全过
    monkeypatch.setattr("poc_pharma.shared.experience_engine.list_reports", _reports)
    absorbed = []

    async def _confirm(rid, *, enterprise_id, confirmed_by=""):
        absorbed.append(rid)
        return {"ok": True, "assets_saved": 1}
    monkeypatch.setattr("poc_pharma.shared.experience_engine.confirm_report", _confirm)

    async def _pages(eid):
        return 0
    monkeypatch.setattr(dr, "_refresh_topic_pages", _pages)
    await dr.evolve_all(1)
    assert absorbed == [2], "只该吸过审的那份"


# ---------- 3. scope 口径 fail-closed ----------

def test_deposit_scope_fail_closed() -> None:
    from poc_pharma.shared import deposit_review
    src = inspect.getsource(deposit_review._internal_scope)
    assert "__none__" in src, "多租户派生不出企业时仍回落共享库=串库+写A查B"


def test_experience_ingest_uses_tenant_scope() -> None:
    from poc_pharma.shared import experience_engine
    src = inspect.getsource(experience_engine.confirm_report)
    assert "_internal_scope" in src, "经验沉淀仍写死 internal=多租户下写A查B(经验白沉淀)"


# ---------- 4. 主题页命中率 ----------

def test_clean_topic_strips_noise() -> None:
    from poc_pharma.shared import topic_pages
    assert topic_pages.clean_topic("2026年第三季度渠道价格政策(修订版)") == "渠道价格政策"
    assert topic_pages.clean_topic("配送政策") == "配送政策"
    assert topic_pages.clean_topic("v2.1 最终版") not in ("", None)   # 剥没了回原名,不返空


def test_match_page_uses_core_tokens() -> None:
    from poc_pharma.shared import topic_pages
    src = inspect.getsource(topic_pages.match_page)
    assert "_tokens" in src, "仍是整串子串匹配 → 文件名当主题时几乎永不命中"


def test_distiller_cleans_topic_name() -> None:
    from poc_pharma.shared import deposit_review
    assert "clean_topic" in inspect.getsource(deposit_review._refresh_topic_pages)


# ---------- 5. 深研沉淀有自己的前缀（检索不再按深研 SKU 过滤） ----------

def test_research_deposit_has_own_prefix_no_paid_filter() -> None:
    from poc_pharma.shared import deep_research, kb_tool, soul_evolution
    assert soul_evolution.RESEARCH_KB_PREFIX != soul_evolution.EXPERIENCE_KB_PREFIX
    # 研究沉淀不被判成经验沉淀(知识库自测只考真实上传资料时要分得开)
    assert not soul_evolution.is_experience_source(
        source_name=f"{soul_evolution.RESEARCH_KB_PREFIX}县域市场")
    assert soul_evolution.is_research_source(f"{soul_evolution.RESEARCH_KB_PREFIX}县域市场")
    assert "RESEARCH_KB_PREFIX" in inspect.getsource(deep_research.research)
    # 计费只按积分：原锁「检索侧按深研门过滤」改写——检索不再看付费档位
    src = inspect.getsource(kb_tool.search_knowledge_base)
    assert "is_research_source" not in src and "research_allowed" not in src


# ---------- 6. 主题页轮转重蒸 ----------

def test_topic_refresh_rotates_oldest_first() -> None:
    from poc_pharma.shared import deposit_review
    src = inspect.getsource(deposit_review._refresh_topic_pages)
    assert "reversed(pages)" in src, "仍只重蒸最近更新的几页 → 老页永远轮不到"


# ---------- 7. 积分预告口径 ----------

async def test_estimate_reports_hits_not_total(monkeypatch) -> None:
    from poc_pharma.shared import deposit_review as dr

    async def _corpus(eid, days=7, limit=200, agent=None):
        return {"won": ["a", "b"], "lost": ["c"], "other": 177, "total": 180}
    monkeypatch.setattr("poc_pharma.shared.experience_engine.pull_corpus", _corpus)
    r = await dr.estimate(1)
    assert r["conversations"] == 3 and r["scanned"] == 180, "预告必须报真命中数,不能报总对话数"


async def test_estimate_zero_hits_is_honest(monkeypatch) -> None:
    from poc_pharma.shared import deposit_review as dr

    async def _corpus(eid, days=7, limit=200, agent=None):
        return {"won": [], "lost": [], "other": 50, "total": 50}
    monkeypatch.setattr("poc_pharma.shared.experience_engine.pull_corpus", _corpus)
    r = await dr.estimate(1)
    assert r["points_estimate"] == 0 and "没有可提炼" in r["note"]


# ---------- 复审整改(修复本身的问题) ----------

def test_clean_topic_never_degenerates_to_short() -> None:
    """剥噪声不能把主题剥成 1 个字——「报」当主题会命中一切含报字的提问(万能错答)。"""
    from poc_pharma.shared import topic_pages as tp
    for name in ("2026年6月报", "2026年报", "1月报", "Q3报"):
        t = tp.clean_topic(name)
        assert len(t) >= tp._MIN_TOPIC, f"{name} → {t!r} 过短"
    assert tp.clean_topic("2026年第三季度渠道价格政策(修订版)") == "渠道价格政策"


async def test_upsert_rejects_short_topic(monkeypatch) -> None:
    """写侧焊死:过短主题一律不入库。"""
    from poc_pharma.shared import topic_pages as tp
    r = await tp.upsert_page("c1", "报", "内容")
    assert r.get("skipped") == "topic_too_short"


def test_match_page_short_topic_no_shortcut() -> None:
    """读侧:短主题不走「整串包含」捷径,必须过核心词判定。"""
    import inspect

    from poc_pharma.shared import topic_pages as tp
    src = inspect.getsource(tp.match_page)
    assert "len(topic) >= _MIN_TOPIC and topic in query" in src


def test_revalidate_requires_all_deps_alive() -> None:
    """(6个审计员独立发现):捞回一份资料不能把「因别的资料被删/转机密而停用」的页放出来——否则刚建的 PIPL 删除权与机密隔离当场
    被自己拆掉。"""
    import inspect

    from poc_pharma.shared import topic_pages as tp
    src = inspect.getsource(tp.revalidate_by_source)
    assert "superseded_at IS NULL" in src and "sensitivity <> 'confidential'" in src
    assert "!= len(set(deps))" in src, "必须核对每个依赖源都健在才恢复"


def test_custom_jobs_migration_dedupes_first() -> None:
    """NULL→0 迁移前必须先去重——正是这个 bug 导致 NULL 行已重复堆积,直接 UPDATE 会撞唯一键 → _ensure 每次都炸 → 岗位功能永久
    瘫痪且不自愈。"""
    from poc_pharma.shared import custom_jobs
    s = custom_jobs._SCHEMA
    assert "DELETE FROM hr_custom_jobs a USING hr_custom_jobs b" in s
    assert s.index("DELETE FROM hr_custom_jobs") < s.index("UPDATE hr_custom_jobs SET enterprise_id=0")


def test_ddl_not_on_hot_read_path() -> None:
    """DDL 要 ACCESS EXCLUSIVE 锁,不能每次读都发——会把并发读堵在锁队列后。"""
    import inspect

    from poc_pharma.shared import experience_engine as ee
    from poc_pharma.shared import resume_screener as rs
    def _executes_ddl(fn) -> bool:
        """只看真正**执行**的 DDL(注释里提到 ALTER TABLE 不算)。"""
        return any("ALTER TABLE" in ln and not ln.strip().startswith("#")
                   for ln in inspect.getsource(fn).splitlines())
    assert not _executes_ddl(ee.list_reports)
    assert not _executes_ddl(rs.get_batch)
    assert not _executes_ddl(rs.decide_candidate)
    # 收进进程内一次性 helper
    assert "_ensure_reviewed_column" in inspect.getsource(ee.list_reports)
    assert "_ensure_decision_columns" in inspect.getsource(rs.get_batch)
