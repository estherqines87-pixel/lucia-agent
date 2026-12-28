"""对外发布审批。

与价格页审批（price_page_approval）同一套骨架，但口径更严：**谁发都要过一张单**——
老板自己提交的也一样落单，由老板本人在内容中心预览里点「确认发布」批（价格页是老板直办，这里不是）。

设计要点：
- 复用 approval_requests 表（payload JSONB 存 {draft_id, content_hash, channels, kind}），agent='content_pub'；
  审批台 / 飞书「批准 N」/ 内容中心预览里的确认按钮，最后都走 approval_gate.decide → 分派到 on_decided。
- 提交前先过发布安全闸（publish_guard）；锁定 content_hash。批准执行时二次核对：草稿还挂着这张单、
  状态仍是「待老板确认」、指纹与提交时一致——任何一条不满足 = 拒绝执行并通知「内容已改动，请重新提交」。
- 执行在后台任务里跑（老板点批准不等），执行留痕 payload.exec_started_at / executed_at / exec_error：
  **发帖绝不重复**——开始了没结束的单（进程重启打断）只通知不重跑；没开始过的由补偿巡检补跑。
- 执行 = 草稿置「已批准待发布」+ 生成手机发布用的素材包；抖音/小红书等由员工在 App 里发布后手动标记。第二、三期（
  Facebook/Instagram/Threads/TikTok 官方接口）往 ADAPTERS 里登记 {平台: 异步函数(草稿)->结果}。
- ensure_adapters() 把 channels/publish_meta 的 Facebook 主页 / Instagram / Threads 登记进来。适配器返回 {ok, post_id,
  link} / {ok: False, manual: True, …}（没连接、审查员不可用 = 没调用平台，留给人手动发）/{ok: False, error, next,
  kind}。抖音/小红书/个人朋友圈/视频号永远不在 ADAPTERS 里。
- 国内平台：B站 / 快手 / 微信公众号（客户自己的凭证）/ 企业微信客户朋友圈（半自动：任务推给成员、成员确认后才发表——结
  果按「待手动」记，kind=moment_task_sent，通知里单独说）。

（发布流程组）：
- 只能在预览里确认是硬边界：内容中心预览的「确认发布」先把老板看到的最终指纹（previewed_hash）+ 确认人写进单子，
  执行前核对 previewed_hash == 当前指纹——命令行、旧审批台、回滚旧版批过的单一律不执行（通知「需老板在预览里确认」）；
- 各平台结果每个平台发完立即落库（中途重启不丢已发的结果），收尾按平台逐键合并、按合并后的各平台状态重算总状态；
- 发布中（results.publishing）不许手动标记已发布；执行打断/认领前出错 → 草稿退出「待老板确认」或解开「发布中」，
  还标着发布中的平台先查适配器的「已发出」记录再定是已发布还是结果未知；补偿巡检不补跑批准超过 24 小时的单。
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from poc_pharma.shared import content_store as cs

AGENT = "content_pub"
REASON = "对外发布须老板确认"
_BG: set[asyncio.Task[Any]] = set()

# 平台 → 自动发布函数（起由 ensure_adapters() 登记 Facebook/Instagram/Threads·TikTok）
ADAPTERS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {}
# 平台 → 「这条（当前内容）在该平台已经发出去了吗」的只读查询（适配器模块的 DONE_FUNCS·中途重启后的恢复用）
DONE_LOOKUPS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {}
_RESULT_KEYS = ("post_id", "link", "error", "next", "kind", "code", "dedup", "note", "warn")
_RUNNING: set[int] = set()     # 本进程里正在执行的单（补偿巡检别把「还在发」当成「被打断」）
_DEFER_NOTIFIED: dict[int, float] = {}   # 「暂未执行」已通知过的单（补偿巡检每 5 分钟重试，别每次都通知）
_LOCK_NOTIFIED: dict[int, float] = {}   # 紧急锁定期间暂停的单：一小时内只通知一次


def _env_hours(name: str, default: int) -> int:
    try:
        v = int(str(os.getenv(name) or default).strip())
    except ValueError:
        v = default
    return max(1, v)


SWEEP_MAX_AGE_S = _env_hours("CONTENT_PUB_SWEEP_MAX_AGE_H", 24) * 3600   # 批准后超过这么久还没开始 = 不补跑（只通知）


def ensure_adapters() -> dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]]:
    """把官方接口适配器登记进 ADAPTERS（setdefault：已登记的不覆盖·每次调用都补齐，导入失败 = 该家按手动处理）。
    Facebook/Instagram/Threads（publish_meta）+ TikTok（publish_tiktok）+ YouTube（publish_youtube）+ 国内平台 B站 /
    快手 / 微信公众号（客户自己的凭证）/ 企业微信客户朋友圈（半自动·成员确认）；抖音/小红书/个人朋友圈/视频号永不登记。"""
    for mod in ("publish_meta", "publish_tiktok", "publish_youtube", "publish_bilibili", "publish_kuaishou",
                "publish_wechat_mp", "publish_wecom_moments"):
        try:
            import importlib
            m = importlib.import_module(f"poc_pharma.channels.{mod}")
            for ch, fn in m.ADAPTER_FUNCS.items():
                if ch not in cs.MANUAL_CHANNELS:
                    ADAPTERS.setdefault(ch, fn)
            for ch, look in (getattr(m, "DONE_FUNCS", None) or {}).items():
                DONE_LOOKUPS.setdefault(ch, look)
        except Exception as exc:  # noqa: BLE001
            print(f"[content] 自动发布适配器 {mod} 未就绪（按手动渠道处理）: {type(exc).__name__}")
    return ADAPTERS

SUBMITTABLE = frozenset({"draft", "checking", "ready", "blocked", "rejected", "failed"})
WITHDRAW_BY = "修改后自动撤回"   # 审批中的内容被改了：旧单自动撤回（同账户删除申请「本人撤回」的先例）


class ContentChangedError(Exception):
    """批准执行前的二次核对没过（草稿改过/被新提交取代/被删）。"""


class NotPreviewedError(ContentChangedError):
    """单子上没有老板在内容中心预览里确认过的指纹（或与当前内容对不上）——命令行/旧审批台/回滚旧版批过的单。"""


def _who(user: dict[str, Any]) -> str:
    return cs.actor_key(user)[:120]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def pending_reply(ticket: int, *, again: bool = False) -> dict[str, Any]:
    msg = (f"已在审批中（单号 {int(ticket)}），老板确认后即可发布" if again
           else f"已提交审批（单号 {int(ticket)}），老板在预览里确认后即可发布")
    return {"ok": True, "pending_approval": True, "ticket_id": int(ticket), "message": msg}


def _summary(d: dict[str, Any]) -> str:
    plats = "、".join(cs.CHANNEL_LABELS.get(c, c) for c in d.get("channels") or [])
    kind = cs.KIND_LABELS.get(str(d.get("kind") or "post"), "")
    title = str(d.get("title") or "").strip() or "（无标题）"
    body = " ".join(str(d.get("body") or "").split())[:100]
    return f"对外发布{kind}「{title[:60]}」到 {plats}" + (f"：{body}" if body else "")


async def submit(user: dict[str, Any], draft_id: Any, channels: list[str] | None = None) -> dict[str, Any]:
    """提交对外发布审批（任何角色都一样落单）。

    返回 {ok, pending_approval, ticket_id, message} 或 {ok: False, blocked: GuardReport, message}。
    业务错误抛 content_store.ContentError 子类（调用方转 HTTP 码或人话）。"""
    from poc_pharma.shared import publish_guard
    eid = user.get("enterprise_id")
    d = await cs.get(eid, draft_id)
    if not cs.can_edit(user, d):
        raise cs.DraftNotFoundError("草稿不存在")
    if channels is not None:
        chs = cs.norm_channels(channels)
        if sorted(chs) != sorted(d.get("channels") or []):
            if d["status"] == "pending":
                raise cs.InvalidTransitionError("审批中的内容不能改发布平台，请先修改内容后重新提交")
            d = await cs.update(eid, d["id"], {"channels": chs})
    if d["status"] == "pending" and d.get("approval_id"):
        return pending_reply(int(d["approval_id"]), again=True)
    if d["status"] not in SUBMITTABLE:
        raise cs.InvalidTransitionError("当前状态不能提交审批")
    render = (d.get("video") or {}).get("render") or {}
    if render.get("state") in ("queued", "running"):
        raise cs.ContentError("成片还没做完，做好后再提交")
    if not d.get("channels"):
        raise cs.ContentError("请先选择要发布到哪些平台")
    if d.get("kind") == "video" and not (d.get("video") or {}).get("mp4"):
        raise cs.ContentError("这条短视频还没有成片，请先成片再提交")
    if d.get("kind") == "post" and not (str(d.get("body") or "").strip() or d.get("media")):
        raise cs.ContentError("内容是空的，请先写正文或上传图片")
    await check_tiktok_ready(d)
    await check_youtube_ready(d)
    await check_bilibili_ready(d)
    await check_platform_rules(d)

    # 0. 对外发布前自动打码：图文稿图片里的人脸 / 车牌 / 手机号 / 证件号打码后换图（老板预览看到的就是打码后的版本·指纹跟着
    #    变）；去不掉 → ContentError 不许提交；没检查到的类别写进提醒。开关 FF_PUBLISH_REDACT。
    from poc_pharma.shared import publish_redact
    d, redact_warns = await publish_redact.prepare_draft(eid, d)

    # 1. 安全闸（draft → checking → ready | blocked）
    start = d["status"]
    if start != "checking":
        moved = await cs.set_status(eid, d["id"], "checking", expect=[start])
        if moved is None:
            raise cs.InvalidTransitionError("这条内容刚被别人改动过，请刷新后再提交")
        d = moved
    report = await publish_guard.check_draft(d)
    if redact_warns:
        report["warnings"] = list(report.get("warnings") or []) + redact_warns
    h = cs.content_hash(d)
    if not report["ok"]:
        await cs.set_status(eid, d["id"], "blocked", expect=["checking"], extra={"guard": report})
        return {"ok": False, "blocked": report, "message": "没有通过发布检查，请按提示修改后再提交"}
    ready = await cs.set_status(eid, d["id"], "ready", expect=["checking"], extra={"guard": report})
    if ready is None or cs.content_hash(ready) != h:
        raise cs.InvalidTransitionError("这条内容刚被别人改动过，请刷新后再提交")

    # 2. 落审批单（chat_id 带企业章与 nonce——企业可从 chat_id 解析，两次相同摘要也不会互相吞单）
    from poc_pharma.shared import approval_gate
    from poc_pharma.shared.operator_context import current_operator, current_web_uid
    uid = _who(user)
    chat_id = f"dash:{int(d['eid'])}:{uid}:content:{secrets.token_hex(4)}"[:80]
    payload = {"draft_id": int(d["id"]), "content_hash": h, "channels": list(ready.get("channels") or []),
               "kind": ready.get("kind")}
    tok = current_operator.set(uid)
    # 提交人网页账号一并记下（submit 从本次请求的网页身份取）：列表按它认名字，不露手机号
    tok2 = current_web_uid.set(str(user.get("user_id") or "") if str(user.get("user_id") or "").isdigit() else "")
    try:
        ticket = await approval_gate.submit(chat_id, AGENT, _summary(ready)[:2000], REASON, payload=payload)
    finally:
        current_web_uid.reset(tok2)
        current_operator.reset(tok)

    # 3. 草稿挂单 + 锁指纹（ready → pending·期望指纹不变；被并发改了 → 单子作废：批了也会被二次核对拦下）
    pend = await cs.set_status(eid, d["id"], "pending", expect=["ready"],
                               extra={"approval_id": int(ticket), "content_hash": h})
    if pend is None or cs.content_hash(pend) != h:
        await withdraw(d["eid"], int(ticket))   # 刚落的单挂不上草稿：撤回，别让老板批一张执行不了的单
        raise cs.InvalidTransitionError("这条内容刚被别人改动过，请刷新后重新提交")
    _log("content_submitted", ticket=int(ticket), draft=int(d["id"]), eid=int(d["eid"]))
    return pending_reply(int(ticket))


async def check_tiktok_ready(d: dict[str, Any]) -> None:
    """目标平台含 TikTok、且本企业连了 TikTok 自动发布 → 每帖选项必须设齐（可见范围由人选过等），否则不许提交。
    没连 TikTok = TikTok 走手动素材包（人在 App 里选），不强求。不调平台。"""
    if "tiktok" not in (d.get("channels") or []):
        return
    from poc_pharma.channels import publish_tiktok as ptt
    if not await ptt.auto_ready(d.get("eid")):
        return
    probs = ptt.option_problems(d, scopes=await ptt.scopes_of(d.get("eid")))
    if probs:
        raise cs.ContentError(probs[0])


async def check_youtube_ready(d: dict[str, Any]) -> None:
    """目标平台含 YouTube、且本企业连了 YouTube 自动发布 → 规则表硬性要求 + 每帖设置（隐私/儿童/AI 披露由人选过、定时时间在将
    来、审核前不能选公开）必须齐，否则不许提交。没连 YouTube = 走手动素材包，不强求。不调 YouTube。"""
    if "youtube" not in (d.get("channels") or []):
        return
    from poc_pharma.channels import publish_youtube as pyt
    if not await pyt.auto_ready(d.get("eid")):
        return
    probs = pyt.option_problems(d, allow_public=await pyt.public_allowed())
    if probs:
        raise cs.ContentError(probs[0])


async def check_bilibili_ready(d: dict[str, Any]) -> None:
    """目标平台含 B站、且本企业连了 B站自动发布 → 结构性要求（只收视频·标题·标签……）与每帖投稿设置（分区、自制或转载由人选过·
    转载写来源）都要齐，否则不许提交（第一条问题原文回给界面）。没连 B站 = 素材包手动发，不强求。不调平台。"""
    if "bilibili" not in (d.get("channels") or []):
        return
    from poc_pharma.channels import publish_bilibili as pbl
    if not await pbl.auto_ready(d.get("eid")):
        return
    probs = pbl.option_problems(d)
    if probs:
        raise cs.ContentError(probs[0])


async def check_platform_rules(d: dict[str, Any]) -> None:
    """目标平台里**会走官方接口自动发布**的（与适配器同口径·publish_connect.auto_channels），按规则表（shared.platform_rules）
    有官方硬性要求没满足 → 不许提交，第一条问题原文（带平台名）回给界面——适配器发布前也按同一份规则自查，与其批了再失
    败，不如现在就说。手动平台（抖音/小红书/公众号/朋友圈、还没连接自动发布的平台）只提示不拦。TikTok 由
    check_tiktok_ready、YouTube 由 check_youtube_ready、B站由 check_bilibili_ready 管（规则表问题 + 每帖设置问题一起出）。
    不调平台。"""
    from poc_pharma.shared import platform_rules
    chans = [c for c in d.get("channels") or [] if c not in ("tiktok", "youtube", "bilibili")
             and (platform_rules.RULES.get(c) or {}).get("auto_capable")]
    if not chans:
        return
    try:
        from poc_pharma.channels import publish_connect
        auto = await publish_connect.auto_channels(d.get("eid")) & frozenset(ensure_adapters())
    except Exception:  # noqa: BLE001 - 连接状态读不到 = 按手动处理（适配器那边同样读不到连接、不会调平台）
        return
    for c in chans:
        if c in auto:
            probs = platform_rules.blocking_problems(d, c)
            if probs:
                raise cs.ContentError(probs[0])


async def withdraw(eid: Any, ticket: int) -> bool:
    """审批中的内容被改了 → 把旧单撤回（老板的待批列表里不再挂一张批了也执行不了的单）。绝不抛。"""
    try:
        from poc_pharma.shared import approval_gate
        row = await approval_gate.decide(int(ticket), approved=False, by=WITHDRAW_BY,
                                         comment="内容已修改，需要重新提交", eid=eid)
        return row is not None
    except Exception:  # noqa: BLE001 撤回失败也不要紧：老板再批时二次核对会拦下
        return False


async def on_decided(row: dict[str, Any], *, approved: bool, by: str) -> None:
    """approval_gate.decide 分派进来：后台执行 + 通知，绝不阻塞老板的批复请求、绝不抛。"""
    t = asyncio.create_task(_run(dict(row), approved=approved, by=by))
    _BG.add(t)
    t.add_done_callback(_BG.discard)


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    p = row.get("payload")
    if isinstance(p, (str, bytes)):
        try:
            p = json.loads(p)
        except Exception:  # noqa: BLE001
            p = None
    return dict(p) if isinstance(p, dict) else {}


async def _verified(payload: dict[str, Any], *, ticket: int, eid: Any) -> dict[str, Any]:
    """批准执行前的二次核对。过不了抛 ContentChangedError（绝不执行）。"""
    try:
        d = await cs.get(eid, payload.get("draft_id"))
    except cs.ContentError:
        raise ContentChangedError("草稿已被删除") from None
    if int(d.get("approval_id") or 0) != int(ticket):
        raise ContentChangedError("这张审批单已被新的提交取代")
    if d["status"] != "pending":
        raise ContentChangedError("内容在提交后改动过")
    h = cs.content_hash(d)
    if h != str(payload.get("content_hash") or "") or h != str(d.get("content_hash") or ""):
        raise ContentChangedError("内容在提交后改动过")
    if str(payload.get("previewed_hash") or "") != h:   # 只认老板在内容中心预览里确认的那一份
        raise NotPreviewedError("需老板在内容中心预览里确认")
    return d


async def mark_previewed(ticket: int, content_hash: str, by: str) -> bool:
    """老板在内容中心预览里点「确认发布」：批准前把他看到的最终指纹 + 确认人写进单子（只认本类单、仍待批）。
    写不进去 → False（调用方拒绝本次确认）。执行前 _verified 要求 previewed_hash == 当前指纹。绝不抛。"""
    if not ticket or not content_hash:
        return False
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            got = await conn.fetchval(
                "UPDATE approval_requests SET payload = COALESCE(payload, '{}'::jsonb) || "
                "jsonb_build_object('previewed_hash', $2::text, 'previewed_by', $3::text, 'previewed_at', $4::text) "
                "WHERE ticket_id=$1 AND agent=$5 AND status='PENDING' RETURNING ticket_id",
                int(ticket), str(content_hash), str(by or "")[:80], _now(), AGENT)
        return got is not None
    except Exception:  # noqa: BLE001
        return False


_CAS_TRIES = 6      # 读改写 results.channels 的乐观重试次数（并发写入极少·对不上就重读重算）


def _overall(order: list[str], chans: dict[str, Any]) -> str:
    """按各平台当前状态算草稿总状态：全部已发布=已发布；有已发布=部分已发布；全部失败（没有要手动发的）=发布失败；
    其余（还有要手动发的、一个都没发出）=已批准待发布。"""
    states = [str((chans.get(c) or {}).get("state") or "") if isinstance(chans.get(c), dict) else "" for c in order]
    pub = sum(1 for x in states if x == "published")
    fail = sum(1 for x in states if x == "failed")
    if states and pub == len(states):
        return "published"
    if pub:
        return "partially_published"
    if states and fail == len(states):
        return "failed"
    return "approved"


async def _write_channel(eid: Any, draft_id: Any, ticket: int, ch: str, res: dict[str, Any]) -> dict[str, Any] | None:
    """一个平台发完立即落库（原来全部平台跑完才一次性写，中途重启就丢了已发出平台的结果）。只改这一个平台的键（读改写带「
    channels 仍是读到时的样子」条件·对不上重读）；已是「已发布」的不覆盖。"""
    for _ in range(_CAS_TRIES):
        try:
            d = await cs.get(eid, draft_id)
        except cs.ContentError:
            return None
        if int(d.get("approval_id") or 0) != int(ticket):
            return None
        r = d.get("results") or {}
        seen = r.get("channels") if isinstance(r.get("channels"), dict) else None
        chans = dict(seen or {})
        cur = chans.get(ch)
        if isinstance(cur, dict) and cur.get("state") == "published":
            return d
        chans[ch] = res
        out = await cs.merge_results(eid, d["id"], {"channels": chans}, expect_approval=int(ticket),
                                     expect_results={"channels": seen})
        if out is not None:
            return out
    return None


async def _settle_inflight(ch: str, d: dict[str, Any]) -> dict[str, Any]:
    """还标着「发布中」的平台（执行被打断/适配器没写回）：先查适配器的「已发出」记录——发了 = 已发布（带帖子编号），
    查不到 = 结果未知（绝不重发·请人到平台核对）。只读本机记录，不调平台。"""
    ensure_adapters()            # 重启后补偿巡检可能先于任何一次发布跑到这里：查询函数要先登记上
    look = DONE_LOOKUPS.get(ch)
    rec: dict[str, Any] | None = None
    if look is not None:
        try:
            rec = await look(d)
        except Exception:  # noqa: BLE001
            rec = None
    if isinstance(rec, dict) and rec:
        picked = {k: v for k, v in rec.items() if k in _RESULT_KEYS}
        # 记录自己写明了状态的（企业微信客户朋友圈：任务已推给成员 = 待手动·等成员确认）照它；其余「发出去过」= 已发布
        state = str(rec.get("state")) if rec.get("state") in ("manual", "published") else "published"
        return {"state": state, "at": str(rec.get("at") or _now()), **picked}
    from poc_pharma.channels.diagnose import KINDS
    title, nxt, _a = KINDS["result_unknown"]
    return {"state": "failed", "at": _now(), "kind": "result_unknown", "error": title, "next": nxt}


async def _finalize(eid: Any, draft_id: Any, ticket: int) -> dict[str, Any] | None:
    """收尾：还标着发布中的平台定论（_settle_inflight）→ 按合并后的各平台状态重算总状态 → 解开「发布中」。
    不再依赖「草稿仍是已批准」，也不整份覆盖各平台结果（员工手动标的「已发布」不会被盖回去）。并发写入对不上 → 重读重
    算；草稿已不挂这张单 → 原样返回不动；一直对不上 → None（调用方按没理顺处理）。"""
    for _ in range(_CAS_TRIES):
        try:
            d = await cs.get(eid, draft_id)
        except cs.ContentError:
            return None
        if int(d.get("approval_id") or 0) != int(ticket):
            return d
        r = d.get("results") or {}
        seen = r.get("channels") if isinstance(r.get("channels"), dict) else None
        chans = dict(seen or {})
        for ch, x in list(chans.items()):
            if isinstance(x, dict) and x.get("state") == "publishing":
                chans[ch] = await _settle_inflight(ch, d)
        st = str(d.get("status") or "")
        new = _overall(list(d.get("channels") or []), chans)
        patch = {"channels": chans, "publishing": False}
        exp = {"channels": seen, "publishing": r.get("publishing")}
        if new != st and cs.can_transition(st, new):
            out = await cs.set_status(eid, d["id"], new, expect=[st], expect_approval=int(ticket),
                                      expect_results=exp, extra={"results": patch}, merge_results=True)
        else:
            out = await cs.merge_results(eid, d["id"], patch, expect_status=[st], expect_approval=int(ticket),
                                         expect_results=exp)
        if out is not None:
            return out
    return None


async def apply(payload: dict[str, Any], *, ticket: int, eid: Any, by: str) -> dict[str, Any]:
    """按单执行。返回 {"draft": 新草稿, "summary": 人话, "pack_note": str}。

    先「认领」（待老板确认 → 已批准待发布·带单号+指纹条件的原子写）再动手：认领不到 = 内容已改动，绝不执行；认领到了才
    调各平台，发布中给草稿打 publishing 标记——这段时间里不许再改内容、不许手动标记。每个平台发完立即落库；无论中途出什
    么事，收尾（_finalize）都会解开「发布中」并按各平台状态重算总状态。"""
    d = await _verified(payload, ticket=ticket, eid=eid)
    h = str(d["content_hash"])
    chans = list(d.get("channels") or [])
    ensure_adapters()
    has_auto = any(ch in ADAPTERS for ch in chans)
    stamp: dict[str, Any] = {"approved_by": by[:80], "approved_at": _now(),
             "channels": {ch: {"state": "manual"} if ch not in ADAPTERS else {"state": "publishing"}
                          for ch in chans}}
    if has_auto:
        stamp["publishing"] = True
    out = await cs.set_status(eid, d["id"], "approved", expect=["pending"], expect_approval=int(ticket),
                              expect_hash=h, extra={"results": stamp}, merge_results=True)
    if out is None:
        raise ContentChangedError("内容在提交后改动过")
    auto: dict[str, list[str]] = {"published": [], "failed": [], "manual": [], "tasks": []}
    if has_auto:   # 每个平台各调一次，结果逐个落；一个平台失败不影响别的平台
        claimed = out
        fin: dict[str, Any] | None = None
        try:
            for ch in chans:
                fn = ADAPTERS.get(ch)
                if fn is None:
                    continue
                try:
                    r = await fn(claimed)
                except Exception:  # noqa: BLE001 适配器自己从不抛；真抛了=不知道发没发出去 → 按结果未知
                    from poc_pharma.channels.diagnose import KINDS
                    t0, n0, _a0 = KINDS["result_unknown"]
                    r = {"ok": False, "error": t0, "next": n0, "kind": "result_unknown"}
                r = r or {}
                picked = {k: v for k, v in r.items() if k in _RESULT_KEYS}
                if r.get("manual"):      # 没连接 / 审查员不可用：没调用平台——留给人手动发（照样能下载素材包、标记已发布）
                    res = {"state": "manual", "at": _now(), **picked}
                    # 企业微信客户朋友圈：任务已推给成员、等成员确认（也按待手动记·成员确认后点「标记已发布」）
                    auto["tasks" if r.get("kind") == "moment_task_sent" else "manual"].append(ch)
                else:
                    ok = bool(r.get("ok"))
                    res = {"state": "published" if ok else "failed", "at": _now(), **picked}
                    auto["published" if ok else "failed"].append(ch)
                await _write_channel(eid, claimed["id"], int(ticket), ch, res)
        finally:
            fin = await _finalize(eid, claimed["id"], int(ticket))
        if fin is None:
            raise RuntimeError("publish finalize not written")
        out = fin
    pack_note = ""
    pack_blocked = False
    from poc_pharma.shared import content_jobs
    try:
        await content_jobs.build_share_pack(out)
    except cs.InvalidTransitionError as exc:
        if str(exc) == content_jobs.RECHECK_FAILED:
            # 出包前复查没过（提交到批准之间名单/规则变了）：手动平台一律标guard_blocked——素材包与「标记已发布」随之关掉，通知如实
            # 说，别再说「可以发布了」
            pack_blocked = True
            out = await _block_manual(eid, out) or out
        else:
            pack_note = "（素材包稍后打开时再生成）"
    except Exception:  # noqa: BLE001 素材包下载时会再按需生成，这里失败不影响「已批准」
        pack_note = "（素材包稍后打开时再生成）"
    warns = sorted({str(x.get("warn")) for x in ((out.get("results") or {}).get("channels") or {}).values()
                    if isinstance(x, dict) and x.get("warn")})
    try:   # C11-4：内容发布 → 业务视图记一笔（哪几个平台发了 / 失败 / 待手动·丢后台）
        from poc_pharma.shared import omni_events
        omni_events.published_nowait(eid, draft_id=out.get("id"), title=str(d.get("title") or ""), ticket=int(ticket),
                                     status=str(out.get("status") or ""), auto=auto,
                                     manual_left=[c for c in chans if c not in auto["published"] and c not in auto["failed"]
                                                  and c not in auto["tasks"]], by=by)
    except Exception:  # noqa: BLE001
        pass
    return {"draft": out, "summary": f"「{str(d.get('title') or '').strip()[:40] or '无标题'}」", "pack_note": pack_note,
            "auto": auto, "manual_left": [c for c in chans if c not in auto["published"] and c not in auto["failed"]
                                          and c not in auto["tasks"]],
            "warns": warns, "pack_blocked": pack_blocked}


async def _block_manual(eid: Any, d: dict[str, Any]) -> dict[str, Any] | None:
    """把还在「待手动发布」的平台标成发布前复查没过（带读到时的平台结果做条件·别人刚改过就不动）。"""
    from poc_pharma.channels import diagnose
    r = d.get("results") or {}
    chans = dict(r.get("channels") or {}) if isinstance(r.get("channels"), dict) else {}
    title, nxt, _a = diagnose.KINDS["guard_blocked"]
    changed = False
    for ch, x in list(chans.items()):
        if isinstance(x, dict) and x.get("state") == "manual" and x.get("kind") != "guard_blocked":
            chans[ch] = {**x, "kind": "guard_blocked", "error": title, "next": nxt}
            changed = True
    if not changed:
        return None
    return await cs.merge_results(eid, d["id"], {"channels": chans},
                                  expect_results={"channels": r.get("channels")})


def _names(chs: list[str]) -> str:
    return "、".join(cs.CHANNEL_LABELS.get(c, c) for c in chs)


def _approved_text(ticket: int, by: str, res: dict[str, Any]) -> str:
    """批准执行后的通知：口径原样保留；有自动发布的平台时如实列出发了哪些、哪些没发、哪些要手动。"""
    auto = res.get("auto") or {}
    head = f"✅ 发布审批单 #{ticket} 老板已批准（签名：{by}）：{res['summary']}"
    if res.get("pack_blocked"):
        blocked = ("但发布前复查没有通过：没有生成素材包，需要手动发布的平台请先不要发，到内容中心按提示修改后重新提交。")
        if not any(auto.get(k) for k in ("published", "failed", "manual", "tasks")):
            return f"{head}{blocked}"
    if not any(auto.get(k) for k in ("published", "failed", "manual", "tasks")):
        return (f"{head}可以发布了。到内容中心下载素材包，在 App 里发布后点「已发布」"
                f"{res.get('pack_note') or ''}。")
    parts = []
    if auto.get("published"):
        parts.append(f"已自动发布到 {_names(auto['published'])}。")
    if auto.get("failed"):
        parts.append(f"{_names(auto['failed'])} 自动发布没有成功，原因见内容中心。")
    if auto.get("tasks"):
        parts.append(f"{_names(auto['tasks'])}：发表任务已推给企业微信成员，成员确认后才发出；发出后到内容中心点「已发布」。")
    if res.get("manual_left") and res.get("pack_blocked"):
        parts.append(f"{_names(res['manual_left'])} 发布前复查没有通过：没有生成素材包，请先不要手动发，"
                     "到内容中心按提示修改后重新提交。")
    elif res.get("manual_left"):
        parts.append(f"{_names(res['manual_left'])} 需要手动发布：到内容中心下载素材包，发布后点「已发布」"
                     f"{res.get('pack_note') or ''}。")
    for w in res.get("warns") or []:          # 一稿多发提醒（不拦·只提醒）
        parts.append(f"提醒：{w}。")
    return head + "".join(parts)


async def rehash_ticket(ticket: int, old: str, new: str) -> bool:
    """老板在预览里当场改了平台专属选项（正文/素材/平台不变）：把待批单锁定的指纹从 old 换成 new。
    只认本类单、还在待批、指纹仍是 old 的那一张——别的情况一律不改、返回 False（调用方拒绝本次确认）。绝不抛。"""
    if not ticket or not old or not new:
        return False
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            got = await conn.fetchval(
                "UPDATE approval_requests SET payload = payload || jsonb_build_object('content_hash', $3::text) "
                "WHERE ticket_id=$1 AND agent=$4 AND status='PENDING' AND payload->>'content_hash'=$2 "
                "RETURNING ticket_id", int(ticket), str(old), str(new), AGENT)
        return got is not None
    except Exception:  # noqa: BLE001
        return False


async def _mark(ticket: int, **fields: Any) -> bool:
    """往审批单 payload 里并入执行状态。返回是否写进去了。"""
    if not ticket:
        return False
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await conn.execute(
                "UPDATE approval_requests SET payload = COALESCE(payload, '{}'::jsonb) || $2::jsonb "
                "WHERE ticket_id=$1", ticket, json.dumps(fields, ensure_ascii=False, default=str))
        return True
    except Exception:  # noqa: BLE001
        return False


def _eid_of(row: dict[str, Any]) -> Any:
    eid = row.get("enterprise_id")
    if eid is None:   # 落单时盖的企业章缺了 → 从 chat_id（dash:{eid}:…）取
        from poc_pharma.shared import tenant
        eid = tenant.eid_from_chat_id(str(row.get("chat_id") or ""))
    return eid


async def _recover(eid: Any, draft_id: Any, ticket: int, *, unlock: bool = True) -> str | None:
    """执行没有正常收尾时把草稿理顺（幂等·绝不抛）。返回：
    - "unclaimed"：草稿还停在「待老板确认」挂着这张单（认领前就出错/被打断/没在预览里确认）→ 退回草稿、清掉单号（否则
      单子已批准、草稿却待确认，老板再点确认永远 409）；
    - "unlocked"：发布中被打断 → 还标着发布中的平台先查「已发出」记录再定论、重算总状态、解开「发布中」（unlock=True 才做）；
    - "noop"：草稿已删 / 不挂这张单 / 没在发布中，不用动；
    - None：没理顺（数据库等出错）→ 调用方别记「已结束」，留给补偿巡检下次再试。"""
    try:
        try:
            d = await cs.get(eid, draft_id)
        except cs.ContentError:
            return "noop"
        if int(d.get("approval_id") or 0) != int(ticket):
            return "noop"
        if d["status"] == "pending":
            out = await cs.set_status(eid, d["id"], "draft", expect=["pending"], expect_approval=int(ticket),
                                      extra={"approval_id": None, "guard": None})
            if out is not None:
                _log("content_pub_unclaimed", ticket=int(ticket), draft=int(d["id"]))
                return "unclaimed"
            again = await cs.get(eid, d["id"])
            moved = again["status"] != "pending" or int(again.get("approval_id") or 0) != int(ticket)
            return "noop" if moved else None
        if unlock and (d.get("results") or {}).get("publishing"):
            fin = await _finalize(eid, d["id"], int(ticket))
            return "unlocked" if fin is not None else None
        return "noop"
    except Exception:  # noqa: BLE001
        return None


async def _close(ticket: int, eid: Any, payload: dict[str, Any], err: str, *, unlock: bool) -> str | None:
    """执行失败的收口：先理顺草稿，理顺了才记 exec_error（补偿巡检不再碰）；没理顺记 exec_failed_at
    （补偿巡检会接着理顺、且不再重复通知）。"""
    st = await _recover(eid, payload.get("draft_id"), ticket, unlock=unlock)
    if st is not None:
        await _mark(ticket, exec_error=err[:300])
    else:
        await _mark(ticket, exec_failed_at=_now(), exec_failed=err[:300])
    return st


async def _run(row: dict[str, Any], *, approved: bool, by: str) -> None:
    ticket = int(row.get("ticket_id") or 0)
    eid = _eid_of(row)
    p = _payload(row)
    task = str(row.get("task_text") or "")[:120]
    if not approved:
        try:
            await cs.set_status(eid, p.get("draft_id"), "rejected", expect=["pending"],
                                expect_approval=ticket,
                                extra={"results": {"rejected_by": by[:80], "rejected_at": _now(),
                                                   "reject_note": str(row.get("comment") or "")[:300]}},
                                merge_results=True)
        except Exception:  # noqa: BLE001 草稿已删/已改：驳回本身照样通知
            pass
        text = (f"↩ 发布审批单 #{ticket} 已撤回：内容在提交后修改过，改好后请重新提交。{task}" if by == WITHDRAW_BY
                else f"⛔ 发布审批单 #{ticket} 老板已驳回（签名：{by}）：{task}")
    else:
        if ticket in _RUNNING:      # 本进程里这张单已经在执行（重复分派）：什么都不做
            return
        # Argus 紧急锁定：对外发布暂停——不执行、不记「开始执行」（单子留在已批准待执行），补偿巡检每 5 分钟再看一次，解锁后自动
        # 接着发；一小时内只通知一次
        try:
            from poc_pharma.shared import lockdown
            _locked = await lockdown.is_locked(eid)
        except Exception:  # noqa: BLE001
            _locked = False
        if _locked:
            if time.time() - _LOCK_NOTIFIED.get(ticket, 0.0) > 3600:
                _LOCK_NOTIFIED[ticket] = time.time()
                await _notify(f"⏸ 发布审批单 #{ticket} 暂未执行：{lockdown.PUBLISH_PAUSED}", eid)
            return
        _LOCK_NOTIFIED.pop(ticket, None)
        # 「开始执行」标记写不进去就不执行（否则执行完也写不进「已执行」，补偿巡检会再执行一遍）
        if not await _mark(ticket, exec_started_at=_now()):
            if time.time() - _DEFER_NOTIFIED.get(ticket, 0.0) > 3600:   # 补偿巡检每 5 分钟重试：一小时内只通知一次
                _DEFER_NOTIFIED[ticket] = time.time()
                await _notify(f"⚠ 发布审批单 #{ticket} 暂未执行：系统暂时记录不了执行状态，稍后会自动重试。", eid)
            return
        _DEFER_NOTIFIED.pop(ticket, None)
        _RUNNING.add(ticket)
        try:
            res = await apply(p, ticket=ticket, eid=eid, by=by)
            if not await _mark(ticket, executed_at=_now()):
                await _mark(ticket, executed_at=_now())   # 再试一次；仍写不进，补偿巡检按草稿状态补记、不误报中断
            text = _approved_text(ticket, by, res)
        except NotPreviewedError:
            st = await _close(ticket, eid, p, "需老板在内容中心预览里确认", unlock=False)
            text = (f"⚠ 发布审批单 #{ticket} 没有执行：对外发布要由老板在内容中心预览里确认，这张单不是在预览里确认的。"
                    + ("这条内容已退回草稿，请重新提交，再请老板在预览里确认。" if st == "unclaimed"
                       else "请到内容中心核对后重新提交。"))
        except ContentChangedError as exc:
            st = await _close(ticket, eid, p, f"内容已改动：{exc}", unlock=False)
            # 开头别用「审批单 #N 老板已批准」句式——通知中心会把它识别成「已批准」
            text = f"⚠ 发布审批单 #{ticket} 没有执行：内容已改动，请重新提交（{exc}）。老板已批准（签名：{by}）。"
        except Exception:  # noqa: BLE001 执行失败：固定人话（异常原文不进通知）
            st = await _close(ticket, eid, p, "执行失败", unlock=True)
            text = (f"⚠ 发布审批单 #{ticket} 执行失败：系统出了点问题。老板已批准（签名：{by}）。"
                    + ("这条内容还没有发出去，已退回草稿，请重新提交。" if st == "unclaimed"
                       else "请到内容中心核对各平台的状态，没有发出去的平台可以重新提交。"))
        finally:
            _RUNNING.discard(ticket)
    comment = str(row.get("comment") or "").strip()
    if comment and by != WITHDRAW_BY:
        text += f"（老板备注：{comment[:120]}）"
    await _notify(text, eid)


async def _notify(text: str, eid: Any) -> None:
    try:
        from poc_pharma.shared.rx_scrub import scrub_text
        text = await scrub_text(text)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(text, from_agent=AGENT, eid=eid)   # 来源写代号（通知中心按代号显示「内容中心」）
    except Exception:  # noqa: BLE001
        pass


def _log(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


async def drain(timeout: float = 900.0) -> None:
    """等本进程里的执行任务跑完（命令行批复 / 预览里的确认按钮用）。"""
    if _BG:
        await asyncio.wait(list(_BG), timeout=timeout)


async def _finished(eid: Any, payload: dict[str, Any], ticket: int) -> bool:
    """开始了、没记上「已执行」的单，草稿上看其实已经执行完了吗（挂着这张单、不在待确认、没在发布中）——
    执行完了只是「已执行」没写进去，不能误报「执行中断」。"""
    try:
        d = await cs.get(eid, payload.get("draft_id"))
    except Exception:  # noqa: BLE001
        return False
    return int(d.get("approval_id") or 0) == int(ticket) and d["status"] != "pending" \
        and not (d.get("results") or {}).get("publishing")


async def sweep_unexecuted(min_age_s: int = 180) -> int:
    """补偿：①已批准但没执行完的单——没开始过的补跑（批准超过 24 小时的不补跑·只通知）；开始了没结束的只理顺不重跑
    （发帖绝不重复）；②已驳回但草稿还停在「待老板确认」的——补置已驳回。返回处理了几张。"""
    n = 0
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT ticket_id, agent, chat_id, task_text, requester, enterprise_id, decided_by, comment, payload, "
                "EXTRACT(EPOCH FROM (NOW() - decided_at))::bigint AS age_s "
                "FROM approval_requests WHERE agent=$1 AND status='APPROVED' "
                "AND decided_at < NOW() - ($2 * interval '1 second') "
                "AND NOT (COALESCE(payload, '{}'::jsonb) ?| ARRAY['executed_at','exec_error']) "
                "ORDER BY ticket_id LIMIT 20", AGENT, int(min_age_s))
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows:
        row = dict(r)
        ticket = int(row["ticket_id"])
        if ticket in _RUNNING:   # 本进程里还在发（视频上传/平台处理可能要几分钟）：不是被打断，别误报
            continue
        p = _payload(row)
        eid = _eid_of(row)
        task = str(row.get("task_text") or "")[:80]
        if "exec_started_at" in p:
            if await _finished(eid, p, ticket):            # 其实执行完了：补记「已执行」，不通知
                if await _mark(ticket, executed_at=_now(), exec_repaired=True):
                    n += 1
                continue
            st = await _recover(eid, p.get("draft_id"), ticket, unlock=True)
            if st is None:                                 # 没理顺：先别记结束，下次再试（不通知）
                continue
            if not await _mark(ticket, exec_error=str(p.get("exec_failed") or "执行中断")[:300]):
                continue                                   # 记不上：下次再试（别每 5 分钟通知一遍）
            if "exec_failed_at" not in p:                  # 执行失败时已经通知过的不再通知
                tail = ("这条内容还没有发出去，已退回草稿，请到内容中心重新提交" if st == "unclaimed"
                        else "请到内容中心核对这条内容的状态，必要时重新提交")
                await _notify(f"⚠ 发布审批单 #{ticket} 执行中断（系统重启），没有重复执行。{tail}：{task}", eid)
        elif int(row.get("age_s") or 0) > SWEEP_MAX_AGE_S:
            # 批准后很久都没开始（系统停机等）——不补发过期内容，退回草稿请人重新提交
            st = await _recover(eid, p.get("draft_id"), ticket, unlock=False)
            if st is None or not await _mark(ticket, exec_error="批准后超过时限未执行"):
                continue
            hours = max(1, SWEEP_MAX_AGE_S // 3600)
            await _notify(f"⚠ 发布审批单 #{ticket} 没有执行：老板批准后超过 {hours} 小时一直没能执行（系统可能停机过），"
                          f"为防止发出过期内容，这次不会自动发布。请到内容中心核对内容后重新提交：{task}", eid)
        else:
            await _run(row, approved=True, by=str(row.get("decided_by") or "老板"))
        n += 1
    try:
        stale = await cs._backend.pending_rejected(min_age_s)
    except Exception:  # noqa: BLE001
        stale = []
    for s in stale:
        try:
            await cs.set_status(s["eid"], s["id"], "rejected", expect=["pending"],
                                expect_approval=int(s["ticket_id"]))
            n += 1
        except Exception:  # noqa: BLE001
            pass
    return n


async def sweep_loop(interval_s: int = 300) -> None:
    await asyncio.sleep(75)
    while True:
        try:
            await sweep_unexecuted()
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(interval_s)
