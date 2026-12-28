"""落地锁：①服务器出片 / 识别计费总开关（先实测再收费·实测完默认开·服务方后台能关）
⑤服务端在我们这里（hosted）的知识库本机识图 / 认字 / 转写也按用量扣积分（私有化一行行为都不变）
⑥hosted 老板能自己关「素材本地优先」，关之前说清楚原片要上传、占服务器存储。

真钱包 / Redis / 数据库一律不连（假钱包 + 假 Redis）。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import compute_billing as cb
from poc_pharma.shared import kb_media, kb_vision, points
from poc_pharma.tests.unit import test_multimodal_vision as mv
from poc_pharma.tests.unit import test_v1020_local_render as base
from poc_pharma.tests.unit import test_v1020_local_render_billing as lb

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
Spy = lb.Spy
spy = lb.spy
money = lb.money


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("FF_MULTI_TENANT", "INSTANCE_ENTERPRISE_ID", "SOUL_REMOTE_URL", "COMPUTE_BILLING"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(cb, "_VENDOR", {})
    monkeypatch.setattr(cb, "_VENDOR_ON", {})


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.h: dict[str, dict[str, str]] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, **kw: Any) -> bool:
        self.kv[k] = v
        return True

    async def delete(self, k: str) -> None:
        self.kv.pop(k, None)

    async def hset(self, k: str, f: str, v: str) -> None:
        self.h.setdefault(k, {})[f] = v

    async def hdel(self, k: str, f: str) -> None:
        self.h.get(k, {}).pop(f, None)

    async def lpush(self, *a: Any) -> None:
        return None

    async def ltrim(self, *a: Any) -> None:
        return None


async def test_总开关关着_hosted也一分不扣_出片前也不因积分拦_钱包碰都不碰(spy: Spy, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("COMPUTE_BILLING", "0")
    assert cb.enabled() is False and cb.enabled_source() == "env"
    assert await cb.charge_render(7, lb._rspec(2160), 600.0) == 0
    assert await cb.charge_media_ai(7, images=50, audio_minutes=30) == 0
    assert await cb.charge_kb_ai(7, images=50, audio_minutes=30) == 0
    assert await cb.allowed(7) is True, "spy 的积分状态是不够——总开关关着照样放行"
    assert await cb.estimate_render(7, lb._rspec(), 60.0) == 0
    assert [c for c in spy.calls if c[0] != "usage"] == []
    monkeypatch.setenv("COMPUTE_BILLING", "1")
    assert await cb.allowed(7) is False, "开着：积分不够就拦（与网关 402 同一判定）"


async def test_服务方后台总开关_优先于env_清掉回落_只认开关值(monkeypatch: pytest.MonkeyPatch) -> None:
    fr = FakeRedis()

    async def _r() -> FakeRedis:
        return fr

    monkeypatch.setattr(cb, "_redis", _r)
    monkeypatch.setenv("COMPUTE_BILLING", "1")
    await cb.set_rates({"enabled": False}, by="ceo")
    assert cb.enabled() is False and cb.enabled_source() == "vendor"
    assert json.loads(fr.kv[cb.REDIS_KEY])["enabled"] is False
    cb._VENDOR_ON.clear()
    await cb.refresh(force=True)
    assert cb.enabled() is False, "别的进程 60 秒内从中央 Redis 读到"
    await cb.set_rates({"usd_per_hour": 1.2})
    assert cb.enabled() is False and cb.rates()["usd_per_hour"] == 1.2, "改单价不动总开关"
    await cb.set_rates({"enabled": None})
    assert cb.enabled() is True and cb.enabled_source() == "env"
    with pytest.raises(cb.RateError):
        await cb.set_rates({"enabled": "yes"})


async def test_私有化_计费判定不碰Redis(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    async def _refresh(force: bool = False) -> None:
        calls.append(force)

    monkeypatch.setattr(cb, "refresh", _refresh)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.com")
    assert await cb.billable(7) is False and await cb.allowed(7) is True and calls == []
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("SOUL_REMOTE_URL")
    assert await cb.billable(7) is True and calls == [False], "hosted：先刷服务方后台设置（总开关刚关也立刻认）"


# ══ ⑤ 知识库本机识别计费 ═══════════════════════════════════════════════════
def _metered_local_read(monkeypatch: pytest.MonkeyPatch, st: dict[str, Any]) -> None:
    """mv._job_env 换掉了 local_read；这里让替身像真的那样每张成功记一张（只在 meter() 圈住时数）。"""
    async def _lr(img: bytes, task: str) -> str:
        st["local_calls"] += 1
        kb_vision._count(images=1)
        return "| 区域 | Q1 |" if task == "ocr" else "柱状图：线上高于线下"

    monkeypatch.setattr(kb_vision, "local_read", _lr)


async def test_知识库精读_hosted按张扣积分_明细写资料识别(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, money: None) -> None:
    led = base.Ledger()
    monkeypatch.setattr(points, "points_state", led.points_state)
    monkeypatch.setattr(points, "deduct_points", led.deduct_points)
    monkeypatch.setattr(points, "accrue_points", led.accrue_points)

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(cb, "_record_usage", _noop)
    monkeypatch.setattr(cb, "refresh", lambda force=False: _noop())
    st = mv._job_env(monkeypatch, cloud=False, conf=False, local=True, existing="internal")
    _metered_local_read(monkeypatch, st)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("MEDIA_AI_SECS_PER_IMAGE", "100")    # 好算：每张 $1 → 12 分
    p = tmp_path / "a"
    p.write_bytes(mv._png(text="t"))
    r = await kb_vision.run_job("s", "a.png", str(p), kind="image", local_text="旧", eid=7)
    assert r["ok"] and st["local_calls"] >= 2
    assert led.deducted and all(x[0] == 7 and x[2:] == ("compute_kb_ai", "资料识别") for x in led.deducted)
    assert sum(x[1] for x in led.deducted) == 12 * st["local_calls"]


async def test_知识库精读_hosted积分不够_不做精读_人话提示_已入库的普通识别不动(monkeypatch: pytest.MonkeyPatch,
                                                                     tmp_path: Path) -> None:
    led = base.Ledger()
    led.ok = False
    monkeypatch.setattr(points, "points_state", led.points_state)
    monkeypatch.setattr(points, "deduct_points", led.deduct_points)

    async def _noop(force: bool = False) -> None:
        return None

    monkeypatch.setattr(cb, "refresh", _noop)
    st = mv._job_env(monkeypatch, cloud=True, conf=False, local=True, existing="internal")
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    p = tmp_path / "a"
    p.write_bytes(mv._png(text="t"))
    r = await kb_vision.run_job("s", "a.png", str(p), kind="image", local_text="旧", eid=7)
    assert r == {"ok": False, "no_points": True}
    assert st["local_calls"] == 0 and st["cloud_calls"] == 0 and st["ingest"] == [] and led.deducted == []
    assert st["records"] == [("a.png", False, cb.MSG["kb_no_points"], False)]
    p.write_bytes(mv._png(text="t"))
    await kb_vision.run_job("s", "b.png", str(p), kind="image", local_text="", eid=7, queued_row=True)
    assert st["records"][-1] == ("b.png", False, cb.MSG["kb_no_points_scan"], True)


async def test_知识库精读_私有化一行行为都不变_钱包Redis碰都不碰(spy: Spy, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.com")      # 投射客户端 = 私有化
    st = mv._job_env(monkeypatch, cloud=False, conf=False, local=True, existing="internal")
    _metered_local_read(monkeypatch, st)
    p = tmp_path / "a"
    p.write_bytes(mv._png(text="t"))
    r = await kb_vision.run_job("s", "a.png", str(p), kind="image", local_text="旧", eid=7)
    assert r["ok"] and r["backend"] == "local" and st["local_calls"] >= 1
    assert spy.calls == [], "私有化：points / 用量账一次都没碰"
    assert st["ingest"][0][2] == "internal" and st["records"][0][1] is True
    assert "积分" not in st["records"][0][2], "私有化回执里一个字都没多"


def test_用量计数_只数识别服务真跑成了的_只在圈住的那段里数(monkeypatch: pytest.MonkeyPatch) -> None:
    class Resp:
        def __init__(self, code: int) -> None:
            self.status_code = code

        def json(self) -> dict[str, Any]:
            return {"text": "字", "language": "Chinese"}

    codes = [200, 500, 200]

    class AC:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> AC:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, *a: Any, **k: Any) -> Resp:
            return Resp(codes.pop(0))

    class C(AC):
        def __enter__(self) -> C:
            return self

        def __exit__(self, *a: Any) -> None:
            return None

        def post(self, *a: Any, **k: Any) -> Resp:  # type: ignore[override]
            return Resp(200)

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", AC)
    monkeypatch.setattr(httpx, "Client", C)
    monkeypatch.setattr(kb_vision, "_to_png", lambda b, max_side=1600: b)
    monkeypatch.setattr(kb_vision, "_URL", "http://kbvision:8000")

    async def _go() -> dict[str, float]:
        with kb_vision.meter() as m:
            for _ in range(3):
                await kb_vision.local_read(b"x", "ocr")
            wav = b"\x00" * 44 + b"\x00" * 32000 * 90          # 90 秒 16k 单声道
            await asyncio.to_thread(kb_vision.local_asr_blocking, wav, purpose="background")
        return m

    m = asyncio.run(_go())
    assert m["images"] == 2, "500 那张不算"
    assert m["audio_s"] == 90.0, "转写在线程池里跑：用量照样记回来"
    codes[:] = [200]
    asyncio.run(kb_vision.local_read(b"x", "ocr"))         # 没圈：对话 / 简历 / 素材整理入口不数（不重复收）
    assert kb_vision._METER.get() is None


async def _media_env(monkeypatch: pytest.MonkeyPatch, *, ok: bool, audio_s: float) -> dict[str, Any]:
    st: dict[str, Any] = {"m2t": 0, "records": [], "marks": [], "charged": [], "led": base.Ledger()}
    st["led"].ok = ok
    monkeypatch.setattr(points, "points_state", st["led"].points_state)
    monkeypatch.setattr(points, "deduct_points", st["led"].deduct_points)
    monkeypatch.setattr(points, "accrue_points", st["led"].accrue_points)

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(cb, "refresh", lambda force=False: _noop())
    monkeypatch.setattr(cb, "_record_usage", _noop)

    async def _mp(scope: str, name: str, path: str, **k: Any) -> None:
        st["marks"].append(k.get("spec"))

    monkeypatch.setattr(kb_media, "_mark_pending", _mp)
    monkeypatch.setattr(kb_media, "_mark_started", _noop)
    monkeypatch.setattr(kb_media, "_unmark_pending", _noop)

    async def _m2t(name: str, path: str, **k: Any) -> tuple[str, list[str]]:
        st["m2t"] += 1
        kb_vision._count(audio_s=audio_s)                      # 识别服务转写了这么多秒
        return "【音视频转写资料】会议录音\n== 语音内容 ==\n大家好", []

    monkeypatch.setattr(kb_media, "media_to_text_path", _m2t)

    async def _rec(scope: str, name: str, okk: bool, note: str, chunks: int = 0) -> None:
        st["records"].append((name, okk, note))

    monkeypatch.setattr(kb_media, "record_result", _rec)

    async def _ing(scope: str, name: str, text: str, **k: Any) -> dict[str, Any]:
        return {"chunks": 2}

    monkeypatch.setattr("poc_pharma.shared.knowledge_base.ingest_document_whole", _ing)
    return st


async def test_知识库音视频_hosted按分钟扣_积分不够不转写(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, money: None) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    st = await _media_env(monkeypatch, ok=True, audio_s=120.0)
    f = tmp_path / "kbm_up_1"
    f.write_bytes(b"x")
    r = await kb_media.transcribe_and_ingest("s", "会议.m4a", path=str(f), eid=7)
    assert r["ok"] and st["m2t"] == 1
    assert st["marks"][0] == {"eid": 7}, "hosted：重排标记带上企业（重启打断后重排照样按这家计）"
    # 2 分钟 × 15 秒/分钟 × $36/h = $0.3 → 3.6 分 → 先扣整数 3、余 0.6 累计
    assert st["led"].deducted == [(7, 3, "compute_kb_ai", "资料识别")]
    st2 = await _media_env(monkeypatch, ok=False, audio_s=120.0)
    f.write_bytes(b"x")
    r = await kb_media.transcribe_and_ingest("s", "会议2.m4a", path=str(f), eid=7)
    assert r == {"ok": False, "note": cb.MSG["kb_no_points_media"], "no_points": True}
    assert st2["m2t"] == 0 and st2["led"].deducted == [] and st2["records"] == [("会议2.m4a", False, cb.MSG["kb_no_points_media"])]
    assert not f.exists(), "不转写也把暂存文件收掉"


async def test_知识库音视频_私有化一行行为都不变(spy: Spy, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    st = await _media_env(monkeypatch, ok=False, audio_s=120.0)
    monkeypatch.setattr(points, "points_state", spy.points_state)
    monkeypatch.setattr(points, "deduct_points", spy.deduct_points)
    monkeypatch.setattr(points, "accrue_points", spy.accrue_points)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.com")
    f = tmp_path / "kbm_up_2"
    f.write_bytes(b"x")
    r = await kb_media.transcribe_and_ingest("s", "会议.m4a", path=str(f), eid=7,
                                             requeue_spec={"fr": {"eid": 7, "conf": False}})
    assert r["ok"] and st["m2t"] == 1 and spy.calls == []
    assert st["marks"][0] == {"fr": {"eid": 7, "conf": False}}, "私有化：重排标记与以前逐字节相同（不多写企业号）"


# ══ 面板文案 ═══════════════════════════════════════════════════════════════
KB_HOSTED = "扫描件、表格、图表、照片在服务器上识别后入库——资料不发给外部 AI，按识别用量扣积分（较慢·后台排队处理）"
KB_PRIVATE = "扫描件、表格、图表、照片由这台机器上的识别模型读懂后入库——资料不出本机、不花积分（较慢·后台排队处理）"
LF_LABEL = "素材本地优先（原片留在员工电脑）"
FORBIDDEN = ("token", "Token", "美元", "USD", "$", "模型", "GPU", "CPU", "Opus", "Claude", "Anthropic", "Qwen", "GLM",
             "Whisper", "FireRed", "成本", "加价", "锚点", "汇率", "秒")


def _keys(name: str) -> set[str]:
    return set(re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', (SRC / name).read_text(encoding="utf-8"), re.M))


def test_面板_本机识图说明_hosted换成按用量扣积分_私有化原样() -> None:
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert f'"FF_KB_VISION_LOCAL", "本机识图（资料不出本机）", "{KB_PRIVATE}"' in app, "私有化原样"
    assert f'const KB_VISION_LOCAL_HOSTED = "{KB_HOSTED}"' in app
    assert 'fk === "FF_KB_VISION_LOCAL" && hosted ? KB_VISION_LOCAL_HOSTED : desc' in app
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        s = (SRC / f).read_text(encoding="utf-8")
        assert f'hosted ? t("{KB_HOSTED}") : t("{KB_PRIVATE}")' in s, f
    for w in FORBIDDEN:
        assert w not in KB_HOSTED, w
    for msg in (cb.NOTE_KB_AI, cb.MSG["kb_no_points"], cb.MSG["kb_no_points_scan"], cb.MSG["kb_no_points_media"]):
        for w in FORBIDDEN:
            assert w not in msg, (w, msg)
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for k in (KB_HOSTED, cb.NOTE_KB_AI, *cb.MSG.values()):
        assert k in en and k in ms, k


def test_关本地优先之前_三处界面都先弹说明_三语齐全() -> None:
    from poc_pharma.shared import local_media
    off = next(k for k in _keys("i18n_en.ts") if k.startswith("关掉后，新加的视频原片会上传到服务器"))
    for w in ("占用服务器存储", "上传大文件也要更久", "不会自动上传", "重新上传这段原片"):
        assert w in off, w
    for f in ("LiquidApp.tsx", "ModuleDetail.tsx", "LiquidModules.tsx"):
        s = (SRC / f).read_text(encoding="utf-8")
        assert f'if (name === "FF_CONTENT_LOCAL_FIRST" && !next && !(await uiConfirm(t("{off}")))) return;' in s, f
        assert LF_LABEL in s, f
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for k in (off, LF_LABEL):
        assert k in en and k in ms
    # 说的「已经在员工电脑上的原片不会自动上传」与代码一致：关掉开关只挡新登记，已登记的本地优先素材原样留着
    src = inspect.getsource(local_media.register)
    assert "hosting.local_first(eid)" in src and 'MSG["local_off"]' in src


# ══ 上传端点真跑（外设打桩）：hosted 积分不够 = 照常入库只是不精读；私有化同一批文件逐项照旧 ═════════════
from poc_pharma.tests.unit.test_audit_r12r13_reds import _FakeUpload, _kbup  # noqa: E402,F401


async def _upload_batch(monkeypatch: pytest.MonkeyPatch, kbup: Any, *, hosted: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    dapi, booked = kbup
    from poc_pharma.feishu import ingest as fin
    from poc_pharma.shared import ocr

    def _ext(name: str, raw: bytes) -> tuple[str, list[str]]:
        return ("带图表的正文" * 20, []) if name.endswith(".pdf") else ("", [])

    monkeypatch.setattr(fin, "extract_document_text", _ext)
    monkeypatch.setattr(ocr, "extract_with_ocr", lambda name, raw: ("", []))
    monkeypatch.setattr(kb_vision, "cloud_enabled", lambda eid: False)

    async def _la(eid: Any = None) -> bool:
        return True

    monkeypatch.setattr(kb_vision, "local_available", _la)
    monkeypatch.setattr(kb_vision, "plan", lambda name, raw, text: "figures" if name.endswith(".pdf") else "image")
    st: dict[str, Any] = {"vspawn": [], "mspawn": []}
    monkeypatch.setattr(kb_vision, "spawn", lambda sc, name, raw, **kw: st["vspawn"].append((name, kw)) or True)
    monkeypatch.setattr(kb_media, "spawn", lambda sc, name, *a, **kw: st["mspawn"].append((name, kw)))

    async def _st(eid: int) -> dict[str, Any]:
        st["state_calls"] = st.get("state_calls", 0) + 1
        return {"ok": False}

    monkeypatch.setattr(points, "points_state", _st)

    async def _noop(force: bool = False) -> None:
        return None

    monkeypatch.setattr(cb, "refresh", _noop)
    if hosted:
        monkeypatch.setenv("FF_MULTI_TENANT", "1")
    files = [_FakeUpload("报表.pdf", b"%PDF-1.4 x"), _FakeUpload("扫描.png", b"\x89PNG x"),
             _FakeUpload("会议.mp3", b"ID3" + b"x" * 64)]
    r = await dapi.kb_upload(files=files, scope="", user={"enterprise_id": 7, "account": "boss@x"})
    return r, st


async def test_上传_hosted积分不够_文档照常入库只是不精读_扫描件与音视频说人话(monkeypatch: pytest.MonkeyPatch,
                                                                    _kbup: Any) -> None:  # noqa: F811
    r, st = await _upload_batch(monkeypatch, _kbup, hosted=True)
    assert [x["name"] for x in r["ok"]] == ["报表.pdf"] and cb.MSG["kb_no_points"] in r["ok"][0]["note"]
    fails = {x["name"]: x["note"] for x in r["failed"]}
    assert fails == {"扫描.png": cb.MSG["kb_no_points_scan"], "会议.mp3": cb.MSG["kb_no_points_media"]}
    assert st["vspawn"] == [] and st["mspawn"] == [], "积分不够：精读 / 转写一个都没起"
    assert r["queued"] == []


async def test_上传_私有化同一批文件_逐项照旧_钱包碰都不碰(monkeypatch: pytest.MonkeyPatch, _kbup: Any) -> None:  # noqa: F811
    r, st = await _upload_batch(monkeypatch, _kbup, hosted=False)
    assert [x["name"] for x in r["ok"]] == ["报表.pdf"] and r["ok"][0]["note"] == "后台正在精读图表/扫描内容，完成后自动更新"
    assert sorted(x["name"] for x in r["queued"]) == sorted(["扫描.png", "会议.mp3"]) and r["failed"] == []
    assert [n for n, _ in st["vspawn"]] == ["报表.pdf", "扫描.png"] and [n for n, _ in st["mspawn"]] == ["会议.mp3"]
    assert "state_calls" not in st, "私有化：积分状态一次都没查"
    assert "积分" not in json.dumps(r, ensure_ascii=False)
