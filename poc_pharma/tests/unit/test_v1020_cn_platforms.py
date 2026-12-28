"""内容中心·国内平台接入——行为锁。

端到端：本机端点 ↔（ASGI 直连）真实的中央 bilibili_broker / kuaishou_broker ↔ 假平台（MockTransport）；**零真网络**（
绝不真调 B站 / 快手 / 微信 / 企业微信）、零真库（草稿用内存假后端）。复用的 world 夹具与 flow 夹具。覆盖：
① 没配中央凭证 / 快手没确认营销准入 = 即将开放、一次都不调平台；
② B站授权全链（说明页 → 官方授权页 → 回跳换令牌 → 授权范围要有 ARC_BASE → 查账号）· pickup 即删 · 中央只留哈希 ·刷新经
   中央无状态代理且只认登记在本企业名下的刷新令牌 · 2.0 签名经中央、中央核对 JSON 体形状后自己算 MD5 才签（签名绑定请
   求体·test_v1102_bilibili_sign_binding 另锁）；
③ B站投稿：预上传 → 裸二进制上传（单文件 / 10MB 分片从 1 起 + 合片）→ 封面 → add-by-utoken 字段形状 · 投稿设置无默认值 ·
   连了 B站提交要齐 · 老板确认带回设置 + 同意（当场改只换一次指纹）· 没确认这一份不调平台 · 提交稿件那一步不重试 · 幂等；
④ 快手：授权与刷新代理 · start_upload → 上传网关只认快手域名 → 直传 / 分片（从 0 起）→ photo/publish（封面 + 标题）· 发布不重试；
⑤ 微信公众号：客户自己的凭证只存本机加密、先向微信核对才存（IP 白名单 / 凭证不对说人话）· 图片消息草稿 → 发布 → 查结果 ·
   视频只能群发（没开群发 = 不调平台）· 群发带 clientmsgid（重复 = 官方回已有的 msg_id）· 发布那一步不重试；
⑥ 企业微信客户朋友圈：半自动——建任务 → 查结果 → 按「待手动·等成员确认」记，通知如实说；没打开 = 不调平台；
⑦ 规则表（新四种检查 / auto_only 手动不列 / 视频号永远手动）· 诊断码表 · 不做浏览器自动化 · 中央只认我方凭证 ·
   凭证不进日志 · 编排透传 · 前端静态锁 · 三语。
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import io
import time
from pathlib import Path
from typing import Any

from poc_pharma.channels import (
    creds,
    diagnose,
)
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import platform_rules as pr
from poc_pharma.shared import publish_approval as pa
from poc_pharma.tests.unit.test_publish_meta_1018 import _draft

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
FE = ROOT / "frontend" / "src"

BL_CID, BL_SECRET = "93a0f774fae84e6c", "bl-app-secret-xyz-0001"
BL_AT, BL_RT = "d30bedaa4d8eb3128cf35ddc1030e27d", "WxFDKwqScZIQDm4iWmKDvetyFugM6HkX"
BL_AT2, BL_RT2 = "e41cfebb5e9fc4239df46eed2141f38e", "XyGEMxrTdaJRAEn5jXnLEwfuzGvhN7lY"
BL_OPENID = "fc9899b46ff443cea38190d355d49f3a"
KS_APP, KS_SECRET = "ks691234567890", "ks-app-secret-0001-zz"
KS_AT, KS_RT = "ChFvYXV0aC5hY2Nlc3NUb2tlbjAx", "ChJvYXV0aC5yZWZyZXNoVG9rZW4wMQ"
KS_AT2, KS_RT2 = "ChFvYXV0aC5hY2Nlc3NUb2tlbjAy", "ChJvYXV0aC5yZWZyZXNoVG9rZW4wMg"
KS_OID = "f8a0b1c2d3e4f5a6b7c8d9e0"
WX_APPID, WX_SECRET = "wx1234567890abcdef", "0123456789abcdef0123456789abcdef"
WX_TOKEN = "WXaccessTOKEN_0001_abcdefghijklmnop"
WC_TOKEN = "WCaccessTOKEN_0001_abcdefghijklmn"
SECRETS = (BL_SECRET, BL_AT, BL_RT, BL_AT2, BL_RT2, KS_SECRET, KS_AT, KS_RT, KS_AT2, KS_RT2, WX_SECRET, WX_TOKEN, WC_TOKEN)
BL_OPTS = {"tid": 21, "copyright": 1, "source": "", "no_reprint": True}


def _no_secret(blob: str) -> None:
    for s in SECRETS:
        assert s not in blob, s[:10]


def _bl_ok(data: Any = None) -> dict[str, Any]:
    return {"code": 0, "message": "0", "ttl": 1, "data": data if data is not None else {}}


def _bl_platform(p: Any, *, bv: str = "BV17B4y1s7R1") -> None:
    p.on("POST", "/arcopen/fn/archive/video/init", 200, _bl_ok({"upload_token": "7213c24789bf42b3a3482b7c7d9a597f"}))
    p.on("POST", "openupos.bilivideo.com/video/v2/upload", 200, {"code": 0, "message": "ok"})
    p.on("POST", "openupos.bilivideo.com/video/v2/part/upload", 200, {"code": 0, "message": "ok"})
    p.on("POST", "/arcopen/fn/archive/video/complete", 200, {"code": 0, "message": "ok"})
    p.on("POST", "/arcopen/fn/archive/cover/upload", 200, _bl_ok({"url": "https://archive.biliimg.com/bfs/archive/c.jpg"}))
    p.on("POST", "/arcopen/fn/archive/add-by-utoken", 200, _bl_ok({"resource_id": bv}))
    p.on("GET", "/arcopen/fn/user/account/info", 200, _bl_ok({"name": "Acme 官方", "openid": BL_OPENID, "face": "https://i0.hdslb.com/x.jpg"}))
    p.on("GET", "/arcopen/fn/archive/type/list", 200, _bl_ok([
        {"id": 160, "name": "生活", "parent": 0, "children": [{"id": 21, "name": "日常", "parent": 160},
                                                            {"id": 250, "name": "出行", "parent": 160}]}]))


def _cover(w: Any, did: int) -> None:
    """成片封面（B站 / 快手都从这里取·1080×1920 JPEG）。"""
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (1080, 1920), "navy").save(buf, "JPEG")
    (cs.media_dir(7, did) / "cover_0123456789.jpg").write_bytes(buf.getvalue())
    w.mem.rows[did]["video"]["cover"] = cs.rel_path(7, did, "cover_0123456789.jpg")


async def _bl_draft(w: Any, *, opts: dict[str, Any] | None = None, channels: tuple[str, ...] = ("bilibili",),
                    approve: bool = True, consent: bool = True, **kw: Any) -> dict[str, Any]:
    kw.setdefault("video", {"dur": 20.0, "aspect": "16:9"})
    d = await _draft(w, channels=channels, kind="video", approve=False, **kw)
    row = w.mem.rows[d["id"]]
    _cover(w, d["id"])
    if opts is not None:
        row["platform_opts"] = {"bilibili": cs.norm_bilibili_opts(opts)}
    if approve:
        row.update(status="approved", results={"publishing": True})
        row["content_hash"] = cs.content_hash(row)
        if consent and opts is not None:
            row["results"]["bilibili_consent"] = {"hash": row["content_hash"], "opts": row["platform_opts"]["bilibili"]}
    return copy.deepcopy(row)


def _bl_sig_ok(headers: dict[str, str], raw: bytes) -> None:
    """官方「接口签名」：x-bili-* 六个头字典序 key:value 换行拼接 → app_secret 做 HMAC-SHA256；content-md5 = 请求体 MD5。"""
    h = {k.lower(): v for k, v in headers.items()}
    assert h["x-bili-content-md5"] == hashlib.md5(raw, usedforsecurity=False).hexdigest()
    keys = ("x-bili-accesskeyid", "x-bili-content-md5", "x-bili-signature-method", "x-bili-signature-nonce",
            "x-bili-signature-version", "x-bili-timestamp")
    text = "\n".join(f"{k}:{h[k]}" for k in sorted(keys))
    assert h["authorization"] == hmac.new(BL_SECRET.encode(), text.encode(), hashlib.sha256).hexdigest()
    assert h["x-bili-accesskeyid"] == BL_CID and h["x-bili-signature-version"] == "2.0"
    assert h["access-token"] == BL_AT


# ═══════════════════ ④ 快手 ═══════════════════
def _ks_platform(p: Any, *, endpoint: str = "uploader.test.gifshow.com") -> None:
    p.on("POST", "/openapi/photo/start_upload", 200, {"result": 1, "upload_token": "3xwn3kkerxj6g9n", "endpoint": endpoint})
    p.on("POST", "/api/upload/fragment", 200, {"result": 1, "checksum": "x", "size": 1})
    p.on("POST", "/api/upload/complete", 200, {"result": 1})
    p.on("POST", "/api/upload$", 200, {"result": 1})
    p.on("POST", "/openapi/photo/publish", 200, {"result": 1, "video_info": {"photo_id": "3xwn3kkerxj6g9n", "pending": True}})
    p.on("GET", "/openapi/user_info", 200, {"result": 1, "user_info": {"name": "Acme 快手号", "sex": "M"}})


# ═══════════════════ ⑤ 微信公众号（客户自己的凭证）═══════════════════
def _wx_platform(p: Any) -> None:
    p.on("POST", "/cgi-bin/stable_token", 200, {"access_token": WX_TOKEN, "expires_in": 7200})
    p.on("POST", "/cgi-bin/freepublish/batchget", 200, {"errcode": 0, "total_count": 0, "item_count": 0, "item": []})
    p.on("POST", "/cgi-bin/material/add_material", 200, {"media_id": "MEDIA_ID_0001_abcdef", "url": "http://mmbiz.qpic.cn/x"})
    p.on("POST", "/cgi-bin/draft/add", 200, {"media_id": "DRAFT_MEDIA_0001_abcd"})
    p.on("POST", "/cgi-bin/freepublish/submit", 200, {"errcode": 0, "errmsg": "ok", "publish_id": "2247503051"})
    p.on("POST", "/cgi-bin/freepublish/get", 200, {"publish_id": "2247503051", "publish_status": 0, "article_id": "ART01",
                                                  "article_detail": {"count": 1, "item": [{"idx": 1, "article_url": "https://mp.weixin.qq.com/s/abc"}]}})
    p.on("POST", "/cgi-bin/message/mass/sendall", 200, {"errcode": 0, "errmsg": "send job submission success",
                                                       "msg_id": 1000000001, "msg_data_id": 2247483684})


async def _wx_connect(w: Any) -> None:
    await creds.save(7, "wechat_mp_publish", {"method": "credentials", "relay": False, "label": "AppID wx12…cdef",
                                              "assets": {"app_id": WX_APPID}, "connected_by": "boss@x",
                                              "connected_at": int(time.time()), "scopes": [], "status": "ok"},
                     {"app_secret": WX_SECRET})


# ═══════════════════ ⑥ 企业微信客户朋友圈（半自动）═══════════════════
def _wc_platform(p: Any) -> None:
    p.on("POST", "/cgi-bin/media/upload_attachment", 200, {"errcode": 0, "type": "image", "media_id": "WCMEDIA0001xyz"})
    p.on("POST", "/externalcontact/add_moment_task", 200, {"errcode": 0, "errmsg": "ok", "jobid": "job0001abcd"})
    p.on("GET", "/externalcontact/get_moment_task_result", 200, {
        "errcode": 0, "status": 3, "type": "add_moment_task",
        "result": {"errcode": 0, "moment_id": "mom0001", "invalid_sender_list": {"user_list": ["ghost"]}}})
    p.on("GET", "/externalcontact/get_follow_user_list", 200, {"errcode": 0, "follow_user": ["zhangsan"]})


# ═══════════════════ ⑦ 规则表 / 诊断 / 铁律 / 前端 / 三语 ═══════════════════
def test_规则表_新平台与渠道枚举一致_视频号永远手动_手动不列接口限制() -> None:
    assert list(pr.RULES)[-4:] == ["bilibili", "kuaishou", "wechat_channels", "wecom_moments"]
    assert cs.MANUAL_CHANNELS == frozenset({"douyin", "xiaohongshu", "moments", "wechat_channels"})
    for k in ("bilibili", "kuaishou", "wechat_mp", "wecom_moments"):
        assert pr.RULES[k]["auto_capable"] and k in pa.ensure_adapters(), k
    assert not pr.RULES["wechat_channels"]["auto_capable"] and "wechat_channels" not in pa.ensure_adapters()
    assert cs.CHANNEL_LABELS["wechat_channels"] == "视频号" and cs.CHANNEL_LABELS["bilibili"] == "B站"
    lim = pr.limit
    assert (lim("bilibili", "text_max", part="title"), lim("bilibili", "text_max", part="body"),
            lim("bilibili", "tags_chars"), lim("bilibili", "video_max_mb"), lim("bilibili", "video_max_s")) == (79, 249, 199, 4096, 18000)
    assert (lim("wecom_moments", "photo_max"), lim("wecom_moments", "video_max_s"), lim("wecom_moments", "video_max_mb"),
            lim("wecom_moments", "text_max")) == (9, 30, 10, 2000)
    assert (lim("wechat_mp", "video_max_mb"), lim("wechat_channels", "video_max_s")) == (10, 7200)
    base_d = {"kind": "post", "title": "标题", "body": "正文", "hashtags": [], "media": [], "video": {}, "platform_opts": {}}
    man = pr.platform_view(base_d, "wechat_mp", auto=False)
    assert not man["problems"] and all(not pr.RULES["wechat_mp"]["checks"][c["i"]].get("auto_only") for c in man["checks"]), \
        "没配凭证（手动在后台发）：不拿接口的限制提醒人"
    auto = pr.platform_view(base_d, "wechat_mp", auto=True)
    assert [p["text"] for p in auto["problems"]] == ["微信公众号：至少要有 1 张图片或 1 个视频"]
    assert pr.platform_view(base_d, "wechat_channels", auto=True)["mode"] == "manual"
    assert [p["text"] for p in pr.platform_view({**base_d, "title": ""}, "bilibili", auto=True)["problems"]] == [
        "B站：只能发视频，不能只发文字或图片", "B站：要填写标题", "B站：至少要有 1 个话题"]
    assert pr.platform_view({**base_d, "title": "", "body": ""}, "kuaishou", auto=True)["problems"][-1]["text"] == \
        "快手：要写一段文字（标题、正文或话题）"
    assert all(c.get("src", "").startswith("https://") for k in ("bilibili", "kuaishou", "wechat_channels", "wecom_moments", "wechat_mp")
               for c in pr.RULES[k]["checks"])
    assert '"auto_only": true' in (FE / "platformRules.gen.ts").read_text(encoding="utf-8")


def test_诊断码表_各平台错误码翻成确定类别() -> None:
    bk, kk, wk, ck = diagnose.bilibili_kind, diagnose.kuaishou_kind, diagnose.wechat_kind, diagnose.wecom_kind
    assert [bk(200, {"code": c}) for c in (127001, 127011, 127007, 127009, 123036, 123015, 123024, 123030, 123009, 123050, 4010)] == [
        "token_invalid", "permission_missing", "app_not_approved", "rate_limited", "quota_exceeded", "duplicate",
        "content_rejected", "text_too_long", "bl_options", "account_restricted", "platform_error"]
    assert bk(0, {}) == "network" and bk(500, {}) == "platform_error"
    assert kk(200, {"result": 100100402}) == "ks_limited" and kk(200, {"result": 100120002}) == "media_invalid"
    assert kk(200, {"result": 0, "error_msg": "refreshToken.discarded"}) == "token_invalid"
    assert kk(200, {"result": 0, "error": "ACCESS_DENIED"}) == "permission_missing"
    assert [wk(200, {"errcode": c}) for c in (40001, 40164, 40125, 48001, 45028, 45062, 40007, 53503, -1)] == [
        "token_invalid", "wx_ip_whitelist", "wx_bad_credentials", "wx_unverified", "quota_exceeded", "wx_unverified",
        "media_invalid", "content_rejected", "platform_error"]
    assert [ck(200, {"errcode": c}) for c in (42001, 60020, 48002, 45009)] == ["token_invalid", "wecom_ip", "wecom_no_contact", "rate_limited"]
    assert ck(200, {"errcode": 40058, "errmsg": "invalid attachments msgtype"}) == "mixed_media"
    d = diagnose.publish_diagnose("bilibili", "submit", 200, {"code": 123015, "message": "新增稿件同一个标题短时间内不能重复提交"})
    assert d["kind"] == "duplicate" and d["code"] == "123015" and d["platform"] == "bilibili"
    assert not diagnose.publish_rejected("publishing_pending") and diagnose.publish_rejected("bl_options")
    for k in ("text_missing", "video_required", "bl_options", "ks_limited", "wx_bad_credentials", "wx_ip_whitelist",
              "wx_unverified", "wx_video_needs_mass", "wecom_no_contact", "wecom_ip", "moment_task_sent", "publishing_pending"):
        assert k in diagnose.PUBLISH_KINDS and "中央" not in "".join(diagnose.KINDS[k][:2]), k


def _read(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


def _seg(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def test_前端_发布渠道卡与向导_B站快手官方授权_公众号凭证表单_企业微信设置() -> None:
    rep = _read("systemReport.ts")
    assert '"bilibili", "kuaishou", "wechat_mp", "wecom_moments"] as const;' in rep
    cw = _read("ChannelConnect.tsx")
    assert '<Btn kind="bilibili" full onClick={startMeta} disabled={!avail || busy}>' in cw and 't("用 B站继续")' in cw
    assert '<Btn kind="kuaishou" full onClick={startMeta} disabled={!avail || busy}>' in cw and 't("用快手继续")' in cw
    assert 'const FORM_KEYS = new Set(["wechat_mp", "wecom_moments"]);' in cw
    assert "const isMeta = pub ? !isForm : ch !== \"telegram\";" in cw
    assert '<input type="password" value={appSecret}' in cw and "setAppSecret(\"\");" in cw, "AppSecret 提交后不留在页面上"
    assert "ops.saveCreds(appId.trim(), appSecret.trim())" in cw and "ops.saveMoments(splitList(mUsers), splitList(mTags))" in cw
    api = _read("api.ts")
    for ep in ('"/api/dashboard/channels/publish/wechat_mp/credentials"', '"/api/dashboard/channels/publish/wecom_moments/settings"',
               "/bilibili/info`"):
        assert ep in api, ep
    assert "bilibili_consent: boolean;" in _read("api-types.gen.ts"), "OpenAPI 类型已随后端再生成"
    for k in ("bilibili", "kuaishou", "wechat_mp", "wecom_moments"):
        assert f"  {k}: <" in _read("SysUI.tsx"), k
