"""界面出错时把「出错的位置与类型」发给服务方（M12＝B）。

原来：私有化客户机上前端异常只记本机（`/api/dashboard/client-error` → 本机告警流），只有不含原文的崩溃签名经
`/client/errors` 进中央巡检的计数——服务方收不到「哪家、哪个页面出错了」的提醒。合规文档却写着「自动发给服务方」。

现在：前端把一条界面出错按 **五个固定字段** 报给本机后端（`POST /api/dashboard/ui-error`·要登录），本机后端清洗后：
  · 客户实例（配了中央地址）→ 经中央现有的 `/client/event`（实例令牌 + 边缘通行证头·统一出口 `commerce_client.call`）；
  · 托管 / 开发机 → 本进程直接记进服务方后台（`deliver_central`·与中央收到客户机上报是同一个函数）。

上报体只许这几个字段（`WIRE_FIELDS`·测试锁死）：
  kind（恒为 "ui_error"·中央按它分流）/ ts（本机收到的时刻·整数秒）/ page（页面名）/ comp（组件名）/ etype（错误类型）/ ver（版本号）。
**每个字段都只能取固定名单里的词**——页面名 ∈ 侧栏页面登记表（`view_as.PAGES`）+ 几个固定位置，组件名 ∈ `COMPONENTS`，
错误类型 ∈ `ETYPES` 或 HTTP 状态码，版本号只认版本格式——结构上没有任何地方能放用户输入、聊天内容、客户数据、账号、
错误原文（error.message）或网址。不在名单里的页面 / 类型归「其它」；组件不在名单里整条不发。中央收到后**再清洗一遍**
（不信客户机），告警详情由中央按清洗后的字段拼，客户机给的别的字段一律不看。

节流去重：同一个错误（页面 × 组件 × 类型 × 版本）同一家企业 `DEDUP_SEC`（默认 24 小时）只报一次；每家企业每天最多
`DAY_CAP`（默认 20）条；缓存库不可用时退回进程内去重（照样有上限）。发不出去 → 放开这条的去重键（下次再出错再试），不排队。
中央那边同一条再按「企业 × 错误」节流 + 每家企业每天上限（防坏掉的客户机刷屏）。

开关：企业级 `FF_UI_ERROR_REPORT`（出厂开·老板在「员工与权限 → 权限开关」可关；关了一条都不出本机）。
不调任何 AI、不花积分。绝不抛到调用方（端点恒回 ok，界面不受影响）。
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from typing import Any

FLAG = "FF_UI_ERROR_REPORT"
KIND = "ui_error"
WIRE_FIELDS = ("kind", "ts", "page", "comp", "etype", "ver")   # 客户机 → 中央上报体只许这几个字段
TITLE = "客户界面出错"                                            # 服务方后台告警标题（定级固定普通）

# 组件名（前端埋点的固定标签·与 frontend/src/uiError.ts 的 UI_COMPS 逐个相同·锁）
COMPONENTS: tuple[str, ...] = (
    "RootErrorBoundary",      # 全站错误边界：页面渲染异常
    "WindowError",            # 全局未捕获的脚本错误
    "UnhandledRejection",     # 全局未处理的异步失败
    "LiquidChat",             # 2.0 对话中枢：对话请求失败
    "ChatHub",                # 旧版对话中枢：对话请求失败
)
# 错误类型（浏览器内置错误类名 + 几个固定归类）；另认 HTTP 状态码（HTTP_500 这种）；其余一律归 OTHER
ETYPES: frozenset[str] = frozenset({
    "Error", "TypeError", "RangeError", "ReferenceError", "SyntaxError", "URIError", "EvalError", "AggregateError",
    "InternalError", "DOMException", "AbortError", "TimeoutError", "NetworkError", "NotAllowedError", "NotFoundError",
    "QuotaExceededError", "SecurityError", "InvalidStateError", "DataCloneError", "ChunkLoadError",
    "UnhandledRejection", "NonErrorThrown", "StreamBroken", "NoResponse",
})
_HTTP_RE = re.compile(r"^HTTP_[1-5]\d{2}$")
_VER_RE = re.compile(r"^(?:\d{1,3}(?:\.\d{1,5}){1,3}(?:[-+][0-9a-z]{1,12})?|dev)$")
OTHER = "Other"
OTHER_PAGE = "其它"
EXTRA_PAGES: tuple[str, ...] = ("登录", "旧版界面", "手机版")     # 不在侧栏里的固定位置


def _int_env(name: str, default: int, lo: int = 0) -> int:
    try:
        return max(lo, int(os.getenv(name, str(default))))
    except ValueError:
        return default


DEDUP_SEC = _int_env("UI_ERROR_DEDUP_SEC", 86400, 60)         # 同一个错误多久只报一次（本机）
DAY_CAP = _int_env("UI_ERROR_DAY_CAP", 20)                    # 每家企业每天最多发几条（本机）
CENTRAL_DAY_CAP = _int_env("UI_ERROR_CENTRAL_DAY_CAP", 30)    # 中央对每家企业每天最多收几条
CENTRAL_THROTTLE_SEC = _int_env("UI_ERROR_CENTRAL_THROTTLE_SEC", 6 * 3600, 60)
_MEM_MAX = 200
_MEM: dict[str, float] = {}                                   # 缓存库不可用时的进程内去重（键 → 到期时刻）


# ───────────────────────── 字段清洗（两边共用） ─────────────────────────
def pages() -> frozenset[str]:
    """允许的页面名：侧栏页面登记表 + 几个固定位置 + 「其它」。登记表读不到 → 只剩固定的几个（别的都归「其它」）。"""
    names: set[str] = {OTHER_PAGE, *EXTRA_PAGES}
    try:
        from poc_pharma.shared import view_as
        names.update(str(p[0]) for p in view_as.PAGES)
    except Exception:  # noqa: BLE001
        pass
    return frozenset(names)


def clean_page(raw: Any) -> str:
    s = str(raw or "").strip()
    return s if s in pages() else OTHER_PAGE


def clean_comp(raw: Any) -> str:
    s = str(raw or "").strip()
    return s if s in COMPONENTS else ""


def clean_etype(raw: Any) -> str:
    s = str(raw or "").strip()
    return s if (s in ETYPES or _HTTP_RE.fullmatch(s)) else OTHER


def clean_ver(raw: Any) -> str:
    """版本号只认「数字.数字[.数字[.数字]]」加可选的短后缀，或 dev——比崩溃签名的版本格式更严（那边 32 位字母数字都收，能夹字）。"""
    s = str(raw or "").strip()
    return s if _VER_RE.fullmatch(s) else ""


def clean_ts(raw: Any, now: float | None = None) -> int:
    """发生时间：只认整数秒、且在「30 天前 ~ 10 分钟后」之间；否则按现在。"""
    n = int(now if now is not None else time.time())
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return n
    return v if n - 30 * 86400 <= v <= n + 600 else n


def wire(page: Any, comp: Any, etype: Any, ver: Any = "", ts: Any = None) -> dict[str, Any] | None:
    """上报体（白名单字段·每个值都只能是固定名单里的词）。组件不在名单里 → None（整条不发）。"""
    c = clean_comp(comp)
    if not c:
        return None
    return {"kind": KIND, "ts": clean_ts(ts), "page": clean_page(page), "comp": c,
            "etype": clean_etype(etype), "ver": clean_ver(ver)}


def parse_wire(body: Any) -> dict[str, Any] | None:
    """中央收到的上报体 → 再清洗一遍后的字段；不是对象 / 组件不认识 → None。白名单外的字段一律不看。"""
    if not isinstance(body, dict):
        return None
    return wire(body.get("page"), body.get("comp"), body.get("etype"), body.get("ver"), body.get("ts"))


def sig_of(w: dict[str, Any]) -> str:
    """同一个错误的编号：页面 × 组件 × 类型 × 版本（不含时间）。"""
    raw = f"{w.get('page')}|{w.get('comp')}|{w.get('etype')}|{w.get('ver')}"
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def detail_line(w: dict[str, Any]) -> str:
    """服务方后台告警详情一行：只用清洗后的固定字段拼（客户机给的任何别的文字都进不来）。"""
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(w.get("ts") or 0)))
    ver = str(w.get("ver") or "") or "未知"
    return f"页面「{w.get('page')}」·组件 {w.get('comp')}·类型 {w.get('etype')}·版本 {ver}·发生于 {when}"


def enabled_for(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(int(eid) if eid is not None else None, FLAG)
    except Exception:  # noqa: BLE001
        return os.getenv(FLAG, "1") != "0"


# ───────────────────────── 中央侧（托管企业 + /client/event 的 ui_error） ─────────────────────────
async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def _central_over_cap(eid: Any) -> bool:
    if CENTRAL_DAY_CAP <= 0:
        return True
    try:
        r = await _redis()
        key = f"uierr:central:day:{eid}:{time.strftime('%Y%m%d')}"
        n = await r.incr(key)
        if n == 1:
            await r.expire(key, 2 * 86400)
        return int(n) > CENTRAL_DAY_CAP
    except Exception:  # noqa: BLE001 - 数不了：不拦（告警出口自己还有按「企业 × 错误」的节流）
        return False


async def deliver_central(eid: Any, body: Any, *, name: str = "") -> str:
    """把一条界面出错记进服务方后台（服务方后台「运维告警」+ 运维值守）。返回 "sent" / "limited"（这家今天到上限）/
    "bad"（不合格式）/ "empty"（认不出企业）。定级固定普通（不看任何客户机给的字）。绝不抛。"""
    w = parse_wire(body)
    if w is None:
        return "bad"
    if eid is None or str(eid).strip() == "":
        return "empty"
    if await _central_over_cap(eid):
        return "limited"
    try:
        from poc_pharma.shared import alert_notify
        who = re.sub(r"[\x00-\x1f\x7f  \u0085]+", " ", str(name or ""))[:60]
        await alert_notify.alert(
            TITLE, f"实例 {who}(#{eid})：{detail_line(w)}" if who else f"企业#{eid}：{detail_line(w)}",
            key=f"clientevent:{KIND}:{eid}:{sig_of(w)}", throttle_sec=CENTRAL_THROTTLE_SEC,
            enterprise_id=eid, severity="attention")
    except Exception:  # noqa: BLE001 - 告警出口自己就 fail-open；这里再兜一层
        pass
    return "sent"


# ───────────────────────── 本机侧（去重 + 上限 + 发出） ─────────────────────────
def _mem_first(key: str, ttl: float, now: float | None = None) -> bool:
    t = now if now is not None else time.time()
    for k in [k for k, exp in _MEM.items() if exp <= t]:
        _MEM.pop(k, None)
    if key in _MEM or len(_MEM) >= _MEM_MAX:
        return False
    _MEM[key] = t + ttl
    return True


async def _claim(eid: Any, sig: str) -> tuple[bool, str]:
    """占住「这家企业 × 这个错误」这一次上报名额：返回 (能不能发, 原因 dup / capped / "")。"""
    dkey = f"uierr:seen:{eid}:{sig}"
    try:
        r = await _redis()
        if not await r.set(dkey, "1", nx=True, ex=DEDUP_SEC):
            return False, "dup"
        ckey = f"uierr:day:{eid}:{time.strftime('%Y%m%d')}"
        n = await r.incr(ckey)
        if n == 1:
            await r.expire(ckey, 2 * 86400)
        if int(n) > DAY_CAP:
            return False, "capped"          # 去重键留着：今天不再为这个错误占名额
        return True, ""
    except Exception:  # noqa: BLE001 - 缓存库不可用（这时候界面多半正在出错）：退回进程内去重，照样有上限
        return (True, "") if _mem_first(dkey, float(DEDUP_SEC)) else (False, "dup")


async def _release(eid: Any, sig: str) -> None:
    dkey = f"uierr:seen:{eid}:{sig}"
    _MEM.pop(dkey, None)
    try:
        await (await _redis()).delete(dkey)
    except Exception:  # noqa: BLE001
        pass


async def _post(payload: dict[str, Any]) -> int:
    """发到中央 /client/event：返回 HTTP 状态；没配中央地址 / 连不上 → 0。只发白名单字段。"""
    from poc_pharma.shared import commerce_client as cc
    body: dict[str, Any] = dict.fromkeys(WIRE_FIELDS)                     # 只发白名单字段（多出来的键进不去）
    body.update({k: v for k, v in payload.items() if k in WIRE_FIELDS})
    # commerce_client.call 内部用 central_headers.instance_headers()（实例令牌 + 边缘通行证头·统一出口）
    code, _ = await cc.call("POST", "/client/event", json=body, timeout=8)
    return code


async def submit(eid: Any, page: Any, comp: Any, etype: Any, ver: Any = "") -> str:
    """本机后端收到一条界面出错：返回 sent / off / bad / dup / capped / failed / empty。绝不抛。"""
    try:
        if eid is None or str(eid).strip() == "":
            return "empty"
        from poc_pharma.shared import edition
        if edition.is_community():
            return "off"
        w = wire(page, comp, etype, ver)
        if w is None:
            return "bad"
        if not enabled_for(eid):
            return "off"
        sig = sig_of(w)
        ok, why = await _claim(eid, sig)
        if not ok:
            return why
        from poc_pharma.shared import commerce_client as cc
        if cc.relays():
            sent = (await _post(w)) == 200
        else:                           # 托管 / 开发机：本进程直接记进服务方后台（不经网络）
            sent = (await deliver_central(eid, w)) == "sent"
        if not sent:
            await _release(eid, sig)    # 没发出去：放开去重，下次再出错再试
            return "failed"
        _note(eid, w)
        return "sent"
    except Exception:  # noqa: BLE001
        return "failed"


def _note(eid: Any, w: dict[str, Any]) -> None:
    """本机留痕（老板在审计里看得到发了什么：就是那几个固定字段）。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("ui_error_reported", enterprise_id=eid, page=w["page"], comp=w["comp"], etype=w["etype"],
                     ver=w["ver"])
    except Exception:  # noqa: BLE001
        pass


__all__ = ["COMPONENTS", "ETYPES", "EXTRA_PAGES", "FLAG", "KIND", "OTHER", "OTHER_PAGE", "TITLE", "WIRE_FIELDS",
           "clean_comp", "clean_etype", "clean_page", "clean_ver", "deliver_central", "detail_line", "enabled_for",
           "pages", "parse_wire", "sig_of", "submit", "wire"]
