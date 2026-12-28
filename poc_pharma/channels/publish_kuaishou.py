"""快手官方接口自动发布。

走快手开放平台「内容管理·创建视频」（scope user_video_publish）。publish_approval 批准执行时调这里。**绝不绕过审批**：
只有「老板确认过、内容指纹没变、正在发布中」的草稿会走到这里；本模块再做这些自查才真调平台：
  1. 连了吗（本机有快手发布授权、解得开）——没连 = 一次都不调平台（中央没开放时按钮本来就是「即将开放」）；
  2. 发布安全闸再过一遍（与其它平台同一个 publish_meta.recheck）；审查员不可用不自动发；
  3. 规则表硬性要求（只收视频·一个·标题文字必填）按真实文件再查一遍；
  4. 幂等：同一草稿 × 同一份快手会露出的内容投过就回上次结果；发布那一步（photo/publish）不自动重试——没收到回应 = 结果未知。

流程（官方原文·依据见 gateway/kuaishou_broker.py 末尾）：
  POST open.kuaishou.com/openapi/photo/start_upload?access_token=&app_id= → {upload_token, endpoint}
  → 传视频：≤10MB 直接 POST http://{endpoint}/api/upload?upload_token=（二进制）；更大的按 ≤10MB 分片
    POST /api/upload/fragment?fragment_id=（从 0 起）→ POST /api/upload/complete?fragment_count=
    （官方写明上传接口「均为 http://{host}/...」；endpoint 只认快手自己的域名，认不出 = 不上传）
  → POST open.kuaishou.com/openapi/photo/publish?access_token=&app_id=&upload_token=（multipart：cover 封面图 <10MB 必填、
    caption 标题必填）→ video_info.photo_id。
官方没写：视频格式/时长/大小上限、标题字数、定时发布与可见范围字段——不做假设（规则表 tips 写明）。
令牌：access_token 48 小时、refresh_token 180 天（刷新不延期）；刷新要应用密钥 → 经中央无状态代理（不存客户令牌）。
**快手的接口要求 access_token 放在网址参数里**（官方原样·没有请求头方式）→ 网址一律不打日志、不进结果。
"""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from poc_pharma.channels import base, connect, creds, diagnose
from poc_pharma.channels import publish_cn as cn
from poc_pharma.channels import publish_meta as pm

PLATFORM = "kuaishou"
CRED = "kuaishou_publish"
API = "https://open.kuaishou.com"
DIRECT_MAX = 10 * 1024 * 1024           # 「直接上传，适合小于10M的文件」
FRAGMENT = 8 * 1024 * 1024              # 分片「建议分片大小 不大于10M」
COVER_MAX = 10 * 1024 * 1024 - 1        # 封面图 <10MB
REFRESH_MARGIN_S = 3600                 # 访问令牌离到期不足 1 小时：用前先刷新
PROACTIVE_REFRESH_S = 12 * 3600         # 6 小时体检时：不足 12 小时就顺手刷新
REAUTH_WARN_S = 14 * 86400              # 刷新令牌（180 天·不续期）到期前 14 天提醒重新授权
RETRY_WAITS: tuple[float, ...] = (2, 6)
# 上传网关域名只认快手自己的（start_upload 回的 endpoint·官方示例 uploader.test.gifshow.com）
UPLOAD_HOST_SUFFIXES: tuple[str, ...] = ("gifshow.com", "kuaishou.com", "kwai.com", "kwaicdn.com")
_HOST = re.compile(r"^[a-z0-9.-]{3,253}$")
_PHOTO_ID = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_UTOKEN = re.compile(r"^[A-Za-z0-9_.:~+/=-]{4,512}$")

MSG: dict[str, str] = {
    "note_processing": "已发布到快手：快手处理几分钟后才会出现在账号主页",
    "warn_original": "快手说明「用户被封禁通常是因为发布非原创视频」：请只发本企业原创的内容",
    "no_cover": "快手要求每条视频带一张封面图，这次没能从成片取到封面",
}


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


# ── 连接状态 ───────────────────────────────────────────────────────────────
async def connection_public(eid: int) -> dict[str, Any] | None:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return None
    return (await creds.load_all_publish_public(int(eid))).get(CRED)


# ── HTTP（官方：access_token / app_id 放网址参数·网址不打日志）──────────────────────────────
async def _req(method: str, url: str, *, params: dict[str, Any] | None = None, files: dict[str, Any] | None = None,
               data: dict[str, Any] | None = None, content: Any = None, headers: dict[str, str] | None = None,
               timeout: float = 30.0) -> tuple[int, dict[str, Any]]:
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.request(method, url, params=params, files=files, data=data, content=content, headers=headers)
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名（异常文本可能带含令牌的网址）
        print(f"[publish] 快手请求失败: {type(exc).__name__}")
        return 0, {}


def ks_ok(st: int, d: dict[str, Any]) -> bool:
    return st == 200 and d.get("result") == 1


async def user_info(token: str, app_id: str) -> tuple[int, dict[str, Any]]:
    return await _req("GET", f"{API}/openapi/user_info", params={"app_id": app_id, "access_token": token})


async def _call(step: str, method: str, url: str, *, publish: bool = False, attempts: int = 3,
                **kw: Any) -> dict[str, Any]:
    """成功 → 响应体；失败 → PublishFailedError。发布那一步绝不重试（没回应/平台故障 = 结果未知）。"""
    n = 1 if publish else max(1, attempts)
    for i in range(n):
        st, b = await _req(method, url, **kw)
        if ks_ok(st, b):
            return b
        kind = diagnose.kuaishou_kind(st, b)
        if publish:
            if st == 0 or st >= 500 or not diagnose.publish_rejected(kind):
                raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="result_unknown"),
                                            ambiguous=True)
            raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, st, b))
        if kind in ("network", "rate_limited", "platform_error") and i + 1 < n:
            await _sleep(RETRY_WAITS[min(i, len(RETRY_WAITS) - 1)])
            continue
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, st, b))
    raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="network"))   # pragma: no cover


def upload_base(endpoint: Any) -> str:
    """start_upload 回的上传网关 → http://{域名}（官方写明上传走 http）。不是快手自己的域名 → ""（不上传）。"""
    host = str(endpoint or "").strip().lower()
    if not _HOST.match(host) or ".." in host or not any(host == s or host.endswith("." + s) for s in UPLOAD_HOST_SUFFIXES):
        return ""
    return f"http://{host}"


# ── 令牌：用前保鲜（刷新经中央无状态代理）───────────────────────────────────────────
async def ensure_fresh(eid: int, *, margin: int = REFRESH_MARGIN_S,
                       ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
    """→ (连接记录, 能用的访问令牌, 失败诊断)。没连接 → (None, "", None)。"""
    rec = await creds.load(int(eid), CRED)
    sec = (rec or {}).get("secrets") or {}
    if not rec or not sec.get("token"):
        return None, "", None
    now = time.time()
    exp = int(rec.get("expires_at") or 0)
    if exp - now > margin:
        return rec, str(sec["token"]), None
    if not sec.get("refresh"):
        return rec, "", await diagnose.cn_diagnose(PLATFORM, "refresh", reason="token_invalid")
    lock = f"ksrefresh:{int(eid)}"
    if not await connect._lock(lock, 60):
        for _ in range(10):
            await _sleep(0.5)
            again = await creds.load(int(eid), CRED)
            s2 = (again or {}).get("secrets") or {}
            if again and s2.get("token") and int(again.get("expires_at") or 0) - time.time() > margin:
                return again, str(s2["token"]), None
        return (rec, str(sec["token"]), None) if exp > now + 30 else \
            (rec, "", await diagnose.cn_diagnose(PLATFORM, "refresh", reason="network"))
    try:
        st, d = await connect._broker("POST", "/channels/kuaishou/refresh", {"refresh_token": sec["refresh"]},
                                      timeout=20.0)
        new = str(d.get("access_token") or "") if st == 200 and d.get("status") == "ok" else ""
        if new:
            t = int(time.time())
            rec2 = {k: v for k, v in rec.items() if k != "secrets"}
            assets = dict(rec2.get("assets") or {})
            if int(d.get("refresh_expires_at") or 0):
                assets["refresh_expires_at"] = int(d["refresh_expires_at"])
            scopes = [str(s) for s in d.get("scopes") or []]
            rec2.update(assets=assets, expires_at=int(d.get("expires_at") or t + 172800), refreshed_at=t, status="ok",
                        **({"scopes": sorted(set(scopes))[:40]} if scopes else {}))
            try:
                await creds.save(int(eid), CRED, rec2, {"token": new, "refresh": str(d.get("refresh_token") or "")})
            except Exception as exc:  # noqa: BLE001
                print(f"[publish] 快手新令牌保存失败: {type(exc).__name__}")
            cn.log("kuaishou_token_refreshed")
            return {**rec2, "secrets": {"token": new}}, new, None
        if st == 403 or (st == 200 and d.get("status") == "failed"):
            err = connect._dict(d.get("error"))
            kind = "token_invalid" if st == 403 else diagnose.kuaishou_kind(int(err.get("status") or 0),
                                                                             connect._dict(err.get("body")))
            if kind in ("token_invalid", "permission_missing", "other"):
                await creds.update_public(int(eid), CRED, status="error",
                                          last_check={"at": int(time.time()), "ok": False, "kind": "token_invalid"})
                return rec, "", await diagnose.cn_diagnose(PLATFORM, "refresh", reason="token_invalid")
            diag = await diagnose.cn_diagnose(PLATFORM, "refresh", reason=kind)
        else:
            diag = await diagnose.cn_diagnose(PLATFORM, "refresh", reason="rate_limited" if st == 429 else
                                              "app_not_approved" if st == 409 else "network")
        if exp > now + 30:
            return rec, str(sec["token"]), None
        return rec, "", diag
    finally:
        await connect._unlock(lock)


# ── 发布 ─────────────────────────────────────────────────────────────────
def run_key(draft: dict[str, Any]) -> str:
    return cn.run_key("pubks", PLATFORM, draft)


async def done_record(draft: dict[str, Any]) -> dict[str, Any] | None:
    return await cn.done_record(run_key(draft))


async def _upload(base_url: str, utoken: str, video: Path) -> None:
    size = video.stat().st_size
    if size <= DIRECT_MAX:
        raw = await asyncio.to_thread(video.read_bytes)
        await _call("upload", "POST", f"{base_url}/api/upload", params={"upload_token": utoken}, content=raw,
                    headers={"Content-Type": "video/mp4"}, timeout=900.0)
        return
    count = (size + FRAGMENT - 1) // FRAGMENT
    for i in range(count):
        off = i * FRAGMENT
        data = await asyncio.to_thread(cn.read_slice, video, off, min(FRAGMENT, size - off))
        await _call("fragment", "POST", f"{base_url}/api/upload/fragment",
                    params={"upload_token": utoken, "fragment_id": i}, content=data,
                    headers={"Content-Type": "video/mp4"}, timeout=900.0)
    await _call("complete", "POST", f"{base_url}/api/upload/complete",
                params={"upload_token": utoken, "fragment_count": count}, timeout=120.0)


async def publish(draft: dict[str, Any]) -> dict[str, Any]:
    """发一条到快手。返回 {ok, post_id, at, note} / {ok:False, manual:True, …} / {ok:False, error, …}。绝不抛。"""
    try:
        return await _publish(draft)
    except pm.PublishFailedError as f:
        return cn.fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] kuaishou 发布异常: {type(exc).__name__}")
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="other"))


async def _publish(draft: dict[str, Any]) -> dict[str, Any]:
    eid = int(draft["eid"])
    pub = await connection_public(eid)
    if pub is None:
        return cn.manual(PLATFORM, "not_connected")
    rep = await pm.recheck(draft)
    if not rep.get("ok"):
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "guard", reason="guard_blocked"))
    if not rep.get("auto_publish_ok"):
        return cn.manual(PLATFORM, "review_pending")
    key = run_key(draft)
    done = await cn.done_record(key)
    if done:
        return {"ok": True, "dedup": True, **done}
    if not await pm._claim(f"{key}:run"):
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "gate", reason="in_progress"))
    sent = False
    try:
        items = pm.media_items(draft, PLATFORM)
        cn.rule_gate(PLATFORM, draft, items)                          # 只收视频·一个·文字必填
        video: Path = items[0]["path"]
        rec, token, diag = await ensure_fresh(eid)
        if not token:
            await pm._unclaim(f"{key}:run")
            return cn.fail(diag or diagnose.publish_diagnose(PLATFORM, "token", reason="token_invalid"))
        app_id = str(((rec or {}).get("assets") or {}).get("app_id") or "")
        auth = {"access_token": token, "app_id": app_id}
        st = await _call("start_upload", "POST", f"{API}/openapi/photo/start_upload", params=auth)
        utoken = str(st.get("upload_token") or "")
        base_url = upload_base(st.get("endpoint"))
        if not _UTOKEN.match(utoken) or not base_url:
            raise cn.gate_fail(PLATFORM, "start_upload", "other")
        await _upload(base_url, utoken, video)
        cover = await cn.cover_jpeg(draft, video, "ks", max_bytes=COVER_MAX)
        if cover is None:
            raise cn.gate_fail(PLATFORM, "cover", "media_invalid", MSG["no_cover"])
        sent = True
        r = await _call("publish", "POST", f"{API}/openapi/photo/publish", publish=True,
                        params={**auth, "upload_token": utoken}, data={"caption": pm.caption(draft)},
                        files={"cover": (cover.name, cover.read_bytes(), "image/jpeg")}, timeout=120.0)
        vi = r.get("video_info")
        info: dict[str, Any] = vi if isinstance(vi, dict) else {}
        pid = str(info.get("photo_id") or "")
        if not _PHOTO_ID.match(pid):
            raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "publish", reason="result_unknown"),
                                        ambiguous=True)
        res = {"post_id": pid, "link": "", "at": cn.now_iso(), "platform": PLATFORM, "note": MSG["note_processing"]}
        await cn.save_done(key, res)
        await pm._unclaim(f"{key}:run")
        cn.log("content_auto_published", platform=PLATFORM, draft=int(draft["id"]), eid=eid)
        return {"ok": True, **res}
    except pm.PublishFailedError as f:
        if not f.ambiguous:
            await pm._unclaim(f"{key}:run")
        cn.log("content_auto_publish_failed", platform=PLATFORM, draft=int(draft["id"]), kind=f.diag.get("kind"))
        return cn.fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        if not sent:
            await pm._unclaim(f"{key}:run")
        print(f"[publish] kuaishou 发布异常: {type(exc).__name__}")
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="result_unknown" if sent else "other"))


async def publish_kuaishou(draft: dict[str, Any]) -> dict[str, Any]:
    return await publish(draft)


ADAPTER_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {"kuaishou": publish_kuaishou}
DONE_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {"kuaishou": done_record}
