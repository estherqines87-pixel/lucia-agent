"""本机出片派单。

成片还是原来那一条队列（content_jobs.render_loop 认领 state=queued → running）。认领之后先问这里 `maybe_dispatch(draft)`：
- 派给员工电脑上的应用端（服务器不做）→ 草稿 video.render 保持 running，加 where=desktop / agent / agent_label / job /
  accept_by / attempt / key（派单时的 render_key）/ spec（派单时的规格指纹）/ pdig（派单时的白名单载荷指纹）；
- 没有合格电脑、原片又只在员工电脑上 → where=wait（等电脑上线）；
- 其余 → 返回 False，服务器照旧自己出片（派单开关 off / private 默认 need_only 且没有本地优先原片 = 逐字节同以前）。

应用端（Electron·下一步）只领「固定格式的出片规格」（portable_spec 白名单·没有任何路径 / 命令 / URL），出好后分片交回；
服务器 verify_outputs 逐项核对（绑定 / 完整性 / ffprobe 规格 / 时长 / 有参照时画面），通过后调**原来那条**归位
（content_jobs._install_outputs / _install_preview·同一套条件写库与 rendered_spec）——发布前安全闸、审批「只能在预览里确认」照旧。

断开规则（方案 2.4）：**等待后改派**——租约过期先等同一台电脑回来（REASSIGN_S），还不回来就整段改派给别的合格电脑，
没有就交服务器（服务器有全部原片时·hosted 计费），都不行就继续等，WAIT_MAX_S 后标失败。任何时候都整段重出、不续做半截。

状态全在草稿 video.render 里（改它一律走 content_store.render_mark：仍是 running 且 run 号 / 开始时间对得上才写·不动 updated_at）；
电脑登记在表 render_agents（迁移 0021 / schema.sql / ensure_table 三保险）。企业隔离：每条查询带 eid；别家的一律当不存在。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import AsyncIterator
from fractions import Fraction
from pathlib import Path
from typing import Any

from poc_pharma.shared import content_store as cs


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


ONLINE_S = _env_int("LOCAL_RENDER_ONLINE_S", 60, 10, 3600)          # 多久没心跳算离线
ACCEPT_S = _env_int("LOCAL_RENDER_ACCEPT_S", 60, 10, 3600)          # 派单后多久没领 = 换一台（不算断开）
LEASE_S = _env_int("LOCAL_RENDER_LEASE_S", 90, 20, 3600)            # 领单 / 任务心跳后租约多长
BEAT_S = 15                                                          # 建议应用端多久心跳一次（回包告诉它）
REASSIGN_S = _env_int("LOCAL_RENDER_REASSIGN_S", 600, 0, 86400)     # 断开后等同一台电脑回来多久再改派
WAIT_MAX_S = _env_int("LOCAL_RENDER_WAIT_MAX_S", 86400, 600, 30 * 86400)   # 原片只在员工电脑上时最长等多久
AGENT_QUEUE = _env_int("LOCAL_RENDER_AGENT_QUEUE", 3, 1, 20)        # 一台电脑最多同时挂几条（领了在本机排队）
MAX_ATTEMPTS = _env_int("LOCAL_RENDER_MAX_ATTEMPTS", 6, 1, 50)      # 一条成片最多派给电脑几次（组件一直崩时别无限重派）
JOB_MAX_S = _env_int("LOCAL_RENDER_JOB_MAX_S", 6 * 3600, 600, 48 * 3600)   # 领单后最长多久必须交卷（一直心跳却出不完 = 卡死）
MAX_AGENTS_PER_USER = 5
MAX_AGENTS_PER_ENT = 200
MAX_OUT_BYTES = _env_int("LOCAL_RENDER_MAX_OUT_GB", 20, 1, 512) * 1024 ** 3
CHUNK_MAX = 90 * 1024 * 1024                                          # Cloudflare 单请求 100MB：每片封顶 90MB
# 交卷核对（整文件指纹 + ffprobe + 比画面）可能跑几分钟——核对期间租约至少续这么久、并标「归位中」不改派
COMPLETE_LEASE_S = _env_int("LOCAL_RENDER_COMPLETE_LEASE_S", 600, 60, 3600)
DUR_TOL_S = 0.5
VISUAL_FRAMES = 6
VISUAL_MAX_AVG = float(os.getenv("LOCAL_RENDER_VISUAL_MAX", "10") or 10)   # 64 位差值指纹平均差（越小越像）
VISUAL_MAX_ONE = 22                                                         # 任何一个镜头差超过它 = 这个镜头换了画面
REAP_EVERY_S = 15.0

PLATFORMS: tuple[str, ...] = ("win32-x64", "win32-arm64", "darwin-arm64", "darwin-x64")
HW_FAMILIES: tuple[str, ...] = ("nvidia", "intel", "amd", "apple", "qualcomm", "cpu")
# 应用端引擎能报的编码器（只认这些名字·别的一律丢掉）
ENCODERS: frozenset[str] = frozenset({
    "libx264", "libx265", "h264_nvenc", "hevc_nvenc", "h264_qsv", "hevc_qsv", "h264_amf", "hevc_amf",
    "h264_videotoolbox", "hevc_videotoolbox", "h264_d3d12va", "hevc_d3d12va", "h264_mf", "hevc_mf"})
WAIT_REASONS: tuple[str, ...] = ("offline", "no_agent", "confirm")
CONFIRM_CHOICES: tuple[str, ...] = ("server", "wait")
DECLINE_REASONS: tuple[str, ...] = ("busy", "missing_media", "unsupported", "failed", "user_cancel", "verify")

# 给界面 / 应用端的固定文字（中文原文·英/马在前端词典·锁）
MSG: dict[str, str] = {
    "agent_gone": "这台电脑的出片登记已失效，请在应用端重新开启本机出片",
    "agent_key": "这台电脑的出片凭证不对，请在应用端重新开启本机出片",
    "too_many_agents": "这个账号登记的电脑太多了（最多 5 台），请先在应用端关掉不用的电脑",
    "too_many_ent": "本企业登记出片的电脑太多了，请先关掉不用的电脑",
    "job_gone": "这次出片已取消或已改派",
    "job_changed": "成片期间内容有改动，请重新成片",
    "bad_file": "成片文件不对，请重新出片",
    "bad_chunk": "这一片没传完整，请重试",
    "not_complete": "成片文件还没传完",
    "verify_failed": "电脑上出的成片没有通过核对",
    "visual_mismatch": "电脑上出的成片和预览对不上",
    "wait_offline": "正在等 {x} 的电脑重新上线，过一会儿会自动改派",
    "wait_no_agent": "原片在 {x} 的电脑上：请打开 Lucia 应用端，打开后会自动接着出片",
    "wait_timeout": "原片所在的电脑一直没有上线，这次出片已取消：请打开 Lucia 应用端后重新出片",
    "on_desktop": "正在 {x} 的电脑上出片",
    "too_many_tries": "这条视频在电脑上多次没出成，已停止：请检查 Lucia 应用端后重新出片",
    # 断开 / 拒单后没有别的合格电脑、服务器又能出——先问，确认了才交服务器
    "confirm_ask": "出片的电脑断开了，要改用服务器出片吗？大约扣 {n} 积分",
    "confirm_ask_other": "电脑上没能接着出这条视频，要改用服务器出片吗？大约扣 {n} 积分",
    "confirm_waiting": "正在等电脑重新上线，有电脑上线会自动接着出片；也可以改用服务器出片（大约扣 {n} 积分）",
    "confirm_notify": "草稿「{x}」没能在员工电脑上接着出片：要改用服务器出片吗？大约扣 {n} 积分，请到内容中心打开这条草稿选择",
    "confirm_timeout": "出片的电脑一直没有回来，这次出片已取消：请重新出片",
    "confirm_gone": "这次出片已经不用确认了（已有电脑接着出片，或已经取消）",
    # （G 路 Y1）：首派时登记过电脑、只是此刻没有合格的在线 → 交服务器前也先问（「我去开电脑」= 继续等）
    "confirm_ask_no_agent": "没有可用电脑，要改用服务器出片吗？大约扣 {n} 积分",
    "confirm_waiting_no_agent": "正在等电脑上线，打开 Lucia 应用端后会自动接着出片；也可以改用服务器出片（大约扣 {n} 积分）",
    "confirm_notify_no_agent": "草稿「{x}」没有可用的电脑出片：要改用服务器出片吗？大约扣 {n} 积分，请到内容中心打开这条草稿选择",
    "confirm_timeout_no_agent": "一直没有可用的电脑出片，这次出片已取消：请打开 Lucia 应用端后重新出片，或改用服务器出片",
    # 应用端交回的字幕只拿来过发布检查、不入库（字幕与封面都由服务器按规格重做）
    "srt_rejected": "电脑交回的字幕没有通过发布检查，这次成片不收",
    # 终版由员工电脑出、服务器又没有新鲜的参照预览可比画面 → 老板预览确认页提醒一句（不额外出参照预览=）
    "desktop_unverified": "这条成片是在员工电脑上出的，服务器没有参照预览可比对画面：请在预览里完整看一遍再确认",
}


class LocalRenderError(cs.ContentError):
    """给应用端看的人话错误（status = HTTP 状态码）。"""

    def __init__(self, msg: str, status: int = 409) -> None:
        super().__init__(msg)
        self.status = status


def now_s() -> float:
    return time.time()


def _now_iso() -> str:
    from datetime import UTC, datetime
    return datetime.now(UTC).isoformat(timespec="seconds")


def _hash_key(key: str) -> str:
    return hashlib.sha256(str(key).encode("utf-8")).hexdigest()


def _clean(s: Any, n: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "", str(s or "")).strip()[:n]


# ── 电脑登记表 ────────────────────────────────────────────────────────────
_DDL = """
CREATE TABLE IF NOT EXISTS render_agents (
    agent_id        TEXT PRIMARY KEY,
    eid             INTEGER NOT NULL,
    user_id         INTEGER NOT NULL,
    info            JSONB NOT NULL DEFAULT '{}'::jsonb,
    state           JSONB NOT NULL DEFAULT '{}'::jsonb,
    key_hash        TEXT NOT NULL,
    seen_at         DOUBLE PRECISION NOT NULL DEFAULT 0,
    revoked         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_render_agents_eid_seen ON render_agents(eid, seen_at DESC);
"""
_DDL_DONE = False

# 还在应用端手上 / 等应用端的成片（reap 与心跳回包共用）
_ACTIVE_SQL = (
    "SELECT id, eid, created_by, video->'render' AS render FROM content_drafts "
    "WHERE video->'render'->>'state' = 'running' AND video->'render'->>'where' IN ('desktop', 'wait') "
    "AND ($1::int IS NULL OR eid = $1) ORDER BY updated_at LIMIT 500")


def _j(v: Any) -> Any:
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


class _PgBackend:
    def _conn(self) -> Any:
        from poc_pharma.db.db_client import get_connection
        return get_connection()

    async def _ensure(self, conn: Any) -> None:
        global _DDL_DONE
        if not _DDL_DONE:
            await conn.execute(_DDL)
            _DDL_DONE = True

    @staticmethod
    def _row(r: Any) -> dict[str, Any]:
        d = dict(r)
        d["info"] = _j(d.get("info")) or {}
        d["state"] = _j(d.get("state")) or {}
        return d

    async def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM render_agents WHERE agent_id=$1 AND NOT revoked", str(agent_id))
        return self._row(r) if r else None

    async def insert_agent(self, row: dict[str, Any]) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "INSERT INTO render_agents(agent_id, eid, user_id, info, state, key_hash, seen_at) "
                "VALUES($1, $2, $3, $4::jsonb, $5::jsonb, $6, $7)",
                row["agent_id"], int(row["eid"]), int(row["user_id"]), json.dumps(row["info"], ensure_ascii=False),
                json.dumps(row["state"], ensure_ascii=False), row["key_hash"], float(row["seen_at"]))

    async def update_agent(self, agent_id: str, *, info: dict[str, Any] | None = None,
                           state: dict[str, Any] | None = None, seen_at: float | None = None) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "UPDATE render_agents SET info = COALESCE($2::jsonb, info), state = COALESCE($3::jsonb, state), "
                "seen_at = COALESCE($4, seen_at) WHERE agent_id=$1",
                str(agent_id), None if info is None else json.dumps(info, ensure_ascii=False),
                None if state is None else json.dumps(state, ensure_ascii=False), seen_at)

    async def revoke_agent(self, agent_id: str) -> None:
        """注销 = 标 revoked + 清登记信息与状态（电脑名 / 平台 / 引擎 / 在用时间都不留）；行本身、归属 id 与密钥哈希留着（同一台
        电脑拿旧密钥回来只会被拒，不会被当成新登记）。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("UPDATE render_agents SET revoked=TRUE, info='{}'::jsonb, state='{}'::jsonb "
                               "WHERE agent_id=$1", str(agent_id))

    async def agents(self, eid: int, *, user_id: int | None = None) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT * FROM render_agents WHERE eid=$1 AND NOT revoked AND ($2::int IS NULL OR user_id=$2) "
                "ORDER BY seen_at DESC LIMIT 1000", int(eid), user_id)
        return [self._row(r) for r in rows]

    async def active_jobs(self, eid: int | None = None) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await cs.ensure_table(conn)
            rows = await conn.fetch(_ACTIVE_SQL, eid)
        return [{"id": int(r["id"]), "eid": int(r["eid"]), "created_by": r["created_by"],
                 "render": _j(r["render"]) or {}} for r in rows]


_backend: Any = _PgBackend()


# ── 电脑登记 / 心跳 ───────────────────────────────────────────────────────
def norm_engine(raw: Any) -> dict[str, Any]:
    """应用端报的引擎能力 → 白名单形状（不认识的键 / 编码器一律丢掉）。"""
    e = raw if isinstance(raw, dict) else {}
    try:
        ver = max(0, min(99999, int(e.get("version") or 0)))
    except (TypeError, ValueError):
        ver = 0
    encs = sorted({str(x) for x in (e.get("encoders") or []) if str(x) in ENCODERS}) if isinstance(
        e.get("encoders"), list) else []
    hw = str(e.get("hw") or "cpu")
    try:
        mx = max(120, min(4320, int(e.get("max_short") or 1080)))
    except (TypeError, ValueError):
        mx = 1080
    codecs: dict[str, list[int]] = {}
    raw_c = e.get("codecs") if isinstance(e.get("codecs"), dict) else {}
    for c in ("h264", "hevc"):
        bits = raw_c.get(c) if isinstance(raw_c, dict) else None
        if isinstance(bits, list):
            ok = sorted({int(b) for b in bits if isinstance(b, int) and not isinstance(b, bool) and b in (8, 10)})
            if ok:
                codecs[c] = ok
    return {"version": ver, "encoders": encs, "hw": hw if hw in HW_FAMILIES else "cpu", "max_short": mx,
            "codecs": codecs, "hdr": bool(e.get("hdr"))}


def _user_fields(user: dict[str, Any]) -> dict[str, Any]:
    """登记 / 心跳时刷新的归属信息。只有归属键 + 角色——派单与可见性判定只用这两样；姓名不存（原来存了 name 却全仓无人读，删账
    户后留下真名）。"""
    return {"owner_keys": cs.owner_keys(user), "role": str(user.get("role") or "")}


async def register(user: dict[str, Any], eid: int, body: dict[str, Any]) -> dict[str, Any]:
    """登记 / 更新这台电脑。body.agent_id + key 都对 → 更新（不换密钥）；否则新登记一台、发一次密钥（只这一次给）。"""
    uid = int(user.get("user_id") or 0)
    if uid <= 0:
        raise LocalRenderError(MSG["agent_gone"], 403)
    platform = str(body.get("platform") or "")
    info = {"label": _clean(body.get("label"), 40) or "电脑", "platform": platform if platform in PLATFORMS else "",
            "app_version": _clean(body.get("app_version"), 24), "engine": norm_engine(body.get("engine")),
            **_user_fields(user)}
    aid = str(body.get("agent_id") or "")
    key = str(body.get("key") or "")
    if aid and key:
        a = await _backend.get_agent(aid)
        if a is not None and int(a["eid"]) == int(eid) and int(a["user_id"]) == uid \
                and hmac.compare_digest(str(a["key_hash"]), _hash_key(key)):
            await _backend.update_agent(aid, info=info, seen_at=now_s())
            return {"agent_id": aid, "key": None}
    mine = await _backend.agents(int(eid), user_id=uid)
    if len(mine) >= MAX_AGENTS_PER_USER:
        raise LocalRenderError(MSG["too_many_agents"], 409)
    if len(await _backend.agents(int(eid))) >= MAX_AGENTS_PER_ENT:
        raise LocalRenderError(MSG["too_many_ent"], 409)
    aid = "ra_" + secrets.token_hex(10)
    key = secrets.token_urlsafe(32)
    await _backend.insert_agent({"agent_id": aid, "eid": int(eid), "user_id": uid, "info": info, "state": {},
                                 "key_hash": _hash_key(key), "seen_at": now_s()})
    return {"agent_id": aid, "key": key}


async def auth_agent(user: dict[str, Any], eid: int, agent_id: str, key: str) -> dict[str, Any]:
    """会话本人 + 本企业 + 密钥对得上 → 电脑记录；否则一律拒（不分辨是哪一项不对）。"""
    a = await _backend.get_agent(str(agent_id or ""))
    uid = int(user.get("user_id") or 0)
    if a is None or int(a["eid"]) != int(eid) or int(a["user_id"]) != uid:
        raise LocalRenderError(MSG["agent_gone"], 404)
    if not key or not hmac.compare_digest(str(a["key_hash"]), _hash_key(key)):
        raise LocalRenderError(MSG["agent_key"], 403)
    return dict(a)


async def beat(user: dict[str, Any], agent: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """在线心跳：记插电 / 最近操作 / 是否暂停本机出片 / 找不到的原片；回包带派给这台电脑、还没领的任务。"""
    st = {"on_battery": bool(body.get("on_battery")), "paused": bool(body.get("paused")),
          "active_at": float(body.get("active_at") or 0) if isinstance(body.get("active_at"), (int, float)) else 0.0}
    info = {**(agent.get("info") or {}), **_user_fields(user)}
    await _backend.update_agent(agent["agent_id"], info=info, state=st, seen_at=now_s())
    missing = [str(x) for x in (body.get("missing") or []) if re.fullmatch(r"[0-9a-f]{64}", str(x))][:200] \
        if isinstance(body.get("missing"), list) else []
    if missing:
        from poc_pharma.shared import local_media
        with contextlib.suppress(Exception):
            await local_media.drop_holder(int(agent["eid"]), agent["agent_id"], set(missing))
    jobs = []
    for j in await _backend.active_jobs(int(agent["eid"])):
        r = j["render"]
        if r.get("where") == "desktop" and r.get("agent") == agent["agent_id"]:
            jobs.append({"draft": j["id"], "job": r.get("job"), "mode": r.get("mode") or "final",
                         "accepted": bool(r.get("accepted_at"))})
    return {"ok": True, "jobs": jobs, "beat_s": BEAT_S}


async def revoke(agent: dict[str, Any]) -> None:
    """这台电脑不再出片：注销；它手上的任务按断开处理（下一轮收回循环改派）。"""
    await _backend.revoke_agent(agent["agent_id"])


# ── 草稿要用的素材：哪些只在员工电脑上 ─────────────────────────────────────
def _used_media(draft: dict[str, Any]) -> list[dict[str, Any]]:
    """成片会用到的素材条目（镜头 + 配乐）——与 content_jobs._render_spec 同口径。"""
    from poc_pharma.shared import content_jobs as cj
    by_id = {str(m.get("id")): m for m in draft.get("media") or [] if isinstance(m, dict)}
    spec = (draft.get("video") or {}).get("spec") or {}
    shots = spec.get("shots") or [{"media_id": m.get("id")} for m in draft.get("media") or []
                                  if isinstance(m, dict) and m.get("kind") in ("image", "video")]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for s in shots:
        m = by_id.get(str((s or {}).get("media_id") if isinstance(s, dict) else ""))
        if m is not None and cj.usable_media(m) and str(m.get("id")) not in seen:
            seen.add(str(m.get("id")))
            out.append(m)
    mus = str(spec.get("music") or "")
    if mus.startswith("media:") and mus[6:] in by_id and mus[6:] not in seen:
        out.append(by_id[mus[6:]])
    return out


def local_needed(draft: dict[str, Any]) -> list[dict[str, Any]]:
    """成片要用、而原片只在员工电脑上的素材（本地优先）。"""
    from poc_pharma.shared import local_media
    return [m for m in _used_media(draft) if local_media.is_local(m)]


def server_can(draft: dict[str, Any], mode: str) -> bool:
    """服务器自己能不能出：终版要全部原片在服务器；草稿预览可以用代理代替本地优先原片。"""
    from poc_pharma.shared import local_media
    eid, did = int(draft["eid"]), int(draft["id"])
    for m in local_needed(draft):
        if mode != "preview" or m.get("kind") != "video" or local_media.proxy_path(eid, did, m) is None:
            return False
    return True


def _need_caps(rspec: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for g in [rspec, *(rspec.get("also") or [])]:
        for e in g.get("encodes") or []:
            if isinstance(e, dict):
                out.append({"codec": str(e.get("codec") or "h264"), "bit_depth": int(e.get("bit_depth") or 8),
                            "hdr": str(e.get("hdr") or "sdr"),
                            "short": int(e.get("short_side") or g.get("short_side") or 1080)})
    return out or [{"codec": "h264", "bit_depth": 8, "hdr": "sdr", "short": int(rspec.get("short_side") or 1080)}]


def capable(engine: dict[str, Any], needs: list[dict[str, Any]]) -> bool:
    """这台电脑的引擎能不能出这份规格（编码 / 位深 / HDR / 分辨率 / 最低版本）。"""
    try:
        min_ver = int(os.getenv("LOCAL_RENDER_MIN_ENGINE") or 1)
    except ValueError:
        min_ver = 1
    if int(engine.get("version") or 0) < min_ver:
        return False
    codecs = engine.get("codecs") or {}
    for n in needs:
        if n["bit_depth"] not in (codecs.get(n["codec"]) or []):
            return False
        if n["hdr"] != "sdr" and not engine.get("hdr"):
            return False
        if n["short"] > int(engine.get("max_short") or 1080):
            return False
    return True


def _hw_score(engine: dict[str, Any], needs: list[dict[str, Any]]) -> int:
    encs = set(engine.get("encoders") or [])
    return int(all(any(x.startswith(f"{n['codec']}_") for x in encs) for n in needs))


def _sees(agent: dict[str, Any], draft: dict[str, Any]) -> bool:
    """登记这台电脑的人看不看得到这条草稿（与 content_store.can_see 同口径：老板 / 经理全企业·员工只自己的）。"""
    info = agent.get("info") or {}
    if str(info.get("role") or "") in ("boss", "manager"):
        return True
    return str(draft.get("created_by") or "") in [str(k) for k in info.get("owner_keys") or [] if k]


async def candidates(draft: dict[str, Any], rspec: dict[str, Any], *, skip: list[str] | None = None,
                     active: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """合格的电脑，按方案 2.2 排好序：原片在它那 → 草稿主人自己的 → 硬件编码能覆盖 → 插着电 → 最近有人在用 →
    手上的活少 → 心跳更近 → 编号。"""
    eid = int(draft["eid"])
    t = now_s()
    need_local = local_needed(draft)
    needs = _need_caps(rspec)
    skip_set = set(skip or [])
    if active is None:
        active = await _backend.active_jobs(eid)
    load: dict[str, int] = {}
    for j in active:
        r = j["render"]
        if r.get("where") == "desktop" and r.get("agent"):
            load[str(r["agent"])] = load.get(str(r["agent"]), 0) + 1
    owner = str(draft.get("created_by") or "")
    out: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for a in await _backend.agents(eid):
        aid = str(a["agent_id"])
        st = a.get("state") or {}
        info = a.get("info") or {}
        if aid in skip_set or st.get("paused") or t - float(a.get("seen_at") or 0) > ONLINE_S:
            continue
        if not _sees(a, draft) or load.get(aid, 0) >= AGENT_QUEUE:
            continue
        from poc_pharma.shared import local_media
        if any(aid not in local_media.holders(m) for m in need_local):
            continue
        eng = info.get("engine") or {}
        if not capable(eng, needs):
            continue
        holds = sum(1 for m in need_local if aid in local_media.holders(m))
        mine = owner in (info.get("owner_keys") or [])
        key = (-holds, 0 if mine else 1, -_hw_score(eng, needs), 1 if st.get("on_battery") else 0,
               -float(st.get("active_at") or 0), load.get(aid, 0), -float(a.get("seen_at") or 0), aid)
        out.append((key, a))
    out.sort(key=lambda x: x[0])
    return [a for _k, a in out]


# ── 白名单载荷 ────────────────────────────────────────────────────────────
_TOP_KEYS = ("aspect", "fps", "fps_min", "short_side", "quality", "anamorphic", "source_desqueeze", "matte", "conform",
             "encoder", "encodes", "shots", "log_look", "music_demuxer", "captions", "music", "end_card", "title", "lang")
_SHOT_KEYS = ("path", "kind", "dur", "focus", "caption", "start", "motion", "speed", "conform", "rotate", "desqueeze",
              "lut", "color", "demuxer", "lines", "transition", "log")
_ENC_KEYS = ("name", "short_side", "codec", "bit_depth", "hdr", "rate", "audio_kbps", "fps")
_REF = re.compile(r"^media:m_[0-9a-f]{12}$")


class PayloadError(ValueError):
    """规格里出现了白名单以外的东西（不该发生·发生 = 拒绝派单，服务器自己出）。"""


def _scalar_ok(v: Any) -> bool:
    if v is None or isinstance(v, (bool, int, float)):
        return not (isinstance(v, float) and not math.isfinite(v))
    if isinstance(v, str):
        return "\x00" not in v and len(v) <= 2000
    if isinstance(v, list):
        return len(v) <= 200 and all(_scalar_ok(x) for x in v)
    if isinstance(v, dict):
        return len(v) <= 50 and all(isinstance(k, str) and _scalar_ok(x) for k, x in v.items())
    return False


def portable_spec(rspec: dict[str, Any], lut_path: str | None = None) -> dict[str, Any]:
    """服务器成片规格（content_jobs._render_spec(portable=True) 的结果）→ 发给应用端的白名单规格。
    镜头路径只能是 media:<素材号>；LUT 只能是 file:lut；任何服务器绝对路径都不许出现（出现即 PayloadError）。"""
    def group(g: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {k: g[k] for k in _TOP_KEYS if k in g and k not in ("shots", "encodes", "music")}
        shots = []
        for s in g.get("shots") or []:
            sh = {k: s[k] for k in _SHOT_KEYS if k in s}
            if not _REF.match(str(sh.get("path") or "")):
                raise PayloadError("shot path")
            if "lut" in sh:
                sh["lut"] = "file:lut"
            shots.append(sh)
        out["shots"] = shots
        mus = g.get("music")
        if mus not in (None, "soft_keys") and not _REF.match(str(mus)):
            raise PayloadError("music")
        out["music"] = mus
        if g.get("encodes") is not None:
            out["encodes"] = [{k: e[k] for k in _ENC_KEYS if k in e} for e in g.get("encodes") or [] if isinstance(e, dict)]
        for k, v in out.items():
            if k != "shots" and not _scalar_ok(v):
                raise PayloadError(k)
        for sh in shots:
            for k, v in sh.items():
                if k not in ("path", "lut") and not _scalar_ok(v):
                    raise PayloadError(f"shot.{k}")
        return out

    p = group(rspec)
    also = [group(g) for g in rspec.get("also") or [] if isinstance(g, dict)]
    if also:
        p["also"] = also
    raw = json.dumps(p, ensure_ascii=False, sort_keys=True)
    leaks = [x for x in (lut_path, _root_s()) if x]
    if any(x in raw for x in leaks):          # 服务器上的任何路径都不许出现在发给电脑的规格里
        raise PayloadError("server path leaked")
    return p


def _root_s() -> str:
    try:
        return str(cs.content_root())
    except cs.ContentError:
        return ""


def payload_digest(p: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(p, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                     default=str).encode("utf-8")).hexdigest()


def expected_files(rspec: dict[str, Any]) -> list[str]:
    """应用端要交回的成片文件名：每一路 enc_<编码名>.mp4（主组 + 另起的合成组）。封面 / 字幕可选。"""
    names = []
    for g in [rspec, *(rspec.get("also") or [])]:
        for e in g.get("encodes") or []:
            if isinstance(e, dict) and re.fullmatch(r"[a-z0-9_]{1,16}", str(e.get("name") or "")):
                names.append(f"enc_{e['name']}.mp4")
    return names or ["enc_e0.mp4"]


OPTIONAL_FILES = ("cover.jpg", "subs.srt")


async def build_job(draft: dict[str, Any], *, eff: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any],
                                                                                         dict[str, Any]]:
    """当前草稿 → (服务器成片规格 rspec, 存库规格 spec_store, 白名单载荷)。预览按预览规格（低清·CPU·不分平台）。"""
    from poc_pharma.shared import content_jobs as cj
    preview = ((draft.get("video") or {}).get("render") or {}).get("mode") == "preview"
    rspec, spec_store, _used = await cj._render_spec(draft, eff, portable=True)
    if preview:
        cj.preview_spec(rspec)
    lut = None
    with contextlib.suppress(Exception):
        lut_ref = ((draft.get("video") or {}).get("spec") or {}).get("lut")
        if isinstance(lut_ref, dict) and lut_ref.get("name"):
            lut = str(cs.media_dir(int(draft["eid"]), int(draft["id"]), create=False) / str(lut_ref["name"]))
    payload = portable_spec(rspec, lut)
    return rspec, spec_store, payload


# ── 派单 ──────────────────────────────────────────────────────────────────
async def _mark(draft: dict[str, Any], patch: dict[str, Any], *, same_job: bool = False) -> bool:
    """改本次成片状态（run 号 / 开始时间 CAS·见 content_store.render_mark）。same_job=True：还得是读到时那个任务号才写——应用
    端的领单 / 心跳 / 回传 / 交卷都带它，任务已改派给别的电脑（新任务号）时旧电脑的写入一律落空，不会把 accepted_at /
    租约写进别人的派单。"""
    r = (draft.get("video") or {}).get("render") or {}
    expect = {"job": str(r.get("job") or "")} if same_job else None
    return await cs.render_mark(int(draft["eid"]), int(draft["id"]), str(r.get("run") or ""),
                                str(r.get("started_at") or ""), patch, expect=expect)


def _holder_label(draft: dict[str, Any]) -> str:
    from poc_pharma.shared import local_media
    for m in local_needed(draft):
        lb = local_media.holder_labels(m)
        if lb:
            return lb[0]
    return ""


async def _assign(draft: dict[str, Any], agent: dict[str, Any], key: str, spec_h: str, pdig: str,
                  skip: list[str] | None = None) -> bool:
    r = (draft.get("video") or {}).get("render") or {}
    patch: dict[str, Any] = {
        "where": "desktop", "agent": agent["agent_id"], "agent_label": (agent.get("info") or {}).get("label") or "",
        "job": "rj_" + secrets.token_hex(10), "accept_by": int(now_s() + ACCEPT_S), "accepted_at": None,
        "lease_until": None, "attempt": int(r.get("attempt") or 0) + 1, "key": key, "spec": spec_h, "pdig": pdig,
        "wait_reason": None, "wait_until": None, "progress": 10, "mode": r.get("mode"), "completing": None}
    if skip is not None:
        patch["skip"] = [s for s in dict.fromkeys(skip) if s][-20:]   # 这条任务不再派给谁（拒过 / 领单超时 / 核对没过）
    return await _mark(draft, patch)


async def _to_server(draft: dict[str, Any], extra: dict[str, Any] | None = None) -> bool:
    """改由服务器整段重出：回到排队（target=server：派单钩子不再派给电脑）→ 成片循环认领。"""
    from poc_pharma.shared import content_jobs as cj
    ok = await _mark(draft, {"state": "queued", "target": "server", "where": None, "agent": None, "job": None,
                             "progress": 0, "queued_at": _now_iso(), "wait_reason": None, "wait_until": None,
                             "completing": None, **(extra or {})})
    if ok:
        cj.kick()
    return ok


async def _wait(draft: dict[str, Any], reason: str, until: float, extra: dict[str, Any] | None = None) -> bool:
    return await _mark(draft, {"where": "wait", "wait_reason": reason, "wait_until": int(until), "job": None,
                               "agent": None, "holder_label": _holder_label(draft), "completing": None,
                               **(extra or {})})


async def _keys(draft: dict[str, Any]) -> tuple[str, str]:
    from poc_pharma.shared import content_jobs as cj
    eff = await cj.effective_media(int(draft["eid"]), draft)
    return cj.render_key(draft, eff), cs.spec_hash((draft.get("video") or {}).get("spec") or {})


async def maybe_dispatch(draft: dict[str, Any]) -> bool:
    """成片循环认领一条之后调（content_jobs._run_render 开头）。True = 不归服务器做了（派给电脑 / 等电脑）；
    False = 服务器照旧出片。任何意外都返回 False（宁可服务器出，也不把成片卡住）——本地优先原片的终版例外：
    服务器出不了，_render_spec 会说人话。"""
    from poc_pharma.shared import hosting
    try:
        r = (draft.get("video") or {}).get("render") or {}
        if r.get("target") == "server":
            return False
        dm = hosting.dispatch_mode()
        if dm == "off":
            return False
        mode = "preview" if r.get("mode") == "preview" else "final"
        need = local_needed(draft)
        must = bool(need) and not server_can(draft, mode)
        if dm == "need_only" and not must:
            return False
        try:
            rspec, _store, payload = await build_job(draft)
        except PayloadError:
            return False
        key, spec_h = await _keys(draft)
        skip = list(r.get("skip") or [])
        cands = await candidates(draft, rspec, skip=skip)
        if cands:
            # 写不进去 = 这次成片已被作废 / 改动（run 号对不上）——不归服务器做，什么都不用做
            await _assign(draft, cands[0], key, spec_h, payload_digest(payload))
            return True
        if not must:
            # 没有合格电脑在线、服务器能做。（G 路 Y1）：这家企业登记过电脑（有未注销记录）而服务器出片要扣分 →与断线改派同一口径，
            # 先问员工（「我去开电脑」= 继续等·任何合格电脑上线照常自动接单）；一台都没登记（纯网页客户）/ 私有化 / 计费总开关关着
            # → 照旧直接服务器做
            if await registered_any(int(draft["eid"])):
                from poc_pharma.shared import compute_billing
                if await compute_billing.billable(int(draft["eid"])):
                    await _ask_server(draft, rspec, skip, "no_agent")
                    return True
            return False                       # 服务器做（hosted 计费）
        return await _wait(draft, "no_agent", now_s() + WAIT_MAX_S, {"key": key, "spec": spec_h})
    except cs.ContentError:
        return False
    except Exception as exc:  # noqa: BLE001
        print(f"[local_render] 派单失败，改由服务器出片: {type(exc).__name__}")
        return False


# ── 收回 / 改派循环 ───────────────────────────────────────────────────────
async def _reconsider(draft: dict[str, Any], *, exclude: list[str], why: str = "other") -> str:
    """给一条等着的 / 刚断开的成片重新找归宿：别的合格电脑 → 服务器（能做时）→ 继续等。返回去向。

    要扣积分时（hosted 且计费总开关开着）不直接交服务器——停在「等员工确认」（where=wait·wait_reason=confirm·通知草稿主
    人），员工点了「用服务器出片」才交；私有化 / 总开关关着不扣分 → 照旧直接交（零变化）。why：offline = 断开等够了；
    other = 拒单 / 领单超时 / 卡死 / 派满次数（只影响界面那句话）。"""
    r = (draft.get("video") or {}).get("render") or {}
    mode = "preview" if r.get("mode") == "preview" else "final"
    try:
        rspec, _store, payload = await build_job(draft)
    except (cs.ContentError, PayloadError):
        rspec, payload = {}, {}
    tired = int(r.get("attempt") or 0) >= MAX_ATTEMPTS   # 派了这么多次都没成：不再派给电脑
    if rspec and not tired:
        key, spec_h = await _keys(draft)
        cands = await candidates(draft, rspec, skip=exclude)
        if cands and await _assign(draft, cands[0], key, spec_h, payload_digest(payload), skip=exclude):
            return "desktop"
    if server_can(draft, mode) or not rspec:
        from poc_pharma.shared import compute_billing
        if await compute_billing.billable(int(draft["eid"])):
            if rspec:
                return await _ask_server(draft, rspec, exclude, why)
            # 规格建不出来（素材被删 / 载荷不合白名单）又要扣分——没法估分就没法问，绝不悄悄交服务器扣分：标失败让人重点（重新成片是
            # 员工自己的动作，服务器出片照常先查积分）
            await _fail(draft, MSG["job_changed"])
            return "failed"
        return "server" if await _to_server(draft) else ""
    if tired:
        await _fail(draft, MSG["too_many_tries"])
        return "failed"
    start = float(r.get("wait_started") or now_s())
    await _wait(draft, "no_agent", start + WAIT_MAX_S, {"wait_started": int(start), "skip": exclude})
    return "wait"


async def _ask_server(draft: dict[str, Any], rspec: dict[str, Any], exclude: list[str], why: str) -> str:
    """停在「等员工确认改用服务器出片」：带估算积分、通知草稿主人（只通知一次）。期间任何合格电脑上线照常自动接单；
    WAIT_MAX_S（从断开那一刻算）到点标失败。返回 confirm（写不进去 = 这次成片已作废 → ""）。"""
    from poc_pharma.shared import compute_billing
    r = (draft.get("video") or {}).get("render") or {}
    eid = int(draft["eid"])
    n = await compute_billing.estimate_render(eid, rspec, expected_duration(rspec))
    start = float(r.get("wait_started") or now_s())
    first = r.get("wait_reason") != "confirm"
    ok = await _wait(draft, "confirm", start + WAIT_MAX_S, {
        "wait_started": int(start), "skip": exclude, "est_points": int(n), "confirm_why": why if first else
        r.get("confirm_why") or why, "confirm_wait": bool(r.get("confirm_wait")) and not first,
        "asked_at": int(now_s()) if first else r.get("asked_at")})
    if not ok:
        return ""
    if first:
        await _notify_confirm(draft, int(n), why)
    return "confirm"


async def registered_any(eid: int) -> bool:
    """这家企业有没有登记过电脑（未注销·不管在不在线）——纯网页客户一台都没有。查不到按没有（宁可不问、照旧服务器出）。"""
    try:
        return bool(await _backend.agents(int(eid)))
    except Exception:  # noqa: BLE001
        return False


async def _notify_confirm(draft: dict[str, Any], n: int, why: str = "other") -> None:
    """通知中心推一条（来源=内容中心）。失败只记日志——草稿里照样看得到确认按钮。why=no_agent（首派没电脑）用另一句。
    审计 G-Y3：标题是员工自由文本（可含受管制品名 + 价格）→ 先过 rx_scrub（notify_secretary 契约 = 已过滤安全文本·与
    publish_approval._notify / approval_gate.notify_requester 同口径）；G-G7：去重带「这一次等确认」的标记（草稿号 +
    派单次数 + 等待起点）——同一条草稿第二次进入等确认、文字又一样时不被 10 分钟去重吞掉。"""
    r = (draft.get("video") or {}).get("render") or {}
    eid, did = int(draft["eid"]), int(draft["id"])
    title = _clean(draft.get("title"), 40) or f"#{did}"
    key = "confirm_notify_no_agent" if why == "no_agent" else "confirm_notify"
    text = MSG[key].replace("{x}", title).replace("{n}", str(int(n)))
    try:
        from poc_pharma.shared.rx_scrub import scrub_text
        text = await scrub_text(text)
    except Exception:  # noqa: BLE001
        pass
    tag = f"render_confirm:{eid}:{did}:{int(r.get('attempt') or 0)}:{int(r.get('wait_started') or now_s())}"
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(text, from_agent="content_pub", eid=eid, dedup=tag)
    except Exception as exc:  # noqa: BLE001
        print(f"[local_render] 确认通知没发出去(忽略): {type(exc).__name__}")


async def confirm_server(eid: int, draft_id: int, choice: str, *, by: str = "") -> dict[str, Any]:
    """员工对「要改用服务器出片吗」的回答。choice=server：查积分（与网关 402 / 透支封顶同一判定·不够 → 402 照现有提示）→
    交服务器整段重出（出完照常扣分）；choice=wait：继续等电脑（期间合格电脑上线照常自动接单·到点标失败）。
    不在「等确认」状态（已有电脑接单 / 已作废 / 别家的）→ 409。"""
    if choice not in CONFIRM_CHOICES:
        raise LocalRenderError(MSG["confirm_gone"], 400)
    try:
        d = await cs._backend.get(int(eid), int(draft_id))
    except Exception:  # noqa: BLE001
        d = None
    r = ((d or {}).get("video") or {}).get("render") or {}
    if d is None or r.get("state") != "running" or r.get("where") != "wait" or r.get("wait_reason") != "confirm":
        raise LocalRenderError(MSG["confirm_gone"], 409)
    who = _clean(by, 80)
    if choice == "wait":
        if not await _mark(d, {"confirm_wait": True, "confirm_by": who}):
            raise LocalRenderError(MSG["confirm_gone"], 409)
        return {"ok": True, "next": "wait"}
    from poc_pharma.shared import compute_billing
    if not await compute_billing.allowed(int(eid)):
        raise LocalRenderError(compute_billing.MSG["no_points_render"], 402)
    mode = "preview" if r.get("mode") == "preview" else "final"
    if not server_can(d, mode):            # 原片只在员工电脑上（中途换了素材）：服务器出不了终版
        from poc_pharma.shared import local_media
        raise LocalRenderError(local_media.MSG["local_only"], 409)
    if not await _to_server(d, {"confirmed_by": who, "confirmed_at": _now_iso()}):
        raise LocalRenderError(MSG["confirm_gone"], 409)
    return {"ok": True, "next": "server"}


async def _fail(draft: dict[str, Any], msg: str) -> None:
    r = (draft.get("video") or {}).get("render") or {}
    await cs.render_mark(int(draft["eid"]), int(draft["id"]), str(r.get("run") or ""), str(r.get("started_at") or ""),
                         {"state": "failed", "error": msg, "finished_at": _now_iso(), "where": None, "job": None},
                         touch=True)


async def reap_once() -> int:
    """一轮：领单超时换人 / 租约过期转等待 / 等待到点改派或交服务器 / 原片电脑回来了接着派 / 最长等待到点标失败。返回动了几条。"""
    t = now_s()
    n = 0
    for j in await _backend.active_jobs(None):
        r = j["render"]
        try:
            draft = await cs._backend.get(int(j["eid"]), int(j["id"]))
        except Exception:  # noqa: BLE001
            continue
        if draft is None:
            continue
        r = (draft.get("video") or {}).get("render") or {}
        if r.get("state") != "running":
            continue
        skip = [str(x) for x in r.get("skip") or []]
        try:
            if r.get("where") == "desktop":
                # 应用端已交卷、服务器正在核对 / 归位（completing·租约已续到 COMPLETE_LEASE_S）——期间不按「卡死」改派；核对真超了续过的
                # 租约（main 重启丢了核对）再按断开处理
                if r.get("completing") and t <= float(r.get("lease_until") or 0):
                    continue
                if not r.get("accepted_at") and t > float(r.get("accept_by") or 0):
                    await _reconsider(draft, exclude=[*skip, str(r.get("agent") or "")])
                    n += 1
                elif r.get("accepted_at") and t > float(r.get("lease_until") or 0):
                    await _wait(draft, "offline", t + REASSIGN_S,
                                {"prev_agent": r.get("agent"), "prev_label": r.get("agent_label"),
                                 "wait_started": int(t), "lease_until": None})
                    n += 1
                elif r.get("accepted_at") and t - float(r.get("accepted_at") or 0) > JOB_MAX_S:
                    # 一直在心跳、就是出不完（卡死）：按拒单处理——这台不再派、改派别的 / 服务器
                    await _reconsider(draft, exclude=[*skip, str(r.get("agent") or "")])
                    n += 1
            elif r.get("where") == "wait":
                prev = str(r.get("prev_agent") or "")
                tired = int(r.get("attempt") or 0) >= MAX_ATTEMPTS
                if r.get("wait_reason") == "offline":
                    rspec, _s, payload = await build_job(draft)
                    cands = [] if tired else await candidates(draft, rspec, skip=skip)
                    back = next((a for a in cands if a["agent_id"] == prev), None)
                    if back is not None:                      # 同一台电脑回来了：整段重派给它
                        key, spec_h = await _keys(draft)
                        await _assign(draft, back, key, spec_h, payload_digest(payload))
                        n += 1
                    elif tired or t > float(r.get("wait_until") or 0):  # 等够了：改派（别的电脑 → 服务器 → 继续等）
                        # 断开 ≠ 拒单：原来那台不进 skip（它此刻不在线本来就不合格；之后回来、又只有它有原片时还能派回给它）
                        await _reconsider(draft, exclude=skip, why="offline")
                        n += 1
                elif r.get("wait_reason") == "confirm":
                    # 等员工确认改用服务器出片：没确认绝不交服务器；期间原来那台回来 / 任何合格电脑上线照常自动接单；最长等待（从断开那一刻
                    # 算）到点标失败
                    rspec, _s, payload = await build_job(draft)
                    cands = [] if tired else await candidates(draft, rspec, skip=skip)
                    pick = next((a for a in cands if a["agent_id"] == prev), None) or (cands[0] if cands else None)
                    if pick is not None:
                        key, spec_h = await _keys(draft)
                        await _assign(draft, pick, key, spec_h, payload_digest(payload))
                        n += 1
                    elif t > float(r.get("wait_until") or 0):
                        await _fail(draft, MSG["confirm_timeout_no_agent" if r.get("confirm_why") == "no_agent"
                                               else "confirm_timeout"])
                        n += 1
                else:   # no_agent：有合格电脑上线就派；到最长等待标失败
                    rspec, _s, payload = await build_job(draft)
                    cands = [] if tired else await candidates(draft, rspec, skip=skip)
                    if tired:
                        await _fail(draft, MSG["too_many_tries"])
                        n += 1
                    elif cands:
                        key, spec_h = await _keys(draft)
                        await _assign(draft, cands[0], key, spec_h, payload_digest(payload))
                        n += 1
                    elif t > float(r.get("wait_until") or 0):
                        await _fail(draft, MSG["wait_timeout"])
                        n += 1
        except (cs.ContentError, PayloadError):
            await _fail(draft, MSG["job_changed"])
            n += 1
        except Exception as exc:  # noqa: BLE001 一条出错不拖垮整轮
            print(f"[local_render] 收回一条出错(忽略): {type(exc).__name__}")
    return n


async def reap_loop(interval_s: float = REAP_EVERY_S) -> None:
    """main 里的收回 / 改派循环（每 15 秒）。没有任何应用端任务时只是一条只读查询。"""
    await asyncio.sleep(20)
    while True:
        with contextlib.suppress(Exception):
            await reap_once()
        with contextlib.suppress(Exception):
            await sweep_staging()
        await asyncio.sleep(interval_s)


# ── 应用端：领单 / 心跳 / 拒单 ────────────────────────────────────────────
async def job_for(agent: dict[str, Any], draft_id: int, job: str) -> dict[str, Any]:
    """这条任务（草稿 + render）：必须同企业、仍在成片中、派给的就是这台电脑、任务号对得上。别的一律「已取消或已改派」。"""
    try:
        d = await cs._backend.get(int(agent["eid"]), int(draft_id))
    except Exception:  # noqa: BLE001
        d = None
    r = ((d or {}).get("video") or {}).get("render") or {}
    if d is None or r.get("state") != "running" or r.get("where") != "desktop" or r.get("agent") != agent["agent_id"] \
            or not job or str(r.get("job") or "") != str(job):
        raise LocalRenderError(MSG["job_gone"], 409)
    return d


async def _still_same(draft: dict[str, Any]) -> bool:
    """派单之后内容没变：当前规格指纹 / render_key / 白名单载荷都和派单时一样。"""
    r = (draft.get("video") or {}).get("render") or {}
    key, spec_h = await _keys(draft)
    if key != str(r.get("key") or "") or spec_h != str(r.get("spec") or ""):
        return False
    try:
        _rs, _st, payload = await build_job(draft)
    except (cs.ContentError, PayloadError):
        return False
    return payload_digest(payload) == str(r.get("pdig") or "")


# 派单 / 等待期间写进 video.render 的键（_assign / _wait / accept / job_beat / _to_server 写的）：按最新内容重新排队时
# 一律清掉。content_jobs._install_preview（预览期间内容变了）与这里的 _changed（电脑领单后内容变了）同一套清法（审计
# G-Y4：原来_install_preview 只去 run / started_at / finished_at / progress，重排的任务带着 where=desktop 进队列 → 服务
# 器认领后fail_stale_renders 当它「不在本进程」不标失败、界面仍显示「电脑上出片」）。attempt / skip / mode 留着（派满次
# 数与拒过的电脑仍算数）。
DISPATCH_KEYS: tuple[str, ...] = (
    "where", "agent", "agent_label", "job", "accept_by", "accepted_at", "lease_until", "beat_at", "key", "spec", "pdig",
    "wait_reason", "wait_until", "wait_started", "holder_label", "prev_agent", "prev_label", "est_points", "confirm_why",
    "confirm_wait", "asked_at", "target", "completing")


def requeue_patch() -> dict[str, Any]:
    """「按最新内容重新排队」的 render 补丁：状态回 queued、进度清零、错误清空、派单键全清（写 null·与以前 _changed 同形）。"""
    return {"state": "queued", "progress": 0, "queued_at": _now_iso(), "error": "", **dict.fromkeys(DISPATCH_KEYS)}


async def _changed(draft: dict[str, Any]) -> None:
    """派单后内容改了：终版 → 失败（与服务器出片同一句）；草稿预览 → 按最新内容重新排一次（与服务器同口径·requeue_patch）。"""
    from poc_pharma.shared import content_jobs as cj
    r = (draft.get("video") or {}).get("render") or {}
    if r.get("mode") == "preview":
        if await _mark(draft, requeue_patch()):
            cj.kick()
        return
    await _fail(draft, MSG["job_changed"])


async def job_payload(agent: dict[str, Any], draft_id: int, job: str) -> dict[str, Any]:
    from poc_pharma.shared import local_media
    d = await job_for(agent, draft_id, job)
    rspec, _store, payload = await build_job(d)
    r = (d.get("video") or {}).get("render") or {}
    if payload_digest(payload) != str(r.get("pdig") or ""):
        await _changed(d)
        raise LocalRenderError(MSG["job_changed"], 409)
    media = []
    for m in _used_media(d):
        mid = str(m.get("id"))
        loc = local_media.is_local(m)
        media.append({"ref": f"media:{mid}", "sha256": str(m.get("sha256") or ""), "kind": str(m.get("kind") or ""),
                      "size": int(m.get("size") or 0), "where": "local" if loc else "server",
                      "url": None if loc else f"/api/local-render/drafts/{int(draft_id)}/jobs/{job}/media/{mid}"})
    lut = (((d.get("video") or {}).get("spec") or {}).get("lut") or {})
    files = [{"ref": "file:lut", "url": f"/api/local-render/drafts/{int(draft_id)}/jobs/{job}/lut"}] \
        if isinstance(lut, dict) and lut.get("name") else []
    return {"v": 1, "draft": int(draft_id), "job": job, "mode": r.get("mode") or "final", "spec": payload,
            "media": media, "files": files, "outputs": expected_files(rspec), "optional": list(OPTIONAL_FILES),
            "lease_s": LEASE_S, "beat_s": BEAT_S, "chunk_max": CHUNK_MAX}


async def accept(agent: dict[str, Any], draft_id: int, job: str) -> dict[str, Any]:
    d = await job_for(agent, draft_id, job)
    t = now_s()
    await _mark(d, {"accepted_at": int(t), "lease_until": int(t + LEASE_S), "beat_at": int(t)}, same_job=True)
    return {"ok": True, "lease_s": LEASE_S}


async def _renew(d: dict[str, Any]) -> bool:
    """续租约：分片回传的每一片也算一次心跳——应用端上传一个大终版几分钟不另发 job_beat 也不会被当断开。还没领单就直接回传 =
    视同领单。只写进同一个任务号的派单。"""
    t = now_s()
    r = (d.get("video") or {}).get("render") or {}
    # 只延长不缩短：交卷核对中（completing）已续到 COMPLETE_LEASE_S，迟到的一片 / 一次心跳不能把它缩回 90 秒
    patch: dict[str, Any] = {"lease_until": max(int(t + LEASE_S), int(r.get("lease_until") or 0)), "beat_at": int(t)}
    if not r.get("accepted_at"):
        patch["accepted_at"] = int(t)
    return await _mark(d, patch, same_job=True)


async def job_beat(agent: dict[str, Any], draft_id: int, job: str, progress: Any) -> dict[str, Any]:
    """出片中心跳：续租约 + 写进度（10–95）。内容在派单后改了 → 叫应用端停下（cancel）并按服务器同口径处理。"""
    d = await job_for(agent, draft_id, job)
    if not await _still_same(d):
        await _changed(d)
        return {"ok": False, "cancel": True, "reason": MSG["job_changed"]}
    try:
        pct = int(max(10, min(95, float(progress) * 100)))
    except (TypeError, ValueError):
        pct = int(((d.get("video") or {}).get("render") or {}).get("progress") or 10)
    t = now_s()
    r = (d.get("video") or {}).get("render") or {}
    patch: dict[str, Any] = {"lease_until": max(int(t + LEASE_S), int(r.get("lease_until") or 0)), "beat_at": int(t),
                             "progress": pct}
    if not r.get("accepted_at"):
        patch["accepted_at"] = int(t)
    await _mark(d, patch, same_job=True)
    return {"ok": True, "cancel": False, "lease_s": LEASE_S}


async def decline(agent: dict[str, Any], draft_id: int, job: str, reason: str) -> dict[str, Any]:
    """应用端不做这条（忙 / 原片找不到 / 不支持 / 本机出片失败 / 用户取消）：记进 skip、马上重新找归宿。"""
    d = await job_for(agent, draft_id, job)
    r = (d.get("video") or {}).get("render") or {}
    skip = [*(str(x) for x in r.get("skip") or []), agent["agent_id"]][-20:]
    await _mark(d, {"skip": skip, "last_decline": reason if reason in DECLINE_REASONS else "failed"}, same_job=True)
    d = await cs._backend.get(int(agent["eid"]), int(draft_id)) or d
    where = await _reconsider(d, exclude=skip)
    _cleanup_staging(int(agent["eid"]), job)
    return {"ok": True, "next": where}


# ── 分片回传 ──────────────────────────────────────────────────────────────
_FNAME = re.compile(r"^(enc_[a-z0-9_]{1,16}\.mp4|cover\.jpg|subs\.srt)$")


def staging_root() -> Path:
    return cs.content_root() / "_jobs"


def _sdir(eid: int, job: str) -> Path:
    if not re.fullmatch(r"rj_[0-9a-f]{20}", str(job)):
        raise LocalRenderError(MSG["job_gone"], 404)
    return staging_root() / str(int(eid)) / str(job)


def _cleanup_staging(eid: int, job: str) -> None:
    with contextlib.suppress(Exception):
        shutil.rmtree(_sdir(eid, job), ignore_errors=True)


def _meta_path(d: Path, name: str) -> Path:
    return d / f"{name}.meta.json"


def _read_meta(d: Path, name: str) -> dict[str, Any] | None:
    try:
        meta = json.loads(_meta_path(d, name).read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else None
    except (OSError, ValueError):
        return None


def _write_meta(d: Path, name: str, meta: dict[str, Any]) -> None:
    p = _meta_path(d, name)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta), encoding="utf-8")
    os.replace(tmp, p)


def blob_start(d: Path, name: str, size: Any, sha256: Any, *, max_bytes: int, eid: int) -> dict[str, Any]:
    """建一个分片回传的文件（同名再建 = 从头来）。大小 / 指纹格式 / 磁盘余量（content_upload 同一口径）先核。"""
    try:
        n = int(size)
    except (TypeError, ValueError):
        raise LocalRenderError(MSG["bad_file"], 400) from None
    sha = str(sha256 or "").lower()
    if n <= 0 or n > max_bytes or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise LocalRenderError(MSG["bad_file"], 400)
    from poc_pharma.shared import content_upload as cu
    cu.ensure_room(int(eid), n)
    d.mkdir(parents=True, exist_ok=True)
    part = d / f"{name}.part"
    with part.open("wb") as fh:
        fh.truncate(n)
    chunk = min(CHUNK_MAX, max(5 * 1024 * 1024, cu.CHUNK_BYTES))
    meta = {"size": n, "sha256": sha, "chunk": chunk, "n": (n + chunk - 1) // chunk, "got": []}
    _write_meta(d, name, meta)
    return {"name": name, "chunk": chunk, "chunks": meta["n"]}


async def blob_put(d: Path, name: str, index: int, body: AsyncIterator[bytes], chunk_sha: str = "") -> dict[str, Any]:
    meta = _read_meta(d, name)
    if meta is None:
        raise LocalRenderError(MSG["job_gone"], 404)
    if not (0 <= int(index) < int(meta["n"])):
        raise LocalRenderError(MSG["bad_chunk"], 400)
    off = int(index) * int(meta["chunk"])
    want = min(int(meta["chunk"]), int(meta["size"]) - off)
    h = hashlib.sha256()
    got = 0
    fd = os.open(str(d / f"{name}.part"), os.O_WRONLY)
    try:
        async for piece in body:
            if got + len(piece) > want:
                raise LocalRenderError(MSG["bad_chunk"], 400)
            os.pwrite(fd, piece, off + got)
            h.update(piece)
            got += len(piece)
    finally:
        os.close(fd)
    if got != want or (chunk_sha and h.hexdigest() != str(chunk_sha).lower()):
        raise LocalRenderError(MSG["bad_chunk"], 422)
    async with _meta_lock(d / name):    # 几片并行传：「已收到哪几片」的读改写排队（不丢片号）
        meta = _read_meta(d, name) or meta
        meta["got"] = sorted({*(int(x) for x in meta.get("got") or []), int(index)})
        _write_meta(d, name, meta)
    return {"name": name, "received": len(meta["got"]), "chunks": int(meta["n"]),
            "missing": [i for i in range(int(meta["n"])) if i not in set(meta["got"])][:50]}


_META_LOCKS: dict[str, asyncio.Lock] = {}


def _meta_lock(p: Path) -> asyncio.Lock:
    k = str(p)
    if len(_META_LOCKS) > 2000:
        for key in [x for x, lk in _META_LOCKS.items() if not lk.locked()][:1000]:
            _META_LOCKS.pop(key, None)
    return _META_LOCKS.setdefault(k, asyncio.Lock())


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


async def blob_finish(d: Path, name: str) -> Path:
    """全部片到齐 + 整文件 sha256 对得上 → 改名成正式文件返回；否则拒（半截文件删掉）。"""
    meta = _read_meta(d, name)
    if meta is None or len(meta.get("got") or []) != int(meta.get("n") or -1):
        raise LocalRenderError(MSG["not_complete"], 409)
    part = d / f"{name}.part"
    if await asyncio.to_thread(_sha_file, part) != str(meta["sha256"]):
        part.unlink(missing_ok=True)
        _meta_path(d, name).unlink(missing_ok=True)
        raise LocalRenderError(MSG["bad_file"], 422)
    out = d / name
    os.replace(part, out)
    _meta_path(d, name).unlink(missing_ok=True)
    return out


async def out_start(agent: dict[str, Any], draft_id: int, job: str, name: str, size: Any, sha256: Any) -> dict[str, Any]:
    d0 = await job_for(agent, draft_id, job)
    rspec, _s, _p = await build_job(d0)
    if not _FNAME.match(str(name)) or (name.startswith("enc_") and name not in expected_files(rspec)):
        raise LocalRenderError(MSG["bad_file"], 400)
    cap = MAX_OUT_BYTES if name.endswith(".mp4") else 8 * 1024 * 1024
    out = blob_start(_sdir(int(agent["eid"]), job), name, size, sha256, max_bytes=cap, eid=int(agent["eid"]))
    await _renew(d0)
    return out


async def out_put(agent: dict[str, Any], draft_id: int, job: str, name: str, index: int,
                  body: AsyncIterator[bytes], chunk_sha: str = "") -> dict[str, Any]:
    d = await job_for(agent, draft_id, job)
    if not _FNAME.match(str(name)):
        raise LocalRenderError(MSG["bad_file"], 400)
    out = await blob_put(_sdir(int(agent["eid"]), job), name, index, body, chunk_sha)
    await _renew(d)            # E-04：每传成一片续一次租约（配合任务号条件·只续自己这条）
    return out


# ── 核对 ──────────────────────────────────────────────────────────────────
def _ffprobe(p: Path) -> dict[str, Any]:
    from poc_pharma.shared import media_subprocess as msp
    try:
        out = msp.run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_format", "-show_streams",
                       "-of", "json", f"file:{p}"], capture_output=True, timeout=60, check=False)
        data = json.loads(out.stdout or b"{}") if out.returncode == 0 else {}
        return data if isinstance(data, dict) else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}


def _frac(s: Any) -> Fraction | None:
    try:
        f = Fraction(str(s))
    except (ValueError, ZeroDivisionError):
        return None
    return f if f > 0 else None


def expected_duration(rspec: dict[str, Any]) -> float:
    """规格算出的成片时长：镜头时长之和 + 片尾卡（默认 2.5 秒）。"""
    from poc_pharma.shared import short_video as sv
    total = sum(float(s.get("dur") or 0) for s in rspec.get("shots") or [])
    ec = rspec.get("end_card")
    if isinstance(ec, dict) and (ec.get("title") or ec.get("subtitle")):
        try:
            total += float(ec.get("dur") or sv.END_CARD_SEC)
        except (TypeError, ValueError):
            total += float(sv.END_CARD_SEC)
    return round(total, 3)


def _expected_dims(g: dict[str, Any], enc: dict[str, Any]) -> tuple[int, int] | None:
    """这一路的成片像素（与成片引擎 _sizes 同一公式）。按原片画幅且不加黑边 → 只能在出片时定（返回 None·只核短边）。"""
    from poc_pharma.shared import short_video as sv
    from poc_pharma.shared import video_presets as vp
    short = int(g.get("short_side") or 1080)
    s = min(int(enc.get("short_side") or short), short)
    matte = g.get("matte") if isinstance(g.get("matte"), dict) and g["matte"].get("container") else None
    ratio = vp.ratio_of(str(g.get("aspect") or "9:16"))
    if ratio is None:
        if matte:
            return vp.frame_size(vp.ratio_of(matte["container"]) or Fraction(16, 9), s)
        return None
    _w, _h, cw, ch = sv._sizes(ratio, s, {"container": matte["container"]} if matte else None)
    return cw, ch


def _expected_fps(g: dict[str, Any], enc: dict[str, Any]) -> Fraction | None:
    from poc_pharma.shared import video_presets as vp
    key = enc.get("fps") or g.get("fps")
    if key is None or str(key) in vp.FPS_MODES:
        return None
    try:
        return Fraction(vp.fps_fraction(vp.parse_fps(key)))
    except (vp.PresetError, TypeError, ValueError):
        return None


def check_file(p: Path, g: dict[str, Any], enc: dict[str, Any], dur_want: float) -> dict[str, Any]:
    """一路成片的规格核对（服务器 ffprobe 回读·不信应用端报的）。通过 → info（与成片引擎 _out_info 同形）；不通过 → LocalRenderError。"""
    try:
        with p.open("rb") as fh:
            head = fh.read(12)
    except OSError:
        head = b""
    if head[4:8] != b"ftyp":
        raise LocalRenderError(MSG["bad_file"], 422)
    info = _ffprobe(p)
    fmt = info.get("format") or {}
    vs = [s for s in info.get("streams") or [] if s.get("codec_type") == "video"]
    aus = [s for s in info.get("streams") or [] if s.get("codec_type") == "audio"]
    if "mp4" not in str(fmt.get("format_name") or "") or len(vs) != 1 or not aus:
        raise LocalRenderError(MSG["verify_failed"], 422)
    v = vs[0]
    codec = str(v.get("codec_name") or "")
    pf = str(v.get("pix_fmt") or "")
    bits = 10 if "10" in pf else 8
    trc = str(v.get("color_transfer") or "")
    hdr = {"arib-std-b67": "hlg", "smpte2084": "pq"}.get(trc, "sdr")
    if codec != str(enc.get("codec") or "h264") or bits != int(enc.get("bit_depth") or 8) \
            or hdr != str(enc.get("hdr") or "sdr") or str(aus[0].get("codec_name") or "") != "aac":
        raise LocalRenderError(MSG["verify_failed"], 422)
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    dims = _expected_dims(g, enc)
    if dims is not None:
        if (w, h) != dims:
            raise LocalRenderError(MSG["verify_failed"], 422)
    else:
        short = min(int(enc.get("short_side") or g.get("short_side") or 1080), int(g.get("short_side") or 1080))
        if min(w, h) != short or w % 2 or h % 2:
            raise LocalRenderError(MSG["verify_failed"], 422)
    want_fps = _expected_fps(g, enc)
    got_fps = _frac(v.get("r_frame_rate"))
    if want_fps is not None and got_fps != want_fps:
        raise LocalRenderError(MSG["verify_failed"], 422)
    try:
        dur = float(fmt.get("duration") or v.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    tol = max(DUR_TOL_S, 3.0 / float(got_fps or 30))
    if abs(dur - dur_want) > tol:
        raise LocalRenderError(MSG["verify_failed"], 422)
    try:
        br = int(fmt.get("bit_rate") or 0)
    except (TypeError, ValueError):
        br = 0
    return {"w": w, "h": h, "fps": str(v.get("r_frame_rate") or ""), "codec": codec, "profile": str(v.get("profile") or ""),
            "pix_fmt": pf, "bit_depth": bits, "color_transfer": trc, "color_primaries": str(v.get("color_primaries") or ""),
            "bit_rate": br, "size": p.stat().st_size, "duration": round(dur, 3)}


def _dhash_cmd(p: Path, t: float) -> list[str]:
    return ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-ss", f"{max(0.0, t):.3f}",
            "-i", f"file:{p}", "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=9:8:flags=area,format=gray",
            "-f", "rawvideo", "pipe:1"]


def frame_dhash(p: Path, t: float) -> int | None:
    """某一时刻一帧的 64 位差值指纹（9×8 灰度·相邻像素比较）。读不出 → None。"""
    from poc_pharma.shared import media_subprocess as msp
    try:
        out = msp.run(_dhash_cmd(p, t), capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    px = out.stdout
    if out.returncode != 0 or len(px) < 72:
        return None
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (1 if px[y * 9 + x] > px[y * 9 + x + 1] else 0)
    return bits


def sample_times(rspec: dict[str, Any], frames: int = VISUAL_FRAMES) -> list[float]:
    """比画面取哪几个时刻：每个镜头的正中间（避开转场 / 淡入淡出——那几帧不同分辨率之间本来就差得多），
    镜头比要取的帧少时，长镜头再取三分点。片尾卡不取。"""
    t0, spans = 0.0, []
    for s in rspec.get("shots") or []:
        d = float(s.get("dur") or 0)
        if d > 0:
            spans.append((t0, d))
        t0 += d
    out = [st + d / 2 for st, d in spans]
    for st, d in sorted(spans, key=lambda x: -x[1]):
        if len(out) >= frames:
            break
        out += [st + d / 3, st + d * 2 / 3]
    return sorted(out)[: max(frames, len(spans))]


def visual_distance(a: Path, b: Path, times: list[float]) -> tuple[float, int] | None:
    """两条成片在同几个时刻的 64 位差值指纹距离：(平均, 最大)（0 = 一样·64 = 完全不同）。比不了 → None。"""
    ds = []
    for t in times:
        x, y = frame_dhash(a, t), frame_dhash(b, t)
        if x is not None and y is not None:
            ds.append(bin(x ^ y).count("1"))
    if not ds or len(ds) < max(1, len(times) // 2):
        return None
    return sum(ds) / len(ds), max(ds)


def _encoder_name(raw: Any) -> str:
    s = str(raw or "")
    return s if s in ENCODERS else "desktop"


async def complete(agent: dict[str, Any], draft_id: int, job: str, body: dict[str, Any]) -> dict[str, Any]:
    """交卷：内容没变 → 文件齐全 / 指纹对 → 每一路规格核对 → 有参照时画面核对 → 原来那条归位。
    核对不过 = 这台电脑记进 skip、重新找归宿（别的电脑 / 服务器 / 等），并把原因回给应用端。"""
    from poc_pharma.shared import content_jobs as cj
    eid = int(agent["eid"])
    d = await job_for(agent, draft_id, job)
    if not await _still_same(d):
        await _changed(d)
        _cleanup_staging(eid, job)
        raise LocalRenderError(MSG["job_changed"], 409)
    rspec, spec_store, _payload = await build_job(d)
    # E-23：核对可能要几分钟（整文件指纹 + ffprobe + 比画面）——先把租约续到 COMPLETE_LEASE_S 并标「归位中」，
    # 收回循环期间不改派；写不进去 = 任务刚被改派 / 作废 → 这份交卷不收
    t0 = now_s()
    if not await _mark(d, {"lease_until": int(t0 + max(LEASE_S, COMPLETE_LEASE_S)), "beat_at": int(t0),
                           "completing": True}, same_job=True):
        _cleanup_staging(eid, job)
        raise LocalRenderError(MSG["job_gone"], 409)
    sdir = _sdir(eid, job)
    files: dict[str, Path] = {}
    try:
        for name in expected_files(rspec):
            files[name] = await blob_finish(sdir, name) if not (sdir / name).is_file() else sdir / name
        for name in OPTIONAL_FILES:
            if _read_meta(sdir, name) is not None:
                files[name] = await blob_finish(sdir, name)
            elif (sdir / name).is_file():
                files[name] = sdir / name
        groups = [rspec, *(rspec.get("also") or [])]
        dur_want = expected_duration(rspec)
        infos: dict[str, dict[str, Any]] = {}
        enc_label = _encoder_name((body or {}).get("encoder"))
        from poc_pharma.shared import video_encoders as venc
        for g in groups:
            for e in g.get("encodes") or [{"name": "e0", "codec": "h264", "bit_depth": 8, "hdr": "sdr"}]:
                name = f"enc_{e['name']}.mp4"
                info = await asyncio.to_thread(check_file, files[name], g, e, dur_want)
                info["encoder"] = enc_label
                info["encoder_family"] = venc.family_of(enc_label) if enc_label != "desktop" else "desktop"
                infos[str(e["name"])] = info
        prim = str(((rspec.get("encodes") or [{}])[0] or {}).get("name") or "e0")
        main = files[f"enc_{prim}.mp4"]
        visual = await _visual_check(d, main, rspec)
        # B-01：应用端交回的字幕是一条**文本**出口（素材包 subtitles.srt 由人上传到平台）——不入库；
        # 但交回的字幕里若有发布安全闸拦的内容（受管制品价格 / 内部词…）= 篡改过的应用端：整份交卷拒收、这台不再接这条
        if _srt_ok(files.get("subs.srt")) and not await srt_passes_guard(files["subs.srt"], d):
            raise LocalRenderError(MSG["srt_rejected"], 422)
    except LocalRenderError as exc:
        if exc.status == 422:
            await decline(agent, draft_id, job, "verify")
        else:   # 还没传完 / 文件没齐（409）：不算在核对——撤掉「归位中」，JOB_MAX_S 的卡死规则照常管它（续过的租约留着无妨）
            await _mark(d, {"completing": None}, same_job=True)
        raise
    # B-01：字幕由服务器按规格自己生成（与成片引擎 _plan 同一套时间轴·规格字幕已过安全闸）；
    # 封面由服务器从核对通过的 mp4 抽帧重做（像素重建·不收应用端 JPEG——像素里画什么服务器看不见）
    srt_path = await asyncio.to_thread(server_srt, rspec, infos[prim], sdir)
    cover_path = await asyncio.to_thread(server_cover, main, rspec, sdir)
    res: dict[str, Any] = {"mp4": str(main), "duration": infos[prim]["duration"],
                           "srt": str(srt_path) if srt_path is not None else None,
                           "cover": str(cover_path) if cover_path is not None else None,
                           "timeline": None,
                           "encodes": {n: {"mp4": str(files[f"enc_{n}.mp4"]), "info": infos[n]}
                                       for n in (str(e["name"]) for e in rspec.get("encodes") or [{"name": "e0"}])}}
    also = []
    for g in rspec.get("also") or []:
        also.append((g, sdir, {"encodes": {str(e["name"]): {"mp4": str(files[f"enc_{e['name']}.mp4"]),
                                                           "info": infos[str(e["name"])]} for e in g.get("encodes") or []}}))
    if also:
        res["_also"] = also
    r0 = {**((d.get("video") or {}).get("render") or {}), "verify": visual}
    r0.pop("completing", None)
    if visual == "none" and r0.get("mode") != "preview":
        # 终版在员工电脑上出、又没有新鲜参照预览可比画面：成片状态里明说（老板预览确认页提醒一句·不额外出参照预览=）
        r0["desktop_unverified"] = True
    try:
        if r0.get("mode") == "preview":
            eff = await cj.effective_media(eid, d)
            ok = await cj._install_preview(d, res, sdir, r0, eff, where="desktop")
        else:
            ok = await cj._install_outputs(d, res, sdir, rspec, spec_store, r0)
    except cs.ContentError as exc:
        # 归位时内容刚被改了 / 已提交审批（与服务器出片同一句·同样标失败）——不留一条永远「成片中」的任务
        await _fail(d, str(exc))
        _cleanup_staging(eid, job)
        raise LocalRenderError(str(exc), 409) from None
    _cleanup_staging(eid, job)
    if not ok:
        raise LocalRenderError(MSG["job_changed"], 409)
    return {"ok": True, "verify": visual}


def _srt_ok(p: Path | None) -> bool:
    """字幕文件：UTF-8 文本、没有 NUL、不超过 8MB（不合格 = 不收这份字幕·成片照收）。"""
    if p is None:
        return False
    try:
        raw = p.read_bytes()
        return len(raw) <= 8 * 1024 * 1024 and b"\x00" not in raw and bool(raw.decode("utf-8").strip())
    except (OSError, UnicodeDecodeError):
        return False


_SRT_TIME = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}")


def srt_texts(raw: str) -> list[str]:
    """SRT 文本 → 每条字幕的正文（去掉序号行与时间码行·空行分隔）。不是标准 SRT 也照拆：所有非序号非时间码的行都算正文。"""
    out: list[str] = []
    cur: list[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        s = line.strip()
        if not s:
            if cur:
                out.append("\n".join(cur))
                cur = []
            continue
        if _SRT_TIME.match(s) or (s.isdigit() and not cur):
            continue
        cur.append(s)
    if cur:
        out.append("\n".join(cur))
    return out


async def srt_passes_guard(p: Path, draft: dict[str, Any]) -> bool:
    """应用端交回的字幕逐条过发布安全闸的确定性规则（价格红线文本侧 rx_scrub / 对外资料准入 / 绝对化 / 密钥 / 内部名——只调用不改）。
    任一条被拦 → False；检查本身出错 → False（失败从严·与安全闸同口径）。不调审查员（只看规则）。"""
    try:
        from poc_pharma.shared import publish_guard
        texts = {f"srt[{i}]": t for i, t in enumerate(srt_texts(p.read_text(encoding="utf-8")))}
        if not texts:
            return True
        rep = await publish_guard.check(texts, str(draft.get("lang") or "zh"), draft.get("channels") or [],
                                        draft.get("eid"), review=False)
        return not rep.get("blocked")
    except Exception:  # noqa: BLE001 查不了 = 不收这份字幕
        return False


def _fnum(v: Any, default: float = 0.0) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(float(v)):
        return default
    return float(v)


def plan_fps(rspec: dict[str, Any], info: dict[str, Any] | None = None) -> Fraction:
    """成片引擎合成用的有理数帧率：规格里是具体帧率就按它；「跟随原片 / 自动」这类模式服务器定不了 → 用核对通过那一路
    ffprobe 回读的帧率（老实的应用端出的就是那个）；都读不出 → 30。"""
    from poc_pharma.shared import video_presets as vp
    key = rspec.get("fps")
    if key not in (None, "", 0) and str(key) not in vp.FPS_MODES:
        with contextlib.suppress(vp.PresetError, TypeError, ValueError):
            return Fraction(vp.fps_fraction(vp.parse_fps(key)))
    got = _frac((info or {}).get("fps"))
    return got if got is not None else Fraction(30)


def caption_timeline(rspec: dict[str, Any], fps: Fraction) -> list[dict[str, Any]]:
    """按成片规格算字幕时间轴 [{start, end, text}]（秒）——与成片引擎 short_video._plan 同一套算法、同一套常量
    （镜头时长按帧取整顺序排、片尾卡占位、显式 captions 按秒转帧、镜头几行字幕按时长平分并留行间隙、相邻不重叠、
    短于 2 帧的丢掉）。锁测试拿真规格对照 _plan(...).caps 逐条一致。"""
    from poc_pharma.shared import short_video as sv
    segs: list[tuple[int, int, list[str], str]] = []    # (rec_in, rec_out, 字幕行, 类型)
    cur = 0
    for sh in rspec.get("shots") or []:
        if not isinstance(sh, dict):
            continue
        dur = min(sv.MAX_SHOT_SEC, max(sv.MIN_SHOT_SEC, _fnum(sh.get("dur", 3.0), 3.0)))
        n = max(1, round(dur * fps))
        cap = sv._clean_text(sh.get("caption"), sv.MAX_CAPTION_CHARS) or None
        raw_lines: list[Any] = list(sh["lines"]) if isinstance(sh.get("lines"), list) else []
        lines = [x for x in (sv._clean_text(v, sv.MAX_CAPTION_CHARS) for v in raw_lines) if x]
        segs.append((cur, cur + n, lines or ([cap] if cap else []), "shot"))
        cur += n
    ec = rspec.get("end_card")
    if isinstance(ec, dict) and (sv._clean_text(ec.get("title"), 40) or sv._clean_text(ec.get("subtitle"), 80)):
        ed = min(6.0, max(1.5, _fnum(ec.get("dur", sv.END_CARD_SEC), sv.END_CARD_SEC)))
        n = round(ed * fps)
        segs.append((cur, cur + n, [], "end_card"))
        cur += n
    nfr = cur
    caps: list[list[Any]] = []
    raw_caps = rspec.get("captions")
    if isinstance(raw_caps, list) and raw_caps:
        for c in raw_caps[: sv.MAX_CAPTIONS]:
            if not isinstance(c, dict):
                continue
            text = sv._clean_text(c.get("text"), sv.MAX_CAPTION_CHARS)
            if not text:
                continue
            s = round(_fnum(c.get("start", 0)) * fps)
            e = round(_fnum(c.get("end", 0)) * fps)
            s, e = max(0, s), min(nfr, e)
            if e - s >= max(3, round(0.3 * fps)):
                caps.append([s, e, text])
    else:
        lead_first, lead, trail = round(0.35 * fps), round(0.12 * fps), round(0.12 * fps)
        gap = max(1, round(sv.CAPTION_LINE_GAP_SEC * fps))
        for rec_in, rec_out, texts, kind in segs:
            if kind == "end_card" or not texts:
                continue
            s = rec_in + (lead_first if rec_in == 0 else lead)
            e = rec_out - trail
            k = len(texts)
            for j, tx in enumerate(texts):
                a = s + (e - s) * j // k
                b = s + (e - s) * (j + 1) // k - (gap if j < k - 1 else 0)
                if b - a >= max(3, round(0.3 * fps)):
                    caps.append([a, b, tx])
    caps.sort(key=lambda c: int(c[0]))
    for a_, b_ in zip(caps, caps[1:], strict=False):
        if a_[1] > b_[0]:
            a_[1] = b_[0]
    return [{"start": float(Fraction(int(c[0])) / fps), "end": float(Fraction(int(c[1])) / fps), "text": str(c[2])}
            for c in caps if int(c[1]) - int(c[0]) >= 2]


def server_srt(rspec: dict[str, Any], info: dict[str, Any] | None, sdir: Path) -> Path | None:
    """服务器按规格生成字幕文件（B-01·不收应用端的）。没有一条字幕 → None（与服务器出片「空 SRT 不传」同口径）。"""
    from poc_pharma.shared.timeline_export import format_srt
    try:
        text = format_srt(caption_timeline(rspec, plan_fps(rspec, info)))
    except Exception:  # noqa: BLE001 字幕算不出来不影响成片归位（成片本身已核对过）
        return None
    if not text.strip():
        return None
    out = sdir / "subs_server.srt"
    out.write_text(text, encoding="utf-8")
    return out


def cover_time(rspec: dict[str, Any]) -> float:
    """封面取哪一刻：第一个镜头正中间（避开开头淡入与镜头间转场）；规格里没镜头 → 0。"""
    for sh in rspec.get("shots") or []:
        if isinstance(sh, dict):
            d = _fnum(sh.get("dur", 3.0), 3.0)
            return max(0.0, d / 2)
    return 0.0


def server_cover(mp4: Path, rspec: dict[str, Any], sdir: Path) -> Path | None:
    """服务器从核对通过的成片抽一帧做封面（B-01·不收应用端的 JPEG）：ffmpeg 取帧 → 从像素重建 → JPEG。取不出 → None。"""
    try:
        from PIL import Image

        from poc_pharma.shared import media_subprocess as msp
        out = msp.run(["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                       "-ss", f"{cover_time(rspec):.3f}", "-i", f"file:{mp4}", "-map", "0:v:0", "-frames:v", "1",
                       "-f", "image2pipe", "-vcodec", "png", "pipe:1"], capture_output=True, timeout=60, check=False)
        if out.returncode != 0 or not out.stdout:
            return None
        import io
        with Image.open(io.BytesIO(out.stdout)) as src:
            im = Image.frombytes("RGB", src.size, src.convert("RGB").tobytes())   # 只留像素·不带任何元数据
        p = sdir / "cover_server.jpg"
        im.save(p, "JPEG", quality=92, subsampling=0)
        return p
    except Exception:  # noqa: BLE001 封面是锦上添花：取不出不影响成片归位
        return None


async def _visual_check(d: dict[str, Any], final: Path, rspec: dict[str, Any]) -> str:
    """有新鲜草稿预览就在每个镜头正中间各比一帧：服务器出的预览 = 独立参照（server）、同一台电脑出的 = 自洽核对（self）；
    没有 → none。平均差超过 VISUAL_MAX_AVG 或有一个镜头差超过 VISUAL_MAX_ONE → 拒收（visual_mismatch）。
    阈值依据（合成样本实测）：同一规格 720p 终版对 240p 草稿预览，镜头正中间各帧差 0～4；换掉一个镜头的画面，那一帧差约 32。"""
    from poc_pharma.shared import content_jobs as cj
    v = d.get("video") or {}
    pv = v.get("preview") if isinstance(v.get("preview"), dict) else None
    r = v.get("render") or {}
    if r.get("mode") == "preview" or not pv or not pv.get("mp4"):
        return "none"
    eff = await cj.effective_media(int(d["eid"]), d)
    if not cj.preview_fresh(d, eff):
        return "none"
    ref = cs.safe_file(int(d["eid"]), int(d["id"]), str(pv["mp4"]).rsplit("/", 1)[-1], d)
    if ref is None:
        return "none"
    dist = await asyncio.to_thread(visual_distance, final, ref, sample_times(rspec))
    kind = "self" if pv.get("where") == "desktop" else "server"
    if dist is not None and (dist[0] > VISUAL_MAX_AVG or dist[1] > VISUAL_MAX_ONE):
        raise LocalRenderError(MSG["visual_mismatch"], 422)
    return kind if dist is not None else "none"


# ── 残留清扫 ──────────────────────────────────────────────────────────────
STAGING_AGE_S = 24 * 3600


async def sweep_staging(now: float | None = None) -> int:
    """回传暂存里超过一天的（任务早已结束 / 改派）整目录删掉。"""
    t = time.time() if now is None else float(now)
    n = 0
    try:
        root = staging_root()
        if not root.is_dir():
            return 0
        for edir in [p for p in root.iterdir() if p.name.isdigit() and p.is_dir() and not p.is_symlink()]:
            for jdir in [p for p in edir.iterdir() if p.is_dir() and not p.is_symlink()]:
                if t - jdir.stat().st_mtime > STAGING_AGE_S:
                    shutil.rmtree(jdir, ignore_errors=True)
                    n += 1
    except (OSError, cs.ContentError):
        return n
    return n


_PRIVATE_RENDER_KEYS = frozenset({"agent", "skip", "prev_agent", "key", "spec", "pdig", "target", "job",
                                  "confirm_by", "confirmed_by"})


def public_render(r: Any) -> dict[str, Any]:
    """草稿视图里的成片状态：去掉派单内部键（电脑编号 / 任务号 / 指纹 / 改派名单）——界面只要 where / 电脑名 / 等待原因与时限。
    没有派过单的成片状态逐字节原样返回。"""
    if not isinstance(r, dict):
        return {}
    if not (_PRIVATE_RENDER_KEYS & set(r)):
        return r
    return {k: v for k, v in r.items() if k not in _PRIVATE_RENDER_KEYS}


def agent_view(a: dict[str, Any]) -> dict[str, Any]:
    """电脑列表（给本人看）：不含密钥哈希。"""
    info = a.get("info") or {}
    t = now_s()
    return {"agent_id": a["agent_id"], "label": info.get("label") or "", "platform": info.get("platform") or "",
            "app_version": info.get("app_version") or "", "engine": info.get("engine") or {},
            "online": t - float(a.get("seen_at") or 0) <= ONLINE_S, "paused": bool((a.get("state") or {}).get("paused"))}


__all__ = ["ACCEPT_S", "COMPLETE_LEASE_S", "CONFIRM_CHOICES", "DECLINE_REASONS", "ENCODERS", "LEASE_S", "MSG",
           "LocalRenderError", "PayloadError", "REASSIGN_S", "WAIT_MAX_S", "accept", "agent_view", "auth_agent", "beat",
           "blob_finish", "blob_put", "blob_start", "build_job", "candidates", "capable", "caption_timeline", "check_file",
           "complete", "confirm_server", "cover_time", "decline", "expected_duration",
           "expected_files", "frame_dhash", "job_beat", "job_for", "job_payload", "local_needed", "maybe_dispatch",
           "norm_engine", "out_put", "out_start", "payload_digest", "plan_fps", "portable_spec", "reap_loop", "reap_once",
           "register", "registered_any", "revoke", "server_can", "server_cover", "server_srt", "srt_passes_guard",
           "srt_texts", "sweep_staging", "visual_distance"]
