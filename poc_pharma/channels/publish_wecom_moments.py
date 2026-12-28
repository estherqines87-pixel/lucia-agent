"""企业微信客户朋友圈（半自动）。

publish_approval 批准执行时调这里。与别家「直接发出」不同：官方接口只**建发表任务**，企业微信把任务推给成员，
**成员在企业微信里确认后才发到客户朋友圈**。所以成功的结果按「待手动」记（state=manual·kind=moment_task_sent）：
任务已推给成员 → 成员确认发表后，回内容中心点「标记已发布」（素材包照常能下载）。

前提：本机已接入企业微信（WECOM_CORP_ID / WECOM_APP_SECRET），老板在「系统状态 → 发布渠道」里打开了「用企业微信发客户朋友圈」
（可选：只推给哪些成员 / 只给哪些客户标签可见）。没打开 = 不调平台、留给成员在企业微信 App 里手动发。
**绝不绕过审批**：老板在预览里确认过、内容指纹没变、正在发布中的草稿才会走到这里；发布安全闸再过一遍；按规则表再查一遍
（图片 ≤9 / 或 1 个视频 ≤30 秒 ≤10MB MP4 / 三选一·文字 ≤2000）；建任务那一步不自动重试（没回应 = 结果未知，请人到企业微信
「客户朋友圈」里核对）；同一份内容建过任务就不再建（幂等）。
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from poc_pharma.channels import base, creds, diagnose
from poc_pharma.channels import publish_cn as cn
from poc_pharma.channels import publish_meta as pm
from poc_pharma.wecom import moments as wm

PLATFORM = "wecom_moments"
CRED = "wecom_moments_publish"
IMG_MAX = 10 * 1024 * 1024
IMG_SHORT_MAX = 1080                   # 官方：图片「长边不超过10800像素，短边不超过1080像素」
POLL_WAITS: tuple[float, ...] = (1, 2, 3, 5, 5, 10, 10, 15)
USERID_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
TAGID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_JOB = re.compile(r"^[A-Za-z0-9_.:~+/=-]{4,64}$")

MSG: dict[str, str] = {
    "no_token": "企业微信应用暂时取不到调用凭证：请检查本机的企业微信接入设置",
    "invalid_senders": "有 {n} 位指定的成员不在本应用的可见范围里，没有收到这条任务",
}


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def settings(eid: int) -> dict[str, Any] | None:
    """老板打开了「用企业微信发客户朋友圈」的设置（不含机密·没打开 / 多企业共享部署 → None）。"""
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return None
    return (await creds.load_all_publish_public(int(eid))).get(CRED)


def visible_range(assets: dict[str, Any]) -> dict[str, Any]:
    """发表范围（官方 visible_range）：指定成员 → sender_list.user_list；指定客户标签 → external_contact_list.tag_list；
    都没指定 → 不带（官方：执行者为应用可见范围内所有成员，客户朋友圈对其客户公开）。"""
    users = [u for u in assets.get("sender_userids") or [] if USERID_RE.match(str(u))][:1000]
    tags = [t for t in assets.get("tag_ids") or [] if TAGID_RE.match(str(t))][:100]
    out: dict[str, Any] = {}
    if users:
        out["sender_list"] = {"user_list": users}
    if tags:
        out["external_contact_list"] = {"tag_list": tags}
    return out


def _prep_image_sync(src: Path, dest: Path) -> bool:
    """转成 JPEG：短边 ≤1080、长边 ≤10800、≤10MB（官方附件要求）。从像素重建——原图的 EXIF / GPS / XMP / 注释不跟过来，只带回
    色彩配置。"""
    from PIL import Image

    from poc_pharma.shared import image_privacy as ip
    try:
        with Image.open(src) as im:
            icc = ip.icc_of(im)
            img = ip.rebuild(im, flatten=True)
    except Exception:  # noqa: BLE001
        return False
    w, h = img.size
    scale = min(1.0, IMG_SHORT_MAX / max(1, min(w, h)), 10800 / max(1, max(w, h)))
    if scale < 1.0:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
    return ip.save_jpeg(img, dest, quality=90, max_bytes=IMG_MAX, icc=icc)


def _uploader(path: Path, media_type: str, mime: str) -> Callable[[str], Awaitable[tuple[int, dict[str, Any]]]]:
    """把「传这一个附件」包成只差凭证的调用（凭证失效换新凭证时原样再调一次）。"""
    async def run(tok: str) -> tuple[int, dict[str, Any]]:
        return await wm.upload_attachment(tok, path, media_type, mime)
    return run


async def _call(step: str, fn: Callable[[str], Awaitable[tuple[int, dict[str, Any]]]], *,
                publish: bool = False) -> dict[str, Any]:
    """一次企业微信调用（自动带凭证；凭证失效换一张再试一次）。建任务那一步其它失败绝不重试。"""
    for attempt in range(2):
        tok = await wm.token()
        if not tok:
            d = dict(diagnose.publish_diagnose(PLATFORM, step, reason="other"))
            d["note"] = MSG["no_token"]
            raise pm.PublishFailedError(d)
        st, b = await fn(tok)
        if st == 200 and int(b.get("errcode") or 0) == 0:
            return b
        kind = diagnose.wecom_kind(st, b)
        if kind == "token_invalid" and attempt == 0:
            wm.drop_token()
            continue
        if publish and (st == 0 or st >= 500 or not diagnose.publish_rejected(kind)):
            raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="result_unknown"),
                                        ambiguous=True)
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, st, b))
    raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="token_invalid"))


async def selftest(eid: int) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """连通自检：本机接入了企业微信 / 能换到调用凭证 / 本应用有客户联系的接口权限。"""
    from poc_pharma.channels import connect, publish_connect
    checks: list[dict[str, Any]] = []
    on = wm.configured()
    checks.append(connect._check("wecom", publish_connect.MSG["chk_wecom"], on))
    if not on:
        return checks, await diagnose.cn_diagnose(PLATFORM, "wecom", reason="not_connected")
    tok = await wm.token()
    checks.append(connect._check("token", publish_connect.MSG["chk_wecom_token"], bool(tok)))
    if not tok:
        return checks, await diagnose.cn_diagnose(PLATFORM, "token", reason="network")
    st, d = await wm.follow_users(tok)
    ok = st == 200 and int(d.get("errcode") or 0) == 0
    checks.append(connect._check("tasks", publish_connect.MSG["chk_contact"], ok))
    return checks, None if ok else await diagnose.cn_diagnose(PLATFORM, "permission", st, d)


def run_key(draft: dict[str, Any]) -> str:
    return cn.run_key("pubwm", PLATFORM, draft)


async def done_record(draft: dict[str, Any]) -> dict[str, Any] | None:
    return await cn.done_record(run_key(draft))


def _task_result(post_id: str, note: str = "") -> dict[str, Any]:
    title, nxt, _a = diagnose.KINDS["moment_task_sent"]
    return {"ok": False, "manual": True, "kind": "moment_task_sent", "error": title, "next": nxt,
            "post_id": post_id, "at": cn.now_iso(), "platform": PLATFORM, **({"note": note} if note else {})}


async def publish(draft: dict[str, Any]) -> dict[str, Any]:
    """建一条客户朋友圈发表任务。成功 = {ok:False, manual:True, kind:moment_task_sent, post_id}（等成员确认）；
    没打开 / 没接入 = {ok:False, manual:True, kind:not_connected}（没调平台）；失败 = {ok:False, error, …}。绝不抛。"""
    try:
        return await _publish(draft)
    except pm.PublishFailedError as f:
        return cn.fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] wecom_moments 发布异常: {type(exc).__name__}")
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="other"))


async def _publish(draft: dict[str, Any]) -> dict[str, Any]:
    eid = int(draft["eid"])
    st = await settings(eid)
    if st is None or not wm.configured():
        return cn.manual(PLATFORM, "not_connected")                  # 没打开 / 本机没接企业微信：成员在 App 里手动发
    rep = await pm.recheck(draft)
    if not rep.get("ok"):
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "guard", reason="guard_blocked"))
    if not rep.get("auto_publish_ok"):
        return cn.manual(PLATFORM, "review_pending")
    key = run_key(draft)
    done = await cn.done_record(key)
    if done:
        return {**done, "dedup": True}
    if not await pm._claim(f"{key}:run"):
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "gate", reason="in_progress"))
    sent = False
    try:
        items = pm.media_items(draft, PLATFORM)
        cn.rule_gate(PLATFORM, draft, items)                          # ≤9 图 / 或 1 个 ≤30 秒 ≤10MB MP4 视频·≤2000 字
        atts: list[dict[str, Any]] = []
        for it in items:
            if it["kind"] == "image":
                p: Path = it["path"].parent / f"pub_{it['path'].stem[-10:]}_wm.jpg"
                if not await asyncio.to_thread(_prep_image_sync, it["path"], p):
                    raise cn.gate_fail(PLATFORM, "media", "media_invalid")
                await cn.register_pub_file(draft, p.name)
                b = await _call("upload", _uploader(p, "image", "image/jpeg"))
                atts.append({"msgtype": "image", "image": {"media_id": str(b.get("media_id") or "")}})
            else:
                vp: Path = it["path"]
                b = await _call("upload", _uploader(vp, "video", "video/mp4"))
                atts.append({"msgtype": "video", "video": {"media_id": str(b.get("media_id") or "")}})
        body: dict[str, Any] = {}
        text = pm.caption(draft)
        if text:
            body["text"] = {"content": text}
        if atts:
            body["attachments"] = atts
        vr = visible_range(dict(st.get("assets") or {}))
        if vr:
            body["visible_range"] = vr
        sent = True
        job = await base.kv_get(f"{key}:job")
        if not job:
            r = await _call("task", lambda t: wm.add_moment_task(t, body), publish=True)
            job = str(r.get("jobid") or "")
            if not _JOB.match(job):
                raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "task", reason="result_unknown"),
                                            ambiguous=True)
            await base.kv_set(f"{key}:job", job, cn.DONE_TTL)          # 先记下：之后只查结果、绝不再建
        res = await _wait_job(job)
        if res is None:                                               # 一直没查到结果：任务大概率已建，按结果未知（不再建）
            raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "task_result", reason="result_unknown"),
                                        ambiguous=True)
        rerr = int(res.get("errcode") or 0)
        if rerr != 0:                                                 # 平台说任务没建成：可以改好后重新提交
            r2 = await base.redis()
            await r2.delete(f"{key}:job")
            await pm._unclaim(f"{key}:run")
            return cn.fail(diagnose.publish_diagnose(PLATFORM, "task_result", 200, res))
        bad = res.get("invalid_sender_list") if isinstance(res.get("invalid_sender_list"), dict) else {}
        n_bad = len((bad or {}).get("user_list") or []) + len((bad or {}).get("department_list") or [])
        out = _task_result(str(res.get("moment_id") or ""),
                           MSG["invalid_senders"].replace("{n}", str(n_bad)) if n_bad else "")
        await cn.save_done(key, {**{k: v for k, v in out.items() if k != "ok"}, "state": "manual"})
        await pm._unclaim(f"{key}:run")
        cn.log("content_moment_task_created", platform=PLATFORM, draft=int(draft["id"]), eid=eid)
        return out
    except pm.PublishFailedError as f:
        if not f.ambiguous:
            await pm._unclaim(f"{key}:run")
        cn.log("content_auto_publish_failed", platform=PLATFORM, draft=int(draft["id"]), kind=f.diag.get("kind"))
        return cn.fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        if not sent:
            await pm._unclaim(f"{key}:run")
        print(f"[publish] wecom_moments 发布异常: {type(exc).__name__}")
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="result_unknown" if sent else "other"))


async def _wait_job(job: str) -> dict[str, Any] | None:
    """查任务创建结果到完成（status 3）→ result；一直没完成 / 查不到 → None。"""
    for wait in (0.0, *POLL_WAITS):
        if wait:
            await _sleep(wait)
        tok = await wm.token()
        if not tok:
            continue
        st, d = await wm.moment_task_result(tok, job)
        if st != 200 or int(d.get("errcode") or 0) != 0:
            continue
        if d.get("status") == 3 and isinstance(d.get("result"), dict):
            return dict(d["result"])
    return None


async def publish_wecom_moments(draft: dict[str, Any]) -> dict[str, Any]:
    return await publish(draft)


ADAPTER_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {
    "wecom_moments": publish_wecom_moments}
DONE_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {"wecom_moments": done_record}

# 官方依据（企业微信开发者中心·读原文）：
# - 企业发表内容到客户的朋友圈（add_moment_task / get_moment_task_result·visible_range·9 图或 1 视频或 1 链接三选一·
#   视频 ≤30 秒 ≤10MB·文字 ≤2000 字·每月 10 万次·每分钟 10 次·「由成员确认后发表」）https://developer.work.weixin.qq.com/document/path/95094
# - 客户朋友圈概述（企业发表 = 企业统一创建、成员确认后发表）https://developer.work.weixin.qq.com/document/path/93506
# - 上传附件资源（attachment_type=1 朋友圈·视频 MP4 10MB·media_id 三天有效）https://developer.work.weixin.qq.com/document/path/95098
# - 获取配置了客户联系功能的成员列表 https://developer.work.weixin.qq.com/document/path/92571
