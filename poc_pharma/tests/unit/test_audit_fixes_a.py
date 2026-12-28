"""A·安全红线 回归锁。

每条锁一个具体铁律,撤掉修复必红:
1. 深研两端点 scope 必须过 _kb_scope(禁客户端指定别家库·自动沉淀=跨企业写)
2. memory_router L9 只注入 confirmed(fail-to-human 的东西不进 AI 脑子)·买断门取消、所有企业都注入
3. 主题页失效通道:取代/删除/转机密三处联动,捞回/转回对称恢复
4. 试用状态机:11-12 计费只按积分·两条旧锁改成「试用清列与 setter 都已删」
5. 内部代号不得以明文字面量出厂(出厂闸⑥零容忍)
6. 价格红线文本侧清洗:品名+价格同现→抹价(补 filter_rx_price 在纯文本链路上的空转)
7. 两个新多模态入口必须过 injection_guard
"""
from __future__ import annotations

import inspect
import io
import tokenize

import pytest

# ---------- 1. 深研 scope 跨企业写 ----------

def test_research_endpoints_use_kb_scope() -> None:
    import poc_pharma.dashboard_api as api
    for fn in (api.kb_research, api.kb_research_stream):
        src = inspect.getsource(fn)
        assert "_kb_scope" in src, fn.__name__
        assert 'body or {}).get("scope")' not in src, f"{fn.__name__} 仍直取请求体 scope"


# ---------- 2. L9 只注入 confirmed（买断门取消） ----------

def test_l9_confirmed_only_no_paid_gate() -> None:
    from poc_pharma.shared import memory_router
    src = inspect.getsource(memory_router._src_experience)
    # 计费只按积分：原锁「L9 必须过买断门」改写——所有企业都注入，扣钱在用量入账处
    assert "experience_allowed" not in src, "L9 还在按进化包门控（付费档位已取消）"
    assert 'status") == "confirmed"' in src, "L9 注入了未确认(inbox/draft)的经验"


async def test_l9_ignores_paid_gate_even_if_patched_false(monkeypatch) -> None:
    """就算有人把 experience_allowed 改回 False，L9 也照常注入已确认经验（不再看付费档位）。"""
    from poc_pharma.shared import memory_router

    async def _denied():
        return False
    monkeypatch.setattr("poc_pharma.shared.soul_evolution.experience_allowed", _denied)

    async def _reports(eid, limit=20):
        return [{"title": "已确认经验", "status": "confirmed", "won_count": 1, "lost_count": 0}]
    monkeypatch.setattr("poc_pharma.shared.experience_engine.list_reports", _reports)
    scope = memory_router.MemScope(agent="sales", enterprise_id=1)
    assert "已确认经验" in await memory_router._src_experience(scope, "")


async def test_l9_skips_unconfirmed(monkeypatch) -> None:
    from poc_pharma.shared import memory_router

    async def _ok():
        return True
    monkeypatch.setattr("poc_pharma.shared.soul_evolution.experience_allowed", _ok)

    async def _reports(eid, limit=20):
        return [
            {"title": "待老板确认·3条存疑", "status": "inbox", "won_count": 0, "lost_count": 0},
            {"title": "储备未吸收", "status": "draft", "won_count": 1, "lost_count": 1},
            {"title": "已确认经验", "status": "confirmed", "won_count": 2, "lost_count": 1},
        ]
    monkeypatch.setattr("poc_pharma.shared.experience_engine.list_reports", _reports)
    out = await memory_router._src_experience(memory_router.MemScope(agent="sales", enterprise_id=1), "")
    assert "已确认经验" in out
    assert "待老板确认" not in out and "储备未吸收" not in out


# ---------- 3. 主题页失效通道 ----------

def test_topic_page_invalidation_wired_three_places() -> None:
    from poc_pharma.shared import kb_supersession, knowledge_base, topic_pages
    assert hasattr(topic_pages, "invalidate_by_source")
    assert hasattr(topic_pages, "revalidate_by_source")
    # 取代 → 失效;捞回 → 恢复
    assert "invalidate_by_source" in inspect.getsource(kb_supersession.mark_superseded)
    assert "revalidate_by_source" in inspect.getsource(kb_supersession.restore_source)
    # 删除 → 失效(PIPL 删除权)
    assert "invalidate_by_source" in inspect.getsource(knowledge_base.delete_source)
    # 转机密 → 失效;转回 → 恢复
    sens_src = inspect.getsource(knowledge_base.set_sensitivity)
    assert "invalidate_by_source" in sens_src and "revalidate_by_source" in sens_src


def test_invalidate_only_touches_dependent_ok_pages() -> None:
    from poc_pharma.shared import topic_pages
    src = inspect.getsource(topic_pages.invalidate_by_source)
    assert "position($2 in source_names)" in src, "必须按依赖来源反查,不能全表停用"
    assert "quality='ok'" in src


# ---------- 4. 试用状态机：三个 SKU 一起取消 ----------

def test_evolution_research_trial_setters_removed() -> None:
    """setter 本身已删（付费档位取消），留着=厂商还能「卖」已取消的 SKU。"""
    from poc_pharma.shared import webauth
    for name in ("set_enterprise_evolution", "set_enterprise_research", "start_enterprise_trial"):
        assert not hasattr(webauth, name), name


# ---------- 5. 内部代号不得明文出厂(出厂闸⑥) ----------

@pytest.mark.parametrize("mod_path", [
    "poc_pharma/shared/external_kb_guard.py",
    "poc_pharma/shared/identity_guard.py",
])
def test_no_plaintext_codename_literals(mod_path) -> None:
    """出厂闸⑥同款 tokenize 扫描:STRING token 里不得出现内部代号(会阻断打包/被 grep 直读)。"""
    codenames = ("知识包", "后台", "复核", "巡查", "模拟中央", "秘书接入")
    src = open(mod_path, encoding="utf-8").read()
    hits = [t.start[0] for t in tokenize.generate_tokens(io.StringIO(src).readline)
            if t.type == tokenize.STRING and any(w in t.string for w in codenames)]
    assert not hits, f"{mod_path} 第 {hits} 行有明文内部代号字面量"


# ---------- 6. 价格红线文本侧清洗(补空转) ----------

async def test_rx_scrub_scrubs_price_when_rx_name_present(monkeypatch) -> None:
    from poc_pharma.shared import rx_scrub

    async def _names():
        return {"阿莫西林"}
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _names)
    out = await rx_scrub.scrub_text("阿莫西林胶囊协议价:12.5元,走资质渠道")
    assert "12.5" not in out and "【依规不显示】" in out


async def test_rx_scrub_keeps_otc_price(monkeypatch) -> None:
    from poc_pharma.shared import rx_scrub

    async def _names():
        return {"阿莫西林"}
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _names)
    out = await rx_scrub.scrub_text("维生素C片零售价:29元")
    assert "29" in out


async def test_rx_scrub_no_names_returns_original(monkeypatch) -> None:
    """名单取不到 → 原样返回(不误杀);承重门与数据层 null 仍在。"""
    from poc_pharma.shared import rx_scrub

    async def _boom():
        raise RuntimeError("db down")
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _boom)
    assert await rx_scrub.scrub_text("零售价:29元") == "零售价:29元"


def test_text_paths_wired_to_rx_scrub() -> None:
    """三条纯文本落库链路必须接文本侧清洗(filter_rx_price 在这些链路上是空转的)。"""
    from poc_pharma.shared import deep_research, experience_engine
    assert "rx_scrub" in inspect.getsource(experience_engine._analyze_locked)
    assert "rx_scrub" in inspect.getsource(experience_engine.update_report_items)
    assert "rx_scrub" in inspect.getsource(deep_research.research)


# ---------- 7. 新多模态入口过注入防护 ----------

def test_new_upload_entries_have_injection_guard() -> None:
    import poc_pharma.dashboard_api as api
    from poc_pharma.shared import redline_intake
    assert "injection_guard" in inspect.getsource(api.experience_extract_file)
    # 双角度识别改版后入口是 propose（propose_terms 只是转发的旧接口）——锁跟到真入口
    assert "injection_guard" in inspect.getsource(redline_intake.propose)
    assert "propose(" in inspect.getsource(redline_intake.propose_terms), "旧接口必须走过防护那条路"
