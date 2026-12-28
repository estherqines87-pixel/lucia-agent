"""YouTube 官方接口自动发布——行为锁。

端到端：本机端点 ↔（ASGI 直连）真实的中央 youtube_broker ↔ 假 Google（自写的假 OAuth / 假 Data API / 假可续传上传）。
**零真网络**（绝不真调 Google）、零真库（草稿用内存假后端）。复用的 world 夹具（test_publish_meta_1018）。覆盖：没配中
央凭证一次都不调 Google · 授权说明页三语 + 条款链接 · Google 授权地址参数（离线令牌·每次选账号·两项最小权限·state）·换
令牌后 pickup 即删、中央无令牌 · 少勾权限 / 没有频道 / 用户取消 · 刷新经中央无状态代理（带密钥·核频道归属·别家不交回）
·撤销代理先核归属（中央不通本机直接撤销）· 令牌不落盘明文、不进日志与结果 · 每日名额账本（保底份额 / 中午放开 / 每家上
限 /全体上限 / 退票 / 太平洋时间重置）· 审核前不能公开 · 可续传上传（分块·断点续传·会话过期重开一次·最后一块没回应=结
果未知）·隐私必选无默认 · 儿童与 AI 披露必选 · 定时公开 · 发布不重试 · 幂等 · 预览确认硬边界（带回设置 + 社区准则确认·
当场改当场生效）·上传后被拒（重复/版权）· 锁私密信号 · 缩略图（Shorts 不设·频道没验证手机号）· 诊断人话 · 规则表 · 前
端静态锁 · 三语。
"""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.channels import diagnose, publish_youtube
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import platform_rules as pr
from poc_pharma.tests.unit.test_publish_meta_1018 import MP4, _draft

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
FE = ROOT / "frontend" / "src"
CID = "123456789012-abcdefghijklmnopqrstuvwxyz012345.apps.googleusercontent.com"
CSECRET = "GOCSPX-youtube-client-secret-0001"
YT_AT, YT_RT = "ya29.YTaccessTOKEN0001aaaaaaaaaaaa", "1//0YTrefreshTOKEN0001bbbbbbbbbbbb"
YT_AT2 = "ya29.YTaccessTOKEN0002cccccccccccc"
CODE = "4/0AeaYSHcodeVALUE0001dddddddd"
CHAN = "UCabcdefghijklmnopqrstuv"
CHAN_OTHER = "UCzzzzzzzzzzzzzzzzzzzzzz"
VID = "dQw4w9WgXcQ"
SECRETS = (YT_AT, YT_RT, YT_AT2, CODE, CSECRET)
OPTS = {"privacy": "unlisted", "made_for_kids": False, "synthetic": False}


# ───────────────────────── 假 Google（OAuth / Data API / 可续传上传）─────────────────────────
BIG = MP4 + b"\x01" * (600 * 1024)          # 约 602KB：按 256KB 一块要传 3 块


class _H:
    """把一个处理函数包成「假 Google」形状（_Route 只要 .handler）。"""

    def __init__(self, fn: Any) -> None:
        self.handler = fn


async def _yt_draft(w: Any, *, opts: dict[str, Any] | None, channels: tuple[str, ...] = ("youtube",),
                    approve: bool = True, consent: bool = True, big: bool = False, aspect: str = "16:9",
                    dur: float = 20.0, cover: bool = False, **kw: Any) -> dict[str, Any]:
    kw.setdefault("video", {"aspect": aspect, "dur": dur})
    d = await _draft(w, channels=channels, kind="video", approve=False, **kw)
    row = w.mem.rows[d["id"]]
    if big:
        p = cs.media_dir(7, d["id"]) / "video_0123456789.mp4"
        p.write_bytes(BIG)
    if cover:
        from PIL import Image
        cp = cs.media_dir(7, d["id"]) / "cover_0123456789.jpg"
        Image.new("RGB", (1280, 720), "blue").save(cp, "JPEG")
        row["video"]["cover"] = cs.rel_path(7, d["id"], cp.name)
    if opts is not None:
        row["platform_opts"] = {"youtube": cs.norm_youtube_opts(opts)}
    if approve:
        row.update(status="approved", results={"publishing": True})
        row["content_hash"] = cs.content_hash(row)
        if consent and opts is not None:
            row["results"]["youtube_consent"] = {"hash": row["content_hash"], "opts": row["platform_opts"]["youtube"]}
    return copy.deepcopy(row)


def _no_secret(blob: str) -> None:
    for s in SECRETS:
        assert s not in blob, s[:12]


async def _start(w: Any) -> tuple[str, str]:
    async with w.inst() as c:
        r = await c.post("/api/dashboard/channels/publish/youtube/start", json={"lang": "zh"})
    assert r.status_code == 200, r.text
    d = r.json()
    return d["session"], d["launch_url"]


async def _progress(w: Any, sid: str) -> dict[str, Any]:
    async with w.inst() as c:
        r = await c.post("/api/dashboard/channels/publish/youtube/progress", json={"session": sid})
    assert r.status_code == 200, r.text
    return dict(r.json())


# ═══════════════════ 4. 每日名额账本：全体共用·按企业公平分配 ═══════════════════
def _pt_ts(y: int, mo: int, d: int, h: int) -> float:
    """太平洋时间墙上时间 → epoch（测试里用 zoneinfo 对拍；没有时区库就按 -7 小时近似·只用于 10 月）。"""
    from datetime import datetime, timedelta
    try:
        from zoneinfo import ZoneInfo
        return datetime(y, mo, d, h, tzinfo=ZoneInfo("America/Los_Angeles")).timestamp()
    except Exception:  # noqa: BLE001
        from datetime import UTC
        return (datetime(y, mo, d, h, tzinfo=UTC) + timedelta(hours=7)).timestamp()


# ═══════════════════ 5. 每帖设置：隐私必选无默认·儿童与 AI 披露必选·定时 ═══════════════════
def test_设置规整_隐私儿童AI披露没有默认值_定时只配公开_UTC() -> None:
    o = cs.norm_youtube_opts({})
    assert o == {"privacy": None, "publish_at": None, "made_for_kids": None, "synthetic": None, "category": None,
                 "language": None, "thumbnail": "auto", "notify": True}, "必须人选的三项没有默认值"
    o2 = cs.norm_youtube_opts({"privacy": "public", "publish_at": "2030-01-02T09:00:00+08:00", "made_for_kids": "no",
                               "synthetic": True, "category": "22", "language": "zh-CN", "thumbnail": "cover"})
    assert o2["publish_at"] == "2030-01-02T01:00:00Z" and o2["made_for_kids"] is False and o2["synthetic"] is True
    assert cs.norm_youtube_opts({"privacy": "private", "publish_at": "2030-01-02T09:00:00Z"})["publish_at"] is None
    for bad in ({"privacy": "everyone"}, {"privacy": "public", "publish_at": "2030-01-02 09:00"},
                {"category": "people"}, {"language": "中文"}, {"thumbnail": "frame3"}, {"made_for_kids": "maybe"}):
        with pytest.raises(cs.ContentError):
            cs.norm_youtube_opts(bad)
    assert cs.norm_platform_opts({"youtube": {"privacy": "unlisted"}})["youtube"]["privacy"] == "unlisted"
    # 进内容指纹：改了设置 = 老板要重新确认
    d = {"kind": "video", "title": "t", "platform_opts": {"youtube": o}}
    d2 = {**d, "platform_opts": {"youtube": {**o, "privacy": "private"}}}
    assert cs.content_hash(d) != cs.content_hash(d2)


def test_问题清单_结构性加设置_审核前不能公开_定时已过() -> None:
    base_d = {"eid": 7, "id": 1, "kind": "video", "title": "新品", "body": "到店了", "hashtags": ["新品"],
              "video": {"mp4": "7/1/video_ab.mp4", "duration": 20, "spec": {"aspect": "16:9"}}}
    assert publish_youtube.option_problems(base_d) == [publish_youtube.MSG["no_opts"]]
    d = {**base_d, "platform_opts": {"youtube": cs.norm_youtube_opts({})}}
    assert publish_youtube.option_problems(d) == [publish_youtube.MSG[k] for k in
                                                   ("privacy_missing", "kids_missing", "synthetic_missing")]
    pub = {**base_d, "platform_opts": {"youtube": cs.norm_youtube_opts({**OPTS, "privacy": "public"})}}
    assert publish_youtube.option_problems(pub, allow_public=False) == [publish_youtube.MSG["public_locked"]]
    assert publish_youtube.option_problems(pub, allow_public=True) == []
    past = {**base_d, "platform_opts": {"youtube": cs.norm_youtube_opts(
        {**OPTS, "privacy": "public", "publish_at": "2020-01-01T00:00:00Z"})}}
    assert publish_youtube.MSG["schedule_past"] in publish_youtube.option_problems(past)
    bad = {**base_d, "title": "", "body": "<b>", "platform_opts": pub["platform_opts"]}
    probs = publish_youtube.option_problems(bad, allow_public=True)
    assert probs == ["YouTube：标题不能为空", "YouTube：标题和描述里不能有 < 或 >"]
    photo = {**base_d, "kind": "post", "video": {}, "media": [{"kind": "image", "name": "a.jpg", "w": 800, "h": 800}],
             "platform_opts": pub["platform_opts"]}
    assert publish_youtube.option_problems(photo, allow_public=True)[0] == "YouTube：必须有 1 个视频（这个平台只发视频）"


def test_请求体_标题描述标签_不替人加字_隐私显式_定时先私享() -> None:
    d = {"title": "新品", "body": "到店了", "hashtags": ["新品", "秋季"]}
    o = cs.norm_youtube_opts({**OPTS, "category": "22", "language": "zh-CN", "notify": False})
    vr = publish_youtube.video_resource(d, o)
    assert vr == {"snippet": {"title": "新品", "description": "到店了\n\n#新品 #秋季", "tags": ["新品", "秋季"],
                              "categoryId": "22", "defaultLanguage": "zh-CN"},
                  "status": {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False,
                             "containsSyntheticMedia": False}}
    sch = cs.norm_youtube_opts({**OPTS, "privacy": "public", "publish_at": "2030-01-02T01:00:00Z", "synthetic": True})
    st = publish_youtube.video_resource({"title": "x", "body": "", "hashtags": []}, sch)
    assert st["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": False,
                            "containsSyntheticMedia": True, "publishAt": "2030-01-02T01:00:00Z"}
    assert "tags" not in st["snippet"], "没有话题就不发 tags（空串会 400）"
    src = (BACK / "channels/publish_youtube.py").read_text(encoding="utf-8")
    assert "Lucia" not in src.split("def video_resource")[1].split("def watch_url")[0], "不偷加我方文字"


async def _decide_patch(w: Any, d_id: int) -> None:
    from poc_pharma.tests.unit.test_publish_tiktok_1018 import _decide_patch as _tt_patch
    await _tt_patch(w, d_id)


# ═══════════════════ 8. 诊断人话 / 规则表 / 登记点 ═══════════════════
def test_诊断_Google错误码确定性分类_文案来自固定表() -> None:
    k = diagnose.youtube_kind
    assert k(403, {"error": {"code": 403, "errors": [{"reason": "quotaExceeded"}]}}) == "yt_quota"
    assert k(400, {"error": {"code": 400, "errors": [{"reason": "uploadLimitExceeded"}]}}) == "quota_exceeded"
    assert k(401, {"error": {"code": 401, "errors": [{"reason": "authError"}]}}) == "token_invalid"
    assert k(400, {"error": "invalid_grant"}) == "token_invalid"
    assert k(403, {"error": {"code": 403, "errors": [{"reason": "youtubeSignupRequired"}]}}) == "yt_no_channel"
    assert k(400, {"error": {"code": 400, "errors": [{"reason": "invalidCategoryId"}]}}) == "yt_metadata"
    assert k(503, {}) == "platform_error" and k(0, {}) == "network"
    assert k(200, {"yt_upload": "copyright"}) == "yt_copyright" and k(200, {"yt_upload": "codec"}) == "media_invalid"
    for kind in ("yt_options", "yt_quota", "yt_public_locked", "yt_metadata", "yt_copyright", "yt_no_channel"):
        assert kind in diagnose.KINDS and kind in diagnose.PUBLISH_KINDS
    for kind in ("yt_quota", "yt_public_locked", "yt_metadata", "yt_copyright", "yt_no_channel"):
        assert diagnose.publish_rejected(kind), kind
    assert not diagnose.publish_rejected("yt_options")
    assert diagnose.youtube_retryable(503, {}) and not diagnose.youtube_retryable(403, {"error": {
        "code": 403, "errors": [{"reason": "quotaExceeded"}]}})


def test_规则表_YouTube官方硬限与口径() -> None:
    lim = pr.limit
    assert (lim("youtube", "text_max", part="title"), lim("youtube", "text_max", part="body_tags"),
            lim("youtube", "tags_total"), lim("youtube", "video_max_mb"), lim("youtube", "video_max")) == (100, 5000, 500, 262144, 1)
    # （审计 G-Y5）：帧率那条从 PLATFORM_FPS 派生——YouTube 什么帧率都收、播放最高 60 是帮助中心的【推断】→ 只建议不拦
    api_checks = [c for c in pr.RULES["youtube"]["checks"] if c["type"] != "video_fps"]
    fps = next(c for c in pr.RULES["youtube"]["checks"] if c["type"] == "video_fps")
    assert pr.RULES["youtube"]["auto_capable"] and all(c["hard"] for c in api_checks)
    assert all(str(c["src"]).startswith("https://developers.google.com/youtube/v3/") for c in api_checks)
    assert not fps["hard"] and "lo" not in fps and fps["n"] == 60 and str(fps["src"]).startswith("https://support.google.com/youtube/")
    assert pr.youtube_tags_len(["Foo-Baz"]) == 7 and pr.youtube_tags_len(["Foo Baz"]) == 9, "官方原文的例子"
    assert pr.youtube_tags_len(["ab", "cd"]) == 5, "逗号也算"
    assert pr.utf8_len("中a") == 4
    f = pr.facts({"kind": "post", "title": "x", "body": "中" * 1667, "hashtags": [], "media": []})
    row = next(r for r in pr.evaluate("youtube", f) if r["type"] == "text_max" and r["i"] == 4)
    assert row["cur"] == 5001 and not row["ok"], "描述按字节算"
    assert list(cs.CHANNELS).index("youtube") == list(pr.RULES).index("youtube")
    assert cs.CHANNEL_LABELS["youtube"] == "YouTube" and "youtube" not in cs.MANUAL_CHANNELS
    keys = [s["key"] for s in pr.RULES["youtube"]["settings"]]
    assert keys == ["privacy", "publish_at", "made_for_kids", "synthetic", "category", "language", "thumbnail", "notify"]
    req = {s["key"] for s in pr.RULES["youtube"]["settings"] if s.get("required")}
    assert req == {"privacy", "made_for_kids", "synthetic"} and all(
        s["default"] is None for s in pr.RULES["youtube"]["settings"] if s.get("required")), "必选项没有默认值"
    gen = (FE / "platformRules.gen.ts").read_text(encoding="utf-8")
    assert gen == pr.gen_ts(), "改了规则表要重新导出前端副本（scripts/export_platform_rules.py）"


# ═══════════════════ 9. 前端静态锁（不跑浏览器·不调后端·绝不真调 Google）═══════════════════
def _read(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


def _keys(name: str) -> list[str]:
    return [json.loads(m.group(1)) for m in re.finditer(r'^\s*("(?:[^"\\]|\\.)*")\s*:\s*"', _read(name), re.M)]


def test_前端_发布渠道与连接向导有YouTube_Google按钮按官方规范() -> None:
    sr = _read("systemReport.ts")
    # 合并国内平台后：YouTube 之后接 B站 / 快手 / 公众号 / 企业微信客户朋友圈（test_v1020_cn_platforms 另锁）
    assert ('export const PUBLISH_KEYS = ["facebook", "instagram", "threads", "tiktok", "youtube", '
            '"bilibili", "kuaishou", "wechat_mp", "wecom_moments"] as const;') in sr
    assert 'youtube: "YouTube"' in sr
    cc = _read("ChannelConnect.tsx")
    assert '"youtube"' in cc and ('export type PublishKey = "facebook" | "instagram" | "threads" | "tiktok" | "youtube" '
                                  '| "bilibili" | "kuaishou" | "wechat_mp" | "wecom_moments";') in cc
    assert 't("用 Google 继续")' in cc
    # Google 登录按钮品牌规范（浅色主题）：白底 #FFFFFF、1px #747775 描边、文字 #1F1F1F、标准四色 G
    blk = cc[cc.index("google: {"):cc.index("google: {") + 400]
    assert "#FFFFFF" in blk and "#747775" in blk and "#1F1F1F" in blk
    for color in ("#4285F4", "#34A853", "#FBBC05", "#EA4335"):
        assert color in cc, color
    assert "openExternal" in cc, "授权页用系统浏览器打开（官方禁止内嵌浏览器里跑 Google 授权）"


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


@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_前端_YouTube设置规整与问题清单_与后端逐条对拍(tmp_path: Path) -> None:
    cc = _read("ContentCenter.tsx")
    seg = cc[cc.index("// ── YouTube 纯函数（与后端同口径）"):cc.index("// ── YouTube 纯函数 结束 ──")]
    mod = tmp_path / "yt.ts"
    mod.write_text(seg + "\nexport { normYt, ytProblems };\n", encoding="utf-8")
    raws = [{}, {"privacy": "public"}, {"privacy": "unlisted", "made_for_kids": False},
            {"privacy": "private", "made_for_kids": True, "synthetic": False, "publish_at": "2031-01-01T00:00:00Z"},
            {"privacy": "public", "made_for_kids": False, "synthetic": True, "publish_at": "2031-01-01T00:00:00Z",
             "thumbnail": "cover", "notify": False, "category": "22", "language": "en"},
            {"privacy": "public", "made_for_kids": False, "synthetic": False, "publish_at": "2020-01-01T00:00:00Z"}]
    cases = [(r, ap) for r in raws for ap in (True, False, None)]
    (tmp_path / "in.json").write_text(json.dumps([{"raw": r, "ap": ap} for r, ap in cases]), encoding="utf-8")
    script = tmp_path / "run.mjs"
    script.write_text(
        f'import * as M from {json.dumps(str(mod))};\nimport fs from "node:fs";\n'
        f'const I = JSON.parse(fs.readFileSync({json.dumps(str(tmp_path / "in.json"))}, "utf8"));\n'
        'console.log(JSON.stringify(I.map((c) => { const o = M.normYt(c.raw); return [o, M.ytProblems(o, c.ap)]; })));\n',
        encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    for (raw, ap), (o, probs) in zip(cases, got, strict=True):
        want = cs.norm_youtube_opts(raw)
        assert o == want, (raw, o, want)
        d = {"kind": "video", "title": "t", "body": "", "hashtags": [],
             "video": {"mp4": "7/1/video_ab.mp4", "duration": 20, "spec": {"aspect": "16:9"}},
             "platform_opts": {"youtube": want}}
        assert probs == publish_youtube.option_problems(d, allow_public=ap), (raw, ap)
