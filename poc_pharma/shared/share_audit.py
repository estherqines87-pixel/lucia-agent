"""Argus · 公开分享链接检查（G·隐私保护）。

飞书文档 / 表格被设成「互联网上任何人可看 / 可编辑」时提醒老板，并给出关掉公开分享的步骤——**只看不改**。
只查系统自己知道的文档：
  · 系统建的业务台账（多维表格 base：feishu_provision 存的 / env FEISHU_LEDGER_APP_TOKEN）；
  · 团队资产（team_assets）里登记的飞书文档链接；
  · 本企业聊天记录里出现过的飞书文档链接（各同事生成的文档也都是发进对话里的；近 90 天·最多 200 篇）。
怎么查：飞书云文档的「获取权限设置」接口 `GET /drive/v1/permissions/{token}/public?type=…`（只读·用主应用凭证）。
**绝不调通讯录（contact）接口**；绝不改任何分享设置。
应用没开对应权限 → 这一项「判不了」，页面显示「暂缺：需要开某某权限」，不报错（记在检查记忆 share.public.missing_scope）。
单篇文档应用没权限看（别人建的文档）→ 跳过那一篇。中央多租户：飞书是中央自家的 → 只给中央自家企业查。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
from typing import Any

from poc_pharma.shared import argus

TITLE = "有飞书文档对互联网公开"
SCOPE_HINT = "drive:drive:readonly（查看云空间中所有文件）"
_MAX_DOCS = 200
_PUBLIC = ("anyone_readable", "anyone_editable")
_MISSING_SCOPE_CODES = (99991672, 99991679, 99991663)   # 应用没开所需权限 / 用户没授权（应用身份调用一般是前者）
# 链接里的类型段 → 权限接口的 type 参数
_TYPE = {"docx": "docx", "docs": "doc", "doc": "doc", "sheets": "sheet", "sheet": "sheet", "base": "bitable",
         "bitable": "bitable", "wiki": "wiki", "file": "file", "mindnotes": "mindnote", "slides": "slides"}
_KIND_CN = {"docx": "文档", "doc": "文档", "sheet": "电子表格", "bitable": "多维表格", "wiki": "知识库页面",
            "file": "文件", "mindnote": "思维笔记", "slides": "幻灯片"}
_LINK = re.compile(r"https?://[A-Za-z0-9.-]*(?:feishu\.cn|larksuite\.com|feishu-pre\.cn)/"
                   r"(docx|docs|doc|sheets|sheet|base|bitable|wiki|file|mindnotes|slides)/([A-Za-z0-9]{8,64})")


def links_in(text: str) -> list[tuple[str, str]]:
    """一段文字里的飞书文档链接 → [(权限接口 type, token)]（去重保序）。"""
    out: list[tuple[str, str]] = []
    for m in _LINK.finditer(text or ""):
        item = (_TYPE[m.group(1)], m.group(2))
        if item not in out:
            out.append(item)
    return out


def _applies(ctx: argus.Ctx) -> bool:
    """飞书是不是这家企业自己的：单租户恒是；多租户只有中央自家企业。"""
    from poc_pharma.shared import tenant
    return (not ctx.multi) or tenant.is_home(ctx.eid)


async def known_docs(ctx: argus.Ctx) -> list[tuple[str, str, str]]:
    """系统知道的文档 → [(type, token, 来源)]（最多 200 篇·台账最先）。"""
    docs: list[tuple[str, str, str]] = []

    def _add(t: str, tok: str, src: str) -> None:
        if tok and len(docs) < _MAX_DOCS and all(tok != d[1] for d in docs):
            docs.append((t, tok, src))

    tok = (os.getenv("FEISHU_LEDGER_APP_TOKEN") or "").strip()
    if not tok:
        try:
            from poc_pharma.shared import feishu_provision
            tok = await feishu_provision.load_ledger_base()
        except Exception:  # noqa: BLE001
            tok = ""
    _add("bitable", tok, "业务台账")
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import field_crypto, tenant
        async with db_client.get_connection() as conn:
            try:
                args: list[Any] = []
                flt = tenant.tenant_and(ctx.eid, args)
                rows = await conn.fetch(
                    "SELECT content FROM team_assets WHERE (content LIKE '%feishu%' OR content LIKE '%larksuite%')"
                    f"{flt} LIMIT 500", *args)
                for r in rows:
                    for t, k in links_in(str(r["content"] or "")):
                        _add(t, k, "团队资产")
            except Exception:  # noqa: BLE001 - 没这张表
                pass
            try:
                args2: list[Any] = []
                flt2 = tenant.tenant_and(ctx.eid, args2, alias="c.")
                rows = await conn.fetch(
                    "SELECT m.content_enc FROM chat_messages m JOIN conversations c ON c.id = m.conversation_id "
                    f"WHERE m.created_at > now() - interval '90 days'{flt2} ORDER BY m.id DESC LIMIT 5000", *args2)
                for r in rows:
                    if len(docs) >= _MAX_DOCS:
                        break
                    txt = field_crypto.decrypt(str(r["content_enc"] or ""))
                    if "feishu" not in txt and "larksuite" not in txt:
                        continue
                    for t, k in links_in(txt):
                        _add(t, k, "聊天里的文档")
            except Exception:  # noqa: BLE001 - 没开会话历史 / 表不存在
                pass
    except Exception:  # noqa: BLE001
        pass
    return docs


async def _client() -> Any:
    from poc_pharma.shared import feishu_provision
    cred = await feishu_provision.primary_credentials()
    if not cred:
        return None
    from poc_pharma.feishu.client import FeishuClient
    return FeishuClient(app_id=cred[0], app_secret=cred[1], mock_mode=False)


async def public_setting(fc: Any, doc_type: str, token: str) -> tuple[str, int]:
    """(link_share_entity, 错误码)。只读：GET 权限设置。"""
    if not re.fullmatch(r"[A-Za-z0-9]{8,64}", token or "") or doc_type not in _KIND_CN:
        return "", -1
    res = await fc.call_api("GET", f"/drive/v1/permissions/{token}/public?type={doc_type}", None)
    if not isinstance(res, dict):
        return "", -1
    code = int(res.get("code") or 0)
    if code != 0:
        return "", code
    pub = ((res.get("data") or {}).get("permission_public") or {})
    return str(pub.get("link_share_entity") or ""), 0


def _short(token: str) -> str:
    return "…" + token[-4:] if len(token) >= 4 else token


def _steps(doc_type: str) -> str:
    return (f"关掉方法：在飞书里打开这个{_KIND_CN.get(doc_type, '文档')} → 右上角「分享」→「链接分享」，"
            "改成「仅组织内获得链接的人可阅读」或关闭链接分享。系统不会替您改。")


@argus.check("share.public", category="privacy", every=21600, label="公开分享链接")
async def check_public_share(ctx: argus.Ctx) -> list[argus.Finding] | None:
    if not _applies(ctx):
        return []
    fc = await _client()
    if fc is None:
        await ctx.mem_set("share.public.missing_scope", None)
        return []                              # 没接飞书 = 没有要查的文档
    docs = await known_docs(ctx)
    found: list[argus.Finding] = []
    public_docs: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(4)

    async def _one(d: tuple[str, str, str]) -> tuple[tuple[str, str, str], str, int]:
        async with sem:
            try:
                ent, code = await public_setting(fc, d[0], d[1])
            except Exception:  # noqa: BLE001 - 网络问题：这一篇这轮判不了
                ent, code = "", -2
            return d, ent, code

    results = await asyncio.gather(*(_one(d) for d in docs))
    missing = next((code for _d, _e, code in results if code in _MISSING_SCOPE_CODES), 0)
    if missing:
        await ctx.mem_set("share.public.missing_scope", SCOPE_HINT)
        return None                            # 判不了（权限没开）：不动已有发现·页面显示「暂缺」
    await ctx.mem_set("share.public.missing_scope", None)
    if docs and all(code == -2 for _d, _e, code in results):
        return None                            # 全部连不上飞书：这轮判不了
    for (t, tok, src), ent, code in results:
        if code != 0 or ent not in _PUBLIC:
            continue
        kind = _KIND_CN.get(t, "文档")
        how = "可编辑" if ent == "anyone_editable" else "可查看"
        public_docs.append({"type": t, "kind": kind, "token_tail": _short(tok), "source": src,
                            "access": "anyone_editable" if ent == "anyone_editable" else "anyone_readable"})
        found.append(argus.Finding(
            code="share.public", key="share.public:" + hashlib.sha256(tok.encode()).hexdigest()[:16],
            severity="high", title=TITLE,
            detail=f"{src}里的一个飞书{kind}（编号尾号 {_short(tok)}）设成了「互联网上获得链接的任何人{how}」。{_steps(t)}",
            params={"type": t, "source": src, "access": ent}))
    await ctx.mem_set("share.public.docs", public_docs)
    await ctx.mem_set("share.public.checked", len(docs))
    return found


async def status(eid: Any) -> dict[str, Any]:
    """给安全值守页：{missing_scope, public_docs, checked}。"""
    ctx = await argus.make_ctx(eid)
    if ctx is None:
        return {"missing_scope": None, "public_docs": [], "checked": 0}
    ms = await ctx.mem_get("share.public.missing_scope")
    return {"missing_scope": f"暂缺：需要开 {ms} 权限" if ms else None,
            "public_docs": list(await ctx.mem_get("share.public.docs", []) or []),
            "checked": int(await ctx.mem_get("share.public.checked", 0) or 0)}


__all__ = ["check_public_share", "known_docs", "links_in", "public_setting", "status"]
