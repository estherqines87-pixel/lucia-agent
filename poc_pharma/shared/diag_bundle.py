"""一键诊断包：老板面板一个按钮生成**去敏**诊断包，可下载；老板勾选同意后才发给服务商。

包里只有运行状况——版本、各服务是否在线、错误签名统计（类型+代码位置+次数）、安全/自愈/接口健康的**计数**、
磁盘与内存、本机见过的版本记录。**绝不含**业务数据、对话原文、客户/员工信息、价格、密钥。

两道防线：
  ① 只从「本来就不含原文」的来源取数（签名表/计数表/系统指标），没有任何一处读业务表或对话；
  ② 出包前整体过一遍擦除器（邮箱/手机号/身份证/银行卡样式/令牌样式 + 本机环境变量里所有密钥值），命中即替换。
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import time
import zipfile
from typing import Any

MEMBERS = ("manifest.json", "health.json", "errors.json", "counters.json", "versions.json", "README.txt")
MAX_BUNDLE_BYTES = 512 * 1024

_SCRUB_RES = (
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),             # 邮箱
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),                                   # 手机号
    re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),                                  # 身份证
    re.compile(r"(?<!\d)\d{16,19}(?!\d)"),                                     # 银行卡样式长数字
    re.compile(r"(?i)(qkit_|sk-ant-|sk-|bearer\s+|xox[bap]-|ghp_|AKIA)[A-Za-z0-9._-]{6,}"),  # 令牌样式
)
_SECRET_ENV_HINT = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASS|PWD|DSN|WEBHOOK|CREDENTIAL|SALT)", re.I)
_README = (
    "Lucia 诊断包（去敏）\n"
    "只含运行状况：版本、各服务在线情况、错误签名统计（错误类型+代码位置+次数，不含错误内容）、\n"
    "安全/自愈/接口健康的计数、磁盘与内存、本机见过的版本。\n"
    "不含任何业务数据、对话、客户与员工信息、价格、密钥。\n"
)


def _secret_values() -> list[str]:
    vals: list[str] = []
    for k, v in os.environ.items():
        if v and len(v) >= 6 and _SECRET_ENV_HINT.search(k):
            vals.append(v)
    return sorted(set(vals), key=len, reverse=True)


def scrub(text: str, extra_secrets: list[str] | None = None) -> str:
    """擦除器：密钥值整串替换 + 敏感样式正则替换。只会变短/变安全，不会引入原文。"""
    out = text
    for v in (extra_secrets if extra_secrets is not None else _secret_values()):
        if v and v in out:
            out = out.replace(v, "[已移除]")
    for rx in _SCRUB_RES:
        out = rx.sub("[已移除]", out)
    return out


def _hours(n: int) -> list[str]:
    now = time.time()
    return sorted({time.strftime("%Y%m%d%H", time.gmtime(now - 3600 * i)) for i in range(n)})


async def _errors(r: Any) -> list[dict[str, Any]]:
    from poc_pharma.shared import error_signatures as es
    counts: dict[str, int] = {}
    for h in _hours(24):
        for k, v in (await r.hgetall(f"errsig:cnt:{h}") or {}).items():
            counts[k] = counts.get(k, 0) + int(v or 0)
    out: list[dict[str, Any]] = []
    for sid, n in sorted(counts.items(), key=lambda kv: -kv[1])[:100]:
        raw = await r.hget("errsig:meta", sid)
        if not raw:
            continue
        try:
            s = es.sanitize_sig({**json.loads(raw), "n": n})
        except Exception:  # noqa: BLE001
            s = None
        if s:
            out.append({"type": s["t"], "where": s["w"], "class": s["c"], "frames": s["f"],
                        "version": s["v"], "count_24h": s["n"]})
    return out


async def _counters(r: Any) -> dict[str, dict[str, int]]:
    from poc_pharma.shared import error_signatures as es
    allowed = {"abuse": es.SEC_KINDS, "selfheal": es.HEAL_KINDS, "im": None}
    out: dict[str, dict[str, int]] = {}
    for prefix, kinds in allowed.items():
        agg: dict[str, int] = {}
        for h in _hours(24):
            for k, v in (await r.hgetall(f"{prefix}:cnt:{h}") or {}).items():
                if (es.valid_im_field(k) if kinds is None else k in kinds):
                    agg[k] = agg.get(k, 0) + int(v or 0)
        out[prefix] = agg
    return out


def _sysinfo() -> dict[str, Any]:
    info: dict[str, Any] = {}
    try:
        du = shutil.disk_usage("/")
        info["disk_root"] = {"total_gb": round(du.total / 2**30, 1), "free_gb": round(du.free / 2**30, 1),
                             "used_pct": round(100 * (du.total - du.free) / max(1, du.total), 1)}
    except Exception:  # noqa: BLE001
        pass
    try:
        mem: dict[str, int] = {}
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                k, _, v = line.partition(":")
                if k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
                    mem[k] = int(v.strip().split()[0]) // 1024
        info["memory_mb"] = mem
    except Exception:  # noqa: BLE001
        pass
    try:
        info["load_avg"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:  # noqa: BLE001
        pass
    return info


async def note_version(r: Any) -> None:
    """记一笔「本机后端见过的版本」（首次见到的时间）——诊断包里的升级记录就来自这里。"""
    v = (os.getenv("CLIENT_VERSION") or "dev").strip()[:32] or "dev"
    try:
        if await r.hget("diag:versions", v) is None:
            await r.hset("diag:versions", v, str(int(time.time())))
    except Exception:  # noqa: BLE001
        pass


async def _health(r: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        out["redis_ok"] = bool(await r.ping())
    except Exception:  # noqa: BLE001
        out["redis_ok"] = False
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            out["db_ok"] = (await conn.fetchval("SELECT 1")) == 1
    except Exception:  # noqa: BLE001
        out["db_ok"] = False
    services: dict[str, bool] = {}
    try:
        import asyncio

        import httpx
        urls = {k: os.getenv(f"{k.upper()}_URL", f"http://{k}:8000/ask").replace("/ask", "/health")
                for k in ("orchestrator", "sales", "client", "cockpit", "secretary", "concierge", "constant")}

        async def _p(u: str) -> bool:
            try:
                async with httpx.AsyncClient(timeout=1.5) as c:
                    return (await c.get(u)).status_code == 200
            except Exception:  # noqa: BLE001
                return False
        res = await asyncio.gather(*[_p(u) for u in urls.values()])
        services = dict(zip(urls.keys(), res, strict=True))
    except Exception:  # noqa: BLE001
        pass
    out["services"] = services
    return out


async def build(r: Any, *, health: dict[str, Any] | None = None) -> bytes:
    """生成诊断包 zip（bytes）。health 可注入（测试/调用方已探过）。"""
    await note_version(r)
    vers = {}
    try:
        vers = {k: int(v) for k, v in (await r.hgetall("diag:versions") or {}).items()}
    except Exception:  # noqa: BLE001
        vers = {}
    parts: dict[str, Any] = {
        "manifest.json": {"generated_at": int(time.time()), "version": os.getenv("CLIENT_VERSION") or "dev",
                          "kind": "lucia-diag", "schema": 1},
        "health.json": {**(health if health is not None else await _health(r)), "system": _sysinfo()},
        "errors.json": await _errors(r),
        "counters.json": await _counters(r),
        "versions.json": {"seen": sorted(({"version": k, "first_seen": v} for k, v in vers.items()),
                                         key=lambda x: x["first_seen"])[-30:],
                          "note": "本机后端首次见到各版本的时间（=升级记录）"},
    }
    secrets = _secret_values()

    def _zip() -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, obj in parts.items():
                zf.writestr(name, scrub(json.dumps(obj, ensure_ascii=False, indent=1), secrets))
            zf.writestr("README.txt", _README)
        return buf.getvalue()
    data = _zip()
    while len(data) > MAX_BUNDLE_BYTES and parts["errors.json"]:   # 超限只砍签名条数（包永远是完整合法 zip）
        parts["errors.json"] = parts["errors.json"][: len(parts["errors.json"]) // 2]
        data = _zip()
    return data


def validate(data: bytes) -> bool:
    """中央收包前的结构校验：只认固定成员名、总大小有上限、每个成员都是合法 UTF-8 文本。"""
    if not data or len(data) > MAX_BUNDLE_BYTES:
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if not infos or len(infos) > len(MEMBERS):
                return False
            total = 0
            for i in infos:
                if i.filename not in MEMBERS or i.file_size > 256 * 1024:
                    return False
                total += i.file_size
                if total > 1024 * 1024:
                    return False
                zf.read(i.filename).decode("utf-8")
        return True
    except Exception:  # noqa: BLE001
        return False


async def upload(data: bytes) -> dict[str, Any]:
    """老板同意后发给服务商：客户实例经实例令牌发中央；本机即中央时直接入中央存储。"""
    if not validate(data):
        return {"ok": False, "error": "诊断包格式不对，请重新生成"}
    from poc_pharma.shared import edition
    if edition.is_community():
        return {"ok": False, "error": edition.MSG_NOT_IN_COMMUNITY}
    base = (os.getenv("SOUL_REMOTE_URL") or "").rstrip("/")
    if not base:
        return {"ok": False, "error": "本机没有服务商收件通道"}
    try:
        import httpx

        from poc_pharma.shared.central_headers import instance_headers
        async with httpx.AsyncClient(timeout=20) as c:
            # 统一出口（CF 通行证+实例令牌·test_cf_edge_chain 逐调用点锁）；中央不看 content-type
            resp = await c.post(f"{base}/client/diag", content=data, headers=instance_headers())
        if resp.status_code == 200:
            return {"ok": True}
        if resp.status_code == 429:
            return {"ok": False, "error": "刚发过一份，请 10 分钟后再发"}
        return {"ok": False, "error": "服务商暂时收不到，请稍后再试或下载后发给服务商"}
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "网络连不上服务商，请稍后再试或下载后发给服务商"}
