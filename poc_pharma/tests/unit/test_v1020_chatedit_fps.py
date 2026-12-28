"""对话剪辑·一句话改帧率行为锁。

edit_video 新增固定操作 set_fps（不并进 set_output·理由见 shared/video_edit.OPS 的注释）：
① 取值与成片面板同一个校验（video_presets.check_fps）：17 档预设 / auto / source / 自定义 1～240 的整数或 1001 制式；
   12.5、7.5、0、241、乱写都拒并说人话（不写库）；没给帧数问一句（不当成 auto 猜）；
② 改帧率 = 改了内容：内容指纹变 / 回草稿 / 清安全闸报告 / 审批中的单撤回 / 老板在预览里的旧确认作废 / 旧终版 video_stale 拦；
   改成一样的不起新版本；撤回 / 回到某一版帧率跟着回去、指纹回到原来那份；
③ 与成片面板改帧率结果一致：对话 set_fps、剪辑描述面板的 set_format、成片设置的「生成视频」三条路存出同一份规格、
   成片引擎拿到同一份选路（帧率 / 每路编码 / 每个平台拿哪一路 / 换算提示）；
④ 各平台换算在预览和终版都生效（同一个 plan_outputs）：终版每个平台那一版按 PLATFORM_FPS 换算、所选帧率没平台能用时另出成片原版；
   草稿预览 = 主版本的帧率（「出一版兼容」= 换算后的那一个）；工具返回 fps_plan 如实说各平台几帧；
⑤ 工具：set_fps 在 AI 操作里、描述里的帧率取值全部由代码常量拼出（对拍）、无英文双引号、「流畅一点」先问；
   端点请求体带 fps（OpenAPI 已再生成）；前端版本记录标签与英/马译文；
⑥ 真出片（本机 ffmpeg 现场合成小样片·跑法 flock ~/lucia_work/heavy.lock）：对话改 119.88 → 草稿预览 ffprobe 回读
   120000/1001 → 终版 B站那一版 119.88、TikTok 那一版 59.94（逐路回读）。
不调真实 AI：审查员「原文照回」替身；①～⑤ 成片模块用替身。
"""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import content_api, video_edit_api
from poc_pharma.agents.sales.capabilities import chat_edit as ce
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import publish_approval as pa
from poc_pharma.shared import publish_guard as pg
from poc_pharma.shared import video_edit as ve
from poc_pharma.shared import video_presets as vp
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_chatedit as t1

mem = cc.mem
tickets = cc.tickets
actor = cc.actor
withdrawn = t1.withdrawn
EMP, BOSS = cc.EMP, cc.BOSS
ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
_vdraft, _row, _claim_run = t1._vdraft, t1._row, t1._claim_run

# 合法取值 → 存库形状（整数档存整数·1001 制式存键·与成片面板 / check_fps 同一份）
GOOD: list[tuple[Any, Any]] = [
    *[(k, int(k) if vp.FPS[k][1] == 1 else k) for k in vp.FPS],
    ("auto", "auto"), ("source", "source"), (" Source ", "source"), ("AUTO", "auto"),
    (60, 60), ("60", 60), (60.0, 60), (23.98, "23.976"), ("23.98", "23.976"), ("30000/1001", "29.97"),
    ("120000/1001", "119.88"), ("18", 18), (72, 72), (" 18000/1001 ", "18000/1001"), ("14000/1001", "14000/1001"),
    (1, 1), (240, 240),
]
BAD: list[tuple[Any, str]] = [
    (12.5, vp.FPS_BAD_FORM), ("12.5", vp.FPS_BAD_FORM), (7.5, vp.FPS_BAD_FORM), ("29.5", vp.FPS_BAD_FORM),
    (0, vp.FPS_BAD), (-30, vp.FPS_BAD), ("60fps", vp.FPS_BAD), ("60 帧", vp.FPS_BAD), ("abc", vp.FPS_BAD),
    (True, vp.FPS_BAD), ([30000, 1001, 1], vp.FPS_BAD), ("1/0", vp.FPS_BAD),
    (241, vp.FPS_BAD_RANGE), ("300", vp.FPS_BAD_RANGE),
    (None, ve.MSG["need_fps"]), ("", ve.MSG["need_fps"]), ("   ", ve.MSG["need_fps"]),
]


def _panel_body(fps: Any) -> dict[str, Any]:
    """成片面板的请求体（RenderSpec.outToBody 默认值 + 配乐·只有帧率不同）：帧率键是纯数字时前端转成数字。"""
    v = int(fps) if isinstance(fps, str) and fps.isdigit() else fps
    return {"aspect": "9:16", "frame_mode": "platform", "source_fit": "original", "matte_in": "16:9", "res": "1080p",
            "fps": v, "codec": "h264", "bit_depth": 8, "hdr": "sdr", "rate": {"mode": "auto"},
            "outputs": "per_platform", "anamorphic": 1, "conform": "auto", "lut": None, "lut_scope": "log",
            "music": "soft_keys"}


def _panel_key(chat: Any) -> Any:
    """员工在成片面板里选 / 填同一个帧率时面板存下的键（自定义框里填的先按同规则认成键）。"""
    if isinstance(chat, str) and chat.strip().lower() in vp.FPS_MODES:
        return chat.strip().lower()
    return vp.parse_fps(chat.strip() if isinstance(chat, str) else chat)


_RS_KEYS = ("fps", "encodes", "short_side", "variant_map", "output_notes", "fps_min")


def _rs(rspec: dict[str, Any]) -> dict[str, Any]:
    return {k: copy.deepcopy(rspec.get(k)) for k in _RS_KEYS}


# ═══ ① 取值 ════════════════════════════════════════════════════════════════
@pytest.mark.parametrize(("value", "stored"), GOOD)
async def test_合法取值_与成片面板同一个校验(mem: cc.MemBackend, value: Any, stored: Any) -> None:
    d = await _vdraft()
    row = await _row(d["id"])
    base, _ = await ve.base_of(row)
    cand, used = ve.apply_ops(base, [{"op": "set_fps", "fps": value}], row)
    spec = ve._finalize(cand, row)
    assert spec["fps"] == stored and used == ["set_fps"]
    assert spec["fps"] == vp.check_fps(stored), "存库形状 = 成片面板 / 成片设置 normalize_spec 的形状（规整幂等）"
    assert ve.fps_choice(value) == stored
    assert {k: v for k, v in spec.items() if k != "fps"} == {k: v for k, v in base.items() if k != "fps"}, \
        "只动帧率：镜头 / 字幕 / 画幅 / 清晰度码率一个不碰"


@pytest.mark.parametrize(("value", "msg"), BAD)
async def test_非法取值_拒并说人话_不写库(mem: cc.MemBackend, actor: dict, value: Any, msg: str) -> None:
    d = await _vdraft()
    row = await _row(d["id"])
    base, _ = await ve.base_of(row)
    with pytest.raises(ve.EditError) as ei:
        ve.apply_ops(base, [{"op": "set_fps", "fps": value}], row)
    assert str(ei.value) == msg
    before = copy.deepcopy(mem.rows[d["id"]])
    r = await ce.edit_video(d["id"], [{"op": "set_fps", "fps": value}])
    assert r == {"ok": False, "error": msg} and mem.rows[d["id"]] == before, "说清为什么不行、一个字都不写库"


def test_说人话_12点5就是这句() -> None:
    with pytest.raises(ve.EditError, match="^自定义帧率只能是整数（如 18）或 1001 制式（如 23.976、30000/1001）$"):
        ve.fps_choice(12.5)
    assert ve.MSG["need_fps"] == "要改成多少帧？"
    assert (vp.FPS_BAD, vp.FPS_BAD_RANGE) == ("帧率不在可选范围内", "帧率要在 1～240 帧之间")


def test_set_fps是AI能用的固定操作_界面整组设置仍不给AI() -> None:
    assert "set_fps" in ve.OPS and "set_fps" in ve.AI_OPS and "set_format" not in ve.AI_OPS
    assert ve.OP_LABELS["set_fps"] == "改帧率" and ve.OP_LABELS["set_output"] == "改清晰度和码率"
    assert ve.MSG["need_output"] == "要改清晰度还是码率？", "set_output 的语义与报错一字不动"


# ═══ ② 安全边界 ════════════════════════════════════════════════════════════
async def test_改帧率_指纹变_回草稿_审批撤回_老板旧确认作废_旧终版拦(mem: cc.MemBackend, tickets: list, withdrawn: list,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft(channels=["tiktok"])
    await cj.queue_render(7, d["id"], {})
    await _claim_run(mem)
    sub = await pa.submit(EMP, d["id"])
    assert sub["ok"] and sub["ticket_id"] == 100
    row = await _row(d["id"])
    assert row["status"] == "pending" and row["approval_id"] == 100
    h0 = row["content_hash"]
    old = {"draft_id": d["id"], "content_hash": h0, "channels": row["channels"], "kind": "video", "previewed_hash": h0}
    assert (await pa._verified(old, ticket=100, eid=7))["id"] == d["id"], "改之前：老板在预览里确认过的单能执行"
    res = await ve.edit(EMP, 7, d["id"], [{"op": "set_fps", "fps": "60"}], confirm_withdraw=True)   # 审批中要先确认
    row = await _row(d["id"])
    assert res["changed"] and row["video"]["spec"]["fps"] == 60 and row["video"]["edit"]["ops"] == ["set_fps"]
    assert row["status"] == "draft" and row["guard"] is None and withdrawn == [(7, 100)], "审批中的单自动撤回"
    assert cs.content_hash(row) != h0, "帧率进内容指纹"
    with pytest.raises(pa.ContentChangedError):
        await pa._verified(old, ticket=100, eid=7)
    with pytest.raises(HTTPException) as ei:
        await content_api.decide_draft(d["id"], content_api.DecideBody(action="approve", content_hash=h0), user=BOSS)
    assert ei.value.status_code == 409
    assert pg.video_stale(row), "旧终版是按旧帧率出的：对不上规格"
    rep = await pg.check_draft(row)
    assert any(b["rule"] == "video_stale" for b in rep["blocked"])
    again = await pa.submit(EMP, d["id"])
    assert again["ok"] is False and any(b["rule"] == "video_stale" for b in again["blocked"]["blocked"]), \
        "要重出终版、重新提交、老板重新在预览里确认"


async def test_改成一样的帧率_不写库不起新版本(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], [{"op": "set_fps", "fps": "29.97"}])
    before = copy.deepcopy(mem.rows[d["id"]])
    for same in ("29.97", "30000/1001", 29.97, "29.970"):
        res = await ve.edit(EMP, 7, d["id"], [{"op": "set_fps", "fps": same}])
        assert res["changed"] is False and res["rev"] == 1 and mem.rows[d["id"]] == before, same
    fresh = await _vdraft()
    res = await ve.edit(EMP, 7, fresh["id"], [{"op": "set_fps", "fps": "auto"}])
    assert res["changed"] is False and ve.rev_of(await _row(fresh["id"])) == 0, "默认就是自动：改了等于没改"


async def test_撤回后帧率恢复_指纹回到原来那份_回到某一版也跟着回(mem: cc.MemBackend, actor: dict,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft(channels=["tiktok"])
    await cj.queue_render(7, d["id"], {})
    await _claim_run(mem)
    rendered = await _row(d["id"])
    h0, spec0 = cs.content_hash(rendered), copy.deepcopy(rendered["video"]["spec"])
    assert spec0["fps"] == "auto"
    r = await ce.edit_video(d["id"], [{"op": "set_fps", "fps": "119.88"}], preview=False)
    assert r["ok"] and r["fps"] == "119.88" and r["done"] == ["改帧率"]
    assert pg.video_stale(await _row(d["id"]))
    u = await ce.undo_video_edit(d["id"])
    row = await _row(d["id"])
    assert u["ok"] and u["back_to"] == 0 and u["fps"] == "auto"
    assert row["video"]["spec"] == spec0 and cs.content_hash(row) == h0 and not pg.video_stale(row), \
        "撤回 = 帧率回到原来、旧终版又对得上"
    r1 = await ce.edit_video(d["id"], [{"op": "set_fps", "fps": "60"}], preview=False)
    await ce.edit_video(d["id"], [{"op": "set_fps", "fps": "24"}], preview=False)
    assert (await _row(d["id"]))["video"]["spec"]["fps"] == 24
    back = await ce.undo_video_edit(d["id"], to_rev=r1["rev"])
    assert back["ok"] and back["fps"] == "60" and (await _row(d["id"]))["video"]["spec"]["fps"] == 60


# ═══ ③ 与成片面板改帧率结果一致 ══════════════════════════════════════════════
@pytest.mark.parametrize("chat", [*vp.FPS, "auto", "source", "18", "18000/1001", "23.98", "72", 60, 23.976])
async def test_与成片面板改帧率结果一致_三条路同一份规格同一份选路(mem: cc.MemBackend, actor: dict,
                                                   monkeypatch: pytest.MonkeyPatch, chat: Any) -> None:
    cc._fake_modules(monkeypatch)
    chans = ["tiktok", "bilibili", "facebook"]
    da, db, dc = await _vdraft(channels=chans), await _vdraft(channels=chans), await _vdraft(channels=chans)
    # 对话：Aria 调 edit_video（set_fps）
    r = await ce.edit_video(da["id"], [{"op": "set_fps", "fps": chat}], preview=False)
    assert r["ok"], r
    # 剪辑描述面板：「草稿预览」前把成片设置整组存成这一版（set_format·和库里一样的项不起变化）
    await ve.edit(EMP, 7, db["id"], [{"op": "set_format", "format": _panel_body(_panel_key(chat))}])
    # 成片设置「生成视频」（RenderBody·剪辑过的草稿）：先有剪辑描述，再从成片设置改帧率
    rowc = await ve._materialize_unrendered(EMP, 7, await _row(dc["id"]))
    assert ve.is_materialized(rowc["video"]["spec"])
    await content_api.render_draft(dc["id"], content_api.RenderBody(**_panel_body(_panel_key(chat))), user=EMP)
    sa, sb, sc = [(await ve.base_of(await _row(x["id"])))[0] for x in (da, db, dc)]   # auto = 默认：三条路都不写库
    assert sa == sb == sc, "三条路存出同一份规格（帧率键 / 其余项都一样）"
    assert sa["fps"] == vp.check_fps(_panel_key(chat))
    rowa = await _row(da["id"])
    if not ve.is_materialized(rowa["video"].get("spec")):   # 改成 auto = 没改：第一次出预览时才写起始剪辑描述（同一步）
        rowa = await ve._materialize_unrendered(EMP, 7, rowa)
    ra, rc = await cj._render_spec(rowa), await cj._render_spec(await _row(dc["id"]))
    assert _rs(ra[0]) == _rs(rc[0]), "成片引擎拿到同一份选路：合成帧率 / 每路帧率 / 平台拿哪一路 / 换算提示"


# ═══ ④ 各平台换算：预览与终版 ══════════════════════════════════════════════════
async def _preview_then_final(mem: cc.MemBackend, seen: list[dict], did: int) -> tuple[dict, dict]:
    await _claim_run(mem)
    prev = seen[-1]
    fin = await ce.render_video_edit(did, "final", ve.rev_of(await _row(did)))
    assert fin["ok"], fin
    await _claim_run(mem)
    return prev, seen[-1]


async def test_换算_TikTok降到5994_B站原样11988_预览是主版本(mem: cc.MemBackend, actor: dict,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    seen = cc._fake_modules(monkeypatch)
    d = await _vdraft(channels=["tiktok", "bilibili"])
    r = await ce.edit_video(d["id"], [{"op": "set_fps", "fps": "119.88"}])
    assert r["ok"] and r["preview"] == "queued"
    assert r["fps_plan"]["by_platform"] == {"TikTok": "59.94", "B站": "119.88"}
    assert any("TikTok 那一版自动降到 59.94 帧" in x for x in r["fps_plan"]["notes"])
    assert not any("成片原版" in x for x in r["fps_plan"]["notes"]), "B站能直接用 119.88：不另出原版"
    prev, fin = await _preview_then_final(mem, seen, d["id"])
    assert prev["fps"] == "119.88" and prev["encodes"] == [{"name": "e0", "short_side": cj.PREVIEW_SHORT, "codec": "h264",
                                                             "bit_depth": 8, "hdr": "sdr", "rate": None, "audio_kbps": 128}]
    assert fin["fps"] == "119.88"
    by = {e["name"]: e for e in fin["encodes"]}
    assert fin["variant_map"] == {"bilibili": "e0", "tiktok": "e1"}
    assert "fps" not in by["e0"] and by["e1"]["fps"] == "59.94", "只改 TikTok 那一版"
    assert {"kind": "fps_cap", "platform": "tiktok", "value": "59.94"} in fin["output_notes"]
    plan = vp.plan_outputs((await _row(d["id"]))["video"]["spec"], ["tiktok", "bilibili"])
    assert fin["variant_map"] == plan["per_platform"] and [e.get("fps") for e in plan["encodes"]] == ["119.88", "59.94"]


@pytest.mark.parametrize(("chans", "fps", "per", "master_note"), [
    (["tiktok"], "119.88", {"tiktok": "59.94"}, "另出一版 119.88 帧的成片原版"),
    (["facebook"], "12", {"facebook": "24"}, "另出一版 12 帧的成片原版"),
    (["instagram", "youtube"], "100", {"instagram": "50", "youtube": "50"}, "另出一版 100 帧的成片原版"),
])
async def test_换算_所选帧率没平台能用_另出成片原版_预览按原版(mem: cc.MemBackend, actor: dict, monkeypatch: pytest.MonkeyPatch,
                                                chans: list[str], fps: str, per: dict[str, str], master_note: str) -> None:
    seen = cc._fake_modules(monkeypatch)
    d = await _vdraft(channels=chans)
    r = await ce.edit_video(d["id"], [{"op": "set_fps", "fps": fps}])
    assert r["ok"] and any(master_note in x for x in r["fps_plan"]["notes"])
    assert r["fps_plan"]["by_platform"] == {vp.PLATFORMS[p]["label"]: vp.fps_label(k) for p, k in per.items()}
    prev, fin = await _preview_then_final(mem, seen, d["id"])
    assert vp.parse_fps(prev["fps"]) == fps and vp.parse_fps(fin["fps"]) == fps, "草稿预览 = 主版本（成片原版）的帧率"
    by = {e["name"]: e for e in fin["encodes"]}
    assert "fps" not in by["e0"] and set(fin["variant_map"]) == set(chans) and "e0" not in fin["variant_map"].values(), \
        "e0 = 成片原版（不归任何平台）"
    assert {p: by[n]["fps"] for p, n in fin["variant_map"].items()} == per


async def test_换算_出一版兼容_预览和终版都按换算后的帧率(mem: cc.MemBackend, actor: dict,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    seen = cc._fake_modules(monkeypatch)
    d = await _vdraft(channels=["tiktok", "bilibili"])
    await ve.edit(EMP, 7, d["id"], [{"op": "set_format", "format": {"outputs": "single"}}])   # 成片面板里选「出一版兼容」
    r = await ce.edit_video(d["id"], [{"op": "set_fps", "fps": "119.88"}])
    assert r["ok"] and r["fps_plan"]["by_platform"] == {"TikTok": "59.94", "B站": "59.94"}
    prev, fin = await _preview_then_final(mem, seen, d["id"])
    assert prev["fps"] == "59.94" and fin["fps"] == "59.94", "一个文件给所有平台：取所有平台都收的帧率"
    assert len(fin["encodes"]) == 1 and "fps" not in fin["encodes"][0]
    assert fin["variant_map"] == {"tiktok": "e0", "bilibili": "e0"}


async def test_自动与跟随原片_成片时按素材定_工具如实说(mem: cc.MemBackend, actor: dict) -> None:
    d = await _vdraft(channels=["tiktok"])
    await ve.edit(EMP, 7, d["id"], [{"op": "set_fps", "fps": "60"}])
    r = await ce.edit_video(d["id"], [{"op": "set_fps", "fps": "source"}], preview=False)
    assert r["ok"] and r["fps"] == "source" and r["fps_plan"]["fps"] == "source"
    assert "按素材定帧率" in r["fps_plan"]["note"] and f"最高 {vp.FPS_SOURCE_MAX} 帧" in r["fps_plan"]["note"]
    g = await ce.get_video_edit(d["id"])
    assert g["fps"] == "source" and "fps_plan" not in g


async def test_只改清晰度_不带帧率说明_帧率不动(mem: cc.MemBackend, actor: dict) -> None:
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], [{"op": "set_fps", "fps": "50"}])
    r = await ce.edit_video(d["id"], [{"op": "set_output", "res": "720p"}], preview=False)
    assert r["ok"] and "fps_plan" not in r and r["fps"] == "50" and (await _row(d["id"]))["video"]["spec"]["fps"] == 50
    four_k = await ce.edit_video(d["id"], [{"op": "set_output", "res": "2160p"}, {"op": "set_fps", "fps": "60"}],
                                 preview=False)
    assert four_k["ok"] and four_k["rev"] == 3 and four_k["done"] == ["改清晰度和码率", "改帧率"], "「4K 60 帧」= 一版两项"


# ═══ ⑤ 工具描述 / 端点 / 前端 ════════════════════════════════════════════════
def _tool(name: str) -> dict[str, Any]:
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    return next(t for t in SALES_TOOLS if t["name"] == name)


def test_工具描述_帧率取值全部来自代码常量_怎么填_什么时候不要改() -> None:
    ev = _tool("edit_video")
    desc = ev["description"]
    items = ev["input_schema"]["properties"]["ops"]["items"]["properties"]
    assert items["op"]["enum"] == list(ve.AI_OPS) and "set_fps" in items["op"]["enum"]
    assert items["fps"]["type"] == "string" and "set_fps" in items["fps"]["description"]
    assert '"' not in desc and '"' not in items["fps"]["description"]
    assert "、".join(vp.FPS) in desc and f"这 {len(vp.FPS)} 档" in desc, "17 档预设逐个列出、顺序与代码一致"
    assert all(m in desc for m in vp.FPS_MODES) and f"source 跟随原片（最高 {vp.FPS_SOURCE_MAX} 帧）" in desc
    assert f"自定义 {vp.FPS_RANGE[0]} 到 {vp.FPS_RANGE[1]} 之间的整数" in desc and "12.5" in desc
    for said, fill in (("改成 60 帧", "60"), ("电影感 24 帧", "24"), ("跟原片一样", "source")):
        assert f"「{said}」填 {fill}" in desc, said
        assert ve.fps_choice(fill) in (int(fill) if fill.isdigit() else fill,)
    assert "填 23.976" in desc and ve.fps_choice("23.976") == "23.976"
    with pytest.raises(ve.EditError):
        ve.fps_choice("12.5")
    assert "什么时候不要改帧率" in desc and "流畅一点" in desc and "先问一句" in desc and "不要顺手带上 set_fps" in desc
    tt = vp.PLATFORM_FPS["tiktok"]["max"]
    to = vp.fps_key(vp.fit_fps(vp.fps_fraction("119.88"), *vp.fps_window("tiktok")))
    assert f"如 TikTok 最高 {tt}，119.88 那一版降到 {to}" in desc and (tt, to) == (60, "59.94"), "示例数字与平台表一致"
    assert "fps_plan" in desc and "帧率时调用" in desc
    assert "帧率 fps" in _tool("get_video_edit")["description"]


def test_Nova转派描述含帧率_旧工具schema不动() -> None:
    from poc_pharma.agents.orchestrator.tool_runner import ROUTE_TOOLS
    aria = next(t for t in ROUTE_TOOLS if t["name"] == "route_to_aria")["description"]
    assert "画幅、帧率，出预览和终版" in aria
    cs_props = _tool("create_short_video")["input_schema"]["properties"]
    assert set(cs_props) == {"draft_id", "topic", "media_ids", "aspect", "lang"} and "fps" not in cs_props
    assert set(_tool("submit_for_publish")["input_schema"]["properties"]) == {"draft_id", "channels"}


async def test_端点_请求体带fps_与对话同一条路(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    for v, want in ((60, 60), ("29.97", "29.97"), (23.98, "23.976")):
        op = video_edit_api.EditOpBody(op="set_fps", fps=v)
        assert op.model_dump()["fps"] == v
        r = await video_edit_api.post_edit(d["id"], video_edit_api.EditBody(ops=[op]), user=EMP)
        assert r["changed"] and r["edit"]["fps"] == str(want) and (await _row(d["id"]))["video"]["spec"]["fps"] == want
    with pytest.raises(HTTPException) as ei:
        await video_edit_api.post_edit(d["id"], video_edit_api.EditBody(ops=[video_edit_api.EditOpBody(op="set_fps", fps=12.5)]),
                                       user=EMP)
    assert ei.value.status_code == 400 and ei.value.detail == vp.FPS_BAD_FORM
    assert "set_fps" in (await video_edit_api.get_edit(d["id"], user=EMP))["edit"]["options"]["ops"]


def test_OpenAPI与前端类型已再生成() -> None:
    spec = json.loads((ROOT / "frontend" / "openapi.json").read_text(encoding="utf-8"))
    fps = spec["components"]["schemas"]["EditOpBody"]["properties"]["fps"]
    kinds = {x.get("type") for x in fps["anyOf"]}
    assert kinds == {"integer", "number", "string", "null"}, "与 RenderBody.fps 同类型"
    gen = (SRC / "api-types.gen.ts").read_text(encoding="utf-8")
    seg = gen[gen.index("EditOpBody: {"):]
    seg = seg[:seg.index("};")]
    assert "fps?: number | string | null;" in seg


def test_前端_版本记录标签_英马译文() -> None:
    ve_tsx = (SRC / "VideoEdit.tsx").read_text(encoding="utf-8")
    assert 'set_fps: "改帧率"' in ve_tsx and 'set_output: "改清晰度和码率"' in ve_tsx
    en, ms = t1._keys("i18n_en.ts"), t1._keys("i18n_ms.ts")
    for zh in ("改帧率", "要改成多少帧？", vp.FPS_BAD, vp.FPS_BAD_FORM, vp.FPS_BAD_RANGE):
        assert zh in en and zh in ms, zh


# ═══ ⑥ 真出片 ══════════════════════════════════════════════════════════════
HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _rates(path: Path) -> tuple[str, str, int, float, int]:
    r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                        "stream=r_frame_rate,avg_frame_rate,nb_read_frames,width:format=duration", "-of", "json", str(path)],
                       capture_output=True, check=True)
    j = json.loads(r.stdout)
    s = j["streams"][0]
    return s["r_frame_rate"], s["avg_frame_rate"], int(s["nb_read_frames"]), float(j["format"]["duration"]), int(s["width"])


@pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")
async def test_真出片_对话改11988_预览回读_终版各平台各一版(mem: cc.MemBackend, actor: dict, tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import Image
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    monkeypatch.setattr(cj, "PREVIEW_SHORT", 120)
    real = cj._call_render

    def _small(spec: dict[str, Any], workdir: Any, progress: Any, stop: Any = None) -> dict[str, Any]:
        s2 = {**spec, "quality": "draft", "short_side": 120, "encodes": [{**e, "short_side": 120} for e in spec["encodes"]]}
        return real(s2, workdir, progress, stop)

    monkeypatch.setattr(cj, "_call_render", _small)
    d = await cc._new(EMP, kind="video", body="", lang="en", channels=["tiktok", "bilibili"])
    did = int(d["id"])
    ddir = cs.media_dir(7, did)
    Image.new("RGB", (320, 320), (200, 120, 40)).save(ddir / "m_00000000000a.png")
    await cs.update(7, did, {}, media=[{"id": "m_00000000000a", "kind": "image", "name": "m_00000000000a.png",
                                        "label": "a.png", "rel_path": cs.rel_path(7, did, "m_00000000000a.png"),
                                        "sha256": "a", "size": 1}])
    # 界面那边先把配乐 / 片尾卡关掉（短·快）——帧率走对话
    await ve.edit(EMP, 7, did, [{"op": "set_format", "format": {"music": "none", "end_card": None, "aspect": "1:1"}},
                                {"op": "set_duration", "shot": 1, "seconds": 1}])
    r = await ce.edit_video(did, [{"op": "set_fps", "fps": "119.88"}])
    assert r["ok"] and r["preview"] == "queued", r
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    row = await cs.get(7, did)
    pv = row["video"]["preview"]
    assert pv and cj.preview_fresh(row), row["video"].get("render")
    rf, af, n, dur, w = _rates(ddir / pv["mp4"].rsplit("/", 1)[-1])
    assert (rf, af, w) == ("120000/1001", "120000/1001", 120) and abs(dur - 1.0) < 0.1 and abs(n - 120) <= 2, \
        "草稿预览按主版本 119.88 出（有理数原样写进文件）"
    fin = await ce.render_video_edit(did, "final", ve.rev_of(row))
    assert fin["ok"], fin
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    row = await cs.get(7, did)
    v = row["video"]
    assert v["render"]["state"] == "done", v["render"]
    assert v["out"]["fps"] == "120000/1001" and set(v["variants"]) == {"tiktok", "bilibili"}
    assert v["variants"]["tiktok"]["fps"] == "60000/1001" and v["variants"]["bilibili"]["fps"] == "120000/1001"
    tt = _rates(ddir / v["variants"]["tiktok"]["mp4"].rsplit("/", 1)[-1])
    bl = _rates(ddir / v["variants"]["bilibili"]["mp4"].rsplit("/", 1)[-1])
    assert tt[:2] == ("60000/1001", "60000/1001") and abs(tt[2] - 60) <= 1, "TikTok 那一版整除降到 59.94"
    assert bl[:2] == ("120000/1001", "120000/1001") and abs(bl[2] - 120) <= 2, "B站那一版原样 119.88"
    assert cj.video_for(row, "tiktok")["fps"] == "60000/1001" and cj.video_for(row, "bilibili")["fps"] == "120000/1001"
    from poc_pharma.shared import platform_rules as pr
    assert next(x for x in pr.evaluate("tiktok", pr.facts(row, "tiktok")) if x["type"] == "video_fps")["ok"]
