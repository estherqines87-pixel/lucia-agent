"""企业自定义岗位(KB2.0·岗位不能写死——有的公司没这些职位,有的有)。

三层岗位体系(本模块=第2层):
1. 出厂默认 = job_templates.JOBS(通用8岗) + INDUSTRY_JOBS(按行业自动追加)——开箱即用;
2. **企业自定义(本模块)** = 老板新建岗位(名称/要求/维度权重全自己定)、下架用不到的默认岗、
   覆盖默认岗的定义——存库按企业隔离;
3. 自填 JD = job_key='custom',AI 按 JD 评,适配任意岗位(原有能力)。

合并规则:默认包 - 本企业下架的 + 本企业自定义的(同 key 自定义覆盖默认)。
任何读写失败 → 回落纯默认包(招聘不因配置库故障停摆)。
"""
from __future__ import annotations

import json
from typing import Any

from poc_pharma.db.db_client import get_connection

# Postgres 里 NULL != NULL,`UNIQUE(enterprise_id, key)` 对 enterprise_id 为 NULL的行**永不冲突** → ON CONFLICT 不触发 →
# 每次保存插一条新行,岗位重复堆积、下架/改动看似不生效(单租户客户机 enterprise_id 恰恰就是 NULL,等于这功能在客户机上是
# 坏的)。修法:用 0 当"全局/单租户"的哨兵值(NOT NULL DEFAULT 0),唯一键才真生效;存量库幂等迁移。
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS hr_custom_jobs (\n"
    "    id            SERIAL PRIMARY KEY,\n"
    "    enterprise_id INT NOT NULL DEFAULT 0,\n"      # 0=单租户/全局(不能用 NULL:唯一键会失效)
    "    key           VARCHAR(60) NOT NULL,\n"
    "    job_json      TEXT NOT NULL DEFAULT '{}',\n"  # {title,summary,must_have,...,dimensions}
    "    hidden        BOOLEAN DEFAULT FALSE,\n"       # TRUE=下架该 key 的默认岗位
    "    updated_at    TIMESTAMPTZ DEFAULT NOW(),\n"
    "    UNIQUE(enterprise_id, key)\n"
    ");\n"
    # 存量库幂等迁移。**必须先去重再归 0**——正是这个 bug 导致 NULL 行可能已经重复堆积(同 key 多行),直接 UPDATE ... SET 0 会
    # 撞唯一键抛 UniqueViolation →_ensure 每次都炸 → 自定义岗位功能永久瘫痪且不自愈。
    # 去重规则:同 key 保留 id 最大(最新一次保存)的那行,其余删掉。
    "DELETE FROM hr_custom_jobs a USING hr_custom_jobs b "
    "WHERE a.enterprise_id IS NULL AND b.enterprise_id IS NULL "
    "AND a.key = b.key AND a.id < b.id;\n"
    # 再删掉与已存在的 0 行冲突的 NULL 行(0 行是迁移后的权威值)
    "DELETE FROM hr_custom_jobs a USING hr_custom_jobs b "
    "WHERE a.enterprise_id IS NULL AND b.enterprise_id = 0 AND a.key = b.key;\n"
    "UPDATE hr_custom_jobs SET enterprise_id=0 WHERE enterprise_id IS NULL;\n"
    "ALTER TABLE hr_custom_jobs ALTER COLUMN enterprise_id SET DEFAULT 0;\n"
    "ALTER TABLE hr_custom_jobs ALTER COLUMN enterprise_id SET NOT NULL;\n"
)


def _eid(enterprise_id: int | None) -> int:
    """企业维度归一:None(单租户/派生不出) → 0 哨兵值(见上,NULL 会让唯一键失效)。"""
    return int(enterprise_id) if enterprise_id is not None else 0
_schema_ready = False


async def _ensure() -> None:
    global _schema_ready
    if _schema_ready:
        return
    async with get_connection() as conn:
        await conn.execute(_SCHEMA)
    _schema_ready = True


def _normalize(job: dict[str, Any]) -> dict[str, Any]:
    """规整自定义岗位:**维度权重按比例归一到和=100**(与出厂岗位同口径),字段截长。

    原先只在维度为空/全零时才兜底,老板填 60+40+30=130 会原样入库,与 docstring 承诺的「强制和=100」不符(打分提示词里权
    重就失真了)。"""
    dims = []
    for d in (job.get("dimensions") or [])[:8]:
        try:
            name, w = (d[0], int(d[1])) if isinstance(d, (list, tuple)) else (str(d.get("name")), int(d.get("weight", 0)))
        except Exception:  # noqa: BLE001
            continue
        if str(name or "").strip():
            dims.append((str(name).strip()[:30], max(0, min(100, w))))
    total = sum(w for _, w in dims)
    if not dims or total == 0:
        dims = [("相关经验", 40), ("专业能力", 30), ("岗位匹配度", 20), ("稳定性", 10)]
    elif total != 100:   # 按比例归一;末位吸收取整误差,保证严格和=100
        scaled = [(n, max(0, round(w * 100 / total))) for n, w in dims]
        diff = 100 - sum(w for _, w in scaled)
        if scaled:
            scaled[-1] = (scaled[-1][0], max(0, scaled[-1][1] + diff))
        dims = scaled
    return {
        "title": str(job.get("title") or "自定义岗位").strip()[:60],
        "summary": str(job.get("summary") or "").strip()[:500],
        "must_have": [str(x).strip()[:80] for x in (job.get("must_have") or [])[:8] if str(x).strip()],
        "nice_to_have": [str(x).strip()[:80] for x in (job.get("nice_to_have") or [])[:8] if str(x).strip()],
        "red_flags": [str(x).strip()[:80] for x in (job.get("red_flags") or [])[:8] if str(x).strip()],
        "dimensions": dims,
    }


async def upsert_job(enterprise_id: int | None, key: str, job: dict[str, Any]) -> dict[str, Any]:
    """老板新建/修改一个岗位(同 key 覆盖默认岗定义)。"""
    key = (key or "").strip()[:60]
    if not key:
        return {"error": "岗位标识不能为空"}
    clean = _normalize(job)
    await _ensure()
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO hr_custom_jobs(enterprise_id, key, job_json, hidden, updated_at) "
            "VALUES($1,$2,$3,FALSE,NOW()) ON CONFLICT (enterprise_id, key) DO UPDATE "
            "SET job_json=EXCLUDED.job_json, hidden=FALSE, updated_at=NOW()",
            _eid(enterprise_id), key, json.dumps(clean, ensure_ascii=False))
    return {"ok": True, "key": key, **clean}


async def remove_job(enterprise_id: int | None, key: str) -> dict[str, Any]:
    """删自定义岗;若 key 是默认岗 → 记「下架」(该企业下拉不再出现,别家不受影响)。"""
    from poc_pharma.shared import job_templates
    key = (key or "").strip()
    await _ensure()
    async with get_connection() as conn:
        if key in job_templates.all_jobs():   # 默认岗 → 下架标记(可再上架=重新自定义即复活)
            await conn.execute(
                "INSERT INTO hr_custom_jobs(enterprise_id, key, job_json, hidden, updated_at) "
                "VALUES($1,$2,'{}',TRUE,NOW()) ON CONFLICT (enterprise_id, key) DO UPDATE "
                "SET hidden=TRUE, updated_at=NOW()", _eid(enterprise_id), key)
            return {"ok": True, "hidden": key}
        await conn.execute(
            "DELETE FROM hr_custom_jobs WHERE enterprise_id=$1 AND key=$2",
            _eid(enterprise_id), key)
    return {"ok": True, "deleted": key}


async def _rows(enterprise_id: int | None) -> list[dict[str, Any]]:
    await _ensure()
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT key, job_json, hidden FROM hr_custom_jobs "
            "WHERE enterprise_id=$1", _eid(enterprise_id))
    return [dict(r) for r in rows]


async def merged_jobs(enterprise_id: int | None) -> dict[str, dict[str, Any]]:
    """三层合并:默认包 - 下架的 + 自定义的(同 key 覆盖)。失败回落纯默认包。"""
    from poc_pharma.shared import job_templates
    base = dict(job_templates.all_jobs())
    try:
        for r in await _rows(enterprise_id):
            key = str(r["key"])
            if r.get("hidden"):
                base.pop(key, None)
                continue
            try:
                job = json.loads(str(r.get("job_json") or "{}"))
            except Exception:  # noqa: BLE001
                continue
            if job.get("title"):
                job["dimensions"] = [tuple(d) for d in (job.get("dimensions") or [])]
                base[key] = {**job, "custom": True}
    except Exception:  # noqa: BLE001 配置库故障 → 默认包照用,招聘不停摆
        return dict(job_templates.all_jobs())
    return base


async def get_job_for(enterprise_id: int | None, job_key: str, jd: str = "") -> dict[str, Any]:
    """打分取岗(企业感知版):自定义/默认都认;未知 → custom+JD(原有兜底)。"""
    from poc_pharma.shared import job_templates
    jobs = await merged_jobs(enterprise_id)
    job = jobs.get((job_key or "").strip())
    if job:
        return {"key": job_key, **job}
    return job_templates.get_job(job_key, jd)


async def list_jobs_for(enterprise_id: int | None) -> list[dict[str, Any]]:
    """下拉清单(企业感知版):自定义排最前,其后行业岗,最后通用岗。"""
    jobs = await merged_jobs(enterprise_id)
    def _rank(kv: tuple) -> int:
        return 0 if kv[1].get("custom") else 1
    return [{"key": k, "title": v["title"], "summary": v.get("summary", ""),
             "custom": bool(v.get("custom")),
             # 评分维度名（只给名字不给权重·前端排名卡头的灰色小标签用）
             "dimensions": [str(d[0]) for d in (v.get("dimensions") or [])
                            if isinstance(d, list | tuple) and d]}
            for k, v in sorted(jobs.items(), key=_rank)]


__all__ = ["get_job_for", "list_jobs_for", "merged_jobs", "remove_job", "upsert_job"]
