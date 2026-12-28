"""B站官方接口自动发布。

走哔哩哔哩开放平台「视频稿件投递」（scope ARC_BASE）。publish_approval 批准执行时调这里（ADAPTER_FUNCS 登记进
publish_approval.ADAPTERS）。**绝不绕过审批**：只有「老板确认过、内容指纹没变、正在发布中」的草稿会走到这里；本模块再做这些
自查才真调平台：
  1. 连了吗（本机有 B站发布授权、解得开）——没连 = 一次都不调平台，结果写「未连接，可下载素材包手动发布」；
  2. 发布安全闸再过一遍（与其它平台同一个 publish_meta.recheck）；没通过不发；审查员不可用不自动发；
  3. 每帖投稿设置齐全（分区、自制或转载由人选过·转载要写来源）——不齐 = 不调用、留给人手动发；
  4. 老板在预览里确认过**这一份**设置（results.bilibili_consent 的指纹 = 当前内容指纹，设置逐字段相同）——否则不调用；
  5. 规则表硬性要求（只收视频·一个·标题 ≤79·简介 ≤249·至少 1 个标签·标签合计 ≤199·≤4GB·<5 小时）按真实文件再查一遍；
  6. 幂等：同一草稿 × 同一份 B站会露出的内容（不含平台列表与别家选项）投过就回上次结果；提交稿件那一步不自动重试——
     没收到回应 = 结果未知（请人到 B站创作中心核对·6 小时内不再投）。

令牌：access_token 的有效期由 B站给（官方「过期时间（UTC时间）」）；刷新要应用密钥 → 经中央无状态代理（
gateway/bilibili_broker.py·中央不存客户令牌·只认登记在本企业名下的刷新令牌）。**每个业务接口都要 2.0 签名**——签名也要
应用密钥→ 每次调用前把「这次调哪个接口 + JSON 请求体原文（空体用途不带）」发给中央换一组签名头：中央按用途核对体的形状、
自己算 MD5才签（签名绑定请求体·官方）——中央看得到投稿元数据（老板已确认要公开的标题 / 简介 / 标签等），看不到令牌与视
频。令牌只放请求头 access-token，绝不进网址、日志、结果。

投稿流程（官方·文件头的链接见 gateway/bilibili_broker.py 末尾）：
  init（name 带扩展名·utype 1=≤100MB 单文件 / 0=分片）→ 上传到 openupos.bilivideo.com（**裸二进制·不能用 multipart**·凭 upload_token
  不签名；分片号从 1 起、除最后一片等大、建议 10MB）→ 分片的要 complete 合片 → 封面上传（form-data·jpeg/png ≤5MB·≥960×600·可选）
  → add-by-utoken（title/tid/tag/copyright/source/desc/no_reprint/cover）→ resource_id（BV 号）。投稿后要过 B站审核才公开。
接口没有的：定时发布、可见范围、AI 生成声明、商业推广声明——不做，规则表 tips 与界面写明。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from poc_pharma.channels import base, connect, creds, diagnose
from poc_pharma.channels import publish_cn as cn
from poc_pharma.channels import publish_meta as pm
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import platform_rules

PLATFORM = "bilibili"
CRED = "bilibili_publish"
API = "https://member.bilibili.com"
UPOS = "https://openupos.bilivideo.com"
SINGLE_MAX = 100 * 1024 * 1024          # 「文件不超过 100M 时，可通过单个小视频文件上传」
CHUNK = 10 * 1024 * 1024                # 分片「建议 10MB」
COVER_MAX = 5 * 1024 * 1024             # 封面 ≤5MB
COVER_MIN = (960, 600)                  # 最低尺寸 ≥960×600
REFRESH_MARGIN_S = 1800                 # 访问令牌离到期不足 30 分钟：用前先刷新
PROACTIVE_REFRESH_S = 2 * 86400         # 6 小时体检时：不足 2 天就顺手刷新
PART_CACHE_S = 6 * 3600                 # 分区表（不是机密）本机缓存 6 小时
RETRY_WAITS: tuple[float, ...] = (2, 6)
_BV = re.compile(r"^BV[0-9A-Za-z]{8,14}$")
_UTOKEN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")

COPYRIGHT_LABELS: dict[int, str] = {1: "自制", 2: "转载"}
LABELS: dict[str, str] = {"tid": "分区", "copyright": "类型", "source": "转载来源", "no_reprint": "未经授权禁止转载"}
# 界面固定文字（中文原文·英/马译文在前端 i18n 词典·test_v1020_cn_platforms 锁）
MSG: dict[str, str] = {
    "no_opts": "还没有设置 B站投稿设置（分区、自制或转载）",
    "tid_missing": "请选择 B站分区（必须由人选择，没有默认值）",
    "copyright_missing": "请选择「自制」或「转载」（必须由人选择，没有默认值）",
    "source_missing": "选了「转载」时要填写转载来源",
    "tid_invalid": "所选的 B站分区现在不能用，请重新选择",
    "consent_missing": "老板还没有在预览里确认这份 B站投稿设置",
    "note_review": "已投稿到 B站，审核通过后才对外公开",
    "decl": "投稿即表示你确认这条视频由本企业原创或已获得转载授权，并遵守 B站社区规范",
    "no_api_fields": "B站接口没有定时发布、AI 生成声明和商业推广声明：需要时请在 B站创作中心补充",
    "source_hint": "例如原视频的链接或作者",
}


async def _sleep(seconds: float) -> None:
    """可替换的等待（单测换成立即返回）。"""
    await asyncio.sleep(seconds)


# ── 草稿形状 / 选项校验（纯函数·内容中心与适配器共用）──────────────────────────────
def bilibili_opts(draft: dict[str, Any]) -> dict[str, Any] | None:
    po = draft.get("platform_opts")
    b = po.get("bilibili") if isinstance(po, dict) else None
    return dict(b) if isinstance(b, dict) else None


def structural_problems(draft: dict[str, Any]) -> list[str]:
    """规则表里这条稿子没满足的 B站硬性要求（人话·带平台名）——与内容中心每平台一块、提交审批同一份判定。"""
    return platform_rules.blocking_problems(draft, PLATFORM)


def option_problems(draft: dict[str, Any], *, partitions: set[int] | None = None) -> list[str]:
    """这条草稿投到 B站前还差什么：先是结构性要求（规则表），再是每帖投稿设置。partitions=现查到的二级分区编号（连了才有）。"""
    return list(dict.fromkeys(structural_problems(draft) + settings_problems(draft, partitions=partitions)))


def settings_problems(draft: dict[str, Any], *, partitions: set[int] | None = None) -> list[str]:
    """只看每帖投稿设置（分区 / 自制或转载 / 转载来源）还差什么。"""
    out: list[str] = []
    o = bilibili_opts(draft)
    if not o:
        out.append(MSG["no_opts"])
        return list(dict.fromkeys(out))
    if not o.get("tid"):
        out.append(MSG["tid_missing"])
    elif partitions is not None and int(o["tid"]) not in partitions:
        out.append(MSG["tid_invalid"])
    if o.get("copyright") not in (1, 2):
        out.append(MSG["copyright_missing"])
    elif o.get("copyright") == 2 and not str(o.get("source") or "").strip():
        out.append(MSG["source_missing"])
    return list(dict.fromkeys(out))


def consent_ok(draft: dict[str, Any]) -> bool:
    """老板在预览里确认的是**这一份**：确认时记下的指纹 = 当前内容指纹，设置逐字段相同。"""
    c = (draft.get("results") or {}).get("bilibili_consent")
    if not isinstance(c, dict):
        return False
    return bool(draft.get("content_hash")) and c.get("hash") == draft.get("content_hash") \
        and c.get("hash") == cs.content_hash(draft) and c.get("opts") == bilibili_opts(draft)


def declaration() -> str:
    return MSG["decl"]


def tag_text(draft: dict[str, Any]) -> str:
    """B站 tag 字段：话题用英文逗号拼成一段（官方「多个标签用英文逗号分隔」）。"""
    return ",".join(str(t).strip() for t in draft.get("hashtags") or [] if str(t).strip())


def submit_body(draft: dict[str, Any], opts: dict[str, Any], cover_url: str = "") -> dict[str, Any]:
    body: dict[str, Any] = {"title": str(draft.get("title") or "").strip(), "tid": int(opts["tid"]),
                            "tag": tag_text(draft), "copyright": int(opts["copyright"]),
                            "no_reprint": 1 if opts.get("no_reprint") else 0}
    desc = str(draft.get("body") or "").strip()
    if desc:
        body["desc"] = desc
    if int(opts["copyright"]) == 2:
        body["source"] = str(opts.get("source") or "").strip()
    if cover_url:
        body["cover"] = cover_url
    return body


# ── 连接状态 ───────────────────────────────────────────────────────────────
async def connection_public(eid: int) -> dict[str, Any] | None:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return None
    return (await creds.load_all_publish_public(int(eid))).get(CRED)


async def auto_ready(eid: Any) -> bool:
    """本企业连了 B站自动发布 → 提交/确认时就要求投稿设置齐全、老板逐项确认。没连 → 手动（素材包），不强求。不调平台。"""
    try:
        return bool(eid) and await connection_public(int(eid)) is not None
    except Exception:  # noqa: BLE001
        return False


# ── HTTP：签名（经中央）+ 令牌只放请求头 access-token ─────────────────────────────────────
def _md5(raw: bytes) -> str:
    return hashlib.md5(raw, usedforsecurity=False).hexdigest()


async def _sign(raw: bytes, method: str, path: str) -> tuple[dict[str, str] | None, str]:
    """向中央换这一次请求的签名头（JSON 请求体原文一起发，中央按用途核对形状后自己算 MD5 再签——签名只对中央核对过的那个体有效
    ·空体用途不带 body）。自己算的 MD5 也带上做对拍：中央回的 content_md5 / x-bili-content-md5 必须与之一致，否则这次
    不发（两边序列化漂移 = 到 B站必然 4008「MD5校验失败」）。→ (签名头, 失败类别)。中央 403：本企业没连 B站（令牌失效）
    = token_invalid（人话：请重新连接 B站）；路径不在白名单 / 体形状对不上 = 本机代码与中央对不上（或被改过）= other（
    请联系服务台·中央已告警厂商）。"""
    md5 = _md5(raw)
    req: dict[str, Any] = {"content_md5": md5, "method": method.upper(), "path": path}
    if raw:
        req["body"] = raw.decode("utf-8")
    st, d = await connect._broker("POST", "/channels/bilibili/sign", req, timeout=10.0)
    h = d.get("headers")
    if st == 200 and isinstance(h, dict) and h.get("Authorization"):
        got = {str(k): str(v) for k, v in h.items() if str(k).lower().startswith(("x-bili-", "authorization"))}
        if str(d.get("content_md5") or md5).lower() != md5 or got.get("x-bili-content-md5", "").lower() != md5:
            print("[publish] B站签名代理回的 MD5 与本机算的不一致，这次不发")
            return None, "other"
        return got, ""
    if st == 403 and str(d.get("error") or "") in ("path not allowed", "body shape"):
        return None, "other"
    return None, {0: "network", 403: "token_invalid", 409: "app_not_approved", 429: "rate_limited"}.get(st, "network")


async def _req(method: str, path: str, token: str, *, params: dict[str, Any] | None = None,
               json_body: dict[str, Any] | None = None, files: dict[str, Any] | None = None,
               timeout: float = 30.0) -> tuple[int, dict[str, Any]]:
    """B站业务接口（member.bilibili.com）：JSON 请求体按原样字节算 MD5、multipart（只有文件）按空串算 MD5。"""
    raw = json.dumps(json_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if json_body is not None else b""
    signed, why = await _sign(raw, method, path)
    if signed is None:
        return 0, {"reason": why}
    headers = {**signed, "access-token": token, "Accept": "application/json"}
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    try:
        async with base.http_client(timeout=timeout) as c:
            if files is not None:
                r = await c.request(method, f"{API}{path}", params=params, files=files, headers=headers)
            else:
                r = await c.request(method, f"{API}{path}", params=params, content=raw if json_body is not None else None,
                                    headers=headers)
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名
        print(f"[publish] B站请求失败: {type(exc).__name__}")
        return 0, {}


def bl_ok(st: int, d: dict[str, Any]) -> bool:
    return st == 200 and d.get("code") == 0


def _data(d: dict[str, Any]) -> Any:
    return d.get("data")


async def _call(step: str, method: str, path: str, token: str, *, publish: bool = False, attempts: int = 3,
                **kw: Any) -> Any:
    """成功 → data；失败 → PublishFailedError。查询/上传类：网络/限流/平台临时故障重试；提交稿件那一步绝不重试——
    没收到回应或平台侧故障 = 结果未知（ambiguous）。"""
    n = 1 if publish else max(1, attempts)
    for i in range(n):
        st, b = await _req(method, path, token, **kw)
        if bl_ok(st, b):
            return _data(b)
        kind = diagnose.bilibili_kind(st, b)
        if publish:
            if b.get("reason") and st == 0:             # 签名都没拿到 = 请求根本没发出去：不算结果未知
                raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason=str(b["reason"])))
            if st == 0 or st >= 500 or not diagnose.publish_rejected(kind):
                raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="result_unknown"),
                                            ambiguous=True)
            raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, st, b))
        if kind in ("network", "rate_limited", "platform_error") and i + 1 < n:
            await _sleep(RETRY_WAITS[min(i, len(RETRY_WAITS) - 1)])
            continue
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, st, b))
    raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, reason="network"))   # pragma: no cover


async def account_info(token: str) -> tuple[int, dict[str, Any]]:
    return await _req("GET", "/arcopen/fn/user/account/info", token)


async def account_scopes(token: str) -> tuple[int, dict[str, Any]]:
    return await _req("GET", "/arcopen/fn/user/account/scopes", token)


def _flatten_partitions(data: Any) -> list[dict[str, Any]]:
    """分区查询返回的树 → [{id, name, children:[{id, name, desc}]}]（投稿只能选二级分区·官方「tid从接口返回二级分区id中选择」）。"""
    out: list[dict[str, Any]] = []
    for top in data if isinstance(data, list) else []:
        if not isinstance(top, dict):
            continue
        kids = []
        for k in top.get("children") or []:
            kid = k.get("id") if isinstance(k, dict) else None
            if isinstance(kid, int) and kid > 0:
                kids.append({"id": kid, "name": str(k.get("name") or "")[:40],
                             "desc": str(k.get("description") or "")[:120]})
        if kids:
            out.append({"id": int(top.get("id") or 0), "name": str(top.get("name") or "")[:40], "children": kids})
    return out


async def partitions(eid: int, token: str) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """二级分区表（本机缓存 6 小时·不是机密）。→ (分区树, 失败诊断)。"""
    key = f"blpart:{int(eid)}"
    raw = await base.kv_get(key)
    if raw:
        try:
            got = json.loads(raw)
            if isinstance(got, list) and got:
                return got, None
        except ValueError:
            pass
    st, d = await _req("GET", "/arcopen/fn/archive/type/list", token)
    if not bl_ok(st, d):
        return [], await diagnose.cn_diagnose(PLATFORM, "partitions", st, d,
                                              reason=str(d.get("reason") or "") if st == 0 else "")
    tree = _flatten_partitions(_data(d))
    if tree:
        await base.kv_set(key, json.dumps(tree, ensure_ascii=False), PART_CACHE_S)
    return tree, None


def partition_ids(tree: list[dict[str, Any]]) -> set[int]:
    return {int(k["id"]) for t in tree for k in t.get("children") or []}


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
    lock = f"blrefresh:{int(eid)}"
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
        st, d = await connect._broker("POST", "/channels/bilibili/refresh", {"refresh_token": sec["refresh"]},
                                      timeout=20.0)
        new = str(d.get("access_token") or "") if st == 200 and d.get("status") == "ok" else ""
        if new:
            t = int(time.time())
            rec2 = {k: v for k, v in rec.items() if k != "secrets"}
            rec2.update(expires_at=int(d.get("expires_at") or (t + 30 * 86400)), refreshed_at=t, status="ok")
            try:
                await creds.save(int(eid), CRED, rec2, {"token": new, "refresh": str(d.get("refresh_token") or "")})
            except Exception as exc:  # noqa: BLE001
                print(f"[publish] B站新令牌保存失败: {type(exc).__name__}")
            cn.log("bilibili_token_refreshed")
            return {**rec2, "secrets": {"token": new}}, new, None
        if st == 403 or (st == 200 and d.get("status") == "failed"):
            body = connect._dict(connect._dict(d.get("error")).get("body"))
            kind = "token_invalid" if st == 403 else diagnose.bilibili_kind(
                int(connect._dict(d.get("error")).get("status") or 0), body)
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


# ── 每帖确认面板要的「投稿信息」（前端每次打开 B站确认面板都现查）──────────────────────────
async def creator_info(eid: int, draft: dict[str, Any]) -> dict[str, Any]:
    """没连接 / 多企业共享部署 → 不调平台，connected=false。连了 → 现查账号昵称 + 二级分区表，并按现查结果重算问题清单。"""
    opts = bilibili_opts(draft)
    pub = await connection_public(int(eid))
    out: dict[str, Any] = {
        "connected": pub is not None, "options": opts or cs.norm_bilibili_opts({}), "options_saved": opts is not None,
        "account": {"name": str(((pub or {}).get("assets") or {}).get("name") or "")}, "partitions": [],
        "copyright_labels": {str(k): v for k, v in COPYRIGHT_LABELS.items()}, "labels": dict(LABELS),
        "declaration": declaration(), "no_api_fields": MSG["no_api_fields"], "source_hint": MSG["source_hint"],
        "consent": consent_ok(draft), "problems": option_problems(draft), "error": None, "fetched_at": cn.now_iso(),
    }
    if pub is None:
        return out
    _rec, token, diag = await ensure_fresh(int(eid))
    if not token:
        out["error"] = diag
        return out
    st, info = await account_info(token)
    data = _data(info) if bl_ok(st, info) else None
    if isinstance(data, dict) and data.get("name"):
        out["account"]["name"] = str(data["name"])[:80]
    tree, perr = await partitions(int(eid), token)
    if perr is not None:
        out["error"] = perr
        return out
    out["partitions"] = tree
    out["problems"] = option_problems(draft, partitions=partition_ids(tree))
    return out


# ── 发布 ─────────────────────────────────────────────────────────────────
def run_key(draft: dict[str, Any]) -> str:
    return cn.run_key("pubbl", PLATFORM, draft)


async def done_record(draft: dict[str, Any]) -> dict[str, Any] | None:
    return await cn.done_record(run_key(draft))


async def _upload(token: str, video: Path) -> str:
    """init → 上传（≤100MB 单文件 / 否则 10MB 分片 + 合片）→ upload_token。失败 → PublishFailedError（没投稿·可以重来）。"""
    size = video.stat().st_size
    single = size <= SINGLE_MAX
    ext = video.suffix.lower().lstrip(".") or "mp4"
    d = await _call("init", "POST", "/arcopen/fn/archive/video/init", token,
                    json_body={"name": f"video.{ext}", "utype": "1" if single else "0"})
    utoken = str((d or {}).get("upload_token") or "") if isinstance(d, dict) else ""
    if not _UTOKEN.match(utoken):
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "init", 200, {"code": -1}))
    if single:
        await _upos("upload", "/video/v2/upload", {"upload_token": utoken}, lambda: cn.file_chunks(video))
        return utoken
    parts = (size + CHUNK - 1) // CHUNK
    for i in range(parts):
        off = i * CHUNK
        data = await asyncio.to_thread(cn.read_slice, video, off, min(CHUNK, size - off))
        await _upos("part_upload", "/video/v2/part/upload", {"upload_token": utoken, "part_number": i + 1},
                    _const(data))
    await _call("complete", "POST", "/arcopen/fn/archive/video/complete", token, params={"upload_token": utoken},
                json_body=None)
    return utoken


def _const(data: bytes) -> Callable[[], bytes]:
    """分片内容固定不变：每次重试都交出同一块。"""
    return lambda: data


async def _upos(step: str, path: str, params: dict[str, Any], content: Callable[[], Any]) -> None:
    """传文件到 openupos（裸二进制·凭 upload_token·不签名·不带用户令牌）。网络/平台故障重试 3 次。"""
    for i in range(3):
        try:
            async with base.http_client(timeout=900.0) as c:
                r = await c.post(f"{UPOS}{path}", params=params, content=content(),
                                 headers={"Content-Type": "application/octet-stream"})
                try:
                    b = r.json() or {}
                except ValueError:
                    b = {}
            st = r.status_code
        except Exception as exc:  # noqa: BLE001
            print(f"[publish] B站上传失败: {type(exc).__name__}")
            st, b = 0, {}
        if bl_ok(st, b if isinstance(b, dict) else {}):
            return
        kind = diagnose.bilibili_kind(st, b if isinstance(b, dict) else {})
        if kind in ("network", "platform_error", "rate_limited") and i < 2:
            await _sleep(RETRY_WAITS[min(i, len(RETRY_WAITS) - 1)])
            continue
        raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, step, st, b if isinstance(b, dict) else {}))


async def _cover(token: str, draft: dict[str, Any], video: Path) -> str:
    """封面（可选）：成片封面或视频一帧 → JPEG ≤5MB、≥960×600 → 上传 → 地址。拿不到/传不上 → ""（不带封面照常投稿）。"""
    p = await cn.cover_jpeg(draft, video, "bl", max_bytes=COVER_MAX, min_size=COVER_MIN)
    if p is None:
        return ""
    try:
        d = await _call("cover", "POST", "/arcopen/fn/archive/cover/upload", token,
                        files={"file": (p.name, p.read_bytes(), "image/jpeg")}, attempts=2)
    except pm.PublishFailedError:
        return ""
    url = str((d or {}).get("url") or "") if isinstance(d, dict) else ""
    return url if url.startswith(("https://", "http://")) else ""


async def publish(draft: dict[str, Any]) -> dict[str, Any]:
    """投一条到 B站。返回 {ok, post_id, link, at, note} / {ok:False, manual:True, …}（没调用平台）/ {ok:False, error, …}。绝不抛。"""
    try:
        return await _publish(draft)
    except pm.PublishFailedError as f:
        return cn.fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] bilibili 发布异常: {type(exc).__name__}")
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="other"))


async def _publish(draft: dict[str, Any]) -> dict[str, Any]:
    eid = int(draft["eid"])
    pub = await connection_public(eid)
    if pub is None:
        return cn.manual(PLATFORM, "not_connected")                  # 没连/没授权：绝不调用平台
    rep = await pm.recheck(draft)
    if not rep.get("ok"):
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "guard", reason="guard_blocked"))
    if not rep.get("auto_publish_ok"):
        return cn.manual(PLATFORM, "review_pending")
    probs = settings_problems(draft)                                 # 结构性要求在认领后按真实文件查（rule_gate）
    if probs:
        return cn.manual(PLATFORM, "bl_options", probs[0])
    if not consent_ok(draft):
        return cn.manual(PLATFORM, "bl_options", MSG["consent_missing"])
    opts = bilibili_opts(draft) or {}
    key = run_key(draft)
    done = await cn.done_record(key)
    if done:
        return {"ok": True, "dedup": True, **done}
    if not await pm._claim(f"{key}:run"):
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "gate", reason="in_progress"))
    sent = False
    try:
        items = pm.media_items(draft, PLATFORM)
        cn.rule_gate(PLATFORM, draft, items)                         # 只收视频·一个·≤4GB·<5 小时（真实文件）
        video: Path = items[0]["path"]
        _rec, token, diag = await ensure_fresh(eid)
        if not token:
            await pm._unclaim(f"{key}:run")
            return cn.fail(diag or diagnose.publish_diagnose(PLATFORM, "token", reason="token_invalid"))
        utoken = await _upload(token, video)
        cover = await _cover(token, draft, video)
        sent = True
        data = await _call("submit", "POST", "/arcopen/fn/archive/add-by-utoken", token, publish=True,
                           params={"upload_token": utoken}, json_body=submit_body(draft, opts, cover), timeout=60.0)
        bv = str((data or {}).get("resource_id") or "") if isinstance(data, dict) else ""
        if not _BV.match(bv):
            raise pm.PublishFailedError(diagnose.publish_diagnose(PLATFORM, "submit", reason="result_unknown"),
                                        ambiguous=True)
        res = {"post_id": bv, "link": f"https://www.bilibili.com/video/{bv}", "at": cn.now_iso(), "platform": PLATFORM,
               "note": MSG["note_review"]}
        await cn.save_done(key, res)
        await pm._unclaim(f"{key}:run")
        cn.log("content_auto_published", platform=PLATFORM, draft=int(draft["id"]), eid=eid)
        return {"ok": True, **res}
    except pm.PublishFailedError as f:
        if not f.ambiguous:
            await pm._unclaim(f"{key}:run")                         # 平台明确拒绝/还没投 = 没投出去：允许改好后重新提交
        cn.log("content_auto_publish_failed", platform=PLATFORM, draft=int(draft["id"]), kind=f.diag.get("kind"))
        return cn.fail(f.diag)
    except Exception as exc:  # noqa: BLE001
        if not sent:
            await pm._unclaim(f"{key}:run")
        print(f"[publish] bilibili 发布异常: {type(exc).__name__}")
        return cn.fail(diagnose.publish_diagnose(PLATFORM, "publish", reason="result_unknown" if sent else "other"))


async def publish_bilibili(draft: dict[str, Any]) -> dict[str, Any]:
    return await publish(draft)


# 登记进 publish_approval.ADAPTERS / DONE_LOOKUPS
ADAPTER_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {"bilibili": publish_bilibili}
DONE_FUNCS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {"bilibili": done_record}
