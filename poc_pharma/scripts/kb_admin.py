"""知识库管理 CLI（删除权）：传错机密文件的处置通道。

刻意不做公网端点（同 approval_admin 纪律：无鉴权变更面是洞）；
未来 Dashboard 知识库管理页落地后，本 CLI 的 list/delete 就是它的后端原语。

用法（docker exec 进任一带 DB 的容器）：
  docker exec poc_pharma_main python -m poc_pharma.scripts.kb_admin list <chat_id>
  docker exec poc_pharma_main python -m poc_pharma.scripts.kb_admin delete <chat_id> "<source_name>"
  docker exec poc_pharma_main python -m poc_pharma.scripts.kb_admin ingest <chat_id> <文件路径> ["源名"]
  docker exec poc_pharma_main python -m poc_pharma.scripts.kb_admin forgotten <chat_id>          # 遗忘分区清单
  docker exec poc_pharma_main python -m poc_pharma.scripts.kb_admin restore <chat_id> "<源名>"   # 误判捞回

ingest：把一个文本/markdown 文件灌进某 scope（幂等，同源名重传即覆盖）。源名缺省=文件名。
对客知识库一键灌库另见 scripts/seed_concierge_kb。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

from poc_pharma.shared import knowledge_base as kb


async def main() -> int:
    load_dotenv()
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    cmd, chat_id = sys.argv[1], sys.argv[2]
    if cmd == "list":
        rows = await kb.list_sources(chat_id)
        if not rows:
            print("（该会话知识库为空）")
            return 0
        for r in rows:
            print(
                f"  #{r['source_id']:<4} {r['source_name']}  "
                f"chunks={r['chunk_count']} kind={r['kind']} {r['created_at']:%Y-%m-%d %H:%M}"
            )
        return 0
    if cmd == "delete":
        if len(sys.argv) < 4:
            print("delete 需要 source_name（带空格请加引号）")
            return 2
        res = await kb.delete_source(chat_id, sys.argv[3])
        print(f"已删除：sources={res['deleted_sources']} chunks={res['deleted_chunks']}")
        return 0 if res["deleted_sources"] else 1
    if cmd == "ingest":
        if len(sys.argv) < 4:
            print("ingest 需要 <文件路径>（可选第 5 个参数为源名）")
            return 2
        path = Path(sys.argv[3])
        if not path.is_file():
            print(f"文件不存在：{path}")
            return 2
        source_name = sys.argv[4] if len(sys.argv) >= 5 else path.name
        res = await kb.ingest_document(
            chat_id, source_name, path.read_text(encoding="utf-8"),
            kind="file", uploaded_by="kb_admin",
        )
        if res.get("skipped") == "external_guard":   # 对客库安全闸拒收:非零退出+列出原因
            print(f"❌ 未入库(对外资料检查未通过)：{source_name}")
            for issue in res.get("issues") or []:
                print(f"   · {issue}")
            return 1
        print(f"已入库：{source_name}  chunks={res.get('chunks', 0)}（scope={chat_id}）")
        return 0 if res.get("chunks") else 1
    if cmd == "forgotten":   # 遗忘分区(被取代旧版·KB2.0)
        from poc_pharma.shared import kb_supersession
        rows = await kb_supersession.list_forgotten(chat_id)
        if not rows:
            print("（遗忘分区为空）")
            return 0
        for r in rows:
            print(f"  {r['source_name']}  ← 被「{r['superseded_by']}」取代 "
                  f"{r['superseded_at']:%Y-%m-%d %H:%M}  chunks={r['chunk_count']}")
        return 0
    if cmd == "restore":     # 误判捞回:清标记→立刻恢复正常检索
        if len(sys.argv) < 4:
            print("restore 需要 source_name（带空格请加引号）")
            return 2
        from poc_pharma.shared import kb_supersession
        res = await kb_supersession.restore_source(chat_id, sys.argv[3])
        print(f"已捞回：{res['restored']}（恢复正常检索）")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
