"""对话剪辑第 2 处：素材的色彩、帧率意图、镜头（含同机型记忆）改了以后，草稿预览标「已过期」。

预览指纹（content_jobs.render_key）把「镜头用到的素材经 effective_media（= media_library.effective_for·人工 > 记忆 > 自动）合并后、
成片真正会用的那几项」（effective_shot 的结果）一并算进去。锁住：
① 同样的输入 key 不变：重存一样的点选（时间 / 经办人变了）、改机型、选了和自动识别一样的值、只改没用上的素材、只有图片的草稿、
   识别结果字典顺序不同 → 都不失效；没有任何识别结果时与改之前的算法逐字节相同（老预览不会无故过期）。
② 改色彩 / 帧率意图 / 镜头（含同机型记忆）→ 剪辑视图「已过期」（stale_reason=media）、不能出终版、出终版报人话；草稿视图与列表同口径；
   Aria 看得到原因；改回去 → 不过期、能出终版。
③ 别的草稿不受影响（只改这一个素材的点选）；同机型记忆按定义会影响同机型同设置的其它草稿。
④ 出预览期间有人改了点选 → 这一版丢掉、按最新的重出（不冒充）。
⑤ 识别结果只经 effective_media / effective_for 读，不直接读 probe["detect"]（人工点选盖过自动识别）。
不调真实 AI；成片模块用替身。
"""
from __future__ import annotations

import copy
import hashlib
import inspect
import json
import random
import sys
from datetime import UTC, datetime
from typing import Any

import pytest

from poc_pharma import content_api, video_edit_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_library as ml
from poc_pharma.shared import media_probe as mp
from poc_pharma.shared import video_edit as ve
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_chatedit as t1

mem = cc.mem
actor = cc.actor
EMP, BOSS = cc.EMP, cc.BOSS
IMG_A, VID_B, IMG_C, VID_D = t1.IMG_A, t1.VID_B, t1.IMG_C, t1.VID_D
STALE_MSG = ve.MSG["preview_media_stale"]

# 合成 ffprobe 输出（不读任何文件）：Sony FX3 · 4K 120fps · HEVC 10bit HLG → 自动识别 = HLG + 慢放 4 倍
_FF_HLG120 = {"format": {"format_name": "mov,mp4", "duration": "12.0", "tags": {"make": "Sony", "model": "ILME-FX3"}},
              "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160,
                           "pix_fmt": "yuv420p10le", "r_frame_rate": "120/1", "avg_frame_rate": "120/1",
                           "color_transfer": "arib-std-b67", "color_primaries": "bt2020", "duration": "12.0"}]}


class MemChoices:
    """media_library 人工点选 / 同机型记忆的内存后端（只用到 choices / set_choice / delete_choice·与 _PgBackend 同语义）。"""

    def __init__(self) -> None:
        self.ch: dict[tuple[int, str, str], dict[str, Any]] = {}

    async def choices(self, eid: int, scope: str | None = None) -> list[dict[str, Any]]:
        return [copy.deepcopy(v) for (e, s, _k), v in self.ch.items() if e == int(eid) and (scope is None or s == scope)]

    async def set_choice(self, eid: int, scope: str, key: str, choice: dict[str, Any], label: str, by: str,
                         by_name: str) -> None:
        self.ch[(int(eid), scope, key)] = {"scope": scope, "key": key, "choice": copy.deepcopy(choice), "label": label,
                                           "set_by": by, "set_by_name": by_name, "updated_at": datetime.now(UTC)}

    async def delete_choice(self, eid: int, scope: str, key: str) -> bool:
        return self.ch.pop((int(eid), scope, key), None) is not None


@pytest.fixture
def lib(monkeypatch: pytest.MonkeyPatch) -> MemChoices:
    c = MemChoices()
    monkeypatch.setattr(ml, "_backend", c)
    return c


def _probe() -> dict[str, Any]:
    p = mp.analyze(copy.deepcopy(_FF_HLG120), label="产品特写.mp4")
    p["at"] = "2026-10-21T08:00:00+00:00"
    assert p["ok"] and p["kind"] == "video" and p["signature"]
    return p


async def _probed(mem: cc.MemBackend, *, four: bool = False) -> dict[str, Any]:
    """一条短视频草稿：视频素材已识别完（识别结果按后台识别循环的写法写进素材条目·不动 updated_at）。"""
    d = await t1._vdraft(four=four)
    for m in mem.rows[d["id"]]["media"]:
        if m["kind"] == "video":
            m["probe"] = _probe()
    return await cs.get(7, d["id"])


async def _previewed(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch, *, four: bool = False) -> dict[str, Any]:
    """剪过一版、出好草稿预览（新鲜）的草稿。"""
    cc._fake_modules(monkeypatch)
    d = await _probed(mem, four=four)
    await ve.edit(EMP, 7, d["id"], t1.EXAMPLE, preview=True)
    await t1._claim_run(mem)
    v = await ve.current(EMP, 7, d["id"])
    assert v["preview"]["state"] == "done" and v["preview"]["fresh"] and v["can_final"], v["preview"]
    return await cs.get(7, d["id"])


async def _choose(did: int, mid: str, raw: dict[str, Any], *, remember: bool = False) -> None:
    await ml.save_choice(7, await cs.get(7, did), mid, raw, remember=remember, by="emp@x", by_name="小陈")


async def _state(did: int) -> dict[str, Any]:
    return (await ve.current(EMP, 7, did))["preview"]


def _old_render_key(draft: dict[str, Any]) -> str:
    """改之前（上午）的 render_key 原样照抄：没有任何识别结果时新算法必须与它逐字节相同。"""
    v = draft.get("video") or {}
    raw_spec = v.get("spec")
    spec: dict[str, Any] = raw_spec if isinstance(raw_spec, dict) else {}
    canon: dict[str, Any] = {
        "spec": spec,
        "media": [[str(m.get("id") or ""), str(m.get("sha256") or "")] for m in draft.get("media") or []
                  if isinstance(m, dict)],
        "lang": str(draft.get("lang") or "zh"), "channels": sorted(str(c) for c in draft.get("channels") or []),
    }
    if (not spec.get("captions") or spec.get("captions_auto")) and spec.get("auto_captions", True):
        canon["body"] = str(draft.get("body") or "")
    if "end_card" not in spec:
        canon["title"] = str(draft.get("title") or "")
    raw = json.dumps(canon, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ═══ ① 同样的输入 key 不变 ═════════════════════════════════════════════════════
async def test_没有识别结果时_与改之前的算法逐字节相同(mem: cc.MemBackend, lib: MemChoices) -> None:
    d = await t1._vdraft()                                   # 视频还没识别（没有 probe）
    await ve.edit(EMP, 7, d["id"], t1.EXAMPLE)
    row = await cs.get(7, d["id"])
    eff = await cj.effective_media(7, row)
    assert eff == {} and cj.render_key(row, eff) == cj.render_key(row) == _old_render_key(row)
    imgs = await cc._new(kind="video")
    items = [t1._item(IMG_A, "image", imgs["id"]), t1._item(IMG_C, "image", imgs["id"])]
    for m in items:
        m["probe"] = {"v": mp.PROBE_VERSION, "ok": True, "kind": "image", "at": "x"}
    only_img = await cs.update(7, imgs["id"], {}, media=items)
    eff2 = await cj.effective_media(7, only_img)
    assert eff2 and cj.media_intent(only_img, eff2) == {}, "只有图片：识别结果不影响成片"
    assert cj.render_key(only_img, eff2) == _old_render_key(only_img), "只有图片的草稿：老预览不会无故过期"


async def test_同样的输入_key不变(mem: cc.MemBackend, lib: MemChoices, monkeypatch: pytest.MonkeyPatch) -> None:
    row = await _previewed(mem, monkeypatch)
    did = row["id"]
    k0 = row["video"]["preview"]["key"]
    eff = await cj.effective_media(7, row)
    assert cj.render_key(row, eff) == cj.render_key(row, await cj.effective_media(7, row)) == k0
    shuffled = dict(random.Random(7).sample(list(eff.items()), len(eff)))
    assert cj.render_key(row, shuffled) == k0, "识别结果字典顺序不影响"
    assert cj.media_intent(row, eff) == {VID_B: {"color": "hlg", "speed": 0.25, "conform_to": "30/1"}}
    # 选了和自动识别一样的值（来源从「自动」变「人工」）/ 改机型 / 重存一样的点选（经办人、时间变了）→ 画面不变 → 不过期
    await _choose(did, VID_B, {"color": "hlg"})
    assert (await _state(did))["fresh"], "选了和自动识别一样的色彩：不过期"
    await _choose(did, VID_B, {"camera": {"brand": "canon", "model": "EOS R5"}})
    assert (await _state(did))["fresh"], "改机型不改变画面：不过期"
    await ml.save_choice(7, await cs.get(7, did), VID_B, {"color": "hlg"}, remember=False, by="boss@x", by_name="王老板")
    pv = await _state(did)
    assert pv["fresh"] and pv["state"] == "done" and pv["stale_reason"] == ""
    assert (await cs.get(7, did))["video"]["preview"]["key"] == k0


async def test_没用上的素材改点选_不过期(mem: cc.MemBackend, lib: MemChoices, monkeypatch: pytest.MonkeyPatch) -> None:
    row = await _previewed(mem, monkeypatch, four=True)
    did = row["id"]
    await ve.edit(EMP, 7, did, [{"op": "remove_shot", "shot": 4}], preview=True)    # 第 4 个镜头（VID_D）不用了
    await t1._claim_run(mem)
    assert (await _state(did))["fresh"]
    await _choose(did, VID_D, {"color": "slog3_sgamut3cine", "speed": "normal", "lens": 1.33})
    assert (await _state(did))["fresh"], "镜头里没用上的素材：怎么改都不影响这一版预览"


# ═══ ② 改色彩 / 帧率意图 / 镜头 → 过期；改回去 → 不过期 ═══════════════════════
@pytest.mark.parametrize("raw", [{"color": "sdr"}, {"color": "slog3_sgamut3cine"}, {"speed": "normal"},
                                 {"speed": "already"}, {"lens": 1.33}])
async def test_改点选_预览过期_改回去恢复(mem: cc.MemBackend, lib: MemChoices, monkeypatch: pytest.MonkeyPatch,
                               raw: dict[str, Any]) -> None:
    row = await _previewed(mem, monkeypatch)
    did, k0 = row["id"], row["video"]["preview"]["key"]
    before = copy.deepcopy(mem.rows[did])
    await _choose(did, VID_B, raw)
    assert mem.rows[did] == before, "改点选不写草稿（不进内容指纹·不动状态）"
    v = await ve.current(EMP, 7, did)
    assert v["preview"]["state"] == "stale" and v["preview"]["fresh"] is False and v["preview"]["stale_reason"] == "media"
    assert v["can_final"] is False
    with pytest.raises(ve.EditError, match="预览已过期，请重新预览"):
        await ve.render(EMP, 7, did, "final", v["rev"])
    await _choose(did, VID_B, {k: "auto" for k in raw})                       # 改回自动识别
    v2 = await ve.current(EMP, 7, did)
    assert v2["preview"]["state"] == "done" and v2["preview"]["fresh"] and v2["can_final"]
    assert cj.render_key(await cs.get(7, did), await cj.effective_media(7, await cs.get(7, did))) == k0
    out = await ve.render(EMP, 7, did, "final", v2["rev"])
    assert out["queued"], "改回去：能出终版"


async def test_过期后重新预览_恢复新鲜(mem: cc.MemBackend, lib: MemChoices, monkeypatch: pytest.MonkeyPatch) -> None:
    row = await _previewed(mem, monkeypatch)
    did = row["id"]
    await _choose(did, VID_B, {"color": "sdr"})
    assert (await _state(did))["state"] == "stale"
    await ve.render(EMP, 7, did, "preview")
    await t1._claim_run(mem)
    pv = (await cs.get(7, did))["video"]["preview"]
    v = await ve.current(EMP, 7, did)
    assert v["preview"]["fresh"] and v["can_final"] and pv["key"] != row["video"]["preview"]["key"]
    assert pv["key_base"] == row["video"]["preview"]["key_base"] == cj.render_key(await cs.get(7, did)), \
        "只按内容的指纹没变（剪辑没动）"
    await _choose(did, VID_B, {"color": "auto"})
    assert (await _state(did))["stale_reason"] == "media", "按新点选出的预览：改回自动识别又过期"


async def test_剪辑改了_过期原因是剪辑不是素材(mem: cc.MemBackend, lib: MemChoices,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    row = await _previewed(mem, monkeypatch)
    await ve.edit(EMP, 7, row["id"], [{"op": "set_caption", "shot": 1, "text": "预览之后又改"}])
    pv = await _state(row["id"])
    assert pv["state"] == "stale" and pv["stale_reason"] == "edit"
    with pytest.raises(ve.EditError, match="请先出草稿预览"):
        await ve.render(EMP, 7, row["id"], "final", 2)


async def test_草稿视图_列表_端点_Aria_同口径(mem: cc.MemBackend, lib: MemChoices, actor: dict,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.sales.capabilities import chat_edit as ce
    row = await _previewed(mem, monkeypatch)
    did = row["id"]
    lst = await content_api.list_drafts(status=None, mine=0, limit=50, offset=0, user=EMP)
    assert next(i for i in lst["items"] if i["id"] == did)["video"]["preview"]["fresh"] is True
    await _choose(did, VID_B, {"lens": 1.33})
    d = await content_api.get_draft(did, user=EMP)
    assert d["video"]["preview"]["fresh"] is False
    lst = await content_api.list_drafts(status=None, mine=0, limit=50, offset=0, user=EMP)
    assert next(i for i in lst["items"] if i["id"] == did)["video"]["preview"]["fresh"] is False, "列表与详情同口径"
    g = await video_edit_api.get_edit(did, user=EMP)
    assert g["edit"]["preview"]["state"] == "stale" and g["edit"]["preview"]["stale_reason"] == "media"
    assert g["draft"]["video"]["preview"]["fresh"] is False
    a = await ce.get_video_edit(did)
    assert a["preview"] == "stale" and a["preview_note"] == STALE_MSG and a["can_final"] is False
    no = await ce.render_video_edit(did, "final", a["rev"])
    assert no["ok"] is False and no["error"] == STALE_MSG
    await _choose(did, VID_B, {"lens": "auto"})
    a2 = await ce.get_video_edit(did)
    assert a2["preview"] == "done" and "preview_note" not in a2 and a2["can_final"]


# ═══ ③ 别的草稿 ═══════════════════════════════════════════════════════════════
async def test_别的草稿不受影响_同机型记忆按定义两条都过期(mem: cc.MemBackend, lib: MemChoices,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    a = await _previewed(mem, monkeypatch)
    b = await _previewed(mem, monkeypatch)
    await _choose(a["id"], VID_B, {"color": "sdr"})                      # 只改 A 这一个素材
    assert (await _state(a["id"]))["state"] == "stale"
    assert (await _state(b["id"]))["fresh"], "别的草稿不受影响"
    await _choose(a["id"], VID_B, {"color": "auto"})
    await _choose(a["id"], VID_B, {"speed": "normal"}, remember=True)    # 同机型同设置的记忆（企业级）
    assert (await _state(a["id"]))["stale_reason"] == "media"
    assert (await _state(b["id"]))["stale_reason"] == "media", "同机型记忆：同机型同设置的素材一起变（按定义）"
    await _choose(a["id"], VID_B, {"speed": "auto"}, remember=True)      # 记忆删掉
    assert (await _state(a["id"]))["fresh"] and (await _state(b["id"]))["fresh"]


# ═══ ④ 出预览期间改了点选 → 丢掉这一版、按最新的重出 ═══════════════════════════════
async def test_出预览期间改了点选_丢掉这一版按最新的重出(mem: cc.MemBackend, lib: MemChoices,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _probed(mem)
    sv = sys.modules["poc_pharma.shared.short_video"]
    real = sv.render
    calls: list[int] = []

    def _render(spec: dict, workdir: str) -> dict:
        if not calls:      # 第一次出预览的过程中，有人在素材识别里改了色彩（直接改内存表·工作线程里）
            lib.ch[(7, "file", ml.file_key(d["id"], VID_B))] = {
                "scope": "file", "key": ml.file_key(d["id"], VID_B), "choice": {"color": "sdr"}, "label": "",
                "set_by": "boss@x", "set_by_name": "王老板", "updated_at": datetime.now(UTC)}
        calls.append(1)
        return real(spec, workdir)

    monkeypatch.setattr(sv, "render", _render)
    await ve.edit(EMP, 7, d["id"], t1.EXAMPLE, preview=True)
    await t1._claim_run(mem)
    row = await cs.get(7, d["id"])
    assert row["video"]["render"]["state"] == "queued" and row["video"]["render"]["mode"] == "preview"
    assert not row["video"].get("preview"), "按旧点选出的预览丢掉，不冒充新版"
    assert not list(cs.media_dir(7, d["id"]).glob("preview_*")), "丢掉的预览文件不留孤儿"
    await t1._claim_run(mem)
    v = await ve.current(EMP, 7, d["id"])
    assert v["preview"]["fresh"] and v["can_final"] and len(calls) == 2


async def test_预览用的识别结果与指纹记的是同一份(mem: cc.MemBackend, lib: MemChoices,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    seen = cc._fake_modules(monkeypatch)
    d = await _probed(mem)
    await _choose(d["id"], VID_B, {"color": "pq", "lens": 1.5})
    await ve.edit(EMP, 7, d["id"], t1.EXAMPLE, preview=True)
    await t1._claim_run(mem)
    shot = next(s for s in seen[-1]["shots"] if s["kind"] == "video")
    assert shot["color"] == "pq" and shot["desqueeze"] == 1.5, "成片按合并后的点选出"
    row = await cs.get(7, d["id"])
    eff = await cj.effective_media(7, row)
    assert row["video"]["preview"]["key"] == cj.render_key(row, eff) != cj.render_key(row)


# ═══ ⑤ 识别结果只经 effective_media / effective_for ═══════════════════════════════
async def test_人工点选盖过自动识别_不直接读detect(mem: cc.MemBackend, lib: MemChoices) -> None:
    d = await _probed(mem)
    row = await cs.get(7, d["id"])
    assert row["media"][1]["probe"]["detect"]["color"]["value"] == "hlg"
    await _choose(d["id"], VID_B, {"color": "sdr"})
    mi = cj.media_intent(row, await cj.effective_media(7, row))
    assert mi[VID_B]["color"] == "sdr", "自动识别说 HLG、人工选了普通：按人工的"
    for fn in (cj.media_intent, cj.media_intent_digest, cj.render_key, cj.preview_fresh, cj.preview_stale_reason):
        src = inspect.getsource(fn)
        assert "detect" not in src and "probe" not in src, fn.__name__
    for f in ("poc_pharma/shared/video_edit.py", "poc_pharma/video_edit_api.py",
              "poc_pharma/agents/sales/capabilities/chat_edit.py"):
        assert '"detect"' not in (t1.ROOT / f).read_text(encoding="utf-8"), f


async def test_批量读识别结果_与逐条同一份(mem: cc.MemBackend, lib: MemChoices) -> None:
    a, b = await _probed(mem), await _probed(mem)
    await _choose(a["id"], VID_B, {"color": "sdr"})
    rows = [await cs.get(7, a["id"]), await cs.get(7, b["id"])]
    many = await cj.effective_media_many(7, rows)
    assert many == {r["id"]: await cj.effective_media(7, r) for r in rows}
    assert await cj.effective_media_many(7, []) == {}

    async def _boom(eid: int, drafts: Any) -> Any:
        raise RuntimeError("db down")

    with pytest.MonkeyPatch.context() as mp2:
        mp2.setattr(ml, "effective_many", _boom)
        assert await cj.effective_media_many(7, rows) == {}, "识别表读不到：按没有识别结果算（列表照常打开）"


def test_界面_过期提示两种原因_词典齐() -> None:
    src = (t1.SRC / "VideoEdit.tsx").read_text(encoding="utf-8")
    assert 'pv.stale_reason === "media"' in src and 't("预览已过期，请重新预览")' in src
    assert 't("素材的色彩、帧率或镜头设置有变化")' in src and 't("剪辑改过了，要重新出草稿预览")' in src
    assert "stale_reason?: string" in src
    en, ms = t1._keys("i18n_en.ts"), t1._keys("i18n_ms.ts")
    for k in ("预览已过期，请重新预览", "素材的色彩、帧率或镜头设置有变化", STALE_MSG):
        assert k in en and k in ms, k
