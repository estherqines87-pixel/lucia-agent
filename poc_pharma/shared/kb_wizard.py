"""建库向导。

喂企业资料（网页粘贴 / 部署文件夹）→ AI **自动分类**(对外/对内/机密/业务数据/人设口径)
+ **抽 FAQ** + 标密级 → 管理员看**预览确认** → 入对应知识库 scope。

去向（U型：路由到 scope=最小可用的"谁能看"，细粒度 sensitivity 列留 R1）：
- 对外公开 → `concierge_kb`（Ann 客服立即可用）
- 对内     → `internal`（员工 Agent·待 scope 升级后检索；FAQ 同时存团队资产=即可复用）
- 机密 / 业务数据 / 人设口径 → **不入 KB**（机密不存·价格走业务库·人设进知识包），只给建议。

价格红线正交：分类器把"含价格/价目/合同"判为**业务数据·不入 KB**；KB 检索侧本就有 Rx+价标记兜底；
入库文本出口过 `filter_rx_price`。人确认门：propose 只出 draft，confirm 才真入库。防手抖：Redis 锁。
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

_MAX_DOCS = int(os.getenv("KB_WIZARD_MAX_DOCS", "12"))
_DOC_CLIP = 6000        # 喂**分类模型**的裁剪（分类看开头就够）——绝不是入库正文的上限
_DOC_KEEP = int(os.getenv("KB_WIZARD_KEEP_CHARS", "200000"))   # 入库正文留存上限(普查#6)
_DEADLINE = float(os.getenv("KB_WIZARD_DEADLINE", "60"))
_INTAKE_DIR = os.getenv("KB_INTAKE_DIR", "/app/kb_intake")
_OUT_SCOPE = os.getenv("CONCIERGE_KB_CHAT_ID") or "concierge_kb"
_IN_SCOPE = os.getenv("KB_INTERNAL_SCOPE", "internal")
_TARGET = {"对外公开": _OUT_SCOPE, "对内": _IN_SCOPE}
_NO_INGEST = {"机密", "业务数据", "人设口径"}
_PUBLIC_MANAGED = "托管环境下对外客服知识库由服务商统一管理，这份对外资料没有入库（如需上架请联系服务商）"
_SCOPES = ("对外公开", "对内", "机密", "业务数据", "人设口径")

_SYS = content_text("knowledge.wizard_sys")


def _wizard_model() -> str:
    from poc_pharma.shared.model_registry import default_model, effective_model
    return effective_model(default_model())


async def _acquire_lock(enterprise_id: int | None) -> bool:
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        return bool(await r.set(f"kbwizard:lock:{enterprise_id}", "1", nx=True, ex=600))
    except Exception:  # noqa: BLE001
        return True


async def _release_lock(enterprise_id: int | None) -> None:
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        await r.delete(f"kbwizard:lock:{enterprise_id}")
    except Exception:  # noqa: BLE001
        pass


def _parse(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("```", 2)[1] if "```" in s[3:] else s.strip("`")
        s = s[4:].strip() if s.lower().startswith("json") else s
    try:
        d = json.loads(s)
        scope = str(d.get("scope", "对内")).strip()
        if scope not in _SCOPES:
            scope = "对内"
        faqs = [{"q": str(f.get("q", "")).strip(), "a": str(f.get("a", "")).strip()}
                for f in (d.get("faqs") or []) if isinstance(f, dict) and str(f.get("q", "")).strip()]
        return {"scope": scope, "sensitive": bool(d.get("sensitive", False)),
                "summary": str(d.get("summary", "")).strip()[:200],
                "faqs": faqs, "reason": str(d.get("reason", "")).strip()[:200]}
    except Exception:  # noqa: BLE001 解析失败 → 保守归"对内"、无FAQ、让人确认
        return {"scope": "对内", "sensitive": False, "summary": "（自动分类失败，请人工判定）",
                "faqs": [], "reason": "分类解析失败"}


async def _classify(client: Any, name: str, text: str) -> dict[str, Any]:
    try:
        resp = await asyncio.wait_for(
            client.messages.create(
                model=_wizard_model(), max_tokens=1500, system=_SYS,
                messages=[{"role": "user", "content": f"【资料：{name}】\n{text[:_DOC_CLIP]}"}]),
            timeout=_DEADLINE)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "kb_wizard")   # 补计费
        raw = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
    except Exception:  # noqa: BLE001 单篇失败 → 保守归对内待人工
        raw = ""
    p = _parse(raw)
    p["name"] = name
    return p


async def propose(
    docs: list[dict[str, str]] | None = None, *, enterprise_id: int | None = None,
    created_by: str = "", anthropic_client: Any = None,
) -> dict[str, Any]:
    """对一批资料自动分类+抽FAQ，存 draft 任务、返回预览。docs=[{name,text}]。"""
    _all = [{"name": str(d.get("name", "") or f"资料{i + 1}"), "text": str(d.get("text", "") or "")}
            for i, d in enumerate(docs or []) if str(d.get("text", "") or "").strip()]
    # 超出单轮上限的原来被 [:_MAX_DOCS] 静默切掉——老板喂 30 篇只分析 12 篇还以为全分析了。超出的如实列名字，让他分批。
    items, _dropped = _all[:_MAX_DOCS], [d["name"] for d in _all[_MAX_DOCS:]]
    if not items:
        return {"error": "没有可处理的资料（每篇需要正文）"}
    if not await _acquire_lock(enterprise_id):
        return {"note": "正在分析中，请稍候片刻"}
    try:
        client = anthropic_client
        if client is None:
            from poc_pharma.shared.llm_client import AsyncAnthropic
            client = AsyncAnthropic(internal=True)
        results = await asyncio.gather(
            *[_classify(client, it["name"], it["text"]) for it in items], return_exceptions=True)
    finally:
        await _release_lock(enterprise_id)
    proposals = []
    for it, r in zip(items, results):
        p = r if isinstance(r, dict) else {"name": it["name"], "scope": "对内", "sensitive": False,
                                           "summary": "（分类失败）", "faqs": [], "reason": ""}
        # 普查#6：这里原来是 [:_DOC_CLIP]（=6000，喂分类模型的裁剪）——老板粘 2 万字手册，
        # confirm 时这个残缺副本被当正文入库，后半段永远答不出、列表却显示「已入库」，
        # 连上线自测都被污染（题也全落在前 6000 字，recall 反而漂亮）。入库正文必须存全文。
        p["text"] = it["text"][:_DOC_KEEP]
        if len(it["text"]) > _DOC_KEEP:      # 超过留存上限的如实标出来，不静默
            p["summary"] = (p.get("summary") or "") + f"（正文超长，仅前 {_DOC_KEEP} 字入库）"
        proposals.append(p)
    from poc_pharma.db import db_client
    from poc_pharma.shared import field_crypto
    async with db_client.get_connection() as conn:
        jid = await conn.fetchval(
            "INSERT INTO kb_intake_jobs(enterprise_id, status, doc_count, proposals_enc, created_by) "
            "VALUES($1,'draft',$2,$3,$4) RETURNING id",
            enterprise_id, len(proposals),
            field_crypto.encrypt(json.dumps(proposals, ensure_ascii=False)), created_by or None)
    out: dict[str, Any] = {"job_id": jid, "preview": _preview(proposals)}
    if _dropped:
        out["skipped"] = _dropped
        out["note"] = f"一次最多分析 {_MAX_DOCS} 篇，这 {len(_dropped)} 篇本轮没分析——请分批再来"
    return out


def _preview(proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """预览不回正文，只回分类元数据（含 FAQ 数）。"""
    return [{"name": p["name"], "scope": p["scope"], "sensitive": p["sensitive"],
             "summary": p["summary"], "faq_count": len(p.get("faqs", [])),
             "will_ingest": p["scope"] not in _NO_INGEST, "reason": p.get("reason", "")}
            for p in proposals]


async def _load(conn: Any, job_id: int) -> list[dict[str, Any]] | None:
    from poc_pharma.shared import field_crypto
    row = await conn.fetchrow(
        "SELECT proposals_enc, status, enterprise_id FROM kb_intake_jobs WHERE id=$1", job_id)
    if row is None:
        return None
    try:
        return json.loads(field_crypto.decrypt(row["proposals_enc"] or "") or "[]")
    except Exception:  # noqa: BLE001
        # 解密/解析失败原来当空任务——confirm 会把它标 done、0 入库还报成功。None=「读不回来」，调用方如实报错，绝不静默清空。
        return None


async def get_job(job_id: int, *, enterprise_id: int | None) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT id, enterprise_id, status, doc_count, ingested_count, created_at, done_at "
            "FROM kb_intake_jobs WHERE id=$1", job_id)
        if row is None:
            return None
        if enterprise_id is not None and row["enterprise_id"] not in (enterprise_id, None):
            return None
        props = await _load(conn, job_id)
    return {"id": row["id"], "status": row["status"], "doc_count": row["doc_count"],
            "ingested_count": row["ingested_count"], "preview": _preview(props or []),
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "done_at": row["done_at"].isoformat() if row["done_at"] else None}


async def confirm(
    job_id: int, *, enterprise_id: int | None, decisions: list[dict[str, Any]] | None = None,
    confirmed_by: str = "", allow_public: bool = True, internal_scope: str | None = None,
) -> dict[str, Any]:
    """确认入库：按提案(或管理员调整的 decisions) 把对外/对内的资料入对应 scope + 抽出的 FAQ。幂等。

    allow_public=False（中央多租户）：「对外公开」的不入中央对外客服库，逐份如实记拒收原因；internal_scope：「对内」落
    哪个库（多租户传本企业 internal:{eid}）；不传 = 原来的 _IN_SCOPE。"""
    from poc_pharma.db import db_client, team_assets
    from poc_pharma.shared import knowledge_base
    from poc_pharma.shared.rx_filter import filter_rx_price
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT status, enterprise_id FROM kb_intake_jobs WHERE id=$1", job_id)
        if row is None:
            return {"error": "建库任务不存在"}
        if enterprise_id is not None and row["enterprise_id"] not in (enterprise_id, None):
            return {"error": "无权操作"}
        if row["status"] == "done":
            return {"ok": True, "already": True, "note": "该任务已入库过"}
        props = await _load(conn, job_id)
    if props is None:
        return {"error": "任务数据读不回来了（可能密钥变更/数据损坏），请重新发起建库"}
    # 管理员可调整 scope/是否纳入（按 name 匹配）
    dec = {str(d.get("name")): d for d in (decisions or [])}
    ingested = 0
    _rejected: list[dict] = []      # 被对客库安全闸拒收的,如实报出来(别静默丢)
    _ok_rows: list[dict] = []       # 向导入库也进文件台账（闸①原来看不见这条入口）
    _soul_samples: list[str] = []   # 建库向导入库也触发行业自动识别（B）
    for p in props:
        d = dec.get(p["name"], {})
        scope = str(d.get("scope") or p["scope"])
        include = d.get("include", True) and scope not in _NO_INGEST
        if not include:
            continue
        target = _TARGET.get(scope)
        if not target:
            continue
        if scope == "对外公开" and not allow_public:
            _rejected.append({"name": p["name"], "issues": [_PUBLIC_MANAGED]})
            continue
        if scope == "对内" and internal_scope:
            target = internal_scope
        # 价格红线兜底（修正）：filter_rx_price(text,"") 无标记恒不触发＝空转；建库向导的正文是**入库长期资产**（会被反复检索复
        # 述），必须过真正生效的文本侧闸。
        text = filter_rx_price(p.get("text", ""), "")
        try:
            from poc_pharma.shared import rx_scrub
            text = await rx_scrub.scrub_text(text)
        except Exception:  # noqa: BLE001 - 清洗失败不阻断入库（检索侧 kb_tool 补标记仍在）
            pass
        sens = "public" if scope == "对外公开" else "internal"   # 密级随 scope
        try:
            # 改用 whole 版——超长资料自动分卷，不再触发切片上限被判「不完整」拒收。
            _r = await knowledge_base.ingest_document_whole(
                target, p["name"], text,
                kind="wizard", uploaded_by=confirmed_by, sensitivity=sens)
            # 对客库安全闸拒收/0 段都不算入库成功——原先无条件 ingested+=1,建库向导会把「拒入」报成成功计数并把任务标 done,对外资料
            # 静默丢失且无法重试。
            if _r.get("skipped") or not _r.get("chunks"):
                _rejected.append({"name": p["name"],
                                  "issues": _r.get("issues") or ["未入库(内容为空或未通过对外资料检查)"]})
                continue
            ingested += 1
            _ok_rows.append({"name": p["name"], "status": "ok", "chunks": _r.get("chunks", 0),
                             "note": str(_r.get("note", "") or "")})
            _soul_samples.append(text[:2000])
        except Exception as exc:  # noqa: BLE001 单篇入库失败不拖累其余——但要如实报，绝不静默吞
            _rejected.append({"name": p["name"], "issues": [f"入库失败（{type(exc).__name__}），请重试"]})
            continue
        # 抽出的 FAQ 同时存团队资产（全局可检索·对内立即可用，绕过 scope 升级）
        for f in p.get("faqs", []):
            try:
                # 同上：FAQ 答案也是长期资产，空转的 filter 之外补文本侧 rx_scrub
                _fa = filter_rx_price(f.get("a", ""), "")
                try:
                    from poc_pharma.shared import rx_scrub
                    _fa = await rx_scrub.scrub_text(_fa)
                except Exception:  # noqa: BLE001
                    pass
                await team_assets.save_team_asset_db(
                    kind="FAQ", title=f.get("q", "")[:80],
                    content=_fa, tags="建库向导", created_by="建库向导")
            except Exception:  # noqa: BLE001
                pass
    async with db_client.get_connection() as conn:
        await conn.execute(
            "UPDATE kb_intake_jobs SET status='done', done_at=now(), ingested_count=$2 WHERE id=$1",
            job_id, ingested)
    # 向导这条入库入口原来不进文件级台账——闸①（每份文件必须有明确状态）对它失明。ok/拒收都记；台账失败不阻断入库结果（
    # record 自身兜错，这里再兜一层）。
    try:
        from poc_pharma.shared import kb_intake_status
        _rows = _ok_rows + [{"name": r["name"], "status": "failed",
                             "note": "；".join(str(x) for x in (r.get("issues") or []))}
                            for r in _rejected]
        if _rows:
            await kb_intake_status.record(_rows, eid=enterprise_id, by=confirmed_by or "建库向导")
    except Exception:  # noqa: BLE001
        pass
    if _soul_samples:
        from poc_pharma.shared import soul_builder
        soul_builder.fire_and_forget(_soul_samples)
    out: dict[str, Any] = {"ok": True, "ingested": ingested}
    if _rejected:   # 拒收的如实回给老板(带原因·可改完重传),绝不静默丢
        out["rejected"] = _rejected
        out["note"] = f"{len(_rejected)} 篇未入库,请按提示修改后重传"
    return out


async def list_jobs(enterprise_id: int | None, limit: int = 20) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    where, params = "", []
    if enterprise_id is not None:
        where = "WHERE enterprise_id = $1 OR enterprise_id IS NULL"
        params = [enterprise_id]
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT id, status, doc_count, ingested_count, created_at FROM kb_intake_jobs "
            f"{where} ORDER BY created_at DESC LIMIT {int(limit)}", *params)
    return [{"id": r["id"], "status": r["status"], "doc_count": r["doc_count"],
             "ingested_count": r["ingested_count"],
             "created_at": r["created_at"].isoformat() if r["created_at"] else None} for r in rows]


async def delete_job(job_id: int, *, enterprise_id: int | None) -> bool:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        if enterprise_id is None:
            n = await conn.execute("DELETE FROM kb_intake_jobs WHERE id=$1", job_id)
        else:
            n = await conn.execute(
                "DELETE FROM kb_intake_jobs WHERE id=$1 AND (enterprise_id=$2 OR enterprise_id IS NULL)",
                job_id, enterprise_id)
    return n.endswith("1")


def scan_folder(path: str | None = None) -> list[dict[str, str]]:
    """读部署文件夹里的文本文件(.txt/.md/.csv)当资料。pdf/docx 等后续接解析器。"""
    from pathlib import Path
    base = Path(path or _INTAKE_DIR)
    if not base.is_dir():
        return []
    docs = []
    for p in sorted(base.rglob("*")):
        if p.is_file() and p.suffix.lower() in (".txt", ".md", ".csv"):
            try:
                docs.append({"name": p.name, "text": p.read_text(encoding="utf-8", errors="ignore")})
            except Exception:  # noqa: BLE001
                continue
    # 这里原来也 [:_MAX_DOCS] 静默切——上限统一交给 propose 执行（它会把没分析的名字如实列出来），扫描层不再悄悄丢文件。
    return docs
