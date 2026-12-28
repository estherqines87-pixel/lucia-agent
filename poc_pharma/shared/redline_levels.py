"""红线分级：价格 / 管制 / 机密（「红线不光是价格，还有管制品、敏感、机密」）。

**为什么单独一张表、不动价格红线文件**：`shared/rx_categories` 是价格红线共用常量（客户镜像里编成 .so），
它的语义是「在这张名单里 = 价格 0 价」，只增不减。分级是**加在旁边的标签**，不参与那条判定：

    红线名单（rx_categories）：谁在名单里 —— 决定价格是否 0 价（价格红线·一个字节没改）
    分级（本模块）           ：名单里的这一条**还额外**受什么约束

三级（**逐级叠加，绝不削弱**）：

| 级别 | 价格 | 额外约束 |
|---|---|---|
| `price` 价格保密（默认） | 0 价 | 无 |
| `controlled` 管制品 | 0 价 | 对外输出附资质提示；台账标注 |
| `confidential` 机密 | 0 价 | **含该词的资料入库自动标机密 → AI 检索不到**（只后台可见） |

所以：级别读不出来/表没建/DB 挂 → 一律退回 `price`，**价格保密永远生效**（fail-safe 到最严的
那条价格红线，不会因为分级功能出问题而让价格漏出去）。
"""
from __future__ import annotations

from typing import Any

LEVELS = ("price", "controlled", "confidential")
DEFAULT = "price"
_LABEL = {"price": "价格保密", "controlled": "管制品", "confidential": "机密"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sensitive_term_levels (
    term       VARCHAR(120) PRIMARY KEY,
    level      VARCHAR(16) NOT NULL DEFAULT 'price',
    updated_by VARCHAR(120) DEFAULT '',
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
"""
_ready = False
_CACHE: dict[str, str] = {}
_cache_ts: float = 0.0
_TTL = 60.0   # 原来"缓存非空就永不刷新"——别的进程改了级别，这边到重启才看见


def label(level: str) -> str:
    return _LABEL.get(str(level or DEFAULT), _LABEL[DEFAULT])


async def _ensure() -> None:
    global _ready
    if _ready:
        return
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await conn.execute(_SCHEMA)
        _ready = True
    except Exception:  # noqa: BLE001 建不出表 → 全部按默认 price（价格红线照常生效）
        pass


async def refresh() -> dict[str, str]:
    """把分级表刷进进程缓存。读不到 → 保留旧缓存（绝不清空成"什么都没标过"）。"""
    global _CACHE, _cache_ts
    await _ensure()
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT term, level FROM sensitive_term_levels")
        _CACHE = {str(r["term"]): (str(r["level"]) if str(r["level"]) in LEVELS else DEFAULT)
                  for r in rows}
        import time
        _cache_ts = time.monotonic()
    except Exception:  # noqa: BLE001
        pass
    return dict(_CACHE)


async def _maybe_refresh() -> None:
    """缓存过期（60s）就重拉——空缓存也到点重查，别把「还没标过」焊死一整个进程。"""
    import time
    if not _CACHE or time.monotonic() - _cache_ts > _TTL:
        await refresh()


def level_of(term: str) -> str:
    """某条红线的级别（进程缓存·没标过=价格保密）。"""
    return _CACHE.get(str(term or ""), DEFAULT)


async def set_level(term: str, level: str, by: str = "") -> dict[str, Any]:
    """给一条红线打级别。**只写这张标签表，绝不碰红线名单本身**。"""
    t = str(term or "").strip()[:120]
    lv = str(level or DEFAULT)
    if not t:
        return {"error": "不能为空"}
    if lv not in LEVELS:
        return {"error": "级别不对"}
    await _ensure()
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await conn.execute(
                "INSERT INTO sensitive_term_levels(term, level, updated_by) VALUES($1,$2,$3) "
                "ON CONFLICT (term) DO UPDATE SET level=EXCLUDED.level, "
                "updated_by=EXCLUDED.updated_by, updated_at=NOW()", t, lv, str(by or "")[:120])
    except Exception:  # noqa: BLE001
        return {"error": "暂时存不上，请稍后重试"}
    _CACHE[t] = lv
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("redline_level_set", term=t, level=lv, by=by or "")
    except Exception:  # noqa: BLE001
        pass
    out: dict[str, Any] = {"ok": True, "term": t, "level": lv, "label": label(lv)}
    if lv == "confidential":
        # 机密回溯：原来只影响**之后入库**的资料——库里已有的含词资料照样被 AI检索。打机密时把既有含词资料一并标机密（
        # best-effort·失败不影响打级本身）。
        retro = 0
        try:
            from poc_pharma.db import db_client
            from poc_pharma.shared import knowledge_base
            _esc = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            async with db_client.get_connection() as conn:
                rows = await conn.fetch(
                    "SELECT DISTINCT chat_id, source_name FROM kb_chunks "
                    "WHERE text LIKE $1 AND sensitivity <> 'confidential'", f"%{_esc}%")
            for r in rows:
                try:
                    await knowledge_base.set_sensitivity(
                        r["chat_id"], r["source_name"], "confidential")
                    retro += 1
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            retro = 0
        if retro:
            out["retro_marked"] = retro
            out["note"] = f"已同步把 {retro} 份含该词的既有资料标为机密（AI 检索不再返回）"
    return out


async def confidential_terms() -> set[str]:
    """标成「机密」的词。读不到 → 空集（不误伤：宁可少标机密，价格红线仍恒生效）。"""
    await _maybe_refresh()
    return {t for t, lv in _CACHE.items() if lv == "confidential"}


async def confidential_terms_strict() -> set[str] | None:
    """同 confidential_terms，但分得清「读失败」与「没有机密词」（给「读不到就宁可不做」的调用方用）：手里没有一份 60 秒内从
    库里读成功的分级表（从没读成过 / 刚才重读失败、旧缓存已过期）→ None。confidential_terms 本身的语义不变（读不到仍返
    回空集·入库那条路不受影响）。"""
    import time
    await _maybe_refresh()
    if _cache_ts <= 0.0 or time.monotonic() - _cache_ts > _TTL:
        return None
    return {t for t, lv in _CACHE.items() if lv == "confidential"}


async def levels_for(terms: list[str]) -> dict[str, str]:
    """批量取级别（供红线区列表展示）。"""
    await _maybe_refresh()
    return {t: level_of(t) for t in (terms or [])}


__all__ = ["LEVELS", "DEFAULT", "label", "refresh", "level_of", "set_level",
           "confidential_terms", "confidential_terms_strict", "levels_for"]
