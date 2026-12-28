"""只读排查：存量音视频资料里，有没有「上传时选了机密、却按内部入库」的。

背景：知识库页上传音视频时选的密级，原来没有传到后台转写入库那一步——入库一律按「内部」：AI 同事检索得到；的段落背景还
会把整份转写稿送云端（修好：密级一路带到入库·修复前入库的音视频，段落背景默认不写，见 shared/kb_contextual 的
KB_CTX_LEGACY_MEDIA）。

**本脚本一个字都不改**：整个过程在只读事务里跑，只列出可疑的资料和佐证，交给人工在知识库页逐份改密级
（改任何一卷 = 整个系列一起改；改成机密后段落背景会自动把向量改回原样并删掉已写的背景）。

当初选了什么密级，库里没有直接记录（上传留痕只记份数）。能用的佐证：
  ① 同一次上传里的文档：上传接口对一整批用同一个密级，文档是当场入库的、密级是对的——
     同一个人、同一个库、前后几分钟内登记的文档如果是机密，这份音视频当初很可能也选了机密；
  ② 主服务访问日志（可选）：上传请求的网址里带 sensitivity=confidential。

用法（进主服务容器跑；容器名以各机器为准，中央一般是 poc_pharma_main）：
  docker exec <主服务容器> python -m poc_pharma.scripts.kb_media_sensitivity_audit
  docker exec <主服务容器> python -m poc_pharma.scripts.kb_media_sensitivity_audit --json
  # 带访问日志佐证（docker logs 要加 --timestamps 才有时间）：
  docker logs --timestamps <主服务容器> 2>&1 | \\
    docker exec -i <主服务容器> python -m poc_pharma.scripts.kb_media_sensitivity_audit --access-log -

退出码恒为 0（只是清单）；输出里「很可能选了机密」的那几份请优先人工核对。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

from dotenv import load_dotenv

from poc_pharma.shared import knowledge_base as kb

BATCH_BEFORE = timedelta(minutes=2)       # 同一次上传：音视频登记前 2 分钟
BATCH_AFTER = timedelta(minutes=30)       # 到登记后 30 分钟（文档在音视频之后逐份处理、最后才统一登记）
LOG_AFTER = timedelta(minutes=60)         # 访问日志在请求结束时才打（大文件要收很久）

_SQL_MEDIA = ("SELECT source_id, chat_id, source_name, COALESCE(sensitivity, 'internal') AS sensitivity, "
              "created_at, chunk_count, uploaded_by FROM kb_sources WHERE COALESCE(kind, 'file') = 'media' "
              "ORDER BY chat_id, created_at")
_SQL_HAS = "SELECT to_regclass($1) IS NOT NULL"
_SQL_UPLOAD_ROW = ("SELECT created_at, uploaded_by FROM kb_upload_files WHERE scope=$1 AND name=$2 "
                   "ORDER BY created_at DESC LIMIT 1")
_SQL_BATCH = ("SELECT name FROM kb_upload_files WHERE scope=$1 AND uploaded_by=$2 AND name <> $3 "
              "AND created_at BETWEEN $4 AND $5")
_SQL_SENS = ("SELECT source_name, COALESCE(sensitivity, 'internal') AS sensitivity, COALESCE(kind, 'file') AS kind "
             "FROM kb_sources WHERE chat_id=$1 AND (source_name = ANY($2::text[]) OR source_name LIKE ANY($3::text[]))")
_SQL_CTX = ("SELECT source_name, applied, notes FROM kb_contextual WHERE chat_id=$1 AND "
            "(source_name=$2 OR source_name LIKE $3 ESCAPE '\\')")

_LOG_LINE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?(?P<tz>Z|[+-]\d{2}:?\d{2})?\s.*"
                       r"POST /api/dashboard/kb/upload\?(?P<q>\S*)")


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _aware(v: Any) -> datetime | None:
    if not isinstance(v, datetime):
        return None
    return v if v.tzinfo is not None else v.replace(tzinfo=UTC)


def parse_access_log(lines: Any) -> list[datetime]:
    """访问日志里「上传时选了机密」的请求时刻（docker logs --timestamps 的行首时间）。"""
    out: list[datetime] = []
    for ln in lines:
        m = _LOG_LINE.search(str(ln).strip())
        if not m or not re.search(r"(?:^|&)sensitivity=confidential(?:&|$)", m.group("q")):
            continue
        try:
            t = datetime.fromisoformat(m.group("ts")).replace(tzinfo=UTC)
        except ValueError:
            continue
        out.append(t)
    return out


def _verdict(batch_conf: int, batch_other: int, log_hit: bool) -> str:
    if log_hit or (batch_conf > 0 and batch_other == 0):
        return "很可能选了机密"
    if batch_conf > 0:
        return "同批有机密也有非机密（需人工确认）"
    if batch_other > 0:
        return "同批文档都不是机密（多半当初选的就是内部）"
    return "没有佐证（需人工确认）"


_ORDER = {"很可能选了机密": 0, "同批有机密也有非机密（需人工确认）": 1, "没有佐证（需人工确认）": 2,
          "同批文档都不是机密（多半当初选的就是内部）": 3}


async def collect(conn: Any, log_times: list[datetime]) -> list[dict[str, Any]]:
    has_upload = bool(await conn.fetchval(_SQL_HAS, "kb_upload_files"))
    has_ctx = bool(await conn.fetchval(_SQL_HAS, "kb_contextual"))
    rows = await conn.fetch(_SQL_MEDIA)
    groups: dict[tuple[str, str], list[Any]] = {}
    for r in rows or []:
        base = kb.series_base(str(r["source_name"])) or str(r["source_name"])
        groups.setdefault((str(r["chat_id"]), base), []).append(r)
    out: list[dict[str, Any]] = []
    for (chat_id, base), members in groups.items():
        if all(str(m["sensitivity"]) == "confidential" for m in members):
            continue                                   # 已经是机密（含已经人工改过的）
        upload_at: datetime | None = None
        by = ""
        if has_upload:
            up = await conn.fetchrow(_SQL_UPLOAD_ROW, chat_id, base)
            if up:
                upload_at, by = _aware(up["created_at"]), str(up["uploaded_by"] or "")
        batch_conf = batch_other = 0
        if has_upload and upload_at is not None and by:
            names = [str(x["name"]) for x in await conn.fetch(
                _SQL_BATCH, chat_id, by, base, upload_at - BATCH_BEFORE, upload_at + BATCH_AFTER) or []]
            if names:
                pats = [f"{_esc(n)}(第%部分%" for n in names]
                for s in await conn.fetch(_SQL_SENS, chat_id, names, pats) or []:
                    if str(s["kind"]) == "media":
                        continue                        # 同批的别的音视频同样有这个问题，不能当佐证
                    if str(s["sensitivity"]) == "confidential":
                        batch_conf += 1
                    else:
                        batch_other += 1
        log_hit = bool(upload_at is not None and any(
            upload_at - BATCH_BEFORE <= t <= upload_at + LOG_AFTER for t in log_times))
        sent = False
        if has_ctx:
            for c in await conn.fetch(_SQL_CTX, chat_id, base, f"{_esc(base)}(第%部分%") or []:
                if c["applied"] or str(c["notes"] or "").strip():
                    sent = True
        out.append({
            "scope": chat_id, "name": base,
            "parts": sorted(str(m["source_name"]) for m in members),
            "sensitivity": sorted({str(m["sensitivity"]) for m in members}),
            "chunks": sum(int(m["chunk_count"] or 0) for m in members),
            "ingested_at": min((_aware(m["created_at"]) or datetime.min.replace(tzinfo=UTC)) for m in members)
            .isoformat(timespec="seconds"),
            "uploaded_at": upload_at.isoformat(timespec="seconds") if upload_at else "",
            "uploaded_by": by,
            "same_batch_confidential_docs": batch_conf, "same_batch_other_docs": batch_other,
            "access_log_confidential": log_hit,
            "context_already_written": sent,
            "verdict": _verdict(batch_conf, batch_other, log_hit),
        })
    out.sort(key=lambda x: (_ORDER.get(str(x["verdict"]), 9), str(x["scope"]), str(x["uploaded_at"])))
    return out


def _print(items: list[dict[str, Any]]) -> None:
    if not items:
        print("没有发现按「内部」入库的音视频资料（或库里没有音视频资料）。")
        return
    print(f"共 {len(items)} 份音视频资料按「内部 / 对外」入库，请逐份核对当初上传时选的密级：\n")
    for it in items:
        print(f"【{it['verdict']}】{it['name']}  （库：{it['scope']}）")
        print(f"    现在密级：{'、'.join(it['sensitivity'])}  共 {it['chunks']} 段"
              + (f"  分 {len(it['parts'])} 卷" if len(it["parts"]) > 1 else ""))
        print(f"    上传登记：{it['uploaded_at'] or '查不到'}  上传人：{it['uploaded_by'] or '查不到'}"
              f"  入库：{it['ingested_at']}")
        print(f"    同批文档：机密 {it['same_batch_confidential_docs']} 份 / 非机密 {it['same_batch_other_docs']} 份"
              f"  访问日志显示选了机密：{'是' if it['access_log_confidential'] else '否或未提供'}")
        if it["context_already_written"]:
            print("    注意：这份已经写过段落背景（整份转写稿已送云端处理过）")
    print("\n处理：确认当初选的是机密的，到「知识库」资料列表把它改成「机密」（改一卷整个系列一起改）。本脚本没有改任何数据。")


async def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(description="只读排查：存量音视频资料的密级（不改任何数据）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--access-log", default="", help="主服务访问日志文件（docker logs --timestamps 的输出；- 表示标准输入）")
    a = ap.parse_args(argv)
    log_times: list[datetime] = []
    if a.access_log:
        if a.access_log == "-":
            log_times = parse_access_log(sys.stdin)
        else:
            with open(a.access_log, encoding="utf-8", errors="replace") as fh:
                log_times = parse_access_log(fh)
    async with kb.get_connection() as conn:
        async with conn.transaction(readonly=True):      # 只读事务：数据库层面保证一行都改不了
            items = await collect(conn, log_times)
    if a.json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
    else:
        _print(items)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
