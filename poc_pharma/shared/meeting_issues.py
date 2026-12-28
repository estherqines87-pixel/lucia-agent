"""会议问题跟踪闭环：会上反复出现的问题有没有解决。

问题从三处进来：线下面谈纪要里「会上提到的问题」（shared/face_meeting 整理完自动交过来）、老板 / 经理贴一份会议记录
（模型只把「还没解决的问题」挑出来·积分明细「会议纪要整理」）、手动加一条。
每进来一条先找「是不是同一个问题」（去标点后按两字片段的重合度·不调模型）：
  · 是 → 次数 +1、记一次出现（时间 + 哪次会）；之前标了「已解决」的 → 改成「又出现了」并提醒负责人（没有负责人提醒老板）；
  · 不是 → 新建一条「未解决」。
出现到第 3 次还没解决 → 提醒一次（负责人或老板）。老板 / 经理可以派负责人、标解决（写一句怎么解决的）、重新打开。
看得到全部的是老板和经理；其他人只看派给自己的。总开关 FF_MEETING_ISSUES（企业级·出厂开）。
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

FLAG = "FF_MEETING_ISSUES"
KIND = "issue"
SIMILAR = 0.5
REPEAT_ALERT = 3
STATUS = ("open", "resolved", "recurring")

MSG = {
    "off": "会议问题跟踪功能已关闭（老板可在「助手与自动化」页打开）",
    "not_found": "没有这个问题",
    "empty": "请写一句问题是什么",
    "notes": "请贴一段会议记录",
    "llm": "没能从这份记录里挑出问题（AI 同事暂时不可用），可以稍后再试或手动加",
    "role": "只有老板和经理能做这一步",
    "bad_user": "这个人不在本公司的账号里，或已停用",
}

_SYSTEM = content_text("business.meeting_issues_sys")


class IssueError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text or "").lower())


def _grams(s: str) -> set[str]:
    n = norm(s)
    return {n[i:i + 2] for i in range(max(1, len(n) - 1))} if n else set()


def similarity(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


async def ingest(eid: Any, issues: list[str], *, source: str = "", owner_uid: int | None = None) -> list[int]:
    """一批问题进来（去重合并 / 新建 / 已解决的又出现了就重新打开）。开关关 → []。绝不抛。"""
    out: list[int] = []
    try:
        from poc_pharma.shared import biz_store, runtime_flags, rx_scrub
        if not runtime_flags.is_on_for(eid, FLAG):
            return []
        existing = await biz_store.store().list(KIND, eid, limit=1000)
        for raw in issues or []:
            text = re.sub(r"\s+", " ", str(raw or "")).strip()[:200]
            if len(norm(text)) < 2:
                continue
            text = await rx_scrub.scrub_text(text)
            best, score = None, 0.0
            for d in existing:
                s = similarity(text, (d.get("data") or {}).get("text", ""))
                if s > score:
                    best, score = d, s
            occ = {"at": _now().isoformat(), "source": str(source or "")[:60]}
            if best is not None and score >= SIMILAR:
                data = dict(best["data"])
                data["count"] = int(data.get("count") or 1) + 1
                data["occurrences"] = (list(data.get("occurrences") or []) + [occ])[-30:]
                status = best.get("status")
                alert = ""
                if status == "resolved":
                    status = "recurring"
                    alert = f"标了「已解决」的问题又在会上出现了：{data.get('text', '')}（第 {data['count']} 次）"
                elif data["count"] == REPEAT_ALERT and not data.get("alerted"):
                    alert = f"这个问题已经在会上出现 {REPEAT_ALERT} 次还没解决：{data.get('text', '')}"
                    data["alerted"] = True
                await biz_store.store().update(KIND, eid, best["id"], {"data": data, "status": status})
                best.update(data=data, status=status)
                if alert:
                    await _tell(eid, best.get("owner_uid"), alert)
                out.append(int(best["id"]))
            else:
                data = {"text": text, "count": 1, "occurrences": [occ], "resolution": "", "created_by": owner_uid}
                did = await biz_store.store().insert(KIND, eid, data, status="open", owner_uid=None)
                existing.append({"id": did, "data": data, "status": "open", "owner_uid": None})
                out.append(did)
    except Exception as exc:  # noqa: BLE001
        print(f"[会议问题] 这批没记上: {type(exc).__name__}")
    return out


async def from_notes(user: dict[str, Any], title: str, text: str) -> list[int]:
    """贴一份会议记录 → 模型挑出没解决的问题 → ingest。调用方已过积分闸并钉好计费。"""
    from poc_pharma.shared import biz_llm
    if user.get("role") not in ("boss", "manager"):
        raise IssueError(MSG["role"])
    if not str(text or "").strip():
        raise IssueError(MSG["notes"])
    material, _flag = biz_llm.as_material(text, 40_000)
    res = await biz_llm.structure(user.get("enterprise_id"), _SYSTEM, material, purpose="meeting_notes",
                                  max_tokens=1200, tag="minutes")
    if res is None:
        raise IssueError(MSG["llm"])
    issues = [str(x)[:200] for x in (res.get("issues") or []) if isinstance(x, str)][:15]
    return await ingest(user.get("enterprise_id"), issues, source=str(title or "会议记录")[:60],
                        owner_uid=_uid(user))


def _manager(user: dict[str, Any]) -> bool:
    return user.get("role") in ("boss", "manager")


def view(doc: dict[str, Any], names: dict[int, str]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    d = doc.get("data") or {}
    occ = d.get("occurrences") or []
    return {"id": doc["id"], "status": doc.get("status"), "text": d.get("text", ""), "count": int(d.get("count") or 1),
            "occurrences": occ[-10:], "last_at": occ[-1]["at"] if occ else "", "resolution": d.get("resolution", ""),
            "owner_uid": doc.get("owner_uid"), "owner": names.get(int(doc.get("owner_uid") or 0), ""),
            "created_at": biz_store.iso(doc.get("created_at"))}


async def _names(eid: Any) -> dict[int, str]:
    from poc_pharma.shared import webauth
    if eid is None:
        return {}
    return {int(m["user_id"]): str(m.get("display_name") or m.get("name") or m.get("account") or "")
            for m in await webauth.list_enterprise_members(int(eid)) if str(m.get("status") or "") == "active"}


async def list_for(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    owner = None if _manager(user) else int(user.get("user_id") or 0)
    rows = await biz_store.store().list(KIND, eid, owner_uid=owner, limit=500)
    names = await _names(eid)
    items = [view(r, names) for r in rows]
    order = {"recurring": 0, "open": 1, "resolved": 2}
    items.sort(key=lambda x: x["last_at"], reverse=True)                     # 同档里最近出现的在前
    items.sort(key=lambda x: (order.get(str(x["status"]), 3), -x["count"]))   # 又出现了 > 未解决（次数多的在前）> 已解决
    return items


async def _get(user: dict[str, Any], did: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(KIND, user.get("enterprise_id"), int(did))
    if not doc or (not _manager(user) and int(doc.get("owner_uid") or -1) != int(user.get("user_id") or -2)):
        raise IssueError(MSG["not_found"])
    return doc


async def add(user: dict[str, Any], text: str) -> int:
    if not _manager(user):
        raise IssueError(MSG["role"])
    if len(norm(text)) < 2:
        raise IssueError(MSG["empty"])
    ids = await ingest(user.get("enterprise_id"), [text], source="手动加", owner_uid=_uid(user))
    if not ids:
        raise IssueError(MSG["off"])
    return ids[0]


async def assign(user: dict[str, Any], did: int, uid: int) -> None:
    from poc_pharma.shared import biz_store
    if not _manager(user):
        raise IssueError(MSG["role"])
    doc = await _get(user, did)
    if int(uid) not in await _names(user.get("enterprise_id")):
        raise IssueError(MSG["bad_user"])
    await biz_store.store().update(KIND, user.get("enterprise_id"), doc["id"], {"owner_uid": int(uid)})
    await _tell(user.get("enterprise_id"), int(uid), f"会上反复提到的问题派给你跟进：{doc['data'].get('text', '')}")


async def resolve(user: dict[str, Any], did: int, note: str) -> None:
    from poc_pharma.shared import biz_store
    doc = await _get(user, did)
    data = {**doc["data"], "resolution": re.sub(r"\s+", " ", str(note or "")).strip()[:300],
            "resolved_at": _now().isoformat(), "resolved_by": _uid(user)}
    await biz_store.store().update(KIND, user.get("enterprise_id"), doc["id"], {"status": "resolved", "data": data})


async def reopen(user: dict[str, Any], did: int) -> None:
    from poc_pharma.shared import biz_store
    doc = await _get(user, did)
    await biz_store.store().update(KIND, user.get("enterprise_id"), doc["id"], {"status": "open"})


async def remove(user: dict[str, Any], did: int) -> None:
    from poc_pharma.shared import biz_store
    if user.get("role") != "boss":
        raise IssueError(MSG["role"])
    doc = await _get(user, did)
    await biz_store.store().delete(KIND, user.get("enterprise_id"), doc["id"])


async def _tell(eid: Any, uid: Any, text: str) -> None:
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        if uid:
            await notify_secretary(text, from_agent="orchestrator", eid=eid, to_uid=int(uid))
        else:
            await notify_secretary(text, from_agent="orchestrator", eid=eid, audience="boss")
    except Exception:  # noqa: BLE001
        pass


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user.get("user_id"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
