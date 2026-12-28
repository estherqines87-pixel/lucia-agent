"""内容中心「每个勾上的平台一块发布要求与设置」行为锁。

① 规则表唯一来源（shared/platform_rules）：与 content_store.CHANNELS 一一对应；硬性项都带官方出处；
   适配器（publish_meta / publish_tiktok）、诊断话术、前端生成副本都从这一份取数——不许再出现第二套口径；
② 每个平台的问题正反例（block = 会自动发布 + 官方硬性要求；其余 warn·手动平台一律建议口吻）；
③ 提交审批：自动发布平台的硬性问题拦提交（人话原文带平台名）；手动平台只提示不拦；
④ 平台官方支持的每帖设置：Threads 谁可以回复 / Instagram Reels 同时出现在主页动态——存 platform_opts、
   只进本平台的幂等指纹、适配器真的带给平台接口（假 HTTP 锁请求形状）；没改过设置的草稿指纹与以前逐字节相同；
⑤ 前端：每个勾选的平台都有一块（注册表 + 通用块）、判定纯函数与后端 node 逐条对拍、三语齐全、不悬停弹东西。
全部替身（内存草稿库 / 假平台 / 假审批单），零真网络、零真库、绝不调真平台。
"""
from __future__ import annotations

import collections
import copy
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import content_api
from poc_pharma.channels import diagnose, publish_connect, publish_meta, publish_tiktok
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import platform_rules as pr
from poc_pharma.shared import publish_approval as pa
from poc_pharma.tests.unit import test_content_center_1018 as cc_t
from poc_pharma.tests.unit import test_publish_meta_1018 as meta_t

# 复用既有夹具（内存草稿库 / 假审批单 / 真中央 broker + 假平台）
mem = cc_t.mem
tickets = cc_t.tickets
client = cc_t.client
EMP, BOSS = cc_t.EMP, cc_t.BOSS

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
FE = ROOT / "frontend" / "src"


def _read(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


def _seg(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def _d(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"kind": "post", "title": "秋季新品", "body": "新款保温杯到店，欢迎来看看。", "hashtags": ["新品"],
                            "channels": [], "media": [], "video": {}, "platform_opts": {}}
    base.update(kw)
    return base


def _img(i: int = 0, w: int = 1080, h: int = 1080) -> dict[str, Any]:
    return {"id": f"m{i}", "kind": "image", "name": f"m_{i:012x}.jpg", "w": w, "h": h, "size": 300_000}


def _vid(i: int = 100, dur: float = 12.0, ext: str = "mp4", size: int = 5_000_000) -> dict[str, Any]:
    return {"id": f"v{i}", "kind": "video", "name": f"m_{i:012x}.{ext}", "w": 1080, "h": 1920, "dur": dur, "size": size}


def _probs(d: dict[str, Any], key: str, auto: bool = True) -> list[tuple[str, str]]:
    return [(p["level"], p["text"]) for p in pr.platform_view(d, key, auto=auto)["problems"]]


# ═══ ① 一份规则表 ═══════════════════════════════════════════════════════
def test_规则表与平台枚举一一对应_名字一致_能不能自动发布与适配器一致() -> None:
    assert list(pr.RULES) == list(cs.CHANNELS), "新增平台：规则表与 content_store.CHANNELS 要一起加"
    for k, r in pr.RULES.items():
        assert r["name"] == cs.CHANNEL_LABELS[k], k
        for c in r["checks"]:
            assert c["type"] in pr._EVAL, (k, c)
            assert (c["type"] if c["type"] not in ("text_max", "need_text") else f"{c['type']}:{c.get('part', 'caption')}") in pr._TEXT
            assert str(c.get("src", "")).startswith("https://"), f"{k}.{c['type']} 没写出处"
    auto = {k for k, r in pr.RULES.items() if r["auto_capable"]}
    # YouTube；国内平台：B站 / 快手 / 公众号（客户自己的凭证）/ 企业微信客户朋友圈（半自动）也走官方接口
    assert auto == set(pa.ensure_adapters()) == {"facebook", "instagram", "threads", "tiktok", "youtube",
                                                 "bilibili", "kuaishou", "wechat_mp", "wecom_moments"}
    assert not auto & cs.MANUAL_CHANNELS


def test_硬性数值与官方原文核对过的一致() -> None:
    lim = pr.limit
    assert (lim("instagram", "text_max"), lim("instagram", "tags_max"), lim("instagram", "mentions_max")) == (2200, 30, 20)
    assert lim("instagram", "media_max") == 20, "IG 官方：轮播最多 20 项（原来写死 10）"
    assert (lim("instagram", "video_max_mb"), lim("instagram", "video_min_s"), lim("instagram", "video_max_s")) == (300, 3, 900)
    assert (lim("threads", "text_max"), lim("threads", "links_max"), lim("threads", "media_max")) == (500, 5, 20)
    assert (lim("threads", "video_max_mb"), lim("threads", "video_max_s")) == (1024, 300)
    assert lim("facebook", "video_max") == 1
    assert (lim("tiktok", "text_max", part="caption"), lim("tiktok", "text_max", part="title"),
            lim("tiktok", "text_max", part="body_tags"), lim("tiktok", "photo_max")) == (2200, 90, 4000, 35)
    assert (lim("xiaohongshu", "text_max", part="title"), lim("xiaohongshu", "photo_max"), lim("moments", "photo_max")) == (20, 18, 9)
    # 官方原文没查到 / 只有接口口径 / 「左右」：只当建议
    soft = {(k, c["type"], c.get("part", "")) for k, r in pr.RULES.items() for c in r["checks"] if not c["hard"]}
    # （审计 G-Y5）：帧率检查项从 video_presets.PLATFORM_FPS 派生——上限是【推断】的六个平台只建议不拦
    fps_soft = {(k, "video_fps", "") for k in ("youtube", "xiaohongshu", "wechat_mp", "moments", "kuaishou", "wecom_moments")}
    assert soft == {("douyin", "need_media", ""), ("douyin", "text_max", "caption"), ("moments", "text_max", "caption"),
                    ("moments", "video_max_s", "")} | fps_soft


def test_适配器与诊断话术都从规则表取数_没有第二套口径() -> None:
    src = (BACK / "channels/publish_meta.py").read_text(encoding="utf-8")
    for gone in ("IG_CAPTION_MAX", "IG_TAGS_MAX", "IG_CAROUSEL_MAX", "THREADS_TEXT_MAX", "THREADS_CAROUSEL_MAX",
                 "IG_VIDEO_MAX_BYTES", "THREADS_VIDEO_MAX", "IG_REELS_M", '"text_only")', '"mixed_media")',
                 '"too_many_media")', '"text_too_long")'):
        assert gone not in src, gone
    for fn in ("_fb", "_ig", "_threads"):
        body = _seg(src, f"async def {fn}(run: _Run, sess: MediaSession)", "\n\n\n")
        assert f'_rule_gate("{fn.strip("_").replace("fb", "facebook").replace("ig", "instagram")}", run.draft, items)' in body, fn
    assert publish_meta.caption(_d()) == pr.caption(_d()) == "秋季新品\n\n新款保温杯到店，欢迎来看看。\n\n#新品"
    assert publish_meta.threads_len is pr.threads_len
    tsrc = (BACK / "channels/publish_tiktok.py").read_text(encoding="utf-8")
    assert "platform_rules.evaluate(PLATFORM, platform_rules.facts(draft, PLATFORM))" in tsrc
    assert (publish_tiktok.VIDEO_CAPTION_MAX, publish_tiktok.PHOTO_TITLE_MAX, publish_tiktok.PHOTO_CAPTION_MAX,
            publish_tiktok.PHOTO_MAX, publish_tiktok.PHOTO_MIN_SIDE, publish_tiktok.VIDEO_MIN_S) == (2200, 90, 4000, 35, 360, 3.0)
    assert publish_tiktok.PHOTO_LIMIT == pr.limit("tiktok", "photo_max"), "中转上限不能比官方张数小"
    # TikTok 原问题文字里的数字 = 规则表数字
    m = publish_tiktok.MSG
    for key, n in (("too_many_photos", pr.limit("tiktok", "photo_max")), ("photo_too_small", pr.limit("tiktok", "image_min_side")),
                   ("video_caption_long", pr.limit("tiktok", "text_max", part="caption")),
                   ("photo_title_long", pr.limit("tiktok", "text_max", part="title")),
                   ("photo_caption_long", pr.limit("tiktok", "text_max", part="body_tags")),
                   ("too_short", pr.limit("tiktok", "video_min_s"))):
        assert re.findall(r"\d+", m[key]) == [str(n)], key
    # 诊断「下一步」里的上限数字
    tl, tm = diagnose.KINDS["text_too_long"][1], diagnose.KINDS["too_many_media"][1]
    assert f"Instagram 正文最多 {pr.limit('instagram', 'text_max')} 字" in tl and f"Threads 最多 {pr.limit('threads', 'text_max')} 字" in tl
    assert f"Instagram 轮播最多 {pr.limit('instagram', 'media_max')} 个" in tm and f"2~{pr.limit('threads', 'media_max')} 个" in tm
    # 前端副本 = 生成物逐字节
    assert _read("platformRules.gen.ts") == pr.gen_ts(), "改了规则表：python scripts/export_platform_rules.py"


# ═══ ② 每个平台的问题正反例 ═══════════════════════════════════════════════
def test_Instagram_只有文字拦_带图通过_上限各一条() -> None:
    assert _probs(_d(), "instagram") == [("block", "Instagram：至少要有 1 张图片或 1 个视频")]
    assert _probs(_d(), "instagram", auto=False) == [("warn", "Instagram：建议至少放 1 张图片或 1 个视频")], "没连接=手动=只提示"
    assert _probs(_d(media=[_img()]), "instagram") == []
    assert _probs(_d(media=[_img(i) for i in range(20)]), "instagram") == []
    assert _probs(_d(media=[_img(i) for i in range(21)]), "instagram") == [("block", "Instagram：图片和视频合计最多 20 个")]
    assert _probs(_d(media=[_img()], body="字" * 2200), "instagram")[0][1] == "Instagram：正文（含标题和话题）最多 2200 字"
    assert _probs(_d(media=[_img()], body=" ".join(f"#t{i}" for i in range(30))), "instagram")[0][1] == "Instagram：话题最多 30 个"
    assert _probs(_d(media=[_img()], body=" ".join(f"@u{i}" for i in range(21))), "instagram") == [
        ("block", "Instagram：@ 提及最多 20 个")]
    assert _probs(_d(media=[_img()], body="联系 a@b.com 或 x@y.cn"), "instagram") == [], "邮箱里的 @ 不算提及"
    assert _probs(_d(media=[_vid(ext="webm")]), "instagram")[0][1] == "Instagram：视频格式只能是 MP4 / MOV"
    assert _probs(_d(media=[_vid(dur=2)]), "instagram") == [("block", "Instagram：视频至少 3 秒")]
    assert _probs(_d(media=[_vid(dur=901)]), "instagram") == [("block", "Instagram：视频最长 15 分钟")]
    assert _probs(_d(media=[_vid(dur=901), _img()]), "instagram") == [], "Reels 时长只管单个视频（轮播官方没写）"
    assert _probs(_d(media=[_vid(size=301 * 1024 * 1024)]), "instagram") == [("block", "Instagram：视频文件最大 300 MB")]


def test_Threads_500字表情按字节_5个链接_20项_视频5分钟() -> None:
    assert _probs(_d(title="", body="字" * 492, hashtags=["新品"]), "threads") == []          # 492 + 2 空行 + "#新品"=3 → 497
    assert _probs(_d(title="", body="字" * 499, hashtags=[]), "threads") == []
    assert _probs(_d(title="", body="字" * 497 + "👍", hashtags=[]), "threads") == [("block", "Threads：正文（含标题和话题）最多 500 字")]
    links = " ".join(f"https://a.example/{i}" for i in range(5))
    assert _probs(_d(body=links + " https://a.example/0"), "threads") == [], "重复的链接只算一个"
    assert _probs(_d(body=links + " https://a.example/9"), "threads") == [("block", "Threads：正文里的链接最多 5 个")]
    assert _probs(_d(), "threads") == [], "Threads 可以只发文字"
    assert _probs(_d(media=[_img(i) for i in range(21)]), "threads") == [("block", "Threads：图片和视频合计最多 20 个")]
    assert _probs(_d(media=[_vid(dur=301)]), "threads") == [("block", "Threads：视频最长 5 分钟")]
    assert _probs(_d(media=[_vid(size=2 * 1024 ** 3)]), "threads") == [("block", "Threads：视频文件最大 1 GB")]


def test_Facebook_不混发_一帖一个视频_可以只发文字() -> None:
    assert _probs(_d(), "facebook") == []
    assert _probs(_d(media=[_img(), _vid()]), "facebook") == [("block", "Facebook：图片和视频不能放在同一帖")]
    assert _probs(_d(media=[_vid(1), _vid(2)]), "facebook") == [("block", "Facebook：一帖最多 1 个视频")]


def test_TikTok_问题沿用第三期原文_级别看自动还是手动() -> None:
    d = _d(channels=["tiktok"])
    v = content_api.platform_blocks(d, frozenset({"tiktok"}))[0]
    assert v["key"] == "tiktok" and v["mode"] == "auto" and v["options"] is None
    assert [p["text"] for p in v["problems"]] == publish_tiktok.option_problems(d)
    assert v["problems"][0] == {"level": "block", "text": publish_tiktok.MSG["text_only"]}
    assert all(p["level"] == "warn" for p in content_api.platform_blocks(d, frozenset())[0]["problems"])
    # 结构性检查改由规则表判定后，问题清单与原实现逐条一致（几种典型稿）
    for dd, want in ((_d(media=[_img(), _vid()]), ["mixed"]), (_d(media=[_vid(1), _vid(2)]), ["multi_video"]),
                     (_d(media=[_img(i) for i in range(36)]), ["too_many_photos"]),
                     (_d(media=[_img(w=300, h=900)]), ["photo_too_small"]),
                     (_d(title="标" * 91, media=[_img()]), ["photo_title_long"]),
                     (_d(kind="video", video={"mp4": "v.mp4", "duration": 2, "spec": {"end_card": {"title": "X"}}}),
                      ["watermark", "too_short"])):
        got = [k for k, t in publish_tiktok.MSG.items() if t in publish_tiktok.option_problems(dd)]
        assert [w for w in want if w in got] == want, (want, got)


def test_国内四家_永远手动_建议口吻_不拦() -> None:
    # 公众号升级为「配了凭证=自动发」（见 test_v1020_cn_platforms）；视频号加进「永远手动」
    for k in ("douyin", "xiaohongshu", "moments", "wechat_channels"):
        v = pr.platform_view(_d(), k, auto=True)
        assert v["mode"] == "manual" and not v["auto_capable"], k
        assert all(p["level"] == "warn" and "建议" in p["text"] for p in v["problems"]), (k, v["problems"])
        assert pr.blocking_problems(_d(title="标" * 99, media=[_img(i) for i in range(40)]), k) == []
    assert _probs(_d(), "douyin") == [("warn", "抖音：建议至少放 1 张图片或 1 个视频")]
    assert _probs(_d(media=[_img(i) for i in range(36)]), "douyin") == [("warn", "抖音：建议图片不超过 35 张")]
    assert _probs(_d(title="标" * 21, media=[_img()]), "xiaohongshu") == [("warn", "小红书：建议标题不超过 20 字")]
    assert _probs(_d(title="a" * 40, media=[_img()]), "xiaohongshu") == [], "2 个英文字母算 1 个字"
    assert _probs(_d(title="a" * 41, media=[_img()]), "xiaohongshu")[0][1] == "小红书：建议标题不超过 20 字"
    assert _probs(_d(hashtags=[f"t{i}" for i in range(11)], media=[_img()]), "xiaohongshu") == [
        ("warn", "小红书：建议话题不超过 10 个")]
    assert _probs(_d(media=[_img(), _vid()]), "xiaohongshu")[0][1] == "小红书：建议图片和视频不要放在同一帖"
    assert _probs(_d(), "xiaohongshu") == [], "小红书可以只发文字（App 里文字配图）"
    assert _probs(_d(title="标" * 33), "wechat_mp", auto=False) == [("warn", "微信公众号：建议标题不超过 32 字")], "没配凭证=手动"
    assert ("block", "微信公众号：标题最多 32 字") in _probs(_d(title="标" * 33), "wechat_mp"), "配了凭证=自动发=拦"
    assert _probs(_d(media=[_img(i) for i in range(10)]), "moments") == [("warn", "朋友圈：建议图片不超过 9 张")]
    assert _probs(_d(media=[_vid(dur=301)]), "moments") == [("warn", "朋友圈：建议视频不超过 5 分钟")]


def test_要求清单_逐条打勾_只列适用的项_带现在多少() -> None:
    v = pr.platform_view(_d(media=[_img()]), "instagram", auto=True)
    rows = {c["text"]: (c["ok"], c["cur"]) for c in v["checks"]}
    assert rows["至少要有 1 张图片或 1 个视频"] == (True, None)
    assert rows["图片和视频合计最多 20 个"] == (True, 1)
    assert rows["话题最多 30 个"] == (True, 1)
    assert not any("视频" in t and "图片" not in t for t in rows), "没有视频：视频那几条不列"
    assert v["tips"] and v["options"] == {"share_to_feed": True}
    m = pr.platform_view(_d(), "moments", auto=True)
    assert [c["text"] for c in m["checks"]] == ["建议图片不超过 9 张", "建议正文（含标题和话题）不超过 1500 字"], "手动平台的清单也用建议口吻"


# ═══ ③ 提交审批：自动发布平台拦 / 手动平台不拦 ═══════════════════════════════
def _auto(monkeypatch: pytest.MonkeyPatch, chans: set[str]) -> None:
    async def _a(eid: Any) -> frozenset[str]:
        return frozenset(chans)
    monkeypatch.setattr(publish_connect, "auto_channels", _a)


async def test_提交_自动发布平台的硬性问题拦下_人话带平台名_不落单(mem: Any, tickets: list, monkeypatch: pytest.MonkeyPatch) -> None:
    _auto(monkeypatch, {"instagram", "threads"})
    d = await cc_t._new(channels=["douyin", "instagram"])
    with pytest.raises(cs.ContentError) as e:
        await pa.submit(EMP, d["id"])
    assert str(e.value) == "Instagram：至少要有 1 张图片或 1 个视频"
    assert not tickets and mem.rows[d["id"]]["status"] == "draft"
    t = await cc_t._new(channels=["threads"], body="字" * 520)
    with pytest.raises(cs.ContentError, match="^Threads：正文（含标题和话题）最多 500 字$"):
        await pa.submit(EMP, t["id"])
    assert not tickets


async def test_提交_没连接自动发布或国内平台_只提示不拦(mem: Any, tickets: list, monkeypatch: pytest.MonkeyPatch) -> None:
    _auto(monkeypatch, set())
    d = await cc_t._new(channels=["instagram", "douyin", "xiaohongshu"], title="标" * 30)
    res = await pa.submit(EMP, d["id"])
    assert res["pending_approval"] is True and len(tickets) == 1
    _auto(monkeypatch, {"facebook"})
    d2 = await cc_t._new(channels=["moments", "facebook"], title="标" * 30)      # Facebook 只发文字合规
    assert (await pa.submit(EMP, d2["id"]))["pending_approval"] is True


async def test_提交_连接状态读不到_按手动处理不误拦(mem: Any, tickets: list, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom(eid: Any) -> frozenset[str]:
        raise RuntimeError("redis down")
    monkeypatch.setattr(publish_connect, "auto_channels", _boom)
    d = await cc_t._new(channels=["instagram"])
    assert (await pa.submit(EMP, d["id"]))["pending_approval"] is True


def test_草稿视图_每个勾选的平台一块_按勾选顺序_模式与提交同口径(client: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    c, _who = client
    _auto(monkeypatch, {"instagram"})
    r = c.post("/api/content/drafts", json={"title": "秋季新品", "body": "到店了", "channels": ["xiaohongshu", "instagram", "threads"]})
    assert r.status_code == 200, r.text
    v = r.json()
    assert [b["key"] for b in v["platforms"]] == ["xiaohongshu", "instagram", "threads"]
    by = {b["key"]: b for b in v["platforms"]}
    assert by["instagram"]["mode"] == "auto" and by["instagram"]["problems"] == [
        {"level": "block", "text": "Instagram：至少要有 1 张图片或 1 个视频"}]
    assert by["threads"]["mode"] == "manual" and by["threads"]["options"] == {"reply_control": "everyone"}
    assert by["xiaohongshu"]["mode"] == "manual" and by["xiaohongshu"]["options"] is None
    for b in v["platforms"]:
        assert set(b) >= {"key", "name", "mode", "problems", "tips", "options", "checks"}
    meta = c.get("/api/content/meta").json()
    assert meta["modes"]["instagram"] == "auto" and meta["modes"]["douyin"] == "manual"
    assert meta["rules"] == json.loads(json.dumps(pr.public_rules()))
    r2 = c.post(f"/api/content/drafts/{v['id']}/submit", json={})
    assert r2.status_code == 400 and r2.json()["detail"] == "Instagram：至少要有 1 张图片或 1 个视频"


# ═══ ④ 每帖设置：存哪 / 指纹 / 请求形状 ═══════════════════════════════════════
def test_设置规整_只存非默认_不认识的拒_别家平台原样() -> None:
    assert cs.norm_platform_opts({"threads": {"reply_control": "everyone"}}) == {}, "全是默认 = 不写"
    assert cs.norm_platform_opts({"threads": {"reply_control": "followers_only", "x": 1}}) == {
        "threads": {"reply_control": "followers_only"}}
    assert cs.norm_platform_opts({"instagram": {"share_to_feed": False}}) == {"instagram": {"share_to_feed": False}}
    assert cs.norm_platform_opts({"instagram": {"share_to_feed": True}}) == {}
    assert cs.norm_platform_opts({"facebook": {"a": 1}, "nope": {"b": 2}}) == {}, "没有设置项的平台/不认识的平台丢掉"
    with pytest.raises(cs.ContentError, match="不认识的发布设置"):
        cs.norm_platform_opts({"threads": {"reply_control": "parent_post_author_only"}})   # 只用于回复：顶层帖子不提供
    tt = cs.norm_platform_opts({"tiktok": {"privacy_level": "SELF_ONLY"}, "threads": {"reply_control": "mentioned_only"}})
    assert tt["tiktok"]["privacy_level"] == "SELF_ONLY" and tt["threads"] == {"reply_control": "mentioned_only"}


def test_设置进内容指纹_只进本平台的幂等指纹_默认值不改变指纹() -> None:
    base = _d(id=3, eid=7, channels=["facebook", "threads", "instagram"])
    h0, fb0, th0, ig0 = (cs.content_hash(base), publish_meta.platform_fingerprint(base, "facebook"),
                         publish_meta.platform_fingerprint(base, "threads"), publish_meta.platform_fingerprint(base, "instagram"))
    same = {**base, "platform_opts": cs.norm_platform_opts({"threads": {"reply_control": "everyone"}})}
    assert cs.content_hash(same) == h0, "没改过设置的草稿：指纹与以前逐字节相同"
    th = {**base, "platform_opts": cs.norm_platform_opts({"threads": {"reply_control": "followers_only"}})}
    assert cs.content_hash(th) != h0, "改了设置 = 老板要重新确认"
    assert publish_meta.platform_fingerprint(th, "threads") != th0
    assert publish_meta.platform_fingerprint(th, "facebook") == fb0 and publish_meta.platform_fingerprint(th, "instagram") == ig0
    assert publish_tiktok.run_key({**th, "channels": ["tiktok"]}) == publish_tiktok.run_key({**base, "channels": ["tiktok"]})


def test_改设置_给了的平台整份替换_没给的平台与TikTok原样(client: tuple) -> None:
    c, _who = client
    v = c.post("/api/content/drafts", json={"title": "t", "body": "b", "channels": ["threads", "tiktok"],
                                            "tiktok": {"privacy_level": "SELF_ONLY"},
                                            "platform_opts": {"threads": {"reply_control": "accounts_you_follow"}}}).json()
    assert v["platform_opts"] == {"threads": {"reply_control": "accounts_you_follow"}}
    assert v["tiktok"]["options"]["privacy_level"] == "SELF_ONLY"
    v2 = c.put(f"/api/content/drafts/{v['id']}", json={"tiktok": {"privacy_level": "FOLLOWER_OF_CREATOR"}}).json()
    assert v2["platform_opts"] == {"threads": {"reply_control": "accounts_you_follow"}}, "只改 TikTok：Threads 设置原样"
    v3 = c.put(f"/api/content/drafts/{v['id']}", json={"platform_opts": {"threads": {"reply_control": "everyone"}}}).json()
    assert v3["platform_opts"] == {} and v3["tiktok"]["options"]["privacy_level"] == "FOLLOWER_OF_CREATOR"
    bad = c.put(f"/api/content/drafts/{v['id']}", json={"platform_opts": {"threads": {"reply_control": "nobody"}}})
    assert bad.status_code == 400 and bad.json()["detail"] == "不认识的发布设置"


async def _approved(w: Any, opts: dict[str, Any] | None, **kw: Any) -> dict[str, Any]:
    d = await meta_t._draft(w, approve=False, **kw)
    row = w.mem.rows[d["id"]]
    row["platform_opts"] = cs.norm_platform_opts(opts or {})
    row.update(status="approved", results={"publishing": True})
    row["content_hash"] = cs.content_hash(row)
    return copy.deepcopy(row)


def _threads_ok(p: Any) -> None:
    ids = iter(["18000000000000001", "18000000000000002", "18000000000000003"])

    async def _new(call: dict[str, Any]) -> dict[str, Any]:
        return {"id": next(ids)}
    p.on("GET", "/7001/threads_publishing_limit", 200, {"data": [{"quota_usage": 1, "config": {"quota_total": 250}}]})
    p.on("POST", "/7001/threads$", 200, fn=_new)
    for i in range(1, 4):
        p.on("GET", f"/1800000000000000{i}?", 200, {"status": "FINISHED"})
    p.on("POST", "/7001/threads_publish", 200, {"id": "18100000000000001"})


# ═══ ⑤ 前端 ════════════════════════════════════════════════════════════════
def test_前端_每个勾选的平台一块_注册表加通用块_规则表来自后端() -> None:
    cc = _read("ContentCenter.tsx")
    assert 'import { PLATFORM_RULES } from "./platformRules.gen";' in cc
    assert "const plRules = (meta: Meta | null): PlRules => (meta?.rules?.platforms?.length ? meta.rules : PL_RULES);" in cc
    blocks = _seg(cc, "function PlatBlocks(", "\n}\n")
    assert "const list = p.f.channels.map((k) => rules.platforms.find((r) => r.key === k))" in blocks, "按勾选顺序·只渲染勾选的"
    assert "const Block = PL_BLOCKS[rule.key] || PlGenericBlock;" in blocks
    assert ("const PL_BLOCKS: Record<string, ComponentType<PlBlockProps>> = "
            "{ tiktok: TtEditBlock, youtube: YtEditBlock, bilibili: BlEditBlock };") in cc
    assert '<PlatBlocks f={f} setF={setF} d={d} meta={meta}' in _seg(cc, "function EditCard(", "\n}\n")
    assert 'f.channels.includes("tiktok") && <TtEditBlock' not in cc, "不再只有 TikTok 才有一块"
    # 默认收起一行摘要；有必须改的问题默认展开（展开后留着，不会在手底下突然收起）
    assert "const open = opened[rule.key] ?? hasBlock;" in blocks and "useEffect(() => { if (latch)" in blocks
    shell = _seg(cc, "function PlShell(", "\n}\n")
    assert '<button type="button" className="qk-cc-plh" aria-expanded={open} onClick={onToggle}>' in shell
    assert "tf(ui.todo, { n: probs.length })" in shell and "td(ui.ok)" in shell
    assert '<QsIcon name={r.ok ? "check" : "x"} />' in shell, "逐条 ✓/✗"
    assert "qk-cc-hit" in shell, "没满足的那条用 TikTok 同款红/黄条"
    assert "<PxMeter " in shell, "字数用像素格进度"
    # 通用设置：开关 / 单选，只显示对这条内容适用的项
    opts = _seg(cc, "function PlOptions(", "\n}\n")
    assert 'o.type === "bool"' in opts and "<select" in opts and "PL_WHEN[o.when" in opts
    # 保存时把勾选平台的设置一起发；老板预览里能看到这些设置
    assert "...ttBody(form), ...blBody(form), ...plBody(form) };" in cc
    pc = _seg(cc, "function PreviewConfirm(", "// ── 批准后：每个平台一行发布状态")
    assert 't("平台设置")' in pc and "plFullOpts(r, d.platform_opts?.[k])" in pc
    # 手动平台「建议」口吻：清单行与问题都按级别选说法（与后端同一份模板）
    assert "const plRowTpl = (rule: PlRule, c: PlCheck): string => (c.hard && rule.auto_capable ? c.must : c.advise);" in cc
    assert 'const plProblemTpl = (c: PlCheck, lv: string): string => (lv === "block" ? c.must : c.advise);' in cc


def test_前端_TikTok新增原文与后端MSG逐字一致() -> None:
    cc = _read("ContentCenter.tsx")
    blk = _seg(cc, "const TT_TXT = {", "};")
    fe = {k: json.loads(v) for k, v in re.findall(r'(\w+):\s*("(?:[^"\\]|\\.)*")', blk)}
    msgs = {c.get("msg") for c in pr.RULES["tiktok"]["checks"]}
    assert msgs <= set(fe), msgs - set(fe)
    for k in msgs:
        assert fe[k] == publish_tiktok.MSG[k], k


def _node_ok() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    try:
        v = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip().lstrip("v")
        major, minor = (int(x) for x in v.split(".")[:2])
        return (major, minor) >= (22, 6)
    except Exception:  # noqa: BLE001
        return False


def _cases() -> list[dict[str, Any]]:
    texts = [dict(title="秋季新品", body="到店了", hashtags=["新品"]), dict(title="", body="字" * 2300, hashtags=[]),
             dict(title="标" * 91, body="b", hashtags=[]), dict(title="a" * 41, body="👍" * 130, hashtags=[]),
             dict(title="t", body=" ".join(f"#t{i}" for i in range(31)) + " " + " ".join(f"@u{i}" for i in range(21)), hashtags=[]),
             dict(title="t", body=" ".join(f"https://a.example/{i}" for i in range(6)) + " a@b.com", hashtags=["x", "y"]),
             dict(title="", body="", hashtags=[f"h{i}" for i in range(11)]), dict(title="", body="长" * 4100, hashtags=["x"]),
             # YouTube：标题超 100 字 + 尖括号 + 话题合计超 500 字符（逗号也算）
             dict(title="T" * 101 + "<b>", body="a > b", hashtags=[f"tag{i:03d}" + "x" * 20 for i in range(25)]),
             # 国内平台：完全没有文字（快手 caption 必填）/ 话题合计超长（B站 tag 总长 <200）
             dict(title="", body="", hashtags=[]), dict(title="t", body="b", hashtags=[f"长话题{i}" + "字" * 30 for i in range(8)])]
    medias: list[dict[str, Any]] = [
        {"media": []}, {"media": [_img()]}, {"media": [_img(w=300, h=900)]}, {"media": [_img(i) for i in range(10)]},
        {"media": [_img(i) for i in range(19)]}, {"media": [_img(i) for i in range(21)]}, {"media": [_img(i) for i in range(36)]},
        {"media": [_vid(dur=2.5)]}, {"media": [_vid(dur=301)]}, {"media": [_vid(dur=901, ext="webm")]},
        {"media": [_vid(size=2 * 1024 ** 3)]}, {"media": [_img(), _vid()]}, {"media": [_vid(1), _vid(2, dur=0)]},
        {"media": [_vid(size=300 * 1024 ** 3)]},
        {"kind": "video", "video": {"mp4": "c/1/video_ab.mp4", "duration": 2, "spec": {"aspect": "16:9", "end_card": {"title": "X"}}}},
        {"kind": "video", "video": {"mp4": "c/1/video_ab.mp4", "duration": 20.5, "spec": {}}},
        {"kind": "video", "video": {}},
        # 超过 B站 4GB / 5 小时、视频号 4GB / 2 小时
        {"media": [_vid(dur=18001, size=5 * 1024 ** 3)]},
        # 各种帧率：成片帧率超出平台官方范围（240 超过所有上限 / 12 低于 23、24 的下限）
        {"kind": "video", "video": {"mp4": "c/1/video_ab.mp4", "duration": 20.5, "spec": {},
                                    "out": {"fps": "240/1", "w": 1080, "h": 1920}}},
        {"kind": "video", "video": {"mp4": "c/1/video_ab.mp4", "duration": 20.5, "spec": {},
                                    "out": {"fps": "12/1", "w": 1080, "h": 1920}}},
    ]
    out = []
    for i, m in enumerate(medias):
        for j, tx in enumerate(texts):
            if (i + j) % 2 == 0 or i < 3:
                out.append({"kind": "post", **tx, **m})
    return out


def _keys(name: str) -> list[str]:
    return [json.loads(m.group(1)) for m in re.finditer(r'^\s*("(?:[^"\\]|\\.)*")\s*:\s*"', _read(name), re.M)]


def test_三语齐全_词典无重复键() -> None:
    en, ms = set(_keys("i18n_en.ts")), set(_keys("i18n_ms.ts"))
    cjk = re.compile(r"[一-鿿]")
    want = set(pr.ui_strings()) | {"不认识的发布设置"} | set(diagnose.KINDS["text_too_long"][1:2]) | \
        set(diagnose.KINDS["too_many_media"][1:2])
    cc = _read("ContentCenter.tsx")
    seg = cc[cc.index("// ── 每个平台一块「发布要求与设置」"):cc.index("// 账号头像：TikTok 给的是带过期参数的临时地址")]
    want |= {json.loads(f'"{m.group(1)}"') for m in re.finditer(r'(?<![\w.])t\("((?:[^"\\]|\\.)*)"\)', seg)}
    want.add("平台设置")
    miss = sorted(k for k in want if cjk.search(k) and (k not in en or k not in ms))
    assert not miss, "缺译：\n" + "\n".join(miss)
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        dup = [k for k, n in collections.Counter(_keys(name)).items() if n > 1]
        assert not dup, (name, dup[:5])
    # 问题句型（带平台名）能按句型翻：译文里平台名与数字的占位都还在
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        tr = _pairs(name)
        for must, advise in pr._TEXT.values():
            for s in (must, advise):
                zh = "{p}：" + s
                assert set(re.findall(r"\{\w+\}", tr[zh])) == set(re.findall(r"\{\w+\}", zh)), (name, zh, tr[zh])


def _pairs(name: str) -> dict[str, str]:
    return {json.loads(m.group(1)): json.loads(m.group(2))
            for m in re.finditer(r'^\s*("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', _read(name), re.M)}
