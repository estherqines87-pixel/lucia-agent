"""开放接口的异步任务与回调（迁移 0066 同一个文件）。

长任务（音视频转写 / 超过 5MB 的单据识别 / 选了异步的问 AI 同事与长文翻译）先回任务号（HTTP 202），在 main 里后台做：
- `GET /v1/jobs/{任务号}` 查状态与结果（只认建它的那把钥匙）；结果 field_crypto 加密存（没配加密钥匙 = 退化明文·与对话记录同口径），
  保存 `OPEN_API_JOB_KEEP_DAYS`（默认 7）天后清掉结果；
- 可选回调地址：**只许 https**、解析后与连上后两次核对都是公网地址（与简历在线链接 screen-url 同一套 SSRF 校验·
  shared/resume_formats._guarded_request·不跟随跳转）、HMAC 签名头 `X-Lucia-Signature: t=<秒>,v1=<hex>`
  （HMAC-SHA256(回调签名密钥, "<t>.<请求体>")·密钥在创建钥匙时只显示一次）、失败重试三次退避；
  回调体只有事件名 / 任务号 / 状态 / 时间——**不带结果正文**（拿结果要带钥匙来查·回调地址填错也泄不了内容）；
- 开放接口建的审批单被批 / 驳时，提交时给了回调地址就发一次 `approval.decided`（approval_gate.notify_requester 调过来）；
- 主服务重启：本进程启动前还没做完的任务一律标「被重启打断，请重新提交」（不偷偷重跑——可能已经办了一半）；暂存文件一并清掉。
开始跑之前再核一次钥匙（作废 / 过期 / 开关关了 → 不做）。并发 `OPEN_API_JOB_CONCURRENCY`（默认 2）；转写另外排在知识库转写同一条串行队列里。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import random
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

KINDS = ("ask", "translate", "doc.extract", "transcribe")
DDL = (
    "CREATE TABLE IF NOT EXISTS open_api_jobs ("
    " id BIGSERIAL PRIMARY KEY,"
    " job_id VARCHAR(40) NOT NULL UNIQUE,"
    " enterprise_id INTEGER NOT NULL,"
    " key_id VARCHAR(24) NOT NULL DEFAULT '',"
    " kind VARCHAR(24) NOT NULL DEFAULT '',"
    " status VARCHAR(12) NOT NULL DEFAULT 'queued',"
    " result TEXT NOT NULL DEFAULT '',"
    " error VARCHAR(300) NOT NULL DEFAULT '',"
    " callback_url TEXT NOT NULL DEFAULT '',"
    " callback_state VARCHAR(12) NOT NULL DEFAULT '',"
    " callback_attempts INTEGER NOT NULL DEFAULT 0,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " started_at TIMESTAMPTZ,"
    " finished_at TIMESTAMPTZ"
    ")",
    "CREATE INDEX IF NOT EXISTS open_api_jobs_ent_idx ON open_api_jobs (enterprise_id, key_id, created_at DESC)",
)
MSG = {
    "not_found": "没有这个任务（只能查这把钥匙自己建的任务）",
    "restarted": "服务重启打断了这个任务，请重新提交",
    "key_gone": "钥匙已作废或开放接口已关闭，这个任务没有做",
    "crashed": "任务没做成，请稍后重新提交",
    "https": "回调地址只支持 https 开头的公网地址",
    "internal": "回调地址指向内部网络，出于安全不能使用",
    "no_secret": "这把钥匙没有回调签名密钥（这台服务器没配加密钥匙时不生成），暂时不能用回调",
    "bad_url": "回调地址格式不对",
    "queue_full": "这把钥匙排队中的任务太多了，请等前面的做完再提交",
    "busy": "服务器上排队的任务太多了，请稍后再提交",
    "no_space": "服务器暂存空间不足，这个文件暂时收不了——请稍后再试，或联系管理员清理服务器存储",
}
_PROCESS_START = datetime.now(UTC)


class JobError(Exception):
    def __init__(self, code: str, status: int = 400, message: str = "") -> None:
        self.code, self.status = code, status
        self.message = message or MSG.get(code, code)
        super().__init__(self.message)


def _now() -> datetime:
    return datetime.now(UTC)


def _keep_days() -> int:
    try:
        return max(1, int(os.getenv("OPEN_API_JOB_KEEP_DAYS", "7")))
    except ValueError:
        return 7


# ── 存储 ────────────────────────────────────────────────────────────────────────
class MemBackend:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def insert(self, row: dict[str, Any]) -> None:
        self.rows[row["job_id"]] = {**row, "result": "", "error": "", "callback_state": "", "callback_attempts": 0,
                                    "created_at": row.get("created_at") or _now(), "started_at": None,
                                    "finished_at": None}

    async def get(self, job_id: str) -> dict[str, Any] | None:
        r = self.rows.get(job_id)
        return dict(r) if r else None

    async def update(self, job_id: str, fields: dict[str, Any]) -> None:
        if job_id in self.rows:
            self.rows[job_id].update(fields)

    async def interrupt_before(self, ts: datetime, error: str) -> list[str]:
        out = []
        for r in self.rows.values():
            if r["status"] in ("queued", "running") and r["created_at"] < ts:
                r.update(status="failed", error=error, finished_at=_now())
                out.append(r["job_id"])
        return out

    async def purge(self, before: datetime) -> None:
        for r in self.rows.values():
            if r.get("finished_at") and r["finished_at"] < before:
                r["result"] = ""


class _PgBackend:
    def __init__(self) -> None:
        self._ready = False

    async def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if not self._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, DDL, label="开放接口任务")
            self._ready = True

    async def insert(self, row: dict[str, Any]) -> None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "INSERT INTO open_api_jobs (job_id, enterprise_id, key_id, kind, status, callback_url)"
                " VALUES ($1,$2,$3,$4,$5,$6)", row["job_id"], row["enterprise_id"], row["key_id"], row["kind"],
                row["status"], row["callback_url"])

    async def get(self, job_id: str) -> dict[str, Any] | None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM open_api_jobs WHERE job_id=$1", job_id)
        return dict(r) if r else None

    async def update(self, job_id: str, fields: dict[str, Any]) -> None:
        allowed = ("status", "result", "error", "callback_state", "callback_attempts", "started_at", "finished_at")
        cols = [k for k in fields if k in allowed]
        if not cols:
            return
        sets = ", ".join(f"{c}=${i + 2}" for i, c in enumerate(cols))
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(f"UPDATE open_api_jobs SET {sets} WHERE job_id=$1", job_id, *[fields[c] for c in cols])

    async def interrupt_before(self, ts: datetime, error: str) -> list[str]:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "UPDATE open_api_jobs SET status='failed', error=$2, finished_at=now()"
                " WHERE status IN ('queued','running') AND created_at < $1 RETURNING job_id", ts, error)
        return [str(r["job_id"]) for r in rows]

    async def purge(self, before: datetime) -> None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("UPDATE open_api_jobs SET result='' WHERE finished_at < $1 AND result <> ''", before)
            await conn.execute("DELETE FROM open_api_jobs WHERE created_at < $1", before - timedelta(days=83))


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    global _backend, _recovered
    be = MemBackend()
    _backend = be
    _recovered = False
    return be


# ── 重启恢复（本进程第一次用时做一次）────────────────────────────────────────────────
_recovered = False


async def recover_once() -> None:
    global _recovered
    if _recovered:
        return
    _recovered = True
    try:
        ids = await _backend.interrupt_before(_PROCESS_START, MSG["restarted"])
        for jid in ids:
            _drop_spool(jid)
    except Exception as exc:  # noqa: BLE001
        print(f"[open-api] 任务重启恢复没做成: {type(exc).__name__}")
        _recovered = False


# ── 收不收（审计 attack）：排队上限 + 暂存盘余量 ─────────────────────────────────
# 任务只在本进程里跑（重启即按「被打断」收尾），所以「排队中 + 运行中」在进程里数就是准的。
# 转写与知识库转写共用一条串行队列、文件要等轮到才删——不设上限的话，一把钥匙就能把暂存卷（知识库音视频、分片上传共用）写满。
_PENDING: dict[str, int] = {}          # 钥匙编号 → 排队中 + 运行中的任务数
_HELD: dict[str, int] = {"bytes": 0}   # 这些任务暂存文件的总字节数


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name, "") or default)))
    except ValueError:
        return default


def max_pending_per_key() -> int:
    return _int_env("OPEN_API_JOBS_PER_KEY", 5, 1, 100)


def max_pending_total() -> int:
    return _int_env("OPEN_API_JOBS_MAX", 20, 1, 1000)


def pending(key_id: str = "") -> int:
    return int(_PENDING.get(str(key_id), 0)) if key_id else sum(_PENDING.values())


def check_room(key_id: str, nbytes: int = 0, *, queue: bool = True) -> None:
    """现在收不收得下（只看不占）。收不下 → JobError：queue_full / busy（429）· no_space（503）。
    余量口径与知识库音视频一致（`kb_media.free_bytes`·取不到按 0 = 拒收）：真磁盘要留出 `OPEN_API_SPOOL_RESERVE_MB`（默认 1024）
    给知识库与分片上传；暂存目录是内存盘时写进去的全算 main 的内存，在途文件合计不超过 `OPEN_API_SPOOL_RAM_MAX_MB`（默认 256）。"""
    if queue:
        if pending(key_id) >= max_pending_per_key():
            raise JobError("queue_full", 429)
        if pending() >= max_pending_total():
            raise JobError("busy", 429)
    n = max(0, int(nbytes or 0))
    if n <= 0:
        return
    from poc_pharma.shared import kb_media
    free = kb_media.free_bytes()
    if kb_media.spill_is_ram_disk():
        cap = _int_env("OPEN_API_SPOOL_RAM_MAX_MB", 256, 0, 65536) * 1024 * 1024
        if _HELD["bytes"] + n > cap or free < n:
            raise JobError("no_space", 503)
        return
    if free < n + _int_env("OPEN_API_SPOOL_RESERVE_MB", 1024, 0, 1 << 20) * 1024 * 1024:
        raise JobError("no_space", 503)


def admit(key_id: str, nbytes: int = 0) -> None:
    """收下一个任务：先看收不收得下，收得下就**当场占上**名额与字节数（同步·中间没有 await，并发提交挤不过上限）。
    占了就必须还：交给 spawn(held=…) 由任务收尾时还，或没走到 spawn 时调 release。"""
    check_room(key_id, nbytes)
    _PENDING[str(key_id)] = pending(key_id) + 1
    _HELD["bytes"] += max(0, int(nbytes or 0))


def release(key_id: str, nbytes: int = 0) -> None:
    k = str(key_id)
    left = pending(k) - 1
    if left > 0:
        _PENDING[k] = left
    else:
        _PENDING.pop(k, None)
    _HELD["bytes"] = max(0, _HELD["bytes"] - max(0, int(nbytes or 0)))


# ── 暂存文件（大文件先落真磁盘·按任务号命名·做完 / 被打断都删）─────────────────────────────
def _spool_dir() -> str:
    try:
        from poc_pharma.shared import kb_media
        d = kb_media._spill_dir()
    except Exception:  # noqa: BLE001
        import tempfile
        d = tempfile.gettempdir()
    return d


def spool_path(job_id: str) -> str:
    return os.path.join(_spool_dir(), f"oapi_{job_id}")


def spool(job_id: str, raw: bytes) -> str:
    p = spool_path(job_id)
    with open(p, "wb") as fh:
        fh.write(raw)
    return p


def _drop_spool(job_id: str) -> None:
    try:
        os.remove(spool_path(job_id))
    except OSError:
        pass


# ── 回调地址校验（与简历在线链接同一套 SSRF 口径·只许 https）─────────────────────────────────
async def validate_callback(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    from urllib.parse import urlsplit

    from poc_pharma.shared import resume_formats as rf
    if urlsplit(u).scheme != "https":
        raise JobError("https", 422)
    try:
        host, port = rf._check_url_shape(u)
        await rf._resolve_public(host, port)
    except rf.UrlFetchError as e:
        raise JobError("internal" if "内部网络" in str(e) else "bad_url", 422) from None
    return u


def sign(secret: str, body: bytes, ts: int | None = None) -> str:
    t = int(time.time()) if ts is None else int(ts)
    mac = hmac.new(secret.encode("utf-8"), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def _backoff() -> list[float]:
    raw = os.getenv("OPEN_API_CALLBACK_BACKOFF", "5,30,120")
    try:
        return [max(0.0, float(x)) for x in raw.split(",") if x.strip()][:3] or [5.0, 30.0, 120.0]
    except ValueError:
        return [5.0, 30.0, 120.0]


_TRANSPORT: Any = None     # 单测注入 httpx.MockTransport（注入时不核对连上后的对端地址）


async def _post_once(url: str, body: bytes, headers: dict[str, str]) -> bool:
    import httpx

    from poc_pharma.shared import resume_formats as rf
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False, transport=_TRANSPORT,
                                 timeout=httpx.Timeout(10.0)) as cli:
        status, _h, _data = await rf._guarded_request(cli, "POST", url, headers=headers, body=body,
                                                      check_peer=_TRANSPORT is None, max_bytes=64 * 1024)
    return 200 <= int(status) < 300


async def deliver(url: str, secret: str, event: str, payload: dict[str, Any]) -> tuple[bool, int]:
    """发一次回调（失败重试三次退避）。返回 (是否送达, 尝试次数)。绝不抛。"""
    body = json.dumps({"event": event, **payload}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    delivery = uuid.uuid4().hex
    attempts = 0
    waits = [0.0, *_backoff()]
    for w in waits:
        if w:
            await asyncio.sleep(w)
        attempts += 1
        try:
            # 每次重发都重新校验地址（DNS 可能变了）并重新签名（带当次时间·防重放由接收方按 t 判）
            await validate_callback(url)
            headers = {"Content-Type": "application/json", "User-Agent": "Lucia-OpenAPI/1",
                       "X-Lucia-Event": event, "X-Lucia-Delivery": delivery,
                       "X-Lucia-Signature": sign(secret, body)}
            if await _post_once(url, body, headers):
                return True, attempts
        except JobError:
            return False, attempts            # 地址变成内网 / 不合规：不再重试
        except Exception as exc:  # noqa: BLE001
            print(f"[open-api] 回调没送达（第 {attempts} 次）: {type(exc).__name__}")
    return False, attempts


# ── 建任务 / 跑任务 / 查任务 ───────────────────────────────────────────────────────
_TASKS: set[asyncio.Task[Any]] = set()
_SEM: asyncio.Semaphore | None = None


def _sem() -> asyncio.Semaphore:
    global _SEM
    if _SEM is None:
        try:
            n = max(1, int(os.getenv("OPEN_API_JOB_CONCURRENCY", "2")))
        except ValueError:
            n = 2
        _SEM = asyncio.Semaphore(n)
    return _SEM


async def create(eid: int, key_id: str, kind: str, callback_url: str = "") -> str:
    await recover_once()
    jid = "job_" + secrets.token_hex(12)
    await _backend.insert({"job_id": jid, "enterprise_id": int(eid), "key_id": str(key_id), "kind": kind,
                           "status": "queued", "callback_url": str(callback_url or "")})
    if random.random() < 0.05:
        try:
            await _backend.purge(_now() - timedelta(days=_keep_days()))
        except Exception:  # noqa: BLE001
            pass
    return jid


async def _key_still_ok(eid: int, key_id: str) -> bool:
    from poc_pharma.shared import open_api_keys as ok
    try:
        r = await ok.backend().get_key(key_id)
    except Exception:  # noqa: BLE001
        return False
    if not r or r["enterprise_id"] != eid or r.get("status") != "active":
        return False
    exp = r.get("expires_at")
    if exp and hasattr(exp, "timestamp") and exp <= _now():
        return False
    return ok.flag_on(eid)


def _enc(obj: Any) -> str:
    from poc_pharma.shared import field_crypto
    return field_crypto.encrypt(json.dumps(obj, ensure_ascii=False, default=str))


def _dec(blob: str) -> Any:
    if not blob:
        return None
    from poc_pharma.shared import field_crypto
    try:
        return json.loads(field_crypto.decrypt(blob))
    except ValueError:
        return None


def spawn(eid: int, key_id: str, job_id: str, work: Callable[[], Awaitable[dict[str, Any]]], *,
          serial: Callable[[], Any] | None = None, held: int | None = None) -> asyncio.Task[Any]:
    """后台跑一个任务。work() 返回给外部系统的结果（已过价格红线）；抛 ApiError / JobError → 失败（人话进 error）。
    held = 提交时 admit 占下的字节数（None = 没占过）：任务收尾（做完 / 失败 / 被取消）时把名额与字节数还回去。"""
    async def _go() -> None:
        try:
            # 转写排在知识库转写同一条串行队列里（serial）——不再另占通用并发名额（免得排队的转写把问答堵住）
            async with (serial() if serial is not None else _sem()):
                if not await _key_still_ok(eid, key_id):
                    await _finish(job_id, "failed", error=MSG["key_gone"])
                    return
                await _backend.update(job_id, {"status": "running", "started_at": _now()})
                result = await work()
            await _finish(job_id, "done", result=result)
        except asyncio.CancelledError:
            await _finish(job_id, "failed", error=MSG["restarted"])
            raise
        except Exception as exc:  # noqa: BLE001
            msg = str(getattr(exc, "message", "") or "") or MSG["crashed"]
            if not getattr(exc, "message", None):
                print(f"[open-api] 任务 {job_id} 出错: {type(exc).__name__}")
            await _finish(job_id, "failed", error=msg[:300])
        finally:
            _drop_spool(job_id)
            if held is not None:
                release(key_id, held)
    t = asyncio.get_running_loop().create_task(_go())
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    return t


async def _finish(job_id: str, status: str, *, result: Any = None, error: str = "") -> None:
    fields: dict[str, Any] = {"status": status, "finished_at": _now(), "error": error[:300]}
    if result is not None:
        fields["result"] = _enc(result)
    try:
        await _backend.update(job_id, fields)
    except Exception as exc:  # noqa: BLE001
        print(f"[open-api] 任务结果没写进去: {type(exc).__name__}")
        return
    await _callback_job(job_id)


async def _callback_job(job_id: str) -> None:
    try:
        row = await _backend.get(job_id)
    except Exception:  # noqa: BLE001
        return
    if not row:
        return
    body = {"job_id": job_id, "kind": row.get("kind"), "status": row.get("status"),
            "finished_at": _iso(row.get("finished_at"))}
    try:   # 订阅了 job.finished 的（自动化平台触发器·C5-7）——只发这把钥匙自己的订阅
        from poc_pharma.shared import open_api_hooks
        await open_api_hooks.emit(int(row["enterprise_id"]), "job.finished", body, key_id=str(row["key_id"]))
    except Exception:  # noqa: BLE001
        pass
    if not row.get("callback_url"):
        return
    secret = await _secret_of(int(row["enterprise_id"]), str(row["key_id"]))
    if not secret:
        await _backend.update(job_id, {"callback_state": "no_secret"})
        return
    ok_, n = await deliver(str(row["callback_url"]), secret, "job.finished", body)
    await _backend.update(job_id, {"callback_state": "sent" if ok_ else "failed", "callback_attempts": n})


async def _secret_of(eid: int, key_id: str) -> str:
    from poc_pharma.shared import open_api_keys as ok
    try:
        r = await ok.backend().get_key(key_id)
    except Exception:  # noqa: BLE001
        return ""
    if not r or r["enterprise_id"] != eid:
        return ""
    return ok.hook_secret_of(r)


def _iso(v: Any) -> str | None:
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v else None)


async def get_view(eid: int, key_id: str, job_id: str) -> dict[str, Any]:
    await recover_once()
    row = await _backend.get(str(job_id or ""))
    if not row or row["enterprise_id"] != eid or row.get("key_id") != key_id:
        raise JobError("not_found", 404)
    out: dict[str, Any] = {"job_id": row["job_id"], "kind": row.get("kind"), "status": row.get("status"),
                           "created_at": _iso(row.get("created_at")), "finished_at": _iso(row.get("finished_at"))}
    if row.get("status") == "done":
        res = _dec(str(row.get("result") or ""))
        out["result"] = res
        if res is None:
            out["note"] = f"结果只保存 {_keep_days()} 天，已清掉"
    elif row.get("status") == "failed":
        out["error"] = {"code": "job_failed", "message": row.get("error") or MSG["crashed"]}
    if row.get("callback_url"):
        out["callback"] = {"state": row.get("callback_state") or "pending", "attempts": row.get("callback_attempts", 0)}
    return out


# ── 开放接口建的审批单：批 / 驳后发回调 ───────────────────────────────────────────────
async def approval_decided(row: dict[str, Any], *, approved: bool) -> None:
    """approval_gate.notify_requester 调来（agent=open_api 的单）。提交时给了回调地址才发；后台发、不阻塞批复。绝不抛。"""
    payload = row.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    if not isinstance(payload, dict) or not payload.get("key_id"):
        return
    eid = row.get("enterprise_id")
    if eid is None:
        return
    body = {"ticket_id": int(row.get("ticket_id") or 0), "status": "approved" if approved else "rejected",
            "external_ref": str(payload.get("external_ref") or "")[:64]}

    async def _go() -> None:
        try:   # 订阅了 approval.decided 的（自动化平台触发器·C5-7）——只发建单那把钥匙的订阅
            from poc_pharma.shared import open_api_hooks
            await open_api_hooks.emit(int(eid), "approval.decided", body, key_id=str(payload["key_id"]))
        except Exception:  # noqa: BLE001
            pass
        if not payload.get("callback_url"):
            return
        secret = await _secret_of(int(eid), str(payload["key_id"]))
        if not secret:
            return
        await deliver(str(payload["callback_url"]), secret, "approval.decided", body)
    t = asyncio.get_running_loop().create_task(_go())
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)


__all__ = ["DDL", "KINDS", "JobError", "MSG", "admit", "approval_decided", "check_room", "create", "deliver", "get_view",
           "pending", "recover_once", "release", "sign", "spawn", "spool", "spool_path", "use_memory", "validate_callback"]
