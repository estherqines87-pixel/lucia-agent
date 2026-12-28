"""对话中枢大文件分片断点续传。

起因：对话中枢的附件走单个请求（`/api/dashboard/upload`·单文件 100MB·一次 10 个），手机拍的视频经常超过 100MB，而且远
程访问经 Cloudflare 隧道，单个请求最多 100MB——大视频根本发不出去。照内容中心 G1「素材进来」（shared/content_upload.py）
同一套做法给对话中枢做分片续传：

  建上传 POST /api/dashboard/chat-uploads {name,size,fp,source,mime}
  → 按片号 POST …/{id}/chunks/{i}（原始字节·每片默认 32MB·≤ 90MB 过 Cloudflare·乱序 / 并行 / 重传都行·可带逐片 sha256）
  → 收尾 POST …/{id}/complete {sha256: 整个文件}
  → 后台核对整文件校验值 + 读取（视频：抽关键帧 + 转写声音·与单请求上传同一条读法，只是按路径读、不进内存）
  → 前端轮询 GET …/{id} 到 done（带回与单请求上传同一形状的附件）/ failed（人话原因）。
  断网 / 关页面后 24 小时内（CHAT_UPLOAD_TTL_H）再选同一个文件（名字 + 大小 + 修改时间指纹一样）→ 认回原来那次，只补缺的片。

谁的：每次上传只属于发起它的那个人（企业 + 账号都对上）；别人的编号一律「不在了」（不区分「不是你的」与「不存在」）。
  需要个人账号（共享令牌 / 厂商账号不能发大文件）。
放哪：真磁盘暂存目录（`CHAT_UPLOAD_DIR`，默认 KB_MEDIA_SPILL_DIR 下的 chat_uploads/·媒体暂存卷·**不在素材目录里＝不进
  备份**），每家企业 / 每个人一个子目录，路径只由整数与随机编号拼成；读完当场删数据（原件另按 upload_vault 规矩加密留
  存 7 天）。读出的结果（关键帧 + 文字）只放进程内存、交给前端后 1 小时内清掉——不在磁盘上留明文转写。上限：不写死
  100MB——单文件 ≤ min(服务器暂存盘剩余 − 余量 − 进行中上传预占, 本企业配额剩余)。企业配额照对话原件留存的规矩：默认等
  于 `UPLOAD_VAULT_MAX_GB`（`CHAT_UPLOAD_QUOTA_GB` 可单独设）；暂存盘是内存盘（老部署没挂媒体暂存卷）→ 不收大文件、如
  实说。超过单请求上限（DASH_UPLOAD_MAX_MB）的只收视频和录音（按文件内容判型·换扩展名骗不过）；其它类型请压缩或拆分——
  如实说，不假装收下。开关：企业级 `FF_CHAT_BIG_UPLOAD`（出厂开）；我方托管（中央多租户）默认不开——服务器读视频吃的是
  我们的算力（本机出片总原则），`CHAT_BIG_UPLOAD_HOSTED=1` 才开（待定）；应急总闸 `CHAT_BIG_UPLOAD=0`。单进程假设：进
  行中的读取任务与结果在 main 进程内存里（main 只跑一个 uvicorn 进程）。重启后：传了一半的照样接着传；读取中的从头再读
  一遍；读完还没取走的结果没了 → 告诉用户重新上传。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

_MB = 1024 * 1024
_GB = 1024 * _MB


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.getenv(name, str(default))))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


CHUNK_BYTES = max(5, min(90, _env_int("CHAT_UPLOAD_CHUNK_MB", 32))) * _MB   # Cloudflare 单请求 100MB：每片封顶 90MB
CHUNK_HARD_MAX = 90 * _MB
BIG_AT = max(1, _env_int("CHAT_UPLOAD_BIG_AT_MB", 64)) * _MB                 # 前端：超过这个大小走分片（以下走单请求）
UPLOAD_TTL_S = _env_float("CHAT_UPLOAD_TTL_H", 24) * 3600                    # 多久没动静算放弃
DONE_KEEP_S = 3600                                                           # 读完的结果 / 失败记录留多久给前端取
PROCESS_TIMEOUT_S = _env_float("CHAT_UPLOAD_PROCESS_TIMEOUT_S", 3600)        # 读一个大文件最多多久
DISK_RESERVE_GB = _env_float("CHAT_UPLOAD_DISK_RESERVE_GB", 20)              # 与内容中心同口径（20GB 或 5% 取大）
DISK_RESERVE_PCT = _env_float("CHAT_UPLOAD_DISK_RESERVE_PCT", 5)
MAX_PER_USER = max(1, _env_int("CHAT_UPLOAD_MAX_PER_USER", 5))               # 一个人同时进行中的上传
MAX_PER_ENT = max(1, _env_int("CHAT_UPLOAD_MAX_PER_ENT", 20))                # 一家企业同时进行中的上传
FLAG = "FF_CHAT_BIG_UPLOAD"
BIG_KINDS = ("video", "audio")
HEAD_BYTES = 64 * 1024                                                       # 判型读这么多（与 media_sniff.HEAD_BYTES 一致）
STATES = ("receiving", "processing", "done", "failed")
_SID = re.compile(r"^cu_[0-9a-f]{24}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_FP = re.compile(r"[^\w.:\-]")
_CONV_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,80}$")

# 给界面的固定文字（中文原文·英 / 马译文在前端词典·test_b10_chat_upload 锁）
MSG: dict[str, str] = {
    "off": "这台服务器暂未开启大文件发送，请把文件压缩到 100MB 以内再发",
    "personal": "请使用个人账号登录后再发大文件",
    "bad_size": "文件大小不对，请重新选择文件",
    "no_session": "这次上传已经过期或被取消了，请重新选择文件",
    "not_receiving": "这次上传已经在处理或已结束",
    "bad_index": "分片编号不对",
    "chunk_short": "这一片没传完整，请重试",
    "chunk_long": "这一片比约定的大，已丢弃",
    "chunk_bad_sha": "这一片在传输中损坏了，请重试",
    "bad_sha": "文件校验值格式不对",
    "sha_mismatch": "文件校验不一致（传输中可能出错了），请重新上传",
    "first_chunk": "第一片还没传上来，请稍后再试",
    "not_media": "这个文件按内容看不是视频或录音，没有收下；超过 100MB 的文件目前只能发视频和录音",
    "too_many": "同时上传的大文件太多了，请等前面的传完再发",
    "too_many_ent": "公司里同时上传的大文件太多了，请稍后再发",
    "ram_disk": "服务器的暂存空间不适合放大文件，请联系管理员检查服务器存储（大文件暂时发不了）",
    "disk_unknown": "服务器暂存空间暂时不可用，请联系管理员检查服务器存储",
    "process_failed": "这个文件没能读出来，请重新上传",
    "interrupted": "上传处理被系统重启打断了，请重新上传",
    "timeout": "这个文件太长，没能在规定时间内读完，请剪短后再发",
}
# 带名字 / 大小的句型（前端词典按句型代入·{x}=文件名 {a}{b}=大小文字）
TPL_KIND = "「{x}」超过 100MB：大文件目前只能发视频和录音，其它文件请压缩或拆分后再发"
TPL_RAW = "「{x}」是相机原始格式，对话里读不了——请先导出成 MP4 再发"
TPL_DISK = "服务器暂存空间不够了：还能放约 {a}，这个文件有 {b}。请稍后再发，或请管理员清理服务器存储"
TPL_QUOTA = "本公司正在上传的大文件太多了：还能放约 {a}，这个文件有 {b}。请等前面的传完再发"
TPL_MISSING = "还有 {n} 片没传完"


class ChatUploadError(Exception):
    """给用户看的错误（str=人话·status=HTTP 状态）。"""
    status = 400


class GoneError(ChatUploadError):
    status = 404


class StateError(ChatUploadError):
    status = 409


class ChunkError(ChatUploadError):
    """这一片不完整 / 多了 / 校验不对：前端自动重传这一片（422=可重试）。"""
    status = 422


class FullError(ChatUploadError):
    status = 507


class OffError(ChatUploadError):
    status = 403


# ── 配置 ─────────────────────────────────────────────────────────────────────
def single_max() -> int:
    """单请求上传的单文件上限（与 dashboard_api._UPLOAD_MAX_BYTES 同一个 env·不 import 它免得循环导入）。"""
    return max(1, _env_int("DASH_UPLOAD_MAX_MB", 100)) * _MB


def quota_bytes() -> int:
    """每家企业同时在传的大文件总量上限：CHAT_UPLOAD_QUOTA_GB 设了用它；否则照对话原件留存的企业总量（UPLOAD_VAULT_MAX_GB·默认 5）。"""
    gb = _env_float("CHAT_UPLOAD_QUOTA_GB", 0)
    if gb > 0:
        return int(gb * _GB)
    try:
        from poc_pharma.shared import upload_vault
        cap = upload_vault.cap_bytes()
    except Exception:  # noqa: BLE001
        cap = 0
    return cap if cap > 0 else 5 * _GB


def root() -> Path:
    d = os.getenv("CHAT_UPLOAD_DIR", "").strip()
    if d:
        return Path(d)
    try:
        from poc_pharma.shared import kb_media
        base = kb_media._spill_dir()
    except Exception:  # noqa: BLE001
        import tempfile
        base = tempfile.gettempdir()
    return Path(base) / "chat_uploads"


def _ram_disk(p: Path) -> bool:
    """暂存目录在内存盘上（tmpfs / ramfs·写进去全算容器内存）→ 不收大文件。判不出来当是（宁可少收也不 OOM）。"""
    try:
        real = os.path.realpath(p)
        best, fstype = "", ""
        with open("/proc/mounts", encoding="utf-8") as fh:
            for ln in fh:
                parts = ln.split()
                if len(parts) < 3:
                    continue
                mp = parts[1]
                if (real == mp or real.startswith(mp.rstrip("/") + "/")) and len(mp) > len(best):
                    best, fstype = mp, parts[2]
        return fstype in ("tmpfs", "ramfs")
    except OSError:
        return True


def enabled(eid: int | None) -> bool:
    """这家企业能不能发大文件。应急总闸 CHAT_BIG_UPLOAD=0；我方托管要 CHAT_BIG_UPLOAD_HOSTED=1；企业开关 FF_CHAT_BIG_UPLOAD（出厂开）。"""
    if os.getenv("CHAT_BIG_UPLOAD", "1").strip() == "0":
        return False
    try:
        from poc_pharma.shared import hosting
        if hosting.is_hosted() and os.getenv("CHAT_BIG_UPLOAD_HOSTED", "0").strip() != "1":
            return False
    except Exception:  # noqa: BLE001 判不出部署形态：按私有化（客户自己的机器）
        pass
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid) if eid else None, FLAG, default=True))
    except Exception:  # noqa: BLE001
        return True


def owner_of(user: dict[str, Any]) -> tuple[int, int] | None:
    """会话本人（个人账号）→ (企业号·单租户为 0, 账号号)；共享令牌 / 厂商 / 没有账号号 → None。"""
    if not isinstance(user, dict) or user.get("legacy") or str(user.get("role") or "") == "vendor":
        return None
    try:
        uid = int(user.get("user_id"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    eid_raw = user.get("enterprise_id")
    try:
        eid = int(eid_raw) if eid_raw is not None else 0
    except (TypeError, ValueError):
        return None
    if uid <= 0 or eid < 0:
        return None
    return eid, uid


def _human(n: float) -> str:
    n = max(0.0, float(n))

    def _num(x: float) -> str:
        return str(round(x)) if abs(x - round(x)) < 0.05 else f"{x:.1f}"

    if n >= 1024 * _GB:
        return f"{_num(n / (1024 * _GB))} TB"
    if n >= _GB:
        return f"{_num(n / _GB)} GB"
    return f"{max(1, round(n / _MB))} MB"


# ── 会话目录 ────────────────────────────────────────────────────────────
def _udir(eid: int, uid: int) -> Path:
    return root() / f"e{int(eid)}" / f"u{int(uid)}"


def _sdir(eid: int, uid: int, sid: str) -> Path:
    if not _SID.match(str(sid or "")):
        raise GoneError(MSG["no_session"])
    return _udir(eid, uid) / sid


def _read_meta(d: Path) -> dict[str, Any] | None:
    try:
        m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        return m if isinstance(m, dict) else None
    except (OSError, ValueError):
        return None


def _write_meta(d: Path, meta: dict[str, Any]) -> None:
    meta["updated_at"] = time.time()
    tmp = d / f".meta.{secrets.token_hex(4)}.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "meta.json")


_LOCKS: dict[str, asyncio.Lock] = {}
_TASKS: dict[str, asyncio.Task[Any]] = {}
_PROGRESS: dict[str, int] = {}
_RESULTS: dict[str, tuple[float, dict[str, Any]]] = {}
_HASH_STOP: dict[str, threading.Event] = {}
_SEM: asyncio.Semaphore | None = None
_SEM_N = max(1, _env_int("CHAT_UPLOAD_PROCESS_CONC", 2))

Processor = Callable[[dict[str, Any], Path], Awaitable[dict[str, Any]]]
_PROCESSOR: Processor | None = None


def set_processor(fn: Processor | None) -> None:
    """读文件的那一步由接口层给（dashboard_api 的读法 + 原件留存 + 对话登记·免得这里反过来 import 接口层）。"""
    global _PROCESSOR
    _PROCESSOR = fn


def _sem() -> asyncio.Semaphore:
    global _SEM
    if _SEM is None:
        _SEM = asyncio.Semaphore(_SEM_N)
    return _SEM


def _lock(sid: str) -> asyncio.Lock:
    lk = _LOCKS.get(sid)
    if lk is None:
        lk = _LOCKS[sid] = asyncio.Lock()
    return lk


def _chunk_len(meta: dict[str, Any], index: int) -> int:
    size, cs = int(meta["size"]), int(meta["chunk_size"])
    return min(cs, size - index * cs)


def _received(d: Path) -> list[int]:
    try:
        return sorted(int(p.name) for p in (d / "chunks").iterdir() if p.name.isdigit())
    except OSError:
        return []


def _ranges(idx: list[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for i in idx:
        if out and out[-1][1] == i - 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


def _activity(d: Path, meta: dict[str, Any]) -> float:
    t = float(meta.get("updated_at") or 0)
    for sub in ("chunks", "data.part"):
        with contextlib.suppress(OSError):
            t = max(t, (d / sub).stat().st_mtime)
    return t


def view(meta: dict[str, Any], d: Path | None = None) -> dict[str, Any]:
    """一次上传给界面的样子（不含任何服务器路径与账号信息）。与内容中心的上传视图同形状（前端续传引擎共用）。"""
    sid = str(meta.get("id"))
    got = _received(d) if d is not None else []
    size, csz = int(meta.get("size") or 0), int(meta.get("chunk_size") or CHUNK_BYTES)
    st = str(meta.get("state") or "receiving")
    rb = size if st in ("processing", "done") else sum(min(csz, size - i * csz) for i in got)
    exp = (_activity(d, meta) if d is not None else float(meta.get("updated_at") or 0)) + UPLOAD_TTL_S
    return {"id": sid, "label": meta.get("label") or "", "size": size, "chunk_size": csz,
            "n_chunks": int(meta.get("n_chunks") or 0), "received_ranges": _ranges(got) if st == "receiving" else [],
            "received_bytes": rb, "state": st, "stage": str(meta.get("stage") or ""), "error": meta.get("error") or "",
            "source": meta.get("source") or "web", "fp": meta.get("fp") or "",
            "progress": _PROGRESS.get(sid, 0) if st == "processing" else (rb if st == "receiving" else size),
            "kind": str((meta.get("det") or {}).get("kind") or ""), "created_at": meta.get("created_at"),
            "expires_at": int(exp) if st == "receiving" else None}


def _iter_sessions(eid: int | None = None, uid: int | None = None) -> list[tuple[Path, dict[str, Any]]]:
    out: list[tuple[Path, dict[str, Any]]] = []
    base = root()
    try:
        edirs = [base / f"e{int(eid)}"] if eid is not None else [p for p in base.iterdir() if re.fullmatch(r"e\d+", p.name)]
    except OSError:
        return out
    for ed in edirs:
        try:
            udirs = [ed / f"u{int(uid)}"] if uid is not None else [p for p in ed.iterdir() if re.fullmatch(r"u\d+", p.name)]
        except OSError:
            continue
        for ud in udirs:
            try:
                subs = [p for p in ud.iterdir() if _SID.match(p.name) and p.is_dir() and not p.is_symlink()]
            except OSError:
                continue
            for sd in subs:
                m = _read_meta(sd)
                if m is not None:
                    out.append((sd, m))
    return out


def _active(m: dict[str, Any]) -> bool:
    return m.get("state") in ("receiving", "processing")


def _drop_data(d: Path) -> None:
    shutil.rmtree(d / "chunks", ignore_errors=True)
    (d / "data.part").unlink(missing_ok=True)


def _fail(d: Path, meta: dict[str, Any], msg: str) -> dict[str, Any]:
    """失败：数据当场删（不占盘），只留一条记录给界面看原因（DONE_KEEP_S 后清）。"""
    _drop_data(d)
    meta.update(state="failed", error=msg, stage="")
    with contextlib.suppress(OSError):
        _write_meta(d, meta)
    sid = str(meta.get("id"))
    _PROGRESS.pop(sid, None)
    _RESULTS.pop(sid, None)
    return meta


# ── 磁盘 / 配额 ─────────────────────────────────────────────────────────
def _pending(sessions: list[tuple[Path, dict[str, Any]]]) -> int:
    """进行中的上传还没写下来的字节（预占：两个人同时传 3GB 不会都以为空间够）。"""
    n = 0
    for d, m in sessions:
        if not _active(m):
            continue
        try:
            st = (d / "data.part").stat()
            have = int(getattr(st, "st_blocks", 0)) * 512 or st.st_size
        except OSError:
            have = 0
        n += max(0, int(m.get("size") or 0) - have)
    return n


def disk_status(eid: int) -> dict[str, Any]:
    """{available, quota, quota_left, ram}（字节）。拿不到磁盘信息 → available=None。"""
    base = root()
    try:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        du = shutil.disk_usage(base)
    except OSError:
        return {"available": None, "quota": quota_bytes(), "quota_left": 0, "ram": False}
    if _ram_disk(base):
        return {"available": None, "quota": quota_bytes(), "quota_left": 0, "ram": True}
    reserve = int(max(DISK_RESERVE_GB * _GB, du.total * DISK_RESERVE_PCT / 100.0))
    every = _iter_sessions()
    avail = max(0, int(du.free) - reserve - _pending(every))
    quota = quota_bytes()
    used = sum(int(m.get("size") or 0) for _d, m in every if _active(m) and int(m.get("eid") or 0) == int(eid))
    return {"available": avail, "quota": quota, "quota_left": max(0, quota - used), "ram": False}


def ensure_room(eid: int, need: int) -> None:
    st = disk_status(eid)
    if st["available"] is None:
        raise FullError(MSG["ram_disk"] if st.get("ram") else MSG["disk_unknown"])
    if need > st["available"]:
        raise FullError(TPL_DISK.replace("{a}", _human(st["available"])).replace("{b}", _human(need)))
    if need > st["quota_left"]:
        raise FullError(TPL_QUOTA.replace("{a}", _human(st["quota_left"])).replace("{b}", _human(need)))


def limits(user: dict[str, Any]) -> dict[str, Any]:
    """给前端：开没开、多大走分片、一片多大、现在最多能发多大（按磁盘余量与企业配额现算）。"""
    who = owner_of(user)
    eid = who[0] if who else 0
    on = bool(who) and enabled(eid or None)
    out: dict[str, Any] = {"enabled": on, "big_at": BIG_AT, "chunk_size": CHUNK_BYTES, "single_max": single_max(),
                           "max_bytes": 0, "kinds": list(BIG_KINDS), "reason": ""}
    if not who:
        out["reason"] = MSG["personal"]
        return out
    if not on:
        out["reason"] = MSG["off"]
        return out
    st = disk_status(eid)
    if st["available"] is None:
        out["reason"] = MSG["ram_disk"] if st.get("ram") else MSG["disk_unknown"]
        return out
    out["max_bytes"] = int(min(st["available"], st["quota_left"]))
    return out


def _ext(name: str) -> str:
    return Path(str(name or "")).suffix.lower()


def _label(name: str) -> str:
    """只当展示用的文件名：去路径、去控制字符、截长。"""
    s = str(name or "").replace("\\", "/").split("/")[-1]
    s = "".join(c for c in s if c.isprintable()).strip()
    return s[:200] or "file"


# ── 建上传 / 收片 / 收尾 ─────────────────────────────────────────────────
async def create(user: dict[str, Any], *, name: str, size: Any, fp: str = "", source: str = "web",
                 mime: str = "", conv: str = "") -> dict[str, Any]:
    """建一次分片上传（或接着上次的：同一个人、同一个文件指纹、同样大小、还没结束 → 返回原来那次）。"""
    who = owner_of(user)
    if who is None:
        raise OffError(MSG["personal"])
    eid, uid = who
    if not enabled(eid or None):
        raise OffError(MSG["off"])
    try:
        n = int(size)
    except (TypeError, ValueError):
        raise ChatUploadError(MSG["bad_size"]) from None
    if n <= 0:
        raise ChatUploadError(MSG["bad_size"])
    label = _label(name)
    fp = _SAFE_FP.sub("", str(fp or ""))[:160]
    src = source if source in ("web", "desktop") else "web"
    mine = _iter_sessions(eid, uid)
    if fp:
        for d, m in mine:
            same = m.get("fp") == fp and int(m.get("size") or 0) == n
            # 没传完的接着传；正在读的等它读完；读完还没取走的直接拿结果（再拖一次同一个文件不用重传）
            if same and (_active(m) or (m.get("state") == "done" and str(m.get("id")) in _RESULTS)):
                return view(m, d)
    big = n > single_max()
    if big:
        from poc_pharma.shared import media_reader as mr
        ext = _ext(label)
        if ext in mr.UNDECODABLE_VIDEO:
            raise ChatUploadError(TPL_RAW.replace("{x}", label))
        if ext not in set(mr.VIDEO_EXTS) | set(mr.AUDIO_EXTS):
            raise ChatUploadError(TPL_KIND.replace("{x}", label))
    if sum(1 for _d, m in mine if _active(m)) >= MAX_PER_USER:
        raise ChatUploadError(MSG["too_many"])
    if sum(1 for _d, m in _iter_sessions(eid) if _active(m)) >= MAX_PER_ENT:
        raise ChatUploadError(MSG["too_many_ent"])
    ensure_room(eid, n)
    sid = "cu_" + secrets.token_hex(12)
    d = _sdir(eid, uid, sid)
    (d / "chunks").mkdir(mode=0o700, parents=True, exist_ok=False)
    (d / "data.part").touch(mode=0o600)
    csz = CHUNK_BYTES
    # user=后台读取时要用的最少身份信息（原件留存 / 对话登记 / 留痕）——不存令牌、不存任何凭证
    who_min = {k: user.get(k) for k in ("user_id", "enterprise_id", "role", "open_id", "account") if user.get(k) is not None}
    meta = {"id": sid, "eid": eid, "uid": uid, "user": who_min, "label": label, "mime": str(mime or "")[:100],
            "conv": conv if isinstance(conv, str) and _CONV_RE.match(conv) else "", "size": n, "chunk_size": csz,
            "n_chunks": (n + csz - 1) // csz, "fp": fp, "source": src, "big": big, "state": "receiving", "stage": "",
            "created_at": time.time(), "det": None}
    _write_meta(d, meta)
    return view(meta, d)


def load(user: dict[str, Any], sid: str) -> tuple[Path, dict[str, Any]]:
    """本人的这次上传；别人的 / 不存在 / 编号不合法 → GoneError（不区分）。"""
    who = owner_of(user)
    if who is None:
        raise GoneError(MSG["no_session"])
    eid, uid = who
    d = _sdir(eid, uid, sid)
    m = _read_meta(d)
    if m is None or int(m.get("eid") or 0) != eid or int(m.get("uid") or 0) != uid or m.get("id") != sid:
        raise GoneError(MSG["no_session"])
    return d, m


async def put_chunk(user: dict[str, Any], sid: str, index: int, body: AsyncIterator[bytes],
                    chunk_sha: str = "") -> dict[str, Any]:
    """收一片（片号 0 起·写到 data.part 的对应位置·乱序 / 并行 / 重传都行）。边收边数，多一个字节都不要。"""
    d, meta = load(user, sid)
    if meta.get("state") != "receiving":
        raise StateError(MSG["not_receiving"])
    n_chunks = int(meta["n_chunks"])
    try:
        idx = int(index)
    except (TypeError, ValueError):
        raise ChatUploadError(MSG["bad_index"]) from None
    if not (0 <= idx < n_chunks):
        raise ChatUploadError(MSG["bad_index"])
    want = _chunk_len(meta, idx)
    with contextlib.suppress(OSError):
        free = shutil.disk_usage(d).free
        if free < want + 64 * _MB:
            raise FullError(TPL_DISK.replace("{a}", _human(max(0, free - 64 * _MB))).replace("{b}", _human(want)))
    off = idx * int(meta["chunk_size"])
    h = hashlib.sha256()
    got = 0
    head = b""
    buf = bytearray()
    try:
        fd = os.open(d / "data.part", os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        raise GoneError(MSG["no_session"]) from None
    try:
        async for piece in body:
            if not piece:
                continue
            got += len(piece)
            if got > want:
                raise ChunkError(MSG["chunk_long"])
            h.update(piece)
            if idx == 0 and len(head) < HEAD_BYTES:
                head += piece[:HEAD_BYTES - len(head)]
            buf += piece
            if len(buf) >= 4 * _MB:
                pos, data = off + got - len(buf), bytes(buf)
                buf.clear()
                await asyncio.to_thread(os.pwrite, fd, data, pos)
        if buf:
            await asyncio.to_thread(os.pwrite, fd, bytes(buf), off + got - len(buf))
    finally:
        os.close(fd)
    if got != want:
        raise ChunkError(MSG["chunk_short"])
    hexd = h.hexdigest()
    if chunk_sha and chunk_sha.strip().lower() != hexd:
        raise ChunkError(MSG["chunk_bad_sha"])
    if idx == 0 and meta.get("big"):
        async with _lock(sid):
            meta = _read_meta(d) or meta
            from poc_pharma.shared import media_sniff as ms
            det = ms.classify(head, str(meta.get("label") or ""))
            if det is None or det.get("kind") not in BIG_KINDS:
                _fail(d, meta, MSG["not_media"])
                raise ChatUploadError(MSG["not_media"])
            meta["det"] = {k: det.get(k) for k in ("kind", "family", "ext", "fmt_label")}
            _write_meta(d, meta)
    try:                                     # 这期间被取消了（目录已删）：别再写标记
        tmp = d / "chunks" / f".{idx}.{secrets.token_hex(3)}"
        tmp.write_text(hexd, encoding="ascii")
        os.replace(tmp, d / "chunks" / str(idx))
    except FileNotFoundError:
        raise GoneError(MSG["no_session"]) from None
    got_list = _received(d)
    return {"index": idx, "received": len(got_list), "n_chunks": n_chunks,
            "received_bytes": sum(_chunk_len(meta, i) for i in got_list)}


async def complete(user: dict[str, Any], sid: str, sha256: str) -> dict[str, Any]:
    """全部片都到了 → 后台核对整文件 sha256 + 读取（界面轮询这次上传直到 done / failed）。缺片 409。"""
    want = str(sha256 or "").strip().lower()
    if not _HEX64.match(want):
        raise ChatUploadError(MSG["bad_sha"])
    async with _lock(sid):
        d, meta = load(user, sid)
        if meta.get("state") in ("processing", "done"):
            return view(meta, d)
        if meta.get("state") != "receiving":
            raise StateError(meta.get("error") or MSG["not_receiving"])
        missing = int(meta["n_chunks"]) - len(_received(d))
        if missing > 0:
            raise StateError(TPL_MISSING.replace("{n}", str(missing)))
        if meta.get("big") and not meta.get("det"):
            raise StateError(MSG["first_chunk"])
        meta.update(state="processing", client_sha=want, stage="verify")
        _write_meta(d, meta)
    _spawn(sid, _process(d, sid))
    return view(meta, d)


def _spawn(sid: str, coro: Any) -> None:
    if sid in _TASKS and not _TASKS[sid].done():
        coro.close()
        return
    task: asyncio.Task[Any] = asyncio.create_task(coro)
    _TASKS[sid] = task

    def _done(t: asyncio.Task[Any]) -> None:
        if _TASKS.get(sid) is t:
            _TASKS.pop(sid, None)

    task.add_done_callback(_done)


def _hash_file(p: Path, sid: str) -> str:
    h = hashlib.sha256()
    done = 0
    stop = _HASH_STOP.setdefault(sid, threading.Event())
    with p.open("rb") as fh:
        while True:
            if stop.is_set():
                raise OSError("cancelled")
            block = fh.read(8 * _MB)
            if not block:
                break
            h.update(block)
            done += len(block)
            _PROGRESS[sid] = done
    return h.hexdigest()


async def _process(d: Path, sid: str) -> None:
    """核对 + 读取。任何一步没过 → 这次上传标失败（原因给人看）、数据删干净。"""
    async with _sem():
        meta = _read_meta(d)
        if meta is None or meta.get("state") != "processing":
            return
        data = d / "data.part"
        try:
            if not data.is_file() or data.stat().st_size != int(meta["size"]):
                _fail(d, meta, MSG["interrupted"])
                return
            sha = await asyncio.to_thread(_hash_file, data, sid)
            if meta.get("client_sha") and sha != meta["client_sha"]:
                _fail(d, meta, MSG["sha_mismatch"])
                return
            meta.update(stage="read", sha256=sha)
            _write_meta(d, meta)
            proc = _PROCESSOR
            if proc is None:
                _fail(d, meta, MSG["process_failed"])
                return
            item = await asyncio.wait_for(proc(dict(meta), data), timeout=PROCESS_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            _fail(d, meta, MSG["timeout"])
            return
        except ChatUploadError as exc:
            _fail(d, meta, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 意外：记日志、给人话
            print(f"[chat_upload] 读取失败 sid={sid}: {type(exc).__name__}")
            _fail(d, meta, MSG["process_failed"])
            return
        finally:
            _HASH_STOP.pop(sid, None)
        if not d.is_dir():                        # 读的时候被取消了：结果不要
            return
        _RESULTS[sid] = (time.time(), item if isinstance(item, dict) else {})
        _drop_data(d)                             # 读完当场删数据（原件另按 upload_vault 规矩加密留存）
        meta.update(state="done", stage="", error="")
        meta.pop("client_sha", None)
        _write_meta(d, meta)
        _PROGRESS.pop(sid, None)


def kick_orphan(d: Path, m: dict[str, Any]) -> None:
    """重启后接着做：读取中、而本进程没在跑的 → 从头再读一遍（数据还在）。"""
    sid = str(m.get("id"))
    if sid in _TASKS or m.get("state") != "processing":
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    _spawn(sid, _process(d, sid))


def get(user: dict[str, Any], sid: str) -> dict[str, Any]:
    """一次上传的进度；读完的带回附件（与单请求上传返回的单个文件同一形状）。"""
    d, m = load(user, sid)
    if m.get("state") == "done" and sid not in _RESULTS:
        m = _fail(d, m, MSG["interrupted"])          # 结果只在内存里：重启后没了
    kick_orphan(d, m)
    out: dict[str, Any] = {"upload": view(m, d)}
    if m.get("state") == "done":
        out["item"] = _RESULTS[sid][1]
    return out


async def cancel(user: dict[str, Any], sid: str) -> None:
    """放弃这次上传：传了一半的立刻删；读取中的停下、结果不要；读完的结果丢掉。"""
    d, _m = load(user, sid)
    stop = _HASH_STOP.get(sid)
    if stop is not None:
        stop.set()
    task = _TASKS.pop(sid, None)
    shutil.rmtree(d, ignore_errors=True)
    if task is not None and not task.done():
        task.cancel()
    _PROGRESS.pop(sid, None)
    _RESULTS.pop(sid, None)
    _LOCKS.pop(sid, None)


async def forget_user(user_id: int) -> int:
    """删除账户时连带：这个人所有进行中 / 刚结束的上传整目录删（所有企业目录下）。返回删了几个。"""
    n = 0
    for d, m in _iter_sessions():
        if int(m.get("uid") or 0) != int(user_id):
            continue
        sid = str(m.get("id"))
        task = _TASKS.pop(sid, None)
        if task is not None and not task.done():
            task.cancel()
        shutil.rmtree(d, ignore_errors=True)
        _RESULTS.pop(sid, None)
        _PROGRESS.pop(sid, None)
        n += 1
    return n


async def sweep(now: float | None = None) -> int:
    """定时清：多久没动静的上传（UPLOAD_TTL_S）/ 结束很久的记录与结果（DONE_KEEP_S）→ 整个目录删掉；本进程没在跑的读取接起来。"""
    t = time.time() if now is None else float(now)
    n = 0
    for sid, (at, _item) in list(_RESULTS.items()):
        if t - at > DONE_KEEP_S:
            _RESULTS.pop(sid, None)
    for d, m in _iter_sessions():
        sid = str(m.get("id"))
        st = m.get("state")
        if sid in _TASKS:
            continue
        age = t - _activity(d, m)
        if (st in ("done", "failed") and age > DONE_KEEP_S) or (st == "receiving" and age > UPLOAD_TTL_S):
            shutil.rmtree(d, ignore_errors=True)
            _RESULTS.pop(sid, None)
            _PROGRESS.pop(sid, None)
            _LOCKS.pop(sid, None)
            n += 1
        elif st == "processing":
            kick_orphan(d, m)
    with contextlib.suppress(OSError):           # 空目录顺手删
        for ed in root().iterdir():
            if not ed.is_dir() or ed.is_symlink():
                continue
            for ud in list(ed.iterdir()):
                if ud.is_dir() and not ud.is_symlink() and not any(ud.iterdir()):
                    ud.rmdir()
            if not any(ed.iterdir()):
                ed.rmdir()
    return n


async def loop() -> None:
    """main 生命周期常驻：每 10 分钟一趟清理（CHAT_UPLOAD_SWEEP_SEC=0 关）。"""
    every = _env_int("CHAT_UPLOAD_SWEEP_SEC", 600)
    if every <= 0:
        return
    await asyncio.sleep(60)
    while True:
        try:
            got = await sweep()
            if got:
                print(f"[chat_upload] 清理过期上传 {got} 个")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台循环绝不退出
            print(f"[chat_upload] 清理异常(继续): {type(exc).__name__}")
        await asyncio.sleep(max(60, every))
