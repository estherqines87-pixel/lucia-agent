"""临时破例（组织架构）：审批是「这一句话批一次」，破例是「这个对话里，这一项先按放宽后的口径办」。

规矩（全部代码强制·授权源唯一化：工具只认库里的破例状态，过期后对话里哪怕还写着「按 8% 办」也照常拦）：
- 从哪开：只能在审批步上「批准并在本对话破例」（approvals/decide 的 approve_exception）——v1 不许凭空开；
- 谁能开、能开多大：当前这一级能终审的审批人（或老板）；能力类 = 他自己此刻整组都能用；额度类 = 破例值 ≤ 他自己此刻的有效额度；
  老板对这个人设过「不允许」的能力不能破；永不下放（shared/org_policy）不能破；对外发布 / 删账户 / 价格页这类结构化单不能开；
- 在哪有效：只认审批单的来源会话 chat_id + 发起人本人；换对话、换人不认；群聊里不能开（也就不会在群里生效）；
- 多久：默认到当天 23:59（实例时区 APP_TIMEZONE），最长 24 小时；可选「只用 1 次」（max_uses）；到点即失效（判定时实时算）；
- 不进自动记忆、语义缓存不读不写（`in_turn()`·与「带个人偏好的轮次」同一做法）；每轮给同事一行状态（`context_block()`）：
  「本对话临时口径：让价幅度 ≤ 8%，有效至今天 23:59」，过期 / 收回 / 用完后「本对话的临时口径已失效」；
- 产物不注明（P11＝B「临时破例不印在给客户的单据上」）：报价单 / 合同 / 价目表与 AI 回复里都不再加「本单按临时口径（…）」
  ——那是内部的事，客户不该看到。这一轮真用到破例时内部照留三处：工具结果里的 `internal_note`（`internal_note()`·只给同
  事看）、每出一份单据一条留痕（`log_output()`·audit_log）、原有的开 / 用 / 到期 / 收回留痕；
- 留痕：开 / 用（每次 used_count+1）/ 到期 / 收回全部 log_decision（audit_log 哈希链）；开的时候 Argus 动态给老板一条；
- 收回：开的人、老板随时一键收回；授予人或被破例的人离开 / 调岗 / 停用 → 当场收回（shared/org_grants.reconcile）。

判定接在 `capability_policy.decide` 6b（能力类）与 `quota_policy.detail / check`（额度类）——同步零 IO、只读进程缓存
（shared/org_grants._S["exc"]·按会话号分桶）。表空 / 总闸 FF_ORG_POLICY 关 → 一个都不算（与改前逐字节相同）。
已知限制：能力类「只用 1 次」在同一进程里即时扣、跨进程几秒内对齐（库里的计数原子加一；额度类在放行前先在库里原子占用，严格）。
"""
from __future__ import annotations

import asyncio
import contextvars
from datetime import datetime, timedelta
from typing import Any

from poc_pharma.shared import org_grants as og

MAX_HOURS = 24
MAX_USES_CAP = 20
KINDS = ("capability", "quota")

MSG: dict[str, str] = {
    "bad_kind": "临时破例只能放宽一项能力或一项额度",
    "bad_key": "没有这项能力或额度",
    "never": "这一项属于永不下放的事，不能破例",
    "structured": "这类审批单不能开临时破例",
    "no_chat": "这张单没有来源对话，没法开临时破例",
    "group_chat": "群聊里发起的单不能开临时破例",
    "own_source": "老板自己发起的单不用开临时破例",
    "no_grantee": "认不出这张单是谁发起的，没法开临时破例",
    "boss_grantee": "老板不受限制，不用开临时破例",
    "self_grant": "自己发起的单不能给自己开临时破例",
    "boss_denied": "老板对这个人设了「不允许」这项能力，不能破例",
    "not_own_cap": "你自己现在不能用这项能力，不能破例开给别人",
    "bad_value": "破例额度要填一个大于 0 的数",
    "over_own": "不能超过你自己的额度（{x}）",
    "over_top": "破例额度不能超过 {x}",
    "too_long": "临时破例最长 24 小时",
    "bad_until": "有效期要晚于现在",
    "bad_uses": "「只用几次」要填 1 到 20 之间",
    "cannot_approve": "你现在不能终审批准这张单，所以不能在上面开临时破例",
    "no_exception": "没有这条临时破例，或已经收回",
    "not_yours": "只有开这条破例的人或老板能收回",
    "policy_off": "组织架构的运维总闸关着，暂时不能开临时破例",
}

COLS = og.EXC_COLS
SQL_INSERT = ("INSERT INTO temp_exceptions(enterprise_id, grantee_uid, granter_uid, chat_id, kind, key, value, "
              "from_ticket, reason, max_uses, expires_at) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) "
              "RETURNING exception_id")
SQL_CLAIM = ("UPDATE temp_exceptions SET used_count=used_count+1 WHERE exception_id=$1 AND revoked_at IS NULL "
             "AND expires_at > now() AND (max_uses IS NULL OR used_count < max_uses) RETURNING used_count, max_uses")
SQL_GET = f"SELECT {', '.join(COLS)} FROM temp_exceptions WHERE exception_id=$1"
SQL_LIST = f"SELECT {', '.join(COLS)} FROM temp_exceptions WHERE enterprise_id=$1 ORDER BY exception_id DESC LIMIT 300"
SQL_REVOKE_ONE = ("UPDATE temp_exceptions SET revoked_at=now(), revoked_by=$3 WHERE exception_id=$1 AND enterprise_id=$2 "
                  "AND revoked_at IS NULL RETURNING exception_id")
SQL_REVOKE_GRANTEE = ("UPDATE temp_exceptions SET revoked_at=now(), revoked_by=$3 WHERE enterprise_id=$1 "
                      "AND grantee_uid=$2 AND revoked_at IS NULL RETURNING exception_id")
SQL_REVOKE_GRANTER = ("UPDATE temp_exceptions SET revoked_at=now(), revoked_by=$3 WHERE enterprise_id=$1 "
                      "AND granter_uid=$2 AND revoked_at IS NULL RETURNING exception_id")
SQL_REVOKE_USER_ALL = ("UPDATE temp_exceptions SET revoked_at=now(), revoked_by='system:deleted' "
                       "WHERE (grantee_uid=$1 OR granter_uid=$1) AND revoked_at IS NULL RETURNING exception_id, enterprise_id, "
                       "grantee_uid, granter_uid, kind, key, value")
SQL_EXPIRE = ("UPDATE temp_exceptions SET revoked_at=now(), revoked_by='system:expired' WHERE revoked_at IS NULL "
              "AND expires_at <= now() RETURNING exception_id, enterprise_id, grantee_uid, granter_uid, kind, key, "
              "used_count")


class ExceptionError(Exception):
    def __init__(self, key: str, status: int = 400, **extra: Any) -> None:
        text = MSG.get(key, key)
        try:
            text = text.format(**extra)
        except (KeyError, IndexError, ValueError):
            pass
        super().__init__(text)
        self.key = key
        self.status = status
        self.message = text


# 本轮（一次 /ask）的状态：prime 时放进去；工具真用到破例时往 used 里追加（同一个 dict·派工的上下文副本也看得到）
_CTX: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("qk_temp_exc_ctx", default=None)
# 判「不靠破例也能不能用」时临时关掉 6b（只在本模块里设·with 块成对）
_SKIP: contextvars.ContextVar[bool] = contextvars.ContextVar("qk_temp_exc_skip", default=False)
# 同一进程里刚占用、库里还没对齐的次数（能力类「只用 1 次」即时扣）
_LOCAL_USED: dict[int, int] = {}
_BG: set[Any] = set()


# ── 时间与显示 ─────────────────────────────────────────────────────────────────────────
def _tz() -> Any:
    from poc_pharma.shared import clock
    return clock.tz()


def default_until(now: datetime | None = None) -> datetime:
    """默认有效期：当天 23:59（实例时区）。"""
    n = (now or og.now()).astimezone(_tz())
    return n.replace(hour=23, minute=59, second=0, microsecond=0)


def until_text(ts: datetime | None, *, now: datetime | None = None) -> str:
    """「今天 23:59」/「11-07 23:59」。"""
    if ts is None:
        return ""
    loc = ts.astimezone(_tz())
    today = (now or og.now()).astimezone(_tz()).date()
    return f"今天 {loc:%H:%M}" if loc.date() == today else f"{loc:%m-%d %H:%M}"


def label(row: dict[str, Any]) -> str:
    """这条破例放宽了什么：「让价幅度 ≤ 8%」/「可以用「报价与产品资料」」。"""
    from poc_pharma.shared import capability_policy, quota_items
    if row.get("kind") == "quota":
        return f"{quota_items.label(str(row.get('key')))} ≤ {quota_items.fmt(str(row.get('key')), row.get('value'))}"
    name = capability_policy.GROUPS.get(str(row.get("key")), (str(row.get("key")), "", frozenset()))[0]
    return f"可以用「{name}」"


def code(row: dict[str, Any]) -> str:
    return f"E-{int(row['exception_id'])}"


def note_line(row: dict[str, Any]) -> str:
    """「这一单按哪张破例单办的」那一句——只用于内部（工具结果 / 留痕）；不印在单据上、不加在回复末尾。"""
    exp = row.get("expires_at")
    loc = exp.astimezone(_tz()) if isinstance(exp, datetime) else None
    return (f"本单按临时口径（批准人 {og.name_of(row.get('granter_uid'))} · 破例单 {code(row)} · "
            f"有效至 {loc:%m-%d %H:%M}）" if loc else f"本单按临时口径（破例单 {code(row)}）")


# ── 判定（同步·零 IO）──────────────────────────────────────────────────────────────────
def _chat_now() -> str:
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        return current_chat_id.get() or ""
    except Exception:  # noqa: BLE001
        return ""


def _alive(row: dict[str, Any], now: datetime | None = None) -> bool:
    n = now or og.now()
    if row.get("revoked_at") is not None or row.get("expires_at") is None or row["expires_at"] <= n:
        return False
    mu = row.get("max_uses")
    return mu is None or int(row.get("used_count") or 0) + _LOCAL_USED.get(int(row["exception_id"]), 0) < int(mu)


def _ended_at(row: dict[str, Any]) -> datetime | None:
    rv: datetime | None = row.get("revoked_at")
    if rv is not None:
        return rv
    exp: datetime | None = row.get("expires_at")
    if exp is not None and exp <= og.now():
        return exp
    if not _alive(row):
        made: datetime | None = row.get("created_at")      # 用完了
        return made
    return None


def _grantee_ok(row: dict[str, Any], eid: Any, uid: int | None) -> bool:
    if uid is None or int(row.get("grantee_uid") or -1) != int(uid):
        return False
    if eid is not None and int(row.get("enterprise_id") or -1) != int(eid):
        return False
    return not og.account_disabled(int(uid))


def capability_row(eid: Any, subject_key: str, group: str, tool: str) -> dict[str, Any] | None:
    """6b：本对话给这个人开的、此刻有效的能力类破例（授予人此刻仍能用这个工具）。没有 → None。"""
    if _SKIP.get() or not og.policy_on():
        return None
    rows = og._S["exc"].get(_chat_now())
    if not rows:
        return None
    uid = og.uid_of_key(subject_key)
    now = og.now()
    for r in rows:
        if r.get("kind") != "capability" or r.get("key") != group or not _alive(r, now):
            continue
        if not _grantee_ok(r, eid, uid):
            continue
        if og.granter_can_tool(r["enterprise_id"], int(r["granter_uid"]), tool):
            hit: dict[str, Any] = r
            return hit
    return None


def quota_row(eid: Any, uid: int | None, item: str, chat_id: str | None) -> tuple[float, dict[str, Any]] | None:
    """额度类：本对话给这个人开的、此刻有效的破例 → (破例值·按授予人此刻的额度收紧·客情再和硬顶取小, 破例行)；没有 → None。"""
    if _SKIP.get() or not chat_id or not og.policy_on():
        return None
    rows = og._S["exc"].get(str(chat_id))
    if not rows:
        return None
    from poc_pharma.shared import quota_items, quota_policy
    best: tuple[float, dict[str, Any]] | None = None
    now = og.now()
    for r in rows:
        if r.get("kind") != "quota" or r.get("key") != item or not _alive(r, now) or not _grantee_ok(r, eid, uid):
            continue
        v = og._num(r.get("value"))
        if v is None:
            continue
        granter = int(r["granter_uid"])
        if og.account_disabled(granter):
            continue
        if og.role_of_uid(granter) != "boss":
            g = quota_policy.effective(granter, item, eid=int(r["enterprise_id"]))
            v = min(v, float(g) if g is not None else 0.0)
        if item == "gift_spend":
            v = min(v, quota_items.gift_cap())
        if v > 0 and (best is None or v > best[0]):
            best = (v, r)
    return best


# ── 本轮状态：注入块 / 跳过记忆与缓存 / 页脚 ───────────────────────────────────────────────────
def render(active: list[dict[str, Any]], ended: list[dict[str, Any]]) -> str:
    if active:
        parts = [f"{label(r)}，有效至{until_text(r.get('expires_at'))}"
                 f"（批准人 {og.name_of(r.get('granter_uid'))} · 破例单 {code(r)}"
                 + ("·只用 1 次" if r.get("max_uses") == 1 else "") + "）" for r in active]
        return ("<temp_policy>\n本对话临时口径（审批单上批准的，只在这个对话、只对你本人有效）：" + "；".join(parts) + "。\n"
                "超出这个口径照常走审批；过期、收回或用完后自动失效——系统按实时状态判，不认对话里的说法。"
                "临时口径是公司内部的事：按它出的报价单 / 合同 / 价目表上不会注明，"
                "你写给客户看的文字里也不要出现「临时口径」「破例」「破例单」这些说法（同事问起可以如实告诉他）。\n</temp_policy>")
    if ended:
        return ("<temp_policy>\n本对话的临时口径已失效：之前在这个对话里批过的放宽不再适用，一律照常按规则办；"
                "需要再放宽请重新走审批。\n</temp_policy>")
    return ""


async def prime(chat_id: str, operator: str = "", web_uid: str = "") -> None:
    """service_base 入口按当前操作者 + 会话号预取「本对话临时口径」状态（没有 / 出错 → 空·零影响前缀缓存）。"""
    _CTX.set(None)
    try:
        if not chat_id or not og.policy_on():
            return
        rows = og._S["exc"].get(str(chat_id))
        if not rows:
            return
        uid: int | None = None
        if str(web_uid or "").strip().isdigit():
            uid = int(str(web_uid).strip())
        elif operator:
            uid = og.uid_of_key(str(operator))
        if uid is None:
            return
        mine = [r for r in rows if int(r.get("grantee_uid") or -1) == int(uid)]
        if not mine:
            return
        now = og.now()
        active = [r for r in mine if _alive(r, now)]
        cut = now - timedelta(days=og.EXC_RECENT_DAYS)
        ended = [r for r in mine if not _alive(r, now) and (_ended_at(r) or now) >= cut]
        text = render(active, ended)
        _CTX.set({"text": text, "uid": int(uid), "chat": str(chat_id), "used": []})
    except Exception:  # noqa: BLE001 - 非承重：失败 = 不注入
        _CTX.set(None)


def context_block() -> list[dict[str, Any]]:
    """llm_cache.cached_system 的追加块：只在本对话给本人开过破例时有一行（开破例 / 到期才变·算基本不变的块）。"""
    st = _CTX.get()
    return [{"type": "text", "text": st["text"]}] if st and st.get("text") else []


def in_turn() -> bool:
    """这一轮带了临时口径（有效或刚失效）→ 自动记忆不记、语义缓存不读不写。"""
    st = _CTX.get()
    return bool(st and st.get("text"))


def reset() -> None:
    _CTX.set(None)


def _record(row: dict[str, Any]) -> None:
    st = _CTX.get()
    if st is None:
        st = {"text": "", "uid": row.get("grantee_uid"), "chat": row.get("chat_id"), "used": []}
        _CTX.set(st)
    if all(int(x["exception_id"]) != int(row["exception_id"]) for x in st["used"]):
        st["used"].append(row)


def turn_note() -> str:
    """这一轮真用到了破例 →「本单按临时口径（批准人 · 破例单 · 有效至）」那一句；没用到 → ""。（P11＝B）起只用于内部：不许再
    放进任何单据数据或回复文字（锁 test_d4_ui_small）。"""
    st = _CTX.get()
    if not st or not st.get("used"):
        return ""
    return note_line(st["used"][0])


INTERNAL_PREFIX = "内部记录（不要写进给客户的单据或文字）："


def internal_note() -> str:
    """工具结果里给同事看的那一句（这一轮真用到了破例才有）——同事知道这单是按哪张破例单办的，但单据与对外文字里不出现。"""
    note = turn_note()
    return f"{INTERNAL_PREFIX}{note}" if note else ""


def log_output(kind: str, ref: str = "") -> None:
    """按破例出了一份单据 → 留一条痕（audit_log 哈希链）：哪张破例单、出的是哪种单、文件名。
    单据上不印之后，「这份单据是按哪张破例单出的」只能从这里查。没用到破例 / 出错 → 什么都不做。"""
    try:
        st = _CTX.get()
        for row in (st or {}).get("used") or []:
            og._log("exception_output", row.get("enterprise_id"), exception_id=int(row["exception_id"]),
                    kind=row.get("kind"), key=row.get("key"), grantee=row.get("grantee_uid"),
                    output=str(kind)[:24], ref=str(ref or "")[:120])
    except Exception:  # noqa: BLE001 - 留痕失败不影响出单
        pass


# ── 用一次：额度类在放行前占用（严格）；能力类由 rbac.guard 记（同进程即时扣 + 后台对齐）────────────────
async def claim(row: dict[str, Any]) -> bool:
    """在库里原子占用一次（没过期没收回没用完才成）。成 → True（留痕 + 记进本轮）；不成 → False（调用方按没有破例重判）。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await og.ensure(conn)
            got = await conn.fetchrow(SQL_CLAIM, int(row["exception_id"]))
    except Exception as exc:  # noqa: BLE001
        print(f"[temp-exc] 占用失败(按没有破例): {type(exc).__name__}")
        return False
    if got is None:
        _expire_local(row)
        return False
    row["used_count"] = int(got["used_count"])
    og._log("exception_used", row.get("enterprise_id"), exception_id=int(row["exception_id"]), kind=row.get("kind"),
            key=row.get("key"), used=int(got["used_count"]), max_uses=got["max_uses"],
            grantee=row.get("grantee_uid"))
    _record(row)
    if got["max_uses"] is not None:
        await og.bump()                 # 有次数限制：让别的进程几秒内看到用掉了
    return True


def _expire_local(row: dict[str, Any]) -> None:
    mu = row.get("max_uses")
    if mu is not None:
        _LOCAL_USED[int(row["exception_id"])] = int(mu)


def note_tool_use(tool: str) -> None:
    """rbac.guard 放行一个工具之后调：这次是靠能力类破例才放行的 → 记一次使用（同进程即时扣、后台在库里加一·留痕）。"""
    try:
        if not og._S["exc"]:
            return
        from poc_pharma.shared import capability_policy, rbac
        group = capability_policy.TOOL_GROUP.get(tool)
        key = rbac.subject_key()
        if group is None or not key or rbac.is_stranger_readonly(key):
            return
        role = rbac.role_of(key)
        if role == "boss":
            return
        eid = capability_policy._eid_now(key)
        row = capability_row(eid, key, group, tool)
        if row is None:
            return
        tok = _SKIP.set(True)
        try:
            base = capability_policy.decide(key, role, tool)
        finally:
            _SKIP.reset(tok)
        if base is None:
            allowed = rbac.ROLE_TOOLS.get(role, rbac.ROLE_TOOLS["default"])
            base = allowed == rbac._ALL or tool in allowed
        if base:
            return                          # 不靠破例本来也能用：不算用了一次
        rid = int(row["exception_id"])
        _LOCAL_USED[rid] = _LOCAL_USED.get(rid, 0) + 1
        _record(row)
        try:
            t = asyncio.get_running_loop().create_task(_claim_bg(row))
            _BG.add(t)
            t.add_done_callback(_BG.discard)
        except RuntimeError:
            pass
    except Exception:  # noqa: BLE001 - 记次数失败不影响工具本身
        pass


async def _claim_bg(row: dict[str, Any]) -> None:
    rid = int(row["exception_id"])
    ok = await claim(row)
    if ok and _LOCAL_USED.get(rid):
        _LOCAL_USED[rid] = max(0, _LOCAL_USED[rid] - 1)


# ── 开 / 收回 / 列表 / 到期（main·异步）──────────────────────────────────────────────────────
def _parse_until(v: Any) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        d = v
    else:
        try:
            d = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
        except ValueError:
            raise ExceptionError("bad_until") from None
    if d.tzinfo is None:
        d = d.replace(tzinfo=_tz())
    return d


async def validate(row: dict[str, Any], granter: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """审批人点「批准并在本对话破例」之前核一遍（先核再批：核不过就整单不批，免得批了却没开成）。
    granter = 点按钮的人（老板或当前这一级能终审的审批人·调用方已核过能批）。返回规范化的破例内容。"""
    from poc_pharma.shared import (
        approval_chain,
        approval_gate,
        capability_policy,
        org_route,
        quota_items,
        quota_policy,
    )
    if not og.policy_on():
        raise ExceptionError("policy_off", 403)
    kind = str(spec.get("kind") or "").strip()
    key = str(spec.get("key") or "").strip()
    if kind not in KINDS:
        raise ExceptionError("bad_kind")
    from poc_pharma.shared import org_policy
    agent = str(row.get("agent") or "")
    # 真库读回的 measure 是 JSON 文字（asyncpg 不解码 jsonb）：原来只认字典 → 红线单（毛利闸等）在这里看不出来，
    # 老板能在红线单上开破例。现在两种形状都认；有值却解析不出 → never_delegate 按红线处理（宁严）。
    if org_policy.never_key(key) or org_route.never_delegate(agent, row.get("measure")):
        raise ExceptionError("never", 403)
    if agent in approval_gate.STRUCTURED_AGENTS:
        raise ExceptionError("structured")
    if kind == "capability" and key not in capability_policy.GROUPS:
        raise ExceptionError("bad_key")
    if kind == "quota" and key not in quota_items.WIRED:
        raise ExceptionError("bad_key")
    chat = str(row.get("chat_id") or "")
    if not chat:
        raise ExceptionError("no_chat")
    if approval_gate.own_source(chat):
        raise ExceptionError("own_source")
    try:
        from poc_pharma.feishu.colleague import chat_kind
        if await chat_kind(chat) == "group":
            raise ExceptionError("group_chat")
    except ExceptionError:
        raise
    except Exception:  # noqa: BLE001
        pass
    eid = row.get("enterprise_id") if row.get("enterprise_id") is not None else granter.get("enterprise_id")
    if eid is None:
        raise ExceptionError("no_grantee")
    eid = int(eid)
    rq = sorted(await approval_chain.requester_uids(row))
    grantee = rq[0] if rq else None
    if grantee is None:
        raise ExceptionError("no_grantee")
    users = await approval_chain.users_by_id({int(grantee)})
    gu = users.get(int(grantee)) or {}
    if not gu or (gu.get("enterprise_id") is not None and int(gu["enterprise_id"]) != eid) \
            or str(gu.get("status") or "active") != "active":
        raise ExceptionError("no_grantee")
    if str(gu.get("role") or "") == "boss":
        raise ExceptionError("boss_grantee")
    guid = int(granter["user_id"]) if granter.get("user_id") is not None else None
    if guid is None:
        raise ExceptionError("cannot_approve", 403)
    if guid == int(grantee):
        raise ExceptionError("self_grant", 403)
    boss = str(granter.get("role") or "") == "boss"
    value: float | None = None
    if kind == "capability":
        await capability_policy.refresh()
        pol = capability_policy._CACHE.get(eid) or {}
        k = ("user", str(int(grantee)), key)
        if pol.get(k) is False and k not in (capability_policy._GRANTED.get(eid) or {}):
            raise ExceptionError("boss_denied", 403)
        if not boss and not og.granter_has_group(eid, guid, key):
            raise ExceptionError("not_own_cap", 403)
    else:
        value = og._num(spec.get("value"))
        if value is None or value <= 0:
            raise ExceptionError("bad_value")
        top = quota_items.upper(key)
        if top is not None and value > top:
            raise ExceptionError("over_top", x=quota_items.fmt(key, top))
        if not boss:
            await quota_policy.refresh()
            own = quota_policy.effective(guid, key, eid=eid)
            if own is None or value > float(own) + 1e-9:
                raise ExceptionError("over_own", 403, x=quota_items.fmt(key, float(own or 0)))
        value = round(value, 4)
    now = og.now()
    until = _parse_until(spec.get("until")) or default_until(now)
    if until <= now:
        raise ExceptionError("bad_until")
    if until > now + timedelta(hours=MAX_HOURS, minutes=1):
        raise ExceptionError("too_long")
    mu: Any = spec.get("max_uses")
    max_uses: int | None = None
    if mu not in (None, "", 0):
        try:
            max_uses = int(mu)
        except (TypeError, ValueError):
            raise ExceptionError("bad_uses") from None
        if not 1 <= max_uses <= MAX_USES_CAP:
            raise ExceptionError("bad_uses")
    return {"enterprise_id": eid, "grantee_uid": int(grantee), "granter_uid": guid, "chat_id": chat[:120],
            "kind": kind, "key": key, "value": value, "from_ticket": int(row["ticket_id"]),
            "reason": str(spec.get("reason") or "")[:200], "max_uses": max_uses, "expires_at": until}


async def create(norm: dict[str, Any]) -> dict[str, Any]:
    """写入一条破例（审批已批准之后）。留痕 + 跳版本号 + Argus 动态给老板一条 + 告诉发起人本人。返回破例行。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        eid_ = await conn.fetchval(SQL_INSERT, norm["enterprise_id"], norm["grantee_uid"], norm["granter_uid"],
                                   norm["chat_id"], norm["kind"], norm["key"], norm["value"], norm["from_ticket"],
                                   norm["reason"], norm["max_uses"], norm["expires_at"])
    row = {**norm, "exception_id": int(eid_), "used_count": 0, "created_at": og.now(), "revoked_at": None,
           "revoked_by": ""}
    await og.bump()
    og._log("exception_opened", norm["enterprise_id"], exception_id=int(eid_), kind=norm["kind"], key=norm["key"],
            value=norm["value"], ticket=norm["from_ticket"], grantee=norm["grantee_uid"], by_uid=norm["granter_uid"],
            max_uses=norm["max_uses"], expires_at=norm["expires_at"].isoformat())
    await _argus(row)
    await _tell_grantee(row)
    return row


async def _argus(row: dict[str, Any]) -> None:
    """Argus 动态给老板一条（info·进安全值守页的动态，不推送打扰）。"""
    try:
        from poc_pharma.shared import argus
        await argus.signal(row["enterprise_id"], argus.Finding(
            code="chg.org_exception", key=f"org_exc:{int(row['exception_id'])}", severity="info",
            title="临时破例已开",
            detail=(f"{og.name_of(row['granter_uid'])}在审批单 #{int(row['from_ticket'])} 上给"
                    f"{og.name_of(row['grantee_uid'])}开了临时口径：{label(row)}，只在那一个对话里有效，"
                    f"有效至{until_text(row.get('expires_at'))}（破例单 {code(row)}）。可在「审批中心 → 临时破例」收回。"),
            ttl=int(MAX_HOURS * 3600), target="审批中心"))
    except Exception:  # noqa: BLE001
        pass


async def _tell_grantee(row: dict[str, Any]) -> None:
    try:
        from poc_pharma.shared import approval_chain, approval_gate
        t = await approval_gate.get_request(int(row["from_ticket"]), eid=row["enterprise_id"])
        if t:
            await approval_chain.tell_requester(t, (
                f"审批单 #{int(row['from_ticket'])} 已批准，并在这个对话里临时放宽：{label(row)}，"
                f"有效至{until_text(row.get('expires_at'))}（破例单 {code(row)}"
                + ("，只能用 1 次" if row.get("max_uses") == 1 else "") + "）。"),
                # 英文客户批第二轮：发起人是英 / 马 → 这一句按对方语言（结构交给 approval_lang.progress·中文原句一字不变）
                local={"key": "exception", "t": int(row["from_ticket"]), "kind": row.get("kind"),
                       "item": str(row.get("key") or ""), "value": row.get("value"),
                       "until": until_text(row.get("expires_at")), "code": code(row),
                       "once": row.get("max_uses") == 1})
    except Exception:  # noqa: BLE001
        pass


async def revoke(eid: int, actor: dict[str, Any], exception_id: int) -> dict[str, Any]:
    """收回一条：老板（全部）或开它的人（自己开的）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        row = await conn.fetchrow(SQL_GET, int(exception_id))
    if row is None or int(row["enterprise_id"]) != int(eid) or row["revoked_at"] is not None:
        raise ExceptionError("no_exception", 404)
    uid = actor.get("user_id")
    if str(actor.get("role") or "") != "boss" and (uid is None or int(row["granter_uid"]) != int(uid)):
        raise ExceptionError("not_yours", 403)
    n = await revoke_where(int(eid), by=f"uid:{int(uid)}" if uid is not None else "", exception_id=int(exception_id))
    if not n:
        raise ExceptionError("no_exception", 404)
    return {"ok": True, "exception_id": int(exception_id)}


async def revoke_where(eid: int, *, by: str = "", reason: str = "manual", grantee: int | None = None,
                       granter: int | None = None, exception_id: int | None = None) -> int:
    """按条件收回（一条 / 某人身上的 / 某人开的）。返回收回了几条；全部留痕。"""
    from poc_pharma.db import db_client
    who = (by or f"system:{reason}")[:80]
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        if exception_id is not None:
            rows = await conn.fetch(SQL_REVOKE_ONE, int(exception_id), int(eid), who)
        elif grantee is not None:
            rows = await conn.fetch(SQL_REVOKE_GRANTEE, int(eid), int(grantee), who)
        elif granter is not None:
            rows = await conn.fetch(SQL_REVOKE_GRANTER, int(eid), int(granter), who)
        else:
            return 0
    for r in rows:
        og._log("exception_revoked", eid, exception_id=int(r["exception_id"]), by=who, reason=reason)
    if rows:
        await og.bump()
    return len(rows)


def _status(r: dict[str, Any]) -> str:
    if r.get("revoked_at") is not None:
        rb = str(r.get("revoked_by") or "")
        return "expired" if rb == "system:expired" else "revoked"
    if r.get("expires_at") is not None and r["expires_at"] <= og.now():
        return "expired"
    if r.get("max_uses") is not None and int(r.get("used_count") or 0) >= int(r["max_uses"]):
        return "used_up"
    return "active"


async def list_for(eid: int, actor: dict[str, Any], *, active_only: bool = False) -> list[dict[str, Any]]:
    """破例清单：老板看全企业；其他人看自己开的与开给自己的。不出会话号。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        rows = [og._exc_row(r) for r in await conn.fetch(SQL_LIST, int(eid))]
    boss = str(actor.get("role") or "") == "boss"
    uid = actor.get("user_id")
    out = []
    for r in rows:
        if not boss and (uid is None or int(uid) not in (r["granter_uid"], r["grantee_uid"])):
            continue
        st = _status(r)
        if active_only and st != "active":
            continue
        out.append({"id": r["exception_id"], "code": code(r), "status": st, "kind": r["kind"], "key": r["key"],
                    "label": label(r), "value": r["value"], "ticket": r["from_ticket"],
                    "grantee": og.name_of(r["grantee_uid"]), "granter": og.name_of(r["granter_uid"]),
                    "grantee_uid": r["grantee_uid"], "granter_uid": r["granter_uid"],
                    "max_uses": r["max_uses"], "used": r["used_count"], "reason": r["reason"],
                    "created_at": og._iso(r["created_at"]), "expires_at": og._iso(r["expires_at"]),
                    "until": until_text(r["expires_at"]),
                    "can_revoke": st == "active" and (boss or (uid is not None and int(uid) == r["granter_uid"]))})
    return out


async def sweep() -> int:
    """每小时：到点的标「到期」并留痕（判定本来就按时间实时算，这里只是把状态落下来、记一笔）。绝不抛。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await og.ensure(conn)
            rows = await conn.fetch(SQL_EXPIRE)
    except Exception as exc:  # noqa: BLE001
        print(f"[temp-exc] 到期巡检失败(忽略): {type(exc).__name__}")
        return 0
    for r in rows:
        og._log("exception_expired", r["enterprise_id"], exception_id=int(r["exception_id"]), kind=r["kind"],
                key=r["key"], used=int(r["used_count"] or 0), grantee=r["grantee_uid"])
    if rows:
        await og.bump()
    return len(rows)


async def forget_user(uid: int) -> int:
    return len(await forget_user_rows(uid))


async def forget_user_rows(uid: int) -> list[dict[str, Any]]:
    """删除账户时：他被破例的 / 他开出去的临时破例全部收回（留痕）。返回收回的那几行（org_grants 拿去告诉人·grant_notice）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await og.ensure(conn)
        rows = [dict(r) for r in await conn.fetch(SQL_REVOKE_USER_ALL, int(uid))]
    for r in rows:
        og._log("exception_revoked", r["enterprise_id"], exception_id=int(r["exception_id"]), by="system:deleted",
                reason="deleted")
    return rows
