"""自动发布渠道的一键连接（Facebook 主页 / Instagram / Threads）。

与私信通道（connect.py）**分开登记**：授权各管各的（同一个主页可以只开私信、只开发帖或都开），凭证存
creds 的发布表（chanpub:*），不进私信覆盖层、不进 base.CHANNELS、不进私信健康统计。

- Facebook 主页 / Instagram：同一个我方 Meta 应用、同一套授权页（FB.login），用发布专用的两个登录配置；
  中央 pickup 交出令牌的同一刻就删暂存（meta_broker）。本机拿用户令牌列主页（含 tasks，确认有 CREATE_CONTENT
  发帖权限）→ 取主页令牌 → 加密存本机。用户令牌不落盘。
- Threads：threads 自己的 OAuth（threads_broker）；本机拿到 60 天长期令牌，**刷新在本机做**（官方刷新接口不需要
  应用密钥）：令牌满 24 小时且离到期不足 50 天就刷新，失败且离到期不足 7 天提醒老板重新授权。
- 连通自检：令牌有效、发帖权限、当日发布额度（Instagram content_publishing_limit / Threads
  threads_publishing_limit 实时查）、图片视频的公网地址（本机公网地址或中央临时中转）。
- 断开：删本机令牌（发布连接没有订阅可退；要彻底解除授权需在平台设置里移除应用，界面如实告知）。

端点（全部老板专属）：
  GET  /api/dashboard/channels/publish                         三个平台：能不能连、当前连接、自动发布状态
  POST /api/dashboard/channels/publish/{key}/start             开授权会话 → launch_url
  POST /api/dashboard/channels/publish/{key}/progress          轮询：waiting / choose（选主页）/ done / failed
  POST /api/dashboard/channels/publish/{key}/choose            选定主页（Facebook / Instagram）
  POST /api/dashboard/channels/publish/{key}/selftest          连通自检
  POST /api/dashboard/channels/publish/{key}/disconnect        断开
key = facebook | instagram | threads | tiktok | youtube

TikTok：授权走 gateway/tiktok_broker（TikTok 官方授权页·说明页写明首期不接美国账号）；本机存访问令牌（1 天）+ 刷新令牌
（1 年）；刷新要应用密钥 → 经中央无状态代理（用前不足 10 分钟就刷、6 小时体检不足 7 小时顺手刷）；刷新令牌到期前 14 天
提醒老板重新授权；断开时经中央代理请 TikTok 作废授权（不通也照样删本机令牌）。

YouTube：授权走 gateway/youtube_broker（Google 官方授权页·一次授权对应一个频道）；本机存访问令牌（约 1 小时）+ 刷新令
牌；刷新要 client secret → 经中央无状态代理（中央核频道归属后才交回）。自检：授权有效（现查频道）/上传权限 / 今日发布
名额（中央账本·全体客户共用按企业分配）。断开：经中央代理撤销（先核归属），中央不通时本机直接请Google 作废（撤销不需要
client secret），并删本机缓存的 YouTube 数据。6 小时体检一律经中央刷新一次（定期确认授权仍有效）；授权失效满 7 天还没
重连 → 删本机保存的频道信息并通知老板（开发者政策：刷新不了的用户数据要删）。国内平台：
- B站 / 快手：授权走 gateway/bilibili_broker、kuaishou_broker（我方一个开放平台应用·客户授权）；本机存访问令牌 + 刷新令牌，
  刷新经中央无状态代理（中央只按「刷新令牌哈希 → 企业」核对·不存令牌）；B站每次调用的 2.0 签名也经中央（只给请求体 MD5）。
  两家都没有给第三方的「撤销授权」接口：断开 = 删本机令牌 + 请中央删对应关系，界面如实告知去平台账号设置里取消授权。
- 微信公众号：**客户自己的** AppID / AppSecret（POST …/wechat_mp/credentials·先用 stable_token 验过才存·只存本机加密·不经中央）；
- 企业微信客户朋友圈：复用本机已接入的企业微信自建应用（POST …/wecom_moments/settings 打开·可选只推给哪些成员 / 只给哪些客户标签看）；
  这两家没有授权窗口（start/progress/choose 一律 404）。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from poc_pharma.channels import base, connect, creds, diagnose, publish_meta
from poc_pharma.channels import publish_bilibili as pbl
from poc_pharma.channels import publish_kuaishou as pks
from poc_pharma.channels import publish_tiktok as ptt
from poc_pharma.channels import publish_wechat_mp as pwx
from poc_pharma.channels import publish_wecom_moments as pwm
from poc_pharma.channels import publish_youtube as pyt
from poc_pharma.channels.connect import ConnectChooseBody, ConnectSessionBody, ConnectStartBody
from poc_pharma.channels.publish_meta import STATE_LABELS, THREADS_GRAPH
from poc_pharma.dashboard_api import _boss_only

router = APIRouter()

# TikTok 接进同一套连接/自检/断开（授权走 gateway/tiktok_broker·刷新经中央无状态代理）：YouTube 同一套（授权走
# gateway/youtube_broker·刷新经中央无状态代理·名额走中央账本）：国内四家接进同一套列表/自检/断开（B站·快手走自己的授权
# 中转；公众号·企业微信是本机设置页、没有授权窗口）
PLATFORMS: tuple[str, ...] = (*publish_meta.PLATFORMS, "tiktok", "youtube",
                              "bilibili", "kuaishou", "wechat_mp", "wecom_moments")
CRED_KEY: dict[str, str] = {**publish_meta.CRED_KEY, "tiktok": ptt.CRED, "youtube": pyt.CRED,
                            "bilibili": pbl.CRED, "kuaishou": pks.CRED, "wechat_mp": pwx.CRED, "wecom_moments": pwm.CRED}
PLATFORM_NAMES: dict[str, str] = {**publish_meta.PLATFORM_NAMES, "tiktok": "TikTok", "youtube": "YouTube",
                                  "bilibili": "B站", "kuaishou": "快手",
                                  "wechat_mp": "微信公众号", "wecom_moments": "企业微信客户朋友圈"}
BROKER_CH = {"facebook": "fb_publish", "instagram": "ig_publish"}
_OWN_AUTH = {"threads": "threads", "tiktok": "tiktok", "youtube": "youtube",   # 走自己授权中转的平台（中央 /channels/{x}/start|pickup）
             "bilibili": "bilibili", "kuaishou": "kuaishou"}
_FORM = {"wechat_mp": "credentials", "wecom_moments": "wecom"}   # 本机设置页（不经中央·没有授权窗口）
_PAGE_FIELDS = "id,name,access_token,tasks,instagram_business_account{id,username}"
_DIGITS = re.compile(r"^\d{3,32}$")
REFRESH_BEFORE_S = 50 * 86400       # 离到期不足 50 天就刷新（60 天令牌·满 24 小时才能刷·官方）
REFRESH_MIN_AGE_S = 86400

# 界面固定文字（英/马译文在 i18n 词典·test_publish_meta_1018 锁）
MSG: dict[str, str] = {
    "no_key": "没有这个发布平台",
    "multi": "当前是多企业共享部署，自动发布需要在企业自己的独立实例上连接",
    "no_enc": "本机还没有配置加密密钥，为安全起见暂不保存平台令牌，请联系服务台",
    "no_broker": "本机没有连接服务商中心，暂时不能连接自动发布",
    "broker_down": "暂时连不上服务商中心，请稍后再试",
    "soon": "即将开放：服务商正在完成平台审核",
    "too_many": "尝试次数太多，请一小时后再试",
    "pick_page": "请从列表里选择一个主页",
    "not_connected": "这个平台还没有连接自动发布",
    "disconnected": "已断开：本机已删除发布令牌，之后不会再自动发布到这个平台。如需彻底解除授权，"
                    "请到 Facebook（或 Threads）的「设置 → 应用和网站」里移除本应用",
    "relay_note": "本机没有公网地址：发图片和视频时会经服务商中心临时中转，发布结束即删除",
    "chk_token": "授权有效",
    "chk_tasks": "发帖权限",
    "chk_quota": "今日发布额度",
    "chk_media": "图片和视频的公网地址",
    "via_local": "本机公网地址",
    "via_relay": "经服务商中心临时中转",
    "expiring": "{name} 的自动发布授权将在 {days} 天后到期，请在「系统状态 → 发布渠道」里重新授权。",
    "broken": "{name} 的自动发布连接异常：{title}。{next}",
    "revoked": "{name} 的自动发布授权已在平台侧被移除，本机已删除令牌。如需继续自动发布，请重新连接。",
    "disconnected_tiktok": "已断开：本机已删除 TikTok 发布令牌，并已请 TikTok 作废这次授权，之后不会再自动发布到 TikTok。"
                           "如需确认，可在 TikTok App「设置和隐私 → 安全 → 管理应用权限」里查看",
    "disconnected_tiktok_local": "已断开：本机已删除 TikTok 发布令牌，之后不会再自动发布到 TikTok。如需彻底解除授权，"
                                 "请在 TikTok App「设置和隐私 → 安全 → 管理应用权限」里移除本应用",
    "chk_settings": "账号发帖设置",
    "tt_relay_only": "TikTok 只从服务商验证过的地址取图片和视频：一律经服务商中心临时中转，发布结束即删除",
    # YouTube
    "yt_note": "授权只用于把老板在内容中心预览确认过的视频上传到这个频道；不会读取评论或私信，也不会删除你的视频",
    "yt_media_note": "视频由本机直接上传到 YouTube（网络中断会从断点接着传），不经过服务商中心",
    "yt_quota_note": "服务商所有客户共用 YouTube 每天的发布名额，按企业公平分配；太平洋时间每天 0 点（北京时间 15 点或 16 点）重置",
    "yt_public_note": "服务商的 YouTube 接口审核完成前，只能发「不公开」或「私享」的视频",
    "chk_yt_quota": "今日发布名额",
    "disconnected_youtube": "已断开：本机已删除 YouTube 发布令牌和缓存的频道信息，并已请 Google 作废这次授权，之后不会再自动发布到 YouTube。"
                            "注意：同一个 Google 账号如果还连在其它地方的 Lucia 上，也会一起断开",
    "disconnected_youtube_local": "已断开：本机已删除 YouTube 发布令牌和缓存的频道信息，之后不会再自动发布到 YouTube。"
                                  "如需彻底解除授权，请到 Google 账号的「第三方应用和服务」里移除本应用",
    "yt_purged": "{name} 的授权失效已超过 7 天，本机已删除保存的频道信息。如需继续自动发布，请重新连接。",
    # 国内平台
    "no_wecom": "本机还没有接入企业微信：请先在「系统状态 → 渠道」里接通企业微信",
    "bl_note": "投稿会进入 B站审核，审核通过后才公开；非正式会员每天最多投 5 个稿件",
    "ks_note": "请只发本企业原创的视频：快手说明，账号被封禁通常是因为发布非原创视频",
    "wx_note": "填写你自己公众号的开发者凭证：只加密保存在本机，不经过服务商；本机的公网 IP 要加进公众号的 IP 白名单",
    "wx_note2": "接口发布只给企业主体、已完成微信认证的公众号",
    "wm_note": "企业微信把发表任务推给成员，成员在企业微信里确认后才发到客户朋友圈",
    "bad_appid": "AppID 格式不对：应以 wx 开头，共 18 位",
    "bad_secret": "AppSecret 格式不对：应为 32 位字母和数字",
    "bad_userid": "成员账号格式不对",
    "bad_tag": "客户标签编号格式不对",
    "chk_wecom": "本机已接入企业微信",
    "chk_wecom_token": "调用凭证有效",
    "chk_contact": "客户联系接口权限",
    "disconnected_bilibili": "已断开：本机已删除 B站发布令牌，之后不会再自动投稿到 B站。"
                             "如需彻底解除授权，请在 B站的账号设置里取消对本应用的授权",
    "disconnected_kuaishou": "已断开：本机已删除快手发布令牌，之后不会再自动发布到快手。"
                             "如需彻底解除授权，请在快手 App 的设置里取消对本应用的授权",
    "disconnected_wechat_mp": "已断开：本机已删除公众号的开发者凭证，公众号改为下载素材包手动发。"
                              "如担心凭证泄露，可以到微信公众平台重置 AppSecret",
    "disconnected_wecom": "已关闭：以后不再通过企业微信给成员推客户朋友圈任务，改为成员在企业微信里手动发",
}


class WechatCredBody(BaseModel):
    """客户自己公众号的开发者凭证（微信公众平台「设置与开发 → 开发接口管理 → 基本配置」）。"""
    app_id: str = Field(max_length=40)
    app_secret: str = Field(max_length=80)


class MomentsSettingsBody(BaseModel):
    """用企业微信发客户朋友圈：可选只推给哪些成员（userid）/ 只给哪些客户标签看（企业客户标签编号）；都不填 = 应用可见范围全员。"""
    sender_userids: list[str] = Field(default_factory=list, max_length=1000)
    tag_ids: list[str] = Field(default_factory=list, max_length=100)


def _plat(key: str) -> str:
    if key not in PLATFORMS:
        raise HTTPException(status_code=404, detail=MSG["no_key"])
    return key


def _threads_url(path: str) -> str:
    return f"{THREADS_GRAPH}/v1.0/{path.lstrip('/')}"


async def _threads_get(path: str, token: str, params: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    """Threads 读接口（令牌放 Authorization 头）。网络异常 → (0, {})。"""
    try:
        async with base.http_client(timeout=15.0) as c:
            r = await c.get(_threads_url(path), params=params, headers={"Authorization": f"Bearer {token}"})
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
            return r.status_code, d if isinstance(d, dict) else {}
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] Threads 请求失败: {type(exc).__name__}")
        return 0, {}


_CFG_FAIL: dict[str, float] = {"at": -1e9}


async def _config() -> dict[str, Any] | None:
    try:
        return await asyncio.wait_for(connect.broker_config(), timeout=8.0)
    except Exception:  # noqa: BLE001
        return None


def _why_unavailable(key: str, cfg: dict[str, Any] | None) -> tuple[str, bool]:
    """(不能连的原因, 是不是「即将开放」)。空串 = 能连。"""
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return MSG["multi"], False
    if not creds.encryption_ready():
        return MSG["no_enc"], False
    if key == "wechat_mp":           # 客户自己的凭证：不经中央，本机能加密保存就能配
        return "", False
    if key == "wecom_moments":
        from poc_pharma.wecom import moments as wm
        return ("", False) if wm.configured() else (MSG["no_wecom"], False)
    if not connect.broker_base():
        from poc_pharma.shared import edition
        return edition.own_app_or(MSG["no_broker"]), False
    if cfg is None:
        return MSG["broker_down"], False
    ch = _OWN_AUTH.get(key) or BROKER_CH[key]
    if not (cfg.get("available") or {}).get(ch):
        return MSG["soon"], True
    return "", False


async def auto_status(eid: int | None) -> dict[str, dict[str, Any]]:
    """内容中心用：每个平台 自动发布可用 / 即将开放 / 未连接（不含任何令牌）。拿中央配置最多等 3 秒。"""
    conns = await creds.load_all_publish_public(int(eid)) if eid else {}
    cfg: dict[str, Any] | None = None
    if time.monotonic() - float(_CFG_FAIL["at"]) > 60:   # 中央刚连不上：一分钟内不再等（内容中心页面别被拖慢）
        try:
            cfg = await asyncio.wait_for(connect.broker_config(), timeout=3.0)
        except Exception:  # noqa: BLE001
            cfg = None
        if cfg is None and connect.broker_base():
            _CFG_FAIL["at"] = time.monotonic()
    out: dict[str, dict[str, Any]] = {}
    for p in PLATFORMS:
        c = conns.get(CRED_KEY[p])
        why, soon = _why_unavailable(p, cfg)
        if c and c.get("status") != "error":
            state, reason = "auto", ""
        elif soon:
            state, reason = "coming_soon", why
        else:
            state, reason = "not_connected", why or (diagnose.KINDS["token_invalid"][0] if c else "")
        out[p] = {"state": state, "label": STATE_LABELS[state], "reason": reason,
                  "account": (c or {}).get("label") or ""}
    return out


async def auto_channels(eid: int | None) -> frozenset[str]:
    """这家企业**确定会走官方接口自动发布**的平台（与适配器口径一致·不等中央配置·不调平台）：
    Meta 三家 = 有发布连接、且不是「授权已失效」（publish_meta._connection 同口径）；TikTok = 有连接
    （publish_tiktok.connection_public / auto_ready 同口径）。多企业共享部署 → 空（那里一律手动）。
    内容中心据此定每个平台块是「自动发布」还是「手动发布」，提交审批时只拦自动发布平台的硬性问题。"""
    from poc_pharma.shared import tenant
    if not eid or tenant.is_multi_tenant_sync():
        return frozenset()
    conns = await creds.load_all_publish_public(int(eid))
    out: set[str] = set()
    for p in PLATFORMS:
        c = conns.get(CRED_KEY[p])
        if not c:
            continue
        if p in publish_meta.PLATFORMS and c.get("status") == "error" and \
                (c.get("last_check") or {}).get("kind") == "token_invalid":
            continue
        if p == "wecom_moments":           # 本机企业微信接入被撤掉了 = 适配器也不会建任务 → 按手动
            from poc_pharma.wecom import moments as wm
            if not wm.configured():
                continue
        out.add(p)
    return frozenset(out)


# 平台内部账号编号 / 我方对应哈希：前端用不上，不往界面送（不是密钥，但少给一样是一样）
_UI_HIDDEN_ASSETS = frozenset({"open_id", "tt_user", "threads_user", "yt_user", "openid", "bl_user", "ks_user", "app_id"})


def _for_ui(c: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(c, dict):
        return c
    a = c.get("assets")
    if not isinstance(a, dict):
        return c
    return {**c, "assets": {k: v for k, v in a.items() if k not in _UI_HIDDEN_ASSETS}}


# ── 选项 ──────────────────────────────────────────────────────────────────
@router.get("/api/dashboard/channels/publish")
async def publish_options(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import tenant
    multi = tenant.is_multi_tenant_sync()
    eid = None if multi else await tenant.own_eid()
    conns = await creds.load_all_publish_public(int(eid)) if eid else {}
    cfg = None if multi else await _config()
    status = await auto_status(eid)
    out = []
    for p in PLATFORMS:
        why, soon = _why_unavailable(p, cfg)
        row = {"key": p, "name": PLATFORM_NAMES[p], "method": _OWN_AUTH.get(p) or _FORM.get(p) or "facebook",
               "available": not why, "unavailable_reason": why, "coming_soon": soon,
               "auto": status[p], "connection": _for_ui(conns.get(CRED_KEY[p]))}
        if p == "tiktok":    # 首期不接美国账号（接口拿不到账号地区·只能写明）+ 素材一律经中央中转
            row.update(note=ptt.MSG["us_note"], media_note=MSG["tt_relay_only"])
        elif p == "youtube":   # 只发确认过的视频 / 本机直传 / 名额全体共用（+ 审核前只能不公开·私享）
            row.update(note=MSG["yt_note"], media_note=MSG["yt_media_note"], quota_note=MSG["yt_quota_note"])
            if cfg is not None and not cfg.get("youtube_public"):
                row["public_note"] = MSG["yt_public_note"]
        elif p == "bilibili":
            row.update(note=MSG["bl_note"])
        elif p == "kuaishou":
            row.update(note=MSG["ks_note"])
        elif p == "wechat_mp":
            row.update(note=MSG["wx_note"], media_note=MSG["wx_note2"])
        elif p == "wecom_moments":
            row.update(note=MSG["wm_note"])
        out.append(row)
    media = ("local" if _public_media() else "relay" if (cfg or {}).get("media_relay") else "")
    return {"platforms": out, "media_path": media,
            "media_note": MSG["relay_note"] if media == "relay" else ""}


def _public_media() -> bool:
    from poc_pharma.channels.publish_media import public_base
    return bool(public_base())


# ── 开授权会话 ─────────────────────────────────────────────────────────────
@router.post("/api/dashboard/channels/publish/{key}/start")
async def publish_start(key: str, body: ConnectStartBody | None = None,
                        user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    p = _plat(key)
    if p in _FORM:              # 公众号 / 企业微信：本机设置页，没有授权窗口
        raise HTTPException(status_code=404, detail=MSG["no_key"])
    eid = await connect._eid_for(user)
    if not creds.encryption_ready():
        raise HTTPException(status_code=409, detail=MSG["no_enc"])
    if not connect.broker_base():
        from poc_pharma.shared import edition
        raise HTTPException(status_code=409, detail=edition.own_app_or(MSG["no_broker"]))
    who = connect._who(user)
    lang = (body.lang if body else None) or "zh"
    path = f"/channels/{_OWN_AUTH[p]}/start" if p in _OWN_AUTH else "/channels/meta/start"
    payload: dict[str, Any] = {"initiator": f"{eid}:{who}", "lang": lang}
    if p not in _OWN_AUTH:
        payload["channel"] = BROKER_CH[p]
    st, d = await connect._broker("POST", path, payload)
    if st == 409:
        raise HTTPException(status_code=409, detail=MSG["soon"])
    if st == 429:
        raise HTTPException(status_code=429, detail=MSG["too_many"])
    sid = str(d.get("session") or "")
    launch = str(d.get("launch_url") or "")
    if st != 200 or not re.match(r"^[A-Za-z0-9_-]{16,64}$", sid) or not launch.startswith("https://"):
        raise HTTPException(status_code=502, detail=MSG["broker_down"])
    await base.kv_set(f"chanconn:sess:{sid}", json.dumps({"eid": eid, "who": who, "ch": CRED_KEY[p],
                                                          "at": int(time.time())}), connect.SESSION_TTL)
    connect._log("publish_connect_start", channel=p, operator=who)
    return {"session": sid, "launch_url": launch, "expires_in": int(d.get("expires_in") or 900)}


async def _bundle(p: str, sid: str) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """取授权结果：本机先看有没有已取回的（中央交出即删·取回后本机加密暂存 20 分钟，网络抖动可接着走）。
    返回 (状态, 授权包, 失败诊断)。"""
    from poc_pharma.shared import field_crypto
    blob = await base.kv_get(f"chanpub:bundle:{sid}")
    if blob:
        try:
            got = json.loads(field_crypto.decrypt(blob))
            if isinstance(got, dict) and got.get("token"):
                return "ready", got, None
        except (TypeError, ValueError):
            pass
    path = f"/channels/{_OWN_AUTH[p]}/pickup" if p in _OWN_AUTH else "/channels/meta/pickup"
    st, d = await connect._broker("POST", path, {"session": sid})
    ch = f"{p}_publish"
    if st == 0 or st >= 500:
        return "waiting", None, None
    if st in (404, 410):
        return "failed", None, await diagnose.diagnose(ch, "authorize", reason="expired")
    if st != 200:
        return "failed", None, await diagnose.diagnose(ch, "authorize", st, d)
    status = str(d.get("status") or "")
    if status == "waiting":
        return "waiting", None, None
    if status == "failed":
        err = connect._dict(d.get("error"))
        reason = str(err.get("reason") or "")
        step = str(err.get("step") or "authorize")
        if p == "tiktok":       # TikTok 错误码表与 Graph 不同：按 TikTok 码表确定性判
            return "failed", None, await diagnose.tiktok_diagnose(
                step, int(err.get("status") or 0), connect._dict(err.get("body")),
                reason=reason if reason in diagnose.KINDS else "")
        if p == "youtube":      # Google 错误形状（error.errors[].reason / OAuth error 串）：按原因码确定性判
            return "failed", None, await diagnose.youtube_diagnose(
                step, int(err.get("status") or 0), connect._dict(err.get("body")),
                reason=reason if reason in diagnose.KINDS else "")
        if p in ("bilibili", "kuaishou"):     # 国内平台：各自码表确定性判
            return "failed", None, await diagnose.cn_diagnose(
                p, step, int(err.get("status") or 0), connect._dict(err.get("body")),
                reason=reason if reason in diagnose.KINDS else "")
        return "failed", None, await diagnose.diagnose(
            ch, step, int(err.get("status") or 0), connect._dict(err.get("body")),
            reason=reason if reason in diagnose.KINDS else "")
    bundle = connect._dict(d.get("bundle"))
    if status != "ready" or not bundle.get("token"):
        return "failed", None, await diagnose.diagnose(ch, "authorize", reason="expired")
    enc = field_crypto.encrypt(json.dumps(bundle))
    if enc.startswith("enc:"):
        await base.kv_set(f"chanpub:bundle:{sid}", enc, connect.SESSION_TTL)
    return "ready", bundle, None


@router.post("/api/dashboard/channels/publish/{key}/progress")
async def publish_progress(key: str, body: ConnectSessionBody,
                           user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    p = _plat(key)
    if p in _FORM:
        raise HTTPException(status_code=404, detail=MSG["no_key"])
    eid = await connect._eid_for(user)
    who = connect._who(user)
    await connect._sess_get(body.session, eid, who, CRED_KEY[p])
    sid = body.session
    cached = await base.kv_get(f"chanconn:result:{sid}")
    if cached:
        return dict(json.loads(cached))
    if not await connect._lock(sid):
        return {"status": "working"}
    try:
        st, bundle, diag = await _bundle(p, sid)
        if st == "waiting":
            return {"status": "waiting"}
        if bundle is None:
            return await connect._remember(sid, connect._failed(diag or {}))
        res = (await _finish_threads(eid, who, bundle) if p == "threads"
               else await _finish_tiktok(eid, who, bundle) if p == "tiktok"
               else await _finish_youtube(eid, who, bundle) if p == "youtube"
               else await _finish_bilibili(eid, who, bundle) if p == "bilibili"
               else await _finish_kuaishou(eid, who, bundle) if p == "kuaishou"
               else await _pages_step(eid, who, sid, p, bundle))
        if res.get("status") == "done":
            await connect._remember(sid, res)
        if res.get("status") in ("done", "choose") or sid_failed_final(res):
            r = await base.redis()
            await r.delete(f"chanpub:bundle:{sid}")     # 用完即删本机暂存（选主页那步的暂存在 pend 里）
        return res
    finally:
        await connect._unlock(sid)


def sid_failed_final(res: dict[str, Any]) -> bool:
    """失败里「重试也没用」的（授权本身不对）：清掉暂存；网络类失败留着，下次轮询接着走。"""
    kind = str((res.get("diagnosis") or {}).get("kind") or "")
    return res.get("status") == "failed" and kind not in ("network", "rate_limited", "other")


# ── Facebook / Instagram：列主页 → 选 → 存主页令牌 ─────────────────────────────
async def _list_pages(token: str, granted: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    st, d = await connect._graph("GET", "me/accounts", token, params={"fields": _PAGE_FIELDS, "limit": 100})
    if not connect._ok(st, d):
        return [], {"st": st, "d": d}
    rows = [x for x in (d.get("data") or []) if isinstance(x, dict) and _DIGITS.match(str(x.get("id") or ""))]
    if not rows:     # 系统用户令牌有时列不出 → 按授权范围里的主页逐个读
        for pid in [str(x) for x in (granted.get("page") or []) if _DIGITS.match(str(x))][:20]:
            pst, pd = await connect._graph("GET", pid, token, params={"fields": _PAGE_FIELDS})
            if connect._ok(pst, pd) and pd.get("access_token"):
                rows.append(pd)
    return rows, None


def _can_post(page: dict[str, Any]) -> bool:
    """主页 tasks 含 CREATE_CONTENT 才能发帖（官方要求）；平台没给 tasks（系统用户令牌常见）→ 不拦，交给自检。"""
    tasks = page.get("tasks")
    return not isinstance(tasks, list) or "CREATE_CONTENT" in [str(t) for t in tasks]


async def _pages_step(eid: int, who: str, sid: str, p: str, bundle: dict[str, Any]) -> dict[str, Any]:
    ch = f"{p}_publish"
    pages, err = await _list_pages(str(bundle["token"]), bundle.get("granted") or {})
    if err is not None:
        return connect._failed(await diagnose.diagnose(ch, "pages", err["st"], err["d"]))   # 不缓存：可以重试
    pages = [x for x in pages if x.get("access_token")]
    if p == "instagram":
        pages = [x for x in pages if isinstance(x.get("instagram_business_account"), dict)
                 and (x["instagram_business_account"] or {}).get("id")]
        if not pages:
            return await connect._remember(sid, connect._failed(await diagnose.diagnose(ch, "pages",
                                                                                        reason="ig_not_linked")))
    else:
        pages = [x for x in pages if _can_post(x)]
    if not pages:
        return await connect._remember(sid, connect._failed(await diagnose.diagnose(ch, "pages",
                                                                                    reason="permission_missing")))
    if len(pages) == 1:
        return await connect._remember(sid, await _finish_page(eid, who, p, bundle, pages[0]))
    from poc_pharma.shared import field_crypto
    blob = field_crypto.encrypt(json.dumps({"bundle": bundle, "pages": pages}))
    if not blob.startswith("enc:"):
        return connect._failed(await diagnose.diagnose(ch, "pages", reason="other"))
    await base.kv_set(f"chanconn:pend:{sid}", blob, connect.SESSION_TTL)
    return {"status": "choose", "pages": [connect._page_view(x) for x in pages][:50]}


@router.post("/api/dashboard/channels/publish/{key}/choose")
async def publish_choose(key: str, body: ConnectChooseBody,
                         user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    p = _plat(key)
    if p in _OWN_AUTH or p in _FORM:     # Threads / TikTok / B站 / 快手授权的是一个账号；公众号 / 企业微信没有授权窗口
        raise HTTPException(status_code=404, detail=MSG["no_key"])
    eid = await connect._eid_for(user)
    who = connect._who(user)
    await connect._sess_get(body.session, eid, who, CRED_KEY[p])
    sid = body.session
    cached = await base.kv_get(f"chanconn:result:{sid}")
    if cached:
        return dict(json.loads(cached))
    blob = await base.kv_get(f"chanconn:pend:{sid}")
    from poc_pharma.shared import field_crypto
    try:
        pend = json.loads(field_crypto.decrypt(blob)) if blob else None
    except (TypeError, ValueError):
        pend = None
    if not isinstance(pend, dict):
        return connect._failed(await diagnose.diagnose(f"{p}_publish", "pages", reason="expired"))
    page = next((x for x in pend.get("pages") or [] if str(x.get("id")) == body.page_id), None)
    if page is None:
        raise HTTPException(status_code=400, detail=MSG["pick_page"])
    if not await connect._lock(sid):
        return {"status": "working"}
    try:
        res = await _finish_page(eid, who, p, pend.get("bundle") or {}, page)
    finally:
        await connect._unlock(sid)
    if res.get("status") == "done":
        r = await base.redis()
        await r.delete(f"chanconn:pend:{sid}")
        await r.delete(f"chanpub:bundle:{sid}")
    return await connect._remember(sid, res)


async def _finish_page(eid: int, who: str, p: str, bundle: dict[str, Any], page: dict[str, Any]) -> dict[str, Any]:
    page_id, page_token = str(page.get("id")), str(page.get("access_token") or "")
    ig = connect._dict(page.get("instagram_business_account"))
    assets: dict[str, Any] = {"page_id": page_id, "page_name": str(page.get("name") or ""),
                              "fb_user": str(bundle.get("u") or "")}
    if isinstance(page.get("tasks"), list):
        assets["tasks"] = [str(t) for t in page["tasks"]][:20]
    if p == "instagram":
        if not ig.get("id"):
            return connect._failed(await diagnose.diagnose("instagram_publish", "pages", reason="ig_not_linked"))
        assets.update(ig_id=str(ig["id"]), ig_username=str(ig.get("username") or ""))
    label = f"@{assets['ig_username']}" if p == "instagram" and assets.get("ig_username") else assets["page_name"]
    record = {"method": "facebook", "relay": False, "label": label, "assets": assets, "connected_by": who,
              "connected_at": int(time.time()), "expires_at": int(bundle.get("expires_at") or 0),
              "scopes": list(bundle.get("scopes") or [])[:40], "status": "ok"}
    return await _save_and_check(eid, p, record, {"token": page_token})


async def _finish_threads(eid: int, who: str, bundle: dict[str, Any]) -> dict[str, Any]:
    token = str(bundle.get("token") or "")
    uid = str(bundle.get("user_id") or "")
    st, me = await _threads_get("me", token, {"fields": "id,username"})
    if not connect._ok(st, me) or str(me.get("id") or "") != uid:
        return connect._failed(await diagnose.diagnose("threads_publish", "verify", st, me))
    username = str(me.get("username") or "")
    record = {"method": "threads", "relay": False, "label": f"@{username}" if username else "",
              "assets": {"user_id": uid, "username": username, "threads_user": str(bundle.get("u") or "")},
              "connected_by": who, "connected_at": int(time.time()),
              "refreshed_at": int(bundle.get("issued_at") or time.time()),
              "expires_at": int(bundle.get("expires_at") or 0), "scopes": list(bundle.get("scopes") or [])[:10],
              "status": "ok"}
    return await _save_and_check(eid, "threads", record, {"token": token})


async def _finish_tiktok(eid: int, who: str, bundle: dict[str, Any]) -> dict[str, Any]:
    """TikTok：用新令牌现查账号资料（核对令牌真能用 + 拿昵称/用户名作显示名）→ 两把令牌加密存本机。
    首期不接美国账号：官方接口拿不到账号所在地区（/business/get/ 只有粉丝地区分布），不硬判——连接页与选项里写明。"""
    token, refresh = str(bundle.get("token") or ""), str(bundle.get("refresh") or "")
    oid = str(bundle.get("open_id") or "")
    if not token or not refresh or not oid:
        return connect._failed(await diagnose.tiktok_diagnose("verify", reason="expired"))
    st, d = await ptt.account_profile(token, oid)
    if not ptt.tt_ok(st, d):
        return connect._failed(await diagnose.tiktok_diagnose("verify", st, d))
    pd = ptt._data(d)
    username, display = str(pd.get("username") or ""), str(pd.get("display_name") or "")
    scopes = [str(s) for s in bundle.get("scopes") or []][:60]
    record = {"method": "tiktok", "relay": False, "label": f"@{username}" if username else display,
              "assets": {"open_id": oid, "username": username, "display_name": display,
                         "tt_user": str(bundle.get("u") or ""),
                         "refresh_expires_at": int(bundle.get("refresh_expires_at") or 0)},
              "connected_by": who, "connected_at": int(time.time()),
              "refreshed_at": int(bundle.get("issued_at") or time.time()),
              "expires_at": int(bundle.get("expires_at") or 0), "scopes": scopes, "status": "ok"}
    return await _save_and_check(eid, "tiktok", record, {"token": token, "refresh": refresh})


async def _finish_youtube(eid: int, who: str, bundle: dict[str, Any]) -> dict[str, Any]:
    """YouTube：中央授权时已现查过频道（channels.list mine=true）并随授权包交来；本机直接存（两把令牌加密）后跑一次自检
    （自检经中央刷新时会再核一次频道归属）。一次授权 = 一个频道（品牌账号在 Google 授权页里选）。"""
    token, refresh = str(bundle.get("token") or ""), str(bundle.get("refresh") or "")
    cid = str(bundle.get("channel_id") or "")
    if not token or not refresh or not cid:
        return connect._failed(await diagnose.youtube_diagnose("verify", reason="expired"))
    title = str(bundle.get("channel_title") or "")
    record = {"method": "youtube", "relay": False, "label": title or str(bundle.get("custom_url") or ""),
              "assets": {"channel_id": cid, "channel_title": title, "custom_url": str(bundle.get("custom_url") or ""),
                         "thumb_url": str(bundle.get("thumb_url") or ""), "country": str(bundle.get("country") or ""),
                         "yt_user": str(bundle.get("u") or "")},
              "connected_by": who, "connected_at": int(time.time()),
              "refreshed_at": int(bundle.get("issued_at") or time.time()),
              "expires_at": int(bundle.get("expires_at") or 0),
              "scopes": [str(s) for s in bundle.get("scopes") or []][:20], "status": "ok"}
    return await _save_and_check(eid, "youtube", record, {"token": token, "refresh": refresh})


async def _youtube_selftest(eid: int, rec: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """YouTube 自检：授权有效（必要时经中央刷新·中央交回前已核频道归属）/ 上传权限（授权范围含 youtube.upload）/
    今日发布名额（中央账本）。不调 videos.insert，不花上传名额。"""
    checks: list[dict[str, Any]] = []
    rec2, token, diag = await pyt.ensure_fresh(eid)
    cur = rec2 or rec
    a = cur.get("assets") or {}
    if not token:
        checks.append(connect._check("token", MSG["chk_token"], False))
        return checks, diag or await diagnose.youtube_diagnose("token", reason="token_invalid")
    checks.append(connect._check("token", MSG["chk_token"], True, str(a.get("channel_title") or cur.get("label") or "")))
    fail: dict[str, Any] | None = None
    can_post = pyt.SCOPE_UPLOAD in [str(s) for s in cur.get("scopes") or []]
    checks.append(connect._check("tasks", MSG["chk_tasks"], can_post))
    if not can_post:
        fail = await diagnose.youtube_diagnose("scope", reason="permission_missing")
    q = await pyt.quota_view()
    left = q.get("left") if q else None
    checks.append(connect._check("quota", MSG["chk_yt_quota"], None if q is None else bool(left),
                                 f"{left}/{q.get('share')}" if q else ""))
    if q is not None and not left and fail is None:
        fail = await diagnose.youtube_diagnose("quota", reason="yt_quota")
    return checks, fail


async def _finish_bilibili(eid: int, who: str, bundle: dict[str, Any]) -> dict[str, Any]:
    """B站：中央换令牌时已用新令牌查过账号（openid·昵称）→ 两把令牌加密存本机 → 连通自检（签名 + 账号 + 分区表）。"""
    token, refresh = str(bundle.get("token") or ""), str(bundle.get("refresh") or "")
    if not token or not refresh or not bundle.get("openid"):
        return connect._failed(await diagnose.cn_diagnose("bilibili", "verify", reason="expired"))
    name = str(bundle.get("name") or "")[:80]
    record = {"method": "bilibili", "relay": False, "label": name,
              "assets": {"name": name, "bl_user": str(bundle.get("u") or "")},
              "connected_by": who, "connected_at": int(time.time()),
              "refreshed_at": int(bundle.get("issued_at") or time.time()),
              "expires_at": int(bundle.get("expires_at") or 0),
              "scopes": [str(s) for s in bundle.get("scopes") or []][:40], "status": "ok"}
    return await _save_and_check(eid, "bilibili", record, {"token": token, "refresh": refresh})


async def _finish_kuaishou(eid: int, who: str, bundle: dict[str, Any]) -> dict[str, Any]:
    """快手：两把令牌 + 应用编号（发视频接口要 app_id·不是密钥）加密存本机 → 连通自检。"""
    token, refresh = str(bundle.get("token") or ""), str(bundle.get("refresh") or "")
    if not token or not refresh or not bundle.get("open_id") or not bundle.get("app_id"):
        return connect._failed(await diagnose.cn_diagnose("kuaishou", "verify", reason="expired"))
    name = str(bundle.get("name") or "")[:80]
    record = {"method": "kuaishou", "relay": False, "label": name,
              "assets": {"name": name, "ks_user": str(bundle.get("u") or ""), "app_id": str(bundle["app_id"]),
                         "refresh_expires_at": int(bundle.get("refresh_expires_at") or 0)},
              "connected_by": who, "connected_at": int(time.time()),
              "refreshed_at": int(bundle.get("issued_at") or time.time()),
              "expires_at": int(bundle.get("expires_at") or 0),
              "scopes": [str(s) for s in bundle.get("scopes") or []][:40], "status": "ok"}
    return await _save_and_check(eid, "kuaishou", record, {"token": token, "refresh": refresh})


async def _bilibili_selftest(eid: int, rec: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """B站自检：授权有效（必要时经中央刷新·签名经中央）/ 投稿权限（授权范围含 ARC_BASE·分区表查得到）。"""
    checks: list[dict[str, Any]] = []
    rec2, token, diag = await pbl.ensure_fresh(eid)
    if not token:
        checks.append(connect._check("token", MSG["chk_token"], False))
        return checks, diag or await diagnose.cn_diagnose("bilibili", "token", reason="token_invalid")
    st, d = await pbl.account_info(token)
    data = d.get("data") if pbl.bl_ok(st, d) and isinstance(d.get("data"), dict) else {}
    checks.append(connect._check("token", MSG["chk_token"], pbl.bl_ok(st, d), str((data or {}).get("name") or "")))
    fail = None if pbl.bl_ok(st, d) else await diagnose.cn_diagnose(
        "bilibili", "token", st, d, reason=str(d.get("reason") or "") if st == 0 else "")
    can_post = "ARC_BASE" in [str(s) for s in (rec2 or rec).get("scopes") or []]
    tree, perr = await pbl.partitions(eid, token) if can_post else ([], None)
    checks.append(connect._check("tasks", MSG["chk_tasks"], can_post and bool(tree)))
    if fail is None and not can_post:
        fail = await diagnose.cn_diagnose("bilibili", "scope", reason="permission_missing")
    if fail is None and perr is not None:
        fail = perr
    return checks, fail


async def _kuaishou_selftest(eid: int, rec: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """快手自检：授权有效（必要时经中央刷新）/ 发视频权限（授权范围含 user_video_publish）。"""
    checks: list[dict[str, Any]] = []
    rec2, token, diag = await pks.ensure_fresh(eid)
    if not token:
        checks.append(connect._check("token", MSG["chk_token"], False))
        return checks, diag or await diagnose.cn_diagnose("kuaishou", "token", reason="token_invalid")
    app_id = str(((rec2 or rec).get("assets") or {}).get("app_id") or "")
    st, d = await pks.user_info(token, app_id)
    ui = d.get("user_info") if pks.ks_ok(st, d) and isinstance(d.get("user_info"), dict) else {}
    checks.append(connect._check("token", MSG["chk_token"], pks.ks_ok(st, d), str((ui or {}).get("name") or "")))
    fail = None if pks.ks_ok(st, d) else await diagnose.cn_diagnose("kuaishou", "token", st, d)
    can_post = "user_video_publish" in [str(s) for s in (rec2 or rec).get("scopes") or []]
    checks.append(connect._check("tasks", MSG["chk_tasks"], can_post))
    if fail is None and not can_post:
        fail = await diagnose.cn_diagnose("kuaishou", "scope", reason="permission_missing")
    return checks, fail


async def _tiktok_selftest(eid: int, rec: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """TikTok 自检：授权有效（必要时经中央刷新）/ 发帖权限（授权范围含 video.publish）/ 账号发帖设置可读 / 素材中转可用。"""
    checks: list[dict[str, Any]] = []
    rec2, token, diag = await ptt.ensure_fresh(eid)
    oid = str(((rec2 or rec).get("assets") or {}).get("open_id") or "")
    if not token:
        checks.append(connect._check("token", MSG["chk_token"], False))
        return checks, diag or await diagnose.tiktok_diagnose("token", reason="token_invalid")
    fail: dict[str, Any] | None = None
    st, d = await ptt.account_profile(token, oid)
    pd = ptt._data(d)
    name = f"@{pd.get('username')}" if pd.get("username") else str(pd.get("display_name") or "")
    checks.append(connect._check("token", MSG["chk_token"], ptt.tt_ok(st, d), name))
    if not ptt.tt_ok(st, d):
        fail = await diagnose.tiktok_diagnose("token", st, d)
    scopes = [str(s) for s in (rec2 or rec).get("scopes") or []]
    can_post = "video.publish" in scopes
    checks.append(connect._check("tasks", MSG["chk_tasks"], can_post))
    if not can_post and fail is None:
        fail = await diagnose.tiktok_diagnose("scope", reason="permission_missing")
    st2, d2 = await ptt.account_settings(token, oid)
    checks.append(connect._check("settings", MSG["chk_settings"], ptt.tt_ok(st2, d2)))
    if not ptt.tt_ok(st2, d2) and fail is None:
        fail = await diagnose.tiktok_diagnose("settings", st2, d2)
    cfg = await _config()
    via = "local" if ptt.local_media_verified() and _public_media() else \
        "relay" if (cfg or {}).get("media_relay") else ""
    checks.append(connect._check("media", MSG["chk_media"], bool(via),
                                 MSG["via_local"] if via == "local" else MSG["via_relay"] if via else ""))
    if not via and fail is None:
        fail = await diagnose.tiktok_diagnose("media", reason="network")     # 中央中转暂不可用（不通/没配）
    return checks, fail


async def _save_and_check(eid: int, p: str, record: dict[str, Any], sec: dict[str, str]) -> dict[str, Any]:
    key = CRED_KEY[p]
    try:
        await creds.save(eid, key, record, sec)
    except creds.NotEncryptedError:
        return connect._failed(await diagnose.diagnose(key, "save", reason="other"))
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] 保存发布连接失败: {type(exc).__name__}")
        return connect._failed(await diagnose.diagnose(key, "save", reason="other"))
    connect._log("publish_connected", channel=p, operator=record.get("connected_by"))
    res = await run_selftest(eid, p)
    return {"status": "done", "channel": p, "connection": _for_ui(res.get("connection")), "checks": res["checks"],
            "diagnosis": res.get("diagnosis")}


# ── 连通自检 ──────────────────────────────────────────────────────────────
def _quota_row(d: dict[str, Any]) -> tuple[int | None, int | None]:
    rows = d.get("data") if isinstance(d.get("data"), list) else []
    row = rows[0] if rows and isinstance(rows[0], dict) else {}
    used, total = row.get("quota_usage"), (row.get("config") or {}).get("quota_total")
    return (used if isinstance(used, int) else None), (total if isinstance(total, int) else None)


async def run_selftest(eid: int, p: str) -> dict[str, Any]:
    key = CRED_KEY[p]
    rec = await creds.load(eid, key)
    if rec is None:
        return {"checks": [], "diagnosis": None, "connection": None}
    if p in _FORM:                 # 公众号（客户自己的凭证）/ 企业微信客户朋友圈（本机企业微信应用）：各自自检
        fchecks, fdiag = await (pwx.selftest(eid) if p == "wechat_mp" else pwm.selftest(eid))
        await creds.update_public(eid, key, status="ok" if fdiag is None else "error",
                                  last_check={"at": int(time.time()), "ok": fdiag is None,
                                              "kind": fdiag["kind"] if fdiag else ""})
        return {"checks": fchecks, "diagnosis": fdiag,
                "connection": _for_ui((await creds.load_all_publish_public(eid)).get(key))}
    sec = rec.get("secrets")
    if not sec or not sec.get("token"):
        lost = await diagnose.diagnose(key, "load", reason="token_invalid")
        await creds.update_public(eid, key, status="error", last_check={"at": int(time.time()), "ok": False,
                                                                        "kind": lost["kind"]})
        return {"checks": [connect._check("token", MSG["chk_token"], False)], "diagnosis": lost,
                "connection": (await creds.load_all_publish_public(eid)).get(key)}
    if p == "youtube":
        ychecks, ydiag = await _youtube_selftest(eid, rec)
        # 今天名额用完只是「今天发不了」，不是连接坏了：连接状态仍记正常
        bad = ydiag is not None and ydiag["kind"] != "yt_quota"
        await creds.update_public(eid, key, status="error" if bad else "ok",
                                  last_check={"at": int(time.time()), "ok": not bad, "kind": ydiag["kind"] if ydiag else "",
                                              **({"since": int(((rec.get("last_check") or {}).get("since")) or time.time())}
                                                 if ydiag and ydiag["kind"] == "token_invalid" else {})})
        return {"checks": ychecks, "diagnosis": ydiag,
                "connection": (await creds.load_all_publish_public(eid)).get(key)}
    if p in ("tiktok", "bilibili", "kuaishou"):
        fn = {"tiktok": _tiktok_selftest, "bilibili": _bilibili_selftest, "kuaishou": _kuaishou_selftest}[p]
        tchecks, tdiag = await fn(eid, rec)
        await creds.update_public(eid, key, status="ok" if tdiag is None else "error",
                                  last_check={"at": int(time.time()), "ok": tdiag is None,
                                              "kind": tdiag["kind"] if tdiag else ""})
        return {"checks": tchecks, "diagnosis": tdiag,
                "connection": (await creds.load_all_publish_public(eid)).get(key)}
    token = sec["token"]
    a = rec.get("assets") or {}
    checks: list[dict[str, Any]] = []
    fail: tuple[str, int, dict[str, Any], str] | None = None
    if p in ("facebook", "instagram"):
        page = str(a.get("page_id") or "")
        st, d = await connect._graph("GET", page, token, params={"fields": "id,name"})
        checks.append(connect._check("token", MSG["chk_token"], connect._ok(st, d), str(d.get("name") or "")))
        if not connect._ok(st, d):
            fail = ("token", st, d, "")
        if p == "facebook":
            tasks = a.get("tasks")
            ok_tasks = None if not isinstance(tasks, list) else "CREATE_CONTENT" in tasks
            checks.append(connect._check("tasks", MSG["chk_tasks"], ok_tasks))
            if ok_tasks is False and fail is None:
                fail = ("tasks", 0, {}, "permission_missing")
        else:
            ig = str(a.get("ig_id") or "")
            st, d = await connect._graph("GET", f"{ig}/content_publishing_limit", token,
                                         params={"fields": "config,quota_usage"})
            used, total = _quota_row(d) if connect._ok(st, d) else (None, None)
            q_ok = connect._ok(st, d) and (used is None or total is None or used < total)
            checks.append(connect._check("quota", MSG["chk_quota"], q_ok,
                                         f"{used}/{total}" if used is not None and total is not None else ""))
            if not q_ok and fail is None:
                fail = ("quota", st, d, "" if not connect._ok(st, d) else "rate_limited")
    else:
        uid = str(a.get("user_id") or "")
        st, d = await _threads_get("me", token, {"fields": "id,username"})
        ok = connect._ok(st, d) and str(d.get("id") or "") == uid
        checks.append(connect._check("token", MSG["chk_token"], ok, f"@{d.get('username')}" if d.get("username")
                                     else ""))
        if not ok:
            fail = ("token", st, d, "")
        st, d = await _threads_get(f"{uid}/threads_publishing_limit", token, {"fields": "quota_usage,config"})
        used, total = _quota_row(d) if connect._ok(st, d) else (None, None)
        q_ok = connect._ok(st, d) and (used is None or total is None or used < total)
        checks.append(connect._check("quota", MSG["chk_quota"], q_ok,
                                     f"{used}/{total}" if used is not None and total is not None else ""))
        if not q_ok and fail is None:
            fail = ("quota", st, d, "" if not connect._ok(st, d) else "rate_limited")
    if p in ("instagram", "threads"):
        cfg = await _config()
        via = "local" if _public_media() else "relay" if (cfg or {}).get("media_relay") else ""
        checks.append(connect._check("media", MSG["chk_media"], bool(via),
                                     MSG["via_local"] if via == "local" else MSG["via_relay"] if via else ""))
        if not via and fail is None:
            fail = ("media", 0, {}, "webhook_failed")
    diag: dict[str, Any] | None = None
    if fail is not None:
        step, st, d, reason = fail
        diag = await diagnose.diagnose(key, step, st, d, reason=reason)
    exp = int(rec.get("expires_at") or 0)
    if diag is None and exp and exp < time.time():
        diag = await diagnose.diagnose(key, "token", reason="token_invalid")
    await creds.update_public(eid, key, status="ok" if diag is None else "error",
                              last_check={"at": int(time.time()), "ok": diag is None,
                                          "kind": diag["kind"] if diag else ""})
    return {"checks": checks, "diagnosis": diag, "connection": (await creds.load_all_publish_public(eid)).get(key)}


@router.post("/api/dashboard/channels/publish/{key}/selftest")
async def publish_selftest(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    p = _plat(key)
    eid = await connect._eid_for(user)
    if await creds.load(eid, CRED_KEY[p]) is None:
        raise HTTPException(status_code=404, detail=MSG["not_connected"])
    res = await run_selftest(eid, p)
    return {"status": "done", "channel": p, **res, "connection": _for_ui(res.get("connection"))}


@router.post("/api/dashboard/channels/publish/{key}/disconnect")
async def publish_disconnect(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    p = _plat(key)
    eid = await connect._eid_for(user)
    rec = await creds.load(eid, CRED_KEY[p])
    if rec is None:
        raise HTTPException(status_code=404, detail=MSG["not_connected"])
    revoked = False
    if p == "tiktok":       # 撤销也要应用密钥 → 经中央代理（先核对归属）；不通也照样删本机令牌
        tok = str((rec.get("secrets") or {}).get("token") or "")
        if tok:
            st, d = await connect._broker("POST", "/channels/tiktok/revoke", {"access_token": tok}, timeout=10.0)
            revoked = st == 200 and d.get("revoked") is True
    if p == "youtube":      # 经中央代理撤销（先核频道归属）；中央不通 → 本机直接请 Google 作废（撤销不需要 client secret）
        sec = rec.get("secrets") or {}
        tok = str(sec.get("refresh") or sec.get("token") or "")
        if tok:
            st, d = await connect._broker("POST", "/channels/youtube/revoke", {"token": tok}, timeout=15.0)
            revoked = st == 200 and d.get("revoked") is True
            if st == 0 or st >= 500:
                revoked = await pyt.revoke_direct(tok)
        await pyt.forget_cache(eid)
    if p in ("bilibili", "kuaishou"):   # 两家没有第三方撤销接口：请中央删掉本企业的对应（不通也照样删本机令牌）
        a = rec.get("assets") or {}
        await connect._broker("POST", f"/channels/{p}/forget", {
            "refresh_token": str((rec.get("secrets") or {}).get("refresh") or ""),
            "u": str(a.get("bl_user") or a.get("ks_user") or "")}, timeout=10.0)
    await creds.delete(eid, CRED_KEY[p])
    connect._log("publish_disconnect", channel=p, operator=connect._who(user))
    note = (MSG["disconnected_tiktok"] if revoked else MSG["disconnected_tiktok_local"]) if p == "tiktok" \
        else (MSG["disconnected_youtube"] if revoked else MSG["disconnected_youtube_local"]) if p == "youtube" \
        else MSG["disconnected_wecom"] if p == "wecom_moments" \
        else MSG.get(f"disconnected_{p}") or MSG["disconnected"]
    return {"ok": True, "note": note}


# ── 国内平台：本机设置页（公众号凭证 / 企业微信客户朋友圈）────────────────────────────
@router.post("/api/dashboard/channels/publish/wechat_mp/credentials")
async def wechat_mp_credentials(body: WechatCredBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """客户自己公众号的 AppID / AppSecret：先用官方 stable_token 验过（凭证不对 / IP 不在白名单 → 人话·不存）→
    加密存本机（不经中央）→ 连通自检（接口发布权限）。返回与授权完成同形 {status, connection, checks, diagnosis}。"""
    eid = await connect._eid_for(user)
    if not creds.encryption_ready():
        raise HTTPException(status_code=409, detail=MSG["no_enc"])
    app_id, secret = body.app_id.strip(), body.app_secret.strip()
    if not pwx.APPID_RE.match(app_id):
        raise HTTPException(status_code=400, detail=MSG["bad_appid"])
    if not pwx.SECRET_RE.match(secret):
        raise HTTPException(status_code=400, detail=MSG["bad_secret"])
    if not await connect._lock(f"wxcred:{eid}", 30):
        return {"status": "working"}
    try:
        st, d = await pwx.stable_token(app_id, secret)
        if not pwx.wx_ok(st, d) or not d.get("access_token"):
            return connect._failed(await diagnose.cn_diagnose("wechat_mp", "token", st, d))
        who = connect._who(user)
        record = {"method": "credentials", "relay": False, "label": f"AppID {pwx.mask_appid(app_id)}",
                  "assets": {"app_id": app_id}, "connected_by": who, "connected_at": int(time.time()),
                  "scopes": [], "status": "ok"}
        pwx._TOK.pop((int(eid), app_id), None)
        return await _save_and_check(eid, "wechat_mp", record, {"app_secret": secret})
    finally:
        await connect._unlock(f"wxcred:{eid}")


@router.post("/api/dashboard/channels/publish/wecom_moments/settings")
async def wecom_moments_settings(body: MomentsSettingsBody,
                                 user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """打开「用企业微信发客户朋友圈」（本机已接入企业微信才行）：可选只推给哪些成员 / 只给哪些客户标签看。
    没有任何机密（复用本机企业微信应用的调用凭证）。保存后做一次连通自检（客户联系的接口权限）。"""
    from poc_pharma.wecom import moments as wm
    eid = await connect._eid_for(user)
    if not creds.encryption_ready():
        raise HTTPException(status_code=409, detail=MSG["no_enc"])
    if not wm.configured():
        raise HTTPException(status_code=409, detail=MSG["no_wecom"])
    users = list(dict.fromkeys(str(u).strip() for u in body.sender_userids if str(u).strip()))
    tags = list(dict.fromkeys(str(t).strip() for t in body.tag_ids if str(t).strip()))
    if any(not pwm.USERID_RE.match(u) for u in users):
        raise HTTPException(status_code=400, detail=MSG["bad_userid"])
    if any(not pwm.TAGID_RE.match(t) for t in tags):
        raise HTTPException(status_code=400, detail=MSG["bad_tag"])
    who = connect._who(user)
    record = {"method": "wecom", "relay": False, "label": "",
              "assets": {"sender_userids": users, "tag_ids": tags}, "connected_by": who,
              "connected_at": int(time.time()), "scopes": [], "status": "ok"}
    return await _save_and_check(eid, "wecom_moments", record, {})


# ── Threads 令牌刷新（本机做·不需要应用密钥）──────────────────────────────────────
async def refresh_threads(eid: int, *, now: float | None = None) -> bool | None:
    """该刷就刷：True=刷新了 / False=刷新失败 / None=不需要（或没有 Threads 连接）。
    依据 https://developers.facebook.com/documentation/threads/get-started/long-lived-tokens.md
    （GET graph.threads.net/refresh_access_token?grant_type=th_refresh_token&access_token=…；
    令牌至少 24 小时、未过期才能刷；刷新不需要应用密钥）。令牌按官方示例放参数里，URL 绝不打日志。"""
    t = time.time() if now is None else now
    key = CRED_KEY["threads"]
    rec = await creds.load(eid, key)
    sec = (rec or {}).get("secrets") or {}
    if not rec or not sec.get("token"):
        return None
    exp = int(rec.get("expires_at") or 0)
    age = t - int(rec.get("refreshed_at") or rec.get("connected_at") or 0)
    if not exp or exp <= t or exp - t > REFRESH_BEFORE_S or age < REFRESH_MIN_AGE_S:
        return None
    try:
        async with base.http_client(timeout=15.0) as c:
            r = await c.get(f"{THREADS_GRAPH}/refresh_access_token",
                            params={"grant_type": "th_refresh_token", "access_token": sec["token"]})
            d = r.json() if r.status_code == 200 else {}
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] Threads 令牌刷新失败: {type(exc).__name__}")
        return False
    new = str((d or {}).get("access_token") or "")
    try:
        exp_in = int((d or {}).get("expires_in") or 0)
    except (TypeError, ValueError):
        exp_in = 0
    if not new or exp_in <= 0:
        return False
    rec2 = {k: v for k, v in rec.items() if k != "secrets"}
    rec2.update(expires_at=int(t) + exp_in, refreshed_at=int(t))
    try:
        await creds.save(eid, key, rec2, {**sec, "token": new})
    except Exception as exc:  # noqa: BLE001
        print(f"[publish] Threads 新令牌保存失败: {type(exc).__name__}")
        return False
    connect._log("threads_token_refreshed")
    return True


# ── 撤销指令（用户在平台侧删除应用 / 要求删数据·中央经队列转来）────────────────────────
async def handle_revoke(item: dict[str, Any]) -> bool:
    from poc_pharma.shared import tenant
    ch = str(item.get("channel") or "")
    eid = await tenant.own_eid()
    if ch not in creds.PUBLISH_KEYS or not eid:
        return False
    pub = (await creds.load_all_publish_public(int(eid))).get(ch)
    if not pub:
        return False
    a = pub.get("assets") or {}
    if str(item.get("user") or "") not in {str(a.get("fb_user") or "-"), str(a.get("threads_user") or "-"),
                                           str(a.get("tt_user") or "-"), str(a.get("yt_user") or "-"),
                                           str(a.get("bl_user") or "-"), str(a.get("ks_user") or "-")}:
        return False
    await creds.delete(int(eid), ch)
    connect._log("publish_revoked", channel=ch)
    name = PLATFORM_NAMES[next(p for p, k in CRED_KEY.items() if k == ch)]
    await connect._notify_boss(f"pubrevoked:{ch}", MSG["revoked"].format(name=name))
    return True


# ── 后台：6 小时一趟体检 + Threads 刷新；没有私信中继时 10 分钟拉一次撤销指令 ─────────────────
async def health_round() -> None:
    from poc_pharma.shared import tenant
    eid = None if tenant.is_multi_tenant_sync() else await tenant.own_eid()
    if not eid:
        return
    for key, pub in (await creds.load_all_publish_public(int(eid))).items():
        p = next((x for x, k in CRED_KEY.items() if k == key), "")
        if not p:
            continue
        name = PLATFORM_NAMES[p]
        if p == "threads":
            await refresh_threads(int(eid))
            pub = (await creds.load_all_publish_public(int(eid))).get(key) or pub
        if p == "youtube":
            # 访问令牌约 1 小时：体检时一律经中央刷新一次 = 定期确认授权仍有效（中央交回前核频道归属）；
            # 授权失效满 7 天还没重连 → 删本机保存的频道信息并通知（开发者政策：刷新不了的用户数据要删）
            await pyt.ensure_fresh(int(eid), margin=pyt.PROACTIVE_REFRESH_S)
            pub = (await creds.load_all_publish_public(int(eid))).get(key) or pub
            lc = pub.get("last_check") or {}
            since = int(lc.get("since") or 0)
            if lc.get("kind") == "token_invalid" and since and time.time() - since > pyt.INVALID_PURGE_S:
                await creds.delete(int(eid), key)
                await pyt.forget_cache(int(eid))
                await connect._notify_boss(f"pubpurged:{key}", MSG["yt_purged"].format(name=name))
                continue
        if p == "tiktok":
            # 访问令牌只有 1 天：体检时不足 7 小时就顺手刷新（经中央代理）；提醒看的是刷新令牌（1 年）的到期
            await ptt.ensure_fresh(int(eid), margin=ptt.PROACTIVE_REFRESH_S)
            pub = (await creds.load_all_publish_public(int(eid))).get(key) or pub
            rexp = int((pub.get("assets") or {}).get("refresh_expires_at") or 0)
            if rexp and 0 < rexp - time.time() < ptt.REAUTH_WARN_S:
                days = max(1, int((rexp - time.time()) // 86400))
                await connect._notify_boss(f"pubexpiring:{key}", MSG["expiring"].format(name=name, days=days))
            exp = 0
        elif p == "youtube":
            exp = 0          # 访问令牌 1 小时、用前自动续；Google 刷新令牌没有固定到期日（6 个月不用才失效）→ 不发到期提醒
        elif p in ("bilibili", "kuaishou"):
            # 访问令牌短（快手 48 小时·B站由平台给）：体检时快到期就顺手刷新（经中央代理）；
            # 快手的刷新令牌 180 天且刷新不延期 → 到期前 14 天提醒重新授权（B站官方没写刷新令牌期限·靠失效时提醒）
            mod = pbl if p == "bilibili" else pks
            await mod.ensure_fresh(int(eid), margin=mod.PROACTIVE_REFRESH_S)
            pub = (await creds.load_all_publish_public(int(eid))).get(key) or pub
            rexp = int((pub.get("assets") or {}).get("refresh_expires_at") or 0)
            if p == "kuaishou" and rexp and 0 < rexp - time.time() < pks.REAUTH_WARN_S:
                days = max(1, int((rexp - time.time()) // 86400))
                await connect._notify_boss(f"pubexpiring:{key}", MSG["expiring"].format(name=name, days=days))
            exp = 0
        elif p in _FORM:
            exp = 0                         # 公众号凭证 / 企业微信设置没有到期日
        else:
            exp = int(pub.get("expires_at") or 0)
        if exp and 0 < exp - time.time() < 7 * 86400:
            days = max(1, int((exp - time.time()) // 86400))
            await connect._notify_boss(f"pubexpiring:{key}", MSG["expiring"].format(name=name, days=days))
        try:
            res = await run_selftest(int(eid), p)
        except Exception as exc:  # noqa: BLE001
            print(f"[publish] 定时自检失败: {type(exc).__name__}")
            continue
        diag = res.get("diagnosis")
        if diag and diag.get("kind") in ("token_invalid", "permission_missing", "wx_bad_credentials", "wx_ip_whitelist",
                                         "wx_unverified", "wecom_no_contact", "wecom_ip"):
            await connect._notify_boss(f"pubbroken:{key}", MSG["broken"].format(name=name, title=diag["title"],
                                                                                next=diag["next"]))


async def background_loop() -> None:
    """main 生命周期里常驻。没有任何发布连接时只是每 10 分钟看一眼本机 Redis，不碰中央也不碰平台。"""
    await asyncio.sleep(30)
    last_health = 0.0
    while True:
        try:
            from poc_pharma.shared import tenant
            eid = None if tenant.is_multi_tenant_sync() else await tenant.own_eid()
            has = bool(eid and await creds.load_all_publish_public(int(eid)))
            if has:
                if time.monotonic() - last_health >= 6 * 3600:
                    last_health = time.monotonic()
                    await health_round()
                if not creds.relay_channels() and connect.broker_base():
                    await connect.relay_once()      # 私信中继没开时，撤销指令靠这里取（开了由私信循环取）
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台循环绝不退出
            print(f"[publish] 发布连接后台循环异常(继续): {type(exc).__name__}")
        await asyncio.sleep(600)

