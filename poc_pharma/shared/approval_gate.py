"""审批门（第五章）：把 risk_check 的「须经老板审批」从断头路接成真审批流。

原状：risk_check 拦下"大额/返点/特批"后只回一句"须经老板审批后再执行"——用户没有下文，
老板也不知道有这回事。本模块在拦截回复上**附加一张持久化审批单**（Postgres 表
approval_requests）：用户拿到工单号可催办，老板用 scripts/approval_admin.py 批/驳（CLI，
docker exec 跑——刻意不在公网 main 网关开决策端点，避免无鉴权的变更面）。

价格红线纪律：本模块**绝不改变判定**——risk_check 拦了就是拦了，这里只负责让"去找老板审批"
这句话有下文。任何 DB 异常 → 原样返回拦截文案（审批门挂了也不影响风控本身）。
单测开关：APPROVAL_GATE=0 时直接旁路（tests/conftest.py 置 0，防单测写真库）。
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import os
import re
from collections.abc import Awaitable, Callable, Iterator, Sequence
from typing import Any

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared.observability import log_decision

# 只有"审批"类拦截才建单（处方药/管制类拦截走"资质核验"话术，不进审批队列）
_APPROVAL_MARKER = "审批"

# ── 派工链放行标记────────────────────────────────
# Nova 替老板批过的那句话核销放行后派给专员，专员入口的同一道风控会把同一句再拦一次：
# 原设计靠 Redis 放行窗兜，但派工时会话没传下去（专员查的是空会话），且专员拿到的是原句外加
# 交接背景/回执要求的框、再经 Nova 改写，与单子原话比不上「同一句」。这里改用**进程内 contextvar**：
# 只有 Nova 自己在同一个 asyncio 任务里、对刚核销过的那句话设置；HTTP 请求进不来（每个请求独立上下文），
# 专员只认「Nova 核销过的原句整段包含在收到的消息里」。设置与清除成对（with 块），不会泄到下一次派工。
_DISPATCH_CLEARED: contextvars.ContextVar[str] = contextvars.ContextVar("approval_dispatch_cleared", default="")


@contextlib.contextmanager
def dispatch_clearance(task: str) -> Iterator[None]:
    """Nova 已为这句 task 核销审批 → 派工期间标记放行；task 为空=不标记（with 块里行为不变）。"""
    core = (task or "").strip()
    tok = _DISPATCH_CLEARED.set(core) if core else None
    try:
        yield
    finally:
        if tok is not None:
            _DISPATCH_CLEARED.reset(tok)


def dispatch_cleared(message: str) -> bool:
    """专员入口：同一派工链里 Nova 刚核销过的那句话是否整段出现在本条消息里。没有标记 → False（照常走核销/建单）。"""
    core = _DISPATCH_CLEARED.get()
    return bool(core) and len(core) >= 4 and core in (message or "")


# ── 老板本人批过的原话单 → 本轮工具层审批闸不再另起第二张──────────────
# Nova 对用户原话也跑风控：原话命中（特批 / 返点…）、派工句没命中 → 按原话建单。老板批准后续办，Nova 核销原话单、派给同事，
# 同事到工具层审批闸（改价 / 报价·合同额度）拿自己拼的结构化句子比「同一句」——对不上原话单，又建一张（老板为同一件事批两次）。
# 现在：Nova **当场核销**（不是放行窗命中）的那张单是**老板本人**终审的（上级 / 代批人批的不算·免得绕过只老板批与毛利红线）→
# 本轮派工期间进程内标记（单号 + 原文 + 会话）。工具层只在结构化请求的关键字段——品号或品名、客户、每个价格 / 数量与紧跟它的
# 标签（批发 / 零售…）、日期——都能在原文里对上时才当已批放行；对不上一处 → 照旧建单（续办回执如实写「还要再批一次」）。
# 毛利闸 / 受管制品类 / 出厂价可见性不接这里（各自照旧）。标记随 with 块结束清掉，不外溢到下一轮、下一次派工。
_ORIGINAL_COVER: contextvars.ContextVar[tuple[int, str, str] | None] = contextvars.ContextVar(
    "approval_original_cover", default=None)
# 老板的代批人批的签名形状（delegation.by_text：「李伟（代老王批）」）——legacy 单补记审批步失败时的第二道认法
_DELEGATE_SIG = re.compile(r"（代.{1,40}批）\s*$")
SQL_TICKET_ROW = "SELECT * FROM approval_requests WHERE ticket_id=$1"


@contextlib.contextmanager
def original_cover(cover: tuple[int, str, str] | None) -> Iterator[None]:
    """本轮派工期间：cover=(单号, 原话单原文, 会话) 标记「老板本人批过的原话」；None = 不标记（with 块里行为不变）。"""
    tok = _ORIGINAL_COVER.set(cover) if cover else None
    try:
        yield
    finally:
        if tok is not None:
            _ORIGINAL_COVER.reset(tok)


async def decided_by_boss(ticket_id: int) -> bool:
    """这张已批的单是不是老板本人终审的。只认库里的硬记录；查不了 / 认不出 → False（宁严：调用方照常另起单）。
    按上级走的单：最后一个批 / 驳的审批步上点按钮的人此刻是老板；只老板批的单：没有任何审批步、签名也不是代批写法；
    额度内自动通过的单 / 没签名的一律不算。"""
    if not ticket_id or os.getenv("APPROVAL_GATE", "1") == "0":
        return False
    try:
        from poc_pharma.shared import approval_chain
        async with get_connection() as conn:
            row = await conn.fetchrow(SQL_TICKET_ROW, int(ticket_id))
            if row is None:
                return False
            st = await conn.fetchrow(approval_chain.SQL_DECIDED_STEP, int(ticket_id))
        r = dict(row)
        if str(r.get("status") or "") not in ("APPROVED", "CONSUMED"):
            return False
        by = str(r.get("decided_by") or "").strip()
        if not by or by.startswith("额度内自动通过") or _DELEGATE_SIG.search(by):
            return False
        if str(r.get("route_mode") or "legacy") == "chain":
            return bool(st and st["acting_uid"] is not None and str(st["role"] or "") == "boss")
        return st is None      # 只老板批的单：老板本人批不记步；代批人批会补记一条步
    except Exception:  # noqa: BLE001
        return False


# 数：千分位只认「逗号后正好三位」（50,60 不会被拼成 5060）；前后紧挨字母 / 数字的不算（P001 里的 001、100mg 里的 100）
_COVER_NUM = re.compile(r"(?<![A-Za-z0-9_.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![A-Za-z0-9_])")
_COVER_DATE_YMD = re.compile(r"(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})(?!\d)")
_COVER_DATE_MD = re.compile(r"(?<![\d年/.-])(\d{1,2})月(\d{1,2})[日号]")
# 一个价格 / 数量只认它所在的这一小句（NFKC 之后全角逗号等已是半角）；「、」不断句（「批发价、零售价都改成 50」）
_COVER_CLAUSE_END = ",;!?。\n"


def _cover_norm(s: object) -> str:
    import unicodedata
    return unicodedata.normalize("NFKC", str(s or "")).lower()


def _cover_at(text: str, needle: str) -> list[int]:
    """needle 在 text 里的每个出现位置；needle 首 / 尾是英文字母或数字时，紧挨着的也得不是（P1 不认成 P10 的一部分）。"""
    out: list[int] = []
    if not needle:
        return out
    head = needle[0].isascii() and needle[0].isalnum()
    tail = needle[-1].isascii() and needle[-1].isalnum()
    k = text.find(needle)
    while k >= 0:
        before = text[k - 1] if k > 0 else ""
        after = text[k + len(needle)] if k + len(needle) < len(text) else ""
        if not (head and before.isascii() and before.isalnum()) and not (tail and after.isascii() and after.isalnum()):
            out.append(k)
        k = text.find(needle, k + 1)
    return out


def _cover_nums(seg: str) -> list[float]:
    out: list[float] = []
    for m in _COVER_NUM.finditer(seg):
        try:
            out.append(float(m.group(0).replace(",", "")))
        except ValueError:
            pass
    return out


def _cover_alt(text: str, alt: object) -> bool:
    """一个备选是否出现在（已归一的）原文里：日期按年月日比；数按值比；文字按子串比（至少 2 个字）。"""
    import datetime as _dt
    if alt is None or isinstance(alt, bool):
        return False
    if isinstance(alt, _dt.date):
        ymd = {(int(a), int(b), int(c)) for a, b, c in _COVER_DATE_YMD.findall(text)}
        md = {(int(b), int(c)) for b, c in _COVER_DATE_MD.findall(text)}
        return (alt.year, alt.month, alt.day) in ymd or (alt.month, alt.day) in md
    if isinstance(alt, (int, float)):
        return any(abs(n - float(alt)) < 1e-6 for n in _cover_nums(text))
    a = _cover_norm(alt).strip()
    return len(a) >= 2 and bool(_cover_at(text, a))


def _cover_clause_end(text: str, start: int) -> int:
    """从 start 起这一小句在哪儿结束（断句符的位置·没有 = 文末）。数字里的千分位逗号（1,000）不算断句。"""
    n = len(text)
    for i in range(start, n):
        if text[i] not in _COVER_CLAUSE_END:
            continue
        if (text[i] == "," and i > 0 and text[i - 1].isdigit() and text[i + 1:i + 4].isdigit()
                and len(text[i + 1:i + 4]) == 3 and not (i + 4 < n and text[i + 4].isdigit())):
            continue
        return i
    return n


def _cover_pair(text: str, label: str, value: float, all_labels: list[str]) -> bool:
    """标签后面、同一小句里第一段带数的地方有没有这个数。别的标签把小句切成段：
    「批发价 50，零售价 60」里批发只认 50（换了位置对不上）；「批发价和零售价都改成 50」两个都认 50。"""
    lab = _cover_norm(label).strip()
    if len(lab) < 2:
        return False
    others = [o for o in (_cover_norm(x).strip() for x in all_labels) if len(o) >= 2]
    for p in _cover_at(text, lab):
        end = p + len(lab)
        clause = text[end:_cover_clause_end(text, end)]
        spans = sorted((k, k + len(o)) for o in others for k in _cover_at(clause, o))
        pieces: list[str] = []
        prev = 0
        for a, b in spans:
            if a > prev:
                pieces.append(clause[prev:a])
            prev = max(prev, b)
        pieces.append(clause[prev:])
        for piece in pieces:
            ns = _cover_nums(piece)
            if ns:
                if any(abs(n - float(value)) < 1e-6 for n in ns):
                    return True
                break
    return False


def original_covers(*, need: Sequence[Sequence[Any]] = (), pairs: Sequence[tuple[Sequence[Any], Any]] = (),
                    forbid: Sequence[Any] = (), labels: Sequence[Any] = ()) -> int:
    """工具层审批闸用：本轮有「老板本人批过的原话单」、且结构化请求的关键字段都在原文里 → 那张单的单号；否则 0（照常建单）。

    need = [[备选…], …]：每一组至少有一个备选出现在原文里（品号 / 品名 / 客户 / 日期 / 「报价」这类字）；
    pairs = [((标签…), 数), …]：每个价格 / 数量都要跟在它的某个标签后面、在同一小句里；
    forbid = (字…)：原文里出现任何一个就不算；labels：只用来给 pairs 切段的其它标签。
    会话对不上 / 一组要求都没有 / 判不了 → 0。纯函数·零 IO。"""
    cur = _ORIGINAL_COVER.get()
    if not cur:
        return 0
    try:
        tid, text, chat = cur
        if chat:
            from poc_pharma.shared.kb_tool import current_chat_id
            here = current_chat_id.get() or ""
            if here and here != chat:
                return 0
        need_l = [list(g) for g in need]
        pairs_l = [(list(ls), v) for ls, v in pairs]
        if not need_l and not pairs_l:
            return 0
        t = _cover_norm(text)
        if any(_cover_alt(t, f) for f in forbid):
            return 0
        for g in need_l:
            alts = [a for a in g if a not in (None, "")]
            if not alts or not any(_cover_alt(t, a) for a in alts):
                return 0
        all_labels = [str(x) for x in labels]
        all_labels += [str(x) for ls, _v in pairs_l for x in ls if x]
        for ls, v in pairs_l:
            if v is None or isinstance(v, bool):
                return 0
            if not any(_cover_pair(t, str(lab), float(v), all_labels) for lab in ls if lab):
                return 0
        return int(tid)
    except Exception:  # noqa: BLE001 - 判不了 = 不放行（照常建单）
        return 0

# 建表 / 老库补列（各列用途写在这里的 Python 注释里——字符串里不放说明：本模块编进 .so，字符串常量能被解码读出）：
# requester=申请人 open_id（操作归因）；enterprise_id=企业归因（多租户下老板只看 / 只批本企业的单）；
# reminded_at=超时提醒水位（挂超过一天没批 → stall_watch 催一次·写此列防每小时重复催）；
# payload=结构化请求（价格页改价等批准即执行的单）；is_test=测试单不进列表与计数；
# requester_uid=发起人网页账号（没绑飞书的员工续办 / 回执按它认人）；
# uq_approval_pending=同会话同句的待批单全库唯一（防高并发下重复建单）。
_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS approval_requests (
    ticket_id   SERIAL PRIMARY KEY,
    chat_id     VARCHAR(80) DEFAULT '',
    agent       VARCHAR(20) NOT NULL,
    task_text   TEXT NOT NULL,
    reason      VARCHAR(200) NOT NULL,
    status      VARCHAR(10) DEFAULT 'PENDING',
    requester   VARCHAR(120) DEFAULT '',
    decided_by  VARCHAR(80) DEFAULT '',
    comment     VARCHAR(500) DEFAULT '',
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    decided_at  TIMESTAMPTZ,
    reminded_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_approval_status ON approval_requests(status);
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS requester VARCHAR(120) DEFAULT '';
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS enterprise_id BIGINT;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS reminded_at TIMESTAMPTZ;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS payload JSONB;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS is_test BOOLEAN DEFAULT FALSE;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS requester_uid BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_approval_pending
ON approval_requests(chat_id, md5(task_text)) WHERE status='PENDING';
"""
# 审批按上级逐级走（组织架构·迁移 0032）：route_mode=legacy 只老板批（原来的样子）/ chain 按上级逐级；assignee_uid=当前
# 这一级该谁批（NULL=老板层）；measure=能比的数（额度用·恒空）；approval_steps 每一级一行（started_at=这一级开始等人的
# 时间·reminded_at=催过这一级的时间——催办与超时上送都按「这一级」算）。三保险：迁移 0032 = 本段 _SCHEMA_SQL 去掉注释后
# 逐句相同；schema.sql 末尾同一份（锁 test_approval_chain_1112）。
CHAIN_DDL: tuple[str, ...] = (
    "ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS route_mode VARCHAR(10) DEFAULT 'legacy'",
    "ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS assignee_uid BIGINT",
    "ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS measure JSONB",
    "CREATE INDEX IF NOT EXISTS idx_approval_assignee"
    " ON approval_requests (enterprise_id, assignee_uid) WHERE status = 'PENDING'",
    "CREATE TABLE IF NOT EXISTS approval_steps ("
    " ticket_id INTEGER NOT NULL REFERENCES approval_requests(ticket_id),"
    " step_no SMALLINT NOT NULL,"
    " approver_uid BIGINT,"
    " acting_uid BIGINT,"
    " delegation_id BIGINT,"
    " power JSONB,"
    " decision VARCHAR(12) NOT NULL DEFAULT 'pending',"
    " comment VARCHAR(500) NOT NULL DEFAULT '',"
    " started_at TIMESTAMPTZ,"
    " reminded_at TIMESTAMPTZ,"
    " decided_at TIMESTAMPTZ,"
    " PRIMARY KEY (ticket_id, step_no))",
    "CREATE INDEX IF NOT EXISTS idx_approval_steps_pending ON approval_steps (ticket_id) WHERE decision = 'pending'",
)
_SCHEMA_SQL += "".join(f"{x};\n" for x in CHAIN_DDL)

_schema_ready = False
# 列表 / 详情读回来的 jsonb 列（asyncpg 默认不解码 jsonb：真库给的是 JSON 文字）→ 一律在读出口解析成字典
JSONB_COLS = ("measure", "payload")
SQL_MEASURE_OF = "SELECT measure FROM approval_requests WHERE ticket_id=$1"
SQL_MEASURE_SET = "UPDATE approval_requests SET measure=$2::jsonb WHERE ticket_id=$1 AND route_mode IS DISTINCT FROM 'chain'"
# submit 刚建的单如果按上级走：第一级审批人的名字（attach_approval_ticket 据此把「老板批准后」改成「已交给 XX 审批」）。
# 只在同一个 asyncio 任务里、submit 返回后立刻读；每次 submit 开头清空——不会串到下一张单。
_ROUTE_NOTE: contextvars.ContextVar[str] = contextvars.ContextVar("approval_route_note", default="")


def decode_row(row: dict) -> dict:
    """审批单一行的 jsonb 列（measure / payload）统一解析成字典（真库读回的是 JSON 文字·内存替身是字典·两种都认）。
    解析不了 → None（measure 为 None = 当没有数字＝只会更严）。原地改并返回同一个字典。"""
    from poc_pharma.shared.org_policy import jsonb_dict
    for k in JSONB_COLS:
        if k in row and row[k] is not None and not isinstance(row[k], dict):
            row[k] = jsonb_dict(row[k])
    return row


async def _ensure_schema() -> None:
    global _schema_ready
    if _schema_ready:
        return
    async with get_connection() as conn:
        # 升级后首次启动多进程同时建表会撞车（重复键 / 死锁）——改经 ddl_guard：全库同一把咨询锁排队、补列排在建索引前、逐句执行
        # （语句本身与迁移 0032 逐句相同·一字未动）
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, _SCHEMA_SQL, label="审批")
    _schema_ready = True


# ── 审批版本戳（🅲#6 P2·多端实时刷新）────────────────────────────
# 建单/批驳后 INCR——前端轮询超轻 version 端点（5s 一次只读一个 Redis GET），
# rev 变了才拉全量列表：手机上批完、桌面 5s 内跟上，不用 WebSocket 重基建。


def _rev_key(eid: int | None) -> str:
    return f"approval:rev:{int(eid) if eid is not None else 0}"


async def _bump_rev(eid: int | None) -> None:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        # 单租户下行内 enterprise_id 与登录态 eid 可能一空一有（历史行 NULL）——双桶都 bump，
        # 读端无论按哪个口径查都命中；多 INCR 一次的代价=零（假阳性只多拉一次列表）。
        keys = {_rev_key(eid), _rev_key(None)} if eid is not None else {_rev_key(None)}
        for k in keys:
            await r.incr(k)
            await r.expire(k, 86400 * 7)   # 冷企业键自然过期（rev 归零无害=触发一次全量）
    except Exception:  # noqa: BLE001 - 版本戳失败不影响审批主链（前端退化为原轮询节奏）
        pass


async def get_rev(eid: int | None) -> int:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        return int(await r.get(_rev_key(eid)) or 0)
    except Exception:  # noqa: BLE001
        return 0


# ── 审批单来源的显示名（内部代号不外露）──────────────────────────────
# 六位同事 + 三类不是 AI 同事的结构化单（显示所在板块名）；认不出的一律「AI 同事」，绝不把代号原样给人看。
AGENT_LABELS = {"orchestrator": "Nova", "nova": "Nova", "": "Nova", "sales": "Aria", "client": "Iris",
                "cockpit": "Atlas", "secretary": "Esther", "concierge": "Ann",
                "price_page": "价格管理", "content_pub": "内容中心", "account": "账户管理",
                "outbound": "对外发送",   # 对外发邮件 / 短信碰到风控词（shared/outbound_approval）
                "open_api": "开放接口"}   # 企业系统经开放接口提交的审批单（只建不批·外部系统按单号查 / 收回调）
# 结构化单（不是「一句话任务」）：各自模块执行并通知，绝不拿去对话续办
STRUCTURED_AGENTS = ("account", "price_page", "content_pub", "outbound", "open_api")


def agent_label(agent: str) -> str:
    return AGENT_LABELS.get(str(agent or "").strip().lower(), "AI 同事")


_CODE_RE = re.compile(r"(?<![A-Za-z_])(orchestrator|cockpit|secretary|concierge|price_page|content_pub)(?![A-Za-z_])")


def display_codes(text: str) -> str:
    """发往外部渠道（飞书/企业微信/海外通道）的文字：残留的内部代号换成显示名（只换不会与普通英文撞车的几个）。"""
    return _CODE_RE.sub(lambda m: agent_label(m.group(1)), text or "")


class NoEnterpriseError(Exception):
    """多租户下认不出这张单属于哪家企业：不建单，如实告诉员工。"""


NO_ENTERPRISE_HINT = ("这件事需要老板审批，但系统认不出你属于哪家企业，没法提交审批单；"
                      "请用企业账号登录 Lucia，或先把账号绑定好再发一次。")


def _uid_from_chat(chat_id: str, agent: str = "") -> int | None:
    """网页/桌面会话键 dash:{eid}:{uid}:{会话}（后端从登录态派生·前端伪造不了）→ uid；Esther 转达 relay:dash:… 同理。
    价格页/发布/账户这几类结构化单的会话键第 3 段是账号或别的标记，不当 uid。"""
    if str(agent or "") in STRUCTURED_AGENTS:
        return None
    c = str(chat_id or "")
    if c.startswith("relay:"):
        c = c[len("relay:"):]
    m = re.match(r"^dash:\d+:(\d{1,12}):", c)
    return int(m.group(1)) if m else None


def requester_uid_of(row: dict) -> int | None:
    """单子上的发起人网页账号：新列优先；老单没有这一列 → 从网页会话键里认（只认后端派生的格式）。"""
    try:
        v = row.get("requester_uid")
        if v not in (None, "", 0):
            return int(v)
    except (TypeError, ValueError):
        pass
    return _uid_from_chat(str(row.get("chat_id") or ""), str(row.get("agent") or ""))


async def _current_web_uid(chat_id: str, agent: str) -> int | None:
    try:
        from poc_pharma.shared.operator_context import get_web_uid
        w = str(get_web_uid() or "").strip()
        if w.isdigit():
            return int(w)
    except Exception:  # noqa: BLE001
        pass
    return _uid_from_chat(chat_id, agent)


async def decide_hint(ticket: int, eid: int | None = None) -> str:
    """「或在飞书/企业微信里直接回『批准 N』」——只写这家企业真接通了的渠道；都没接 → 空（只留应用里的入口）。
    中央多租户栈上的托管企业（不是中央自家那家）用不了中央的飞书 / 企业微信机器人（那是中央自家的）→ 一律空。"""
    try:
        from poc_pharma.shared import tenant
        if tenant.is_multi_tenant_sync() and not tenant.is_home(eid):
            return ""
    except Exception:  # noqa: BLE001 - 判不了部署形态：宁可不写（应用里的入口始终在）
        return ""
    chans: list[str] = []
    try:
        from poc_pharma.shared import feishu_provision
        if await feishu_provision.all_configured():
            chans.append("飞书")
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.wecom import service as _ws
        if _ws.configured():
            chans.append("企业微信")
    except Exception:  # noqa: BLE001
        pass
    if not chans:
        return ""
    t = int(ticket)
    return f"或在{'/'.join(chans)}里直接回「批准 {t}」/「驳回 {t}」"


# ── 审批口令（飞书 / 企业微信共用）──────────────────────────────────────
# 原来「同意 5 个点的方案」「通过 2 号方案」会被当成批准 #5 / #2（不弹确认、不验身）。现在：
#  ①只认整句「批准 N」「驳回 N」（可带 #）；批注要用标点或空格与单号隔开（「驳回 12，价格太低」）；
#  ②「同意 / 通过 / 拒绝」是日常用语，必须带 # 才认（「同意 #5」）；
#  ③单号后只隔空格就跟量词（个/点/次/号/元/万…）=话里的数量，不是单号（「批准 5 个点的方案」不认）。
_DECIDE_RE = re.compile(
    r"^(?:(?P<v1>批准|驳回)\s*[#＃]?|(?P<v2>同意|通过|拒绝)\s*[#＃])\s*(?P<n>\d{1,8})"
    r"(?:(?P<sep>[\s，,。；;：:、！!？?]+)(?P<c>.{0,200}))?$")
_MEASURE_HEAD = re.compile(
    r"^(?:个|点|次|号|元|块|万|千|百|亿|折|成|天|日|周|月|年|%|％|台|箱|件|盒|支|瓶|单|张|份|人|家|种|条|倍|期|岁"
    r"|小时|分钟|米|斤|公斤|吨|位|层|楼|栋|批|轮|项|款|套|包|袋|桶|罐|粒|片|克|毫升|升)")


# 「批准 12, 13」「批准 12 和 13」：单号后面跟的全是别的单号（原来只批了 #12、把「13」当批注）。
# 一次只批一张（理由见 decision_hint）：这种整句不当口令，回一句「请分别回」。
_MORE_TICKETS = re.compile(
    r"^(?:(?:和|及|与|跟|还有|以及)\s*)?[#＃]?\d{1,8}"
    r"(?:\s*(?:[,，、;；/&+＋\s]|和|及|与|跟|还有|以及)\s*[#＃]?\d{1,8})*\s*(?:号|张)?\s*[。.!！]?$")


# E9-6（英文客户批第二轮）：英 / 马口令——英文客户的老板在 Lark / 企业微信里回「approve 12」「reject 12」、马来语「lulus
# 12 / luluskan 12 / tolak 12」原来一概不认。同一套严格口径（只认整句口令 + 单号）：
#  ①口令词开头（大小写不论）·单号可带 #；②批注要用标点（, ; : . ! ? -）与单号隔开；只隔空格就跟别的字 → 不认
#   （「approve 12 more boxes」是派活不是口令）——带了 # 的才许只隔空格写批注，且不能是量词（boxes / % / days…）；
#  ③一句几个单号（「approve 12, 13」「lulus 12 dan 13」）不认（一次一张）。中文那一条正则与判定一字没动。
_DECIDE_RE_L = re.compile(
    r"^(?P<v>approve|reject|luluskan|lulus|tolak)\s*(?P<h>[#＃])?\s*(?P<n>\d{1,8})"
    r"(?:(?P<sep>[\s，,。；;：:、！!？?.\-—–]+)(?P<c>.{0,200}))?$", re.I)
_MEASURE_HEAD_L = re.compile(
    r"^(?:%|％|percent|pct|points?|pts?|units?|pcs|pieces?|box(?:es)?|cartons?|cases?|packs?|bottles?|items?|"
    r"days?|weeks?|months?|years?|hours?|hrs?|mins?|minutes?|k|m|rm|myr|usd|sgd|dollars?|ringgit|sen|kg|g|tons?|"
    r"peratus|mata|unit|kotak|karton|botol|biji|pek|hari|minggu|bulan|tahun|jam|minit|orang|more|extra|lagi)(?![A-Za-z])",
    re.I)
_MORE_TICKETS_L = re.compile(
    r"^(?:(?:and|&|dan)\s*)?[#＃]?\d{1,8}(?:\s*(?:[,，、;；/&+＋\s]|and|dan)\s*[#＃]?\d{1,8})*\s*[.!。！]?$", re.I)
_MS_VERBS = ("lulus", "luluskan", "tolak")


def _parse_decision_local(s: str) -> tuple[bool, int, str] | None:
    """英 / 马口令（见 _DECIDE_RE_L 上面的口径）。不是 → None。"""
    m = _DECIDE_RE_L.match(s)
    if not m:
        return None
    comment = (m.group("c") or "").strip()
    if comment:
        if not (m.group("sep") or "").strip():          # 只隔了空格
            if not m.group("h") or _MEASURE_HEAD_L.match(comment):
                return None
        if _MORE_TICKETS_L.match(comment):
            return None
    return m.group("v").lower() in ("approve", "lulus", "luluskan"), int(m.group("n")), comment


def decision_lang(text: str) -> str:
    """这句审批口令（或像口令的话）用的语种：中文口令 → zh；approve / reject → en；lulus / luluskan / tolak → ms；
    都不像 → zh（调用方回中文·与改前一样）。纯函数·绝不抛。"""
    try:
        m = re.match(r"^\s*(approve|reject|luluskan|lulus|tolak)(?![A-Za-z])", str(text or ""), re.I)
        if not m:
            return "zh"
        return "ms" if m.group(1).lower() in _MS_VERBS else "en"
    except Exception:  # noqa: BLE001
        return "zh"


def cmd_reply(text: str, lang: str) -> str:
    """飞书 / 企业微信里回给批复人的那一句按口令的语种（approval_lang.cmd_reply·认得出的句式整句换；认不出 → 原句）。
    中文 → 原句一字不变。绝不抛。"""
    if lang not in ("en", "ms"):
        return text
    try:
        from poc_pharma.shared import approval_lang
        return approval_lang.cmd_reply(text, lang)
    except Exception:  # noqa: BLE001
        return text


def parse_decision_text(text: str) -> tuple[bool, int, str] | None:
    """「批准 12」/「驳回 #12，价格太低」/「同意 #5」→ (是否批准, 单号, 批注)；不是审批口令 → None（走正常聊天，
    或由 decision_hint 回一句格式提示）。「批准 12, 13」这种一句带几个单号的不认（一张都不批）。
    E9-6：中文没认出 → 再认英 / 马口令（approve / reject / lulus / luluskan / tolak·_parse_decision_local）。"""
    s = (text or "").strip()
    m = _DECIDE_RE.match(s)
    if not m:
        return _parse_decision_local(s)
    verb = m.group("v1") or m.group("v2") or ""
    comment = (m.group("c") or "").strip()
    sep = m.group("sep") or ""
    if comment and not sep.strip() and _MEASURE_HEAD.match(comment):
        return None
    if comment and _MORE_TICKETS.match(comment):
        return None
    return verb in ("批准", "同意", "通过"), int(m.group("n")), comment


# ── 像审批口令、却没认出来的话──────────────────────────────────────────────
# 「批准 12 号」「批准12号」「驳回 3 天内再提」原来交给 AI 闲聊——AI 回一句「好的」，老板以为批了，单子其实还挂着。
# 现在确定性回一句格式提示，不交给 AI（飞书 main.py 与企业微信 wecom/service.py 两处共用）。
#  · 「批准 / 驳回」是审批专用词：开头跟数字却没认出 → 一律提示；
#  · 「同意 / 通过 / 拒绝」是日常用语（「同意 5 个点的方案，帮我出报价」是正常派活，A8 起就交给 AI）：
#    只有后面像单号（光一个数、「12 号」「12 号单」、几个单号、或单号后直接跟批注）才提示。
# 一句带几个单号（「批准 12, 13」「批准 12 和 13」）：**一次只批一张**——每张单都是一次独立的金额/返点决定，
# 聊天里一句话批多张既没有网页那样逐张核对、再验身，单号与批注也分不清（「驳回 12，13 号那单另说」）；
# 逐张走同一套校验再拼成一条回复，部分成功部分失败时老板更难看清哪张批了。所以整句不批，请分别回。
_NEAR_VERB = re.compile(r"^(?P<v>批准|驳回|同意|通过|拒绝)\s*(?P<h>[#＃])?\s*(?P<n>\d{1,8})(?P<rest>.*)$", re.S)
_TICKETISH_REST = re.compile(r"^\s*(?:号审批单|号单|号|单)?\s*(?:$|[，,。；;：:、！!？?])")
# 整句只有「批准所有」「全部批准」「都驳回吧」：同样的风险（AI 回「好的」=老板以为全批了）→ 同样一次一张；
# 整句只有「批准」「批准一下」「驳回这单」（没带单号）→ 格式提示。只认整句，问句（「都批了吗」）不在内。
_NEAR_ALL = re.compile(r"^(?:(?:批准|驳回)\s*(?:所有|全部|这些|那些|这几张|那几张)[的单子审批张]{0,4}"
                       r"|(?:全部|全都|都|全)\s*(?:批准|驳回))\s*(?:吧|掉|掉吧)?\s*[。.!！]?$")
_NEAR_BARE = re.compile(r"^(?:批准|驳回)\s*(?:一下|这张|那张|这单|那单|这个|那个|它)?\s*(?:吧)?\s*[。.!！]?$")
DECIDE_FORMAT_HINT = ("这句话像是在批审批单，但我没认出来，所以这单还没批。批审批单请回「批准 单号」或「驳回 单号」，"
                      "例如「批准 12」；要写批注就用逗号隔开，例如「驳回 12，价格太低」（「同意 / 通过 / 拒绝」要带 #，"
                      "例如「同意 #12」）。如果不是在批审批单，请换个说法再发我。")
DECIDE_MULTI_HINT = ("一次只能批一张审批单，所以这句哪张都还没批。"
                     "请带上单号分别回，例如「批准 12」再「批准 13」（驳回同理）。")
# E9-6：英 / 马像口令却没认出来——同样确定性回一句格式提示（对方语言）
DECIDE_FORMAT_HINT_L = {
    "en": ("This looks like an approval reply, but I didn't recognize it, so nothing has been approved yet. To decide an "
           "approval, reply \"approve <number>\" or \"reject <number>\", e.g. \"approve 12\"; to add a note, put a "
           "comma after the number, e.g. \"reject 12, price too low\". If you weren't deciding an approval, please "
           "rephrase and send it again."),
    "ms": ("Ini kelihatan seperti balasan kelulusan, tetapi saya tidak mengenalinya, jadi belum ada yang diluluskan. "
           "Untuk membuat keputusan, balas \"lulus <nombor>\" atau \"tolak <nombor>\", contohnya \"lulus 12\"; untuk "
           "menambah catatan, letakkan koma selepas nombor, contohnya \"tolak 12, harga terlalu rendah\". Jika anda "
           "bukan sedang membuat keputusan kelulusan, sila ubah ayat dan hantar semula."),
}
DECIDE_MULTI_HINT_L = {
    "en": ("I can only decide one approval at a time, so none of these has been approved yet. Please reply separately "
           "with each number, e.g. \"approve 12\" and then \"approve 13\" (the same for reject)."),
    "ms": ("Saya hanya boleh memutuskan satu permohonan kelulusan pada satu masa, jadi belum ada yang diluluskan. Sila "
           "balas berasingan dengan setiap nombor, contohnya \"lulus 12\" kemudian \"lulus 13\" (sama untuk tolak)."),
}
_NEAR_VERB_L = re.compile(r"^(?P<v>approve|reject|luluskan|lulus|tolak)\s*(?P<h>[#＃])?\s*(?P<n>\d{1,8})(?P<rest>.*)$",
                          re.I | re.S)
_NEAR_ALL_L = re.compile(
    r"^(?:(?:approve|reject)\s+(?:all|everything|them\s+all|all\s+of\s+them|these|those|both)"
    r"(?:\s+(?:of\s+them|requests|approvals|tickets))?"
    r"|(?:luluskan|lulus|tolak)\s+(?:semua|semuanya|kesemuanya)(?:\s+(?:permohonan|kelulusan))?)"
    r"\s*(?:please|pls|sila)?\s*[.!。！]?$", re.I)
_NEAR_BARE_L = re.compile(
    r"^(?:approve|reject|luluskan|lulus|tolak)\s*(?:it|this|that|this\s+one|that\s+one|ini|itu|yang\s+ini)?"
    r"\s*(?:please|pls|sila)?\s*[.!。！]?$", re.I)


def _hint_local(s: str) -> str:
    """英 / 马像口令却没认出来 → 对方语言的格式提示 / 一次一张提示；不像 → ""。"""
    lang = decision_lang(s)
    if lang == "zh":
        return ""
    m = _NEAR_VERB_L.match(s)
    if not m:
        if _NEAR_ALL_L.match(s):
            return DECIDE_MULTI_HINT_L[lang]
        return DECIDE_FORMAT_HINT_L[lang] if _NEAR_BARE_L.match(s) else ""
    rest = m.group("rest") or ""
    tail = rest.strip().lstrip("，,、；;：:").strip()
    if tail and _MORE_TICKETS_L.match(tail) and re.match(r"^\s*(?:[,，、;；/&+＋]|and\b|dan\b|\s)", rest, re.I):
        return DECIDE_MULTI_HINT_L[lang]
    if m.group("h"):
        return DECIDE_FORMAT_HINT_L[lang]
    if rest[:1].isspace() and tail and not _MEASURE_HEAD_L.match(tail):
        return DECIDE_FORMAT_HINT_L[lang]       # 「approve 12 now」「tolak 12 nanti」：像口令带了别的字
    return ""


def decision_hint(text: str) -> str:
    """像审批口令却没认出来 → 给的那句格式提示；正常口令 / 普通聊天 → ""（调用方照常处理）。纯函数·绝不抛。"""
    try:
        s = (text or "").strip()
        if not s or parse_decision_text(s) is not None:
            return ""
        m = _NEAR_VERB.match(s)
        if not m:
            if _NEAR_ALL.match(s):
                return DECIDE_MULTI_HINT
            return DECIDE_FORMAT_HINT if _NEAR_BARE.match(s) else _hint_local(s)   # E9-6：英 / 马
        rest = m.group("rest") or ""
        tail = rest.strip().lstrip("，,、；;：:").strip()
        if tail and _MORE_TICKETS.match(tail) and re.match(r"^\s*(?:[,，、;；/&+＋]|和|及|与|跟|还有|以及|\s)", rest):
            return DECIDE_MULTI_HINT
        if m.group("v") in ("批准", "驳回") or m.group("h"):
            return DECIDE_FORMAT_HINT
        return DECIDE_FORMAT_HINT if _TICKETISH_REST.match(rest) else ""
    except Exception:  # noqa: BLE001
        return ""


def boss_reason(reason: object) -> str:
    """老板侧看的拦截原因（新单通知 / 待审批清单 / 审批台 / 审批单里存的那句）：英文 / 马来语提问时拦截话术是「对方语言一句 +
    中文原句」两行（risk_control），原来老板通知取 reason[:60] 看到的是截断的英文。取含「审批」二字的那一行（中文原句）；
    没有这样的行 → 各行接成一行。不带换行。"""
    lines = [" ".join(ln.split()) for ln in str(reason or "").splitlines()]
    lines = [ln for ln in lines if ln]
    for ln in lines:
        if _APPROVAL_MARKER in ln:
            return ln
    return " ".join(lines)


async def submit(chat_id: str, agent: str, task: str, reason: str,
                 payload: dict | None = None, requester_uid: int | None = None,
                 measure: dict | None = None) -> int:
    """落一张审批单，返回工单号。同 (chat_id, task) 已有 PENDING 单则复用（防重复消息刷单）。payload：结构化请求（价格页改价
    等「批准即执行」的单）——只在真新建时写入。requester_uid：发起人网页账号（不传 → 取本次请求的网页身份 / 网页会话键）；
    续办与回执都按它认人。measure：能比的数（额度用）；带红线类（毛利闸等）的单永远只老板批（组织架构·永不下放）。多租
    户下认不出企业 → 抛 NoEnterpriseError（不建「谁都批不了」的孤儿单·调用方如实告诉员工）。

    组织架构：真新建的单再算一次「要不要按上级逐级走」（approval_chain.plan_for）——企业没有组织数据 / 总闸关 / 永不下
    放类 / 认不出发起人 / 发起人是老板 / 上级就是老板 → legacy，**一句 SQL 都不多跑**、通知照旧发老板；否则同一个连接
    里一个事务写审批链，通知改发给第一级审批人。"""
    _ROUTE_NOTE.set("")
    if _stranger_readonly():
        # 防御纵深：海外通道陌生人的只读身份不建单——上游 attach_approval_ticket 已拦，这里兜住其它直接 submit 的路径（工具层本
        # 就按只读拦了）。
        raise PermissionError("只读身份不能发起审批")
    await _ensure_schema()
    task = task.replace("\x00", "")[:2000]
    reason = boss_reason(reason)   # 单子里存、老板看的都是中文那一行（英 / 马提问的对方语言那句只回给经办人）
    from poc_pharma.shared import tenant
    from poc_pharma.shared.operator_context import get_operator
    op = get_operator()
    uid = requester_uid if requester_uid else await _current_web_uid(chat_id, agent)
    eid = await tenant.current_eid(chat_id=chat_id or None, operator=op or None)  # 落单即盖企业章
    if not eid and await tenant.is_multi_tenant():
        eid = await _eid_of_uid(uid)
        if not eid:
            log_decision("approval_skipped_no_enterprise", agent=agent, reason=reason[:60])
            raise NoEnterpriseError("no enterprise")
    # 组织架构：要不要按上级逐级走——在取连接**之前**算（plan_for 里刷新组织 / 额度缓存、按飞书身份认发起人都要再取连接；原
    # 来持着建单那条连接再去取，连接池紧时会互等）。legacy（没组织数据 / 总闸关 / 永不下放类）时不碰库。
    from poc_pharma.shared import approval_chain as _ac
    planned = await _ac.plan_for(eid, uid, op, agent, measure, task=task, reason=reason)
    async with get_connection() as conn:
        existing = await conn.fetchval(
            "SELECT ticket_id FROM approval_requests "
            "WHERE chat_id=$1 AND task_text=$2 AND status='PENDING' LIMIT 1",
            chat_id, task,
        )
        if existing:
            return int(existing)
        # ON CONFLICT 吃掉并发竞态（uq_approval_pending 唯一索引兜底）：撞上别人刚插的 → 取现有单
        ticket = await conn.fetchval(
            "INSERT INTO approval_requests(chat_id, agent, task_text, reason, requester, enterprise_id, requester_uid) "
            "VALUES($1,$2,$3,$4,$5,$6,$7) "
            "ON CONFLICT (chat_id, md5(task_text)) WHERE status='PENDING' DO NOTHING "
            "RETURNING ticket_id",
            chat_id, agent, task, reason[:200], op[:120], eid, uid,
        )
        fresh = ticket is not None  # 真新建才通知（复用/竞态单不重复打扰老板）
        if fresh and payload is not None:
            import json as _json
            await conn.execute("UPDATE approval_requests SET payload=$2::jsonb WHERE ticket_id=$1",
                               int(ticket), _json.dumps(payload, ensure_ascii=False, default=str))
        route = None
        if fresh:   # 组织架构：按上级逐级走（链路已在取连接前算好·legacy 时这里不碰库）
            route = planned
            if route:
                try:
                    await _ac.write_route(conn, int(ticket), route, measure)
                except Exception as exc:  # noqa: BLE001 - 写不进审批链 = 单子保持只老板批（最严的那条路）
                    print(f"[approval-gate] 写审批链失败(按只老板批): {type(exc).__name__}")
                    route = None
            if route is None and measure is not None:
                # 组织架构：只老板批的单也记下能比的数（老板的代批人按代批额度比·永不下放的红线类照旧只老板）。不带 measure 的单（风控
                # 关键词 / 金额线、没设额度时的改价……）一句都不多跑；记不上 = 当没有数字（只会更严）
                try:
                    import json as _json2
                    await conn.execute(SQL_MEASURE_SET, int(ticket), _json2.dumps(measure, ensure_ascii=False))
                except Exception:  # noqa: BLE001
                    pass
        if ticket is None:
            ticket = await conn.fetchval(
                "SELECT ticket_id FROM approval_requests "
                "WHERE chat_id=$1 AND task_text=$2 AND status='PENDING' LIMIT 1",
                chat_id, task,
            )
    log_decision("approval_submitted", ticket=int(ticket), agent=agent, reason=reason[:60])
    if fresh:
        await _bump_rev(eid)   # 新单即刻可见（多端）
        await _note_ticket_lang(int(ticket), agent)   # E9-2：英 / 马发起人 → 记下建单语种（回执按它·中文一句库都不多跑）
    first_uid = route["steps"][0]["approver_uid"] if route else None
    if route:
        from poc_pharma.shared import approval_chain as _ac2
        from poc_pharma.shared import org_route as _orr
        _ROUTE_NOTE.set(_orr.name_of(_orr.snap_for(eid), first_uid))
        await _ac2.after_submit({"ticket_id": int(ticket), "chat_id": chat_id, "agent": agent, "task_text": task,
                                 "reason": reason, "requester": op, "requester_uid": uid,
                                 "enterprise_id": eid, "route_mode": "chain", "assignee_uid": first_uid,
                                 "measure": measure}, route)
    # 建单即喊人——原来单子建完只能等老板主动跑 CLI 查，会烂在 PENDING。组织架构：按上级走的单第一级不是老板 → 不喊老板（
    # after_submit 已通知那位上级），走到老板层时再喊。
    if fresh and first_uid is None:
        try:
            from poc_pharma.shared.ops_notify import notify_oncall
            hint = await decide_hint(int(ticket), eid=eid)

            # 老板可见通知**绝不出现命令行**（老板看不懂）——只给人话入口；来源写显示名不写内部代号；「在飞书/企业微信里回」只写客户
            # 真接通了的渠道。给审批人的通知按这张单的语种（英 / 马 → approval_lang.approver_new；中文那句一字不变）
            from poc_pharma.shared import approval_lang as _aln
            lang_n = "zh" if agent in STRUCTURED_AGENTS else _aln.notify_lang({"task_text": task})
            await notify_oncall(
                _aln.approver_new(int(ticket), agent_label(agent), reason, task, hint, lang_n) if lang_n in _aln.LOCAL
                else f"📋 新审批单 #{int(ticket)}｜{agent_label(agent)}｜{reason[:60]}\n"
                f"内容：{task[:120]}\n"
                f"处理：Lucia「经营概览 → 待我审批」一键批准/驳回" + (f"；{hint}。" if hint else "。"),
                eid=eid,   # 多租户下通知按企业分桶（单租户等价不传）
            )
        except Exception:  # noqa: BLE001 - 通知失败不影响建单
            pass
        # 组织架构：老板正把审批交给代批人 → 代批人也收一条（没有代批 → 一句库都不查、什么都不发）
        await _notify_boss_delegates(int(ticket), chat_id, agent, task, reason, op, uid, eid, measure)
    return int(ticket)


async def _note_ticket_lang(ticket: int, agent: str) -> None:
    """建单那一轮用户原话是英 / 马 → 单子 payload 记 lang（批准 / 驳回后的回执、老板那一句按它出对方语言）。为什么要记：单子
    原话可能是 Nova 改写过的中文派工句、或报价 / 合同额度闸拼的中文任务句，从原话判不出发起人的语言。中文 / 判不出 /
    结构化单（价格页 / 发布 / 账户 / 对外发送 / 开放接口·各自通知）→ 什么都不做（与改前一样）。绝不抛。"""
    try:
        if str(agent or "") in STRUCTURED_AGENTS:
            return
        from poc_pharma.shared import approval_lang
        lang = approval_lang.turn_lang_for_ticket()
        if lang:
            await _mark_payload(int(ticket), {"lang": lang})
    except Exception:  # noqa: BLE001
        pass


async def _notify_boss_delegates(ticket: int, chat_id: str, agent: str, task: str, reason: str, op: str,
                                 uid: int | None, eid: int | None, measure: dict | None = None) -> None:
    """老板的代批人也收一条——只在他**真能处理**这张单时（_notify_delegate_of 按单核：永不下放类 / 红线类 / 老板层没数字的单 /
    超出代批额度 / 他就是发起人 → 不发；原来只老板批的新单全文——含删除账户申请、毛利红线单——一律发给代批人）。"""
    try:
        from poc_pharma.shared import delegation
        if not delegation.boss_delegates(eid):
            return
        from poc_pharma.shared import approval_chain as _acd
        from poc_pharma.shared import approval_lang as _aln
        text_d = (f"📋 新审批单 #{ticket}｜{agent_label(agent)}｜{reason[:60]}\n内容：{task[:120]}\n"
                  "处理：Lucia「审批中心 → 待我审批」批准 / 驳回（代批额度以内）。")
        lang_d = "zh" if agent in STRUCTURED_AGENTS else _aln.notify_lang({"task_text": task})
        if lang_d in _aln.LOCAL:   # 按这张单的语种（中文一字不变）
            text_d = _aln.approver_new(int(ticket), agent_label(agent), reason, task, "", lang_d, kind="delegate")
        with _aln.lang_scope(lang_d):
            text_d = await _acd._scrub(text_d)
        await _acd._notify_delegate_of(
            {"ticket_id": ticket, "chat_id": chat_id, "agent": agent, "task_text": task, "reason": reason,
             "requester": op, "requester_uid": uid, "enterprise_id": eid, "route_mode": "legacy",
             "assignee_uid": None, "measure": measure, "_lang": lang_d}, None, text_d)
    except Exception:  # noqa: BLE001
        pass


async def uid_of_open_id(open_id: str) -> int | None:
    """飞书 open_id → 网页账号 user_id（批复的老板是谁·老板那一句结果只给他）。查不到/出错 → None（回落全企业通知）。"""
    if not open_id or os.getenv("APPROVAL_GATE", "1") == "0":
        return None
    try:
        async with get_connection() as conn:
            v = await conn.fetchval("SELECT user_id FROM app_users WHERE feishu_open_id=$1 AND status='active' "
                                    "ORDER BY user_id LIMIT 1", open_id)
        return int(v) if v else None
    except Exception:  # noqa: BLE001
        return None


async def _eid_of_uid(uid: int | None) -> int | None:
    """网页账号 → 所属企业（多租户下会话键认不出企业时的最后一条路）。查不到/出错 → None。"""
    if not uid:
        return None
    try:
        async with get_connection() as conn:
            v = await conn.fetchval("SELECT enterprise_id FROM app_users WHERE user_id=$1", int(uid))
        return int(v) if v else None
    except Exception:  # noqa: BLE001
        return None


# 要走审批的话至少得说出一个具体的东西——数字/金额/比例/几个点，或产品、客户编号。
_CONCRETE_RE = re.compile(
    r"[0-9０-９]|[¥￥$＄%％]"
    r"|(?<!一)(?:[二两三四五六七八九十百千万]|[一二两三四五六七八九十百千万]{2,})\s*(?:点|成)"   # 「便宜一点」不算具体
    r"|[一二两三四五六七八九十百千万]+\s*(?:个点|万|千|元|块|台|箱|件|盒|支|瓶|单|折|天|日|周|个月|月|年|期)"
    r"|[PpCc]\d{3,}|账期|先发货|后补|赊|预付|定金")
VAGUE_HINT = "要走审批的话，请先说清楚是哪一单、哪个客户、什么条件（比如折扣多少、返点几个点、金额多少），我整理好再提交老板审批。"
READONLY_HINT = "当前是只读身份，不能发起审批；如需办理，请先在中控台拿认领码绑定本人账号后再说。"


def _stranger_readonly() -> bool:
    """海外通道陌生人的只读身份（见 rbac.is_stranger_readonly）。判不了 → False（不改原有行为）。"""
    try:
        from poc_pharma.shared import rbac
        return rbac.is_stranger_readonly()
    except Exception:  # noqa: BLE001
        return False


def is_concrete(task: str) -> bool:
    """这句话里有没有可审批的具体内容（数字/金额/比例/账期/产品或客户编号/条款词）。客户名、产品名另由`_names_known_entity`
    查库认（#7：「给康泰连锁的维C泡腾片特批一下」没有数字但对象是清楚的）。"""
    return bool(_CONCRETE_RE.search(task or ""))


async def _names_known_entity(task: str) -> bool:
    """话里出现本企业的客户名或产品名（≥2 字）→ 对象清楚。查不了库 → 当清楚（宁可多建一张单，不让正当请求卡死）。"""
    t = task or ""
    if not t:
        return False
    try:
        from poc_pharma.db.db_client import _resolve_eid
        from poc_pharma.shared.tenant import tenant_and
        eid = await _resolve_eid(None)
        async with get_connection() as conn:
            p1: list = [t]
            f1 = tenant_and(eid, p1)
            hit = await conn.fetchval(
                "SELECT 1 FROM customers WHERE char_length(customer_name) >= 2 "
                f"AND strpos($1, customer_name) > 0{f1} LIMIT 1", *p1)
            if hit:
                return True
            p2: list = [t]
            f2 = tenant_and(eid, p2)
            hit = await conn.fetchval(
                "SELECT 1 FROM products WHERE char_length(product_name) >= 2 "
                f"AND strpos($1, product_name) > 0{f2} LIMIT 1", *p2)
            return bool(hit)
    except Exception:  # noqa: BLE001
        return True


# ── 拦截回复按语种（英文客户批）──────────────────────────────────────────────────────
# 原来英文提问收到的是「英文一句 + 中文原因 + 已自动提交审批单 #N，老板批准后我再继续办…」——后两句整句中文。
# 现在按本轮用户原话的语种（approval_turn_note.lang：同事入口登记的原话优先，没有就看 task；判不出 = 中文）：
# 中文一字不变（原来的每一行原样）；英文 / 马来语只出对方语言——已知的风控原因句逐句翻，认不出的审批类原因给一句通用说明
# （绝不把中文原因夹在英文里）。**风控判定、建单与单子上存的中文原因一字不动**（risk_control.py 零改动·只读它的原句当键）。
_CJK_RE = re.compile(r"[㐀-鿿]")
_LOCAL_REASON_GENERIC = {
    "en": "This involves a large amount or special terms, so it needs the owner's approval before I continue.",
    "ms": "Perkara ini melibatkan amaun besar atau terma khas, jadi ia perlu kelulusan pemilik sebelum saya teruskan.",
}
_LOCAL_REASON_SEMANTIC = {
    "en": "This looks like a sensitive request (a large amount, special terms or a rebate), so it needs the "
          "owner's approval before I continue.",
    "ms": "Ini kelihatan seperti permintaan sensitif (amaun besar, terma khas atau rebat), jadi ia perlu kelulusan "
          "pemilik sebelum saya teruskan.",
}
_LOCAL_REASON_RX = {
    "en": "This needs a compliance check first: for controlled or sensitive products we have to verify the relevant "
          "qualifications, and once that passes a staff member will quote through the compliance process. If your "
          "organisation is qualified, send me the documents and I'll follow up right away.",
    "ms": "Perkara ini perlu melalui semakan pematuhan dahulu: untuk produk terkawal atau sensitif, kelayakan berkaitan "
          "perlu disahkan, dan selepas lulus kakitangan kami akan memberi sebut harga melalui proses pematuhan. Jika "
          "organisasi anda layak, hantar dokumen kepada saya dan saya akan susuli segera.",
}
_LOCAL_REASON_AMOUNT = {
    "en": "The amount is about ¥{amount}, which reaches the large-amount approval line (¥{line}), so it needs the "
          "owner's approval before I continue.",
    "ms": "Amaun ini kira-kira ¥{amount}, mencapai had kelulusan amaun besar (¥{line}), jadi ia perlu kelulusan "
          "pemilik sebelum saya teruskan.",
}
_AMOUNT_REASON_RE = re.compile(r"^金额约 ¥([\d,]+(?:\.\d+)?)，达到大额审批线（¥([\d,]+(?:\.\d+)?)），须经老板审批后再执行。$")
# 风控原因句的原文（只读·认不到就用这几份字面量）
_RX_REASON_ZH = ("这个得先走合规核验哈～受管制/敏感品类按规矩要先核验您的相应资质，"
                 "核验通过后由人工走合规流程报价。具备资质的机构把证件发我，我马上帮您跟进～")
_BIG_REASON_ZH = "涉及大额/特殊条款，须经老板审批后再执行。"
_SEMANTIC_REASON_ZH = "涉及大额/特殊条款/返点等敏感操作（语义判定），须经老板审批后再执行。"
LOCAL_TEXT = {
    "ticket": {
        "en": "I've submitted approval #{t} automatically. I'll continue as soon as the owner approves it — just quote "
              "this number if you want to chase it up.",
        "ms": "Saya telah menghantar permohonan kelulusan #{t} secara automatik. Saya akan teruskan sebaik sahaja pemilik "
              "meluluskannya — sebut nombor ini jika mahu bertanya susulan.",
    },
    "ticket_chain": {
        "en": "I've submitted approval #{t} automatically. It goes to {first} first (approval goes level by level, with "
              "the owner giving final sign-off); I'll continue once it's approved — just quote this number if you want "
              "to chase it up.",
        "ms": "Saya telah menghantar permohonan kelulusan #{t} secara automatik. Ia dihantar kepada {first} dahulu "
              "(kelulusan berperingkat, pemilik memberi kelulusan muktamad); saya akan teruskan sebaik sahaja ia "
              "diluluskan — sebut nombor ini jika mahu bertanya susulan.",
    },
    "vague": {
        "en": "To go through approval, please tell me first which order, which customer and what terms (for example the "
              "discount, how many rebate points, the amount), and I'll put it together and submit it for the owner's "
              "approval.",
        "ms": "Untuk melalui proses kelulusan, sila beritahu saya dahulu pesanan yang mana, pelanggan yang mana dan apa "
              "syaratnya (contohnya diskaun berapa, rebat berapa mata, amaun berapa), kemudian saya akan susun dan "
              "hantar untuk kelulusan pemilik.",
    },
    "readonly": {
        "en": "You're using a read-only identity, so I can't submit an approval request. To go ahead, get a claim code "
              "from the dashboard and bind your own account first, then ask again.",
        "ms": "Anda sedang menggunakan identiti baca sahaja, jadi saya tidak boleh menghantar permohonan kelulusan. "
              "Untuk meneruskan, dapatkan kod tuntutan daripada papan pemuka dan ikat akaun anda sendiri dahulu, "
              "kemudian cuba lagi.",
    },
    "no_enterprise": {
        "en": "This needs the owner's approval, but the system can't tell which company you belong to, so I can't "
              "submit an approval request. Please sign in to Lucia with your company account, or bind your account "
              "first, then send this again.",
        "ms": "Perkara ini perlu kelulusan pemilik, tetapi sistem tidak dapat mengenal pasti syarikat anda, jadi saya "
              "tidak boleh menghantar permohonan kelulusan. Sila log masuk ke Lucia dengan akaun syarikat anda, atau "
              "ikat akaun anda dahulu, kemudian hantar sekali lagi.",
    },
}


def reply_lang(task: str = "") -> str:
    """固定回复用哪种语言（zh / en / ms）：本轮用户原话优先，没有就看 task；判不出 → zh（与改前一样）。永不抛。"""
    try:
        from poc_pharma.shared import approval_turn_note
        return approval_turn_note.lang(task)
    except Exception:  # noqa: BLE001
        return "zh"


def local_text(key: str, lang: str, **kw: Any) -> str:
    """LOCAL_TEXT 里那一句（en / ms）；没有这一语种 → 空串（调用方走中文原句）。"""
    s = LOCAL_TEXT.get(key, {}).get(lang, "")
    return s.format(**kw) if s and kw else s


def _known_reasons() -> dict[str, dict[str, str]]:
    rx, big, sem = _RX_REASON_ZH, _BIG_REASON_ZH, _SEMANTIC_REASON_ZH
    try:
        from poc_pharma.shared import risk_control
        rx, big = str(risk_control.RISK_RULES[0][1]), str(risk_control.RISK_RULES[1][1])
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import judge_slots
        sem = str(judge_slots._RISK_REASON)
    except Exception:  # noqa: BLE001
        pass
    return {rx: _LOCAL_REASON_RX, big: _LOCAL_REASON_GENERIC, sem: _LOCAL_REASON_SEMANTIC}


def local_reason(reason: str, lang: str) -> str:
    """拦截原因按语种：zh（或认不出的语种）→ 原样；en / ms → 只出对方语言一句：已知原因句逐句翻（金额线带原数字）；
    认不出的审批类原因 → 通用说明；认不出的非审批类 → 原因里对方语言的那一行（没有就原样）。纯函数·永不抛。"""
    try:
        if lang not in ("en", "ms"):
            return reason
        lines = [ln.strip() for ln in str(reason or "").splitlines() if ln.strip()]
        known = _known_reasons()
        for ln in lines:
            if not _CJK_RE.search(ln):
                continue
            hit = known.get(ln)
            if hit:
                return hit[lang]
            m = _AMOUNT_REASON_RE.match(ln)
            if m:
                return _LOCAL_REASON_AMOUNT[lang].format(amount=m.group(1), line=m.group(2))
        if _APPROVAL_MARKER in str(reason or ""):
            return _LOCAL_REASON_GENERIC[lang]
        plain = [ln for ln in lines if not _CJK_RE.search(ln)]
        return plain[0] if plain else reason
    except Exception:  # noqa: BLE001
        return reason


def _local_reply(reason: str, lang: str, tail_key: str = "", **kw: Any) -> str:
    """英 / 马的整句：对方语言的原因 + （有就带）对方语言的下一步说明。"""
    head = local_reason(reason, lang)
    tail = local_text(tail_key, lang, **kw) if tail_key else ""
    return f"{head}\n{tail}" if tail else head


async def attach_approval_ticket(reason: str, *, agent: str, task: str, chat_id: str = "") -> str:
    """拦截回复增强：审批类拦截 → 建单并附工单号；非审批类/建单失败 → 原样返回。

    放在 4 Agent 的 risk_check 拦截点之后调用。绝不抛、绝不改变"拦截"这个判定。英文 / 马来语提问 → 整段只出对方语言（
    见 local_reason / LOCAL_TEXT）；中文提问逐字节不变。
    """
    lang = reply_lang(task)
    if lang in ("en", "ms"):
        return await _attach_local(reason, agent=agent, task=task, chat_id=chat_id, lang=lang)
    if _APPROVAL_MARKER not in reason:
        return reason
    if os.getenv("APPROVAL_GATE", "1") == "0":  # 单测/显式关闭 → 旁路
        return reason
    if _stranger_readonly():
        # 海外通道陌生人（只读身份）原来也能建审批单——老板收到一堆陌生人发起的单。判定照旧是拦（不执行），只是不落单。
        log_decision("approval_skipped_readonly", agent=agent)
        return f"{reason}\n{READONLY_HINT}"
    if not chat_id:
        # 没有来源会话的单是死单——批准后续办查不到路（no-route）、也没人可回执，老板批了等于白批、经办人永远办不成。不落单，只
        # 回拦截话术（判定仍是拦）。
        log_decision("approval_skipped_no_chat", agent=agent, reason=reason[:60])
        return reason
    if not is_concrete(task) and not await _names_known_entity(task):
        # 「这单走特批吧」没有客户/产品/数字——建单后老板批了个空，续办时同事只能反问「哪一单」。说不清的不落单：判定仍是拦（这
        # 句话照样不执行），先请对方说清楚，说清楚了再走审批。
        log_decision("approval_skipped_vague", agent=agent, task=task[:60])
        return f"{reason}\n{VAGUE_HINT}"
    try:
        _ROUTE_NOTE.set("")
        ticket = await submit(chat_id, agent, task, reason)
        first = _ROUTE_NOTE.get()
        if first:   # 组织架构：按上级逐级走的单（同句复用的旧单 / 只老板批的单照原话）
            return (f"{reason}\n已自动提交审批单 #{ticket}，先交给{first}审批（逐级审批，最后由老板终审），"
                    "批准后我再继续办；催办时报这个单号就行。")
        return f"{reason}\n已自动提交审批单 #{ticket}，老板批准后我再继续办；催办时报这个单号就行。"
    except NoEnterpriseError:
        return f"{reason}\n{NO_ENTERPRISE_HINT}"
    except Exception as exc:
        print(f"[approval-gate] 建审批单失败(不影响拦截): {type(exc).__name__}: {exc}")
        return reason


async def _attach_local(reason: str, *, agent: str, task: str, chat_id: str, lang: str) -> str:
    """attach_approval_ticket 的英 / 马分支：判定、留痕、建单（submit 收的仍是含中文原句的 reason·老板看中文）与中文分支
    一步一步相同，只有回给经办人的文字换成对方语言。"""
    if _APPROVAL_MARKER not in reason:
        return local_reason(reason, lang)
    if os.getenv("APPROVAL_GATE", "1") == "0":  # 单测/显式关闭 → 旁路
        return local_reason(reason, lang)
    if _stranger_readonly():
        log_decision("approval_skipped_readonly", agent=agent)
        return _local_reply(reason, lang, "readonly")
    if not chat_id:
        log_decision("approval_skipped_no_chat", agent=agent, reason=reason[:60])
        return local_reason(reason, lang)
    if not is_concrete(task) and not await _names_known_entity(task):
        log_decision("approval_skipped_vague", agent=agent, task=task[:60])
        return _local_reply(reason, lang, "vague")
    try:
        _ROUTE_NOTE.set("")
        ticket = await submit(chat_id, agent, task, reason)
        first = _ROUTE_NOTE.get()
        if first:   # E9-1：第一级审批人名字含汉字 → 英 / 马里写「your manager / pengurus anda」（拉丁字母名字照写）
            from poc_pharma.shared.approval_lang import step_who
            return _local_reply(reason, lang, "ticket_chain", t=ticket, first=step_who(first, lang, step=1))
        return _local_reply(reason, lang, "ticket", t=ticket)
    except NoEnterpriseError:
        return _local_reply(reason, lang, "no_enterprise")
    except Exception as exc:
        print(f"[approval-gate] 建审批单失败(不影响拦截): {type(exc).__name__}: {exc}")
        return local_reason(reason, lang)


def _turn_note(row: dict) -> None:
    """核销放行成功 → 记进本轮的「审批已通过」说明（approval_turn_note·contextvar·只这一轮）。只是给同事看的一句话，放行判定
    在调用方手里一字不变。永不抛。"""
    try:
        from poc_pharma.shared import approval_turn_note
        approval_turn_note.mark(row)
    except Exception:  # noqa: BLE001
        pass


SQL_APPROVED_PEEK = ("SELECT ticket_id, task_text, decided_by FROM approval_requests WHERE chat_id=$1 "
                     "AND status='APPROVED' AND decided_at > NOW() - interval '7 days' ORDER BY decided_at DESC LIMIT 10")


async def approved_row(chat_id: str, task: str) -> dict | None:
    """只读（E1-1·续办那一轮入口先认出来）：本会话 7 天内有没有老板批过「这句话」、还没核销的单 → 那张单
    {ticket_id, task_text, decided_by}；没有 / 单测旁路 / 任何异常 → None。挑法与 consume_approved 一样：先找一字不差的，
    再找最近一张同句（_same_sentence）。**不核销、不开放行窗**——放不放行照旧只认 consume_approved。"""
    if os.getenv("APPROVAL_GATE", "1") == "0" or not chat_id or not (task or "").strip():
        return None
    try:
        task_n = (task or "").replace("\x00", "")[:2000]
        async with get_connection() as conn:
            rows = await conn.fetch(SQL_APPROVED_PEEK, chat_id)
        best = None
        for r0 in rows or []:
            if (r0["task_text"] or "") == task_n:
                return dict(r0)
            if best is None and _same_sentence(r0["task_text"] or "", task_n):
                best = r0
        return dict(best) if best is not None else None
    except Exception:  # noqa: BLE001
        return None


async def consume_approved(chat_id: str, task: str) -> dict | None:
    """已批准 → 放行一次。命中返回单据 dict，未命中/任何异常 → None（维持拦截）。

    原闭环是死循环：老板批准后话术叫经办人「原请求再发一遍」，但 risk_check 不认审批状态——
    重发再拦、旧单已批不去重 → 又建一张新单，大额业务永远办不成。本函数放在各拦截点的
    「拦」之前调用：同会话找 7 天内 APPROVED 单，同文/高相似 → 核销成 CONSUMED 并放行。

    三条纪律：
    - **绝不改变 risk_check 判定本身**——只有老板真批过的单才放，且核销后只此一次
      （第三遍重发=重新走审批，防一张单变永久通行证）。
    - 核销成功后开一个 10 分钟放行窗（Redis·按会话）：同一次执行链路里的下游二次风控不把已批准的活拦回去；窗口过期即失
      效。**窗只对刚批的那句话有效**（原来命中窗就放、不看 task——飞书群全体共用一个会话，批一张单等于给整群开 10 分钟
      免审通道）。
    - 同句判定只认归一化同文或 ≥0.9（`_same_sentence`·原来 0.55 会把「华东 3 个点」批的单核销给「华北 8 个点」）；相似
      但不是同一件事 → 不核销（调用方会新建单）。
    - fail-closed：DB/Redis 任何异常 → None（当没批处理=宁严勿松），绝不抛。
    """
    if os.getenv("APPROVAL_GATE", "1") == "0":   # 单测旁路（与 attach 同口径）
        return None
    # 放行窗键只绑会话（chat_id）、值只存单号；「同句」判定（_same_sentence）已改结构等价（T-07）。
    # 改法是 ① 窗值由 str(ticket_id) 改存JSON {ticket_id, requester, eid}（_grace_ticket 兼容纯数字旧值）；② grace_matches
    # / _ticket_matches 多收一个operator 参数，与单子 requester（submit 时已落库）比对，不等=窗对此人不开；③ 五个消费点把
    # get_operator() 传进来。私聊 / dash 会话发起人与会话一一对应，群会话才有「别人借窗」的面。
    grace_key = f"approval:grace:{chat_id or ''}"
    try:   # 放行窗命中且是刚批的那句话 → 直接过（不再核销新单）；窗开着但不是那句 → 继续走 DB 核销
        tid = await _grace_ticket(chat_id or "")
        text = await _ticket_text(tid) if tid else None
        if text is not None and _same_sentence(text, task):
            # 带上那张单的原文：调用方要派工的话只能派老板批过的原文，不是本次这句（哪怕同句）
            return {"ticket_id": tid, "grace": True, "task_text": text}
    except Exception:  # noqa: BLE001 - Redis/DB 不可用 → 没有放行窗，走 DB 判定
        pass
    try:
        await _ensure_schema()
        task_n = (task or "").replace("\x00", "")[:2000]
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT * FROM approval_requests WHERE chat_id=$1 AND status='APPROVED' "
                "AND decided_at > NOW() - interval '7 days' "
                "ORDER BY decided_at DESC LIMIT 10", chat_id or "")
        best = None
        for r0 in rows:
            if (r0["task_text"] or "") == task_n:
                best = r0
                break
            if best is None and _same_sentence(r0["task_text"] or "", task_n):
                best = r0   # 最近的一张同句单（经办人重敲措辞略有出入也认；换一件事不认）
        if best is None:
            return None
        async with get_connection() as conn:
            row = await conn.fetchrow(
                "UPDATE approval_requests SET status='CONSUMED' "
                "WHERE ticket_id=$1 AND status='APPROVED' RETURNING *", best["ticket_id"])
        if row is None:
            return None   # 并发下被别处核销 → 维持拦截
        log_decision("approval_consumed", ticket=int(row["ticket_id"]))
        _turn_note(dict(row))   # 本轮给同事一行「审批已通过」（只这一轮·不放行任何东西）
        if chat_id:   # 空会话不开窗（没会话的窗谁都读不到·也别留一把悬空的钥匙）
            try:
                from poc_pharma.shared.webauth import _get_redis
                r = await _get_redis()
                await r.set(grace_key, str(int(row["ticket_id"])), ex=600)
            except Exception:  # noqa: BLE001 - 放行窗开不了只影响链路下游二次检查，主放行已成立
                pass
        return dict(row)
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-gate] 核销查询失败(维持拦截): {type(exc).__name__}")
        return None


_PENDING_CAP = 500   # 待批单一次最多拉这么多（正常企业远到不了；防异常数据把列表撑爆）


async def list_requests(status: str | None = "PENDING", eid: int | None = None) -> list[dict]:
    """查审批单（approval_admin CLI / Dashboard 用）。status=None → 全部待批 + 最近 100 张已决（按单号倒序）。

    企业隔离：多租户下传 eid → 只回本企业单（+历史无归属 NULL 单也给本企业·单租户回填后本就是自己的）；eid=None（单租
    户/CLI）→ 不过滤（本库即本企业）。三种查询（某一状态 / 待批半 / 已决半）都从同一个 cols 起头，测试单（is_test）一
    律不出。"""
    await _ensure_schema()
    from poc_pharma.shared import tenant
    multi = await tenant.is_multi_tenant()
    if multi and eid is None:
        return []   # 多租户无法归属(legacy token)→fail-closed空，绝不返回全部企业(同KB口径)
    cols = ("SELECT ticket_id, chat_id, agent, task_text, reason, status, requester, decided_by, comment, created_at, "
            "decided_at, reminded_at, enterprise_id, route_mode, assignee_uid, requester_uid, measure "
            "FROM approval_requests WHERE NOT COALESCE(is_test, FALSE)")
    ent = " AND enterprise_id=$1" if multi else ""
    args: list = [eid] if multi else []
    async with get_connection() as conn:
        if status:
            n, cap = len(args) + 1, (_PENDING_CAP if status == "PENDING" else 100)
            rows = await conn.fetch(f"{cols}{ent} AND status=${n} ORDER BY ticket_id DESC LIMIT {cap}", *args, status)
        else:
            # 原来按单号倒序只取 100 条——单子一多，较早的待批单就从 2.0 首页待批卡和通知面板的批 / 驳按钮里消失（列表里找不到 = 不
            # 显示按钮）。现在 = 全部待批（上限 _PENDING_CAP）+ 最近 100 张已决。
            rows = await conn.fetch(
                f"({cols}{ent} AND status='PENDING' ORDER BY ticket_id DESC LIMIT {_PENDING_CAP}) UNION ALL "
                f"({cols}{ent} AND status<>'PENDING' ORDER BY ticket_id DESC LIMIT 100) "
                "ORDER BY ticket_id DESC", *args)
    return [_boss_view(decode_row(dict(r))) for r in rows]


def _boss_view(row: dict) -> dict:
    """老单（改前建的英 / 马提问单）的原因里还有两行：给老板看的清单 / 详情一律只出中文那一行。"""
    if "reason" in row:
        row["reason"] = boss_reason(row.get("reason"))
    return row


# ── 批准后自动续办────────────────────────
# 原闭环：老板批准 → 回执叫经办人「把原请求再发一遍」→ 重发时 consume_approved 核销放行。
# 老板视角这是多余的一步。现改为：批准即由系统替经办人把原请求重发给拦截它的那位 Agent，
# 走的仍是同一条核销链（同会话·同文→CONSUMED），**风控判定与核销纪律一字不动**；
# 续办成功=该单状态变 CONSUMED（以库为准，不信回复文本）；没成（服务不在/再次被拦）→ 回退旧话术。
_ASK_URLS = {
    "orchestrator": os.getenv("ORCHESTRATOR_URL", "http://orchestrator:8000/ask"),
    "sales": os.getenv("SALES_URL", "http://sales:8000/ask"),
    "client": os.getenv("CLIENT_URL", "http://client:8000/ask"),
    "cockpit": os.getenv("COCKPIT_URL", "http://cockpit:8000/ask"),
    "secretary": os.getenv("SECRETARY_URL", "http://secretary:8000/ask"),
}
# 原 150 秒比 Nova 最坏耗时（派工+专员各自工具循环）还短——超时后回执叫人「再发一遍」，而那边其实还在办 → 重发=重复执行。
# 现在不少于 200 秒（env 只能往上调），超时后隔一会儿再查一次单子再定回执。env 往上调也要有顶——补偿巡检把「开始续办超过
# 30 分钟还没结果」当成被重启打断、会再补办一次；续办自己要是等得比这还久，巡检就会在它还在办的时候再办一遍。超时 ≤25
# 分钟 + 复查 ≤2 分钟 < 30 分钟。
_RESUME_TIMEOUT_MIN = 200.0
_RESUME_TIMEOUT_MAX = 1500.0
_RECHECK_MAX = 120.0
_STALE_RESUME_MIN = 30   # 与 sweep_unresumed 的 SQL「interval '30 minutes'」同一个数（测试锁两者关系）


def _resume_timeout_from_env() -> float:
    try:
        v = float(os.getenv("APPROVAL_RESUME_TIMEOUT_S", "300") or 300)
    except ValueError:
        v = 300.0
    return min(_RESUME_TIMEOUT_MAX, max(_RESUME_TIMEOUT_MIN, v))


_RESUME_TIMEOUT = _resume_timeout_from_env()


def _recheck_delay() -> float:
    try:
        return min(_RECHECK_MAX, max(0.0, float(os.getenv("APPROVAL_RESUME_RECHECK_S", "45"))))
    except ValueError:
        return 45.0


def autoresume_on() -> bool:
    from poc_pharma.shared.runtime_flags import is_on
    return is_on("FF_APPROVAL_AUTORESUME", default=True)


async def _ask_agent(url: str, message: str, chat_id: str, operator: str = "",
                     web_uid: str = "") -> tuple[str, list[dict]]:
    """把原请求以经办人身份重发给 Agent（内部 /ask·与 Dashboard 派工同契约）。失败抛。

    原来只发 message+chat_id → 续办那一轮是无主体的系统调用——RBAC 全放、积分闸不查、底价裁剪不裁、留痕名空。现在带
    operator=发起单的经办人（表里本就存着 requester）：审批只豁免「这句话要不要批」这一道，角色/计费/留痕照经办人本人
    算。没绑飞书的网页员工 operator 为空——再带上建单时记下的网页身份 web_uid（与网页对话同契约）。"""
    import httpx

    from poc_pharma.shared import internal_auth
    payload: dict = {"message": message, "chat_id": chat_id}
    if operator:
        payload["operator"] = operator
    if web_uid:
        payload["web_uid"] = str(web_uid)
    async with httpx.AsyncClient(timeout=_RESUME_TIMEOUT, headers=await internal_auth.headers()) as c:   # T-09
        r = await c.post(url, json=payload)
        r.raise_for_status()
        data = r.json()
    # 产出物（报价单/合同 PDF 等）随 /ask 的 attachments 回来——原来只取 reply，文件直接丢了
    atts = [a for a in ((data or {}).get("attachments") or []) if isinstance(a, dict)]
    return str((data or {}).get("reply") or ""), atts


# ── 「同一句话」= 结构等价───────────────────────────────
# 原来只看整句相似度 ≥0.9：改价「¥32.00 → ¥3.00」相似 0.991、换产品 P00001→P00002 0.964、返点 3→9 个点 0.968、50 万→500
# 万 0.984——老板批一次，10 分钟放行窗 / 7 天 APPROVED 单内同会话换个数字就当已批。长句上「只对那句」形同虚设。现在先抽
# **关键字段**逐一比对（顺序与个数都要一样），任一不等=不同句；关键字段全等了，其余文本再按 ≥0.9 相似认重敲：引号 / 书
# 名号 / 括号里的名字（产品、客户）· 大写字母+数字的编号（P00001 / ORD-1 / C123，任何拉丁串都算）·日期（11月2日）· 金额
# / 数量 / 百分比（¥32.00 → 32 与 32.00 同值、3% / 3 个点 / 8 折）·中文数词（三十万 / 五个点）· 相对时间词（本月 / 下周
# / 长期…）· 风控命中词（返点 / 回扣 / 特批…）。标点与空格差异不算（去掉后再比）。阈值 0.9 本身不动（锁）。
_KEY_FIELD_RE = None   # 懒编译（见 _key_fields）
_RELATIVE_TIME_WORDS = ("今天", "明天", "后天", "今晚", "本周", "下周", "本月", "下月", "月底", "年底", "季度",
                        "长期", "永久", "立即", "马上", "本季", "全年")
# 风控词表兜底（正常从 risk_control.RISK_RULES 现读；导入失败也不至于漏掉这几个承重词）
_RISK_WORDS_FALLBACK = ("处方药", "处方", "管制", "麻醉", "大额", "特批", "特殊渠道", "返点", "回扣")


def _risk_words() -> tuple[str, ...]:
    try:
        from poc_pharma.shared import risk_control
        words: list[str] = []
        for kws, _reason in risk_control.RISK_RULES:
            words.extend(str(k) for k in kws)
        words.extend(str(w) for w in getattr(risk_control, "_AMOUNT_ACTION_WORDS", ()))
        return tuple(dict.fromkeys(w for w in words if w)) or _RISK_WORDS_FALLBACK
    except Exception:  # noqa: BLE001
        return _RISK_WORDS_FALLBACK


def _key_re():
    global _KEY_FIELD_RE
    if _KEY_FIELD_RE is None:
        import re
        words = sorted(set(_risk_words()) | set(_RELATIVE_TIME_WORDS), key=len, reverse=True)
        units = r"(?:万|千|百|亿|个点|%|％|元|块|折|成|美元|欧元|k|K|w|W)"
        _KEY_FIELD_RE = re.compile(
            r"(?P<q>「[^」]{1,80}」|『[^』]{1,80}』|“[^”]{1,80}”|\"[^\"]{1,80}\"|《[^》]{1,80}》|（[^）]{1,80}）|\([^)]{1,80}\))"
            r"|(?P<d>\d{4}[-/.年]\s?\d{1,2}(?:[-/.月]\s?\d{1,2}日?)?|\d{1,2}月\d{1,2}日?)"
            r"|(?P<i>[A-Za-z][A-Za-z0-9_\-]*)"
            r"|(?P<n>(?:[¥￥$€]\s?)?\d[\d,]*(?:\.\d+)?\s?" + units + r"?)"
            r"|(?P<c>[零一二三四五六七八九十百千万亿两]+(?:万|千|百|亿|个点|元|块|折|成|点))"
            r"|(?P<w>" + "|".join(re.escape(w) for w in words) + ")"
        )
    return _KEY_FIELD_RE


def _norm_num(s: str) -> str:
    """¥32.00 → ¥32、1,000 元 → 1000元、3 % → 3%：同值同串，不同值必不同串。"""
    import re
    s = s.replace(",", "").replace(" ", "")
    m = re.match(r"([¥￥$€]?)(\d+(?:\.\d+)?)(.*)$", s)
    if not m:
        return s
    cur, num, unit = m.groups()
    try:
        v = float(num)
        num = str(int(v)) if v == int(v) else repr(v)
    except ValueError:
        pass
    return cur + num + unit.replace("％", "%")


def _key_fields(text: str) -> tuple[str, ...]:
    """按出现顺序抽关键字段（带类别前缀·归一化）。顺序与个数都参与比对。"""
    import re
    import unicodedata
    t = unicodedata.normalize("NFKC", text)
    out: list[str] = []
    for m in _key_re().finditer(t):
        kind = m.lastgroup or ""
        v = m.group(0)
        if kind == "q":
            v = re.sub(r"\s+", "", v[1:-1])
        elif kind == "d":
            v = re.sub(r"\s+", "", v).replace("年", "-").replace("月", "-").replace("日", "")
            v = re.sub(r"[/.]", "-", v)
            v = "-".join(p.lstrip("0") or "0" for p in v.split("-"))
        elif kind == "n":
            v = _norm_num(v)
        out.append(f"{kind}:{v}")
    return tuple(out)


def _residual(text: str) -> str:
    """去掉关键字段、空白与标点后的「其余文本」（NFKC 归一）。"""
    import unicodedata
    t = unicodedata.normalize("NFKC", text)
    t = _key_re().sub("", t)
    return "".join(ch for ch in t if not ch.isspace() and not unicodedata.category(ch).startswith("P"))


def _is_cjk(ch: str) -> bool:
    return "一" <= ch <= "鿿" or "㐀" <= ch <= "䶿" or "豈" <= ch <= "﫿"


# 原来容「单个汉字的增删」——「不含税」↔「含税」、「含运费」↔「不含运费」、「张三」↔「张三丰」、「华康连锁」↔「华康泰连
# 锁」全被认成同一句（批了 A 的单被 B 核销）。现在增删的汉字只许是虚词：
_FILLER_CJK = frozenset("的地得了吧呢啊呀哦噢嗯哈嘛么啦喔哟咯呗吗个请")
# 否定词：增删一个就把意思翻过来——一律算不同句（本就不在虚词里，单列是为了说清楚并锁测试）
_NEGATION_CJK = frozenset("不无非未没免别勿莫否毋甭")
# 「个」紧跟在数词后是量词：「三个月」≠「三月」——这时不算虚词
_NUMERAL_CJK = frozenset("零一二两三四五六七八九十百千万亿几半")


def _filler_only(seg: str, ctx: str, start: int) -> bool:
    """增删的这一段（ctx[start:start+len(seg)]）里的汉字是不是全是虚词。非汉字（符号等）不在这里判。"""
    for k, ch in enumerate(seg):
        if not _is_cjk(ch):
            continue
        if ch in _NEGATION_CJK or ch not in _FILLER_CJK:
            return False
        if ch == "个":
            prev = ctx[start + k - 1] if start + k >= 1 else ""
            if prev in _NUMERAL_CJK or prev.isdigit():
                return False
    return True


def _cjk_changed(ra: str, rb: str) -> bool:
    """其余文本里是不是改了中文内容（换名字·复查 增删否定词 / 名字里多一个字）。

    按差异块看（中间只隔不到 2 个相同字符的差异并成一块，防「华康→康泰」被对齐成删一字+加一字）：
    一块里两边各有汉字（=替换了字）→ 不同句；只有一边有 → 增删的汉字必须全是虚词（的 / 了 / 吧 / 呢 / 啊 / 个…），
    出现否定词（不 / 无 / 非 / 未 / 没 / 免 / 别…）或任何别的字 → 不同句。"""
    import difflib
    ops = [op for op in difflib.SequenceMatcher(None, ra, rb, autojunk=False).get_opcodes() if op[0] != "equal"]
    blocks: list[list[tuple[str, int, int, int, int]]] = []
    end_i = end_j = -10
    for op in ops:
        _tag, i1, i2, j1, j2 = op
        if blocks and i1 - end_i < 2 and j1 - end_j < 2:
            blocks[-1].append(op)
        else:
            blocks.append([op])
        end_i, end_j = i2, j2
    for blk in blocks:
        removed = [(i1, ra[i1:i2]) for _t, i1, i2, _j1, _j2 in blk if i2 > i1]
        added = [(j1, rb[j1:j2]) for _t, _i1, _i2, j1, j2 in blk if j2 > j1]
        if any(_is_cjk(ch) for _p, seg in removed for ch in seg) and \
                any(_is_cjk(ch) for _p, seg in added for ch in seg):
            return True     # 替换了汉字（换人 / 换品 / 换名字）
        if not all(_filler_only(seg, ra, p) for p, seg in removed):
            return True
        if not all(_filler_only(seg, rb, p) for p, seg in added):
            return True
    return False


def _same_sentence(a: str, b: str) -> bool:
    """续办重发的是原句；经办人改措辞重敲也认（关键字段全等 + 其余文本 ≥0.9），换数字 / 换品 / 换人 / 换日期不认；其余文本里
    换了中文名字（替换了汉字）、增删了虚词以外的汉字（含否定词「不 / 无 / 免…」）也不认。"""
    import difflib
    a0 = (a or "").replace("\x00", "").strip()[:2000]
    b0 = (b or "").replace("\x00", "").strip()[:2000]
    if not a0 or not b0:
        return False
    if a0 == b0:
        return True
    if _key_fields(a0) != _key_fields(b0):
        return False            # 任一关键字段不等（含个数 / 顺序）= 不是同一件事
    ra, rb = _residual(a0), _residual(b0)
    if ra == rb:
        return True             # 只差标点 / 空格
    if not ra or not rb:
        return False
    if _cjk_changed(ra, rb):
        return False            # 换了客户名 / 人名 / 品名（没加引号的中文名字不在关键字段里）
    return difflib.SequenceMatcher(None, ra, rb).ratio() >= 0.9


async def _grace_ticket(chat_id: str) -> int:
    """本会话放行窗里记的单号；没窗/坏值 → 0。Redis 异常直接抛（调用方决定 fail-closed 口径）。"""
    if not chat_id:
        return 0
    from poc_pharma.shared.webauth import _get_redis
    r = await _get_redis()
    raw = await r.get(f"approval:grace:{chat_id}")
    if not raw:
        return 0
    tid = int(raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw))
    return tid if tid > 0 else 0


async def _ticket_text(tid: int) -> str | None:
    """单号对应的原话；查不到单 → None。DB 异常直接抛。"""
    async with get_connection() as conn:
        row = await conn.fetchrow("SELECT task_text FROM approval_requests WHERE ticket_id=$1", int(tid))
    return str(row["task_text"] or "") if row else None


async def _ticket_matches(tid: int, task: str) -> bool:
    """单号对应的原话是不是 task 这句（同句 ≥0.9）。查不到单 → False。DB 异常直接抛。"""
    text = await _ticket_text(tid)
    return text is not None and _same_sentence(text, task)


async def grace_matches(chat_id: str, task: str) -> bool:
    """放行窗是否对**这句话**开着：窗里记的是刚核销的单号 → 取那张单的原话对比。

    （两路独立命中）：改价工具与毛利闸原来只看「本会话有放行窗」就直接过——任一张单被批后 10 分钟内，同会话里任何人、任
    何另一件改价/低毛利都零审批入库。现在窗只对同一句话有效。consume_approved 自己也走同一判定（五个风控拦截点随之只认
    同句）。fail-closed：Redis/DB 任何异常 → False（当没窗）。"""
    if not chat_id:
        return False
    try:
        tid = await _grace_ticket(chat_id)
        return bool(tid) and await _ticket_matches(tid, task)
    except Exception:  # noqa: BLE001
        return False


async def close_grace(chat_id: str, ticket: int) -> None:
    """放行窗里记的正是这张单 → 关掉（改价执行前重算发现条件变了、这张单作废时用：免得窗还开着，挡住老板后来批的那张新单
    被核销）。窗里是别的单 / 没窗 / 出错 → 什么都不做。"""
    if not chat_id or not ticket:
        return
    try:
        if await _grace_ticket(chat_id) == int(ticket):
            from poc_pharma.shared.webauth import _get_redis
            r = await _get_redis()
            await r.delete(f"approval:grace:{chat_id}")
    except Exception:  # noqa: BLE001
        pass


async def needs_price_recheck(ticket_id: int) -> bool:
    """这张已放行（已批准 / 已核销）的单是不是「带额度数字、由非老板（上级 / 代批人）批的」。

    这种单执行前要按**此刻**的价格把幅度重算一遍：建单到执行之间出厂价 / 正常价可能变了，改完可能已低于出厂价——
    价格红线只认老板本人，上级的额度批不了。老板批的 / 没有额度数字的单 → False（照原来直接办）。
    查不了 → True（宁严：调用方重算，算得出照常办，算不出才改建只老板能批的单）。"""
    if not ticket_id:
        return False
    try:
        from poc_pharma.shared import approval_chain, quota_items
        from poc_pharma.shared.org_policy import jsonb_dict
        async with get_connection() as conn:
            row = await conn.fetchrow(SQL_MEASURE_OF, int(ticket_id))
            if row is None:
                return False
            m = jsonb_dict(row["measure"]) if row["measure"] is not None else None
            if not m or str(m.get("item") or "") not in quota_items.WIRED or m.get("value") is None:
                return False
            st = await conn.fetchrow(approval_chain.SQL_DECIDED_STEP, int(ticket_id))
        return bool(st and st["acting_uid"] is not None and str(st["role"] or "") != "boss")
    except Exception:  # noqa: BLE001
        return True


# 只能在专属预览里「批准」的单（对外发布要先看到成片/正文再确认）。驳回不受限（哪里都能驳）；通用审批台 / 飞书「批准 N」
# / 命令行碰到这类单 → 提示去预览、不批。
# 这是硬边界——执行前 publish_approval 还要核对单子上记着老板在预览里确认的指纹（previewed_hash），任何绕开预览批准的单
# （回滚到旧版用旧审批台批的、命令行批的）都不会自动发。
PREVIEW_ONLY_AGENTS = {"content_pub": "这是对外发布单，请到「内容中心」打开预览，看过成片和正文后再点「确认发布」。"}
# 查不到单子类型（数据库暂时不可用等）时一律不批（fail-closed）——宁可让老板稍后再点一次
LOOKUP_FAILED = "暂时查不到这张审批单的类型，为安全起见先不批准，请稍后再试"


async def agent_of(ticket_id: int, eid: int | None = None) -> str | None:
    """审批单是哪类（agent 字段）。没有这张单 / 不属于本企业 → ""；**查询出错 → None**（调用方必须拒批·fail-closed）。
    多租户下传 eid → 只认本企业的单（与 decide 同口径·不跨企业暴露别家单的类型）。"""
    try:
        await _ensure_schema()
        from poc_pharma.shared import tenant
        multi = await tenant.is_multi_tenant()
        sql, args = "SELECT agent FROM approval_requests WHERE ticket_id=$1", [int(ticket_id)]
        if multi:
            if eid is None:
                return ""     # 多租户无法归属：当没有这张单（decide 同样会拒）
            sql += " AND enterprise_id=$2"
            args.append(int(eid))
        async with get_connection() as conn:
            row = await conn.fetchrow(sql, *args)
        return str(row["agent"]) if row else ""
    except Exception:  # noqa: BLE001
        return None


async def _status_of(ticket_id: int) -> str:
    async with get_connection() as conn:
        row = await conn.fetchrow("SELECT status FROM approval_requests WHERE ticket_id=$1", ticket_id)
    return str(row["status"]) if row else ""


# ── 续办结果（「已批准」原来混了已办好 / 没执行 / 失败 / 过期）──────────────────────
# 记在单子 payload 里（懒加·不新增列）：resume_state + resume_at + resume_why；续办开始时先记 resume_started_at，补偿巡
# 检据此认「批了却没人接着办」的单（主服务重启丢了进行中的续办）。done=已办好（单子被核销）·started=已开始办（请求已发
# 出、等回复超时，复查时单子已被核销——那边多半还在办·别叫人重发）·unknown=结果未知（同事那边出错返回 / 半路断线 / 回复
# 解析不了时单子已被核销，或续办后查单子状态时库抖动——可能办了一半，也可能没办成·回执请经办人先确认，不叫人直接重发）·
# not_run=未执行（开关关 / 没路由 / Agent 回了话却没核销·需重发）·failed=执行失败（单子没被核销=风控那一步都没过去=确定
# 没办·可以重发）· expired=已过期（7 天核销期已过）·again=还要再批一次（续办时同事那边又提交了新的待批单——例如上级 / 代
# 批人批的原话单，改价 / 报价工具层还要按自己的规则再审一次·回执如实写新单号与原因，不再写「已继续办」配「已提交审批单
# #N」）
RESUME_STATES = ("done", "started", "unknown", "not_run", "failed", "expired", "again")
_CONSUME_DAYS = 7     # consume_approved 只认 7 天内批的单——过了这个期限再发也不会放行
_LIMIT_WEB = 600      # 回执放得下的字数（网页通知中心 / 飞书等聊天渠道）——超了写明全文在哪，绝不悄悄截断
_LIMIT_IM = 1500
_FULL_TEXT_NOTE = "……（内容较长，全文见 Lucia 对话）"
# 续办的结果存在哪（「已开始办」「结果未知」时如实告诉人去哪看）：每一轮对话都进历史会话；
# 网页里历史会话在「行为监控」页（只有老板能打开）——经办人自己最直接的办法是回原来的对话问一句。
_HISTORY_WHERE = "网页「行为监控 → 历史会话」"


def _now_iso() -> str:
    from datetime import UTC, datetime
    return datetime.now(UTC).isoformat(timespec="seconds")


async def _mark_payload(ticket: int, fields: dict) -> bool:
    """往单子 payload 里并入续办记录。单测旁路（APPROVAL_GATE=0）/ 写不进 → False，绝不抛。"""
    if not ticket or os.getenv("APPROVAL_GATE", "1") == "0":
        return False
    try:
        import json as _json
        async with get_connection() as conn:
            await conn.execute(
                "UPDATE approval_requests SET payload = COALESCE(payload, '{}'::jsonb) || $2::jsonb "
                "WHERE ticket_id=$1", int(ticket), _json.dumps(fields, ensure_ascii=False, default=str))
        return True
    except Exception:  # noqa: BLE001
        return False


def _reach_kind(exc: BaseException) -> str:
    """续办请求失败时那边可能办到哪了：
    ""=请求根本没送到（连不上）· "timeout"=送到了、没等到回复（那边多半还在办）·
    "dropped"=送到了、半路断了（同事容器重启 / 连接被掐）· "error"=那边出错返回（HTTP 4xx / 5xx）·
    "other"=别的意外（回复解析不了等·请求多半已经办完）。除了 "" 都要再查一次单子再定回执，别叫人重发造成重复执行。"""
    try:
        import httpx
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
            return ""
        if isinstance(exc, httpx.TimeoutException):
            return "timeout"
        if isinstance(exc, httpx.HTTPStatusError):
            return "error"
        if isinstance(exc, httpx.TransportError):
            return "dropped"
    except Exception:  # noqa: BLE001
        pass
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return "dropped"
    if isinstance(exc, ConnectionError):
        return ""            # 连接被拒等：请求没送到
    return "other"


async def _resume_once(row: dict, t: int, out: dict) -> None:
    agent = str(row.get("agent") or "")
    url = _ASK_URLS.get("orchestrator" if agent in ("", "nova") else agent, "")
    chat_id = str(row.get("chat_id") or "")
    task = str(row.get("task_text") or "").strip()
    if not (url and chat_id and task and t):
        out["why"] = "no-route"
        return
    operator = str(row.get("requester") or "")
    uid = requester_uid_of(row)
    if not operator and not uid and chat_id.startswith("relay:"):
        out["why"] = "no-identity"   # 转达链丢了发起人身份：绝不拿系统身份去办（权限全放、底价不裁）
        return
    await _mark_payload(t, {"resume_started_at": _now_iso()})
    kw: dict = {"operator": operator}
    if uid:
        kw["web_uid"] = str(uid)
    mark = await _ticket_mark()   # 续办前的最大单号：续办途中同事那边新提交的待批单都在它之后（回执据此如实写「还要再批一次」）
    out["_sent"] = True   # 从这里起请求可能已经到了同事那边：之后再出意外=说不清办没办（不是「没办」）
    try:
        res = await _ask_agent(url, task, chat_id, **kw)
    except Exception as exc:  # noqa: BLE001
        out["why"], out["state"] = type(exc).__name__, "failed"
        kind = _reach_kind(exc)
        if not kind:
            return            # 请求根本没送到：确定没办（failed·可以重发）
        if kind == "timeout":
            await asyncio.sleep(_recheck_delay())   # 那边多半还在办：隔一会儿再查单子
        try:
            st = await _status_of(t)
        except Exception:  # noqa: BLE001
            out["state"] = "unknown"   # 查不到单子状态 = 说不清办没办——绝不叫人直接重发
            return
        if st == "APPROVED":
            return            # 没被核销 = 风控那一步都没过去 = 确定没办（failed·可以重发）
        # 已核销：只有「请求已发出、只是等回复超时」才算「已开始办」（那边多半还在办）；
        # 出错返回 / 半路断线 / 回复解析不了时已核销 = 可能办了一半 → 结果未知
        out["state"] = "started" if (st == "CONSUMED" and kind == "timeout") else "unknown"
        return
    reply, atts = (res if isinstance(res, tuple) else (str(res), []))
    out["reply"] = reply
    out["attachments"] = atts
    try:
        status = await _status_of(t)
    except Exception as exc:  # noqa: BLE001 - 同事回了话、却查不到单子状态：结果未知（不是失败·别叫人重发）
        out["state"], out["why"] = "unknown", f"status-check:{type(exc).__name__}"
        return
    out["resumed"] = (status == "CONSUMED")
    out["state"] = "done" if out["resumed"] else "not_run"
    if not out["resumed"]:
        out["why"] = f"status={status or '?'}"
    # 续办途中同事那边又提交了待批单（工具层按自己的规则还要再审一次）→ 不是「已办好」，是「还要再批一次」
    again = await _pending_after(chat_id, t, mark, reply)
    if again:
        out["state"], out["again"] = "again", again


SQL_TICKET_MARK = "SELECT COALESCE(MAX(ticket_id), 0) FROM approval_requests"
SQL_PENDING_AFTER = ("SELECT ticket_id, reason FROM approval_requests WHERE chat_id=$1 AND status='PENDING' "
                     "AND ticket_id <> $2 AND (ticket_id > $3 OR ticket_id = ANY($4::int[])) ORDER BY ticket_id LIMIT 5")
_TICKET_REF = re.compile(r"#(\d{1,9})")
_NO_MARK = 2147483647


async def _ticket_mark() -> int | None:
    """此刻库里最大的单号；查不了 / 单测旁路 → None（之后只按回复里点到的单号认）。绝不抛。"""
    if os.getenv("APPROVAL_GATE", "1") == "0":
        return None
    try:
        async with get_connection() as conn:
            return int(await conn.fetchval(SQL_TICKET_MARK) or 0)
    except Exception:  # noqa: BLE001
        return None


async def _pending_after(chat_id: str, t: int, mark: int | None, reply: str) -> list[dict]:
    """续办途中同一会话里新提交的待批单（单号在 mark 之后），以及回复里点到的、此刻仍待批的同会话单。
    [{"ticket_id", "reason"}]（最多 5 张）；没有 / 查不了 / 单测旁路 → []。绝不抛。"""
    if not chat_id or os.getenv("APPROVAL_GATE", "1") == "0":
        return []
    refs = sorted({int(x) for x in _TICKET_REF.findall(str(reply or "")) if int(x) != int(t)})[:10]
    if mark is None and not refs:
        return []
    try:
        async with get_connection() as conn:
            rows = await conn.fetch(SQL_PENDING_AFTER, chat_id, int(t), int(_NO_MARK if mark is None else mark), refs)
        return [{"ticket_id": int(r["ticket_id"]), "reason": str(r["reason"] or "")} for r in rows or []]
    except Exception:  # noqa: BLE001
        return []


async def resume_after_approval(row: dict) -> dict:
    """返回 {"resumed", "reply", "why", "attachments", "state"}（state 见 RESUME_STATES）。绝不抛。
    续办以经办人身份（requester + 网页账号 requester_uid）重发原句；结果同时记进单子 payload。"""
    out: dict = {"resumed": False, "reply": "", "why": "", "attachments": [], "state": "not_run"}
    t = int(row.get("ticket_id") or 0)
    try:
        if not autoresume_on():
            out["why"] = "off"
        else:
            await _resume_once(row, t, out)
    except Exception as exc:  # noqa: BLE001 续办失败不影响批复本身
        # 请求发出之前出的意外 = 没办（failed）；发出之后（_resume_once 已兜住请求本身的异常）= 说不清（unknown）
        out["why"], out["state"] = type(exc).__name__, ("unknown" if out.get("_sent") else "failed")
    out.pop("_sent", None)
    try:
        log_decision("approval_autoresume", ticket=t, resumed=out["resumed"], state=out["state"],
                     why=str(out["why"])[:40])
    except Exception:  # noqa: BLE001
        pass
    if t:
        await _mark_payload(t, {"resume_state": out["state"], "resume_at": _now_iso(),
                                "resume_why": str(out["why"])[:60]})
    await _hub_note_resume(row, out)
    return out


async def _worklog_resume(row: dict, out: dict) -> None:
    """批准后自动接着办 → 记一笔 AI 工作日志（只有单号与结果·不记原话）。没跑 / 关着 → 不记。绝不抛。"""
    if out.get("state") == "not_run" or out.get("why") == "off":
        return
    try:
        from poc_pharma.shared import ai_worklog
        t = int(row.get("ticket_id") or 0)
        await ai_worklog.record(row.get("enterprise_id"), "approval_autoresume", actor=str(row.get("agent") or "system"),
                                actor_uid=requester_uid_of(row), owner_uid=requester_uid_of(row),
                                summary=f"审批单 #{t} 批准后自动接着办", why="审批已通过",
                                basis="平台规则：批准即替经办人继续办", ok=bool(out.get("resumed")),
                                result=str(out.get("state") or "")[:40])
    except Exception:  # noqa: BLE001
        pass


async def _hub_note_resume(row: dict, out: dict) -> None:
    """对话中枢会话里批准后自动续办成了 → 结果也记进那个对话的完整记录（对话连续性）：续办不经 /ask，原来下一轮用户问「改好了
    吗」，接话的同事看不到。只记办成的（resumed）；绝不抛。"""
    await _worklog_resume(row, out)   # 续办结果也进 AI 工作日志（resume_after_approval 本身有哈希锁·挂在这里）
    await _chat_inbox_resume(row, out)   # 续办那一轮回到原会话（对话中枢前端拉云同步时并进去）
    try:
        if not out.get("resumed") or not str(out.get("reply") or "").strip():
            return
        from poc_pharma.shared import hub_transcript as _ht
        p = _ht.parse(str(row.get("chat_id") or ""))
        if p is None or not _ht.enabled():
            return
        task = str(row.get("task_text") or "").strip()
        await _ht.record_turn(eid=p[0], uid=p[1], conv=p[2],
                              user_text=f"（审批单 #{int(row.get('ticket_id') or 0)} 批准后，系统按原请求自动续办）{task}",
                              reply=str(out["reply"]), speakers=str(row.get("agent") or ""))
    except Exception:  # noqa: BLE001
        pass


async def _chat_inbox_resume(row: dict, out: dict) -> None:
    """E7-3（英文客户批）：对话中枢会话里批准后自动续办成了 → 这一轮（回复 + 文件引用 + 「审批单 #N 批准后自动续办」）给发起
    人本人在原会话记一条「待并入」（shared/chat_inbox）；前端拉云同步时并进那个会话（不刷新 / 刷新后都看得到）。原来只
    进服务端对话记录与通知，原会话里看不到。只记办成的；删过的会话不记；绝不抛。"""
    try:
        from poc_pharma.shared import chat_inbox
        await chat_inbox.add_resume(row, out)
    except Exception:  # noqa: BLE001
        pass


# ── 续办产出的文件：渠道里给不到的暂存 7 天────────────────────────────────────────
# 原来网页单的回执叫人「把原话再发一遍就能直接拿到文件」——重发=整件事再跑一遍（报价 / 合同 / 改价台账再记一笔，
# 而且原单已核销，别的会话里重发还会再要一次审批）。现在：飞书 / 企业微信 / 海外通道先按渠道直接发文件；
# 网页单与渠道发不出去的文件，暂存在缓存库里 7 天，经办人（网页账号）与本企业老板在网页通知里点「下载文件」拿。
_FILES_KEY = "approval:files:"
_FILES_TTL = 7 * 86400
# 一张单最多暂存这么多（报价单 / 合同一般几百 KB）。原来 10MB——客户机缓存库 400MB 封顶且按「快过期先淘汰」，几十张带
# PPT / 图片的单整份 base64 存 7 天，会把登录会话、限流、审批放行窗这些小键挤掉。
_FILES_MAX_DEFAULT = 2 * 1024 * 1024
FILES_TOO_BIG_NOTE = "文件较大没能暂存，请在对话里让同事重新生成"


def _files_max_bytes() -> int:
    try:
        return max(0, int(os.getenv("APPROVAL_FILES_MAX_BYTES", "") or _FILES_MAX_DEFAULT))
    except ValueError:
        return _FILES_MAX_DEFAULT


def _att_name(a: dict) -> str:
    return str(a.get("name") or "文件").replace("/", "_").replace("\n", " ")[:120]


def _pick_files(atts: list[dict]) -> tuple[list[dict], list[str]]:
    """按单张总上限挑能暂存的文件 → (能存的, 太大没能存的文件名)。本来就没带内容（too_large）的也算太大。"""
    files: list[dict] = []
    big: list[str] = []
    total, cap = 0, _files_max_bytes()
    for a in (atts or [])[:6]:
        if not isinstance(a, dict):
            continue
        if a.get("too_large") or not a.get("b64"):
            if a.get("too_large"):
                big.append(_att_name(a))
            continue
        b64 = str(a["b64"])
        size = len(b64) * 3 // 4
        if total + size > cap:
            big.append(_att_name(a))
            continue
        files.append({"name": _att_name(a), "mime": str(a.get("mime") or "application/octet-stream")[:100],
                      "b64": b64})
        total += size
    return files, big


def oversize_names(atts: list[dict]) -> list[str]:
    """这批文件里因为太大不会暂存的那几份（回执里如实说明用）。"""
    return _pick_files(atts)[1]


async def stash_files(row: dict, atts: list[dict], uid: int | None = None) -> list[str]:
    """暂存这张单续办产出的文件（7 天·只给经办人本人与本企业老板下载）。返回存下的文件名（超过单张总上限
    APPROVAL_FILES_MAX_BYTES·默认 2MB 的不存）。uid=经办人的网页账号（不传 → 按单子认；认不出也照样存——
    下载接口对本企业老板放行，老板可以下载后转交）。没有可存的 / 存不进 → []。绝不抛。"""
    t = int(row.get("ticket_id") or 0)
    files, _big = _pick_files(atts)
    if not t or not files:
        return []
    try:
        import json as _json

        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        uid = uid or requester_uid_of(row)
        await r.set(_FILES_KEY + str(t), _json.dumps(
            {"uid": int(uid) if uid else None, "eid": row.get("enterprise_id"), "files": files},
            ensure_ascii=False, default=str), ex=_FILES_TTL)
        return [f["name"] for f in files]
    except Exception:  # noqa: BLE001
        return []


async def stashed_files(ticket: int) -> dict | None:
    """暂存的文件（下载接口用）：{"uid", "eid", "files": [{name, mime, b64}]}；没有 / 过期 / 读不了 → None。"""
    try:
        import json as _json

        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        raw = await r.get(_FILES_KEY + str(int(ticket)))
        if not raw:
            return None
        d = _json.loads(raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw))
        return d if isinstance(d, dict) and isinstance(d.get("files"), list) else None
    except Exception:  # noqa: BLE001
        return None


def _files_line(saved: list[str], names: list[str], big: list[str] | None = None, lang: str = "zh") -> str:
    """回执里关于文件的那一句（网页通知中心）：存下了 → 在这条通知上点「下载文件」；没存下 → 如实说，不叫人重发原话。
    big=因为太大没暂存的文件名（oversize_names·如实写「文件较大没能暂存，请在对话里让同事重新生成」）；
    其余没存下的 = 系统暂时存不进。lang（E9-2）：英 / 马发起人 → 对方语言（approval_lang.files_line）；中文一字不变。"""
    if lang in ("en", "ms"):
        from poc_pharma.shared import approval_lang
        return approval_lang.files_line(saved, names, big, lang)
    head = f"📎 生成了 {len(names)} 份文件（{'、'.join(names)}）"
    miss = [n for n in names if n not in saved]
    big_names = [n for n in miss if n in (big or [])]
    big_part = f"「{'」「'.join(big_names)}」{FILES_TOO_BIG_NOTE}" if big_names else ""
    if saved:
        s = f"{head}——在这条通知上点「下载文件」就能拿到（保留 7 天）"
        if big_part:
            s += f"；{big_part}"
        other = [n for n in miss if n not in big_names]
        if other:
            s += f"；「{'」「'.join(other)}」系统暂时没能保存"
        return s + "。"
    if big_names and len(big_names) == len(miss):
        return f"{head}，{big_part}。"
    s = f"{head}，但没能保存到通知中心（系统暂时存不进）。需要的话请找老板商量是否重新办一次"
    return s + (f"；其中{big_part}。" if big_part else "。")


async def _send_attachments(persona: str, target: str, atts: list[dict], rtype: str = "chat_id") -> list[dict]:
    """把 /ask 带回的 base64 产出物落临时文件、以 persona 身份发到飞书会话（rtype=open_id 时发私信）。
    返回没发出去的那几份（太大没内容的也算）。绝不抛。"""
    import base64
    import os as _os
    import tempfile
    try:
        from poc_pharma.feishu.group_post import send_file_as_persona
    except Exception:  # noqa: BLE001
        return list(atts)
    failed: list[dict] = []
    for a in atts[:6]:
        name = _att_name(a)
        b64 = a.get("b64")
        if not b64 or a.get("too_large"):
            failed.append(a)
            continue
        path = ""
        ok = False
        try:
            fd, path = tempfile.mkstemp(suffix="_" + _os.path.basename(name))
            with _os.fdopen(fd, "wb") as fh:
                fh.write(base64.b64decode(str(b64)))
            if rtype == "chat_id":
                ok = bool(await send_file_as_persona(persona, target, path, name))
            else:
                ok = bool(await send_file_as_persona(persona, target, path, name, receive_id_type=rtype))
        except Exception:  # noqa: BLE001
            ok = False
        finally:
            if path:
                try:
                    _os.remove(path)
                except OSError:
                    pass
        if not ok:
            failed.append(a)
    return failed


async def has_approved(chat_id: str, task: str) -> bool:
    """只读：本会话 7 天内有没有老板批过「这句话」（不核销）。续办那轮要先知道自己是续办，才能跳过「复述确认」护栏（否则批了
    也办不成）。fail-closed：异常 → False。"""
    if os.getenv("APPROVAL_GATE", "1") == "0" or not chat_id:
        return False
    try:
        task_n = (task or "").replace("\x00", "")[:2000]
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT task_text FROM approval_requests WHERE chat_id=$1 AND status='APPROVED' "
                "AND decided_at > NOW() - interval '7 days' ORDER BY decided_at DESC LIMIT 10", chat_id)
        return any(_same_sentence(str(r0["task_text"] or ""), task_n) for r0 in rows)
    except Exception:  # noqa: BLE001
        return False


def clip_reply(text: str, limit: int) -> str:
    """回执里放不下全文：截到句子边界并写明全文在哪（原来直接 [:600] / [:1500] 悄悄截断）。"""
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    k = max(cut.rfind(x) for x in ("\n", "。", "！", "？", "；"))
    if k >= limit // 2:
        cut = cut[:k + 1]
    return cut.rstrip() + "\n" + _FULL_TEXT_NOTE


def _state_of(res: dict | None) -> str:
    r = res or {}
    return str(r.get("state") or ("done" if r.get("resumed") else "not_run"))


# ── 老板自己发起、没有经办人渠道可回的单──────────────────────────────────────────────
# 经 WorkBuddy 转达（relay:workbuddy-secretary…）、秘书接入会话（workbuddy-secretary:…）、Esther 转达会话键过长时的
# 哈希尾（relay:h…·转达只替老板办）、长期目标续跑（dash:{eid}:goal:…·目标是老板设的）——批完回执原来无处可投，
# 老板反而收到语义不对的「结果没能送达经办人，请当面告知」。现在回执直接给老板，按「这单是你自己发起的」写。
_RELAY_HASH = re.compile(r"^relay:h[0-9a-f]{24}$")
_GOAL_CHAT = re.compile(r"^dash:\d+:goal:")


def own_source(chat_id: str) -> str:
    """这张单是不是老板自己（经秘书 / 长期目标）发起的：是 → 回执里那句来源说明；不是 → ""。"""
    c = str(chat_id or "")
    base = c[len("relay:"):] if c.startswith("relay:") else c
    if base.startswith("workbuddy-secretary") or base.startswith("secretary-relay"):
        return "这单是你经 WorkBuddy 秘书发起的，结果直接发给你。"
    if _GOAL_CHAT.match(base):
        return "这单是长期目标在推进时发起的，目标是老板设的，结果直接发给你。"
    if _RELAY_HASH.match(c):
        return "这单是你经 Esther 转达发起的，结果直接发给你。"
    return ""


def receipt_text(row: dict, *, approved: bool, by: str, res: dict | None, limit: int, own: str = "",
                 loc: dict | None = None) -> str:
    """回执（按续办结果写，不在批完后一律说「接着办了」）。own=老板自己发起的单的来源说明（回执给老板本人）。组织架构（措辞修
    正）：上级（非老板）终审批准 / 驳回的单（decide 返回的单上带 decided_by_approver）写「XX 已批准 / XX 已驳回」，老
    板批的照旧「老板已批准（签名：XX）」。loc={"lang": en/ms, "kind": 批准人是谁} → 整段对方语言（
    approval_lang.receipt·分支一一对应）；不传 / 中文 → 下面原来那段，一字不变。"""
    if loc and loc.get("lang") in ("en", "ms"):
        from poc_pharma.shared import approval_lang
        return approval_lang.receipt(row, approved=approved, by=by, res=res, limit=limit, own=own, loc=loc)
    t = int(row.get("ticket_id") or 0)
    who = agent_label(str(row.get("agent") or ""))
    look = (f"到{_HISTORY_WHERE}查看" if own
            else f"回到原来的对话问 {who}「审批单 #{t} 办好了吗」，老板也可在{_HISTORY_WHERE}查看")
    sup = bool(row.get("decided_by_approver"))
    if not approved:
        text = (f"⛔ 审批单 #{t} {by}已驳回。这单先不办了。" if sup
                else f"⛔ 审批单 #{t} 老板已驳回（签名：{by}）。这单先不办了。")
    else:
        head = f"✅ 审批单 #{t} {by}已批准" if sup else f"✅ 审批单 #{t} 老板已批准（签名：{by}）"
        state = _state_of(res)
        reply = str((res or {}).get("reply") or "").strip()
        if state == "done":
            text = f"{head}，{who} 已继续办：\n{clip_reply(reply, limit)}"
        elif state == "again":
            # 续办时同事那边又提交了待批单（工具层按自己的规则还要再审一次）——如实说还要再批一次、单号与原因，不再写「已继续办」配
            # 「已提交审批单 #N」。新单批准后系统照样自动续办（不用再发一遍）。
            more = [x for x in ((res or {}).get("again") or []) if isinstance(x, dict) and x.get("ticket_id")]
            nums = "、".join(f"#{int(x['ticket_id'])}" for x in more) or "新的审批单"
            whys = "；".join(dict.fromkeys(str(x.get("reason") or "").strip() for x in more
                                         if str(x.get("reason") or "").strip()))
            text = (f"{head}，但 {who} 接着办时发现还要再审批一次：已提交审批单 {nums}"
                    + (f"（原因：{whys}）" if whys else "")
                    + f"。{nums} 批准后会自动接着办，不用再发一遍。")
            if reply:
                text += f"\n{who} 这次的回复：\n{clip_reply(reply, limit)}"
        elif state == "started":
            # 原来写「结果会出现在你和 X 的对话里」——飞书 / 企业微信 / 海外通道的结果本来是主服务拿到回复后发出去的，续办等回复超时
            # 后没人再发，那句话不成立。如实说结果存在哪、怎么确认。
            text = (f"{head}，{who} 已经开始办了，只是这次回复得慢、结果没能直接带回来。办完的结果会存进系统的历史会话，"
                    f"想确认可以{look}。这单已经在办，不用再发一遍，免得重复办。")
        elif state == "unknown":
            text = (f"{head}，但续办的结果确认不了——可能没办成，也可能办到了一半。请先{look}，"
                    "确认确实没办再重发；不要直接重发，免得重复办。")
            if reply:
                text += f"\n{who} 的回复：\n{clip_reply(reply, limit)}"
        elif state == "failed":
            text = (f"{head}，但自动续办没成功（这单还没办）。回到原来的对话把原请求再发一遍，这单就继续办"
                    "（批准后 7 天内原样重发不用再审批）。")
        elif reply:
            # 同事没直接办、回了话（多半是追问缺的信息）——原来回执把这段话丢了，只剩一句「再发一遍」
            text = (f"{head}，{who} 这次没有直接办，回复如下：\n{clip_reply(reply, limit)}\n"
                    "要按原内容办，回到原来的对话把原请求再发一遍就会继续办（批准后 7 天内原样重发不用再审批）；"
                    "改了内容就要重新审批。")
        else:
            text = f"{head}。回到原来的对话把原请求再发一遍，这单就继续办（批准后 7 天内原样重发不用再审批）。"
    if own:
        text += f"\n（{own}）"
    c0 = str(row.get("comment") or "").strip()
    if c0:
        text += f"\n{'审批人' if sup else '老板'}备注：{c0[:300]}"
    return text


async def _scrub(text: str) -> str:
    try:   # 回执（含老板备注、Agent 回复）也过价格红线文本侧——非承重双保险
        from poc_pharma.shared.rx_scrub import scrub_text
        return await scrub_text(text)
    except Exception:  # noqa: BLE001
        return text


# 通道名单统一从 im_channels 取（钉钉 / LINE / Zalo / Slack / Teams 发起的单同样把回执送回原通道）
from poc_pharma.shared.im_channels import ALL as _IM_CHANNELS  # noqa: E402
from poc_pharma.shared.im_channels import NAMES as _IM_NAMES  # noqa: E402

_CHANNEL_CN = {**_IM_NAMES, "messenger": "Messenger"}
_PERSONAS = ("orchestrator", "sales", "client", "cockpit", "concierge", "secretary")


async def _bound_persona(open_id: str, default: str = "orchestrator") -> str:
    """这个飞书 open_id 绑定所经的那个机器人（人设名）；查不到 → default。私信必须用 open_id 所属应用的身份。"""
    try:
        from poc_pharma.feishu.group_post import persona_for_app
        from poc_pharma.shared import rbac
        app = rbac.bind_app_of(open_id)
        return await persona_for_app(app, default) if app else default
    except Exception:  # noqa: BLE001
        return default


def _persona_of(agent: str) -> str:
    a = str(agent or "").strip().lower()
    if a in ("", "nova"):
        return "orchestrator"
    return a if a in _PERSONAS else ""


async def _notify_web(text: str, row: dict, *, to_uid: int | None = None, audience: str = "") -> bool:
    """推进网页通知中心（to_uid=只给那个人；不点名 → audience=boss 只给老板）。绝不抛。"""
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        agent = str(row.get("agent") or "") or "orchestrator"
        if to_uid:
            return bool(await notify_secretary(text, from_agent=agent, eid=row.get("enterprise_id"),
                                               to_uid=int(to_uid)))
        return bool(await notify_secretary(text, from_agent=agent, eid=row.get("enterprise_id"),
                                           audience=audience or "boss"))
    except Exception:  # noqa: BLE001
        return False


async def _channel_files_note(row: dict, failed: list[dict], chan: str, by: str) -> str:
    """渠道里没发出去的文件：暂存 7 天 + 给经办人的网页账号推一条带「下载文件」的通知；返回在渠道里补的那句话。文字口径与渠道
    面原来的「文件已经生成，但没能在 X 里发出」一致；拿法改成去通知中心下载（不叫人重发=不重办）。发起人是英 / 马 → 六
    句都按对方语言（approval_lang.channel_note）；中文一字不变。"""
    names = [_att_name(a) for a in failed if isinstance(a, dict)]
    nm = "」「".join(names) or "文件"
    uid = requester_uid_of(row)
    rq = str(row.get("requester") or "").strip()
    if not uid and rq.startswith("ou_"):   # 飞书发起的单只记了 open_id：按绑定关系认回网页账号
        uid = await uid_of_open_id(rq)
    # 认不出经办人的网页账号（没绑 / 只记了渠道身份）也照样暂存——下载接口对本企业老板放行，推给老板下载后转交（原来直接不存，
    # 文件只剩一句「没能转存」）。超过单张总上限的不存，如实说。
    saved = await stash_files(row, failed, uid=uid)
    big = oversize_names(failed)
    big_names = [n for n in names if n in big and n not in saved]
    big_tail = f"（「{'」「'.join(big_names)}」{FILES_TOO_BIG_NOTE}）" if big_names else ""
    from poc_pharma.shared import approval_lang as _al
    lang = await _ticket_lang(row)
    loc = lang in ("en", "ms")
    chan_l = _al.chan_name(chan, lang) if loc else chan
    tail_l = _al.big_tail(big_names, lang) if loc else ""
    if saved:
        t = int(row.get("ticket_id") or 0)
        who = agent_label(str(row.get("agent") or ""))
        head = (f"✅ 审批单 #{t} {by}已批准，{who} 生成的文件没能在{chan}里发出" if row.get("decided_by_approver") and by
                else f"✅ 审批单 #{t} 老板已批准（签名：{by or '老板'}），{who} 生成的文件没能在{chan}里发出")
        if loc:
            kind = (await _al.approver_kind(row, by, authoritative=True) if _al.has_cjk(by)
                    else _al.guess_kind(row, by, authoritative=True))
            head = _al.channel_note("head", lang, t=t, w=_al.who(by, kind, lang), chan=chan_l,
                                    who=who if not _al.has_cjk(who) else ("the AI colleague" if lang == "en"
                                                                          else "rakan sekerja AI"))
        if uid:
            if await _notify_web(await _scrub((_al.channel_note("to_self", lang, head=head) if loc else f"{head}：\n")
                                              + _files_line(saved, names, big, lang=lang)), row, to_uid=uid):
                return await _scrub(_al.channel_note("self_ok", lang, names=names, chan=chan_l, tail=tail_l) if loc else
                                    f"文件「{nm}」已经生成，但没能在{chan}里发出。请打开 Lucia 网页版或桌面端，右上角铃铛"
                                    f"（通知中心）里有这张审批单的文件，点「下载文件」就能拿到（保留 7 天）{big_tail}。")
        elif await _to_bosses(await _scrub((_al.channel_note("to_boss", lang, head=head) if loc else
                                            f"{head}，经办人没有绑定 Lucia 账号，请下载后转交给他：\n")
                                           + _files_line(saved, names, big, lang=lang)), row):
            return await _scrub(_al.channel_note("boss_ok", lang, names=names, chan=chan_l, tail=tail_l) if loc else
                                f"文件「{nm}」已经生成，但没能在{chan}里发出。文件已转存到 Lucia 通知中心（保留 7 天），"
                                f"请找老板下载后转给你；绑定 Lucia 账号后，下次可以自己在通知中心下载{big_tail}。")
    if big_names and len(big_names) == len(names):
        return await _scrub(_al.channel_note("all_big", lang, names=names, chan=chan_l) if loc else
                            f"文件「{nm}」已经生成，但没能在{chan}里发出：{FILES_TOO_BIG_NOTE}。")
    return await _scrub(_al.channel_note("failed", lang, names=names, chan=chan_l, tail=tail_l) if loc else
                        f"文件「{nm}」已经生成，但没能在{chan}里发出，也没能转存到 Lucia 通知中心{big_tail}。"
                        "需要的话请找老板商量是否重新办一次。")


async def _im_target(chat_id: str, uid: object) -> tuple[object, object] | None:
    """海外通道会话 → (适配器, 回信地址)：与 channels.router.send_to_chat 同一份记录、同一个查法（只读·不改通道层）——
    先找「会话 × 本人」（群里发起的单），再找私聊会话的地址；没记过 / 通道没接通 → None。"""
    try:
        import json as _json

        from poc_pharma.channels import base as _cb
        from poc_pharma.channels import router as _cr
        from poc_pharma.shared import field_crypto
        r = await _cb.redis()
        raw = await r.get(_cr._ROUTE_KEY + chat_id + f":u{uid}") if uid else None
        if not raw:
            raw = await r.get(_cr._ROUTE_KEY + chat_id)
        if not raw:
            return None
        d = _json.loads(field_crypto.decrypt(raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)))
        ad = _cr.adapter(str(d.get("ch") or ""))
        if ad is None or not ad.configured():
            return None
        msg = _cb.InboundMessage(channel=str(d["ch"]), account=str(d.get("account") or ""),
                                 sender_id=str(d.get("sender") or ""), conversation_id=str(d.get("conv") or ""),
                                 is_group=bool(d.get("group")))
        return ad, msg
    except Exception:  # noqa: BLE001
        return None


async def _feishu_external(chat_id: str, personas: list[str]) -> bool:
    """飞书会话是不是外部群（有别家公司的人）：main 收到外部成员消息时打过标记，或问飞书「群信息」。
    判不了 → False（照原来贴回会话）。单测旁路（APPROVAL_GATE=0）→ False（不打真接口）。"""
    if os.getenv("APPROVAL_GATE", "1") == "0" or not chat_id.startswith("oc_"):
        return False
    try:
        from poc_pharma.feishu import colleague
        if await colleague.chat_external(chat_id):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.feishu import group_post
        for p in personas:
            info = await group_post.chat_info(p, chat_id)
            if info is not None:
                return bool(info.get("external"))
    except Exception:  # noqa: BLE001
        pass
    return False


async def _deliver_feishu(row: dict, chat_id: str, text: str, atts: list[dict], by: str) -> tuple[bool, str]:
    """飞书：会话所属机器人发（main 收消息时记过）；没记过 → 先试单子所属同事的机器人，再 Nova。文字先发、文件随后；发不出去
    的文件 → 转存 + 在会话里补一句去哪拿。外部群（有别家公司的人）：回执不贴进群里（老板签名 / 备注 / 办理结果都是内部
    信息），改私信经办人。返回 (是否送达, 没送达的原因)。"""
    from poc_pharma.feishu import group_post
    bot = ""
    try:
        from poc_pharma.feishu.colleague import chat_bot
        bot = await chat_bot(chat_id)
    except Exception:  # noqa: BLE001
        bot = ""
    personas = list(dict.fromkeys(p for p in (bot or _persona_of(str(row.get("agent") or "")), "orchestrator") if p))
    if await _feishu_external(chat_id, personas):
        oid = str(row.get("requester") or "").strip()
        if oid.startswith("ou_"):
            for p in dict.fromkeys((await _bound_persona(oid), "orchestrator", *personas)):
                if await group_post.dm_as_persona(p, oid, text):
                    failed = await _send_attachments(p, oid, atts, rtype="open_id") if atts else []
                    if failed:
                        await group_post.dm_as_persona(p, oid, await _channel_files_note(row, failed, "飞书", by))
                    return True, ""
        return False, "external"
    for persona in personas:
        if await group_post.post_as_persona(persona, chat_id, text):
            failed = await _send_attachments(persona, chat_id, atts) if atts else []
            if failed:
                await group_post.post_as_persona(persona, chat_id, await _channel_files_note(row, failed, "飞书", by))
            return True, ""
    return False, ""


async def _deliver(row: dict, text: str, atts: list[dict], by: str = "") -> tuple[bool, str]:
    """按会话前缀走各自渠道把回执（和文件）发给经办人（复查 带文件）。绝不抛。dash:（网页/桌面）→ 通知中心只给本人看（文件由
    调用方转存后写进回执）；wecom- → 企业微信；whatsapp-/telegram-/messenger-/instagram- → 海外通道；oc_ → 飞书；ou_ →
    Nova 私信；relay: 先剥前缀再按上面认。返回 (是否送达, 没送达的原因：external=外部群 / ""=其它)。"""
    chat_id = str(row.get("chat_id") or "")
    base = chat_id[len("relay:"):] if chat_id.startswith("relay:") else chat_id
    atts = [a for a in (atts or []) if isinstance(a, dict)]
    try:
        if base.startswith("dash:"):
            uid = requester_uid_of(row)
            if not uid:
                return False, ""   # 认不出是谁：绝不推进全企业通知中心（原来老板/经理铃铛里出现写给经办人的话）
            return await _notify_web(text, row, to_uid=int(uid)), ""
        ext = display_codes(text)   # 发往外部渠道：内部代号换显示名
        if base.startswith("wecom-"):
            from poc_pharma.wecom import client as _wc
            userid = base[len("wecom-"):]
            if not await _wc.send_text(userid, ext):
                return False, ""
            if atts:   # 原来企业微信只发文字，续办生成的报价单 / 合同整个丢了
                from poc_pharma.wecom import service as _ws
                failed: list[dict] = []
                await _ws._send_files(userid, atts, failed_out=failed)
                if failed:
                    await _wc.send_text(userid, display_codes(await _channel_files_note(row, failed, "企业微信", by)))
            return True, ""
        if base.split("-", 1)[0] in _IM_CHANNELS:
            from poc_pharma.channels import router as _cr
            uid = requester_uid_of(row)
            if not await _cr.send_to_chat(base, ext, uid=uid):
                return False, ""
            if atts:   # 海外通道同样只发了文字
                failed = []
                tgt = await _im_target(base, uid)
                if tgt is None:
                    failed = list(atts)
                else:
                    await _cr.deliver_files(tgt[0], tgt[1], atts, failed_out=failed)
                if failed:
                    chan = _CHANNEL_CN.get(base.split("-", 1)[0], "这个通道")
                    await _cr.send_to_chat(base, display_codes(await _channel_files_note(row, failed, chan, by)),
                                           uid=uid)
            return True, ""
        if base.startswith("ou_"):
            from poc_pharma.feishu.group_post import dm_as_persona
            bp = await _bound_persona(base)   # open_id 按应用分：用他绑定所经的那个机器人发
            if not await dm_as_persona(bp, base, ext):
                return False, ""
            if atts:
                failed = await _send_attachments(bp, base, atts, rtype="open_id")
                if failed:
                    await dm_as_persona(bp, base,
                                        display_codes(await _channel_files_note(row, failed, "飞书", by)))
            return True, ""
        if base.startswith("oc_"):
            return await _deliver_feishu(row, base, ext, atts, by)
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-gate] 回执发送失败(忽略): {type(exc).__name__}")
    return False, ""


async def deliver_to_requester(row: dict, text: str, atts: list[dict] | None = None) -> bool:
    """按会话前缀走各自渠道把回执发给经办人（见 _deliver）。返回是否送达。绝不抛。"""
    ok, _why = await _deliver(row, text, list(atts or []))
    return ok


async def _boss_uids(eid: int | str | None) -> list[int] | None:
    """本企业在职老板的网页账号（结果那句给所有老板）。单测旁路 / 查不了 / 一个都没查到 → None（调用方回落）。"""
    if os.getenv("APPROVAL_GATE", "1") == "0":
        return None
    try:
        from poc_pharma.shared import tenant
        multi = await tenant.is_multi_tenant()
        if multi and not eid:
            return None
        async with get_connection() as conn:
            if multi:
                rows = await conn.fetch(
                    "SELECT user_id FROM app_users WHERE role='boss' AND COALESCE(status,'active')='active' "
                    "AND enterprise_id=$1 ORDER BY user_id", int(eid or 0))
            else:
                rows = await conn.fetch(
                    "SELECT user_id FROM app_users WHERE role='boss' AND COALESCE(status,'active')='active' "
                    "ORDER BY user_id")
        uids = [int(r["user_id"]) for r in rows if r["user_id"]]
        return uids or None
    except Exception:  # noqa: BLE001
        return None


async def _to_bosses(text: str, row: dict, *, by_uid: int | None = None, skip_uid: int | None = None) -> bool:
    """给本企业每位在职老板各推一条（点名到人·不进全企业桶）；查不到老板名单 → 只给批复人；批复人也不知道 →
    按「只给老板」推一条。skip_uid=已经收到回执的那位（不重复）。返回是否至少送到一位。"""
    uids = await _boss_uids(row.get("enterprise_id"))
    if uids is None and by_uid:
        uids = [int(by_uid)]
    if uids is None:
        return await _notify_web(text, row, audience="boss")
    ok = False
    for u in uids:
        if skip_uid and int(u) == int(skip_uid):
            continue
        ok = await _notify_web(text, row, to_uid=u) or ok
    return ok


async def _requester_state(row: dict) -> str:
    """经办人还在不在职：""=在职（或认不了·照常办）/ "disabled"=账号已停用（离职）/ "gone"=系统里查不到这个人。
    按网页账号（requester_uid）认；没有就按飞书 open_id / 企业微信成员号认（同一个人有在职账号 = 没停用）。

    记了网页账号的：账号停用 → "disabled"；账号行查不到 → "gone"（不续办、不发回执、老板那句写明）。
    只记了飞书 open_id 又查不到人的：分不清已删账号与从没绑过网页账号的飞书员工 → 照常办。
    企业微信「wecom:成员号」身份本来就是没绑账号的人（绑了的单记的是网页账号）——查不到不算离职，照旧。
    单测旁路 / 查不了（库不通）/ 认不出的身份格式 → ""（照常办·各同事入口另有停用拦截）。"""
    if os.getenv("APPROVAL_GATE", "1") == "0":
        return ""
    uid = requester_uid_of(row)
    rq = str(row.get("requester") or "").strip()
    try:
        async with get_connection() as conn:
            if uid:
                st = await conn.fetchval("SELECT status FROM app_users WHERE user_id=$1", int(uid))
            elif rq.startswith("wecom:"):
                st = await conn.fetchval(
                    "SELECT status FROM app_users WHERE wecom_userid=$1 "
                    "ORDER BY (COALESCE(status,'active')='active') DESC LIMIT 1", rq[len("wecom:"):])
                if st is None:
                    return ""
            elif rq.startswith("ou_"):
                st = await conn.fetchval(
                    "SELECT status FROM app_users WHERE feishu_open_id=$1 "
                    "ORDER BY (COALESCE(status,'active')='active') DESC LIMIT 1", rq)
                if st is None:
                    # 只记了 open_id 又查不到人：分不清「账号已删」还是「从没绑过网页账号的飞书员工」（后者很常见），
                    # 后者的单批了不办伤得更重 → 照常办（各同事入口另有停用拦截）
                    return ""
            else:
                return ""
    except Exception:  # noqa: BLE001
        return ""
    if st is None:
        return "gone"
    return "disabled" if str(st) == "disabled" else ""


async def _requester_disabled(row: dict) -> bool:
    """经办人已不在职（账号停用，或系统里查不到这个人·见 _requester_state）？查不了 → False。"""
    return bool(await _requester_state(row))


async def _tell_boss(row: dict, *, approved: bool, res: dict | None, delivered: bool,
                     by_uid: int | None, why: str = "", skip_uid: int | None = None,
                     boss_reply: Callable[[str], Awaitable[object]] | None = None, lang: str = "zh") -> None:
    """老板这边只给一句结果（不再把写给经办人的长回执推给老板）。绝不抛。
    - 给本企业**所有**在职老板（原来只给批复人——另一位老板看不到「没能送达、请当面告知」）；已经收到回执的那位（老板批
      自己发起的单）不重复；
    - 经办人账号已停用（离职）/ 外部群 / 别的原因没送到，写明；
    - 没送到时这句同时回到老板批复的那个渠道（boss_reply：飞书私聊 / 企业微信私信）。
    - lang（E9-2）：发起人是英 / 马 → 这句按对方语言（approval_lang.boss_line·分支一一对应）；中文一字不变。"""
    t = int(row.get("ticket_id") or 0)
    if lang in ("en", "ms"):
        from poc_pharma.shared import approval_lang
        _more_l = "、".join(f"#{int(x['ticket_id'])}" for x in ((res or {}).get("again") or [])
                            if isinstance(x, dict) and x.get("ticket_id"))
        line = approval_lang.boss_line(t, approved=approved, state=_state_of(res), more=_more_l,
                                       delivered=delivered, why=why, lang=lang)
    elif why == "disabled":
        line = (f"审批单 #{t} 已批准，但经办人账号已停用（离职），这单没有替他办，结果也没有发给他；"
                "如仍要办，请安排在职同事重新发起" if approved
                else f"审批单 #{t} 已驳回；经办人账号已停用（离职），驳回结果没有发给他")
    elif why == "gone":
        line = (f"审批单 #{t} 已批准，但系统里查不到经办人（账号可能已删除，或从没绑定 Lucia 账号），按已不在职处理："
                "这单没有替他办，结果也没有发给他；如仍要办，请安排在职同事重新发起" if approved
                else f"审批单 #{t} 已驳回；系统里查不到经办人（账号可能已删除），驳回结果没有发给他")
    else:
        if approved:
            _more = "、".join(f"#{int(x['ticket_id'])}" for x in ((res or {}).get("again") or [])
                              if isinstance(x, dict) and x.get("ticket_id"))
            line = {"done": f"审批单 #{t} 已批准并已办好",
                    "again": f"审批单 #{t} 已批准，接着办时还要再审批一次（审批单 {_more or '新单'}）",
                    "started": f"审批单 #{t} 已批准，同事已开始办理",
                    "unknown": f"审批单 #{t} 已批准，续办结果确认不了（可能办了一半）",
                    }.get(_state_of(res), f"审批单 #{t} 已批准，执行未完成")
        else:
            line = f"审批单 #{t} 已驳回"
        if not delivered:
            line += "；结果没能送达经办人"
            if why == "external":
                line += "（发起的会话是外部群，回执不贴进群里，私信也没发出去）"
            line += "，请当面告知"
    if lang not in ("en", "ms"):
        line += "。"
    try:
        await _to_bosses(line, row, by_uid=by_uid, skip_uid=skip_uid)
    except Exception:  # noqa: BLE001
        pass
    if boss_reply is not None and (why in ("disabled", "gone") or not delivered):
        try:
            await boss_reply(line)
        except Exception:  # noqa: BLE001
            pass


async def _ticket_lang(row: dict) -> str:
    """这张单的回执用哪种语言（approval_lang.ticket_lang：建单语种 → 原话 → 界面语言 → zh）。绝不抛。"""
    try:
        from poc_pharma.shared import approval_lang
        return await approval_lang.ticket_lang(row)
    except Exception:  # noqa: BLE001
        return "zh"


async def _receipt_loc(row: dict, by: str, lang: str) -> dict | None:
    """英 / 马回执要的两样：语种 + 批准人是谁（名字含汉字时写角色）。中文 → None（receipt_text 走原来那段·一句库都不多查）。"""
    if lang not in ("en", "ms"):
        return None
    try:
        from poc_pharma.shared import approval_lang
        kind = await approval_lang.approver_kind(row, by, authoritative=True) if approval_lang.has_cjk(by) \
            else approval_lang.guess_kind(row, by, authoritative=True)
    except Exception:  # noqa: BLE001
        kind = ""
    return {"lang": lang, "kind": kind}


async def notify_requester(row: dict, *, approved: bool, by: str, by_uid: int | None = None,
                           boss_reply: Callable[[str], Awaitable[object]] | None = None) -> bool:
    """批/驳后：批准先自动续办，再把结果回执发给经办人本人（按来源渠道），老板只收一句结果。返回是否送达经办人。

    原来批完石沉大海；网页发起的单回执进了全企业通知中心（经办人收不到、老板铃铛里出现写给经办人的话），企业微信 / 海
    外通道 / 转达发起的单回执发不回去。by_uid=批复老板的网页账号。续办产出的文件按渠道直接给（网页单与发不出去的转存 7
    天、通知里下载）；离职员工的单不替他办、回执不发给他；老板自己（经秘书 / 长期目标）发起的单回执直接给老板；没送到
    的那句同时回到老板批复的渠道（boss_reply）。best-effort 绝不抛。"""
    try:
        agent = str(row.get("agent") or "")
        if agent == "account":
            return True    # 账户删除单：account_lifecycle 已自行通知（不是 Agent 任务·无续办/无原会话）
        if agent == "price_page":
            return True    # 价格页改价单：price_page_approval 执行后自行通知（结构化请求·绝不拿去对话续办）
        if agent == "content_pub":
            return True    # 对外发布单：publish_approval 执行后自行通知（结构化请求·绝不拿去对话续办）
        if agent == "outbound":
            return True    # 对外发送单（邮件 / 短信）：outbound_approval 自行通知经办人（绝不拿去对话续办）
        if agent == "open_api":
            # 开放接口建的单——外部系统按单号查结果；提交时给了回调地址就发一次「已批 / 已驳」回调（open_api_jobs）。绝不拿去对话续
            # 办（单子内容来自外部系统）。
            try:
                from poc_pharma.shared import open_api_jobs
                await open_api_jobs.approval_decided(row, approved=approved)
            except Exception:  # noqa: BLE001 - 回调失败不影响批复本身
                pass
            return True
        chat_id = str(row.get("chat_id") or "")
        if not chat_id:
            return False   # b：无来源会话（CLI/厂商侧）没人可回执——别推「再发一遍」空话
        t = int(row.get("ticket_id") or 0)
        own = own_source(chat_id)
        lang = await _ticket_lang(row)   # E9-2：回执 / 老板那一句按发起人的语种（中文 = 下面各句一字不变）
        # 第 9 节配合：主服务里批复 / 续办这一段按这张单的语种登记本轮语种（turn_lang 的登记入口）——过价格红线文本侧时占位 / 替换句
        # 跟着走（英文单 → 英文占位）；中文 = 什么都不登记（与改前一样）
        from poc_pharma.shared.approval_lang import lang_scope
        with lang_scope(lang):
            gone = "" if own else await _requester_state(row)   # disabled=停用 / gone=系统里查不到（按已不在职处理）
            res: dict | None
            if approved and gone:
                # 离职员工 / 账号已删除：各同事入口本来就拒停用账号（续办也办不成）——不替他办，也不把回执发到他那里
                why0 = "requester-disabled" if gone == "disabled" else "requester-gone"
                res = {"resumed": False, "reply": "", "why": why0, "attachments": [], "state": "not_run"}
                await _mark_payload(t, {"resume_state": "not_run", "resume_at": _now_iso(), "resume_why": why0})
                log_decision("approval_autoresume", ticket=t, resumed=False, state="not_run", why=why0)
            else:
                res = await resume_after_approval(row) if approved else None
            if gone:
                await _tell_boss(row, approved=approved, res=res, delivered=False, by_uid=by_uid, why=gone,
                                 boss_reply=boss_reply, lang=lang)
                return False
            base = chat_id[len("relay:"):] if chat_id.startswith("relay:") else chat_id
            web = bool(own) or base.startswith("dash:")
            atts = [a for a in list((res or {}).get("attachments") or []) if isinstance(a, dict)]
            text = receipt_text(row, approved=approved, by=by, res=res, limit=_LIMIT_WEB if web else _LIMIT_IM, own=own,
                                loc=await _receipt_loc(row, by, lang))
            if web and atts:   # 通知中心放不下文件：转存 7 天，在这条通知上点「下载文件」（不叫人重发=不重办）
                text += "\n" + _files_line(await stash_files(row, atts), [_att_name(a) for a in atts[:6]],
                                           oversize_names(atts), lang=lang)
            text = await _scrub(text)
            if own:   # 老板自己发起的单：回执直接给老板（不再给老板发语义不对的「没能送达经办人」）
                return await _to_bosses(text, row, by_uid=by_uid)
            ok, why = await _deliver(row, text, [] if web else atts, by)
            uid = requester_uid_of(row)
            if approved or not ok:
                await _tell_boss(row, approved=approved, res=res, delivered=ok, by_uid=by_uid, why=why,
                                 skip_uid=int(uid) if (ok and uid) else None, boss_reply=boss_reply, lang=lang)
            return ok
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-gate] 回执经办人失败(忽略): {type(exc).__name__}")
        return False


# ── 补偿巡检（主服务重启时进行中的续办会丢）──────────────────────────────────
async def sweep_unresumed(min_age_s: int | None = None, max_age_s: int | None = None) -> int:
    """已批准超过 N 分钟（默认 10）、却没有续办记录的对话类单 → 补续办一次（含回执）。返回补了几张。绝不抛。

    - 结构化单（价格页 / 发布 / 账户）各有自己的补偿，这里不碰；
    - 只扫最近 2 小时内批的（APPROVAL_SWEEP_MAX_AGE_S）：升级上线时不把几天前的旧单翻出来重办；
    - 正在续办、还没出结果的单：开始超过 30 分钟才当「被重启打断」（续办等回复最长 25 分钟 + 复查最长 2 分钟·
      见 _RESUME_TIMEOUT_MAX / _RECHECK_MAX——巡检绝不在续办还在等的时候再办一遍）；
    - 每张最多补一次：先原子写 resume_swept_at 认领（多进程 / 命令行同时跑也不重复）；
    - 重复执行的保险仍是核销：单子一旦被 Agent 核销就不再是 APPROVED，巡检不会再碰。"""
    if os.getenv("APPROVAL_GATE", "1") == "0" or not autoresume_on():
        return 0
    try:
        min_age = int(min_age_s if min_age_s is not None else os.getenv("APPROVAL_SWEEP_MIN_AGE_S", "600"))
        max_age = int(max_age_s if max_age_s is not None else os.getenv("APPROVAL_SWEEP_MAX_AGE_S", "7200"))
        await _ensure_schema()
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT ticket_id FROM approval_requests WHERE status='APPROVED' "
                "AND agent <> ALL($1::text[]) AND COALESCE(chat_id, '') <> '' AND NOT COALESCE(is_test, FALSE) "
                "AND decided_at < NOW() - ($2 * interval '1 second') "
                "AND decided_at > NOW() - ($3 * interval '1 second') "
                "AND NOT (COALESCE(payload, '{}'::jsonb) ?| ARRAY['resume_state','resume_swept_at']) "
                "AND (NOT (COALESCE(payload, '{}'::jsonb) ? 'resume_started_at') "
                "     OR (payload->>'resume_started_at')::timestamptz < NOW() - interval '30 minutes') "
                "ORDER BY ticket_id LIMIT 20", list(STRUCTURED_AGENTS), min_age, max_age)
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for r in rows:
        try:
            async with get_connection() as conn:
                row = await conn.fetchrow(
                    "UPDATE approval_requests SET payload = COALESCE(payload, '{}'::jsonb) "
                    "|| jsonb_build_object('resume_swept_at', NOW()::text) "
                    "WHERE ticket_id=$1 AND status='APPROVED' "
                    "AND NOT (COALESCE(payload, '{}'::jsonb) ?| ARRAY['resume_state','resume_swept_at']) "
                    "RETURNING ticket_id, chat_id, agent, task_text, reason, status, requester, requester_uid, "
                    "decided_by, comment, enterprise_id, route_mode", int(r["ticket_id"]))
            if row is None:
                continue
            log_decision("approval_resume_swept", ticket=int(row["ticket_id"]))
            row = dict(row)
            # 组织架构（遗留）：上级 / 代批人批的单从库里重读时没有 decided_by_approver 标记 → 回执曾写成「老板已批准（签名：上级名）」；
            # 按审批步里实际点按钮的人补上（只看库里硬状态·查不了照旧写老板）
            try:
                from poc_pharma.shared import approval_chain as _acx
                if await _acx.decided_by_approver(int(row["ticket_id"])):
                    row["decided_by_approver"] = True
            except Exception:  # noqa: BLE001
                pass
            await notify_requester(row, approved=True, by=str(row["decided_by"] or "老板"))
            n += 1
        except Exception:  # noqa: BLE001
            continue
    return n


# ── 列表 / 详情用的结果与全文─────────────────────────────────────────
async def outcomes(ticket_ids: list[int]) -> dict[int, dict]:
    """续办 / 执行结果——只取几个小字段（不把整批导入行拉出来）。单测旁路 / 出错 → {}。"""
    ids = sorted({int(x) for x in ticket_ids if x})
    if not ids or os.getenv("APPROVAL_GATE", "1") == "0":
        return {}
    try:
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT ticket_id, requester_uid, payload->>'resume_state' AS resume_state, "
                "COALESCE(payload ? 'executed_at', FALSE) AS executed, "
                "COALESCE(payload ? 'exec_error', FALSE) AS exec_error, "
                "COALESCE(payload ? 'exec_started_at', FALSE) AS exec_started "
                "FROM approval_requests WHERE ticket_id = ANY($1::int[])", ids)
        return {int(r["ticket_id"]): dict(r) for r in rows}
    except Exception:  # noqa: BLE001
        return {}


def _older_than_days(v: object, days: int) -> bool:
    from datetime import UTC, datetime, timedelta
    try:
        dt = v if isinstance(v, datetime) else datetime.fromisoformat(str(v))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt < datetime.now(UTC) - timedelta(days=days)
    except Exception:  # noqa: BLE001
        return False


def outcome_of(row: dict, extra: dict | None = None) -> str:
    """一张已批准单的结果（RESUME_STATES 之一）；待批 / 驳回 / 说不清 → ""。"""
    st = str(row.get("status") or "")
    if st not in ("APPROVED", "CONSUMED"):
        return ""
    e = extra or {}
    agent = str(row.get("agent") or "")
    if agent in ("price_page", "content_pub"):   # 结构化单：各自执行留痕（executed_at / exec_error / exec_started_at）
        if e.get("executed"):
            return "done"
        if e.get("exec_error"):
            return "failed"
        return "started" if e.get("exec_started") else ""
    if agent == "account":
        return ""
    state = str(e.get("resume_state") or "")
    if st == "CONSUMED":   # 被核销=那句话真放行办了（续办或经办人重发）；续办时说不清办完没有 / 还要再批一次的照实显示
        return state if state in ("started", "unknown", "again") else "done"
    if row.get("decided_at") and _older_than_days(row.get("decided_at"), _CONSUME_DAYS):
        return "expired"
    return state if state in ("not_run", "failed", "started", "unknown", "again") else ""


async def get_request(ticket_id: int, eid: int | None = None) -> dict | None:
    """一张单的全部内容（老板看详情用）。多租户只认本企业；没有 → None。DB 异常抛给调用方。"""
    await _ensure_schema()
    from poc_pharma.shared import tenant
    multi = await tenant.is_multi_tenant()
    if multi and eid is None:
        return None
    sql, args = "SELECT * FROM approval_requests WHERE ticket_id=$1", [int(ticket_id)]
    if multi:
        sql += " AND enterprise_id=$2"
        args.append(int(eid))   # type: ignore[arg-type]
    async with get_connection() as conn:
        row = await conn.fetchrow(sql, *args)
    return _boss_view(decode_row(dict(row))) if row else None


async def decide(ticket_id: int, *, approved: bool, by: str, comment: str = "",
                 eid: int | None = None, by_uid: int | None = None,
                 expect_assignee: int | None = None, delegation_id: int | None = None,
                 expect_unassigned: bool = False) -> dict | None:
    """批/驳一张单。返回更新后的单，单不存在/已决/**不属于本企业** → None。

    企业隔离：多租户下传 eid → WHERE 加 enterprise_id 约束，绝不跨企业批别家大额单。组织架构：
    - expect_assignee：非老板的审批人终审 / 驳回时传他自己的账号——WHERE 再加「这张单是按上级走的、当前这一级就是他」，
      与「同意并上送」/ 老板越级批在同一行上互斥（两人同时点只成功一次）。老板、命令行不传 = 与原来逐字节相同；
    - by_uid：点按钮的人（记进审批步）；
    - 按上级走的单批 / 驳成功后：当前这一级记结果（老板越级 = acting 记老板）、没轮到的记 skipped（approval_chain.mark_final）。
      单子状态与之后的回执 / 续办 / 核销完全照旧。
    组织架构（代批）：delegation_id = 代批人点的（by_uid=代批人·expect_assignee=委托人那一级），审批步多记代批编号；不
    传 = 与原来逐字节相同。
    expect_unassigned：老板层 / 只老板批的单由老板的代批人终审时传——WHERE 再加「assignee_uid IS NULL」：组织重算刚把单子
    改派给某位上级的那一刻，代批人的这次批准不生效（原来只看 status，会和改派撞车）。老板本人不传。"""
    await _ensure_schema()
    from poc_pharma.shared import tenant
    status = "APPROVED" if approved else "REJECTED"
    multi = await tenant.is_multi_tenant()
    if multi and eid is None:
        return None   # 多租户无法归属 → 拒绝(绝不跨企业批别家单)
    async with get_connection() as conn:
        if expect_assignee is not None:
            args: list = [ticket_id, status, by[:80], comment[:500], int(expect_assignee)]
            ent = ""
            if multi:
                args.append(eid)
                ent = " AND enterprise_id=$6"
            row = await conn.fetchrow(
                "UPDATE approval_requests SET status=$2, decided_by=$3, comment=$4, decided_at=NOW() "
                "WHERE ticket_id=$1 AND status='PENDING' AND route_mode='chain' AND assignee_uid=$5"
                f"{ent} RETURNING *", *args)
        elif expect_unassigned:
            args2: list = [ticket_id, status, by[:80], comment[:500]]
            ent2 = ""
            if multi:
                args2.append(eid)
                ent2 = " AND enterprise_id=$5"
            row = await conn.fetchrow(
                "UPDATE approval_requests SET status=$2, decided_by=$3, comment=$4, decided_at=NOW() "
                "WHERE ticket_id=$1 AND status='PENDING' AND assignee_uid IS NULL"
                f"{ent2} RETURNING *", *args2)
        elif multi:
            row = await conn.fetchrow(
                "UPDATE approval_requests SET status=$2, decided_by=$3, comment=$4, decided_at=NOW() "
                "WHERE ticket_id=$1 AND status='PENDING' AND enterprise_id=$5 RETURNING *",
                ticket_id, status, by[:80], comment[:500], eid)
        else:
            row = await conn.fetchrow(
                "UPDATE approval_requests SET status=$2, decided_by=$3, comment=$4, decided_at=NOW() "
                "WHERE ticket_id=$1 AND status='PENDING' RETURNING *",
                ticket_id, status, by[:80], comment[:500])
    if row is None:
        return None
    row = decode_row(dict(row))
    if expect_assignee is not None or delegation_id is not None:
        # 措辞修正：上级（非老板）终审 / 驳回——回执写「XX 已批准 / 已驳回」，不写「老板」；代批人同样（代批人永远不是老板）
        row = {**dict(row), "decided_by_approver": True}
    log_decision("approval_decided", ticket=ticket_id, status=status, by=by[:40])
    await _bump_rev(eid if multi else row.get("enterprise_id"))   # 决定即广播（其他端 5s 内刷新）
    if str(row.get("route_mode") or "") == "chain":   # 组织架构：审批步记结果（legacy 单这里不碰库）
        try:
            from poc_pharma.shared import approval_chain
            if delegation_id is not None:
                await approval_chain.mark_final(dict(row), approved=approved, by_uid=by_uid, comment=comment,
                                                delegation_id=delegation_id)
            else:
                await approval_chain.mark_final(dict(row), approved=approved, by_uid=by_uid, comment=comment)
        except Exception as exc:  # noqa: BLE001 - 审批步记不上只影响时间线展示，单子状态已经落定
            print(f"[approval-gate] 审批步记结果失败(忽略): {type(exc).__name__}")
    # 账户删除单（员工申请删除账户·老板批准即执行）：不是 Agent 任务，不走续办/回执，交给 account_lifecycle 自己执行与通知。
    # 绝不抛（删除失败不影响批复本身落账）。
    if str(row.get("agent") or "") == "account":
        try:
            from poc_pharma.shared import account_lifecycle
            await account_lifecycle.on_decided(dict(row), approved=approved, by=by)
        except Exception:  # noqa: BLE001
            pass
    # 价格页改价单：批准即替经办人执行同一段写入逻辑并通知，不走对话续办（它不是一句话任务，是结构化请求）。绝不抛。
    if str(row.get("agent") or "") == "price_page":
        try:
            from poc_pharma.shared import price_page_approval
            await price_page_approval.on_decided(dict(row), approved=approved, by=by)
        except Exception:  # noqa: BLE001
            pass
    # 对外发布单（内容中心·谁发都要过单）：批准后核对内容指纹再执行（置已批准+出素材包），驳回把草稿置已驳回；都由
    # publish_approval 自己通知。不走对话续办。绝不抛。
    if str(row.get("agent") or "") == "content_pub":
        try:
            from poc_pharma.shared import publish_approval
            await publish_approval.on_decided(dict(row), approved=approved, by=by)
        except Exception:  # noqa: BLE001
            pass
    # 对外发送单（邮件 / 短信碰到风控词）：批了只是放行「那一封 / 那一条」（经办人回去点发送时核销），由 outbound_approval
    # 通知经办人。不走对话续办。绝不抛。
    if str(row.get("agent") or "") == "outbound":
        try:
            from poc_pharma.shared import outbound_approval
            await outbound_approval.on_decided(dict(row), approved=approved, by=by)
        except Exception:  # noqa: BLE001
            pass
    try:   # C11-4：审批结果 → 业务视图记一笔（只认出话里点到的客户·不带任务原文·丢后台）
        from poc_pharma.shared import omni_events
        omni_events.approval_nowait(dict(row), approved=approved, by_uid=by_uid)
    except Exception:  # noqa: BLE001
        pass
    return dict(row)
