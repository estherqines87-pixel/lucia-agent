"""专业视频·对话剪辑路 A v1 行为锁（调研报告 11.3 / 十四节「对话剪辑路 A v1」）。

固定编辑操作（选镜头 / 改入出点 / 调顺序 / 改字幕 / 变速 / 转场 / 画幅 / 码率预设）改草稿的剪辑描述（= video.spec·带版本号），
先出低清草稿预览、员工确认后出终版。锁住：
① 起始剪辑描述（还没剪过的草稿按成片默认值现算·打开看不写库·编号稳定·规整幂等）；
② 每个操作的语义与人话报错（shot 编号按这组操作开始前的编号·秒数/速度/转场/画幅/码率取值是真值）；
③ 安全边界：改了 = 内容指纹变 = 回草稿 / 清安全闸报告 / 审批中的单撤回 / 老板之前在预览里的确认作废（_verified 拦）/
   旧终版对不上规格（video_stale 拦）；改过的字幕照样被发布安全闸拦（受管制价 / 内部用语 / 绝对化）；
④ 预览：只写 video.preview（不改状态 / 不进内容指纹 / 不进素材包 / 不是发布用的那一版）·低清一路 H.264·预览期间又改了自动重出；
   终版：必须有当前这一版的草稿预览、版本号对得上，且与预览是同一份规格；
⑤ 撤回 / 回到某一版（版本号只增不减·撤回后内容指纹回到原来那份）·删素材连带历史版本；
⑥ 权限与企业隔离（员工只动自己的·别家企业 404·经理可改）·并发（版本号对不上 409）；
⑦ Aria 四个新工具：登记齐（白名单 / RBAC / 风险分档 / 动作宣称守卫 / 能力名）、描述四件套、枚举 = 代码里的真值、
   没有任何能跑命令的口子、旧工具 schema 一字未动；端点（GET/POST edit·undo·render）。
不调真实 AI：审查员是「原文照回」替身，成片模块用替身（真出片在 test_v1020_chatedit_render.py）。
"""
from __future__ import annotations

import copy
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import content_api, dashboard_api, video_edit_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import publish_approval as pa
from poc_pharma.shared import publish_guard as pg
from poc_pharma.shared import video_edit as ve
from poc_pharma.shared import video_presets as vp
from poc_pharma.tests.unit import test_content_center_1018 as cc

mem = cc.mem
tickets = cc.tickets
notes = cc.notes
marks = cc.marks
actor = cc.actor
rx_names = cc.rx_names
EMP, EMP2, BOSS, MGR, OTHER = cc.EMP, cc.EMP2, cc.BOSS, cc.MGR, cc.OTHER
ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
SRC = ROOT / "frontend" / "src"
IMG_A, VID_B, IMG_C, VID_D = "m_00000000000a", "m_00000000000b", "m_00000000000c", "m_00000000000d"


def _item(mid: str, kind: str, did: int, *, dur: float | None = None, label: str = "") -> dict[str, Any]:
    ext = "png" if kind == "image" else "mp4"
    name = f"{mid}.{ext}"
    (cs.media_dir(7, did) / name).write_bytes(cc.PNG if kind == "image" else b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    it: dict[str, Any] = {"id": mid, "kind": kind, "name": name, "rel_path": cs.rel_path(7, did, name),
                          "sha256": f"sha-{mid}", "size": 64, "label": label or name}
    if dur is not None:
        it["dur"] = dur
    return it


async def _vdraft(user: dict[str, Any] = EMP, *, body: str = "第一句介绍新品。第二句讲卖点。第三句欢迎到店来看。",
                  four: bool = False, **kw: Any) -> dict[str, Any]:
    d = await cc._new(user, kind="video", body=body, **kw)
    did = int(d["id"])
    items = [_item(IMG_A, "image", did, label="门店外景.png"), _item(VID_B, "video", did, dur=12.0, label="产品特写.mp4"),
             _item(IMG_C, "image", did, label="海报.png")]
    if four:
        items.append(_item(VID_D, "video", did, dur=8.0, label="顾客试用.mp4"))
    return await cs.update(7, did, {}, media=items)


async def _row(did: int) -> dict[str, Any]:
    return await cs.get(7, did)


@pytest.fixture
def withdrawn(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []

    async def _w(eid: Any, ticket: int) -> bool:
        out.append((int(eid), int(ticket)))
        return True

    monkeypatch.setattr(pa, "withdraw", _w)
    return out


async def _claim_run(mem: cc.MemBackend) -> None:
    claimed = await mem.claim_render(cj._claim_stamp())
    assert claimed is not None
    await cj._run_render(claimed)


EXAMPLE = [{"op": "trim", "shot": 2, "head_sec": 3}, {"op": "set_caption", "shot": 2, "text": "限时到店体验"},
           {"op": "set_aspect", "aspect": "4:5"}]


# ═══ ① 起始剪辑描述 ════════════════════════════════════════════════════════
async def test_起始剪辑描述_按成片默认值现算_打开看不写库(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    before = copy.deepcopy(mem.rows[d["id"]])
    v = await ve.current(EMP, 7, d["id"])
    assert mem.rows[d["id"]] == before, "只是打开看：一个字都不写库"
    assert v["rev"] == 0 and v["materialized"] is False and v["can_undo"] is False
    shots = v["shots"]
    assert [s["media_id"] for s in shots] == [IMG_A, VID_B, IMG_C]
    assert [s["dur"] for s in shots] == [3.0, 12.0, 3.0], "图片 3 秒 / 视频按素材时长（与 _render_spec 同一套默认值）"
    assert shots[1]["in"] == 0 and shots[1]["out"] == 12.0 and shots[1]["speed"] == 1.0 and shots[1]["src_dur"] == 12.0
    assert shots[0]["transition"] == "" and shots[1]["transition"] == "dissolve"
    lines = [x for s in shots for x in s["lines"]]
    assert lines and all(x in d["body"] for x in lines), "字幕全部取自正文（按镜头分好）"
    assert v["aspect"] == "9:16" and v["res"] == "1080p" and v["quality"] == "auto"
    assert v["end_card"] == {"title": "测试企业", "subtitle": ""}
    v2 = await ve.current(EMP, 7, d["id"])
    assert [s["sid"] for s in v2["shots"]] == [s["sid"] for s in shots], "镜头编号稳定（多次打开不变）"


async def test_起始剪辑描述_规整幂等_选了TikTok不带片尾卡(mem: cc.MemBackend) -> None:
    d = await _vdraft(channels=["tiktok"])
    base, mat = await ve.base_of(await _row(d["id"]))
    assert mat is False and base["end_card"] is None
    assert ve._finalize(base, await _row(d["id"])) == base, "规整幂等（改了等于没改就不会写库）"
    assert base["captions"] == [] and base["captions_auto"] is False and base["auto_captions"] is False
    assert all(cj._SID.match(s["sid"]) for s in base["shots"])


async def test_起始剪辑描述_沿用已有镜头设置与时间字幕(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    spec = {"aspect": "16:9", "fps": 30, "music": "none", "end_card": None,
            "shots": [{"media_id": VID_B, "dur": 6.0, "caption": "旧镜头字", "speed": 0.5},
                      {"media_id": IMG_A, "dur": 4.0}],
            "captions": [{"start": 0.5, "end": 2.0, "text": "第一条"}, {"start": 2.2, "end": 5.0, "text": "第二条"},
                         {"start": 6.5, "end": 9.0, "text": "第三条"}], "captions_auto": False}
    mem.rows[d["id"]]["video"] = {"spec": spec}
    base, _ = await ve.base_of(await _row(d["id"]))
    assert [s["media_id"] for s in base["shots"]] == [VID_B, IMG_A] and base["shots"][0]["speed"] == 0.5
    assert base["shots"][0]["lines"] == ["第一条", "第二条"] and base["shots"][1]["lines"] == ["第三条"], \
        "按时间排的字幕按中点归到镜头（成片里本来就盖过每镜的字）"
    assert base["aspect"] == "16:9" and base["music"] == "none" and base["end_card"] is None


# ═══ ② 固定编辑操作 ════════════════════════════════════════════════════════
async def test_例句_第二个镜头剪掉前3秒_字幕改成_整体换4比5(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    base, _ = await ve.base_of(await _row(d["id"]))
    cand, used = ve.apply_ops(base, EXAMPLE, await _row(d["id"]))
    s2 = cand["shots"][1]
    assert s2["media_id"] == VID_B and s2["start"] == 3.0 and s2["dur"] == 9.0, "入点后移 3 秒、出点不动"
    assert s2["lines"] == ["限时到店体验"] and cand["aspect"] == "4:5"
    assert used == ["trim", "set_caption", "set_aspect"]


async def test_同一次调用按改之前的编号_删第2和第4个不会删错(mem: cc.MemBackend) -> None:
    d = await _vdraft(four=True)
    base, _ = await ve.base_of(await _row(d["id"]))
    cand, _u = ve.apply_ops(base, [{"op": "remove_shot", "shot": 2}, {"op": "remove_shot", "shot": 4}],
                            await _row(d["id"]))
    assert [s["media_id"] for s in cand["shots"]] == [IMG_A, IMG_C]
    with pytest.raises(ve.EditError, match="已经删掉了"):
        ve.apply_ops(base, [{"op": "remove_shot", "shot": 2}, {"op": "set_caption", "shot": 2, "text": "x"}],
                     await _row(d["id"]))


async def test_入出点_时长_变速_转场_取值与报错(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    row = await _row(d["id"])
    base, _ = await ve.base_of(row)

    def ap(*ops: dict[str, Any]) -> dict[str, Any]:
        return ve.apply_ops(base, list(ops), row)[0]

    s = ap({"op": "set_in_out", "shot": 2, "in_sec": 2, "out_sec": 7.5})["shots"][1]
    assert s["start"] == 2.0 and s["dur"] == 5.5
    with pytest.raises(ve.EditError, match="视频只有 12 秒"):
        ap({"op": "set_in_out", "shot": 2, "out_sec": 13})
    with pytest.raises(ve.EditError, match="是图片，没有入点出点"):
        ap({"op": "set_in_out", "shot": 1, "in_sec": 1})
    with pytest.raises(ve.EditError, match="出点要在入点之后"):
        ap({"op": "set_in_out", "shot": 2, "in_sec": 5, "out_sec": 4})
    s = ap({"op": "set_in_out", "shot": 2, "out_sec": 8}, {"op": "set_speed", "shot": 2, "speed": 0.5})["shots"][1]
    assert s["speed"] == 0.5 and s["dur"] == 16.0, "变速不动用的那段素材：0.5 倍 = 成片里占两倍时长"
    with pytest.raises(ve.EditError, match="会变成 24 秒"):
        ap({"op": "set_speed", "shot": 2, "speed": 0.5})
    with pytest.raises(ve.EditError, match="是图片，不能变速"):
        ap({"op": "set_speed", "shot": 1, "speed": 2})
    with pytest.raises(ve.EditError, match="0.25 倍到 4 倍"):
        ap({"op": "set_speed", "shot": 2, "speed": 5})
    allv = ap({"op": "set_speed", "shot": 0, "speed": 2})
    assert allv["shots"][1]["dur"] == 6.0 and "speed" not in allv["shots"][0], "shot=0 = 所有视频镜头（图片跳过）"
    assert ap({"op": "set_duration", "shot": 1, "seconds": 5})["shots"][0]["dur"] == 5.0
    with pytest.raises(ve.EditError, match="1 到 20 秒"):
        ap({"op": "set_duration", "shot": 1, "seconds": 25})
    with pytest.raises(ve.EditError, match="剪完只剩"):
        ap({"op": "trim", "shot": 1, "head_sec": 2.5})
    with pytest.raises(ve.EditError, match="前面几秒还是后面几秒"):
        ap({"op": "trim", "shot": 1})
    tr = ap({"op": "set_transition", "shot": 3, "transition": "cut"}, {"op": "set_transition", "shot": 2,
                                                                        "transition": "fade_black"})["shots"]
    assert tr[2]["transition"] == "cut" and tr[1]["transition"] == "fade_black" and "transition" not in tr[0]
    assert all(x.get("transition") == "cut" for x in ap({"op": "set_transition", "shot": 0, "transition": "cut"})["shots"][1:])
    with pytest.raises(ve.EditError, match="第 1 个镜头前面没有转场"):
        ap({"op": "set_transition", "shot": 1, "transition": "cut"})
    with pytest.raises(ve.EditError, match="溶解、硬切或黑场过渡"):
        ap({"op": "set_transition", "shot": 2, "transition": "wipe"})
    with pytest.raises(ve.EditError, match="没有第 9 个镜头"):
        ap({"op": "trim", "shot": 9, "head_sec": 1})
    with pytest.raises(ve.EditError, match="请说是第几个镜头"):
        ap({"op": "set_caption", "text": "x"})
    with pytest.raises(ve.EditError, match="不认识的剪辑操作"):
        ap({"op": "run_script"})


async def test_加删换挪镜头_画幅_清晰度码率(mem: cc.MemBackend) -> None:
    d = await _vdraft(four=True)
    row = await _row(d["id"])
    mem.rows[d["id"]]["video"] = {"spec": {"shots": [{"media_id": IMG_A}, {"media_id": VID_B}]}}
    row = await _row(d["id"])
    base, _ = await ve.base_of(row)
    c, _u = ve.apply_ops(base, [{"op": "add_shot", "media_id": VID_D, "to": 1}, {"op": "move_shot", "shot": 2, "to": 3},
                                {"op": "replace_media", "shot": 1, "media_id": IMG_C}], row)
    assert [s["media_id"] for s in c["shots"]] == [VID_D, IMG_C, VID_B]
    assert c["shots"][0]["dur"] == 8.0 and cj._SID.match(c["shots"][0]["sid"])
    with pytest.raises(ve.EditError, match="素材不在这条内容里"):
        ve.apply_ops(base, [{"op": "add_shot", "media_id": "m_ffffffffffff"}], row)
    with pytest.raises(ve.EditError, match="至少要留一个镜头"):
        ve.apply_ops(base, [{"op": "remove_shot", "shot": 1}, {"op": "remove_shot", "shot": 2}], row)
    f = ve._finalize(ve.apply_ops(base, [{"op": "set_aspect", "aspect": "source"},
                                         {"op": "set_output", "res": "2160p", "quality": "max"}], row)[0], row)
    assert f["aspect"] == "source" and f["frame_mode"] == "source" and f["res"] == "2160p"
    assert f["rate"] == {"mode": "quality", "quality": "max"}
    f2 = ve._finalize(ve.apply_ops(f, [{"op": "set_aspect", "aspect": "16:9"}, {"op": "set_output", "mbps": 12}], row)[0], row)
    assert f2["aspect"] == "16:9" and "frame_mode" not in f2 and f2["rate"] == {"mode": "bitrate", "mbps": 12.0}
    f3 = ve._finalize(ve.apply_ops(f2, [{"op": "set_output", "quality": "auto", "res": "1080p"}], row)[0], row)
    assert "rate" not in f3 and "res" not in f3, "回到默认 = 不存（与成片引擎「只存非默认项」同口径）"
    for bad, msg in (({"op": "set_aspect", "aspect": "5:4"}, "画幅不在可选范围内"),
                     ({"op": "set_output", "res": "8k"}, "720p、1080p、1440p 或 2160p"),
                     ({"op": "set_output", "quality": "ultra"}, "自动、标准、高或极高"),
                     ({"op": "set_output"}, "清晰度还是码率")):
        with pytest.raises(ve.EditError, match=msg):
            ve.apply_ops(base, [bad], row)


async def test_字幕_多行依次出现_放不下与超长都说人话(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    row = await _row(d["id"])
    base, _ = await ve.base_of(row)
    c, _u = ve.apply_ops(base, [{"op": "set_caption", "shot": 2, "text": "第一行\n\n第二行\r\n第三行"},
                                {"op": "set_caption", "shot": 1, "text": ""}], row)
    assert c["shots"][1]["lines"] == ["第一行", "第二行", "第三行"] and "lines" not in c["shots"][0]
    with pytest.raises(ve.EditError, match="放不下这么多行字幕"):
        ve.apply_ops(base, [{"op": "set_caption", "shot": 1, "text": "\n".join(["一行"] * 6)}], row)
    with pytest.raises(ve.EditError, match="一行字幕最多 120 个字"):
        ve.apply_ops(base, [{"op": "set_caption", "shot": 2, "text": "长" * 121}], row)
    with pytest.raises(ve.EditError, match="要把字幕改成什么"):
        ve.apply_ops(base, [{"op": "set_caption", "shot": 2}], row)
    with pytest.raises(ve.EditError, match="一次最多改 20 处"):
        ve.apply_ops(base, [{"op": "set_duration", "shot": 1, "seconds": 3}] * 21, row)


# ═══ ③ 安全边界 ════════════════════════════════════════════════════════════
async def test_改了_内容指纹变_回草稿清报告_审批中的单撤回(mem: cc.MemBackend, withdrawn: list) -> None:
    d = await _vdraft()
    mem.rows[d["id"]].update(status="pending", guard={"ok": True}, approval_id=100, content_hash="locked")
    h0 = cs.content_hash(await _row(d["id"]))
    res = await ve.edit(EMP, 7, d["id"], EXAMPLE, confirm_withdraw=True)   # 审批中要先确认（不带见 test_v1020_chatedit_confirm）
    row = await _row(d["id"])
    assert res["changed"] and res["rev"] == 1 and row["status"] == "draft" and row["guard"] is None
    assert cs.content_hash(row) != h0 and withdrawn == [(7, 100)], "审批中的单自动撤回（老板那边不再挂一张批不了的单）"
    e = row["video"]["edit"]
    assert e["rev"] == 1 and e["ops"] == ["trim", "set_caption", "set_aspect"] and e["by"] == "小陈"
    assert e["history"][0]["rev"] == 0 and e["history"][0]["spec"] == {}, "第 0 版 = 改之前原样的规格（撤回能回到原样）"
    assert ve.is_materialized(row["video"]["spec"]) and row["kind"] == "video"


async def test_改了等于没改_不写库不起新版本(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    before = copy.deepcopy(mem.rows[d["id"]])
    res = await ve.edit(EMP, 7, d["id"], [{"op": "set_aspect", "aspect": "9:16"}, {"op": "set_output", "quality": "auto"}])
    assert res["changed"] is False and res["rev"] == 0 and mem.rows[d["id"]] == before


async def test_老板在预览里的旧确认作废_重新提交也要重新确认(mem: cc.MemBackend, tickets: list, monkeypatch: pytest.MonkeyPatch,
                                            withdrawn: list) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await cj.queue_render(7, d["id"], {})
    await _claim_run(mem)
    res = await pa.submit(EMP, d["id"])
    assert res["ok"] and res["ticket_id"] == 100
    row = await _row(d["id"])
    old = {"draft_id": d["id"], "content_hash": row["content_hash"], "channels": row["channels"], "kind": "video",
           "previewed_hash": row["content_hash"]}
    assert (await pa._verified(old, ticket=100, eid=7))["id"] == d["id"], "改之前：老板在预览里确认过的单能执行"
    await ve.edit(EMP, 7, d["id"], [{"op": "set_caption", "shot": 1, "text": "换了一句"}], confirm_withdraw=True)
    with pytest.raises(pa.ContentChangedError):
        await pa._verified(old, ticket=100, eid=7)
    with pytest.raises(HTTPException) as ei:
        await content_api.decide_draft(d["id"], content_api.DecideBody(action="approve", content_hash=old["content_hash"]),
                                       user=BOSS)
    assert ei.value.status_code == 409
    # 剪辑后旧终版对不上规格：安全闸直接拦（要重出终版）
    rep = await pg.check_draft(await _row(d["id"]))
    assert any(b["rule"] == "video_stale" for b in rep["blocked"])
    sub = await pa.submit(EMP, d["id"])
    assert sub["ok"] is False and any(b["rule"] == "video_stale" for b in sub["blocked"]["blocked"])


async def test_撤回到原样_旧终版又对得上_指纹回到原来那份(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await cj.queue_render(7, d["id"], {})
    await _claim_run(mem)
    rendered = await _row(d["id"])
    h0, spec0 = cs.content_hash(rendered), copy.deepcopy(rendered["video"]["spec"])
    await ve.edit(EMP, 7, d["id"], EXAMPLE)
    assert pg.video_stale(await _row(d["id"]))
    r = await ve.undo(EMP, 7, d["id"])
    row = await _row(d["id"])
    assert r["rev"] == 2 and r["back_to"] == 0, "撤回也是新的一版（版本号只增不减）"
    assert row["video"]["spec"] == spec0 and cs.content_hash(row) == h0 and not pg.video_stale(row)
    assert row["video"]["edit"]["history"] == [] and row["status"] == "draft"
    with pytest.raises(ve.EditError, match="没有可以撤回的修改"):
        await ve.undo(EMP, 7, d["id"])


async def test_回到某一版_版本号不存在说人话(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], [{"op": "set_aspect", "aspect": "1:1"}])
    await ve.edit(EMP, 7, d["id"], [{"op": "set_aspect", "aspect": "16:9"}])
    await ve.edit(EMP, 7, d["id"], [{"op": "set_aspect", "aspect": "4:5"}])
    assert ve.rev_of(await _row(d["id"])) == 3
    with pytest.raises(ve.EditError, match="没有找到第 9 版"):
        await ve.undo(EMP, 7, d["id"], to_rev=9)
    r = await ve.undo(EMP, 7, d["id"], to_rev=1)
    row = await _row(d["id"])
    assert r["rev"] == 4 and row["video"]["spec"]["aspect"] == "1:1"
    assert [h["rev"] for h in row["video"]["edit"]["history"]] == [0], "回到第 1 版：第 1 版之后的历史一并收起"


async def test_改过的字幕照样过发布安全闸_绝对化_内部用语_受管制价(mem: cc.MemBackend, rx_names: None,
                                                     monkeypatch: pytest.MonkeyPatch, tickets: list) -> None:
    cc._fake_modules(monkeypatch)
    from poc_pharma.shared import external_kb_guard as ekg
    term = next(t for t in ekg._INTERNAL_TERMS if t not in pg._PUBLIC_OK_TERMS)
    d = await _vdraft(body="")
    res = await ve.edit(EMP, 7, d["id"], [{"op": "set_caption", "shot": 1, "text": "全网最低价"},
                                         {"op": "set_caption", "shot": 2, "text": f"内部{term}说明"},
                                         {"op": "set_caption", "shot": 3, "text": "管制品X 只要 ¥99"}])
    rules = {(h["shot"], h["rule"]) for h in res["hints"]}
    assert {(1, "absolute_claim"), (2, "internal_term"), (3, "rx_price")} <= rules, "改字幕当场就提醒会被拦"
    assert all("99" not in h["snippet"] for h in res["hints"] if h["rule"] == "rx_price"), "提醒里也不露受管制品的价"
    row = await _row(d["id"])
    texts = pg.texts_of(row)
    assert texts["shots[0]"] == "全网最低价" and "管制品X" in texts["shots[2]"], "安全闸看得到镜头字幕的每一行"
    await ve.render(EMP, 7, d["id"], "preview")
    await _claim_run(mem)
    await ve.render(EMP, 7, d["id"], "final", ve.rev_of(await _row(d["id"])))
    await _claim_run(mem)
    sub = await pa.submit(EMP, d["id"])
    got = {(b["field"], b["rule"]) for b in sub["blocked"]["blocked"]}
    assert sub["ok"] is False and {("shots[0]", "absolute_claim"), ("shots[1]", "internal_term"),
                                   ("shots[2]", "rx_price")} <= got
    assert not tickets, "被拦下的稿子不落审批单"


def test_安全闸看到的字_就是成片烧进去的字() -> None:
    spec = {"shots": [{"media_id": "a", "lines": ["一", "二"], "caption": None}, {"media_id": "b", "caption": "旧"},
                      {"media_id": "c", "lines": ["三"]}],
            "captions": [], "end_card": {"title": "企业", "subtitle": ""}}
    t = pg.texts_of({"video": {"spec": spec}})
    assert t == {"shots[0]": "一\n二", "shots[1]": "旧", "shots[2]": "三", "end_card.title": "企业"}
    legacy = {"video": {"spec": {"shots": [{"media_id": "a", "caption": "只有旧字"}]}}}
    assert pg.texts_of(legacy) == {"shots[0]": "只有旧字"}, "旧规格逐字不变（审查员指纹不变）"


# ═══ ④ 预览与终版 ══════════════════════════════════════════════════════════
async def test_预览_只写预览_不改状态不进指纹_低清一路(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], EXAMPLE)
    mem.rows[d["id"]]["status"] = "ready"
    row0 = await _row(d["id"])
    h0 = cs.content_hash(row0)
    r = await ve.render(EMP, 7, d["id"], "preview")
    assert r["queued"] and (await _row(d["id"]))["video"]["render"]["mode"] == "preview"
    assert (await _row(d["id"]))["status"] == "ready", "排预览不是内容改动：状态不动"
    await _claim_run(mem)
    row = await _row(d["id"])
    pv = row["video"]["preview"]
    assert pv["mp4"].startswith(f"7/{d['id']}/preview_") and pv["rev"] == 1 and pv["key"] == cj.render_key(row)
    assert row["status"] == "ready" and cs.content_hash(row) == h0 and row["guard"] == row0["guard"]
    assert not row["video"].get("mp4"), "预览不是终版：发布要用的那一版还没有"
    assert cj.video_for(row, "douyin").get("mp4") is None
    rs = seen[-1]
    assert rs["short_side"] == cj.PREVIEW_SHORT and rs["quality"] == "draft" and rs["encoder"] == "cpu"
    assert rs["encodes"] == [{"name": "e0", "short_side": cj.PREVIEW_SHORT, "codec": "h264", "bit_depth": 8,
                              "hdr": "sdr", "rate": None, "audio_kbps": 128}] and "also" not in rs
    assert rs["aspect"] == "4:5" and rs["shots"][1]["start"] == 3.0 and rs["shots"][1]["lines"] == ["限时到店体验"]
    names = cs.referenced_files(row)
    assert pv["mp4"].rsplit("/", 1)[-1] in names, "预览文件登记过（带鉴权读取端点才放行）"
    v = content_api.view(row, EMP)
    assert v["video"]["preview"]["fresh"] is True and v["video"]["edit_rev"] == 1
    assert v["video"]["preview"]["url"].endswith(pv["mp4"].rsplit("/", 1)[-1])


async def test_终版_必须先有当前这一版的预览_版本号对得上_与预览同一份规格(mem: cc.MemBackend,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    seen = cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], EXAMPLE)
    with pytest.raises(ve.EditError, match="请先出草稿预览"):
        await ve.render(EMP, 7, d["id"], "final", 1)
    with pytest.raises(ve.EditError, match="版本号"):
        await ve.render(EMP, 7, d["id"], "final")
    await ve.render(EMP, 7, d["id"], "preview")
    await _claim_run(mem)
    with pytest.raises(ve.EditConflictError, match="又改过了"):
        await ve.render(EMP, 7, d["id"], "final", 0)
    await ve.edit(EMP, 7, d["id"], [{"op": "set_caption", "shot": 1, "text": "预览之后又改"}])
    with pytest.raises(ve.EditError, match="请先出草稿预览"):
        await ve.render(EMP, 7, d["id"], "final", 2)
    await ve.render(EMP, 7, d["id"], "preview")
    await _claim_run(mem)
    spec_seen = copy.deepcopy((await _row(d["id"]))["video"]["spec"])
    await ve.render(EMP, 7, d["id"], "final", 2)
    await _claim_run(mem)
    row = await _row(d["id"])
    assert row["video"]["mp4"] and row["video"]["render"]["state"] == "done" and "mode" not in row["video"]["render"]
    assert row["video"]["spec"] == spec_seen, "终版就是看过预览的那一份（不重新规整、不补自动字幕）"
    assert not pg.video_stale(row) and cj.preview_fresh(row)
    prev, fin = seen[-2], seen[-1]
    keys = ("aspect", "fps", "shots", "captions", "music", "end_card", "lang")
    assert {k: prev[k] for k in keys} == {k: fin[k] for k in keys}, "画面内容与预览一致，只有输出规格不同"
    assert fin.get("quality") != "draft" and fin["short_side"] >= 1080


async def test_预览期间又改了_丢掉这一版按最新的重出(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], EXAMPLE, preview=True)
    claimed = await mem.claim_render(cj._claim_stamp())
    await ve.edit(EMP, 7, d["id"], [{"op": "set_caption", "shot": 1, "text": "排队时又改了"}])   # 预览在做 → 允许改
    await cj._run_render(claimed)
    row = await _row(d["id"])
    assert row["video"]["render"]["state"] == "queued" and row["video"]["render"]["mode"] == "preview"
    assert not row["video"].get("preview"), "旧内容的预览丢掉，不冒充新版"
    assert not list(cs.media_dir(7, d["id"]).glob("preview_*")), "丢掉的预览文件不留孤儿"
    await _claim_run(mem)
    row = await _row(d["id"])
    assert cj.preview_fresh(row) and row["video"]["preview"]["rev"] == 2


async def test_出终版期间不许改_出预览期间可以改(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], EXAMPLE, preview=True)
    await ve.edit(EMP, 7, d["id"], [{"op": "set_duration", "shot": 1, "seconds": 4}])
    await _claim_run(mem)
    await ve.render(EMP, 7, d["id"], "final", 2)
    with pytest.raises(ve.EditConflictError, match="正在出终版"):
        await ve.edit(EMP, 7, d["id"], [{"op": "set_duration", "shot": 1, "seconds": 5}])
    with pytest.raises(ve.EditConflictError, match="正在出片"):
        await ve.render(EMP, 7, d["id"], "preview")


async def test_预览不进素材包_不进内容指纹(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch, tickets: list,
                               marks: dict, notes: list) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], EXAMPLE, preview=True)
    await _claim_run(mem)
    await ve.render(EMP, 7, d["id"], "final", 1)
    await _claim_run(mem)
    row = await _row(d["id"])
    h = cs.content_hash(row)
    mem.rows[d["id"]]["video"]["preview"] = {**row["video"]["preview"], "mp4_sha256": "changed"}
    assert cs.content_hash(await _row(d["id"])) == h, "预览变不影响内容指纹"
    mem.rows[d["id"]].update(status="approved", content_hash=h)
    zp = await cj.build_share_pack(await _row(d["id"]))
    with zipfile.ZipFile(zp) as z:
        assert not [n for n in z.namelist() if "preview" in n], "手机素材包里只有终版"


async def test_删素材_剪辑记一版_用到它的历史版本去掉_预览作废(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], [{"op": "set_caption", "shot": 3, "text": "海报这镜"}], preview=True)
    await _claim_run(mem)
    assert (await _row(d["id"]))["video"]["preview"]
    await content_api.delete_media(d["id"], IMG_C, user=EMP)
    row = await _row(d["id"])
    e = row["video"]["edit"]
    assert e["rev"] == 2 and e["ops"] == ["remove_media"] and row["video"]["preview"] is None
    assert all(not ve._uses_media(h["spec"], IMG_C) for h in e["history"])
    assert [s["media_id"] for s in row["video"]["spec"]["shots"]] == [IMG_A, VID_B]
    assert not list(cs.media_dir(7, d["id"]).glob("preview_*"))


async def test_成片设置面板改规格_也记成新的一版(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], EXAMPLE)
    await cj.queue_render(7, d["id"], {"end_card": None})
    row = await _row(d["id"])
    assert row["video"]["edit"]["rev"] == 2 and row["video"]["edit"]["ops"] == ["render_settings"]
    assert row["video"]["spec"]["end_card"] is None and row["video"]["spec"]["shots"][1]["start"] == 3.0, \
        "从成片设置这边改，剪辑描述（入点 / 字幕…）原样保留"


# ═══ ⑥ 权限 / 企业 / 并发 ══════════════════════════════════════════════════
async def test_员工只能改自己的_别家企业看不见_经理可改(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    for who in (EMP2, OTHER):
        with pytest.raises(cs.DraftNotFoundError):
            await ve.edit(who, int(who["enterprise_id"]), d["id"], EXAMPLE)
        with pytest.raises(cs.DraftNotFoundError):
            await ve.current(who, int(who["enterprise_id"]), d["id"])
    with pytest.raises(cs.DraftNotFoundError):
        await ve.edit(OTHER, 7, d["id"], EXAMPLE)   # 企业号写对了也不行：OTHER 不是这家企业的人（不是经理/老板）
    assert (await ve.edit(MGR, 7, d["id"], EXAMPLE))["changed"]
    with pytest.raises(cs.DraftNotFoundError):
        await ve.undo(EMP2, 7, d["id"])


async def test_版本号对不上_拒绝不拿旧编号改错镜头(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    await ve.edit(EMP, 7, d["id"], [{"op": "set_aspect", "aspect": "1:1"}], base_rev=0)
    with pytest.raises(ve.EditConflictError, match="刚被别人改过"):
        await ve.edit(EMP, 7, d["id"], [{"op": "remove_shot", "shot": 2}], base_rev=0)
    with pytest.raises(ve.EditConflictError):
        await ve.undo(EMP, 7, d["id"], base_rev=0)


async def test_审批中的稿子_排预览直接拒_不写库不撤单(mem: cc.MemBackend, withdrawn: list,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    mem.rows[d["id"]].update(status="pending", approval_id=100, content_hash="locked")
    before = copy.deepcopy(mem.rows[d["id"]])
    with pytest.raises(cs.InvalidTransitionError, match="审批中的内容不能重新成片"):
        await ve.render(EMP, 7, d["id"], "preview")
    assert mem.rows[d["id"]] == before and withdrawn == [], "只是要个预览：审批中的稿子一个字都不动"


async def test_首次预览_先把起始剪辑描述写进库_预览与终版同一份(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await ve.render(EMP, 7, d["id"], "preview")
    row = await _row(d["id"])
    assert ve.is_materialized(row["video"]["spec"]) and row["video"]["edit"]["ops"] == ["start"] and ve.rev_of(row) == 1
    assert row["video"]["spec"]["fps"] == "auto", "帧率默认与旧流程规整后一致（跟原片同一制式）"
    await _claim_run(mem)
    await ve.render(EMP, 7, d["id"], "final", 1)
    await _claim_run(mem)
    keys = ("aspect", "fps", "shots", "captions", "music", "end_card")
    assert {k: seen[-2][k] for k in keys} == {k: seen[-1][k] for k in keys}


async def test_已经出过片的老成片_排预览不改它的规格(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    await cj.queue_render(7, d["id"], {})
    await _claim_run(mem)
    spec0 = copy.deepcopy((await _row(d["id"]))["video"]["spec"])
    await ve.render(EMP, 7, d["id"], "preview")
    await _claim_run(mem)
    row = await _row(d["id"])
    assert row["video"]["spec"] == spec0 and not pg.video_stale(row) and cj.preview_fresh(row), \
        "只是看个预览：已经做好的成片不失效"


async def test_已发布与发布中不许改(mem: cc.MemBackend) -> None:
    d = await _vdraft()
    mem.rows[d["id"]]["results"] = {"publishing": True}
    with pytest.raises(cs.InvalidTransitionError, match="正在发布中"):
        await ve.edit(EMP, 7, d["id"], EXAMPLE)
    mem.rows[d["id"]].update(results={}, status="published")
    with pytest.raises(cs.InvalidTransitionError, match="已发布的内容不能再修改"):
        await ve.edit(EMP, 7, d["id"], EXAMPLE)


# ═══ ⑦ 端点 ════════════════════════════════════════════════════════════════
async def test_端点_读改撤回出片_别人的404(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    g = await video_edit_api.get_edit(d["id"], user=EMP)
    assert g["edit"]["rev"] == 0 and g["draft"]["id"] == d["id"] and len(g["edit"]["shots"]) == 3
    assert g["edit"]["shots"][0]["thumb"].endswith(f"/files/{IMG_A}.png") and g["edit"]["options"]["ops"] == list(ve.OPS)
    body = video_edit_api.EditBody(ops=[video_edit_api.EditOpBody(**o) for o in EXAMPLE], base_rev=0, preview=True)
    r = await video_edit_api.post_edit(d["id"], body, user=EMP)
    assert r["changed"] and r["rev"] == 1 and r["preview_queued"] and r["edit"]["preview"]["state"] == "queued"
    assert r["draft"]["status"] == "draft"
    with pytest.raises(HTTPException) as ei:
        await video_edit_api.post_edit(d["id"], body, user=EMP)
    assert ei.value.status_code == 409
    for who in (EMP2, OTHER):
        with pytest.raises(HTTPException) as ei:
            await video_edit_api.get_edit(d["id"], user=who)
        assert ei.value.status_code == 404
    await _claim_run(mem)
    fin = await video_edit_api.post_render(d["id"], video_edit_api.EditRenderBody(mode="final", rev=1), user=EMP)
    assert fin["queued"] and fin["edit"]["final"]["state"] == "queued"
    with pytest.raises(HTTPException) as ei:
        await video_edit_api.post_render(d["id"], video_edit_api.EditRenderBody(mode="publish"), user=EMP)
    assert ei.value.status_code == 400
    await _claim_run(mem)
    u = await video_edit_api.post_undo(d["id"], video_edit_api.EditUndoBody(), user=EMP)
    assert u["rev"] == 2 and u["back_to"] == 0 and u["edit"]["materialized"] is False
    bad = video_edit_api.EditBody(ops=[video_edit_api.EditOpBody(op="trim", shot=1, head_sec=9)])
    with pytest.raises(HTTPException) as ei:
        await video_edit_api.post_edit(d["id"], bad, user=EMP)
    assert ei.value.status_code == 400 and "剪完只剩" in ei.value.detail


def test_端点挂进主程序_请求体进OpenAPI() -> None:
    main = (BACK / "main.py").read_text(encoding="utf-8")
    assert "from poc_pharma.video_edit_api import router as video_edit_router" in main
    assert "app.router.routes.extend(video_edit_router.routes)" in main
    spec = json.loads((ROOT / "frontend" / "openapi.json").read_text(encoding="utf-8"))
    for p in ("/api/content/drafts/{draft_id}/edit", "/api/content/drafts/{draft_id}/edit/undo",
              "/api/content/drafts/{draft_id}/edit/render"):
        assert p in spec["paths"], p
    for s in ("EditBody", "EditOpBody", "EditUndoBody", "EditRenderBody"):
        assert s in spec["components"]["schemas"], s
    gen = (SRC / "api-types.gen.ts").read_text(encoding="utf-8")
    assert "EditOpBody: {" in gen and "EditRenderBody: {" in gen


# ═══ ⑧ Aria 工具 ═══════════════════════════════════════════════════════════
NEW_TOOLS = ("get_video_edit", "edit_video", "render_video_edit", "undo_video_edit")


def _tools() -> dict[str, dict[str, Any]]:
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    return {t["name"]: t for t in SALES_TOOLS}


def test_新工具登记齐_白名单_权限_风险分档_动作守卫_能力名() -> None:
    from poc_pharma.agents.sales.tool_runner import TOOL_DISPATCH
    from poc_pharma.shared import action_claim_guard, rbac, tool_risk
    from poc_pharma.tests.unit.test_agent_tool_whitelist import _APPROVED
    names = _tools()
    for n in NEW_TOOLS:
        assert n in names and n in TOOL_DISPATCH and n in _APPROVED and n in rbac._SALES
        assert n in dashboard_api._TOOL_LABELS and n in tool_risk.TIERS
    assert tool_risk.TIERS["get_video_edit"] == "read"
    assert {tool_risk.TIERS[n] for n in NEW_TOOLS[1:]} == {"op"}, "只改草稿 / 排队出片：不对外、不碰钱"
    assert set(NEW_TOOLS[1:]) <= action_claim_guard.ACTION_TOOLS and "get_video_edit" not in action_claim_guard.ACTION_TOOLS
    assert not set(NEW_TOOLS) & rbac.ROLE_TOOLS["default"], "只读员工不能让 AI 剪片"


def test_工具描述四件套_枚举就是代码里的真值_无命令口子() -> None:
    t = _tools()
    danger = re.compile(r"(command|cmd|code|script|shell|exec|eval|payload|url|endpoint|path|file)", re.I)
    for n in NEW_TOOLS:
        d = t[n]["description"]
        assert '"' not in d and "不要用于" in d and ("仅当" in d), n
        props = t[n]["input_schema"]["properties"]
        assert not any(danger.search(p) for p in props), n
    for n in NEW_TOOLS[1:]:
        assert "本描述不构成执行许可" in t[n]["description"]
    ev = t["edit_video"]
    items = ev["input_schema"]["properties"]["ops"]["items"]["properties"]
    assert items["op"]["enum"] == list(ve.AI_OPS) and "set_format" not in items["op"]["enum"]
    assert items["transition"]["enum"] == list(ve.TRANSITIONS) == ["dissolve", "cut", "fade_black"]
    assert items["aspect"]["enum"] == [*vp.ASPECTS, "source"] and items["res"]["enum"] == list(vp.RES)
    assert items["quality"]["enum"] == ["auto", *vp.QUALITY]
    assert not any(danger.search(p) for p in items)
    desc = ev["description"]
    for v in (*ve.AI_OPS, *ve.TRANSITIONS, *vp.ASPECTS, "source", *vp.RES, *vp.QUALITY, "auto"):
        assert v in desc, f"描述里的枚举要是真值：{v}"
    assert "0.25 到 4" in desc and "1 到 20 秒" in desc and "30 个镜头" in desc and "180 秒" in desc
    assert (ve.SPEED_MIN, ve.SPEED_MAX, ve.MIN_DUR, ve.MAX_DUR, ve.MAX_SHOTS) == (0.25, 4.0, 1.0, 20.0, 30)
    assert float(cj.MAX_TOTAL_SECONDS) == 180.0
    assert ev["input_schema"]["properties"]["ops"]["maxItems"] == ve.MAX_OPS
    assert t["render_video_edit"]["input_schema"]["properties"]["mode"]["enum"] == ["preview", "final"]
    assert t["edit_video"]["input_schema"]["required"] == ["draft_id", "ops"]


def test_旧工具schema一字未动() -> None:
    """只许新增工具：内容中心两个旧工具的 schema 冻结（描述只在负面清单里补一句指向新工具）。"""
    t = _tools()
    assert t["create_short_video"]["input_schema"] == {
        "type": "object",
        "properties": {
            "draft_id": {"type": "integer", "description": "内容中心草稿编号（有草稿时给它）"},
            "topic": {"type": "string", "description": "没有草稿时的视频选题（做成新草稿的标题）"},
            "media_ids": {"type": "array", "items": {"type": "string"},
                          "description": "没有草稿时用的素材编号列表（内容中心已上传的素材）"},
            "aspect": {"type": "string", "enum": ["9:16", "16:9", "1:1"],
                       "description": "画面比例：9:16 竖版（默认，适合抖音/小红书/TikTok）、16:9 横版、1:1 方形"},
            "lang": {"type": "string", "enum": ["zh", "en", "ms"], "description": "字幕语言（可选，缺省沿用草稿）"},
        },
        "required": [],
    }
    sp = t["submit_for_publish"]["input_schema"]
    assert sp["required"] == ["draft_id"] and set(sp["properties"]) == {"draft_id", "channels"}
    assert "edit_video" in t["create_short_video"]["description"]


async def test_工具_例句一句话一版_自动出预览_再出终版(mem: cc.MemBackend, actor: dict, monkeypatch: pytest.MonkeyPatch,
                                         withdrawn: list) -> None:
    from poc_pharma.agents.sales.capabilities import chat_edit as ce
    cc._fake_modules(monkeypatch)
    d = await _vdraft()
    g = await ce.get_video_edit()
    assert g["ok"] and g["draft_id"] == d["id"] and g["rev"] == 0 and len(g["shots"]) == 3, "不给编号 = 自己最近那条"
    assert "url" not in json.dumps(g) and "/var/" not in json.dumps(g), "给模型的不含文件地址 / 存储路径"
    r = await ce.edit_video(d["id"], EXAMPLE, base_rev=0)
    assert r["ok"] and r["changed"] and r["rev"] == 1 and r["preview"] == "queued" and "出终版" in r["note"]
    assert r["done"] == ["剪掉头尾", "改字幕", "改画幅"] and r["shots"][1]["in"] == 3.0 and r["aspect"] == "4:5"
    no = await ce.render_video_edit(d["id"], "final", 1)
    assert no["ok"] is False and "预览" in no["error"]
    await _claim_run(mem)
    ok = await ce.render_video_edit(d["id"], "final", 1)
    assert ok["ok"] and "不会发布" in ok["note"]
    await _claim_run(mem)
    row = await _row(d["id"])
    assert row["video"]["mp4"] and row["status"] == "draft" and not tickets_of(row)
    u = await ce.undo_video_edit(d["id"])
    assert u["ok"] and u["back_to"] == 0 and u["rev"] == 2
    bad = await ce.edit_video(d["id"], [{"op": "set_format", "format": {"res": "2160p"}}])
    assert bad["ok"] is False and "不认识" in bad["error"], "整组成片设置只给界面：模型只能用 set_aspect / set_output"
    actor["u"] = {**EMP2}
    assert (await ce.edit_video(d["id"], EXAMPLE))["ok"] is False
    assert (await ce.get_video_edit(d["id"]))["error"] == "草稿不存在"


def tickets_of(row: dict[str, Any]) -> list[Any]:
    return [row.get("approval_id")] if row.get("approval_id") else []


async def test_工具_字幕会被拦的当场如实带回(mem: cc.MemBackend, actor: dict) -> None:
    from poc_pharma.agents.sales.capabilities import chat_edit as ce
    d = await _vdraft()
    r = await ce.edit_video(d["id"], [{"op": "set_caption", "shot": 1, "text": "全网最低价"}], preview=False)
    assert r["ok"] and r["caption_warnings"] and "第 1 个镜头的字幕：绝对化用语" in r["caption_warnings"][0]


def test_转场与限值_成片引擎和剪辑描述同一份() -> None:
    from poc_pharma.shared import short_video as sv
    assert tuple(sv.TRANSITIONS) == tuple(cj.SHOT_TRANSITIONS) == tuple(ve.TRANSITIONS)
    assert (sv.MIN_SHOT_SEC, sv.MAX_SHOT_SEC, sv.MAX_SHOTS) == (ve.MIN_DUR, ve.MAX_DUR, ve.MAX_SHOTS)
    assert ve.LINE_MAX <= sv.MAX_CAPTION_CHARS and ve.MAX_LINES <= sv.MAX_CAPTIONS


def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (SRC / name).read_text(encoding="utf-8")):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def test_后端发给界面的固定文字都有英文和马来语() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    labels = [*ve.MSG.values(), *ve.OP_LABELS.values(), *ve.TRANSITION_LABELS.values(), *ve.QUALITY_LABELS.values(),
              *video_edit_api.MSG.values(), "预览期间内容有改动，请重新出预览"]
    labels += [dashboard_api._TOOL_LABELS[k] for k in NEW_TOOLS]
    miss = sorted({x for x in labels if x not in en or x not in ms})
    assert not miss, "缺译：\n" + "\n".join(miss)


def test_前端_演示数据行业中性() -> None:
    s = (SRC / "VideoEdit.tsx").read_text(encoding="utf-8")
    seg = s[s.index("export function demoEdit("):s.index("// ── 演示结束")]
    bad = re.compile(r"药|处方|医院|诊所|疗效|Rx\b|Apple|Nike|Starbucks|星巴克|华为|小米|Lucia|Lucia|知识包|Claude|Anthropic", re.I)
    assert not bad.search(seg), bad.search(seg)
