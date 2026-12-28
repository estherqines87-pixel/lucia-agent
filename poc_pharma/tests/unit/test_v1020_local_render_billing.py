"""算力计费锁（服务端在我们这里的客户，服务器出片按出片时长扣积分、素材 AI 识别按用量扣积分·私有化不收）。

覆盖：部署形态判定（只看服务器配置·钉了 INSTANCE_ENTERPRISE_ID 恒私有化）· 本地优先默认值 · 成本公式（与 render_budget_s 同一
工作量公式·机器时价 × 耗时 × 加价 ÷ 锚点）· 私有化不扣分且不碰钱包 · hosted 扣分口径（reason / 积分明细只写「视频出片」「素材识别」）·
识别不足 1 分先累计 · 402 / 透支封顶同一个 points_state 判定 · 服务方后台单价（服务方后台 > env > 默认·范围校验）·
客户可见文案无禁词且三语齐全。
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import compute_billing as cb
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import hosting, points, runtime_flags, tenant
from poc_pharma.shared import media_organize as mo
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_local_render as base

mem = cc.mem
env = base.env
EMP = cc.EMP
SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


@pytest.fixture
def money(monkeypatch: pytest.MonkeyPatch) -> None:
    """好算的测试口径（不是真值）：汇率 3、加价 2、锚点 0.5 → 1 美元成本 = 12 积分；机器 $36/h = 每秒 $0.01。"""
    for k, v in (("POINTS_USD_CNY", "3"), ("POINTS_TOKEN_MARKUP", "2"), ("POINTS_YUAN_PER_POINT", "0.5"),
                 ("COMPUTE_USD_PER_HOUR", "36"), ("RENDER_SECS_PER_MIN", "10"), ("MEDIA_AI_SECS_PER_IMAGE", "0.8"),
                 ("MEDIA_AI_SECS_PER_MIN", "15")):
        monkeypatch.setenv(k, v)
    points._CFG.clear()
    monkeypatch.setattr(cb, "_VENDOR", {})


# ══ ① 部署形态判定 ═══════════════════════════════════════════════════════
def test_部署形态_只看服务器配置(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("FF_MULTI_TENANT", "INSTANCE_ENTERPRISE_ID", "SOUL_REMOTE_URL"):
        monkeypatch.delenv(k, raising=False)
    assert hosting.mode() == "private", "开发机 / 自托管 = 不收算力费"
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    assert hosting.mode() == "hosted" and hosting.is_hosted(), "中央多租户栈 = 服务端在我们这里"
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "12")
    assert hosting.mode() == "private", "客户机钉了企业号：误设 FF_MULTI_TENANT 也恒为私有化"
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID")
    monkeypatch.setenv("FF_MULTI_TENANT", "0")
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.com")
    assert hosting.mode() == "private", "投射客户端 = 私有化"
    assert hosting.mode() == ("hosted" if tenant.is_multi_tenant_sync() else "private")


def test_部署形态判定不读请求和企业表() -> None:
    import inspect
    src = inspect.getsource(hosting.mode) + inspect.getsource(cb.is_billable)
    for bad in ("request", "header", "enterprises", "SELECT", "body", "agent"):
        assert bad not in src, bad


def test_本地优先_默认值_hosted开_private关_显式设过以设定为准(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.delenv("FF_CONTENT_LOCAL_FIRST", raising=False)
    runtime_flags._CACHE.pop("FF_CONTENT_LOCAL_FIRST", None)
    runtime_flags._ECACHE.pop((7, "FF_CONTENT_LOCAL_FIRST"), None)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    assert hosting.local_first(7) is True
    monkeypatch.setenv("FF_MULTI_TENANT", "0")
    assert hosting.local_first(7) is False
    monkeypatch.setenv("FF_CONTENT_LOCAL_FIRST", "1")
    assert hosting.local_first(7) is True, "私有化可以开开关改成本地优先"
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("FF_CONTENT_LOCAL_FIRST", "0")
    assert hosting.local_first(7) is False
    monkeypatch.delenv("FF_CONTENT_LOCAL_FIRST")
    runtime_flags._ECACHE[(7, "FF_CONTENT_LOCAL_FIRST")] = False
    try:
        assert hosting.local_first(7) is False, "企业覆盖层（老板面板）优先"
        assert hosting.local_first(8) is True
    finally:
        runtime_flags._ECACHE.pop((7, "FF_CONTENT_LOCAL_FIRST"), None)
    assert "FF_CONTENT_LOCAL_FIRST" in runtime_flags.TOGGLEABLE and "FF_CONTENT_LOCAL_FIRST" not in runtime_flags._DEFAULT_ON


# ══ ② 成本公式 ═══════════════════════════════════════════════════════════
def _rspec(short: int = 1080, fps: Any = 30, encodes: int = 1, hdr: str = "sdr", also: int = 0) -> dict[str, Any]:
    g = {"short_side": short, "fps": fps, "shots": [{"dur": 60.0}],
         "encodes": [{"name": f"e{i}", "short_side": short, "codec": "hevc" if hdr != "sdr" else "h264",
                      "bit_depth": 10 if hdr != "sdr" else 8, "hdr": hdr} for i in range(encodes)]}
    return {**g, "also": [dict(g) for _ in range(also)]} if also else g


def test_工作量系数与成片超时同一公式() -> None:
    for rs in (_rspec(), _rspec(2160), _rspec(720, 60), _rspec(1080, "119.88"), _rspec(1080, 30, 3), _rspec(2160, 30, 1, "hlg"),
               _rspec(1080, 30, 2, also=1)):
        work = cb.render_work(rs)
        budget = cj.render_budget_s(rs)
        want = cj.RENDER_TIMEOUT_S * max(1.0, min(6.0, work * 60.0 / cj.MAX_TOTAL_SECONDS))
        assert math.isclose(budget, want, rel_tol=1e-9), (rs, work, budget)
    assert cb.render_work(_rspec()) == 1.0 and cb.render_work(_rspec(2160)) == 4.0
    assert cb.render_work(_rspec(1080, 60)) == 2.0 and math.isclose(cb.render_work(_rspec(1080, 30, 3)), 1.7)
    assert cb.render_work(_rspec(2160, 30, 1, "hlg")) == 8.0


def test_成本到积分_成本乘加价除锚点(money: None) -> None:
    assert math.isclose(cb.render_cost_usd(_rspec(), 60.0), 36 * 10 / 3600)      # 1080p30 一分钟 = $0.1
    assert math.isclose(cb.render_cost_usd(_rspec(2160), 120.0), 0.1 * 2 * 4)
    assert math.isclose(cb.points_float(1.0), 12.0)
    assert math.isclose(cb.media_ai_cost_usd(images=3), 36 / 3600 * 2.4)
    assert math.isclose(cb.media_ai_cost_usd(audio_minutes=2), 36 / 3600 * 30)


def test_env非法或越界回落默认_手滑不让计费失效(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cb, "_VENDOR", {})
    monkeypatch.setenv("COMPUTE_USD_PER_HOUR", "abc")
    monkeypatch.setenv("RENDER_SECS_PER_MIN", "0")
    monkeypatch.setenv("MEDIA_AI_SECS_PER_IMAGE", "-1")
    monkeypatch.setenv("MEDIA_AI_SECS_PER_MIN", "inf")
    assert cb.rates() == cb.DEFAULTS and set(cb.sources().values()) == {"default"}


# ══ ③ 私有化不收 / hosted 收 ═════════════════════════════════════════════
class Spy:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def deduct_points(self, *a: Any, **k: Any) -> bool:
        self.calls.append(("deduct", a, k))
        return True

    async def points_state(self, *a: Any, **k: Any) -> dict[str, Any]:
        self.calls.append(("state", a, k))
        return {"ok": False}

    async def accrue_points(self, *a: Any, **k: Any) -> int:
        self.calls.append(("accrue", a, k))
        return 1


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> Spy:
    s = Spy()
    monkeypatch.setattr(points, "deduct_points", s.deduct_points)
    monkeypatch.setattr(points, "points_state", s.points_state)
    monkeypatch.setattr(points, "accrue_points", s.accrue_points)

    async def _nousage(*a: Any, **k: Any) -> None:
        s.calls.append(("usage", a, k))

    async def _norefresh(force: bool = False) -> None:
        return None

    monkeypatch.setattr(cb, "_record_usage", _nousage)
    monkeypatch.setattr(cb, "refresh", _norefresh)
    return s


async def test_私有化_出片识别都不扣分_连钱包都不碰(spy: Spy, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("FF_MULTI_TENANT", "INSTANCE_ENTERPRISE_ID"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.com")
    assert await cb.charge_render(7, _rspec(2160), 600.0) == 0
    assert await cb.charge_media_ai(7, images=50, audio_minutes=30) == 0
    assert await cb.allowed(7) is True, "私有化积分再少也不拦（不是我们的算力）"
    assert spy.calls == []
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")      # 客户机：钉了企业号恒私有化
    assert await cb.charge_render(7, _rspec(), 60.0) == 0 and spy.calls == []


async def test_hosted_出片按时长扣分_口径正确(spy: Spy, money: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    got = await cb.charge_render(7, _rspec(2160), 120.0)
    assert got == 10, "0.8 美元 × 12 = 9.6 → 向上取整 10"
    assert spy.calls[0] == ("deduct", (7, 10), {"reason": "compute_render", "note": "视频出片"})
    # 审计 C
    assert spy.calls[1][0] == "usage" and spy.calls[1][1] == ("render", 10, 800000, 7)
    spy.calls.clear()
    assert await cb.charge_render(7, _rspec(720), 1.0) == 1, "再短也至少 1 分"
    assert await cb.charge_render(None, _rspec(), 60.0) == 0 and await cb.charge_render(0, _rspec(), 60.0) == 0


async def test_hosted_识别不足1分先累计_满了才扣(env: dict[str, Any], money: None) -> None:
    led = env["ledger"]
    got = [await cb.charge_media_ai(7, images=3) for _ in range(4)]      # 每次 0.288 分
    assert got == [0, 0, 0, 1] and led.deducted == [(7, 1, "compute_media_ai", "素材识别")]
    assert await cb.charge_media_ai(7, audio_minutes=2) == 3                # 3.6 分 + 上次余 0.152
    assert await cb.charge_media_ai(8, images=0, audio_minutes=0) == 0


async def test_hosted_积分用完_服务器不出片_说人话_电脑出片不受影响(env: dict[str, Any], mem: cc.MemBackend,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    base.fake_server_render(monkeypatch, seen)
    env["ledger"].ok = False
    d = await base.img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await base.claim_and_run(mem)
    assert base.rnd(row)["state"] == "failed" and base.rnd(row)["error"] == cb.MSG["no_points_render"] and seen == []
    a = await base.new_agent(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await base.claim_and_run(mem)
    assert base.rnd(row)["where"] == "desktop" and base.rnd(row)["agent"] == a["agent_id"], "电脑出片不花我们的算力"


async def test_私有化_积分为负也照常服务器出片(env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "0")
    seen: list[dict[str, Any]] = []
    base.fake_server_render(monkeypatch, seen)
    env["ledger"].ok = False
    d = await base.img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await base.claim_and_run(mem)
    assert base.rnd(row)["state"] == "done" and len(seen) == 1
    assert env["ledger"].deducted == [] and env["ledger"].state_calls == 0


async def test_hosted_成片作废不收(env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    base.fake_server_render(monkeypatch)

    async def _gone(*a: Any, **k: Any) -> bool:
        return False                               # 归位时发现这次成片已作废

    monkeypatch.setattr(cj, "_install_outputs", _gone)
    d = await base.img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    await base.claim_and_run(mem)
    assert env["ledger"].deducted == []


# ── 素材 AI 识别 ──────────────────────────────────────────────────────────
class SiftBackend:
    def __init__(self) -> None:
        self.writes: list[Any] = []

    async def write_sift(self, *a: Any) -> bool:
        self.writes.append(a)
        return True

    async def put_transcript(self, *a: Any) -> None:
        return None


async def _vis_stage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, frames: int) -> None:
    from poc_pharma.shared import media_library as ml
    from poc_pharma.shared import media_understand as mu
    f = tmp_path / "x.mp4"
    f.write_bytes(b"x")
    monkeypatch.setattr(ml, "media_path", lambda eid, did, m: f)

    async def _visual(path: Path, m: Any, p1: Any, *, frames: int, should_stop: Any = None) -> dict[str, Any]:
        return {"v": mu.VIS_VERSION, "ok": True, "error": "", "tags": [], "desc": "", "frames": frames}

    async def _speech(path: Path, *, purpose: str, should_stop: Any = None) -> tuple[dict[str, Any], list[Any]]:
        return {"v": mu.ASR_VERSION, "ok": True, "error": "", "state": "done", "dur": 90.0}, []

    monkeypatch.setattr(mu, "visual", _visual)
    monkeypatch.setattr(mu, "speech", _speech)
    monkeypatch.setattr(mo, "_backend", SiftBackend())
    m = {"id": "m_000000000001", "sha256": "a" * 64, "kind": "video", "probe": {"ok": True, "audio": {"codec": "aac"}}}
    await mo.run_stage(7, 1, m, "vis", {"frames": frames})
    await mo.run_stage(7, 1, m, "asr", {"speech": "chat"})


async def test_识别_hosted按张与分钟扣分_私有化不收(spy: Spy, money: None, monkeypatch: pytest.MonkeyPatch,
                                                  tmp_path: Path) -> None:
    seen: list[tuple[Any, ...]] = []

    async def _charge(eid: Any, *, images: int = 0, audio_minutes: float = 0.0) -> int:
        seen.append((eid, images, audio_minutes))
        return await real(eid, images=images, audio_minutes=audio_minutes)

    real = cb.charge_media_ai
    monkeypatch.setattr(cb, "charge_media_ai", _charge)
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    await _vis_stage(monkeypatch, tmp_path, 3)
    assert seen == [(7, 3, 0.0), (7, 0, 1.5)] and spy.calls == [], "私有化：调到了但一分不扣、钱包不碰"
    seen.clear()
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    await _vis_stage(monkeypatch, tmp_path, 3)
    assert seen == [(7, 3, 0.0), (7, 0, 1.5)]
    kinds = [c[0] for c in spy.calls]
    assert kinds.count("accrue") == 2 and kinds.count("deduct") == 2
    assert all(c[2] == {"reason": "compute_media_ai", "note": "素材识别"} for c in spy.calls if c[0] == "deduct")


async def test_识别_hosted积分用完_这家先停_充值后接着做(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    calls: list[str] = []

    async def _rows(version: int, limit: int) -> list[dict[str, Any]]:
        return [{"eid": 7, "draft_id": 1, "media": {"id": "m_000000000001", "sha256": "a" * 64, "kind": "image",
                                                     "sift": {"v": mo.SIFT_VERSION, "p1": {"v": 1, "ok": True}}}}]

    class B(SiftBackend):
        pending = staticmethod(_rows)

    monkeypatch.setattr(mo, "_backend", B())
    monkeypatch.setattr(mo, "_local_ok", lambda eid: True)

    async def _plan(force: bool = False) -> dict[str, Any]:
        return {"visual": True, "speech": "", "frames": 1, "queue": 0, "loaded": ""}

    monkeypatch.setattr(mo, "current_plan", _plan)

    async def _stage(*a: Any, **k: Any) -> bool:
        calls.append("stage")
        return True

    monkeypatch.setattr(mo, "run_stage", _stage)
    monkeypatch.setattr(mo, "due_stages", lambda m, s: ["vis"])
    state = {"ok": False}

    async def _st(eid: int) -> dict[str, Any]:
        return {"ok": state["ok"]}

    monkeypatch.setattr(points, "points_state", _st)
    from poc_pharma.shared import media_understand as mu

    async def _kb() -> dict[str, Any]:
        return {"queue": 0}

    monkeypatch.setattr(mu, "kb_status", _kb)

    async def _reload(eid: int, did: int, mid: str) -> dict[str, Any]:
        return (await _rows(0, 0))[0]["media"]

    monkeypatch.setattr(mo, "_reload", _reload)
    await mo.run_once()
    assert calls == [], "积分用完：这家的画面 / 讲话识别先停"
    state["ok"] = True
    await mo.run_once()
    assert calls == ["stage"]


# ══ ④ 服务方后台单价 ═════════════════════════════════════════════════════════
class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any) -> None:
        self.kv[k] = v


async def test_服务方后台单价_优先于env_范围校验_清掉回落(monkeypatch: pytest.MonkeyPatch) -> None:
    fr = FakeRedis()

    async def _r() -> FakeRedis:
        return fr

    monkeypatch.setattr(cb, "_redis", _r)
    monkeypatch.setattr(cb, "_VENDOR", {})
    monkeypatch.setenv("COMPUTE_USD_PER_HOUR", "1.5")
    assert cb.rates()["usd_per_hour"] == 1.5 and cb.sources()["usd_per_hour"] == "env"
    out = await cb.set_rates({"usd_per_hour": 2.0, "render_secs_per_min": 20, "evil": 1}, by="ceo")
    assert out["usd_per_hour"] == 2.0 and out["render_secs_per_min"] == 20.0 and cb.sources()["usd_per_hour"] == "vendor"
    saved = json.loads(fr.kv[cb.REDIS_KEY])
    assert saved["usd_per_hour"] == 2.0 and saved["by"] == "ceo" and "evil" not in saved
    for bad in ({"usd_per_hour": 0}, {"render_secs_per_min": 99999}, {"ai_secs_per_image": "abc"}):
        with pytest.raises(cb.RateError):
            await cb.set_rates(bad)
    out = await cb.set_rates({"usd_per_hour": None})
    assert out["usd_per_hour"] == 1.5 and out["render_secs_per_min"] == 20.0, "清掉一项 = 回落 env，别的项不动"


# ══ ⑤ 客户可见文案：只许积分口径 + 三语齐全 ═══════════════════════════════
FORBIDDEN = ("token", "Token", "美元", "USD", "$", "模型", "GPU", "CPU", "Opus", "Claude", "成本", "加价", "锚点", "汇率",
             "算力", "秒", "agent", "rj_", "ra_", "sha", "ffmpeg", "ffprobe")


def _keys(name: str) -> set[str]:
    return set(re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', (SRC / name).read_text(encoding="utf-8"), re.M))


def test_积分明细原因码不露内部名_标题直接写用途() -> None:
    # 三项算力扣分的标题=用途（与 NOTE_* 同字），不再统一「系统计费」；原始码仍绝不透传
    assert points._public_reason(cb.REASON_RENDER) == cb.NOTE_RENDER == "视频出片"
    assert points._public_reason(cb.REASON_MEDIA_AI) == cb.NOTE_MEDIA_AI == "素材识别"
    assert points._public_reason(cb.REASON_KB_AI) == cb.NOTE_KB_AI == "资料识别"
    assert points._public_reason("compute_something_else") == "系统计费"
    bad = ("token", "模型", "GPU", "CPU", "Opus", "Claude", "美元", "$", "算力", "compute", "render")
    for v in points._REASON_PUBLIC.values():
        assert not any(b.lower() in v.lower() for b in bad), v
    # 两壳积分明细同一份映射（LiquidModules 是 ModuleDetail 的拷贝）+ 三语词典
    line = 'compute_render: t("视频出片"), compute_media_ai: t("素材识别"), compute_kb_ai: t("资料识别") } as any)[e.reason]'
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert line in (SRC / f).read_text(encoding="utf-8"), f
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for w in ("视频出片", "素材识别", "资料识别"):
        assert w in en and w in ms, w


def test_计费只在真归位之后_钩子位置锁() -> None:
    import inspect
    src = inspect.getsource(cj._run_render)
    i_disp, i_gate = src.index("await _dispatch(draft)"), src.index("compute_billing.allowed(eid)")
    i_render, i_charge = src.index("_call_render_all"), src.index("compute_billing.charge_render")
    assert i_disp < i_gate < i_render < i_charge
    assert "if done:" in src[i_render:i_charge]
