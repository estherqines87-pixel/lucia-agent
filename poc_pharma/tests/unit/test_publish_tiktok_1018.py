"""TikTok 官方接口自动发布——行为锁。

端到端：本机端点 ↔（ASGI 直连）真实的中央 tiktok_broker / media_relay ↔ 假 TikTok（MockTransport）。**零真网络**（绝不
真调 TikTok）、零真库（草稿用内存假后端）。复用的 world 夹具（test_publish_meta_1018）。覆盖：没配中央凭证一次都不调平
台 · 授权说明页写明美国账号 · 换令牌后 pickup 即删、中央无令牌 · 授权范围缺 video.publish 拒绝 ·刷新经中央无状态代理（
带密钥转发·不落盘不落库不打日志·别家账号不交回）· 撤销代理先核归属 · 每帖选项（可见范围无默认、视频只能公开、商业披露
至少一项、品牌合作不能仅自己、片尾品牌卡=水印不许发）· 内容指纹覆盖选项 · 提交/确认要选项齐全 +老板带回看到的选项 + 同
意声明 · 发布前现查账号设置 · 素材一律走中央中转 · 视频/图集请求形状 · 状态轮询 · 幂等不重发 ·发布那一步不重试 · 结果
未知只查不发 · 失败原因与错误码人话 · 全局节流 · 一稿多发提醒 · /meta 状态 · 登记与铁律锁。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from poc_pharma.channels import base, creds, diagnose, publish_connect, publish_tiktok
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import publish_approval as pa
from poc_pharma.tests.unit.test_publish_meta_1018 import CENTRAL, _draft, _ui_keys

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
TT_APP, TT_SECRET = "7123456789012345", "tt-app-secret-xyz-0001"
TT_AT, TT_RT = "act.TTaccessTOKEN0001aaaaaaaa", "rft.TTrefreshTOKEN0001bbbbbbbb"
TT_AT2, TT_RT2 = "act.TTaccessTOKEN0002cccccccc", "rft.TTrefreshTOKEN0002dddddddd"
OID = "-000abPL1cJIdVefgDhGijkl2mFn3AB0abY4"
SHARE = "v_pub_url~v1.2345123456789123456"
TT_SECRETS = (TT_AT, TT_RT, TT_AT2, TT_RT2, TT_SECRET)
CALLBACK = f"{CENTRAL}/connect/tiktok/callback/"
AUTH_URL = ("https://www.tiktok.com/v2/auth/authorize?client_key=" + TT_APP + "&scope=user.info.basic%2Cvideo.publish"
            "&response_type=code&redirect_uri=" + quote(CALLBACK, safe=""))
SETTINGS = {"privacy_level_options": ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"],
            "comment_disabled": False, "duet_disabled": False, "stitch_disabled": False,
            "max_video_post_duration_sec": 600}
OPTS_PHOTO = {"privacy_level": "MUTUAL_FOLLOW_FRIENDS", "allow_comment": True}
OPTS_VIDEO = {"privacy_level": "PUBLIC_TO_EVERYONE", "allow_comment": True, "commercial": True, "your_brand": True}


def _ok(data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"code": 0, "message": "OK", "request_id": "r1", "data": data if data is not None else {}}


def _err(code: int, message: str = "x") -> dict[str, Any]:
    return {"code": code, "message": message, "request_id": "r2", "data": {}}


def _no_tt_secret(blob: str) -> None:
    for s in TT_SECRETS:
        assert s not in blob, s[:12]


def _platform(p: Any, *, settings: dict[str, Any] | None = None, statuses: tuple[str, ...] = ("PUBLISH_COMPLETE",),
              post_ids: tuple[str, ...] = ("7300000000000000001",)) -> None:
    p.on("GET", "/business/get/", 200, _ok({"display_name": "Acme Shop", "username": "acme_shop",
                                             "profile_image": "https://p16-sign.tiktokcdn-us.com/a.jpeg?x-expires=1"}))
    p.on("GET", "/business/video/settings/", 200, _ok(settings or SETTINGS))
    p.on("POST", "/business/video/publish/", 200, _ok({"share_id": SHARE}))
    p.on("POST", "/business/photo/publish/", 200, _ok({"share_id": SHARE}))
    last = statuses[-1]
    p.on("GET", "/business/publish/status/", 200,
         _ok({"status": last, **({"post_ids": list(post_ids)} if last == "PUBLISH_COMPLETE" else {}),
              **({"reason": "spam_risk_too_many_posts"} if last == "FAILED" else {})}))
    for s in reversed(statuses[:-1]):
        p.on("GET", "/business/publish/status/", 200, _ok({"status": s}), times=1)


async def _tt_draft(w: Any, *, opts: dict[str, Any] | None, channels: tuple[str, ...] = ("tiktok",),
                    approve: bool = True, consent: bool = True, **kw: Any) -> dict[str, Any]:
    d = await _draft(w, channels=channels, approve=False, **kw)
    row = w.mem.rows[d["id"]]
    if opts is not None:
        row["platform_opts"] = {"tiktok": cs.norm_tiktok_opts(opts)}
    if approve:
        row.update(status="approved", results={"publishing": True})
        row["content_hash"] = cs.content_hash(row)
        if consent and opts is not None:
            row["results"]["tiktok_consent"] = {"hash": row["content_hash"], "opts": row["platform_opts"]["tiktok"]}
    return copy.deepcopy(row)


async def _start(w: Any) -> tuple[str, str]:
    async with w.inst() as c:
        r = await c.post("/api/dashboard/channels/publish/tiktok/start", json={"lang": "zh"})
    assert r.status_code == 200, r.text
    d = r.json()
    return d["session"], d["launch_url"]


async def _progress(w: Any, sid: str) -> dict[str, Any]:
    async with w.inst() as c:
        r = await c.post("/api/dashboard/channels/publish/tiktok/progress", json={"session": sid})
    assert r.status_code == 200, r.text
    return dict(r.json())


def _token_resp(scope: str = "user.info.basic,user.info.username,video.publish,video.upload") -> dict[str, Any]:
    return _ok({"access_token": TT_AT, "refresh_token": TT_RT, "open_id": OID, "scope": scope, "expires_in": 86400,
                "refresh_token_expires_in": 31536000, "token_type": "Bearer"})


# ═══════════════════ 4. 每帖选项：规整 / 校验 / 指纹 ═══════════════════
def test_选项规整_可见范围没有默认值_互动默认不勾_AI标注默认开() -> None:
    o = cs.norm_tiktok_opts({})
    assert o == {"privacy_level": None, "allow_comment": False, "allow_duet": False, "allow_stitch": False,
                 "commercial": False, "your_brand": False, "branded_content": False, "ai_generated": True,
                 "to_draft": False}
    assert cs.norm_tiktok_opts({"privacy_level": "self_only", "your_brand": True})["privacy_level"] == "SELF_ONLY"
    assert cs.norm_tiktok_opts({"your_brand": True})["your_brand"] is False, "商业披露关着：两项一律视为没勾"
    with pytest.raises(cs.ContentError):
        cs.norm_tiktok_opts({"privacy_level": "EVERYONE_ON_EARTH"})


def _d(**kw: Any) -> dict[str, Any]:
    base_d: dict[str, Any] = {"id": 1, "eid": 7, "kind": "post", "title": "新品", "body": "到店看看", "hashtags": ["新品"],
                              "channels": ["tiktok"], "media": [{"id": "m1", "kind": "image", "name": "a.jpg",
                                                                 "w": 1080, "h": 1350}],
                              "video": {}, "results": {}}
    base_d.update(kw)
    return base_d


def _with(opts: dict[str, Any] | None, **kw: Any) -> dict[str, Any]:
    d = _d(**kw)
    if opts is not None:
        d["platform_opts"] = {"tiktok": cs.norm_tiktok_opts(opts)}
    return d


def test_选项校验_各条规则() -> None:
    msg = publish_tiktok.MSG
    assert publish_tiktok.option_problems(_with(None)) == [msg["no_opts"]]
    assert publish_tiktok.option_problems(_with({})) == [msg["privacy_missing"]]
    assert publish_tiktok.option_problems(_with(OPTS_PHOTO)) == []
    video = {"kind": "video", "media": [], "video": {"mp4": "7/1/v.mp4", "duration": 20.0, "spec": {"aspect": "9:16"}}}
    assert publish_tiktok.option_problems(_with({"privacy_level": "SELF_ONLY"}, **video)) == [msg["video_public_only"]]
    assert publish_tiktok.option_problems(_with({"to_draft": True}, **video)) == [], "视频发草稿箱：App 里自己选"
    assert msg["commercial_pick"] in publish_tiktok.option_problems(_with({"privacy_level": "SELF_ONLY", "commercial": True}))
    assert msg["branded_private"] in publish_tiktok.option_problems(
        _with({"privacy_level": "SELF_ONLY", "commercial": True, "branded_content": True}))
    wm = {**video, "video": {**video["video"], "spec": {"aspect": "9:16", "end_card": {"title": "Acme"}}}}
    assert msg["watermark"] in publish_tiktok.option_problems(_with(OPTS_VIDEO, **wm)), "片尾品牌卡=加了品牌名·不许发"
    assert msg["text_only"] in publish_tiktok.option_problems(_with(OPTS_PHOTO, media=[]))
    mixed = [{"id": "a", "kind": "image", "name": "a.jpg"}, {"id": "b", "kind": "video", "name": "b.mp4"}]
    assert msg["mixed"] in publish_tiktok.option_problems(_with(OPTS_PHOTO, media=mixed))
    assert msg["photo_too_small"] in publish_tiktok.option_problems(
        _with(OPTS_PHOTO, media=[{"id": "a", "kind": "image", "name": "a.jpg", "w": 300, "h": 900}]))
    assert msg["photo_title_long"] in publish_tiktok.option_problems(_with(OPTS_PHOTO, title="长" * 91))
    assert msg["draft_scope"] in publish_tiktok.option_problems(_with({**OPTS_PHOTO, "to_draft": True}),
                                                              scopes=["video.publish"])
    # 现查到的账号设置
    s = {**SETTINGS, "comment_disabled": True, "privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"]}
    probs = publish_tiktok.option_problems(_with(OPTS_PHOTO), settings=s)
    assert msg["comment_off"] in probs and msg["privacy_unavailable"] in probs
    long_v = {**video, "video": {**video["video"], "duration": 200.0}}
    assert msg["too_long_for_account"] in publish_tiktok.option_problems(
        _with(OPTS_VIDEO, **long_v), settings={**SETTINGS, "max_video_post_duration_sec": 180})
    assert publish_tiktok.declaration(cs.norm_tiktok_opts({"commercial": True, "branded_content": True})) == \
        msg["decl_branded"]
    assert publish_tiktok.declaration(cs.norm_tiktok_opts({"commercial": True, "your_brand": True})) == msg["decl_music"]


def test_内容指纹覆盖TikTok选项_没有选项的指纹不变() -> None:
    plain = _d()
    h0 = cs.content_hash(plain)
    assert cs.content_hash({**plain, "platform_opts": {}}) == h0, "没有专属选项：与第一、二期逐字节相同"
    a = _with(OPTS_PHOTO)
    b = _with({**OPTS_PHOTO, "privacy_level": "SELF_ONLY"})
    c = _with({**OPTS_PHOTO, "ai_generated": False})
    assert len({h0, cs.content_hash(a), cs.content_hash(b), cs.content_hash(c)}) == 4


# ═══════════════════ 5. 提交 / 老板确认：选项齐全 + 带回看到的选项 + 同意声明 ═══════════════════
async def _decide_patch(w: Any, d_id: int) -> None:
    from poc_pharma.shared import approval_gate

    async def _decide(ticket: int, *, approved: bool, by: str, comment: str = "", eid: Any = None) -> dict[str, Any]:
        cur = w.mem.rows[d_id]
        # 真 decide 返回的单子带着 decide_draft 刚写进去的「预览确认」字段（flow 夹具记在 flow_marks）
        seen = {k: v for k, v in (getattr(w, "flow_marks", {}).get(ticket) or {}).items() if k.startswith("previewed")}
        row = {"ticket_id": ticket, "agent": "content_pub", "enterprise_id": 7, "requester": "boss@x",
               "chat_id": "dash:7:boss@x:content:abcd", "task_text": "对外发布", "comment": comment,
               "decided_by": by, "status": "APPROVED" if approved else "REJECTED",
               "payload": json.dumps({"draft_id": d_id, "content_hash": cur["content_hash"],
                                      "channels": cur["channels"], "kind": cur["kind"], **seen})}
        await pa.on_decided(row, approved=approved, by=by)
        return row
    w.mp.setattr(approval_gate, "decide", _decide)


# ═══════════════════ 8. 错误码 / 体检 / 登记 / 铁律 ═══════════════════
@pytest.mark.parametrize(("status", "body", "kind"), [
    (200, {"code": 40100, "message": "Requests made too frequently"}, "rate_limited"),
    (200, {"code": 40105, "message": "Invalid access token"}, "token_invalid"),
    (200, {"code": 40102, "message": "expired"}, "token_invalid"),
    (200, {"code": 40001, "message": "No permission"}, "permission_missing"),
    (200, {"code": 41000, "message": "banned country"}, "region_blocked"),
    (200, {"code": 40002, "message": "video_url is from an unverified domain, please verify URL ownership"},
     "url_unverified"),
    (200, {"code": 40002, "message": "Invalid video resolution"}, "media_invalid"),
    (200, {"code": 40902, "message": "Unable to fetch the URL"}, "media_fetch_failed"),
    (200, {"code": 50000, "message": "System error"}, "platform_error"),
    (200, {"tt_reason": "spam_risk_too_many_posts"}, "quota_exceeded"),
    (200, {"tt_reason": "frame_rate_check_failed"}, "media_invalid"),
    (200, {"tt_reason": "video_pull_failed"}, "media_fetch_failed"),
    (200, {"tt_reason": "auth_removed"}, "token_invalid"),
    (200, {"tt_reason": "spam_risk_text"}, "content_rejected"),
    (200, {"tt_reason": "spam_risk_user_banned_from_posting"}, "account_restricted"),
    (0, {}, "network"),
])
def test_TikTok错误码到人话_确定性(status: int, body: dict[str, Any], kind: str) -> None:
    assert diagnose.tiktok_kind(status, body) == kind
    d = diagnose.publish_diagnose("tiktok", "x", status, body)
    assert d["kind"] == kind and d["title"] and d["next"] and d["action"]
    assert diagnose.tiktok_retryable(status, body) is (kind in ("network", "rate_limited", "platform_error"))


def test_迁移0018_三保险同DDL() -> None:
    mig = (BACK / "db/migrations/0018_content_platform_opts.sql").read_text(encoding="utf-8")
    base_sql = (BACK / "db/schema.sql").read_text(encoding="utf-8")
    alter = "ALTER TABLE content_drafts ADD COLUMN IF NOT EXISTS platform_opts JSONB NOT NULL DEFAULT '{}'::jsonb"
    assert alter in mig and alter in base_sql and alter in cs._DDL
    assert "platform_opts   JSONB NOT NULL DEFAULT '{}'::jsonb" in base_sql and "platform_opts" in cs._WRITABLE
    assert "platform_opts" in cs._JSON_COLS


def test_新的后端界面文字都有英文和马来语() -> None:
    from poc_pharma import content_api
    en, ms = _ui_keys("i18n_en.ts"), _ui_keys("i18n_ms.ts")
    labels: list[str] = []
    for k in ("tt_options", "tt_settings_changed", "tt_processing", "url_unverified", "platform_error",
              "region_blocked"):
        labels += list(diagnose.KINDS[k][:2])
    labels += list(publish_tiktok.PRIVACY_LABELS.values()) + list(publish_tiktok.LABELS.values())
    labels += list(publish_tiktok.MSG.values())
    labels += [v for v in publish_connect.MSG.values() if "{" not in v] + list(content_api.MSG.values())
    labels += ["TikTok 发布选项格式不对", "不认识的 TikTok 可见范围", "发布选项格式不对"]
    labels = sorted({s for s in labels if any("一" <= ch <= "鿿" for ch in s)})
    miss = [s for s in labels if s not in en or s not in ms]
    assert not miss, "TikTok 固定文字缺译：\n" + "\n".join(miss)


def test_base频道表不含发布连接() -> None:
    assert "tiktok_publish" in creds.PUBLISH_KEYS and "tiktok_publish" not in base.CHANNELS


def test_发布渠道列表_不把平台账号编号与对应哈希送到界面() -> None:
    from poc_pharma.channels import publish_connect
    c = {"status": "ok", "label": "@demo", "assets": {"open_id": "-000abc", "tt_user": "h1", "threads_user": "h2",
                                                      "username": "demo", "refresh_expires_at": 1}}
    out = publish_connect._for_ui(c)
    assert out is not None and set(out["assets"]) == {"username", "refresh_expires_at"} and out["label"] == "@demo"
    assert c["assets"]["open_id"] == "-000abc", "不改原记录"
    assert publish_connect._for_ui(None) is None
    src = (Path(publish_connect.__file__)).read_text(encoding="utf-8")
    assert '"connection": _for_ui(conns.get(CRED_KEY[p]))' in src
