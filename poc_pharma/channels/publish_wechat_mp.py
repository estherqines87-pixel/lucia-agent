"""微信公众号官方接口自动发布（公众号从「永远手动」升级）。

与 Meta / TikTok / B站 / 快手不同：**用的是客户自己公众号的开发者凭证**（AppID / AppSecret 属于客户），只存客户机
（creds 发布表 chanpub:*·field_crypto 加密·没配加密密钥拒存），**不经中央、中央也拿不到**。客户没配 = 这个平台照旧素材包手动发。

官方口径（读原文·链接见文件末尾）：
- 2025 年 7 月起，发布 / 群发接口只给**企业主体、已认证**的公众号（个人和未认证账号回收）——没权限的错误码翻成人话；
- 取调用凭证用 stable_token（POST·密钥在请求体·与客户别的系统用 getAccessToken 拿的凭证「完全隔离，互不影响」）；
  **调用方 IP 要在公众号的 IP 白名单里**（40164）——连接时自检、失败给人话与去哪里加；
- 草稿只有两种：图文 news（正文 HTML·图片要先传图文图片）和图片消息 newspic（1～20 张永久图片素材 + 纯文本）——
  我们发的是社交帖，**图片帖一律发图片消息**（第一张是封面）；
- 视频：草稿里放不进接口上传的视频 → 只能传永久视频素材（≤10MB·MP4）再「群发」mpvideo；
- 两种发法（每帖设置 mass_send·默认关）：关 = draft/add → freepublish/submit（只发布到主页、不推送）→ freepublish/get 查结果；
  开 = 群发给全部关注者 message/mass/sendall（订阅号每天 1 次·服务号每位关注者每月 4 条·带 clientmsgid 防重复——
  官方：24 小时内同一 clientmsgid 已有群发记录会拒绝并回已有的 msg_id）。视频只能群发，没开群发 = 留给人在公众号后台手动发。
**绝不绕过审批**：只有老板在预览里确认过、内容指纹没变、正在发布中的草稿会走到这里；发布安全闸再过一遍；提交发布 / 群发那一步
不自动重试（没回应 = 结果未知，请人到公众号后台核对）；访问凭证只放网址参数（官方要求）、网址不打日志、不进结果。
传上去的永久素材会留在公众号素材库（官方没有「临时」的图片消息素材）。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from poc_pharma.channels import base, creds, diagnose
from poc_pharma.channels import publish_cn as cn
from poc_pharma.channels import publish_meta as pm
from poc_pharma.shared import platform_rules

PLATFORM = "wechat_mp"
CRED = "wechat_mp_publish"
API = "https://api.weixin.qq.com/cgi-bin"
IMG_MAX = 10 * 1024 * 1024              # 永久图片素材 10MB（bmp/png/jpeg/jpg/gif）
VIDEO_MAX = 10 * 1024 * 1024            # 永久视频素材 10MB、MP4
POLL_WAITS: tuple[float, ...] = (3, 5, 10, 10, 15, 15, 30, 30, 30, 60, 60)    # ≈4.5 分钟
RETRY_WAITS: tuple[float, ...] = (2, 6)
APPID_RE = re.compile(r"^wx[0-9a-f]{16}$")
SECRET_RE = re.compile(r"^[0-9a-f]{32}$")
_MEDIA_ID = re.compile(r"^[A-Za-z0-9_-]{8,256}$")
_TOK: dict[tuple[int, str], tuple[str, float]] = {}       # 调用凭证只放本进程内存（不落盘·不进 Redis）

MSG: dict[str, str] = {
    "note_published": "已发布到公众号主页（没有推送给关注者）",
    "note_mass": "已提交群发：开启了「群发保护」的账号要管理员在 30 分钟内确认，否则这次群发失败",
    "note_original_fail": "公众号的原创声明没有通过",
    "note_audit_fail": "公众号平台审核没有通过",
    "note_regular_fail": "公众号发布失败（常规失败）",
    "note_deleted": "发布成功后文章被删除或封禁",
    "publishing": "公众号还在处理这次发布，结果暂未确认：请过一会儿到公众号后台「发表记录」核对",
    "chk_cred": "开发者凭证有效",
    "chk_publish": "接口发布权限",
}


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def mask_appid(app_id: str) -> str:
    return f"{app_id[:4]}…{app_id[-4:]}" if len(app_id) > 8 else app_id


# ── HTTP（官方：access_token 放网址参数·网址不打日志）──────────────────────────────────
async def _req(method: str, path: str, *, params: dict[str, Any] | None = None, json_body: Any = None,
               files: dict[str, Any] | None = None, data: dict[str, Any] | None = None,
               timeout: float = 30.0) -> tuple[int, dict[str, Any]]:
    try:
        async with base.http_client(timeout=timeout) as c:
            if json_body is not None:     # 中文原样发（官方：标题不要 \\uXXXX 转义）
                raw = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
                r = await c.request(method, f"{API}/{path}", params=params, content=raw,
                                    headers={"Content-Type": "application/json; charset=utf-8"})
            else:
                r = await c.request(method, f"{API}/{path}", params=params, files=files, data=data)
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名
        print(f"[publish] 公众号请求失败: {type(exc).__name__}")
        return 0, {}


def wx_ok(st: int, d: dict[str, Any]) -> bool:
    return st == 200 and int(d.get("errcode") or 0) == 0


async def stable_token(app_id: str, secret: str, *, force: bool = False) -> tuple[int, dict[str, Any]]:
    """官方 stable_token（POST·AppSecret 在请求体里）。"""
    body: dict[str, Any] = {"grant_type": "client_credential", "appid": app_id, "secret": secret}
    if force:
        body["force_refresh"] = True
    return await _req("POST", "stable_token", json_body=body)


async def connection(eid: int) -> tuple[dict[str, Any], str, str] | None:
    """(连接记录, AppID, AppSecret)；没配 / 解不开 / 多企业共享部署 → None。"""
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return None
    rec = await creds.load(int(eid), CRED)
    sec = (rec or {}).get("secrets") or {}
    app_id = str(((rec or {}).get("assets") or {}).get("app_id") or "")
    if not rec or not sec.get("app_secret") or not APPID_RE.match(app_id):
        return None
    return rec, app_id, str(sec["app_secret"])


async def connection_public(eid: int) -> dict[str, Any] | None:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return None
    return (await creds.load_all_publish_public(int(eid))).get(CRED)


async def access_token(eid: int, *, fresh: bool = False) -> tuple[str, dict[str, Any] | None]:
    """→ (调用凭证, 失败诊断)。本进程内存缓存到期前 5 分钟（官方：普通模式下平台会提前 5 分钟更新）。"""
    conn = await connection(eid)
    if conn is None:
        return "", None
    _rec, app_id, secret = conn
    k = (int(eid), app_id)
    hit = _TOK.get(k)
    if hit and not fresh and hit[1] > time.time():
        return hit[0], None
    st, d = await stable_token(app_id, secret, force=False)
    tok = str(d.get("access_token") or "")
    if not wx_ok(st, d) or not tok:
        _TOK.pop(k, None)
        return "", await diagnose.cn_diagnose(PLATFORM, "token", st, d)
    try:
        ttl = max(60, int(d.get("expires_in") or 7200) - 300)
    except (TypeError, ValueError):
        ttl = 6900
    _TOK[k] = (tok, time.time() + ttl)
    return tok, None


async def _api(eid: int, step: str, method: str, path: str, *, publish: bool = False, attempts: int = 3,
               params: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    """一次业务调用（自动带调用凭证）。凭证过期（40001/42001）→ 换一张再试一次（发布那一步也可以：凭证无效时平台没有受理）。
    发布那一步其它失败绝不重试：没回应 / 平台故障 / 认不出的错误 = 结果未知。"""
    n = 1 if publish else max(1, attempts)
    refreshed = False
    i = 0
    while i < n:
        token, diag = await access_token(eid, fresh=refreshed)
        if not token:
            raise pm.PublishFailedError(diag or diagnose.publish_diagnose(PLATFORM, step, reason="token_invalid"))
        st, b = await _req(method, path, params={**(params or {}), "access_token": token}, **kw)
        if wx_ok(st, b):
            return b
        if publish and st == 200 and b.get("errcode") == 45065 and b.get("msg_id"):
            return b             # 群发：同一个 clientmsgid 24 小时内已经群发过 → 官方回已有的 msg_id（就是这一条·不重发）
        kind = diagnose.wechat_kind(st, b)
        if kind == "token_invalid" and not refreshed:
            refreshed = True
            continue
        if publish:
            if st == 0 or st >= 500 or not diagnose.publish_rejected(kind):
                raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="result_unknown"),
                                            ambiguous=True)
            raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, st, b))
        if kind in ("network", "rate_limited", "platform_error") and i + 1 < n:
            await _sleep(RETRY_WAITS[min(i, len(RETRY_WAITS) - 1)])
            i += 1
            continue
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, st, b))
    raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="network"))


async def selftest(eid: int) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """连通自检：开发者凭证能换到调用凭证（含 IP 白名单）/ 有接口发布权限（发表记录能查 = 企业已认证号）。"""
    from poc_pharma.channels import connect
    checks: list[dict[str, Any]] = []
    token, diag = await access_token(eid, fresh=True)
    checks.append(connect._check("token", MSG["chk_cred"], bool(token)))
    if not token:
        return checks, diag or await diagnose.cn_diagnose(PLATFORM, "token", reason="wx_bad_credentials")
    st, d = await _req("POST", "freepublish/batchget", params={"access_token": token},
                       json_body={"offset": 0, "count": 1, "no_content": 1})
    ok = wx_ok(st, d)
    checks.append(connect._check("tasks", MSG["chk_publish"], ok))
    return checks, None if ok else await diagnose.cn_diagnose(PLATFORM, "permission", st, d)


# ── 素材 ─────────────────────────────────────────────────────────────────
def _prep_image_sync(src: Path) -> Path:
    """永久图片素材：一律从像素重建后再传（精确 GPS / 机型 / 拍摄时间 / 注释不出系统）。JPEG/PNG 且 ≤10MB → 同格式重建（分辨
    率不变·JPEG 质量 95）；否则转成 JPEG（转正方向、去透明、长边 ≤4096、压到 10MB 内）。读不了 / 压不进 → ValueError。"""
    from PIL import Image

    from poc_pharma.shared import image_privacy as ip
    digest = ip.digest10(src)
    try:
        with Image.open(src) as im:
            fmt = str(im.format or "").upper()
            if fmt in ("JPEG", "PNG") and src.stat().st_size <= IMG_MAX and not getattr(im, "is_animated", False):
                dest = src.parent / f"pub_{digest}_wx.{ip.EXT[fmt]}"
                if ip.save_clean(im, dest, fmt, max_bytes=IMG_MAX):
                    return dest
                dest.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001 坏图
        raise ValueError("bad image") from exc
    dest = src.parent / f"pub_{digest}_wx.jpg"
    if not cn._to_jpeg_sync(src, dest, IMG_MAX, 4096):
        raise ValueError("too large")
    return dest


async def _prep_image(draft: dict[str, Any], src: Path) -> Path:
    """转码 / 重建后的文件登记进草稿（results.pub_files），读取端点才认它。"""
    try:
        dest = await asyncio.to_thread(_prep_image_sync, src)
    except Exception:  # noqa: BLE001 坏图 / 压不进 10MB
        raise cn.gate_fail(PLATFORM, "media", "media_invalid") from None
    await cn.register_pub_file(draft, dest.name)
    return dest


async def _add_material(eid: int, kind: str, p: Path, mime: str, *, title: str = "", intro: str = "") -> str:
    files = {"media": (p.name, p.read_bytes(), mime)}
    data = {"description": json.dumps({"title": title[:64], "introduction": intro[:120]}, ensure_ascii=False)} \
        if kind == "video" else None
    d = await _api(eid, f"material_{kind}", "POST", "material/add_material", params={"type": kind}, files=files,
                   data=data, timeout=300.0)
    mid = str(d.get("media_id") or "")
    if not _MEDIA_ID.match(mid):
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, f"material_{kind}", 200, {"errcode": 40007}))
    return mid


def newspic_text(draft: dict[str, Any]) -> str:
    """图片消息的正文：纯文本（官方「图片消息则仅支持纯文本」）= 正文 + 话题。"""
    return platform_rules.part_text(draft, "body_tags")


# ── 发布 ─────────────────────────────────────────────────────────────────
def run_key(draft: dict[str, Any]) -> str:
    return cn.run_key("pubwx", PLATFORM, draft)


async def done_record(draft: dict[str, Any]) -> dict[str, Any] | None:
    return await cn.done_record(run_key(draft))


async def publish(draft: dict[str, Any]) -> dict[str, Any]:
    """发一条到公众号。返回 {ok, post_id, link, at, note} / {ok:False, manual:True, …} / {ok:False, error, …}。绝不抛。"""
    try:
        return await _publish(draft)
    except pm.PublishFailedError as f:
        return cn.fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] wechat_mp 发布异常: {type(exc).__name__}")
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="other"))


async def _poll_publish(eid: int, publish_id: str) -> tuple[str, dict[str, Any]]:
    """查发布结果到有定论：complete / failed（带状态码）/ unknown（≈4.5 分钟还在发布中或一直查不到）。"""
    for wait in (0.0, *POLL_WAITS):
        if wait:
            await _sleep(wait)
        try:
            d = await _api(eid, "publish_status", "POST", "freepublish/get", attempts=1,
                           json_body={"publish_id": publish_id})
        except pm.PublishFailedError:
            continue
        s = d.get("publish_status")
        if s == 0:
            return "complete", d
        if isinstance(s, int) and s >= 2:
            return "failed", d
    return "unknown", {}


async def _publish(draft: dict[str, Any]) -> dict[str, Any]:
    eid = int(draft["eid"])
    if await connection(eid) is None:
        return cn.manual(PLATFORM, "not_connected")                  # 客户没配公众号凭证：素材包手动发
    rep = await pm.recheck(draft)
    if not rep.get("ok"):
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "guard", reason="guard_blocked"))
    if not rep.get("auto_publish_ok"):
        return cn.manual(PLATFORM, "review_pending")
    mass = bool(platform_rules.draft_options(draft, PLATFORM).get("mass_send"))
    f = platform_rules.facts(draft, PLATFORM)
    if f["videos"] and not mass:
        return cn.manual(PLATFORM, "wx_video_needs_mass")             # 视频只能群发：没开群发 = 留给人在后台手动发
    key = run_key(draft)
    done = await cn.done_record(key)
    if done:
        return {"ok": True, "dedup": True, **done}
    pending = await base.kv_get(f"{key}:pub")
    if pending:          # 上次已提交发布、没等到定论：这次只查结果（只读·绝不再提交·不用等占位过期）
        try:
            return await _settle(eid, key, draft, pending)
        except Exception as exc:  # noqa: BLE001
            print(f"[publish] wechat_mp 查发布结果异常: {type(exc).__name__}")
            return cn.fail(diagnose.publish_diagnose(PLATFORM, "publish_status", reason="publishing_pending"))
    if not await pm._claim(f"{key}:run"):
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "gate", reason="in_progress"))
    sent = False
    try:
        title = str(draft.get("title") or "").strip()
        items = pm.media_items(draft, PLATFORM)
        cn.rule_gate(PLATFORM, draft, items)                           # 标题必填 ≤32·要有图或视频·不混发·视频 MP4 ≤10MB
        clientmsgid = key.split(":", 1)[1].replace(":", "")[:32]      # 同一份内容同一个群发编号（官方 24 小时内去重）
        if f["videos"]:
            vid = items[0]
            mid = await _add_material(eid, "video", vid["path"], "video/mp4", title=title,
                                      intro=str(draft.get("body") or "").strip())
            sent = True
            d = await _api(eid, "mass_send", "POST", "message/mass/sendall", publish=True, json_body={
                "filter": {"is_to_all": True}, "mpvideo": {"media_id": mid}, "msgtype": "mpvideo",
                "send_ignore_reprint": 0, "clientmsgid": clientmsgid})
            return await _done(eid, key, draft, str(d.get("msg_id") or ""), "", MSG["note_mass"])
        ids: list[str] = []
        for it in items:
            p = await _prep_image(draft, it["path"])
            ids.append(await _add_material(eid, "image", p, "image/png" if p.suffix.lower() == ".png" else "image/jpeg"))
        art = {"article_type": "newspic", "title": title, "content": newspic_text(draft), "need_open_comment": 0,
               "image_info": {"image_list": [{"image_media_id": m} for m in ids]}}
        dd = await _api(eid, "draft", "POST", "draft/add", json_body={"articles": [art]})
        draft_id = str(dd.get("media_id") or "")
        if not _MEDIA_ID.match(draft_id):
            raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "draft", 200, dd))
        sent = True
        if mass:
            d = await _api(eid, "mass_send", "POST", "message/mass/sendall", publish=True, json_body={
                "filter": {"is_to_all": True}, "mpnews": {"media_id": draft_id}, "msgtype": "mpnews",
                "send_ignore_reprint": 0, "clientmsgid": clientmsgid})
            return await _done(eid, key, draft, str(d.get("msg_id") or ""), "", MSG["note_mass"])
        d = await _api(eid, "publish", "POST", "freepublish/submit", publish=True, json_body={"media_id": draft_id})
        publish_id = str(d.get("publish_id") or "")
        if not publish_id:
            raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "publish", reason="result_unknown"),
                                        ambiguous=True)
        await base.kv_set(f"{key}:pub", publish_id, cn.DONE_TTL)          # 先记下：之后只查结果、绝不再提交
        return await _settle(eid, key, draft, publish_id)
    except pm.PublishFailedError as f:
        if not f.ambiguous:
            await pm._unclaim(f"{key}:run")
        cn.log("content_auto_publish_failed", platform=PLATFORM, draft=int(draft["id"]), kind=f.diag.get("kind"))
        return cn.fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        if not sent:
            await pm._unclaim(f"{key}:run")
        print(f"[publish] wechat_mp 发布异常: {type(exc).__name__}")
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="result_unknown" if sent else "other"))


async def _done(eid: int, key: str, draft: dict[str, Any], post_id: str, link: str, note: str) -> dict[str, Any]:
    res = {"post_id": post_id, "link": link, "at": cn.now_iso(), "platform": PLATFORM, "note": note}
    await cn.save_done(key, res)
    await pm._unclaim(f"{key}:run")
    cn.log("content_auto_published", platform=PLATFORM, draft=int(draft["id"]), eid=eid)
    return {"ok": True, **res}


_FAIL_NOTE = {2: "note_original_fail", 3: "note_regular_fail", 4: "note_audit_fail", 5: "note_deleted", 6: "note_deleted"}


async def _settle(eid: int, key: str, draft: dict[str, Any], publish_id: str) -> dict[str, Any]:
    state, d = await _poll_publish(eid, publish_id)
    if state == "complete":
        items = ((d.get("article_detail") or {}).get("item") or []) if isinstance(d.get("article_detail"), dict) else []
        url = str((items[0] or {}).get("article_url") or "") if items and isinstance(items[0], dict) else ""
        return await _done(eid, key, draft, str(d.get("article_id") or publish_id),
                           url if url.startswith(("https://", "http://")) else "", MSG["note_published"])
    if state == "failed":                                         # 平台明确说没发成：可以改好后重新提交
        r = await base.redis()
        await r.delete(f"{key}:pub")
        await pm._unclaim(f"{key}:run")
        diag = dict(diagnose.publish_diagnose(PLATFORM, "publish_status", reason="content_rejected"))
        diag["note"] = MSG[_FAIL_NOTE.get(int(d.get("publish_status") or 3), "note_regular_fail")]
        return cn.fail(diag)
    diag = dict(diagnose.publish_diagnose(PLATFORM, "publish_status", reason="publishing_pending"))
    diag["note"] = MSG["publishing"]
    return cn.fail(diag)                                           # 还在处理 = 结果未定：占位保留（6 小时内不再提交）


async def publish_wechat_mp(draft: dict[str, Any]) -> dict[str, Any]:
    return await publish(draft)


ADAPTER_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {"wechat_mp": publish_wechat_mp}
DONE_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {"wechat_mp": done_record}

# 官方依据（微信开发文档·服务号/公众号·读原文）：
# - 获取稳定版接口调用凭据 stable_token https://developers.weixin.qq.com/doc/service/api/base/api_getstableaccesstoken
# - 新增草稿 draft/add（article_type news/newspic·title ≤32·image_info 1～20 张永久图片·图片消息正文只支持纯文本）
#   https://developers.weixin.qq.com/doc/service/api/draftbox/draftmanage/api_draft_add
# - 发布草稿 freepublish/submit（2025 年 7 月起只给企业主体已认证账号）https://developers.weixin.qq.com/doc/service/api/public/api_freepublish_submit
# - 发布状态 freepublish/get（publish_status 0 成功 / 1 发布中 / 2 原创失败 / 3 常规失败 / 4 审核不通过 / 5、6 成功后被删或封禁）
#   https://developers.weixin.qq.com/doc/service/api/public/api_freepublish_get
# - 新增永久素材 material/add_material（图片 10MB bmp/png/jpeg/jpg/gif·视频 10MB MP4 带 description）
#   https://developers.weixin.qq.com/doc/service/api/material/permanent/api_addmaterial
# - 根据标签群发 message/mass/sendall（mpnews/mpvideo·is_to_all·clientmsgid 24 小时去重·群发保护 30 分钟确认·
#   认证公众号每天 1 次·45028 用完·45062 已接广告不支持接口群发）https://developers.weixin.qq.com/doc/service/api/notify/message/api_sendall
# - 发布能力说明（2025-07 回收个人与未认证账号）https://developers.weixin.qq.com/doc/service/guide/product/publish.html
