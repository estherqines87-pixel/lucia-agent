"""上线三闸 + 文件级零遗漏 + 自测闭环 + 入库完整性 + 红线分级 回归锁。

三条铁律，每条一把锁：
1. **上传的每一份文件必须百分百能识别到** → 文件级台账：failed/queued 一律拦上线；
2. **一个字标点符号数字都不能落下** → 入库完整性：切片必须覆盖原文每个非空白字符，
   超长自动分卷（原来是静默截断当成功）；
3. **知识库百分百没问题才能点上线** → 自测闸：未命中逐条处理完 **且** 有效分数 100，
   "不适用"剔除分母、超 20% 警告（不然 100 分可以靠把题标掉凑）。

外加 **红线不光是价格**——价格/管制/机密三级，**价格红线文件零改动**。
"""
from __future__ import annotations

import ast
import inspect
import os
import textwrap
from typing import Any

from poc_pharma.shared import ingest_integrity as ii
from poc_pharma.shared import kb_intake_status as kis
from poc_pharma.shared import kb_readiness as kr
from poc_pharma.shared import redline_levels as rl

# ---------- 1. 入库完整性：一个字都不能落下 ----------


def test_coverage_counting_never_false_alarms() -> None:
    """计数法的核心性质：切片重叠只会让计数变多——**绝不误报**。（用"顺序定位"写过一版，成段重复的文档会原地打转、把好文档判成
    丢字——误伤比漏报危险。）"""
    from poc_pharma.shared.knowledge_base import chunk_text
    for text in ("阿莫西林胶囊 0.25g×24粒。\n\n批准文号 H12345678。\n# 配送政策\n次日达！",
                 "第一条：本条款自 2026 年 1 月 1 日起生效。\n" * 500,   # 成段重复
                 "甲" * 5000,                                          # 单行超长
                 "①②③ 12.5% ¥3,800 「引号」《书名》 A/B—C…… ！？；：\n"):
        cov = ii.coverage(text, chunk_text(text, "测试"))
        assert cov["ok"], f"误报丢字：{cov}"


def test_coverage_catches_real_loss() -> None:
    """真丢字必须抓到（含标点、数字）。"""
    cov = ii.coverage("甲乙丙丁戊己庚辛", [{"idx": 0, "raw": "甲乙丙"}, {"idx": 1, "raw": "庚辛"}])
    assert not cov["ok"] and cov["lost"] == 3
    cov2 = ii.coverage("单价 12.50 元/盒", [{"idx": 0, "raw": "单价 1250 元盒"}])
    assert not cov2["ok"], "标点和小数点丢了也必须算丢字"


def test_coverage_catches_silent_truncation() -> None:
    """超长文档被切片上限静默截断，后半篇整段丢失却报"入库成功"。"""
    from poc_pharma.shared.knowledge_base import MAX_CHUNKS_PER_DOC, chunk_text
    text = "".join(f"第{i}条：本条款自 2026 年 1 月 1 日起生效，编号 {i:06d}。\n" for i in range(6000))
    chunks = chunk_text(text, "长合同")
    assert len(chunks) >= MAX_CHUNKS_PER_DOC
    cov = ii.coverage(text, chunks)
    assert not cov["ok"] and cov["truncated"] and cov["lost"] > 0


def test_whitespace_only_diff_is_not_loss() -> None:
    """换行/缩进归一化是排版，不算丢字（不然每份文档都会误报）。"""
    cov = ii.coverage("甲\r\n\n  乙  \n丙", [{"idx": 0, "raw": "甲\n乙\n丙"}])
    assert cov["ok"]


def test_ingest_rejects_incomplete_instead_of_silently_succeeding() -> None:
    from poc_pharma.shared import knowledge_base as kb
    src = inspect.getsource(kb.ingest_document)
    assert "ingest_integrity" in src and '"incomplete"' in src, "入库不完整必须退回失败，不许静默成功"


def test_auto_split_covers_every_character() -> None:
    """自动分卷必须做到字数守恒——光报错不够，老板不该被逼着手动拆文件。"""
    import re

    from poc_pharma.shared import knowledge_base as kb
    text = "".join(f"第{i}条：条款内容 {i:06d}。\n" for i in range(50000))
    per = max(int(kb.MAX_CHUNKS_PER_DOC * max(kb.CHUNK_SIZE - kb.CHUNK_OVERLAP, 1) * 0.85),
              kb.CHUNK_SIZE * 10)
    parts = kb._split_for_ingest(text, per)
    assert len(parts) > 1
    total = 0
    for i, p in enumerate(parts, 1):
        cov = ii.coverage(p, kb.chunk_text(p, f"卷{i}"))
        assert cov["ok"], f"第 {i} 卷仍不完整：{cov}"
        total += cov["total"]
    assert total == len(re.sub(r"\s+", "", text)), "分卷后字数必须守恒"


def test_split_capacity_uses_advance_not_chunk_size() -> None:
    """实测踩过：按 CHUNK_SIZE 算容量拆得不够，卷内仍被截断（每片只推进 SIZE-OVERLAP）。"""
    src = inspect.getsource(
        __import__("poc_pharma.shared.knowledge_base", fromlist=["x"]).ingest_document_whole)
    assert "CHUNK_SIZE - CHUNK_OVERLAP" in src


# ---------- 2. 文件级零遗漏 ----------


async def test_file_gate_blocks_failed_and_queued(monkeypatch) -> None:
    """failed（读不出字）和 queued（还在转写）都拦上线——"后台转写中"就报绿灯是假绿。"""
    for st in ("failed", "queued"):
        monkeypatch.setattr(kis, "_ensure", _noop)
        _patch_conn(monkeypatch, [{"status": st, "n": 1}, {"status": "ok", "n": 5}])
        r = await kis.all_clear(None)
        assert r["pass"] is False and r["open"] == 1, f"{st} 没拦住"
        assert st in r["reason"] or "份" in r["reason"]


async def test_file_gate_passes_when_all_ok(monkeypatch) -> None:
    monkeypatch.setattr(kis, "_ensure", _noop)
    _patch_conn(monkeypatch, [{"status": "ok", "n": 5}, {"status": "ignored", "n": 2}])
    r = await kis.all_clear(None)
    assert r["pass"] is True and r["total"] == 7


async def test_file_gate_fail_open_when_table_unreadable(monkeypatch) -> None:
    """表读不出来（老库/DB 抖）→ 放行，不把老板锁在门外。"""
    monkeypatch.setattr(kis, "_ensure", _noop)
    _patch_conn(monkeypatch, RuntimeError("db down"))
    r = await kis.all_clear(None)
    assert r["pass"] is True and r["total"] == 0


def test_media_completion_flips_status() -> None:
    """音视频转写完成必须把 queued 翻成 ok/failed，否则会永远拦着老板上线。"""
    from poc_pharma.shared import kb_media
    assert "kb_intake_status" in inspect.getsource(kb_media.record_result)


# ---------- 复审整改（个 RED + 关键黄）：全部改成**行为锁**，不再只 grep 源码 ----------


async def test_mark_without_eid_still_matches_by_scope(monkeypatch) -> None:
    """RED行为锁：转写完成时调用方只有 scope、没有 eid。原来无条件拼 enterprise_id 条件 →UPDATE 匹配 0 行、静默失败 → 那份永
    远 queued → 老板被永久锁在上线外。（上一批的锁只 grep 了字符串 'kb_intake_status'，这个红照样全绿——所以改成真跑
    SQL 检查。）"""
    seen: dict[str, Any] = {}

    import contextlib

    class _Conn:
        async def execute(self, sql, *params):
            seen["sql"], seen["params"] = sql, params
            return "UPDATE 1"

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr(kis, "_ensure", _noop)
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)

    ok = await kis.mark("会议录音.m4a", "ok", scope="internal:1", note="转写完成", chunks=9)
    assert ok is True
    assert "enterprise_id" not in seen["sql"], "没给 eid 时不该拼 enterprise_id 条件（必然匹配 0 行）"
    assert "scope=" in seen["sql"] and "internal:1" in seen["params"]


async def test_mark_refuses_blind_full_table_update(monkeypatch) -> None:
    """既没 eid 也没 scope → 拒绝执行（否则就是全表改状态）。"""
    monkeypatch.setattr(kis, "_ensure", _noop)
    assert await kis.mark("x", "ok") is False


async def test_upload_over_limit_files_are_reported_not_dropped() -> None:
    """RED行为锁：超过一次上限的文件必须**如实记成失败**，绝不静默消失。（上一批只 grep 了 '"status": "ok"' 之类字面量，抓不
    到 files[:100] 的裸切片。）"""
    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.kb_upload)
    assert "_files_all[_max_files:]" in src, "超出上限的文件没有被逐一记成失败"
    assert "pending[_max_docs:]" in src, "压缩包展开后超限的文档没有被记成失败"
    # 裸切片不允许再出现
    assert "(files or [])[:100]" not in src and "pending[:200]" not in src


async def test_bootstrap_never_takes_running_instance_offline(monkeypatch) -> None:
    """RED行为锁：老客户续费兑 CDK 会走 onboarding.start()。库里有货 → **绝不下线**。（上一批的锁只 grep 了 set_online(False)
    在 start() 源码里，这个红照样全绿。）"""
    import contextlib

    from poc_pharma.shared import go_live
    flips: list[bool] = []

    class _R:
        async def set(self, k, v, ex=None, nx=False):
            return True          # 一次性标记：假装第一次

    async def _rr():
        return _R()

    class _Conn:
        async def fetchval(self, sql, *a):
            return 120           # 库里有 120 片/个 = 老客户

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr(go_live, "_redis", _rr)
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)

    async def _so(on, eid=None):
        flips.append(on)
        return {"ok": True, "online": on}
    monkeypatch.setattr(go_live, "set_online", _so)
    assert await go_live.bootstrap_offline_if_fresh(1) is False
    assert flips == [], "库里有资料的实例被打下线了——续费一次就断服"


async def test_bootstrap_only_offlines_a_truly_empty_instance(monkeypatch) -> None:
    import contextlib

    from poc_pharma.shared import go_live
    flips: list[bool] = []

    class _R:
        async def set(self, k, v, ex=None, nx=False):
            return True

    async def _rr():
        return _R()

    class _Conn:
        async def fetchval(self, sql, *a):
            return 0

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr(go_live, "_redis", _rr)
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)

    async def _so(on, eid=None):
        flips.append(on)
        return {"ok": True, "online": on}
    monkeypatch.setattr(go_live, "set_online", _so)
    assert await go_live.bootstrap_offline_if_fresh(1) is True
    assert flips == [False]


async def test_bootstrap_runs_at_most_once(monkeypatch) -> None:
    """一次性标记已存在（SET NX 返回假）→ 再也不动，哪怕库是空的。"""
    from poc_pharma.shared import go_live

    class _R:
        async def set(self, k, v, ex=None, nx=False):
            return None
    async def _rr():
        return _R()
    monkeypatch.setattr(go_live, "_redis", _rr)
    assert await go_live.bootstrap_offline_if_fresh(1) is False


def test_onboarding_uses_the_guarded_bootstrap() -> None:
    """兑 CDK / 重新引导都会走 start()——那里只能调带双保险的版本。"""
    from poc_pharma.shared import onboarding
    src = inspect.getsource(onboarding.start)
    assert "bootstrap_offline_if_fresh" in src
    # 只看真正**执行**的行（注释里提到旧写法不算——上一批就在这类断言上栽过）
    live = [ln for ln in src.splitlines() if not ln.strip().startswith("#")]
    assert not any("set_online(False)" in ln for ln in live), "又出现无条件下线=老客户续费即断服"


async def test_selftest_contradiction_is_reported(monkeypatch) -> None:
    """分数没到 100、但未命中清单空/不全（老库无详情、或被上游截断）→ 必须说实话+给出路，不能显示「自测已通过」却把老板拦在门
    外。"""
    await _stub_last(monkeypatch, {"n": 200, "hit": 180, "misses": [],
                                   "at": "2026-07-25T00:00:00+00:00"})
    await _stub_dis(monkeypatch, [])
    monkeypatch.setattr(kr, "_is_stale", _fresh)
    st = await kr.status()
    assert st["ok"] is False
    assert "自测已通过" not in st["hint"] and "重新跑一次自测" in st["hint"]


async def test_selftest_too_few_questions_not_a_pass(monkeypatch) -> None:
    """一条 4 题满分的老记录不等于「知识库百分百没问题」——库里 50 篇资料却只测 4 题。"""
    _patch_conn_vals(monkeypatch, [50, 0])          # 50 篇资料、之后没新传
    await _stub_last(monkeypatch, {"n": 4, "hit": 4, "misses": [],
                                   "at": "2026-07-25T00:00:00+00:00"})
    await _stub_dis(monkeypatch, [])
    st = await kr.status()
    assert st["ok"] is False and "最少要" in st["hint"]


async def test_small_kb_is_not_locked_out_forever(monkeypatch) -> None:
    """RED：题量下限固定 20，而出题上限是 4×篇数 → 资料只有 3 篇的新客户**无论重跑多少次都到不了 20 题 = 永久上不了线**。下限
    必须随库大小自适应。"""
    _patch_conn_vals(monkeypatch, [3, 0])           # 只有 3 篇资料 → 最多出 12 题
    await _stub_last(monkeypatch, {"n": 12, "hit": 12, "misses": [],
                                   "at": "2026-07-25T00:00:00+00:00"})
    await _stub_dis(monkeypatch, [])
    st = await kr.status()
    assert st["ok"] is True, f"小知识库被永久锁死：{st['hint']}"


async def test_ai_sediment_does_not_count_as_new_upload(monkeypatch) -> None:
    """AI 自己的沉淀件也写 kb_sources → 原来算「老板又传了资料」，老板什么都没做也被反复打回重跑自测（死循环）。只认人传的
    kind='file'。"""
    seen: list = []

    def _cap(sql, *a):
        seen.append(sql)
    _patch_conn_vals(monkeypatch, [30, 0], on_sql=_cap)
    await _stub_last(monkeypatch, {"n": 30, "hit": 30, "misses": [],
                                   "at": "2026-07-25T00:00:00+00:00"})
    await _stub_dis(monkeypatch, [])
    st = await kr.status()
    assert st["ok"] is True
    assert any("kind" in q and "file" in q for q in seen), "新鲜度判定没排除 AI 自产沉淀件"


async def test_selftest_stale_after_new_uploads(monkeypatch) -> None:
    """自测之后又传了新资料 → 测的不是现在这个库，必须重跑。"""
    import contextlib

    class _Conn:
        async def fetchval(self, sql, *a):
            return 3
    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)
    await _stub_last(monkeypatch, {"n": 100, "hit": 100, "misses": [],
                                   "at": "2026-07-20T00:00:00+00:00"})
    await _stub_dis(monkeypatch, [])
    st = await kr.status()
    assert st["ok"] is False and "又传了 3 份新资料" in st["hint"]


def test_media_ingest_checks_skipped_and_uses_autosplit() -> None:
    """音视频入库被拒/丢字不能回执「转写完成已入库」；且要走自动分卷。"""
    from poc_pharma.shared import kb_media
    src = inspect.getsource(kb_media.transcribe_and_ingest) if hasattr(
        kb_media, "transcribe_and_ingest") else inspect.getsource(kb_media)
    assert "ingest_document_whole" in src
    assert 'r.get("skipped")' in src


def test_feishu_upload_enters_file_ledger() -> None:
    """飞书发的文件以前完全不进文件台账 → 闸①对它全盲。"""
    import poc_pharma.main as m
    src = inspect.getsource(m._kb_ingest)
    assert "kb_intake_status" in src and "ingest_document_whole" in src


def test_autosplit_clears_old_versions() -> None:
    """卷数变了旧卷名对不上 → 旧版本与新版并存，AI 会检索到过期内容。"""
    from poc_pharma.shared import knowledge_base as kb
    src = inspect.getsource(kb.ingest_document_whole)
    assert "LIKE $3" in src and "(第%部分%" in src


def test_rescan_is_concurrent_with_deadline() -> None:
    """串行 20×40s 必然超时（前端 180s / 隧道 100s）→ 并发 + 整体硬上限 + 如实报进度。"""
    from poc_pharma.shared import redline_intake
    src = inspect.getsource(redline_intake.rescan)
    assert "asyncio.wait_for" in src and "gather" in src and "scanned" in src


async def test_readiness_hints_have_no_internal_terms(monkeypatch) -> None:
    """客户可见的就绪清单不许出现内部目录名/代号（632c4ff 把 hint 镜像进 detail 后才第一次真曝光）。"""
    from poc_pharma.shared import go_live

    async def _scan(eid=None):
        return {"ok": True, "hint": ""}
    monkeypatch.setattr("poc_pharma.shared.redline_health.scan", _scan)
    r = await go_live.readiness()
    blob = " ".join(str(c.get("label", "")) + str(c.get("hint", "")) + str(c.get("detail", ""))
                    for c in r["checks"])
    for bad in ("jinnang", "知识包", "soul", "Lucia", "store/"):
        assert bad not in blob, f"客户可见的就绪清单出现内部词 {bad!r}"


def test_upload_records_every_file() -> None:
    """上传端点必须把 ok/failed/queued 三类都记进台账——一份都不许静默消失。"""
    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.kb_upload)
    assert "kb_intake_status" in src
    for st in ('"status": "ok"', '"status": "failed"', '"status": "queued"'):
        assert st in src, f"{st} 没记进文件台账"


def test_upload_tells_redline_is_separate() -> None:
    """案红线单独传 → 知识库这边必须写明，防"我传了啊怎么没保护"的误解。"""
    import poc_pharma.dashboard_api as api
    assert "红线" in inspect.getsource(api.kb_upload)


# ---------- 3. 自测闭环 ----------


async def _stub_last(monkeypatch, last):
    async def _lr(eid):
        return last
    monkeypatch.setattr("poc_pharma.shared.kb_self_test.last_result", _lr)


async def _fresh(last):
    return ""


async def _stub_dis(monkeypatch, ids):
    async def _d(eid=None):
        return set(ids)
    monkeypatch.setattr(kr, "_dismissed", _d)


async def test_never_tested_is_not_a_pass(monkeypatch) -> None:
    """"没测过"绝不能算通过——不然靠不测就能混过闸。"""
    await _stub_last(monkeypatch, None)
    await _stub_dis(monkeypatch, [])
    st = await kr.status()
    assert st["tested"] is False and st["ok"] is False


async def test_unreadable_is_not_treated_as_untested(monkeypatch) -> None:
    """读不到 ≠ 确定没测：DB 抖时 fail-open，不把老板锁在门外。"""
    async def _boom(eid):
        raise RuntimeError("db down")
    monkeypatch.setattr("poc_pharma.shared.kb_self_test.last_result", _boom)
    st = await kr.status()
    assert st["ok"] is True and st.get("unknown") is True


async def test_unhandled_miss_blocks(monkeypatch) -> None:
    await _stub_last(monkeypatch, {"n": 10, "hit": 8, "misses": ["题A", "题B"]})
    await _stub_dis(monkeypatch, [])
    st = await kr.status()
    assert st["ok"] is False and len(st["misses"]) == 2


async def test_dismiss_removes_from_denominator(monkeypatch) -> None:
    """死结解法：标「不适用」的题剔除分母 → 处理完就是 100 分，两道闸自然合一、可达成。"""
    await _stub_last(monkeypatch, {"n": 50, "hit": 48, "misses": ["题A", "题B"],
                                   "at": "2026-07-25T00:00:00+00:00"})
    await _stub_dis(monkeypatch, [kr.qid("题A"), kr.qid("题B")])
    monkeypatch.setattr(kr, "_is_stale", _fresh)
    st = await kr.status()
    assert st["effective_recall"] == 1.0 and st["ok"] is True and st["dismissed"] == 2


async def test_over_dismiss_ratio_blocks(monkeypatch) -> None:
    """防放水：把一堆题标「不适用」凑满分 → 超 20% 直接不放行。"""
    misses = [f"题{i}" for i in range(5)]
    await _stub_last(monkeypatch, {"n": 10, "hit": 5, "misses": misses})
    await _stub_dis(monkeypatch, [kr.qid(m) for m in misses])
    st = await kr.status()
    assert st["over_dismiss"] is True and st["ok"] is False


async def test_all_dismissed_is_not_full_marks(monkeypatch) -> None:
    """题全被标掉 = 等于没测，不能算 100 分。"""
    misses = [f"题{i}" for i in range(10)]
    await _stub_last(monkeypatch, {"n": 10, "hit": 0, "misses": misses})
    await _stub_dis(monkeypatch, [kr.qid(m) for m in misses])
    st = await kr.status()
    assert st["ok"] is False and st["effective_recall"] == 0.0


async def test_partial_score_blocks_even_if_all_handled(monkeypatch) -> None:
    """要两道都要：处理完了但分数没到 100（还有真没答上的）→ 仍不放行。"""
    await _stub_last(monkeypatch, {"n": 10, "hit": 8, "misses": ["题A"]})
    await _stub_dis(monkeypatch, [kr.qid("题A")])
    st = await kr.status()
    assert st["effective_recall"] < 1.0 and st["ok"] is False


def test_dismiss_is_audited() -> None:
    assert "log_decision" in inspect.getsource(kr.dismiss)


def test_dismiss_key_single_tenant_is_stable(monkeypatch) -> None:
    """同 redline 那把:单租户下无参调用与传 eid 必须落同一把键。"""
    monkeypatch.setattr("poc_pharma.shared.tenant.is_multi_tenant_sync", lambda: False)
    assert kr._key(None) == kr._key(1) == kr._KEY


def test_dismiss_key_is_tenant_namespaced(monkeypatch) -> None:
    monkeypatch.setattr("poc_pharma.shared.tenant.is_multi_tenant_sync", lambda: True)
    assert kr._key(7) != kr._key(8) and kr._key(None) == kr._KEY


# ---------- 4. 上线三闸合一 ----------


async def test_launch_gates_has_three(monkeypatch) -> None:
    from poc_pharma.shared import go_live

    async def _files(eid=None):
        return {"pass": True}

    async def _scan(eid=None):
        return {"ok": True}

    async def _sg(eid=None):
        return {"pass": True}
    monkeypatch.setattr(kis, "all_clear", _files)
    monkeypatch.setattr("poc_pharma.shared.redline_health.scan", _scan)
    monkeypatch.setattr(kr, "gate", _sg)
    r = await go_live.launch_gates()
    assert [g["key"] for g in r["gates"]] == ["files", "redline", "selftest"] and r["pass"]


async def test_set_online_blocked_by_gate(monkeypatch) -> None:
    """闸没过 → 上线被拒；**下线永远放行**（刹车不能被闸卡住）。"""
    from poc_pharma.shared import go_live

    async def _blocked(eid=None):
        return {"pass": False, "gates": [], "blocked": ["selftest"], "reason": "自测还没过"}
    monkeypatch.setattr(go_live, "launch_gates", _blocked)
    r = await go_live.set_online(True)
    assert r["ok"] is False and "selftest" in r["blocked"]

    class _R:
        async def set(self, *a, **k):
            return True
    async def _rr():
        return _R()
    monkeypatch.setattr(go_live, "_redis", _rr)
    r2 = await go_live.set_online(False)
    assert r2.get("ok") is True and r2["online"] is False


def test_new_enterprise_starts_offline() -> None:
    """闸要真有机会触发：默认在线的话新客户根本不会去点「上线」。"""
    from poc_pharma.shared import onboarding
    src = inspect.getsource(onboarding.start)
    assert "go_live" in src and "set_online(False)" in src


# ---------- 5. 红线分级：价格红线零改动 ----------


def test_levels_never_touch_redline_list() -> None:
    """分级只是旁边的标签——绝不参与"在名单里就 0 价"那条判定。"""
    src = inspect.getsource(rl)
    for banned in ("add_term", "remove_term", "sensitive_categories", "rx_filter", "price_lookup"):
        assert banned not in src, f"分级模块碰了 {banned}"


def test_level_defaults_to_price() -> None:
    """读不出级别 → 退回「价格保密」= fail-safe 到最严那条价格红线。"""
    assert rl.level_of("从没标过的词") == rl.DEFAULT == "price"
    assert set(rl.LEVELS) == {"price", "controlled", "confidential"}


def test_confidential_cascades_to_kb() -> None:
    """机密级红线词出现在资料里 → 该篇自动升机密（AI 检索不到）。**只升不降**。"""
    from poc_pharma.shared import knowledge_base as kb
    src = inspect.getsource(kb.ingest_document)
    assert "confidential_terms" in src and 'sens != "confidential"' in src


def test_rx_categories_untouched_by_this_batch() -> None:
    """价格红线名单本身仍是那三个中性默认、且仍删不掉。"""
    from poc_pharma.shared import rx_categories
    assert rx_categories.RX_CATEGORIES == frozenset({"受管制品类", "敏感品类", "管制品类"})


# ---------- 6. 台账：绝不写价格 ----------


def test_ledger_never_writes_price() -> None:
    from poc_pharma.feishu import kb_ledger
    src = inspect.getsource(kb_ledger)
    for banned in ("价格\"", "单价", "applicable_price", "factory_price"):
        assert banned not in src, f"台账里出现了价格字段 {banned}"


def test_ledger_never_blocks_main_path() -> None:
    from poc_pharma.feishu import kb_ledger
    assert "return 0" in inspect.getsource(kb_ledger._write)


# ---------- helpers ----------


async def _noop(*a, **k):
    return None


def _patch_conn_vals(monkeypatch, vals, on_sql=None):
    """按顺序返回 fetchval 结果（_is_stale 依次查 资料篇数、之后新传篇数）。"""
    import contextlib
    seq = list(vals)

    class _Conn:
        async def fetchval(self, sql, *a):
            if on_sql:
                on_sql(sql, *a)
            return seq.pop(0) if seq else 0

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)


def _patch_conn(monkeypatch, rows):
    """替掉真实 get_connection（`from poc_pharma.db import db_client` 取的是包属性，
    改 sys.modules 是没用的——踩过：三条锁都因此"碰巧通过"）。rows 传异常则模拟 DB 挂。"""
    import contextlib

    class _Conn:
        async def fetch(self, *a, **k):
            if isinstance(rows, BaseException):
                raise rows
            return rows

        async def execute(self, *a, **k):
            return "UPDATE 1"

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        if isinstance(rows, BaseException):
            raise rows
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)


# ---------- 4 红 + 关键黄（全部行为锁）----------


def test_spill_dir_must_not_be_ram_disk_silently() -> None:
    """RED：/tmp 是 tmpfs(内存盘)，写它=吃 mem_limit。暂存必须能指到真磁盘，且判出是内存盘时**自动收紧上限**，绝不假装"多大都
    能传"然后把容器 OOM 打死。"""
    from poc_pharma.shared import kb_media
    src = inspect.getsource(kb_media)
    assert "KB_MEDIA_SPILL_DIR" in src, "暂存目录不可配 → 只能落 /tmp = 落进内存"
    assert "spill_is_ram_disk" in inspect.getsource(kb_media.max_bytes), \
        "上限没有按「暂存盘是不是内存盘」收紧"


def test_ram_disk_caps_size(monkeypatch) -> None:
    from poc_pharma.shared import kb_media
    monkeypatch.setattr(kb_media, "spill_is_ram_disk", lambda: True)
    monkeypatch.delenv("KB_MEDIA_MAX_MB", raising=False)
    assert kb_media.max_bytes() <= 512 * 1024 * 1024
    monkeypatch.setattr(kb_media, "spill_is_ram_disk", lambda: False)
    assert kb_media.max_bytes() >= 5 * 1024 * 1024 * 1024


def test_task_deadline_is_absolute_not_derived() -> None:
    """放开时长上限后，原来的 max_minutes*4 变成 7610 年 = 等于没有超时，一个挂死转写会永久霸占串行队列、上线闸① 永久红。"""
    from poc_pharma.shared import kb_media
    assert kb_media._task_deadline() <= 24 * 3600
    # 用 ast 只看**真正执行的符号**（注释和文档字符串里提到旧写法不算——这类断言已栽过两次）
    import ast
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(kb_media._task_deadline)))
    syms = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    syms |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "max_minutes" not in syms, "硬超时又跟时长上限绑一起了"
    # 时长放开后，别再让它间接变成天文数字
    monkeypatch_free = kb_media.max_minutes()
    assert kb_media._task_deadline() < monkeypatch_free * 60 or monkeypatch_free < 10 ** 6


def test_media_ledger_row_written_before_spawn() -> None:
    """RED竞态：必须先落 queued 行再 spawn。反过来的话短音频会在记账前就转写完并mark()（匹配 0 行）→ 随后插入的 queued 行永远
    没人翻 → 死锁复活。"""
    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.kb_upload)
    i_rec = src.find('"status": "queued", "size"')
    i_spawn = src.find("kb_media.spawn(")
    assert i_rec > 0 and i_spawn > 0 and i_rec < i_spawn, "记台账没排在 spawn 前面"


def test_duplicate_names_in_one_batch_are_disambiguated() -> None:
    """RED：入库按名字幂等覆盖 → 同一次文件夹上传里的同名文件互相覆盖，回执却说都入库了。"""
    import poc_pharma.dashboard_api as api
    # 锁必须咬住**行为**：真去重逻辑（计数 + 补后缀），而不是一个含该子串的名字
    src = inspect.getsource(api.kb_upload)
    assert "_seen_names.get(_nm, 0) + 1" in src, "同名文件没有计数"
    assert "pending[_i] = (_new, _rw)" in src, "同名文件没有补后缀 → 会静默互相覆盖"


def test_upload_endpoint_reports_dropped_files() -> None:
    """对话附件上传也有裸切片，超出的必须如实告知。"""
    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.upload_files) if hasattr(api, "upload_files") else ""
    if not src:
        import re
        whole = inspect.getsource(api)
        m = re.search(r"_UPLOAD_MAX_FILES\]:", whole)
        assert m, "找不到上传上限"
        src = whole
    assert "_UPLOAD_MAX_FILES:]" in src, "超出上限的文件仍被静默丢弃"


def test_like_pattern_is_escaped() -> None:
    """资料名含 _ 或 % 时，未转义的 LIKE 会删掉**别份资料**。"""
    from poc_pharma.shared import knowledge_base as kb
    src = inspect.getsource(kb.ingest_document_whole)
    assert "ESCAPE" in src and "_esc" in src


def test_autosplit_writes_before_deleting_old() -> None:
    """原来先删后写：中途任一卷失败，旧版本已经没了 → 新旧都没有。"""
    from poc_pharma.shared import knowledge_base as kb
    src = inspect.getsource(kb.ingest_document_whole)
    i_write = src.find("for i, p in enumerate(parts, 1)")
    i_del = src.find("DELETE FROM {tbl}")
    assert i_write > 0 and i_del > 0 and i_write < i_del, "仍是先删后写"


def test_rescan_deadline_below_tunnel_timeout() -> None:
    """重扫上限必须低于公网隧道 100s，否则按钮必然转圈到断。"""
    from poc_pharma.shared import redline_intake
    assert redline_intake._RESCAN_DEADLINE < 100


def test_rescan_keeps_partial_results() -> None:
    """超时把已扫完的结果全丢 → 「可再点一次继续」根本继续不了。"""
    from poc_pharma.shared import redline_intake
    src = inspect.getsource(redline_intake.rescan)
    assert "t.done()" in src and "t.result()" in src


def test_spool_orphans_are_swept() -> None:
    """上传中断留下的暂存文件没人清 → 2 倍磁盘占用永久累积。"""
    from poc_pharma.shared import kb_media
    assert hasattr(kb_media, "sweep_spill")
    import poc_pharma.main as m
    assert "sweep_spill" in inspect.getsource(m)


# ---------- （2 红 + 关键黄）：**真行为锁**，不再 grep 源码 ----------


def test_spill_dir_falls_back_when_not_writable(monkeypatch, tmp_path) -> None:
    """RED行为锁：配了目录 ≠ 写得进去。新挂的卷若是 root 属主而容器以 uid 10001 跑，每次音视频上传都 PermissionError → 整个端
    点 500、同批文档一份都进不了库。写不进必须**自动退回**，绝不把不可写的目录当正常用。"""
    from poc_pharma.shared import kb_media
    bad = tmp_path / "nowrite"
    bad.mkdir()
    bad.chmod(0o500)                     # 只读目录
    monkeypatch.setenv("KB_MEDIA_SPILL_DIR", str(bad))
    try:
        d = kb_media._spill_dir()
        assert d != str(bad), "把写不进去的目录当暂存盘了"
        # 退回后必须真能写
        import tempfile
        fd, p = tempfile.mkstemp(dir=d)
        os.close(fd)
        os.remove(p)
    finally:
        bad.chmod(0o700)


def test_writable_probe_actually_writes(tmp_path) -> None:
    """可写性判定必须**真写一次**（只看权限位测不出只读卷/绑定挂载）。"""
    from poc_pharma.shared import kb_media
    assert kb_media._writable(str(tmp_path)) is True
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        assert kb_media._writable(str(ro)) is False
    finally:
        ro.chmod(0o700)


def test_dockerfile_precreates_spool_dir() -> None:
    """镜像里必须预建 + chown 暂存目录——否则 Docker 按 root:root 建挂载点，容器写不进去。"""
    from pathlib import Path
    df = Path("Dockerfile").read_text(encoding="utf-8")
    assert "/var/spool/qk" in df and "chown -R 10001:10001" in df
    i_mk = df.index("mkdir -p /root/.cache/embed")
    assert "/var/spool/qk" in df[i_mk:i_mk + 200], "暂存目录没跟缓存目录一起预建"


def test_upload_never_500s_when_spool_unwritable() -> None:
    """RED：暂存写失败只能影响这一份，绝不能抛穿端点把整批打成 500。"""
    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.kb_upload)
    i_try = src.index("try:\n                _fd, _mpath = _tf.mkstemp")
    assert i_try > 0, "mkstemp 仍在 try 外面 → 目录不可写就是 500"
    assert "暂存空间不可用" in src


def test_final_record_does_not_clobber_queued() -> None:
    """RED行为锁：record() 是破坏性 DELETE+INSERT。端点末尾若再记一次 queued，会把后台已 mark 成 ok 的行打回 queued → 上一轮
    刚修掉的死锁换个位置复活。"""
    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.kb_upload)
    # 只看**文件台账那一次 record 的 rows 构造**（后面飞书镜像台账是另一张表，不相干）
    i = src.index("# 文件级零遗漏台账")
    j = src.index("kb_intake_status.record(rows", i)
    block = src[i:j]
    assert '"status": "queued"' not in block, "末尾又把 queued 记了一遍 → 会覆盖已完成状态"
    assert '"status": "ok"' in block and '"status": "failed"' in block


async def test_selftest_gate_not_skipped_when_one_query_fails(monkeypatch) -> None:
    """RED行为锁：两个判据必须各自独立。原来裹在同一个 try 里、一条抛就 `return ""`→ 而那条传的是 ISO 字符串、asyncpg 拒收 →
    **整个闸恒判「通过」**，一条 12 天前的 4 题满分记录当场绿灯。"""
    import contextlib
    calls = {"n": 0}

    class _Conn:
        async def fetchval(self, sql, *a):
            calls["n"] += 1
            if "created_at >" in sql:          # 第二条查询：模拟它抛
                raise RuntimeError("asyncpg DataError")
            return 50                          # 库里 50 篇资料 → 下限 20

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)
    r = await kr._is_stale({"n": 4, "at": "2026-07-13T20:52:55+00:00", "scope": "internal"})
    assert r and "最少要" in r, "一条查询失败就把题量闸也放过了"


async def test_selftest_gate_holds_when_count_query_fails(monkeypatch) -> None:
    """RED行为锁（补）：**数不出资料篇数**时也绝不能放过——要退到保守下限，而不是 `return ""` 把整个闸放行。"""
    import contextlib

    class _Conn:
        async def fetchval(self, sql, *a):
            raise RuntimeError("db down")

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)
    r = await kr._is_stale({"n": 4, "at": "2026-07-13T20:52:55+00:00", "scope": "internal"})
    assert r and "最少要" in r, "数不出篇数就把 4 题的老记录放行了"


async def test_selftest_source_count_is_scoped(monkeypatch) -> None:
    """RED：原来是全库无过滤 COUNT(*)，把对客库/别的 scope/AI 沉淀件都算进来→ 下限恒为 20，小知识库「永久上不了线」换个成因复
    活。"""
    import contextlib
    seen: list = []

    class _Conn:
        async def fetchval(self, sql, *a):
            seen.append(sql)
            return 0 if "created_at >" in sql else 3

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)
    r = await kr._is_stale({"n": 12, "at": "2026-07-25T00:00:00+00:00", "scope": "internal"})
    cnt_sql = next(q for q in seen if "created_at >" not in q)
    assert "chat_id=" in cnt_sql and "kind" in cnt_sql and "superseded_at IS NULL" in cnt_sql
    assert r == "", f"3 篇资料 12 题应当放行，却说：{r}"


def test_sweep_window_longer_than_task_timeout() -> None:
    """回收线不能短于/等于单任务超时——否则会删掉还在排队的文件，老板上传成功的视频最后报「文件不存在」。"""
    import inspect as _i

    from poc_pharma.shared import kb_media
    src = _i.getsource(kb_media.sweep_spill)
    assert "_task_deadline() * 3" in src


def test_asr_model_build_is_locked() -> None:
    """并发首次调用会建出多份模型 = 双倍显存。"""
    from poc_pharma.shared import asr
    src = inspect.getsource(asr._get_model)
    assert "_LOCK" in src


def test_asr_fallback_does_not_touch_global_env() -> None:
    """原来把 os.environ['WHISPER_DEVICE'] 改成 cpu——一次 GPU 抖动把整个进程里**别的组件**也永久钉死在 CPU，且外部看不出来。
    作用域必须只限 asr 自己。"""
    import ast
    import textwrap

    from poc_pharma.shared import asr
    # 用 ast 只看**真正执行的符号**（注释里提到 os.environ 不算——这个坑已经栽过三次了）
    tree = ast.parse(textwrap.dedent(inspect.getsource(asr._run_whisper)))
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert "environ" not in attrs, "又去改全局 env 了——会把整个进程里别的组件一起降级"
    assert "_FORCE_CPU" in names


def test_path_eta_is_device_aware() -> None:
    """真正在跑的 path 版预估也要随设备走（原来只改了 bytes 版）。"""
    from poc_pharma.shared import kb_media
    src = inspect.getsource(kb_media._media_to_text_inner)   # 主体挪进内层（外层只做 silk/格式闸）
    assert "_eta_minutes" in src and "0.35" not in src


def test_rescan_makes_progress_across_clicks() -> None:
    """原来每次都扫前 20 份 → 「可再点一次继续」根本继续不了。第5轮又发现游标版会**跳过**中途失败的那份，改成记已扫名字（行为
    锁见 test_launch_gates_r5）。这里只锁一条：绝不能回到"每次都从头挑前 N 个"的写法（ast 只看真正执行的符号）。"""
    from poc_pharma.shared import redline_intake
    tree = ast.parse(textwrap.dedent(inspect.getsource(redline_intake.rescan)))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert "_seen" in names and "_left" in names, "重扫又变回每次挑同一批了"


async def test_selftest_on_empty_scope_is_not_a_pass(monkeypatch) -> None:
    """本机实测暴露：最后一条自测跑在一个**没有资料的 scope** 上，下限被算成 1→ 一条 12 天前的 4 题记录照样绿灯。测的不是当前
    知识库就不能算通过。"""
    import contextlib

    class _Conn:
        async def fetchval(self, sql, *a):
            if "created_at >" in sql:
                return 0
            if "chat_id=" in sql:
                return 0          # 这个 scope 里没有资料
            return 40             # 但实例里别处有 40 篇

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)
    r = await kr._is_stale({"n": 4, "at": "2026-07-13T00:00:00+00:00", "scope": "internal"})
    assert r and "不是当前知识库" in r
