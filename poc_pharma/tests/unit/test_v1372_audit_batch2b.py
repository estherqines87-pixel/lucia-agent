"""b 行为锁（A 正向子线 C-1~C-4 / 子线 D-1 / C 租户计费）。

- C-1 识别 / 整理循环：一个素材抛未捕获异常 ≠ 全企业停摆（那条记一次 internal 失败·退避·接着做下一条）；probe_path 从不抛
- hosted 画面 / 讲话识别：条件写回落地才扣积分（写回失败不扣·下一轮重做也不会扣两次）
- C-3 本地优先素材 `/frame?t=`：代理优先、不以原片存在为前提
- C-4 企业关了本机识图 / hosted 积分用完：界面有原因（flag_off / no_points），不再永远「识别中」
- D-1 被丢弃的回复（强制选工具没调→重试 / 新旗舰拒答）：agent 列=真实同事；原因只进留痕；面板不认识的代号并进「其他」
- 算力行带企业号（enterprise_id 列 + operator=ent:{企业}）→ 服务方后台按企业拆账归得到；三保险同一份 DDL；主键不动
- 服务方后台「按模型实测拆账」算力行有中文名
"""
from __future__ import annotations

import asyncio
import copy
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from poc_pharma import dashboard_api, media_library_api
from poc_pharma.shared import compute_billing as cb
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_library as ml
from poc_pharma.shared import media_organize as mo
from poc_pharma.shared import media_probe as mp
from poc_pharma.shared import media_proxy, usage_tracker
from poc_pharma.shared import media_shots as ms
from poc_pharma.shared import media_understand as mu
from poc_pharma.tests.unit.test_v1020_medialib_p1 import make_client, make_mem
from poc_pharma.tests.unit.test_v1020_probe import MemCS as ProbeMemCS
from poc_pharma.tests.unit.test_v1020_probe import MemLib as ProbeMemLib

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
SRC = ROOT / "frontend" / "src"


# ══ C-1 识别循环中毒 ═══════════════════════════════════════════════════════
async def test_c1_probe_path_内部出错也不抛_给unreadable失败结论(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "x.mp4"
    f.write_bytes(b"\x00" * 64)

    async def boom(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("畸形 ffprobe JSON")
    monkeypatch.setattr(mp, "_probe_av", boom)
    out = await mp.probe_path(f, label="x.mp4")
    assert (out["ok"], out["error"], out["tool"]) == (False, "unreadable", "ffprobe") and out["at"]

    async def unreadable(*_a: Any, **_k: Any) -> dict[str, Any]:
        return mp.failed("unreadable", "video")

    def raw_boom(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("partial_raw 也出错")
    monkeypatch.setattr(mp, "_probe_av", unreadable)
    monkeypatch.setattr(mp, "partial_raw", raw_boom)
    out2 = await mp.probe_path(f, label="x.braw", fmt="braw", transcode="video_raw")
    assert out2["ok"] is False and out2["error"] == "unreadable"


@pytest.fixture
def lib(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[ProbeMemCS, ProbeMemLib]:
    c = ProbeMemCS()
    b = ProbeMemLib(c)
    monkeypatch.setattr(cs, "_backend", c)
    monkeypatch.setattr(ml, "_backend", b)
    monkeypatch.setattr(ml, "PAUSE_S", 0.0)
    monkeypatch.setenv("CONTENT_MEDIA_DIR", str(tmp_path / "content"))
    return c, b


async def test_c1_识别循环_一个素材抛异常_记失败继续做下一条_退避到上限(lib: tuple[ProbeMemCS, ProbeMemLib],
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    c, b = lib
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "x"})
    ddir = cs.media_dir(7, d["id"])
    media = []
    for mid, sha in (("m_00000000bad0", "a" * 64), ("m_00000000600d", "b" * 64)):
        (ddir / f"{mid}.wav").write_bytes(b"RIFF" + b"\x00" * 60)
        media.append({"id": mid, "kind": "audio", "name": f"{mid}.wav", "rel_path": f"7/{d['id']}/{mid}.wav",
                      "sha256": sha, "label": f"{mid}.wav"})
    c.rows[d["id"]]["media"] = media
    calls: list[str] = []

    async def fake_probe(path: Path, **_k: Any) -> dict[str, Any]:
        calls.append(path.name)
        if "bad0" in path.name:
            raise RuntimeError("识别中毒")
        return {**mp.failed("", "audio"), "ok": True, "error": "", "at": ml._now()}
    monkeypatch.setattr(mp, "probe_path", fake_probe)
    assert await ml.index_once() == 2 and len(calls) == 2, "中毒那条不拦住后面那条"
    bad, good = c.rows[d["id"]]["media"]
    assert (bad["probe"]["ok"], bad["probe"]["error"], bad["probe"]["tries"]) == (False, "internal", 1)
    assert good["probe"]["ok"] is True
    assert await ml.index_once() == 0                       # 退避中：不马上重试、也不再抛
    bad["probe"]["at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds")
    assert await ml.index_once() == 1 and c.rows[d["id"]]["media"][0]["probe"]["tries"] == 2
    c.rows[d["id"]]["media"][0]["probe"]["tries"] = ml.MAX_TRIES
    assert await b.pending(mp.PROBE_VERSION, ml.MAX_TRIES, 10) == [], "到上限：不再进清单"
    # 期间素材被换：失败结论也带条件写回（写不进去不抛）
    assert await ml._mark_failed(7, d["id"], {**media[0], "sha256": "0" * 64}, "internal") is False


async def test_c1_整理循环_一个素材抛异常_记失败继续做下一条(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    c, _s = make_mem(monkeypatch, tmp_path)
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "x"})
    ddir = cs.media_dir(7, d["id"])
    media = []
    for mid, sha in (("m_00000000bad0", "a" * 64), ("m_00000000600d", "b" * 64)):
        (ddir / f"{mid}.mp4").write_bytes(b"\x00" * 64)
        media.append({"id": mid, "kind": "video", "name": f"{mid}.mp4", "rel_path": f"7/{d['id']}/{mid}.mp4",
                      "sha256": sha, "probe": {"ok": True, "kind": "video", "audio": []}})
    c.rows[d["id"]]["media"] = media

    async def fake_an(path: Path, probe: dict[str, Any], should_stop: Any = None) -> tuple[dict[str, Any], list[Any]]:
        if "bad0" in path.name:
            raise RuntimeError("整理中毒")
        return ({"v": ms.P1_VERSION, "ok": True, "error": "", "at": mo._now(), "kind": "video", "shots": [],
                 "waste": []}, [])
    monkeypatch.setattr(ms, "analyze_video", fake_an)
    assert await mo.run_once() == 2
    bad, good = c.rows[d["id"]]["media"]
    assert (bad["sift"]["p1"]["ok"], bad["sift"]["p1"]["error"], bad["sift"]["p1"]["tries"]) == (False, "internal", 1)
    assert mo.stage_state(bad["sift"], "p1") == "wait" and good["sift"]["p1"]["ok"] is True
    assert await mo.run_once() == 0                         # 退避中不重试、不抛
    # 让路异常仍照旧向上抛（整轮停·不记失败）
    async def yield_(*_a: Any, **_k: Any) -> tuple[dict[str, Any], list[Any]]:
        raise ms.YieldedError()
    monkeypatch.setattr(ms, "analyze_video", yield_)
    c.rows[d["id"]]["media"][0]["sift"]["p1"]["retry_at"] = "2000-01-01T00:00:00+00:00"
    assert await mo.run_once() == 0
    assert c.rows[d["id"]]["media"][0]["sift"]["p1"]["tries"] == 1, "让路不算失败次数"


# ══ 先写回后扣分 ═══════════════════════════════════════════════
async def test_c2_hosted识别_写回落地才扣积分_写回失败不扣(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    c, s = make_mem(monkeypatch, tmp_path)
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "x"})
    ddir = cs.media_dir(7, d["id"])
    (ddir / "m_00000000c1ea.mp4").write_bytes(b"\x00" * 64)
    m = {"id": "m_00000000c1ea", "kind": "video", "name": "m_00000000c1ea.mp4", "rel_path": f"7/{d['id']}/m_00000000c1ea.mp4",
         "sha256": "c" * 64, "probe": {"ok": True, "kind": "video", "audio": [{"codec": "aac"}]},
         "sift": {"v": mo.SIFT_VERSION, "at": "2026-10-25T00:00:00+00:00",
                  "p1": {"v": ms.P1_VERSION, "ok": True, "shots": []}}}
    c.rows[d["id"]]["media"] = [m]
    charged: list[tuple[int, dict[str, Any]]] = []

    async def fake_charge(eid: int, **kw: Any) -> int:
        charged.append((eid, kw))
        return 1

    async def fake_vis(path: Path, m: dict[str, Any], p1: Any, *, frames: int, should_stop: Any = None) -> dict[str, Any]:
        return {"v": mu.VIS_VERSION, "ok": True, "error": "", "frames": 3, "tags": [], "desc": ""}

    async def fake_speech(path: Path, *, purpose: str, should_stop: Any = None, wait_s: float = 0) -> tuple[dict[str, Any], list[Any]]:
        return ({"v": mu.ASR_VERSION, "ok": True, "error": "", "state": "done", "lang": "zh", "dur": 120.0},
                [{"s": 0, "e": 3, "t": "你好"}])
    monkeypatch.setattr(cb, "charge_media_ai", fake_charge)
    monkeypatch.setattr(mu, "visual", fake_vis)
    monkeypatch.setattr(mu, "speech", fake_speech)
    real_write = s.write_sift

    async def no_write(*_a: Any, **_k: Any) -> bool:
        return False
    # ① 写回失败（期间素材被换 / 别人先写）：识别白做、一分不扣
    monkeypatch.setattr(s, "write_sift", no_write)
    assert await mo.run_stage(7, d["id"], copy.deepcopy(m), "vis", {"frames": 3}) is False
    assert await mo.run_stage(7, d["id"], copy.deepcopy(m), "asr", {"speech": "background"}) is False
    assert charged == []
    # ② 写回落地：各扣一次（画面按张、讲话按分钟）
    monkeypatch.setattr(s, "write_sift", real_write)
    assert await mo.run_stage(7, d["id"], copy.deepcopy(m), "vis", {"frames": 3}) is True
    fresh = copy.deepcopy(c.rows[d["id"]]["media"][0])
    assert await mo.run_stage(7, d["id"], fresh, "asr", {"speech": "background"}) is True
    assert charged == [(7, {"images": 3}), (7, {"audio_minutes": 2.0})]
    assert (await s.get_transcript(7, d["id"], m["id"]))["segs"][0]["t"] == "你好"
    # 源码顺序锁：唯一一处扣分在条件写回之后
    src = (BACK / "shared/media_organize.py").read_text(encoding="utf-8")
    assert src.count("compute_billing.charge_media_ai(") == 1
    assert src.index("ok = await _backend.write_sift(") < src.index("await compute_billing.charge_media_ai(eid, **bill)")


# ══ C-3 本地优先素材取帧 ═══════════════════════════════════════════════════
async def test_c3_本地优先素材_取帧走代理_不以原片为前提(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    c, _s = make_mem(monkeypatch, tmp_path)
    tc, _who = make_client(monkeypatch)
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "x"})
    sha = "e" * 64
    proxy = cs.media_dir(7, d["id"]) / media_proxy.name_for(sha)
    proxy.write_bytes(b"\x00" * 64)
    m = {"id": "m_00000000a0ca", "kind": "video", "name": "", "rel_path": "", "sha256": sha, "label": "本地.mp4", "size": 1,
         "local": {"holders": ["ag1"], "labels": {"ag1": "小陈的电脑"}, "by": "emp@x", "at": "2026-10-25T00:00:00+00:00"},
         "probe": {"ok": True, "kind": "video", "audio": []}}
    c.rows[d["id"]]["media"] = [m]
    assert mo.media_file(7, d["id"], m) is None, "原片在员工电脑上，服务器没有"
    assert media_proxy.ready_path(7, d["id"], m) is not None
    seen: list[Path] = []

    async def fake_grab(path: Path, t: float, probe: dict[str, Any], side: int = 640) -> bytes:
        seen.append(Path(path))
        return b"\xff\xd8\xff"
    monkeypatch.setattr(mu, "grab_frame", fake_grab)
    r = tc.get(f"/api/content/drafts/{d['id']}/media/{m['id']}/frame", params={"t": 1.5})
    assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"
    assert [p.resolve() for p in seen] == [proxy.resolve()]
    # 代理没传上来：仍是 404（不抛）
    proxy.unlink()
    assert tc.get(f"/api/content/drafts/{d['id']}/media/{m['id']}/frame", params={"t": 1.5}).status_code == 404


# ══ C-4 永远「识别中」无解释 ═════════════════════════════════════════════
async def test_c4_企业关了本机识图或积分用完_界面给原因_三端文案齐(monkeypatch: pytest.MonkeyPatch) -> None:
    async def plan_full() -> dict[str, Any]:
        return {"tier": "full", "reason": "ok", "visual": True, "speech": "background"}

    async def no(_eid: Any) -> bool:
        return False

    async def yes(_eid: Any) -> bool:
        return True
    monkeypatch.setattr(mo, "current_plan", plan_full)
    monkeypatch.setattr(cb, "allowed", yes)
    monkeypatch.setattr(mo, "_local_ok", lambda eid: False)
    assert await media_library_api._ai_state(7) == {"tier": "p1", "reason": "flag_off"}
    monkeypatch.setattr(mo, "_local_ok", lambda eid: True)
    monkeypatch.setattr(cb, "allowed", no)
    assert await media_library_api._ai_state(7) == {"tier": "p1", "reason": "no_points"}
    monkeypatch.setattr(cb, "allowed", yes)
    assert await media_library_api._ai_state(7) == {"tier": "full", "reason": "ok"}
    # 全机档位本来就不够：说全机的原因
    async def plan_p1() -> dict[str, Any]:
        return {"tier": "p1", "reason": "low_memory"}
    monkeypatch.setattr(mo, "current_plan", plan_p1)
    monkeypatch.setattr(mo, "_local_ok", lambda eid: False)
    assert await media_library_api._ai_state(7) == {"tier": "p1", "reason": "low_memory"}
    # 两种原因三端都有人话：后端 REASONS / 前端 AI_REASON（p1 档显示它而不是「还在识别中」）/ 英·马词典
    assert mu.REASONS["no_points"] and mu.REASONS["flag_off"]
    sift = (SRC / "MediaSift.tsx").read_text(encoding="utf-8")
    assert 'no_points: "积分不足，充值后自动继续识别画面和讲话"' in sift and 'flag_off: "本企业关闭了本机识图"' in sift
    assert 'ai && (ai.tier === "p1" || ai.tier === "off")' in sift
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        assert '"积分不足，充值后自动继续识别画面和讲话":' in (SRC / name).read_text(encoding="utf-8"), name
    api = (BACK / "media_library_api.py").read_text(encoding="utf-8")
    assert api.count("await _ai_state(eid)") == 2 and "await _ai_state()" not in api


# ══ D-1 被丢弃的回复 → 顾客可见面 ═════════════════════════════════════════
async def test_d1_被丢弃的回复入账_agent列是真实同事_原因只进留痕_面板不认识的并进其他(
        monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.shared.observability as obs
    from poc_pharma.shared.operator_context import current_agent
    captured: dict[str, Any] = {}
    logged: list[tuple[str, dict[str, Any]]] = []

    async def fake_persist(operator: str, agent: str, in_t: int, out_t: int, cache_r: int, pts: int = 0,
                           cost_micro: int = 0, model: str = "", **kw: Any) -> None:
        captured.update(agent=agent, in_t=in_t)
    monkeypatch.setattr(usage_tracker, "_persist", fake_persist)
    monkeypatch.setattr(obs, "log_decision", lambda ev, **kw: logged.append((ev, kw)))
    resp = SimpleNamespace(model="claude-opus-5-5", usage=SimpleNamespace(
        input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0))
    usage_tracker.record(resp, "sales", reason="compat_retry")
    await asyncio.sleep(0.01)
    assert captured == {"agent": "sales", "in_t": 10}, "agent 列=同事代号，不是技术标签"
    assert logged == [("llm_usage_discarded", {"agent": "sales", "reason": "compat_retry", "in_tokens": 10, "out_tokens": 5})]
    logged.clear()
    usage_tracker.record(resp, "sales")
    await asyncio.sleep(0.01)
    assert logged == [], "正常入账不留这条"
    # caller_agent：contextvar 里的同事；拿不到 → 空串（账本 note 成「AI 同事服务」·不在册代号统一回落这句、面板归「其他」）
    tok = current_agent.set("concierge")
    try:
        assert usage_tracker.caller_agent() == "concierge"
    finally:
        current_agent.reset(tok)
    assert usage_tracker.caller_agent() == "" and usage_tracker._usage_note("", 1, 1) == "AI 同事服务"
    # 源码锁：两处入账都带真实同事 + reason，不再把 compat_retry / refusal 当 agent
    for mod in ("llm_client.py", "llm_fallback.py"):
        src = (BACK / "shared" / mod).read_text(encoding="utf-8")
        assert 'usage_tracker.record(resp, "' not in src and "usage_tracker.caller_agent()" in src, mod
    # 老板面板「钱花在哪」：不认识的代号并进「其他」（前端词典有「其他」的英 / 马译文）
    for code in ("compat_retry", "refusal", "reviewer_pre", "judge", "media_ai", "render", "", None):
        assert dashboard_api._cost_agent_bucket(code) == "其他", code
    for code in ("sales", "orchestrator", "concierge", "secretary", "team_feed", "constant"):
        assert dashboard_api._cost_agent_bucket(code) == code
    assert dashboard_api._cost_is_human("ou_x") and not dashboard_api._cost_is_human("")
    assert not dashboard_api._cost_is_human("ent:7"), "算力行的企业占位不算「人主动用」"
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        assert '"其他":' in (SRC / name).read_text(encoding="utf-8")
    api = (BACK / "dashboard_api.py").read_text(encoding="utf-8")
    assert 'a = _cost_agent_bucket(r["agent"])' in api and 'str(r["agent"] or "其他")' not in api


# ══ 算力行归企业 ═════════════════════════════════════════════════════
async def test_c1b_算力行带企业号_服务方后台按企业拆账归得到_三保险同DDL_主键不动(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.db.db_client as db_client
    from poc_pharma.shared import synthetic
    sqls: list[tuple[str, tuple[Any, ...]]] = []

    class _Conn:
        async def execute(self, sql: str, *args: Any) -> None:
            sqls.append((sql, args))

    @asynccontextmanager
    async def fake_conn() -> Any:
        yield _Conn()

    async def no_syn(_r: Any = None) -> frozenset[int]:
        return frozenset()
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    monkeypatch.setattr(usage_tracker, "_CW_COL_READY", False)
    monkeypatch.setattr(synthetic, "eids", no_syn)
    await cb._record_usage("render", 26, 123456, 7)
    assert any(x[0] == usage_tracker.ENT_COL_DDL for x in sqls), "写前自愈补列（三保险之一）"
    ins = [x for x in sqls if x[0].startswith("INSERT INTO vendor_usage")]
    assert len(ins) == 1 and "enterprise_id" in ins[0][0]
    assert ins[0][1][1:] == ("render", 26, 123456, "ent:7", 7)
    assert "ON CONFLICT (day, instance_id, operator, agent, model)" in ins[0][0]
    # 巡检测试企业：写 synthetic: 前缀 = 不进任何服务方后台统计
    async def syn(_r: Any = None) -> frozenset[int]:
        return frozenset({7})
    monkeypatch.setattr(synthetic, "eids", syn)
    sqls.clear()
    await cb._record_usage("media_ai", 1, 10, 7)
    assert sqls[-1][1][4] == "synthetic:7"
    # 归属不明：与原来一样 operator 空、企业 NULL
    sqls.clear()
    await cb._record_usage("render", 0, 10, None)
    assert sqls[-1][1][4:] == ("", None)
    # 两处扣分都把企业号传进来；聚合查询按「行上企业号 → operator→企业」归
    cbs = (BACK / "shared/compute_billing.py").read_text(encoding="utf-8")
    assert cbs.count("int(round(cost * 1_000_000)), int(eid))") == 2
    ut = (BACK / "shared/usage_tracker.py").read_text(encoding="utf-8")
    assert ut.count("COALESCE(v.enterprise_id, u.enterprise_id)") >= 7
    assert "u.enterprise_id AS eid" not in ut.split("async def member_agent_usage")[0]
    # 三保险同一份 DDL + 主键不动（存量行与 ON CONFLICT 目标都不变）
    mig = (BACK / "db/migrations/0022_vendor_usage_enterprise.sql").read_text(encoding="utf-8")
    schema = (BACK / "db/schema.sql").read_text(encoding="utf-8")
    assert "ALTER TABLE vendor_usage ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;" in mig
    assert usage_tracker.ENT_COL_DDL == "ALTER TABLE vendor_usage ADD COLUMN IF NOT EXISTS enterprise_id INTEGER"
    assert re.search(r"enterprise_id\s+INTEGER,", schema)
    assert "PRIMARY KEY (day, instance_id, operator, agent, model)" in schema


async def test_c1b_按企业聚合_行上企业号优先_只读连接补不了列也不拦查询(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.db.db_client as db_client

    class _Conn:   # 只有 fetch（没有 execute）：自愈补列失败不拦查询
        async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
            assert "GROUP BY COALESCE(v.enterprise_id, u.enterprise_id)" in sql
            return [{"eid": 7, "calls": 3, "in_t": 0, "out_t": 0, "cache_r": 0, "pts": 26, "cost_micro": 123456},
                    {"eid": None, "calls": 1, "in_t": 0, "out_t": 0, "cache_r": 0, "pts": 0, "cost_micro": 10}]

    @asynccontextmanager
    async def fake_conn() -> Any:
        yield _Conn()
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    monkeypatch.setattr(usage_tracker, "_CW_COL_READY", False)
    rows = await usage_tracker.usage_by_enterprise(30)
    assert [r["enterprise_id"] for r in rows] == [7, None] and rows[0]["points"] == 26
