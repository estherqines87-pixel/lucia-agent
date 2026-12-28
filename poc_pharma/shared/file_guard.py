"""外来文件先查毒再识别。

五个上传入口（知识库 / 简历 / 对话中枢 / 飞书 / 企业微信，另加海外渠道）在识别之前都经统一读取层
`universal_reader.scan_first` 调到这里：
  1. 查毒引擎（shared/virus_scan·可插拔·出厂没配 = 「未启用查毒」）；
  2. 结构风险（shared/file_risk·可执行程序伪装 / 压缩包里藏程序 → 拦；宏 / PDF 脚本 → 只标记）；
  3. 记一条查毒记录（表 file_scan_log·迁移 0058·文件名有钥匙就加密存，没钥匙存打码名）；
  4. 回一份给界面的结果：state / blocked / label（徽章文字）/ message（拦下时告诉发件人的话）/ findings。

状态与徽章（界面只按这张表显示，**引擎没真扫过就绝不显示「安全」**）：
  clean      → 「已查毒·安全」            （有 warn 级 finding 时改「已查毒·未发现病毒」并列出提示）
  infected   → 「发现病毒·已拦下」        blocked
  suspicious → 「有风险·已拦下」          blocked（结构风险 block 级）
  skipped    → 「未启用查毒」             （没配引擎；结构风险照样查了）
  error      → 「查毒没完成·未确认安全」   （引擎配了但连不上 / 超时；`VIRUS_SCAN_ON_ERROR=block` 时改为拦下）
  too_large  → 「文件太大·未查毒」
  disabled   → 「查毒已关闭」             （运维应急总闸 FF_VIRUS_SCAN=0）

总闸 `FF_VIRUS_SCAN`：运维级（env·出厂开·不进老板面板——这是只加保护的闸，与 FF_OUTPUT_REVIEWER 同口径）。
永不抛：查毒层任何意外都不让上传整批失败（落成 error，如实显示）。不碰任何价格、价格红线、审批逻辑。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
from pathlib import Path
from typing import Any

from poc_pharma.shared import file_risk, virus_scan

SOURCES: dict[str, str] = {
    "kb": "知识库", "resume": "简历", "chat": "对话中枢", "feishu": "飞书", "wecom": "企业微信", "channel": "海外渠道",
    # 七个新上传接口识别前也查毒——各记自己的来源（键 ≤ 16 字符＝source 列宽；不认识的仍记「对话中枢」）
    "doc": "单据识别", "meeting": "线下面谈", "img_search": "以图搜图", "photo_item": "拍照认商品",
    "site_check": "现场照片检查", "erp": "进销存导入", "ecom": "电商订单", "recon": "收款对账",
    # 四个老上传入口也先查毒（价格导入 / 头像 / 内容中心素材 / 组织导入）——同一口径各记自己的来源
    "price": "价格导入", "avatar": "头像", "content": "内容中心素材", "org": "组织导入",
    # 通话质检录音（整个功能仍由 FF_CALL_QA 控制·出厂关）
    "call_qa": "通话质检录音",
}
LABELS: dict[str, str] = {
    "clean": "已查毒·安全",
    "clean_warn": "已查毒·未发现病毒",
    "infected": "发现病毒·已拦下",
    "suspicious": "有风险·已拦下",
    "skipped": "未启用查毒",
    "error": "查毒没完成·未确认安全",
    "error_block": "查毒没完成·已拦下",
    "too_large": "文件太大·未查毒",
    "disabled": "查毒已关闭",
}
MSG: dict[str, str] = {
    "infected": "这个文件查出病毒，已经拦下，没有打开也没有保存。请让对方用杀毒软件处理后再发。",
    "suspicious": "这个文件有安全风险，已经拦下，没有打开也没有保存。",
    "error_block": "查毒服务暂时不可用，为了安全这个文件先不读取，请稍后再发。",
    "no_enterprise": "没有企业信息",
}
RETENTION_DAYS_DEFAULT = 180

DDL = (
    "CREATE TABLE IF NOT EXISTS file_scan_log ("
    " id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER,"
    " user_id BIGINT,"
    " source VARCHAR(16) NOT NULL DEFAULT '',"
    " name_enc TEXT NOT NULL DEFAULT '',"
    " ext VARCHAR(16) NOT NULL DEFAULT '',"
    " size_bytes BIGINT NOT NULL DEFAULT 0,"
    " sha256 VARCHAR(64) NOT NULL DEFAULT '',"
    " state VARCHAR(16) NOT NULL DEFAULT '',"
    " engine VARCHAR(32) NOT NULL DEFAULT '',"
    " engine_version VARCHAR(80) NOT NULL DEFAULT '',"
    " db_version VARCHAR(32) NOT NULL DEFAULT '',"
    " signature VARCHAR(160) NOT NULL DEFAULT '',"
    " findings JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " blocked BOOLEAN NOT NULL DEFAULT FALSE,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now()"
    ")",
    "CREATE INDEX IF NOT EXISTS file_scan_log_ent_idx ON file_scan_log (enterprise_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS file_scan_log_user_idx ON file_scan_log (user_id)",
)


def enabled() -> bool:
    return (os.getenv("FF_VIRUS_SCAN", "1") or "1").strip() != "0"


def retention_days() -> int:
    try:
        return max(7, int(os.getenv("FILE_SCAN_LOG_DAYS", str(RETENTION_DAYS_DEFAULT))))
    except ValueError:
        return RETENTION_DAYS_DEFAULT


def _on_error_block() -> bool:
    return (os.getenv("VIRUS_SCAN_ON_ERROR", "allow") or "allow").strip().lower() == "block"


def mask_name(name: str) -> str:
    """没钥匙时存的打码名：首字 + … + 扩展名（简历名里常有候选人姓名）。"""
    n = Path(name or "").name
    stem, ext = Path(n).stem, Path(n).suffix
    return (stem[:1] + "…" if stem else "…") + ext[:16]


def _seal_name(name: str) -> str:
    try:
        from poc_pharma.shared import field_crypto
        if field_crypto.encryption_on():
            return field_crypto.encrypt(Path(name or "").name[:200])
    except Exception:  # noqa: BLE001
        pass
    return "mask:" + mask_name(name)


def _open_name(blob: str) -> str:
    if not blob:
        return ""
    if blob.startswith("mask:"):
        return blob[5:]
    try:
        from poc_pharma.shared import field_crypto
        return field_crypto.decrypt(blob) or "（文件名已加密，暂时读不出）"
    except Exception:  # noqa: BLE001
        return "（文件名已加密，暂时读不出）"


def decide(verdict: virus_scan.Verdict, findings: list[dict[str, Any]], *, on: bool = True) -> dict[str, Any]:
    """引擎结论 + 结构风险 → 界面结果（纯函数·锁测试直接测它）。"""
    warn = [f for f in findings if f.get("level") != "block"]
    if not on:
        state, blocked, label = "disabled", False, LABELS["disabled"]
    elif verdict.state == virus_scan.INFECTED:
        state, blocked, label = "infected", True, LABELS["infected"]
    elif file_risk.blocking(findings):
        state, blocked, label = "suspicious", True, LABELS["suspicious"]
    elif verdict.state == virus_scan.CLEAN:
        state, blocked = "clean", False
        label = LABELS["clean_warn"] if warn else LABELS["clean"]
    elif verdict.state == virus_scan.TOO_LARGE:
        state, blocked, label = "too_large", False, LABELS["too_large"]
    elif verdict.state == virus_scan.ERROR:
        state = "error"
        blocked = _on_error_block()
        label = LABELS["error_block"] if blocked else LABELS["error"]
    else:
        state, blocked, label = "skipped", False, LABELS["skipped"]
    msg = ""
    if blocked:
        msg = MSG["infected"] if state == "infected" else (MSG["error_block"] if state == "error" else MSG["suspicious"])
    return {"state": state, "blocked": blocked, "label": label, "message": msg, "safe": state == "clean",
            "signature": verdict.signature if state == "infected" else "",
            "findings": [{"code": f.get("code", ""), "level": f.get("level", ""), "label": f.get("label", "")}
                         for f in findings]}


# ── 记录（内存替身 + Postgres）─────────────────────────────────────────────────────────────

class MemBackend:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def insert(self, row: dict[str, Any]) -> int:
        row = dict(row, id=len(self.rows) + 1)
        self.rows.append(row)
        return int(row["id"])

    async def list_ent(self, eid: int | None, uid: int | None, limit: int) -> list[dict[str, Any]]:
        out = [r for r in reversed(self.rows) if r.get("enterprise_id") == eid
               and (uid is None or r.get("user_id") == uid)]
        return out[:limit]

    async def stats(self, eid: int | None, days: int) -> dict[str, int]:
        rows = [r for r in self.rows if r.get("enterprise_id") == eid]
        return _tally(rows)

    async def purge(self, days: int) -> int:
        return 0

    async def forget_user(self, uid: int) -> int:
        n = 0
        for r in self.rows:
            if r.get("user_id") == uid:
                r["user_id"], r["name_enc"] = None, "mask:" + mask_name(_open_name(r.get("name_enc", "")))
                n += 1
        return n


def _tally(rows: list[dict[str, Any]]) -> dict[str, int]:
    out = {"total": 0, "clean": 0, "blocked": 0, "skipped": 0, "error": 0, "too_large": 0}
    for r in rows:
        out["total"] += 1
        st = str(r.get("state") or "")
        if r.get("blocked"):
            out["blocked"] += 1
        elif st in out:
            out[st] += 1
    return out


class _PgBackend:
    def __init__(self) -> None:
        self._ready = False

    async def _ensure(self, conn: Any) -> None:
        if self._ready:
            return
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, DDL, label="查毒记录")
        self._ready = True

    async def insert(self, row: dict[str, Any]) -> int:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            rid = await conn.fetchval(
                "INSERT INTO file_scan_log (enterprise_id, user_id, source, name_enc, ext, size_bytes, sha256, state,"
                " engine, engine_version, db_version, signature, findings, blocked)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13::jsonb,$14) RETURNING id",
                row["enterprise_id"], row["user_id"], row["source"], row["name_enc"], row["ext"], row["size_bytes"],
                row["sha256"], row["state"], row["engine"], row["engine_version"], row["db_version"],
                row["signature"], json.dumps(row["findings"], ensure_ascii=False), row["blocked"])
            return int(rid or 0)

    async def list_ent(self, eid: int | None, uid: int | None, limit: int) -> list[dict[str, Any]]:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            if uid is None:
                rows = await conn.fetch(
                    "SELECT * FROM file_scan_log WHERE enterprise_id IS NOT DISTINCT FROM $1"
                    " ORDER BY created_at DESC LIMIT $2", eid, limit)
            else:
                rows = await conn.fetch(
                    "SELECT * FROM file_scan_log WHERE enterprise_id IS NOT DISTINCT FROM $1 AND user_id=$2"
                    " ORDER BY created_at DESC LIMIT $3", eid, uid, limit)
            return [dict(r) for r in rows]

    async def stats(self, eid: int | None, days: int) -> dict[str, int]:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT state, blocked FROM file_scan_log WHERE enterprise_id IS NOT DISTINCT FROM $1"
                " AND created_at > now() - make_interval(days => $2)", eid, int(days))
            return _tally([dict(r) for r in rows])

    async def purge(self, days: int) -> int:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            res = await conn.execute(
                "DELETE FROM file_scan_log WHERE created_at < now() - make_interval(days => $1)", int(days))
            try:
                return int(str(res).split()[-1])
            except (ValueError, IndexError):
                return 0

    async def forget_user(self, uid: int) -> int:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT id, name_enc FROM file_scan_log WHERE user_id=$1", uid)
            for r in rows:
                await conn.execute("UPDATE file_scan_log SET user_id=NULL, name_enc=$2 WHERE id=$1",
                                   r["id"], "mask:" + mask_name(_open_name(r["name_enc"])))
            return len(rows)


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    """单元测试：换成内存记录。"""
    global _backend
    _backend = MemBackend()
    return _backend


def _row(name: str, size: int, sha: str, eid: Any, uid: Any, source: str, res: dict[str, Any],
         verdict: virus_scan.Verdict, info: dict[str, Any]) -> dict[str, Any]:
    def _int(v: Any) -> int | None:
        try:
            return int(v) if v is not None else None
        except (TypeError, ValueError):
            return None
    return {"enterprise_id": _int(eid), "user_id": _int(uid), "source": source if source in SOURCES else "chat",
            "name_enc": _seal_name(name), "ext": Path(name or "").suffix.lower()[:16], "size_bytes": int(size),
            "sha256": sha, "state": res["state"], "engine": verdict.engine[:32],
            "engine_version": str(info.get("engine_version") or "")[:80], "db_version": str(info.get("db_version") or "")[:32],
            "signature": res["signature"][:160], "findings": res["findings"], "blocked": bool(res["blocked"])}


async def _record(row: dict[str, Any]) -> int | None:
    try:
        rid = await _backend.insert(row)
    except Exception as exc:  # noqa: BLE001 记录失败不影响上传（只少一条记录·日志里留一行）
        print(f"[file_guard] 查毒记录没写进去：{type(exc).__name__}")
        return None
    if random.random() < 0.005:     # 顺手清过期（约每 200 条一次·不另起后台循环）
        try:
            await _backend.purge(retention_days())
        except Exception:  # noqa: BLE001
            pass
    return rid


_ALERT_AT: dict[Any, float] = {}
ALERT_GAP_SEC = 600.0


async def _alert(res: dict[str, Any], eid: Any, source: str) -> None:
    """拦下了 → 给老板一条安全动态（Argus·只老板）+ 审计留痕（不带文件名原文）。绝不抛。
    同一家企业 10 分钟最多推一条（有人连发一堆坏文件时不刷屏·每一份照样有查毒记录和审计）。"""
    if not res.get("blocked"):
        return
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("file_scan_blocked", enterprise_id=eid, source=source, state=res["state"],
                     codes=[f["code"] for f in res["findings"]][:5], signature=res.get("signature", "")[:80])
    except Exception:  # noqa: BLE001
        pass
    import time as _time
    now = _time.monotonic()
    if now - _ALERT_AT.get(eid, -1e9) < ALERT_GAP_SEC:
        return
    _ALERT_AT[eid] = now
    if len(_ALERT_AT) > 5000:
        _ALERT_AT.clear()
    try:
        from poc_pharma.shared import argus_notify
        text = (f"{SOURCES.get(source, '上传')}收到一个{('带病毒' if res['state'] == 'infected' else '有安全风险')}的文件，"
                "已拦下，没有打开也没有保存。详情见「隔离与演练 › 查毒记录」。")
        await argus_notify.deliver(eid, text, severity="mid")
    except Exception:  # noqa: BLE001
        pass


async def _instance_eid() -> int | None:
    try:
        from poc_pharma.shared import tenant
        return await tenant.own_eid() or await tenant.home_eid()
    except Exception:  # noqa: BLE001
        return None


def _digest_path(p: Path) -> tuple[int, str]:
    size = p.stat().st_size
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for blk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(blk)
    return size, h.hexdigest()


def _digest_bytes(raw: bytes) -> tuple[int, str]:
    return len(raw), hashlib.sha256(raw).hexdigest()


async def check(name: str, raw: bytes | None = None, *, path: str | None = None, source: str = "chat",
                enterprise_id: Any = None, user_id: Any = None) -> dict[str, Any]:
    """查一份外来文件（字节或已落盘的路径二选一）→ 界面结果（见模块说明）。永不抛。
    enterprise_id 不给（飞书 / 海外渠道）→ 本实例自己的企业（客户机）或中央自家企业（中央多租户）。"""
    if enterprise_id is None:
        enterprise_id = await _instance_eid()
    try:
        # 指纹与结构检查都在线程里做（几 GB 的视频在主服务事件循环里整份算 sha256 /整份读进内存做结构检查 = 卡死 main）；落盘件
        # 的结构检查只读文件头与压缩包目录（见 file_risk.inspect_path）
        if path is not None:
            size, sha = await asyncio.to_thread(_digest_path, Path(path))
        else:
            raw = raw or b""
            size, sha = await asyncio.to_thread(_digest_bytes, raw)
        on = enabled()
        if on:
            findings = await (asyncio.to_thread(file_risk.inspect_path, name, path) if path is not None
                              else asyncio.to_thread(file_risk.inspect, name, raw or b""))
            if file_risk.blocking(findings):
                verdict = virus_scan.Verdict(virus_scan.SKIPPED)   # 已经拦了：不再送引擎（省一次往返）
                eng = virus_scan.configured_engine()
                if eng is not None:
                    verdict = (await virus_scan.scan_path(path) if path is not None
                               else await virus_scan.scan_bytes(raw or b""))
            else:
                verdict = (await virus_scan.scan_path(path) if path is not None
                           else await virus_scan.scan_bytes(raw or b""))
        else:
            findings, verdict = [], virus_scan.Verdict(virus_scan.SKIPPED)
        res = decide(verdict, findings, on=on)
        info: dict[str, Any] = {}
        if verdict.state in (virus_scan.CLEAN, virus_scan.INFECTED):
            try:
                info = await virus_scan.engine_info()
            except Exception:  # noqa: BLE001
                info = {}
        res["db_time"] = info.get("db_time")
        res["source"] = source
        rid = await _record(_row(name, size, sha, enterprise_id, user_id, source, res, verdict, info))
        res["record_id"] = rid
        await _alert(res, enterprise_id, source)
        return res
    except Exception as exc:  # noqa: BLE001
        print(f"[file_guard] 查毒层意外：{type(exc).__name__}")
        res = decide(virus_scan.Verdict(virus_scan.ERROR), [], on=True)
        res.update(source=source, record_id=None, db_time=None)
        return res


def chat_note(res: dict[str, Any]) -> str:
    """飞书 / 企业微信回复里附的一句（引擎真扫过才说「已查毒」；没配引擎不附——不在每条消息里刷「未启用」，
    记录页与对话中枢徽章照实显示）。拦下的话由调用方直接回 message。"""
    st = res.get("state")
    if st == "clean":
        return "文件已查毒，未发现病毒"
    if st == "error" and not res.get("blocked"):
        return "查毒没完成，未确认安全"
    if st == "too_large":
        return "文件太大，没有查毒"
    return ""


def view(row: dict[str, Any]) -> dict[str, Any]:
    st = str(row.get("state") or "")
    fnd = row.get("findings") or []
    if isinstance(fnd, str):
        try:
            fnd = json.loads(fnd)
        except ValueError:
            fnd = []
    warn = any(f.get("level") != "block" for f in fnd if isinstance(f, dict))
    if st == "clean":
        label = LABELS["clean_warn"] if warn else LABELS["clean"]
    elif st == "error" and row.get("blocked"):
        label = LABELS["error_block"]
    else:
        label = LABELS.get(st, st)
    at = row.get("created_at")
    try:
        ts = int(at.timestamp()) if at is not None and hasattr(at, "timestamp") else (int(at) if at else None)
    except (TypeError, ValueError):
        ts = None
    return {"id": row.get("id"), "at": ts, "source": row.get("source", ""),
            "source_label": SOURCES.get(str(row.get("source") or ""), "上传"),
            "name": _open_name(str(row.get("name_enc") or "")), "ext": row.get("ext", ""),
            "size": int(row.get("size_bytes") or 0), "state": st, "label": label, "blocked": bool(row.get("blocked")),
            "safe": st == "clean", "signature": row.get("signature", "") if st == "infected" else "",
            "findings": [{"code": f.get("code", ""), "level": f.get("level", ""), "label": f.get("label", "")}
                         for f in fnd if isinstance(f, dict)],
            "user_id": row.get("user_id"), "db_version": row.get("db_version", "")}


async def records(enterprise_id: Any, *, user_id: Any = None, limit: int = 100) -> list[dict[str, Any]]:
    eid = int(enterprise_id) if enterprise_id is not None else None
    uid = int(user_id) if user_id is not None else None
    rows = await _backend.list_ent(eid, uid, max(1, min(500, int(limit))))
    return [view(r) for r in rows]


async def stats(enterprise_id: Any, days: int = 30) -> dict[str, int]:
    eid = int(enterprise_id) if enterprise_id is not None else None
    try:
        return await _backend.stats(eid, int(days))
    except Exception:  # noqa: BLE001
        return {}


async def forget_user(user_id: int) -> int:
    """删除账户连带：记录里的 user_id 置空、文件名改成打码名（记录本身留着——企业的安全台账）。"""
    try:
        return int(await _backend.forget_user(int(user_id)))
    except Exception:  # noqa: BLE001
        return 0


async def status() -> dict[str, Any]:
    """给界面的总状态：总闸 / 引擎（没配 = 未启用查毒）/ 病毒库日期 / 是否过期。"""
    info = await virus_scan.engine_info()
    on = enabled()
    if not on:
        state = "disabled"
    elif not info.get("configured"):
        state = "not_configured"
    elif not info.get("available"):
        state = "unavailable"
    elif info.get("stale"):
        state = "stale"
    else:
        state = "ok"
    return {"enabled": on, "state": state, "engine": info, "max_mb": virus_scan.max_bytes() // (1024 * 1024),
            "on_error": "block" if _on_error_block() else "allow", "retention_days": retention_days()}


__all__ = ["DDL", "LABELS", "MSG", "SOURCES", "chat_note", "check", "decide", "enabled", "forget_user", "mask_name",
           "records", "stats", "status", "use_memory", "view"]
