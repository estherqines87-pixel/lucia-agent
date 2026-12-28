"""线下面谈记录：手机录面谈 → 分人转写 → 整理纪要 → 建跟进待办；客户资料更新走确认卡。

流程：
  1. 上传录音（接口存到本机临时文件·0600）→ 建一条 `meeting`（status=processing）→ 后台处理，前端轮询；
  2. 录音分人：调 的 `shared/diarize.diarize(path, enterprise_id=…)`（每段 {speaker, start, end, text}·失败 []）——本批
     只按签名调用，**不实现它**；那个模块还没合进来时如实回「录音分人暂未开放」。临时录音处理完立刻删，**原始录音不留
     存**；
  3. 整理纪要：转写当资料（注入中和）交 `biz_llm.structure` 出 JSON（总述 / 各人要点 / 客户情况建议 / 待办 / 会上提到的问题），
     全部字符串过价格红线文本侧 rx_scrub；
  4. 待办自动建成本人的 `todo`（有日期的到点提醒一次·通知中心点名给本人）；
  5. 客户资料只给「建议」：本人点「更新客户资料」→ 确认卡 → 确认后调客户画像能力同一个函数（Iris 的 update_customer_profile），
     并记一次「最近联系」；没有「客户资料与跟进」能力的人点了也办不成（与对话里同一道权限）。
可见范围：录音转写是谈话原文——本人看自己的；老板能看全部（经理与员工只看自己的·与聊天原文同口径）。
转写原文按 FACE_MEETING_KEEP_DAYS（默认 180 天）到期只删转写、留纪要；删账号整条删（biz_store.PERSONAL_KINDS）。
总开关 FF_FACE_MEETING（企业级·出厂开）。
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

FLAG = "FF_FACE_MEETING"
KIND = "meeting"
TODO = "todo"
MAX_SEGMENTS = 800
MAX_TRANSCRIPT = 120_000
PURPOSE = "meeting_notes"

MSG = {
    "off": "线下面谈记录功能已关闭（老板可在「助手与自动化」页打开）",
    "no_diarize": "录音分人暂未开放（服务端还没装好），这次没能整理",
    "empty": "没能从录音里识别出讲话内容，请换一段清楚些的录音再试",
    "llm": "纪要没整理出来（AI 同事暂时不可用），转写原文已保存，可以稍后点「重新整理」",
    "not_found": "没有这条面谈记录",
    "too_big": "录音太大了，请分段上传（单个文件最多 200MB）",
    "busy": "还在整理中，请稍等",
    "no_customer": "请先填客户名",
    "no_fields": "没有要更新的客户资料",
    "no_cap": "你没有「客户资料与跟进」这项能力，客户资料改不了（请找老板开通）",
    "todo_nf": "没有这条待办",
    "stuck": "这次整理中断了，录音没有保留，请重新上传",
}

_SYSTEM = content_text("business.face_meeting_sys")


class MeetingError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def keep_days() -> int:
    try:
        return max(7, int(os.getenv("FACE_MEETING_KEEP_DAYS", "180")))
    except ValueError:
        return 180


def max_bytes() -> int:
    try:
        return max(1, int(os.getenv("FACE_MEETING_MAX_MB", "200"))) * 1024 * 1024
    except ValueError:
        return 200 * 1024 * 1024


def _diarize_fn() -> Any:
    """的录音分人（shared/diarize·签名见共同规矩）；没合进来 → None。"""
    try:
        from poc_pharma.shared import diarize  # type: ignore[attr-defined]
        return getattr(diarize, "diarize", None)
    except Exception:  # noqa: BLE001
        return None


def _fmt_t(sec: Any) -> str:
    try:
        s = int(float(sec))
    except (TypeError, ValueError):
        s = 0
    return f"{s // 60:02d}:{s % 60:02d}"


def clean_segments(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    total = 0
    for seg in raw if isinstance(raw, list) else []:
        if not isinstance(seg, dict):
            continue
        text = re.sub(r"\s+", " ", str(seg.get("text") or "")).strip()
        if not text:
            continue
        spk = re.sub(r"\s+", "", str(seg.get("speaker") or "说话人"))[:20] or "说话人"
        total += len(text)
        if total > MAX_TRANSCRIPT or len(out) >= MAX_SEGMENTS:
            break
        out.append({"speaker": spk, "start": float(seg.get("start") or 0), "end": float(seg.get("end") or 0),
                    "text": text})
    return out


def transcript(segs: list[dict[str, Any]], names: dict[str, str] | None = None) -> str:
    names = names or {}
    return "\n".join(f"[{_fmt_t(s['start'])}] {names.get(s['speaker'], s['speaker'])}：{s['text']}" for s in segs)


def _today_line() -> str:
    try:
        from poc_pharma.shared import clock
        return f"【今天】{clock.now_local().strftime('%Y-%m-%d')}\n"
    except Exception:  # noqa: BLE001
        return f"【今天】{_now().strftime('%Y-%m-%d')}\n"


def _due_of(s: Any) -> datetime | None:
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", str(s or "").strip())
    if not m:
        return None
    try:
        d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), 1, 0, tzinfo=UTC)   # 当地早上前后提醒
    except ValueError:
        return None
    return d if d > _now() - timedelta(days=1) else None


def _clip(v: Any, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def normalize_notes(res: dict[str, Any] | None) -> dict[str, Any]:
    """模型 JSON → 只留认得的字段、截长（绝不信任结构）。"""
    from poc_pharma.db.customer_profile import PROFILE_FIELDS
    r = res or {}
    by = []
    for it in (r.get("by_speaker") or [])[:12]:
        if isinstance(it, dict):
            pts = [_clip(p, 300) for p in (it.get("points") or [])[:12] if _clip(p, 300)]
            by.append({"speaker": _clip(it.get("speaker"), 20), "points": pts})
    cust = r.get("customer") if isinstance(r.get("customer"), dict) else {}
    sug = cust.get("suggest") if isinstance(cust.get("suggest"), dict) else {}
    todos = []
    for it in (r.get("todos") or [])[:20]:
        if isinstance(it, dict) and _clip(it.get("text"), 300):
            todos.append({"text": _clip(it.get("text"), 300), "due": _clip(it.get("due"), 10)})
    return {"title": _clip(r.get("title"), 40), "summary": _clip(r.get("summary"), 2000), "by_speaker": by,
            "customer": {"name": _clip(cust.get("name"), 100),
                         "suggest": {k: _clip(v, 300) for k, v in sug.items() if k in PROFILE_FIELDS and _clip(v, 300)}},
            "todos": todos, "issues": [_clip(x, 200) for x in (r.get("issues") or [])[:20] if _clip(x, 200)]}


# ── 建单 / 处理 ────────────────────────────────────────────────────────────────
_SEM: dict[Any, asyncio.Semaphore] = {}
_TASKS: set[asyncio.Task] = set()


async def start(user: dict[str, Any], path: str, *, title: str = "", customer: str = "") -> int:
    """建一条处理中的面谈记录并在后台处理（调用方已过积分闸并钉好计费上下文·后台任务继承它）。"""
    from poc_pharma.shared import biz_store
    eid, uid = user.get("enterprise_id"), int(user.get("user_id") or 0)
    did = await biz_store.store().insert(KIND, eid, {"title": _clip(title, 40), "customer_hint": _clip(customer, 100),
                                                     "names": {}}, status="processing", owner_uid=uid or None,
                                         ref=_clip(customer, 80))
    task = asyncio.get_running_loop().create_task(_process_safe(eid, uid, did, path))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return did


async def _process_safe(eid: Any, uid: int, did: int, path: str) -> None:
    try:
        sem = _SEM.setdefault(eid, asyncio.Semaphore(2))
        async with sem:
            await process(eid, uid, did, path)
    except Exception as exc:  # noqa: BLE001
        await _fail(eid, did, MSG["llm"] if isinstance(exc, MeetingError) else MSG["empty"])
    finally:
        try:
            os.remove(path)          # 原始录音不留存
        except OSError:
            pass


async def _fail(eid: Any, did: int, why: str) -> None:
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(KIND, eid, did)
    if doc:
        await biz_store.store().update(KIND, eid, did, {"status": "failed", "data": {**doc["data"], "error": why}})


async def process(eid: Any, uid: int, did: int, path: str) -> None:
    from poc_pharma.shared import biz_store
    fn = _diarize_fn()
    if fn is None:
        await _fail(eid, did, MSG["no_diarize"])
        return
    try:
        segs = clean_segments(await fn(path, enterprise_id=int(eid) if eid is not None else 0))
    except Exception:  # noqa: BLE001 - 分人失败按签名约定当 []
        segs = []
    if not segs:
        await _fail(eid, did, MSG["empty"])
        return
    doc = await biz_store.store().get(KIND, eid, did)
    # 分人转写是要落库、详情里原样给人看的谈话原文——口头报的受管制品价格原来照存照给。落库前每段过价格红线（biz_llm.scrub：
    # 每段 rx_scrub + 整份宽名单判定、命中逐段抹价·读不到名单从严）并按字段加密；第一次整理交模型的材料仍用原文（只进模型、
    # 不落库），纪要出来照旧再过一遍价格红线。
    from poc_pharma.shared import compute_guard
    names = await compute_guard.restricted_names()
    data = {**(doc or {}).get("data", {}), "segments": biz_store.seal(await scrub_segments(segs, names=names)),
            "speakers": sorted({s["speaker"] for s in segs})}
    if names is not None and _seg_hit(segs, names):
        data["rx_hit"] = True        # 列表页按此刻名单重判时也认这一条（转写在列表里不解密·名单读不到不记：免得一次读库失败永久误判）
    await biz_store.store().update(KIND, eid, did, {"data": data})
    await summarize(eid, uid, did, raw_segments=segs)


_UNSET: Any = object()


def _seg_hit(segs: list[dict[str, Any]], names: set[str] | None) -> bool:
    from poc_pharma.shared import compute_guard
    return compute_guard.rx_hit([str(s.get("text") or "") for s in segs], names)


async def scrub_segments(segs: list[dict[str, Any]], *, names: Any = _UNSET,
                         context: Any = ()) -> list[dict[str, Any]]:
    """转写各段的文字过价格红线（整份判定、逐段抹·起命中连裸数字一起抹）；说话人 / 时间不动。"""
    from poc_pharma.shared import biz_llm
    kw: dict[str, Any] = {} if names is _UNSET else {"names": names}
    texts = await biz_llm.scrub([str(s.get("text") or "") for s in segs], context=context, **kw)
    return [{**s, "text": t} for s, t in zip(segs, texts, strict=True)]


def stored_segments(data: dict[str, Any]) -> list[dict[str, Any]]:
    """库里的转写（加密的解开·老数据原样·解不开 → 空）。"""
    from poc_pharma.shared import biz_store
    v = biz_store.unseal((data or {}).get("segments"), [])
    return v if isinstance(v, list) else []


async def summarize(eid: Any, uid: int, did: int, *, raw_segments: list[dict[str, Any]] | None = None) -> bool:
    """按现有转写（与改过的说话人名）整理纪要 + 建待办。成功 → True。
    raw_segments：刚转写完的原文（只交模型·不落库）；不给 →「重新整理」用库里那份（已过价格红线）。"""
    from poc_pharma.shared import biz_llm, biz_store
    doc = await biz_store.store().get(KIND, eid, did)
    if not doc:
        return False
    data = dict(doc["data"])
    from poc_pharma.shared import compute_guard
    names = await compute_guard.restricted_names()
    segs = raw_segments or stored_segments(data)
    if not segs:
        await _fail(eid, did, MSG["empty"])
        return False
    if raw_segments is None:
        # （xa）：「重新整理」读库里那份转写——它是落库那一刻按当时名单抹的；按此刻名单再过一遍再交模型，抹出了新东西就顺手写回
        # （库里那份只会越来越严）
        again = await scrub_segments(segs, names=names)
        if again != segs:
            data["segments"] = biz_store.seal(again)
            segs = again
    if names is not None and _seg_hit(segs, names):
        data["rx_hit"] = True
    material, flagged = biz_llm.as_material(transcript(segs, data.get("names") or {}), MAX_TRANSCRIPT)
    hint = f"（记录人说客户是：{data['customer_hint']}）\n" if data.get("customer_hint") else ""
    res = await biz_llm.structure(eid, _SYSTEM + "\n" + _today_line() + hint, material, purpose=PURPOSE,
                                  tag="transcript")
    if res is None:
        data["error"] = MSG["llm"]
        await biz_store.store().update(KIND, eid, did, {"status": "failed", "data": data})
        return False
    # （xa）：纪要与转写一起判——转写里说了品名、纪要里只写了「报价 128 块」（模型没写品名）也要抹
    seg_texts = [str(s.get("text") or "") for s in segs]
    notes = await biz_llm.scrub(normalize_notes(res), names=names, context=seg_texts,
                                force=bool(data.get("rx_hit")))
    if names is not None and compute_guard.rx_hit([*biz_llm._strings(notes), *seg_texts], names):
        data["rx_hit"] = True
    if not notes["customer"]["name"] and data.get("customer_hint"):
        notes["customer"]["name"] = data["customer_hint"]
    data.update({"notes": notes, "flagged": bool(flagged), "error": "", "summarized_at": _now().isoformat()})
    if not data.get("title"):
        data["title"] = notes["title"] or "线下面谈"
    old = [t for t in await biz_store.store().list(TODO, eid, ref=f"m{did}", limit=50)]
    for t in old:                                     # 重新整理：上次自动建、还没做的待办换成这次的
        if t.get("status") == "open":
            await biz_store.store().delete(TODO, eid, t["id"])
    for td in notes["todos"]:
        await biz_store.store().insert(TODO, eid, {"text": td["text"], "customer": notes["customer"]["name"],
                                                   "meeting_id": did, "due": td["due"]},
                                       status="open", owner_uid=uid or None, ref=f"m{did}", due_at=_due_of(td["due"]))
    await biz_store.store().update(KIND, eid, did, {"status": "ready", "data": data,
                                                    "ref": _clip(notes["customer"]["name"], 80)})
    await _notify(eid, uid, f"面谈纪要已整理好：{data['title']}（{len(notes['todos'])} 条待办）")
    # C11-4：业务视图记一笔（只有标题与条数·纪要正文不进）
    from poc_pharma.shared import omni_events
    omni_events.meeting_nowait(eid, did, uid=uid or None, customer=str(notes["customer"]["name"] or ""),
                               title=str(data.get("title") or ""), todos=len(notes["todos"]), issues=len(notes["issues"]))
    try:   # 会上提到的问题交给会议问题跟踪（有这个模块时）
        from poc_pharma.shared import meeting_issues
        await meeting_issues.ingest(eid, notes["issues"], source=f"面谈：{data['title']}", owner_uid=uid or None)
    except Exception:  # noqa: BLE001
        pass
    return True


async def _notify(eid: Any, uid: int, text: str) -> None:
    if not uid:
        return
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(text, from_agent="client", eid=eid, to_uid=int(uid))
    except Exception:  # noqa: BLE001
        pass


# ── 读 / 改 ───────────────────────────────────────────────────────────────────
def can_see(user: dict[str, Any], doc: dict[str, Any]) -> bool:
    return user.get("role") == "boss" or int(doc.get("owner_uid") or -1) == int(user.get("user_id") or -2)


def view(doc: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    d = doc.get("data") or {}
    notes = d.get("notes") or {}
    out = {"id": doc["id"], "status": doc.get("status"), "title": d.get("title") or "", "customer": doc.get("ref") or "",
           "summary": notes.get("summary", ""), "todos": len(notes.get("todos") or []), "error": d.get("error") or "",
           "created_at": biz_store.iso(doc.get("created_at")), "owner_uid": doc.get("owner_uid")}
    if full:
        names = d.get("names") or {}
        out.update({"notes": notes, "speakers": d.get("speakers") or [], "names": names, "flagged": bool(d.get("flagged")),
                    "segments": [{**s, "speaker_name": names.get(s["speaker"], s["speaker"])}
                                 for s in stored_segments(d)],
                    "segments_pruned": bool(d.get("segments_pruned"))})
    return out


async def view_now(doc: dict[str, Any], *, full: bool = False, names: Any = _UNSET) -> dict[str, Any]:
    """接口用的 view：读出时按**此刻**的受管制名单再过一遍价格红线（xa）。

    库里那份是落库那一刻按当时名单抹的——名单后来加了品名、或修复前落的库，详情 / 「重新整理」读出来照样带价。
    整份（标题 / 客户 / 纪要 / 转写各段·落库时判过命中的也算）判一次，命中逐条抹（价格写法 + 裸数字）。
    列表页（full=False）不解密转写：用纪要 + 标题 + 客户 + 落库时的命中标记判。没命中 = 与 view() 一样。"""
    from poc_pharma.shared import biz_llm, compute_guard
    out = view(doc, full=full)
    if names is _UNSET:
        names = await compute_guard.restricted_names()
    d = doc.get("data") or {}
    notes = d.get("notes") or {}
    seg_texts = [str(s.get("text") or "") for s in out.get("segments") or []] if full else []
    pack = {"title": out["title"], "customer": out["customer"], "summary": out["summary"],
            "notes": notes if full else {}, "segments": seg_texts}
    ctx = [] if full else biz_llm._strings(notes)
    got = await biz_llm.scrub(pack, names=names, context=ctx, force=bool(d.get("rx_hit")))
    out.update({"title": got["title"], "customer": got["customer"], "summary": got["summary"]})
    if full:
        out["notes"] = got["notes"]
        out["segments"] = [{**sg, "text": t} for sg, t in zip(out["segments"], got["segments"], strict=True)]
    return out


async def get_for(user: dict[str, Any], did: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(KIND, user.get("enterprise_id"), int(did))
    if not doc or not can_see(user, doc):
        raise MeetingError(MSG["not_found"])
    return doc


async def rename_speakers(user: dict[str, Any], did: int, names: dict[str, str]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await get_for(user, did)
    known = set((doc["data"] or {}).get("speakers") or [])
    clean = {k: _clip(v, 20) for k, v in (names or {}).items() if k in known and _clip(v, 20)}
    data = {**doc["data"], "names": clean}
    await biz_store.store().update(KIND, user.get("enterprise_id"), doc["id"], {"data": data})
    return await view_now({**doc, "data": data}, full=True)


async def remove(user: dict[str, Any], did: int) -> None:
    from poc_pharma.shared import biz_store, omni_link
    doc = await get_for(user, did)
    await biz_store.store().delete(KIND, user.get("enterprise_id"), doc["id"])
    omni_link.forget_ref_nowait(user.get("enterprise_id"), f"meeting:{int(doc['id'])}:", by="meeting_deleted")   # C11-5


async def propose_profile(user: dict[str, Any], did: int, customer: str, fields: dict[str, Any]) -> dict[str, Any]:
    """「更新客户资料」→ 确认卡（页面用·不进任何对话）。确认后由 apply_profile 执行。"""
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.db.customer_profile import LABELS, PROFILE_FIELDS
    doc = await get_for(user, did)
    name = _clip(customer, 100)
    if not name:
        raise MeetingError(MSG["no_customer"])
    clean = {k: _clip(v, 300) for k, v in (fields or {}).items() if k in PROFILE_FIELDS and _clip(v, 300)}
    if not clean:
        raise MeetingError(MSG["no_fields"])
    # （xa）：客户资料建议与这次面谈（客户名 / 纪要 / 转写）一起判——面谈谈的是受管制品，建议里的数字也抹
    d = doc.get("data") or {}
    clean = await _scrub_dict(clean, context=[name, *_doc_texts(d)], force=bool(d.get("rx_hit")))
    lines = [f"客户：{name}"] + [f"{LABELS[k]} → {v[:120]}" for k, v in clean.items()] + ["同时记一次「最近联系」"]
    return await sa.propose_card(user, "face_meeting_apply", {"meeting_id": int(did), "customer": name, "fields": clean},
                                 f"更新客户资料：{name}", lines)


def _doc_texts(d: dict[str, Any]) -> list[str]:
    from poc_pharma.shared import biz_llm
    return [str(d.get("title") or ""), *biz_llm._strings(d.get("notes") or {}),
            *(str(s.get("text") or "") for s in stored_segments(d))]


async def _scrub_dict(d: dict[str, str], *, context: Any = (), force: bool = False) -> dict[str, str]:
    from poc_pharma.shared import biz_llm
    return await biz_llm.scrub(d, context=context, force=force)


async def apply_profile(user: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """确认卡执行：认本人 + 能力权限（与对话里同一道）→ 调客户画像能力同一个函数 + 记最近联系。"""
    from poc_pharma.shared import operator_context, rbac
    await get_for(user, int(params.get("meeting_id") or 0))
    tok_w = operator_context.current_web_uid.set(str(user.get("user_id") or ""))
    tok_o = operator_context.current_operator.set(str(user.get("open_id") or ""))
    try:
        if not rbac.can_use("update_customer_profile"):
            raise MeetingError(MSG["no_cap"])
        from poc_pharma.agents.client.capabilities.customer_profile import update_customer_profile
        res = await update_customer_profile(str(params.get("customer") or ""), **dict(params.get("fields") or {}))
    finally:
        operator_context.current_web_uid.reset(tok_w)
        operator_context.current_operator.reset(tok_o)
    if isinstance(res, dict) and res.get("error"):
        raise MeetingError(str(res["error"]))
    try:
        from poc_pharma.shared import customer_touch
        await customer_touch.touch_contact(str(params.get("customer") or ""), eid=user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "result": res}


# ── 待办 ──────────────────────────────────────────────────────────────────────
async def my_todos(user: dict[str, Any], *, include_done: bool = False) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    st = None if include_done else ("open",)
    rows = await biz_store.store().list(TODO, user.get("enterprise_id"), owner_uid=int(user.get("user_id") or 0),
                                        status=st, limit=200)
    return [{"id": r["id"], "status": r["status"], "text": r["data"].get("text", ""),
             "customer": r["data"].get("customer", ""), "due": r["data"].get("due", ""),
             "meeting_id": r["data"].get("meeting_id"), "created_at": biz_store.iso(r.get("created_at"))} for r in rows]


async def todo_done(user: dict[str, Any], tid: int, done: bool = True) -> None:
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(TODO, user.get("enterprise_id"), int(tid))
    if not doc or int(doc.get("owner_uid") or -1) != int(user.get("user_id") or -2):
        raise MeetingError(MSG["todo_nf"])
    await biz_store.store().update(TODO, user.get("enterprise_id"), doc["id"],
                                   {"status": "done" if done else "open", **({"due_at": None} if done else {})})


async def remind_due() -> int:
    """到期待办提醒一次（通知中心点名给本人）；提醒过就清掉提醒时间。返回提醒条数。"""
    from poc_pharma.shared import biz_store
    n = 0
    for r in await biz_store.store().due(TODO, _now(), status=("open",), limit=200):
        await biz_store.store().update(TODO, r["enterprise_id"], r["id"], {"due_at": None})
        if r.get("owner_uid"):
            await _notify(r["enterprise_id"], int(r["owner_uid"]), f"待办到期：{r['data'].get('text', '')}")
            n += 1
    return n


def stuck_hours() -> int:
    try:
        return max(1, int(os.getenv("FACE_MEETING_STUCK_HOURS", "6")))
    except ValueError:
        return 6


async def prune_old() -> int:
    """转写原文到期只删转写、留纪要；卡在「整理中」超过 FACE_MEETING_STUCK_HOURS（默认 6 小时）的转「没整理成」。返回处理条数。

    原来每家企业只扫最新 2000 条、只扫 ready / failed——更早的转写永远删不掉，「整理中」（处理到一半服务重启）的那条连
    同转写永远留着。现在库里按 created_at 早于期限的分页扫全量；卡住的先转 failed（有转写 = 可以「重新整理」·没有 = 请
    重新上传），到期再照样只删转写。"""
    from poc_pharma.shared import biz_store
    st = biz_store.store()
    cutoff = _now() - timedelta(days=keep_days())
    stuck = _now() - timedelta(hours=stuck_hours())
    n, after = 0, 0
    while True:
        page = await st.list_before(KIND, stuck, after_id=after, limit=500)
        if not page:
            break
        for r in page:
            after = max(after, int(r["id"]))
            data, status = dict(r.get("data") or {}), r.get("status")
            fields: dict[str, Any] = {}
            if status == "processing":
                status = "failed"
                data["error"] = MSG["llm"] if stored_segments(data) else MSG["stuck"]
                fields["status"] = status
            ca = r.get("created_at")
            if status in ("ready", "failed") and isinstance(ca, datetime) and ca < cutoff and data.get("segments"):
                data.update({"segments": [], "segments_pruned": True})
            if fields or data != (r.get("data") or {}):
                await st.update(KIND, r["enterprise_id"], r["id"], {**fields, "data": data})
                n += 1
        if len(page) < 500:
            break
    return n


async def loop() -> None:
    """main 后台：每 10 分钟提醒到期待办；每天删一次到期转写。FACE_MEETING_LOOP_SEC=0 关。"""
    try:
        every = int(os.getenv("FACE_MEETING_LOOP_SEC", "600"))
    except ValueError:
        every = 600
    if every <= 0:
        return
    last_prune = 0.0
    import time
    while True:
        await asyncio.sleep(every)
        try:
            await remind_due()
            if time.monotonic() - last_prune > 86400:
                await prune_old()
                last_prune = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            print(f"[面谈纪要] 后台一轮跳过: {type(exc).__name__}")
