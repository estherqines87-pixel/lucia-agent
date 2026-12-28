"""早年迁移里只有迁移文件建、代码从不自愈的两组表（「迁移没有任何代码自动执行」）。

查明：客户机上**没有任何代码自动跑 db/migrations/**（装机灌 schema.sql、升级只换镜像），各模块首次读写时的「代码自愈」才是
真正建表的那一份。逐句核对迁移后发现两组表两边都没有——客户机上根本不存在：
  · 迁移 0008 `sensitive_terms`：老板在「价格红线」里加的企业红线词存这里（shared/rx_categories.add_term·价格红线叠加名单）——
    客户机上加词直接报错、只能靠代码默认名单兜着；
  · 迁移 0009 `resume_batches` / `resume_candidates`：简历筛选的批次与候选人——客户机上一打分就报错。
这里把两份迁移的原句（去掉注释·逐句相同）在 main 启动时经 ddl_guard 建一次（全库同一把咨询锁·逐句·已存在就什么都不做）；
schema.sql 末尾也补了同一份（全新装机）。rx_categories / resume_screener 两个模块本身一行没改（前者是价格红线模块）。
锁 test_release_1373_supply_upgrade：每个迁移的每一句都必须在某个模块的代码自愈里（0017 及以前的老迁移另有说明的例外）。
"""
from __future__ import annotations

# 迁移 0008（原句·去注释）
SENSITIVE_TERMS_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS sensitive_terms ("
    " term VARCHAR(80) PRIMARY KEY,"
    " added_by VARCHAR(80) NOT NULL DEFAULT '',"
    " added_at TIMESTAMPTZ NOT NULL DEFAULT now())",
)
# 迁移 0009（原句·去注释）
RESUME_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS resume_batches ("
    " id BIGSERIAL PRIMARY KEY,"
    " enterprise_id BIGINT,"
    " job_key TEXT NOT NULL,"
    " job_title TEXT NOT NULL,"
    " jd TEXT,"
    " operator TEXT,"
    " candidate_n INT NOT NULL DEFAULT 0,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE TABLE IF NOT EXISTS resume_candidates ("
    " id BIGSERIAL PRIMARY KEY,"
    " batch_id BIGINT NOT NULL REFERENCES resume_batches(id) ON DELETE CASCADE,"
    " file_name TEXT,"
    " name_enc TEXT,"
    " contact_enc TEXT,"
    " resume_text_enc TEXT,"
    " raw_file_enc TEXT,"
    " score INT,"
    " match_level TEXT,"
    " recommendation TEXT,"
    " result_json JSONB,"
    " status TEXT NOT NULL DEFAULT 'done',"
    " error_note TEXT,"
    " expires_at TIMESTAMPTZ,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_resume_cand_batch ON resume_candidates(batch_id)",
    "CREATE INDEX IF NOT EXISTS idx_resume_cand_score ON resume_candidates(batch_id, score DESC)",
    "CREATE INDEX IF NOT EXISTS idx_resume_cand_expires ON resume_candidates(expires_at) WHERE raw_file_enc IS NOT NULL",
)
# 只在写入那一步才补的列：全新装机上第一次写之前，每次读都报「没有这一列」——读的地方都有回落、界面看不出来，
# 但库日志一直报错，且简历到期清理（argus_retention 查 c.decision）在有人点过一次人工决定之前一直跑不成。
LATE_COLUMNS_DDL: tuple[str, ...] = (
    "ALTER TABLE sensitive_terms ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ",
    "ALTER TABLE resume_candidates ADD COLUMN IF NOT EXISTS decision TEXT DEFAULT ''",
    "ALTER TABLE resume_candidates ADD COLUMN IF NOT EXISTS decided_by TEXT DEFAULT ''",
    "ALTER TABLE resume_candidates ADD COLUMN IF NOT EXISTS decided_at TIMESTAMPTZ",
    "ALTER TABLE kb_self_tests ADD COLUMN IF NOT EXISTS detail_json TEXT",
    "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS feishu_bind_app_id TEXT DEFAULT ''",
)
DDL: tuple[str, ...] = SENSITIVE_TERMS_DDL + RESUME_DDL + LATE_COLUMNS_DDL


async def ensure_once(*, attempts: int = 10, delay: float = 30.0) -> bool:
    """main 生命周期里起的后台任务：建一次；库没就绪隔 delay 秒再试（最多 attempts 次）。绝不抛。"""
    import asyncio
    for _ in range(max(1, attempts)):
        try:
            from poc_pharma.db import db_client
            from poc_pharma.shared import ddl_guard
            async with db_client.get_connection() as conn:
                await ddl_guard.run(conn, DDL, label="早年迁移补建")
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"[legacy_schema] 补建没成功（稍后再试）：{type(exc).__name__}")
            await asyncio.sleep(delay)
    return False
