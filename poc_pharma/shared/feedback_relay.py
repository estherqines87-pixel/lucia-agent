"""意见反馈送到服务方（A）。

原来「设置 → 意见反馈」走 `alert_notify.alert` → `ops_notify.notify_vendor`：中央托管企业是通的（进服务方后台
「运维告警」+ 运维值守群）；**私有化客户机上三条出口全不通**，最后只记进本机审计和本机缓存库，界面却写「直达服务台」。
现在：

  · 托管企业 / 开发机（没配中央地址）→ 本进程直接 `deliver_central`（和原来同一个出口，并到原来那个地方）；
  · 客户机（配了 SOUL_REMOTE_URL＝投射客户端）→ 经中央 `/client/feedback`（实例令牌 + 边缘通行证头·统一出口
    `central_headers.instance_headers`）；发不出去 → 存本机缓存库待发队列、告诉用户「暂时没发出去，已保存，稍后
    自动重发」，main 后台每 10 分钟补发一次（中央 2xx 才清；坏请求 400/413/422 丢弃；其它留着·7 天过期）。

**只发**（上报体白名单 `WIRE_FIELDS`·测试锁住）：用户自己写的文字（≤500 字）、软件版本号、类别（固定枚举·可空）、提交
时间，以及一个客户端随机生成的反馈编号（`fid`·16 位十六进制·只用来去重·不含任何信息）。**不发**：账号 / 姓名 / 手机号
/ 邮箱等账号信息、聊天记录、文件、任何别的字段——企业由中央按实例令牌认出来。**文字本身不自动打码**（是否对反馈正文自动
打码待定）：界面输入框下面提醒「请勿填写客户资料、手机号等个人信息」。中央侧：同一企业每天最多 `DAY_CAP` 条（托管与客
户机同一个计数键）；同一段话 10 分钟只记一次；同一个反馈编号 8 天内只记一次（客户机回包超时后补发，中央已经收过的不再
记第二条）；用户原文按 `customer_quote` 固定包法进厂商告警（折掉换行、去网址、包成「客户原文：「…」」）；定级固定「普
通」——用户写的文字不送判断模型、也不许影响告警级别（与 /client/event B 路同一原则）。本机侧：同一个人每天最多
`PERSON_DAY_CAP` 条（原来只按企业——一个人能把全公司当天的名额用完）；认不出企业（没有企业号的旧共享令牌会话）直接拒；
本机审计只记「长度 / 类别 / 文字指纹」，不记账号原值与反馈原文。价格红线 / 计费正交：这里不碰任何价格与积分。绝不抛到
调用方（端点只看返回值）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from typing import Any

MAX_TEXT = 500                         # 用户写的文字上限（前端输入框同一个数·厂商告警详情 600 字放得下）
MAX_BODY = 8192                        # 中央收的请求体上限（500 个汉字按 \\u 转义也才 3KB 出头）
CATEGORIES: dict[str, str] = {         # 类别（可空）：值是服务方后台上显示的中文
    "problem": "问题", "suggestion": "建议", "ai_answer": "AI 回答不准", "other": "其他"}
WIRE_FIELDS = ("text", "category", "version", "ts", "fid")   # 客户机 → 中央上报体只许这几个字段（fid＝随机去重编号）
_FID_RE = re.compile(r"^[0-9a-f]{16}$")
FID_TTL = 8 * 86400                    # 中央记住反馈编号多久（比客户机待发 7 天多一天）
TITLE = "用户意见反馈"                  # 服务方后台告警标题（运维值守按这个前缀认出「用户写的文字」·不送大模型）
OUTBOX = "feedback:outbox"             # 客户机本机待发队列（Redis 列表·JSON）
OUTBOX_LOCK = "feedback:outbox:lock"
OUTBOX_MAX = 50                        # 待发最多留 50 条（满了丢最旧的）
OUTBOX_TTL = 7 * 86400                 # 满 7 天还没发出去就不再重发
_PERMANENT = frozenset({400, 413, 422})   # 中央说「这条本身不合格」→ 再发也没用，丢掉


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


DAY_CAP = _int_env("FEEDBACK_DAY_CAP", 20)          # 每企业每天
PERSON_DAY_CAP = _int_env("FEEDBACK_PERSON_DAY_CAP", 5)   # 每人每天（原来只按企业）
RETRY_SEC = _int_env("FEEDBACK_RETRY_SEC", 600)     # 客户机补发间隔


# ───────────────────────── 字段清洗（两边共用） ─────────────────────────
def clean_text(raw: Any) -> str:
    return str(raw if raw is not None else "").strip()[:MAX_TEXT]


def clean_category(raw: Any) -> str:
    s = str(raw or "").strip()
    return s if s in CATEGORIES else ""


def clean_version(raw: Any) -> str:
    from poc_pharma.shared.error_signatures import VERSION_RE
    s = str(raw or "").strip()
    return s if VERSION_RE.fullmatch(s) else ""


def clean_ts(raw: Any, now: float | None = None) -> int:
    """提交时间：只认整数秒、且在「30 天前 ~ 10 分钟后」之间；否则按现在。"""
    n = int(now if now is not None else time.time())
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return n
    return v if n - 30 * 86400 <= v <= n + 600 else n


def local_version() -> str:
    """本机后端版本号（客户机镜像烤进 CLIENT_VERSION）；没有 / 不合格式 → 空串。"""
    return clean_version(os.getenv("CLIENT_VERSION"))


def clean_fid(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    return s if _FID_RE.fullmatch(s) else ""


def new_fid() -> str:
    return secrets.token_hex(8)


def wire(text: Any, category: Any = "", version: Any = "", ts: Any = None, fid: Any = "") -> dict[str, Any]:
    """客户机 → 中央的上报体：只有白名单五个字段（fid＝客户端随机去重编号·可空）。"""
    return {"text": clean_text(text), "category": clean_category(category),
            "version": clean_version(version), "ts": clean_ts(ts), "fid": clean_fid(fid)}


def parse_wire(body: Any) -> dict[str, Any] | None:
    """中央收到的上报体 → 清洗后的字段；不是对象 / 没有文字 → None（400）。白名单外的字段一律不看。"""
    if not isinstance(body, dict):
        return None
    w = wire(body.get("text"), body.get("category"), body.get("version"), body.get("ts"), body.get("fid"))
    return w if w["text"] else None


def detail_line(text: str, *, category: str = "", version: str = "", ts: Any = None,
                source: str = "hosted") -> str:
    """服务方后台告警详情一行：用户原文（固定包法）在前，系统补的版本 / 类别 / 时间 / 来源在后（都在「」外面）。"""
    from poc_pharma.shared import alert_notify
    parts = [alert_notify.customer_quote(text, MAX_TEXT)]
    v = clean_version(version)
    if v:
        parts.append(f"版本 {v}")
    c = CATEGORIES.get(clean_category(category))
    if c:
        parts.append(f"类别 {c}")
    parts.append("提交于 " + time.strftime("%Y-%m-%d %H:%M", time.localtime(clean_ts(ts))))
    parts.append("来自客户机" if source == "instance" else "来自托管")
    return "·".join(parts)


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def _bump_over(k: str, cap: int) -> bool:
    """计数 +1 并看是否超上限。cap≤0＝不限；缓存库不可用 → 不拦（宁可多收一条）。"""
    if cap <= 0:
        return False
    try:
        r = await _redis()
        n = int(await r.incr(k))
        if n == 1:
            await r.expire(k, 86400)
        return n > cap
    except Exception:  # noqa: BLE001
        return False


async def _over_cap(eid: Any) -> bool:
    """同一企业今天是否已超上限（计数在这里 +1）。"""
    return await _bump_over(f"feedback:day:{eid}", DAY_CAP)


def _person_key(eid: Any, who: Any) -> str:
    """每人计数键：企业 + 账号号（没有就账户名）的指纹——缓存库里不放账号原值。"""
    h = hashlib.sha256(f"{eid}:{who}".encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return f"feedback:day:{eid}:p:{h}"


async def _person_over_cap(eid: Any, who: Any) -> bool:
    """说明见下方代码。"""
    return await _bump_over(_person_key(eid, who), PERSON_DAY_CAP)


async def _seen_fid(eid: Any, fid: str) -> bool:
    """这个反馈编号中央 8 天内收过没有（收过 = 客户机补发的重复）。没编号 / 缓存库不可用 → False（照收）。"""
    if not fid:
        return False
    try:
        r = await _redis()
        return not bool(await r.set(f"feedback:fid:{eid}:{fid}", "1", nx=True, ex=FID_TTL))
    except Exception:  # noqa: BLE001
        return False


# ───────────────────────── 中央侧（托管企业 + /client/feedback） ─────────────────────────
async def deliver_central(eid: Any, text: str, *, category: str = "", version: str = "", ts: Any = None,
                          source: str = "hosted", fid: str = "") -> str:
    """把一条反馈记进服务方后台（与托管企业原来同一个地方：服务方后台「运维告警」+ 运维值守）。
    返回 "sent"（收下了·含 10 分钟内同一段话的重复、8 天内同一个反馈编号的补发）/ "limited"（这家企业今天到上限）/
    "empty"（没文字或认不出企业）。绝不抛。"""
    t = clean_text(text)
    if not t or eid is None or str(eid).strip() == "":
        return "empty"
    if await _seen_fid(eid, clean_fid(fid)):
        return "sent"            # 客户机补发的重复：中央已经收过，不再记第二条、也不占当天名额
    if await _over_cap(eid):
        return "limited"
    try:
        from poc_pharma.shared import alert_notify
        sig = hashlib.sha256(t.encode("utf-8", "surrogatepass")).hexdigest()[:12]
        await alert_notify.alert(
            TITLE, detail_line(t, category=category, version=version, ts=ts, source=source),
            key=f"feedback:{eid}:{sig}", throttle_sec=600, enterprise_id=eid, severity="attention")
    except Exception:  # noqa: BLE001 - 告警出口自己就 fail-open；这里再兜一层
        pass
    return "sent"


# ───────────────────────── 客户机侧（经中央转送 + 待发队列） ─────────────────────────
def _central_base() -> str:
    """只有配了中央地址的客户实例才经中央转送（装机脚本写入 SOUL_REMOTE_URL；边缘通行证也认这个主机）。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        return ""
    return (os.getenv("SOUL_REMOTE_URL") or "").strip().rstrip("/")


def relays() -> bool:
    """本机的反馈要不要经中央转送：客户实例（配了中央地址）且不是中央多租户栈。"""
    try:
        from poc_pharma.shared import tenant
        if tenant.is_multi_tenant_sync():
            return False
    except Exception:  # noqa: BLE001
        pass
    return _central_base().startswith("http")


async def _post(payload: dict[str, Any]) -> int:
    """发一条到中央 /client/feedback：返回 HTTP 状态码；连不上 / 没配地址 → 0。绝不抛。"""
    base = _central_base()
    if not base.startswith("http"):
        return 0
    try:
        import httpx

        from poc_pharma.shared.central_headers import instance_headers
        body = {k: payload.get(k) for k in WIRE_FIELDS}     # 再收一次口：白名单外的字段绝不出本机
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.post(f"{base}/client/feedback", json=body, headers=instance_headers())
            return int(r.status_code)
    except Exception:  # noqa: BLE001 - 网络 / 证书 / 超时 → 当作没发出去
        return 0


async def _enqueue(payload: dict[str, Any]) -> bool:
    try:
        r = await _redis()
        await r.rpush(OUTBOX, json.dumps(payload, ensure_ascii=False))
        await r.ltrim(OUTBOX, -OUTBOX_MAX, -1)
        return True
    except Exception:  # noqa: BLE001
        return False


async def pending_count() -> int:
    try:
        r = await _redis()
        return int(await r.llen(OUTBOX))
    except Exception:  # noqa: BLE001
        return 0


async def submit(eid: Any, account: str, text: str, category: str = "", *, uid: Any = None) -> dict[str, Any]:
    """「设置 → 意见反馈」提交一条。返回 {ok, delivered, queued, limited}（认不出企业时多一个 noeid=True）。绝不抛。

    ok=False 且 limited=False ＝ 既没发出去也没存下（本机缓存库也坏了）——界面照实说「提交失败」。noeid=True ＝ 认不出
    企业（没有企业号的旧共享令牌会话）：直接拒。"""
    no = {"ok": False, "delivered": False, "queued": False, "limited": False}
    t = clean_text(text)
    if not t:
        return no
    from poc_pharma.shared import edition
    if edition.is_community():   # 没有服务方收：不发、不存、照实说
        return {**no, "community": True}
    if eid is None or str(eid).strip() == "":
        return {**no, "noeid": True}
    cat = clean_category(category)
    try:   # 本机审计留痕（何时提交过一条反馈）——只记长度 / 类别 / 文字指纹，不记账号原值与反馈原文
        from poc_pharma.shared.observability import log_decision
        log_decision("user_feedback", enterprise_id=eid, chars=len(t), category=cat or "-",
                     sig=hashlib.sha256(t.encode("utf-8", "surrogatepass")).hexdigest()[:12])
    except Exception:  # noqa: BLE001
        pass
    if await _person_over_cap(eid, uid if uid is not None else account):   # 每人每天封顶（先于企业计数）
        return {**no, "limited": True}
    if not relays():   # 托管企业 / 开发机：本进程就是服务方后台那一侧
        res = await deliver_central(eid, t, category=cat, version=local_version(), source="hosted")
        return {**no, "ok": res == "sent", "delivered": res == "sent", "limited": res == "limited"}
    if await _over_cap(eid):   # 本机也按天封顶：别让一个人把待发队列灌满
        return {**no, "limited": True}
    payload = wire(t, cat, local_version(), time.time(), new_fid())
    code = await _post(payload)
    if 200 <= code < 300:
        return {**no, "ok": True, "delivered": True}
    if code in _PERMANENT:   # 中央说这条本身不合格（本机已按同一套规则清洗过，正常走不到）
        return no
    queued = await _enqueue(payload)   # 带着同一个反馈编号进队：回包超时其实中央已收下的，补发时中央认得出、不记第二条
    return {**no, "ok": queued, "queued": queued}


async def flush(now: float | None = None) -> dict[str, int]:
    """补发一趟：按先后顺序一条条发；中央 2xx / 坏请求 → 出队；连不上 / 其它 → 停在这条，下一趟再来。"""
    out = {"sent": 0, "dropped": 0, "left": 0}
    if not relays():
        return out
    n_now = float(now if now is not None else time.time())
    try:
        r = await _redis()
        # 锁时长盖住一整趟（每条最多 8 秒超时 × 一趟最多 OUTBOX_MAX+5 条）——原来 120 秒，一趟没跑完锁就过期、两趟交错
        if not await r.set(OUTBOX_LOCK, "1", nx=True, ex=10 * (OUTBOX_MAX + 5) + 60):
            return out
    except Exception:  # noqa: BLE001
        return out
    try:
        for _ in range(OUTBOX_MAX + 5):
            raw = await r.lindex(OUTBOX, 0)
            if raw is None:
                break
            # 出队一律「按内容摘掉刚看的那一条」（LREM 1）而不是「弹出队头」：发的这几秒里提交端满 50 条裁掉了最旧的，队头已经换成
            # 下一条——原来 LPOP 会把那条没发过的弹掉。每条带随机编号，内容不会重复。
            try:
                item = json.loads(raw)
                if not isinstance(item, dict):
                    raise ValueError
            except ValueError:
                await r.lrem(OUTBOX, 1, raw)
                out["dropped"] += 1
                continue
            try:
                age_ok = n_now - float(item.get("ts") or 0) <= OUTBOX_TTL
            except (TypeError, ValueError):
                age_ok = False
            if not age_ok:
                await r.lrem(OUTBOX, 1, raw)
                out["dropped"] += 1
                continue
            code = await _post(item)
            if 200 <= code < 300:
                await r.lrem(OUTBOX, 1, raw)
                out["sent"] += 1
            elif code in _PERMANENT:
                await r.lrem(OUTBOX, 1, raw)
                out["dropped"] += 1
            else:
                break                      # 中央暂时不可达：不连打，留到下一趟
        out["left"] = int(await r.llen(OUTBOX))
    except Exception:  # noqa: BLE001
        pass
    finally:
        try:
            await r.delete(OUTBOX_LOCK)
        except Exception:  # noqa: BLE001
            pass
    return out


async def loop() -> None:
    """main 生命周期里的补发循环：只在客户实例上干活；启动 1 分钟后第一趟，之后每 RETRY_SEC 秒一趟。"""
    import asyncio
    if not relays() or RETRY_SEC <= 0:
        return
    await asyncio.sleep(60)
    while True:
        try:
            await flush()
        except Exception:  # noqa: BLE001 - 循环永不因单次异常退出
            pass
        await asyncio.sleep(RETRY_SEC)


__all__ = ["CATEGORIES", "DAY_CAP", "MAX_BODY", "MAX_TEXT", "OUTBOX", "PERSON_DAY_CAP", "TITLE", "WIRE_FIELDS",
           "clean_category", "clean_fid", "clean_text", "clean_ts", "clean_version", "deliver_central", "detail_line",
           "flush", "local_version", "loop", "new_fid", "parse_wire", "pending_count", "relays", "submit", "wire"]
