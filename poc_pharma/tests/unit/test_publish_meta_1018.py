"""Facebook 主页 / Instagram / Threads 官方接口自动发布——行为锁。

端到端：本机端点 ↔（ASGI 直连）真实的中央 meta_broker / threads_broker / media_relay ↔ 假平台（MockTransport）。
**零真网络**（绝不真调 Meta / Threads）、零真库（内容草稿用内存假后端）。
覆盖：三平台各类型的请求形状与顺序（建容器→轮询→发布）· 额度实时查 · JPEG 转码 · 签名地址过期/只放行已批准已登记文件 ·
中央中转上传/取/删 · Threads 授权与长期令牌/本机刷新 · 发布连接 pickup 即删、令牌不进中央库 · 与私信通道分开登记 ·
幂等不重发 · 结果未知不重试 · 错误码人话 · 没连接/审查员不可用不调用 · /api/content/meta 三态 · 撤销指令。
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import io
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi import FastAPI

from poc_pharma.channels import (
    creds,
    diagnose,
    publish_connect,
    publish_meta,
)
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import publish_approval as pa
from poc_pharma.tests.unit.test_channel_connect import FakeRedis

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
CENTRAL = "https://central.test"
INST = "https://lucia-7.example.com"
APP_ID, APP_SECRET = "111222333", "broker-app-secret-xyz"
TH_APP_ID, TH_SECRET = "444555666", "threads-app-secret-abc"
USER_TOKEN = "EAAGuserTOKEN1234567890abcdefghijk"
PAGE_TOKEN = "EAAGpagePUB1234567890abcdefghijkl"
TH_SHORT, TH_LONG, TH_NEW = "THshortTOKEN000111222333", "THlongTOKEN444555666777888", "THrefreshedTOKEN999000111"
SECRETS = (USER_TOKEN, PAGE_TOKEN, TH_SHORT, TH_LONG, TH_NEW, APP_SECRET, TH_SECRET)
V = "v26.0"


class FR(FakeRedis):
    async def delete(self, *ks: str) -> int:
        n = 0
        for k in ks:
            n += int(self.kv.pop(k, None) is not None) + int(self.h.pop(k, None) is not None)
            n += int(self.lists.pop(k, None) is not None)
        return n


class Plat:
    """假平台（Graph / Threads / rupload）：按 (方法, 网址片段) 回预设，记下每个请求（含原始请求体）。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.rules: list[dict[str, Any]] = []

    def on(self, method: str, frag: str, status: int = 200, body: Any = None, *, times: int | None = None,
           fail: bool = False, fn: Any = None) -> None:
        self.rules.insert(0, {"m": method, "f": frag, "st": status, "b": body, "n": times, "fail": fail, "fn": fn})

    async def handler(self, req: httpx.Request) -> httpx.Response:
        raw = await req.aread()
        ctype = req.headers.get("content-type", "")
        call: dict[str, Any] = {"method": req.method, "url": str(req.url), "host": req.url.host,
                                "path": req.url.path, "params": dict(req.url.params), "headers": dict(req.headers),
                                "raw": raw}
        if "json" in ctype:
            call["json"] = json.loads(raw or b"{}")
        elif "x-www-form-urlencoded" in ctype:
            call["form"] = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        self.calls.append(call)
        for r in self.rules:
            frag = str(r["f"])
            hit = req.url.path.endswith(frag[:-1]) if frag.endswith("$") else frag in str(req.url)
            if r["m"] == req.method and hit and (r["n"] is None or r["n"] > 0):
                if r["n"] is not None:
                    r["n"] -= 1
                if r["fail"]:
                    raise httpx.ConnectError("boom", request=req)
                body = r["b"]
                if r["fn"] is not None:
                    body = await r["fn"](call)
                return httpx.Response(r["st"], json=body if body is not None else {})
        return httpx.Response(200, json={"success": True})

    def hits(self, method: str, frag: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["method"] == method and frag in c["url"]]

    def order(self) -> list[str]:
        return [f"{c['method']} {c['host']}{c['path']}" for c in self.calls]


class Router(httpx.AsyncBaseTransport):
    def __init__(self, central: FastAPI, inst: FastAPI, plat: Plat) -> None:
        self.c = httpx.ASGITransport(app=central)
        self.i = httpx.ASGITransport(app=inst)
        self.p = httpx.MockTransport(plat.handler)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "central.test":
            return await self.c.handle_async_request(request)
        if request.url.host == "lucia-7.example.com":
            return await self.i.handle_async_request(request)
        return await self.p.handle_async_request(request)


# ───────────────────────── 小工具 ─────────────────────────
def _img(fmt: str, size: tuple[int, int] = (800, 600), color: str = "red") -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    im = Image.new("RGBA" if fmt == "PNG" else "RGB", size, color)
    im.save(buf, fmt)
    return buf.getvalue()


MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 2048


async def _draft(w: Any, *, channels: tuple[str, ...] = ("facebook",), kind: str = "post", title: str = "秋季新品",
                 body: str = "新款保温杯到店，欢迎来看看。", images: tuple[str, ...] = (), videos: int = 0,
                 video: dict[str, Any] | None = None, tags: tuple[str, ...] = ("新品",),
                 approve: bool = True, img_size: tuple[int, int] = (800, 600)) -> dict[str, Any]:
    d = await cs.create(7, created_by="boss@x", created_by_name="王老板", kind=kind, title=title, body=body,
                        hashtags=list(tags), channels=list(channels))
    did = int(d["id"])
    ddir = cs.media_dir(7, did)
    media: list[dict[str, Any]] = []
    for i, fmt in enumerate(images):
        ext = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}[fmt]
        name = f"m_{i:012x}.{ext}"
        raw = _img(fmt, img_size)
        (ddir / name).write_bytes(raw)
        media.append({"id": f"m_{i:012x}", "kind": "image", "name": name, "rel_path": cs.rel_path(7, did, name),
                      "w": img_size[0], "h": img_size[1], "sha256": hashlib.sha256(raw).hexdigest()})
    for j in range(videos):
        name = f"m_{100 + j:012x}.mp4"
        (ddir / name).write_bytes(MP4)
        media.append({"id": f"m_{100 + j:012x}", "kind": "video", "name": name, "rel_path": cs.rel_path(7, did, name),
                      "w": 1080, "h": 1920, "dur": 12.0, "sha256": hashlib.sha256(MP4 + bytes([j])).hexdigest()})
    row = w.mem.rows[did]
    row["media"] = media
    if video is not None:
        (ddir / "video_0123456789.mp4").write_bytes(MP4)
        vspec = {"aspect": video.get("aspect", "9:16")}
        row["video"] = {"mp4": cs.rel_path(7, did, "video_0123456789.mp4"), "mp4_sha256": "ab" * 32,
                        "duration": video.get("dur", 20.0), "spec": vspec, "rendered_spec": cs.spec_hash(vspec)}
        if video.get("out"):     # 成片记真实宽高（ffprobe 回读）
            row["video"]["out"] = dict(video["out"])
    if approve:
        row.update(status="approved", results={"publishing": True})
        row["content_hash"] = cs.content_hash(row)
    return copy.deepcopy(row)


async def _connect(platform: str, **assets: Any) -> None:
    key = publish_meta.CRED_KEY[platform]
    a = {"facebook": {"page_id": "5001", "page_name": "Acme", "tasks": ["CREATE_CONTENT", "MANAGE"]},
         "instagram": {"page_id": "5001", "page_name": "Acme", "ig_id": "6001", "ig_username": "acme"},
         "threads": {"user_id": "7001", "username": "acme"}}[platform]
    a.update(assets)
    tok = TH_LONG if platform == "threads" else PAGE_TOKEN
    await creds.save(7, key, {"method": "facebook", "relay": False, "label": "Acme", "assets": a,
                              "connected_by": "boss@x", "connected_at": int(time.time()), "expires_at": 0,
                              "scopes": [], "status": "ok"}, {"token": tok})


def _ok_ig(p: Plat, *, quota: tuple[int, int] = (3, 100)) -> None:
    p.on("GET", "/6001/content_publishing_limit", 200, {"data": [{"quota_usage": quota[0],
                                                                    "config": {"quota_total": quota[1],
                                                                               "quota_duration": 86400}}]})
    p.on("POST", "/6001/media_publish", 200, {"id": "17900000000000001"})
    p.on("GET", "/17900000000000001?", 200, {"permalink": "https://www.instagram.com/p/abc/"})


def _no_secret_in(blob: str) -> None:
    for s in SECRETS:
        assert s not in blob, s[:12]


def _auth_header_only(c: dict[str, Any], token: str) -> None:
    assert token not in c["url"], "令牌绝不进网址"
    assert c["headers"].get("authorization", "").endswith(token)


# ═══════════════════ 1. 授权：Facebook 主页 / Instagram 发布连接 ═══════════════════
async def _start(w: Any, key: str) -> tuple[str, str]:
    async with w.inst() as c:
        r = await c.post(f"/api/dashboard/channels/publish/{key}/start", json={"lang": "zh"})
    assert r.status_code == 200, r.text
    d = r.json()
    return d["session"], d["launch_url"]


async def _progress(w: Any, key: str, sid: str) -> dict[str, Any]:
    async with w.inst() as c:
        r = await c.post(f"/api/dashboard/channels/publish/{key}/progress", json={"session": sid})
    assert r.status_code == 200, r.text
    return dict(r.json())


def _fb_oauth(p: Plat, *, scopes: list[str], pages: list[dict[str, Any]]) -> None:
    p.on("GET", "oauth/access_token", 200, {"access_token": USER_TOKEN, "token_type": "bearer"})
    p.on("GET", "debug_token", 200, {"data": {"app_id": APP_ID, "is_valid": True, "user_id": "fb-user-9",
                                               "expires_at": 0, "scopes": scopes,
                                               "granular_scopes": [{"scope": "pages_manage_posts",
                                                                    "target_ids": [x["id"] for x in pages]}]}})
    p.on("GET", "me/accounts", 200, {"data": pages})


# ═══════════════════ 2. 授权：Threads（threads 自己的 OAuth）═══════════════════
def _threads_oauth(p: Plat) -> None:
    p.on("POST", "graph.threads.com/oauth/access_token", 200, {"access_token": TH_SHORT, "user_id": 7001})
    p.on("GET", "graph.threads.net/access_token", 200, {"access_token": TH_LONG, "token_type": "bearer",
                                                        "expires_in": 5183944})
    p.on("GET", "graph.threads.net/v1.0/me?", 200, {"id": "7001", "username": "acme"})
    p.on("GET", "/7001/threads_publishing_limit", 200, {"data": [{"quota_usage": 1, "config": {"quota_total": 250}}]})


def _signed_request(secret: str, payload: dict[str, Any]) -> str:
    pl = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), pl.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return f"{sig}.{pl}"


def test_Threads字数_表情按字节算() -> None:
    assert publish_meta.threads_len("abc") == 3 and publish_meta.threads_len("你好") == 2
    assert publish_meta.threads_len("👍") == 4


async def _approve_and_run(w: Any, d: dict[str, Any], *, twice: bool = False) -> dict[str, Any]:
    boss = {"role": "boss", "account": "boss@x", "name": "王老板", "user_id": 1, "enterprise_id": 7, "open_id": ""}
    res = await pa.submit(boss, d["id"])
    assert res.get("pending_approval"), res
    cur = w.mem.rows[d["id"]]
    row = {"ticket_id": res["ticket_id"], "agent": "content_pub", "enterprise_id": 7, "requester": "boss@x",
           "chat_id": "dash:7:boss@x:content:abcd", "task_text": "对外发布", "comment": "", "decided_by": "王老板",
           "payload": json.dumps({"draft_id": d["id"], "content_hash": cur["content_hash"],
                                  "channels": cur["channels"], "kind": cur["kind"],
                                  # 模拟老板在内容中心预览里确认了这一份
                                  "previewed_hash": cur["content_hash"]})}
    await pa._run(row, approved=True, by="王老板")
    if twice:
        await pa._run(row, approved=True, by="王老板")
    return dict(w.mem.rows[d["id"]])


@pytest.mark.parametrize(("status", "body", "kind"), [
    (400, {"error": {"code": 9, "error_subcode": 2207042}}, "quota_exceeded"),
    (400, {"error": {"code": 4, "error_subcode": 2207051}}, "content_rejected"),
    (400, {"error": {"code": 368, "message": "deemed abusive"}}, "content_rejected"),
    (400, {"error": {"code": 25, "error_subcode": 2207050}}, "account_restricted"),
    (400, {"error": {"code": 9004, "error_subcode": 2207052}}, "media_fetch_failed"),
    (400, {"error": {"code": 36003, "error_subcode": 2207009}}, "media_invalid"),
    (400, {"error": {"code": 36004, "error_subcode": 2207010}}, "text_too_long"),
    (400, {"error": {"code": 506, "message": "Duplicate status message"}}, "duplicate"),
    (401, {"error": {"code": 190}}, "token_invalid"),
    (400, {"error": {"code": 32, "message": "Page request limit reached"}}, "rate_limited"),
    (400, {"error": {"code": -1, "error_subcode": 2207001}}, "network"),
    (200, {"error_message": "FAILED_DOWNLOADING_VIDEO"}, "media_fetch_failed"),
    (200, {"error_message": "INVALID_DURATION"}, "media_invalid"),
    (0, {}, "network"),
])
def test_错误码到人话_确定性(status: int, body: dict[str, Any], kind: str) -> None:
    assert diagnose.publish_kind(status, body) == kind
    d = diagnose.publish_diagnose("instagram", "x", status, body)
    assert d["kind"] == kind and d["title"] and d["next"] and d["action"]
    assert diagnose.retryable(status, body) is (kind in ("network", "rate_limited"))


def _ui_keys(name: str) -> set[str]:
    out: set[str] = set()
    src = (ROOT / "frontend/src" / name).read_text(encoding="utf-8")
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', src):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def test_新的后端界面文字都有英文和马来语() -> None:
    en, ms = _ui_keys("i18n_en.ts"), _ui_keys("i18n_ms.ts")
    labels: list[str] = []
    for k in diagnose.PUBLISH_KINDS:
        labels += list(diagnose.KINDS[k][:2])
    for v in diagnose.PUBLISH_TEXT.values():
        labels += list(v)
    labels += [content_api_msg("guard_failed")]
    labels += list(publish_meta.STATE_LABELS.values()) + list(publish_meta.PLATFORM_NAMES.values())
    labels += [v for v in publish_connect.MSG.values() if "{" not in v]
    labels += ["{name} 的自动发布授权将在 {days} 天后到期，请在「系统状态 → 发布渠道」里重新授权。",
               "{name} 的自动发布授权已在平台侧被移除，本机已删除令牌。如需继续自动发布，请重新连接。"]
    labels = sorted({s for s in labels if any("一" <= ch <= "鿿" for ch in s)})
    miss = [s for s in labels if s not in en or s not in ms]
    assert not miss, "自动发布固定文字缺译：\n" + "\n".join(miss)


def content_api_msg(k: str) -> str:
    from poc_pharma import content_api
    return content_api.MSG[k]


async def test_发布渠道连接诊断_不用收消息场景的说法_类别与按钮不变() -> None:
    for kind in diagnose.PUBLISH_TEXT:
        pub = await diagnose.diagnose("instagram_publish", "pages", reason=kind)
        msg = await diagnose.diagnose("instagram", "pages", reason=kind)
        assert pub["kind"] == msg["kind"] == kind and pub["action"] == msg["action"] == diagnose.KINDS[kind][2]
        assert (msg["title"], msg["next"]) == diagnose.KINDS[kind][:2], "收消息渠道的文案不变"
        assert (pub["title"], pub["next"]) == diagnose.PUBLISH_TEXT[kind]
        for wd in ("允许访问消息", "消息推送", "号码", "手动填写", "用 Facebook 继续"):
            assert wd not in pub["title"] + pub["next"], (kind, wd)


def test_审计衔接_素材中转两种失败有自己的类别_前端动作表对得上() -> None:
    import re as _re
    for k, act in (("relay_too_large", "manual_pack"), ("relay_busy", "retry")):
        assert k in diagnose.PUBLISH_KINDS and diagnose.KINDS[k][2] == act
        assert diagnose.publish_diagnose("tiktok", "media_url", reason=k)["kind"] == k
    for f in ("channels/publish_meta.py", "channels/publish_tiktok.py"):
        src = (BACK / f).read_text(encoding="utf-8")
        assert _re.search(r'"relay_too_large": "relay_too_large", "relay_busy": "relay_busy"\}\.get\(sess\.error', src), f
