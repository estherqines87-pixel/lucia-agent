"""G 路（内容与视频链路贯通）修复 的行为锁。

Y3 本机出片「先问员工」通知过价格红线文本侧（标题含受管制品名 + 价格 → 抹价·与 publish_approval._notify 同口径·普通商品价格不动）；
G7 确认通知的去重带「这一次等确认」标记（同一草稿第二次等确认、文字一样也不被 10 分钟去重吞掉）；
Y4 预览期间内容变了的重排与电脑领单后内容变了的重排同一套清法（派单键全清·不再带 where=desktop 进队列）；
Y5 发布要求里的帧率检查项只从 video_presets.PLATFORM_FPS 派生（13 平台全覆盖·两表不一致即红·前端副本逐字节）；
Y7 前端接后端 desktop / offline / no_agent 三种等待态（三语）；
Y8 / G1 文档档位与开关表与代码一致；G3 服务方后台拆账 jev 有人话名。
全部替身（内存草稿库 / 假电脑表 / 假钱包 / 假通知），零真网络、零真库、不碰价格红线文件（rx_scrub 只调用）。
"""
from __future__ import annotations

import copy
import inspect
import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import local_render as lr
from poc_pharma.shared import model_registry, secretary_outbox
from poc_pharma.shared import platform_rules as pr
from poc_pharma.shared import video_presets as vp
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_local_render as base

mem = cc.mem
env = base.env
EMP = cc.EMP
ROOT = Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"
rnd = base.rnd


async def _disconnected(env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch,
                        title: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """派给员工电脑 → 领单 → 合盖（租约过期）→ 等够 REASSIGN_S 还没回来 → 没别的电脑、服务器能出、要扣分 → 先问（通知一条）。"""
    base.fake_server_render(monkeypatch, None, duration=60.0)
    a = await base.new_agent(EMP, "小陈的笔记本")
    d = await base.img_draft(EMP, title=title)
    await cj.queue_render(7, d["id"], {"res": "1080p", "end_card": None})
    row = await base.claim_and_run(mem)
    assert rnd(row)["where"] == "desktop"
    await lr.accept(a["agent"], row["id"], rnd(row)["job"])
    env["clock"][0] += lr.LEASE_S + 1
    await lr.reap_once()
    env["clock"][0] += lr.REASSIGN_S + 1
    await lr.reap_once()
    row = await cs.get(7, row["id"])
    assert rnd(row)["wait_reason"] == "confirm"
    return a, row


def _fe_keys() -> dict[str, set[str]]:
    return {n: set(re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', (FE / n).read_text(encoding="utf-8"), re.M))
            for n in ("i18n_en.ts", "i18n_ms.ts")}


# ═══ Y3 通知过价格红线文本侧 ═══════════════════════════════════════════════════
async def test_Y3_确认通知过价格红线_标题含受管制品名加价格_价格被抹(env: dict[str, Any], mem: cc.MemBackend,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _names() -> set[str]:
        return {"某管制品"}
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    _a, row = await _disconnected(env, mem, monkeypatch, "某管制品 特价 ¥99")
    assert len(env["notes"]) == 1
    text, src, eid = env["notes"][0]
    assert src == "content_pub" and eid == 7
    assert "¥99" not in text and "99" not in text, "受管制品名 + 价格同现 → 价格抹掉（notify_secretary 契约 = 已过滤安全文本）"
    assert "【依规不显示】" in text and "某管制品" in text
    assert text.startswith("草稿「") and "大约扣" in text, "句型不变，只抹价格"


async def test_Y3_普通商品的价格不动_名单取不到也不误杀(env: dict[str, Any], mem: cc.MemBackend,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _names() -> set[str]:
        return {"某管制品"}
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    _a, row = await _disconnected(env, mem, monkeypatch, "保温杯 特价 ¥25")
    text = env["notes"][0][0]
    assert "¥25" in text and "【依规不显示】" not in text, "没命中受管制品名：普通价格原样"
    assert text == lr.MSG["confirm_notify"].replace("{x}", "保温杯 特价 ¥25").replace("{n}", str(rnd(row)["est_points"]))


def test_Y3_三处通知同口径_都先过rx_scrub() -> None:
    from poc_pharma.shared import approval_gate, publish_approval
    for fn in (lr._notify_confirm, publish_approval._notify):
        s = inspect.getsource(fn)
        if s.lstrip().startswith(("async def", "def")) and '"""' in s:     # 去掉 docstring 再看代码顺序
            s = s[s.index('"""', s.index('"""') + 3) + 3:]
        assert "scrub_text" in s and s.index("scrub_text") < s.index("notify_secretary("), fn.__name__
    # 审批回执改为按渠道发给经办人
    s = inspect.getsource(approval_gate.notify_requester)
    s = s[s.index('"""', s.index('"""') + 3) + 3:]
    i = s.index("await _scrub(text)")
    assert i < s.index("await _deliver(row, text") and i < s.index("await _to_bosses(text, row")
    assert "scrub_text" in inspect.getsource(approval_gate._scrub)
    # 渠道里补的「文件在哪拿」那句也过价格红线文本侧（里面有文件名）（多了「推给老板下载后转交」两句与「文件较大没能暂存」
    # 一句——每句出口照样过 _scrub）
    src_note = inspect.getsource(approval_gate._channel_files_note)
    assert src_note.count("await _scrub(") == 6
    assert "return f\"" not in src_note and "_notify_web(f\"" not in src_note and "_to_bosses(f\"" not in src_note


# ═══ G7 去重带「这一次等确认」标记 ════════════════════════════════════════
async def test_G7_同一草稿第二次等确认_文字一样_去重标记不同(env: dict[str, Any], mem: cc.MemBackend,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _disconnected(env, mem, monkeypatch, "新品短片")
    assert len(env["notes"]) == 1
    tag1 = env["note_tags"][0]
    assert tag1.startswith(f"render_confirm:7:{int(row['id'])}:1:"), tag1
    assert (await lr.confirm_server(7, row["id"], "wait"))["next"] == "wait"
    env["clock"][0] += 30
    env["agents"].rows[a["agent_id"]]["seen_at"] = 0.0          # 原来那台仍离线
    b = await base.new_agent(EMP, "台式机")                      # 另一台上线 → 自动接单（第 2 次派）
    await lr.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["where"] == "desktop" and r["agent"] == b["agent_id"] and r["attempt"] == 2
    out = await lr.decline(b["agent"], row["id"], r["job"], "busy")   # 它也不做 → 没别的电脑 → 再次先问
    assert out["next"] == "confirm"
    assert len(env["notes"]) == 2 and env["notes"][0][0] == env["notes"][1][0], "两次文字一模一样"
    assert env["note_tags"][1].startswith(f"render_confirm:7:{int(row['id'])}:2:") and env["note_tags"][1] != tag1, \
        "去重标记带派单次数：第二次不会被 10 分钟去重当成重复吞掉"


def test_G7_去重键_不带标记逐字节不变_带标记另一把键() -> None:
    import hashlib
    old = "secretary:dedup:" + hashlib.sha1(b"content_pub|x").hexdigest()[:16]
    assert secretary_outbox._dedup_key("content_pub", "x") == old == secretary_outbox._dedup_key("content_pub", "x", "")
    assert secretary_outbox._dedup_key("content_pub", "x", "a") != old
    assert secretary_outbox._dedup_key("content_pub", "x", "a") != secretary_outbox._dedup_key("content_pub", "x", "b")
    sig = inspect.signature(secretary_outbox.notify_secretary)
    assert sig.parameters["dedup"].kind is inspect.Parameter.KEYWORD_ONLY and sig.parameters["dedup"].default == ""


# ═══ Y4 重排清键统一 ═══════════════════════════════════════════════════════
async def test_Y4_预览期间内容变了_重排清掉全部派单键_不再带着desktop进队列(env: dict[str, Any], mem: cc.MemBackend,
                                                                  monkeypatch: pytest.MonkeyPatch,
                                                                  tmp_path: Path) -> None:
    a = await base.new_agent(EMP, "小陈的笔记本")
    d = await base.img_draft(EMP, title="t")
    await cj.queue_render(7, d["id"], {"res": "1080p", "end_card": None})
    row = await base.claim_and_run(mem)                      # hosted + 有在线电脑 → 派给电脑
    assert rnd(row)["where"] == "desktop" and rnd(row)["agent"] == a["agent_id"]
    await lr.accept(a["agent"], row["id"], rnd(row)["job"])
    await lr.job_beat(a["agent"], row["id"], rnd(row)["job"], 0.4)
    stale = copy.deepcopy(await cs.get(7, row["id"]))
    r0 = rnd(stale)
    assert r0["run"] and r0["accepted_at"] and r0["lease_until"] and r0["beat_at"] and r0["key"] and r0["pdig"]
    await cs._backend.update(7, row["id"], {"body": "预览期间正文又改了"})
    assert cj.render_key(await cs.get(7, row["id"])) != cj.render_key(stale)
    (tmp_path / "video.mp4").write_bytes(b"\x00" * 64)
    ok = await cj._install_preview(stale, {"mp4": "video.mp4", "duration": 3.0}, tmp_path, r0, {}, where="desktop")
    assert ok is False, "这一版丢掉、按最新内容重排（不算失败、不计费）"
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "queued" and "run" not in r and r["progress"] == 0 and r["error"] == ""
    for k in lr.DISPATCH_KEYS:
        assert r.get(k) is None, f"重排后 {k} 应清掉"
    assert r["attempt"] == 1 and r.get("skip") in (None, []), "派过的次数 / 拒过的电脑留着"
    assert await mem.claim_render(cj._claim_stamp()) is not None, "重排的任务能被重新认领（不带 where=desktop）"
    assert not any(f.name.startswith("preview_") for f in cs.media_dir(7, int(row["id"])).iterdir()), "丢掉的那版文件已删"


def test_Y4_两处重排同一个补丁_键表覆盖派单与等待写的全部键() -> None:
    assert "requeue_patch()" in inspect.getsource(lr._changed)
    assert "requeue_patch()" in inspect.getsource(cj._install_preview)
    src = inspect.getsource(lr)
    # _assign / _wait / accept / job_beat / _to_server 写进 render 的派单键都在清单里（新加一个键忘了进清单 → 这里红）
    written = {"where", "agent", "agent_label", "job", "accept_by", "accepted_at", "lease_until", "key", "spec", "pdig",
               "wait_reason", "wait_until", "beat_at", "holder_label", "target", "wait_started", "est_points",
               "confirm_why", "confirm_wait", "asked_at", "prev_agent", "prev_label"}
    assert written <= set(lr.DISPATCH_KEYS)
    for k in written:
        assert f'"{k}"' in src, k
    p = lr.requeue_patch()
    assert p["state"] == "queued" and p["progress"] == 0 and p["error"] == "" and p["queued_at"]
    assert all(p[k] is None for k in lr.DISPATCH_KEYS)
    assert "attempt" not in p and "skip" not in p and "mode" not in p


# ═══ Y5 帧率规则唯一来源 ═══════════════════════════════════════════════════
def test_Y5_帧率检查项只从PLATFORM_FPS派生_十三平台全覆盖_两表不一致即红() -> None:
    assert set(vp.PLATFORM_FPS) == set(pr.RULES), "帧率表与规则表平台集合要一致"
    for key, w in vp.PLATFORM_FPS.items():
        fps = [c for c in pr.RULES[key]["checks"] if c["type"] == "video_fps"]
        assert len(fps) == 1, f"{key}：每个平台恰好一条帧率检查"
        c = fps[0]
        inferred = tuple(w["inferred"])
        assert c["n"] == int(w["max"]), key
        want_lo = int(w["min"]) if "min" not in inferred and int(w["min"]) > 1 else None
        assert c.get("lo") == want_lo, (key, c.get("lo"), want_lo)
        assert c["hard"] is ("max" not in inferred), f"{key}：上限是推断的只建议不拦"
        if c["hard"]:
            assert str(c.get("src", "")).startswith("https://"), f"{key} 硬性项要带出处"
    src = (ROOT / "poc_pharma/shared/platform_rules.py").read_text(encoding="utf-8")
    assert src.count('_c("video_fps"') == 1, "帧率数值只许在 _fps() 里从 PLATFORM_FPS 取，不许再手抄"
    assert "from poc_pharma.shared.video_presets import PLATFORM_FPS" in src
    assert (FE / "platformRules.gen.ts").read_text(encoding="utf-8") == pr.gen_ts(), \
        "改了规则表要重新导出前端副本（python scripts/export_platform_rules.py）"


def test_Y5_原六个平台数值不变_新七个平台有兜底_推断上限只建议() -> None:
    def chk(key: str) -> dict[str, Any]:
        return next(c for c in pr.RULES[key]["checks"] if c["type"] == "video_fps")
    assert (chk("facebook")["lo"], chk("facebook")["n"], chk("facebook")["hard"]) == (24, 60, True)
    for k in ("instagram", "threads", "tiktok"):
        assert (chk(k)["lo"], chk(k)["n"], chk(k)["hard"]) == (23, 60, True), k
    assert chk("tiktok")["msg"] == "fps_range"
    assert ("lo" not in chk("bilibili"), chk("bilibili")["n"], chk("bilibili")["hard"]) == (True, 120, True)
    assert ("lo" not in chk("wechat_channels"), chk("wechat_channels")["n"], chk("wechat_channels")["hard"]) == (True, 60, True)
    assert ("lo" not in chk("youtube"), chk("youtube")["n"], chk("youtube")["hard"]) == (True, 60, False), "YouTube 什么帧率都收"
    assert (chk("wecom_moments")["n"], chk("wecom_moments")["hard"]) == (30, False)
    for k in ("douyin", "xiaohongshu", "wechat_mp", "moments", "kuaishou"):
        assert chk(k)["n"] == 60 and "lo" not in chk(k), k

    def vd(fps: str) -> dict[str, Any]:
        return {"kind": "video", "title": "t", "body": "b", "hashtags": ["x"], "channels": [], "media": [], "platform_opts": {},
                "video": {"mp4": "c/1/video_ab.mp4", "duration": 20.5, "spec": {}, "out": {"fps": fps, "w": 1080, "h": 1920}}}

    def probs(d: dict[str, Any], key: str) -> list[tuple[str, str]]:
        return [(p["level"], p["text"]) for p in pr.platform_view(d, key, auto=True)["problems"]]
    assert ("warn", "YouTube：建议视频帧率不超过 60 帧") in probs(vd("240/1"), "youtube"), "推断上限：只提醒不拦"
    assert ("block", "Facebook：视频帧率要在 24～60 帧之间") in probs(vd("12/1"), "facebook"), "官方范围：照旧拦"
    assert ("warn", "企业微信客户朋友圈：建议视频帧率不超过 30 帧") in probs(vd("60/1"), "wecom_moments")
    assert not any("帧" in t for _, t in probs(vd("30/1"), "kuaishou")), "范围内不提"
    assert pr.blocking_problems(vd("240/1"), "youtube") == [], "推断上限不拦提交"
    # 没有视频的草稿不列帧率那一行（老行为不变）
    assert not any("帧" in c["text"] for c in pr.platform_view({"kind": "post", "title": "t", "body": "b", "hashtags": [],
                                                                "channels": [], "media": [], "platform_opts": {}},
                                                               "youtube", auto=True)["checks"])


# ═══ Y7 前端三种等待态 ═══════════════════════════════════════════════════════
def test_Y7_前端接desktop_offline_no_agent三种等待态_三语齐全() -> None:
    ve = (FE / "VideoEdit.tsx").read_text(encoding="utf-8")
    cc_src = (FE / "ContentCenter.tsx").read_text(encoding="utf-8")
    assert "export function renderWaitLine(" in ve
    assert 'r.where === "desktop"' in ve and 'r.wait_reason === "offline"' in ve and 'r.wait_reason === "no_agent"' in ve
    for k, label in (("on_desktop", "agent_label"), ("wait_offline", "prev_label"), ("wait_no_agent", "holder_label")):
        line = next(ln for ln in ve.splitlines() if f'tf("{lr.MSG[k]}"' in ln)
        assert label in line, f"{k} 那句要代入 {label}"
    assert 'renderWaitLine(v.render)' in cc_src, "成片卡：running 时先看等待态，再显示进度"
    assert "import VideoEditPanel, { renderWaitLine } from" in cc_src
    pv_line = next(ln for ln in ve.splitlines() if "pvBusy ?" in ln and "草稿预览生成中" in ln)
    assert "renderWaitLine(" in pv_line, "草稿预览那一行也接等待态"
    for n in ("ContentCenter.tsx", "VideoEdit.tsx"):
        s = (FE / n).read_text(encoding="utf-8")
        for f in ("agent_label", "holder_label", "prev_label"):
            assert f in s, (n, f)
    keys = _fe_keys()
    for k in ("on_desktop", "wait_offline", "wait_no_agent", "wait_timeout"):
        for n, ks in keys.items():
            assert lr.MSG[k] in ks, (n, k)
    for n, ks in keys.items():
        assert "同事" in ks, n
    assert set(lr.WAIT_REASONS) == {"offline", "no_agent", "confirm"}, "后端多一种等待原因 → 前端也要接"
    # 后端视图不藏这三个名字（界面要用）
    assert not ({"agent_label", "holder_label", "prev_label", "wait_reason", "where"} & lr._PRIVATE_RENDER_KEYS)


def test_G3_服务方后台拆账_jev有人话名() -> None:
    assert model_registry.FAMILY_LABELS["jev"] and model_registry.get("jev") is None
    assert model_registry.family_of("jev") == "jev" and model_registry.family_of("typesafe-systemone") == "jev"


# ═══ Y6 托管模式自动发布暂不开放═══════════════════════════
client = cc.client


def test_Y6_托管模式_meta如实带hosted_manual_only_私有化不带(client: tuple[Any, dict[str, Any]],
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    c, _who = client
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    m = c.get("/api/content/meta").json()
    assert m["hosted_manual_only"] is False, "私有化：不说这句"
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    m = c.get("/api/content/meta").json()
    assert m["hosted_manual_only"] is True, "中央托管（多租户栈）：如实说自动发布暂不开放"
    assert all(v == "manual" for v in m["modes"].values()), "托管模式自动发布通道恒空（publish_connect.auto_channels）"
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")       # 钉了企业号的私有实例：即便 FF_MULTI_TENANT=1 也是私有化
    assert c.get("/api/content/meta").json()["hosted_manual_only"] is False


def test_Y6_前端发布面板托管模式一句_三语_只加状态行() -> None:
    s = (FE / "ContentCenter.tsx").read_text(encoding="utf-8")
    zh = "托管模式暂只支持下载素材包手动发布，自动发布下一版开放"
    assert "hosted_manual_only?: boolean" in s
    assert s.count("meta?.hosted_manual_only") == 3, "目标平台下一句 + 发布面板一句 + 平台备注不出「去连接」"
    assert s.count(f't("{zh}")') == 2
    assert 'meta?.hosted_manual_only ? t("下载素材包后手动发布")' in s, "托管模式不出「未连接 · 去连接」（连接向导不开放）"
    assert "qk-cc-hosted-manual" in s and "border" not in s.split("qk-cc-hosted-manual")[1].split("</div>")[0], "只加一行文字，不另起卡片"
    for n, ks in _fe_keys().items():
        assert zh in ks, n
    src = (ROOT / "poc_pharma/content_api.py").read_text(encoding="utf-8")
    assert '"hosted_manual_only": _hosted_manual_only()' in src and "hosting.is_hosted()" in src
