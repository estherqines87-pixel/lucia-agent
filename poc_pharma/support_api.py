"""客户侧「工单 / 帮助中心」接口。

工单：人人可提（登录即可）；提交人看自己的，老板看全公司的（这里按角色定 scope，中央只认企业 + 提交人指纹）。
隐私照意见反馈：只发标题、正文、类别、紧急程度、提交人指纹——不带账号原值、聊天记录、文件；每人每天最多 `TICKET_PERSON_DAY_CAP` 张。
私有化客户机经中央（实例令牌）；托管企业本进程直接调中央模块；都不行 → outdated（界面提示需要升级服务端）。
总开关：企业级 `FF_SUPPORT`（出厂开·关了工单与帮助中心都不显示）。
"""
from __future__ import annotations

import hashlib
import os
from typing import Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import current_user
from poc_pharma.shared import commerce_client as cc

router = APIRouter()
FLAG = "FF_SUPPORT"

MSG = {"no_ent": "当前账号未绑定企业", "down": "暂时连不上服务方，请稍后再试", "off": "工单与帮助中心已关闭（老板可在权限开关里打开）",
       "limited": "你今天提交的工单太多了，请明天再提，或在已有工单里继续回复", "not_found": "工单不存在",
       "outdated": "需要升级服务端后才能使用工单"}


def _person_cap() -> int:
    try:
        return max(1, int(os.getenv("TICKET_PERSON_DAY_CAP", "5")))
    except ValueError:
        return 5


class TicketBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = ""
    category: str = "problem"
    text: str = ""
    priority: str = "normal"


class TicketReplyBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = ""


class TicketCloseBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    solved: bool = True


def enabled_for(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return os.getenv(FLAG, "1") != "0"


def _ctx(user: dict[str, Any]) -> tuple[int, str, str]:
    from poc_pharma.shared import edition
    edition.require_commercial()   # 工单要有服务方；帮助中心（内置文章）社区版照常
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail=MSG["no_ent"])
    if not enabled_for(int(eid)):
        raise HTTPException(status_code=403, detail=MSG["off"])
    scope = "all" if user.get("role") == "boss" else "mine"
    return int(eid), scope, cc.op_fingerprint(eid, user.get("user_id") or user.get("account"))


async def _person_over(eid: int, user: dict[str, Any]) -> bool:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        h = hashlib.sha256(f"{eid}:{user.get('user_id') or user.get('account')}".encode()).hexdigest()[:16]
        k = f"ticket:day:{eid}:p:{h}"
        n = int(await r.incr(k))
        if n == 1:
            await r.expire(k, 86400)
        return n > _person_cap()
    except Exception:  # noqa: BLE001
        return False


def _raise_for(code: int, data: Any) -> NoReturn:
    if code == 404:
        raise HTTPException(status_code=404, detail=cc.err_text(data, MSG["not_found"]))
    if code == 429:
        raise HTTPException(status_code=429, detail=cc.err_text(data, MSG["limited"]))
    if code == 400:
        raise HTTPException(status_code=400, detail=cc.err_text(data, MSG["down"]))
    raise HTTPException(status_code=503, detail=MSG["down"])


@router.get("/api/dashboard/tickets")
async def ticket_list(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, scope, fp = _ctx(user)
    if cc.relays():
        code, data = await cc.call("GET", "/commerce/tickets", params={"scope": scope, "fp": fp})
        if code == 200 and isinstance(data, dict):
            return {**data, "scope": scope}
        if code == 404:
            return {"tickets": [], "outdated": True, "scope": scope}
        _raise_for(code, data)
    tk = cc.local("tickets")
    if tk is None:
        return {"tickets": [], "outdated": True, "scope": scope}
    return {"tickets": await tk.list_for(eid, scope=scope, fp=fp), "scope": scope}


@router.post("/api/dashboard/tickets")
async def ticket_create(body: TicketBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, _scope, fp = _ctx(user)
    if await _person_over(eid, user):
        raise HTTPException(status_code=429, detail=MSG["limited"])
    req = {"title": body.title[:200], "category": body.category[:16], "text": body.text[:4000],
           "priority": body.priority[:8], "fp": fp}
    try:   # 本机审计只记长度 / 类别（不记正文、不记账号原值）
        from poc_pharma.shared.observability import log_decision
        log_decision("ticket_submit", enterprise_id=eid, chars=len(body.text), category=body.category[:16])
    except Exception:  # noqa: BLE001
        pass
    if cc.relays():
        code, data = await cc.call("POST", "/commerce/tickets", json=req)
        if code == 200 and isinstance(data, dict):
            return data
        if code == 404:
            raise HTTPException(status_code=400, detail=MSG["outdated"])
        _raise_for(code, data)
    tk = cc.local("tickets")
    if tk is None:
        raise HTTPException(status_code=400, detail=MSG["outdated"])
    res = await tk.create(eid, req, opener_fp=fp)
    if "error" in res:
        raise HTTPException(status_code=429 if res.get("limited") else 400, detail=res["error"])
    return res


@router.get("/api/dashboard/tickets/{ref}")
async def ticket_get(ref: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, scope, fp = _ctx(user)
    ref = ref.strip()[:16]
    if cc.relays():
        code, data = await cc.call("GET", f"/commerce/tickets/{ref}", params={"scope": scope, "fp": fp})
        if code == 200 and isinstance(data, dict):
            return data
        _raise_for(code, data)
    tk = cc.local("tickets")
    t = await tk.get_for(eid, ref, scope=scope, fp=fp) if tk is not None else None
    if t is None:
        raise HTTPException(status_code=404, detail=MSG["not_found"])
    return t


@router.post("/api/dashboard/tickets/{ref}/reply")
async def ticket_reply(ref: str, body: TicketReplyBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, scope, fp = _ctx(user)
    ref = ref.strip()[:16]
    if cc.relays():
        code, data = await cc.call("POST", f"/commerce/tickets/{ref}/reply",
                                   json={"text": body.text[:4000], "scope": scope, "fp": fp})
        if code == 200 and isinstance(data, dict):
            return data
        _raise_for(code, data)
    tk = cc.local("tickets")
    if tk is None:
        raise HTTPException(status_code=400, detail=MSG["outdated"])
    res = await tk.customer_reply(eid, ref, body.text, scope=scope, fp=fp)
    if "error" in res:
        raise HTTPException(status_code=404 if res["error"] == MSG["not_found"] else 400, detail=res["error"])
    return res


@router.post("/api/dashboard/tickets/{ref}/close")
async def ticket_close(ref: str, body: TicketCloseBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, scope, fp = _ctx(user)
    ref = ref.strip()[:16]
    if cc.relays():
        code, data = await cc.call("POST", f"/commerce/tickets/{ref}/close",
                                   json={"solved": body.solved, "scope": scope, "fp": fp})
        if code == 200 and isinstance(data, dict):
            return data
        _raise_for(code, data)
    tk = cc.local("tickets")
    if tk is None:
        raise HTTPException(status_code=400, detail=MSG["outdated"])
    res = await tk.customer_close(eid, ref, body.solved, scope=scope, fp=fp)
    if "error" in res:
        raise HTTPException(status_code=404, detail=res["error"])
    return res


# ───────────────────────── 帮助中心 ─────────────────────────
class HelpVoteBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    useful: bool = True


HELP_MSG = {"not_found": "文章不存在"}


def merge_articles(builtin: list[dict[str, Any]], central: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """内置 + 服务方发布的：同一个 slug 用服务方那篇；按 sort 排。"""
    by = {a["slug"]: a for a in builtin}
    for a in central:
        by[a["slug"]] = a
    return sorted(by.values(), key=lambda a: (int(a.get("sort") or 100), a["slug"]))


def search(arts: list[dict[str, Any]], q: str) -> list[dict[str, Any]]:
    words = [w for w in (q or "").lower().split() if w][:8]
    if not words:
        return arts
    scored = []
    for a in arts:
        t, b = str(a.get("title") or "").lower(), str(a.get("body") or "").lower()
        s = sum(3 * t.count(w) + b.count(w) for w in words)
        if s:
            scored.append((s, a))
    return [a for _, a in sorted(scored, key=lambda x: -x[0])]


def _brief(a: dict[str, Any]) -> dict[str, Any]:
    body = str(a.get("body") or "")
    return {"id": a["id"], "slug": a["slug"], "title": a["title"], "category": a.get("category") or "help",
            "has_video": bool(a.get("video_url")), "snippet": body.split("\n", 1)[0][:120], "source": a.get("source")}


async def _central_articles(lang: str) -> tuple[list[dict[str, Any]], bool]:
    """服务方发布的文章 + 拉没拉到（拉不到＝只显示内置）。"""
    if cc.relays():
        code, data = await cc.call("GET", "/commerce/help", params={"lang": lang}, timeout=8)
        if code == 200 and isinstance(data, dict) and isinstance(data.get("articles"), list):
            return data["articles"], True
        return [], False
    hc = cc.local("help_center")
    if hc is None:
        return [], False
    try:
        return await hc.published(lang), True
    except Exception:  # noqa: BLE001
        return [], False


def _lang(lang: str) -> str:
    lg = (lang or "zh").strip().lower()[:8]
    return lg if lg.replace("-", "").isalpha() else "zh"


@router.get("/api/dashboard/help")
async def help_list(lang: str = "zh", q: str = "", user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid = user.get("enterprise_id")
    if eid is not None and not enabled_for(int(eid)):
        raise HTTPException(status_code=403, detail=MSG["off"])
    from poc_pharma.shared import help_builtin
    lg = _lang(lang)
    central, ok = await _central_articles(lg)
    arts = merge_articles(help_builtin.articles(lg), central)
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版没有积分 / 工单：讲这两样的内置文章不列
        arts = [a for a in arts if a.get("category") != "points" and a.get("slug") != "tickets"]
    return {"articles": [_brief(a) for a in search(arts, q[:80])], "source": "all" if ok else "builtin",
            "categories": help_builtin.CATEGORIES}


@router.get("/api/dashboard/help/{aid}")
async def help_get(aid: str, lang: str = "zh", user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import help_builtin
    lg = _lang(lang)
    if aid.startswith("b:"):
        for a in help_builtin.articles(lg):
            if a["id"] == aid:
                return a
        raise HTTPException(status_code=404, detail=HELP_MSG["not_found"])
    if not aid.startswith("c:") or not aid[2:].isdigit():
        raise HTTPException(status_code=404, detail=HELP_MSG["not_found"])
    if cc.relays():
        code, data = await cc.call("GET", f"/commerce/help/{int(aid[2:])}")
        if code == 200 and isinstance(data, dict):
            return data
        raise HTTPException(status_code=404 if code == 404 else 503, detail=HELP_MSG["not_found"] if code == 404 else MSG["down"])
    hc = cc.local("help_center")
    a = await hc.view(int(aid[2:])) if hc is not None else None
    if a is None:
        raise HTTPException(status_code=404, detail=HELP_MSG["not_found"])
    return a


@router.post("/api/dashboard/help/{aid}/vote")
async def help_vote(aid: str, body: HelpVoteBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """「有帮助 / 没帮助」：只计数、不记是谁投的。内置文章没有统计（直接回 ok）。"""
    if not aid.startswith("c:") or not aid[2:].isdigit():
        return {"ok": True}
    if cc.relays():
        await cc.call("POST", f"/commerce/help/{int(aid[2:])}/vote", json={"useful": bool(body.useful)}, timeout=6)
        return {"ok": True}
    hc = cc.local("help_center")
    if hc is not None:
        await hc.vote(int(aid[2:]), bool(body.useful))
    return {"ok": True}
