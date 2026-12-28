"""业务台账「开箱自动建表」（A·部署 UX）。

11 张业务台账（报价/合同/跟进/组合/产品图/营销PPT/企业视觉/库存/经营报告/经营建议/客户分析）
原来靠固定 table_id 直写——客户部署到自己飞书时表不存在→写入失败。这里做成和项目/权限/画像/拜访
4 个看板一样的「按名找不到就自动建」：

- env 配了 `FEISHU_TID_<SLUG>`（老板显式指定表）→ 直接用。
- 否则在业务 base（`FEISHU_LEDGER_APP_TOKEN`）里按台账中文名找同名表 → 复用其 table_id。
- 还没有 → 用**首条记录推断字段类型**自动建表（客户 base 里就地生成，开箱即用）。
- 没配 base app_token（如纯本地/未接飞书）→ 返回空，写入优雅跳过（不崩）。

进程内缓存 table_id（幂等·热路径零重复列表）。价格红线/计费正交：只管台账定位，不碰价格/积分。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from poc_pharma.feishu import workspace as _ws

# slug → 台账中文表名（find-or-create 的锚）
_NAMES: dict[str, str] = {
    "quotation": "报价表",
    "contract": "销售合同台账",
    "follow_up": "客户跟进台账",
    "combo": "组合方案台账",
    "product_image": "产品图台账",
    "marketing_ppt": "营销PPT台账",
    "enterprise_visual": "企业视觉物料台账",
    "inventory": "库存建议台账",
    "periodic_report": "经营报告台账",
    "management_advice": "经营建议台账",
    "analytics": "客户分析台账",
    "sales_order": "销售订单台账",
    "customer_agreement": "客户协议台账",
    "content_factory": "内容工厂台账",
    "price": "价格台账",   # 价格补充：一品一行镜像·无出厂价·受管制品类整行不进
}

_cache: dict[str, str] = {}   # slug → 解析到的 table_id（进程内幂等）

# 中央多租户·托管企业：业务台账在中央自家的飞书里——托管企业的报价/合同/跟进等一律不写进去（本地库照旧）。写入器统一回这
# 张回执：调用方不报错，模型也不会对用户说「已记入台账」。
SKIPPED_NOTE = ("本企业没有接入飞书台账，这次没有记进飞书台账（文件和结果本身不受影响）；"
                "回复里不要说已记入台账。")


def write_allowed(eid: Any = None) -> bool:
    """这次能不能写台账（含附件上传）——单租户恒 True；口径见 workspace.ledger_write_allowed。"""
    return _ws.ledger_write_allowed(eid)


def skipped_receipt(**extra: Any) -> dict[str, Any]:
    """托管企业跳过飞书台账时，写入器统一的回执（recorded=False·ledger_skipped=True·附人话说明）。"""
    return {"recorded": False, "ledger_skipped": True, "note": SKIPPED_NOTE, **extra}

# 进程内建表锁：同进程并发写同一缺失台账时，防两协程都「没找到→都去建」→ 同名双表。
_table_locks: dict[str, asyncio.Lock] = {}


def _table_lock(slug: str) -> asyncio.Lock:
    return _table_locks.setdefault(slug, asyncio.Lock())


async def _sync_lock(slug: str) -> bool:
    """跨进程同步锁（Redis SET NX·5 分钟自释放）：防定时任务与手动工具跨容器同表双跑
    →「都没查到该键→都新增」的重复行竞态。Redis 不可用 → fail-open 放行（可用性优先，
    此时仍有进程内建表锁兜底；跨进程双跑概率极低且下轮 upsert 按键收敛）。"""
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        return bool(await r.set(f"ledger:sync:{slug}", "1", nx=True, ex=300))
    except Exception:  # noqa: BLE001
        return True


async def _sync_unlock(slug: str) -> None:
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        await r.delete(f"ledger:sync:{slug}")
    except Exception:  # noqa: BLE001
        pass


def _infer_field(name: str, value: Any) -> dict[str, Any]:
    """从字段名+值推断飞书字段类型（保证写入不因缺字段/类型错而失败）。

    type: 1=文本 2=数字 5=日期 11=人员 15=超链接 17=附件。宁可退化为文本，也不让建表/写入崩。
    """
    if _is_url_value(value):
        # 超链接值 {"link","text"}（bitable_values.url_value）原来落到文本兜底 → 建成文本列，之后每次写都 1254060
        # TextFieldConvFail 进死信
        return {"field_name": name, "type": _URL_TYPE}
    if isinstance(value, list):
        # 人员字段值=[{"id": ou_...}]；附件字段值=[{"file_token": ...}]
        first = value[0] if value else {}
        if isinstance(first, dict) and "file_token" in first:
            return {"field_name": name, "type": 17}          # 附件
        if isinstance(first, dict) and "id" in first:
            return {"field_name": name, "type": 11}          # 人员
        return {"field_name": name, "type": 1}
    if any(k in name for k in ("时间", "日期")) and isinstance(value, (int, float)):
        return {"field_name": name, "type": 5}               # 日期（毫秒时间戳）
    if isinstance(value, bool):
        return {"field_name": name, "type": 1}
    if isinstance(value, (int, float)):
        return {"field_name": name, "type": 2}               # 数字（金额/款数/评分等）
    return {"field_name": name, "type": 1}                    # 文本兜底


async def _list_tables(fc: Any, app_token: str) -> list[dict[str, Any]]:
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client
    token = await fc.get_tenant_access_token()
    r = await get_client().get(
        f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables?page_size=100",
        headers={"Authorization": f"Bearer {token}"}, timeout=15.0)
    return list(r.json().get("data", {}).get("items", []) or [])


async def _create_table(fc: Any, app_token: str, name: str, fields: list[dict[str, Any]]) -> str:
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client
    token = await fc.get_tenant_access_token()
    r = await get_client().post(
        f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"table": {"name": name, "fields": fields}}, timeout=20.0)
    return r.json()["data"]["table_id"]


async def ensure_table(fc: Any, slug: str, sample: dict[str, Any] | None = None) -> str:
    """解析某台账的 table_id：env → 缓存 → 按名找 →（有样本记录则）自动建。取不到返回空串。

    读取方（晨会/汇报）不传 sample → 只 env/缓存/按名找（不建空表）；写入方传首条记录 → 缺表即建。
    任何异常都吞掉返回空（台账是附加功能·绝不拖垮主流程）。
    """
    env_tid = _ws.table_id(slug)
    if env_tid:
        return env_tid
    if slug in _cache:
        return _cache[slug]
    app_token = _ws.ledger_app_token()
    if not app_token:
        return ""                                            # 未接飞书业务 base → 跳过
    name = _NAMES.get(slug, slug)
    try:
        # 建表锁：同进程并发首写只允许一个协程走「找不到→建」，其余等它建完直接吃缓存。
        async with _table_lock(slug):
            if slug in _cache:                               # 等锁期间别人已建好
                return _cache[slug]
            for t in await _list_tables(fc, app_token):
                if t.get("name") == name:
                    _cache[slug] = t["table_id"]
                    return t["table_id"]
            if not sample:                                   # 读取方·不建空表
                return ""
            fields = [_infer_field(k, v) for k, v in sample.items()]
            if not fields:
                return ""
            tid = await _create_table(fc, app_token, name, fields)
            _cache[slug] = tid
            print(f"[ledger_tables] 已在业务 base 自动创建台账「{name}」→ {tid}")
            return tid
    except Exception as e:  # noqa: BLE001 - 建表/列表失败不拖垮台账写入
        print(f"[ledger_tables] ensure_table({slug}) 失败(跳过): {type(e).__name__}")
        return ""


async def _list_records(fc: Any, app_token: str, tid: str) -> list[dict[str, Any]]:
    """读某表全部记录（分页·同步对账用）。返回 [{record_id, fields}]。"""
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client
    token = await fc.get_tenant_access_token()
    out: list[dict[str, Any]] = []
    page = ""
    for _ in range(50):   # 最多 50 页 × 500 = 2.5万行封顶（台账量级足够）
        url = (f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{tid}/records"
               f"?page_size=500" + (f"&page_token={page}" if page else ""))
        r = await get_client().get(url, headers={"Authorization": f"Bearer {token}"}, timeout=20.0)
        data = r.json().get("data", {})
        out.extend(data.get("items", []) or [])
        page = data.get("page_token") or ""
        if not data.get("has_more"):
            break
    return out


async def _update_record(fc: Any, app_token: str, tid: str, record_id: str,
                         fields: dict[str, Any]) -> None:
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client
    token = await fc.get_tenant_access_token()
    await get_client().put(
        f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{tid}/records/{record_id}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"fields": fields}, timeout=20.0)


def _field_text(v: Any) -> str:
    """飞书返回的字段值 → 纯文本键（文本字段返回 str 或 [{"text":..}]）。"""
    if isinstance(v, str):
        return v
    if isinstance(v, list) and v and isinstance(v[0], dict):
        return str(v[0].get("text") or v[0].get("name") or "")
    return str(v or "")


async def upsert_ledger(fc: Any, slug: str, records: list[dict[str, Any]], key_field: str) -> int:
    """幂等同步一批记录到某台账（按 key_field 去重：已存在→更新，没有→新增）。缺表自动建。

    用于「从 DB 同步整表」的台账（销售订单/客户协议）——重复同步不产生重复行。返回处理行数。
    价格红线正交：records 由调用方在源头置好（处方药协议价已 null），这里只搬运。
    中央多租户下本次会话不属于中央自家（托管企业·含经 Esther 转达）→ 0，不建表也不读写。
    没有会话号的路径（面板改价后镜像价格台账）由调用方按数据归属企业先判 write_allowed(eid)。
    """
    if not records:
        return 0
    if not write_allowed():
        return 0      # 中央多租户·托管企业：台账在中央自家飞书 → 不写（不建表·不读表）
    app_token = _ws.ledger_app_token()
    if not app_token:
        return 0
    # 跨进程互斥：定时任务(cockpit)与手动工具(client/cockpit)撞同一台账时只跑一个，
    # 另一个本轮跳过（幂等·下轮/重试自然补齐）——防「都没查到→都新增」双重行。
    if not await _sync_lock(slug):
        print(f"[ledger_tables] {slug} 另一同步正在进行·本轮跳过(幂等·下轮补齐)")
        return 0
    try:
        tid = await ensure_table(fc, slug, records[0])
        if not tid:
            return 0
        try:
            existing = {_field_text(r.get("fields", {}).get(key_field)): r.get("record_id")
                        for r in await _list_records(fc, app_token, tid)}
        except Exception as e:  # noqa: BLE001
            # 财务/订单数据宁可晚一轮，绝不冒重复行险：读现有失败=看不见已有键→继续写
            # 必然全量新增=双重对账单。中止本轮（下轮网络恢复后按键收敛，无脏数据）。
            print(f"[ledger_tables] upsert 读现有失败({type(e).__name__})→中止本轮(防重复行·下轮重试)")
            return 0
        n = 0
        for rec in records:
            k = str(rec.get(key_field, ""))
            rid = existing.get(k)
            try:
                if rid:
                    await _update_record(fc, app_token, tid, rid, rec)
                else:
                    await fc.write_bitable_records(app_token, tid, [rec])
                n += 1
            except Exception as e:  # noqa: BLE001 - 单行失败不拖垮整批
                print(f"[ledger_tables] upsert 单行失败({k}): {type(e).__name__}")
        return n
    finally:
        await _sync_unlock(slug)


async def write_ledger(fc: Any, slug: str, records: list[dict[str, Any]]) -> bool:
    """写一批记录到某台账（缺表自动建）。单一咽喉：11 个写入器统一走这里。

    返回是否真写入（无 base/无表/无记录 → False·优雅跳过不抛）。
    中央多租户下本次会话不属于中央自家（托管企业·含经 Esther 转达）→ False，不建表也不写。
    """
    if not records:
        return False
    if not write_allowed():
        return False
    app_token = _ws.ledger_app_token()
    tid = await ensure_table(fc, slug, records[0])
    if not (app_token and tid):
        return False
    records = await fit_url_fields(fc, app_token, tid, records)
    await fc.write_bitable_records(app_token, tid, records)
    return True


# ── 超链接列自适应（经营建议台账死信根治）──────────────────────────────────
# 已经建错类型的老表（预建样本给了附件列 / 首写推断成了文本列）：写超链接值前按表里真实的列类型改写——
#   超链接列 → 原样；文本列 → 写成纯网址文字；附件等其它类型 → 整列没有任何数据时改成超链接列
#   （`LEDGER_URL_COLUMN_REPAIR=0` 关掉），列里已有数据或改不成 → 这一栏不写（整行照样写进去，不再进死信）。
# 只在记录里真有超链接值时才去读列信息（其它台账零额外调用）。读不到列信息 → 原样写（失败照旧进死信）。
_URL_TYPE = 15
_TEXT_TYPE = 1
_FIELDS_TTL = 600.0
_fields_cache: dict[tuple[str, str], tuple[float, dict[str, dict[str, Any]]]] = {}


def _is_url_value(v: Any) -> bool:
    return (isinstance(v, dict) and bool(v) and set(v) <= {"link", "text"}
            and isinstance(v.get("link"), str) and bool(v.get("link")))


async def _list_fields(fc: Any, app_token: str, tid: str) -> dict[str, dict[str, Any]]:
    """某表的列：{列名: 列信息(field_id/type/…)}。带 10 分钟进程内缓存。读失败抛。"""
    import time as _t
    key = (app_token, tid)
    hit = _fields_cache.get(key)
    if hit and _t.monotonic() - hit[0] < _FIELDS_TTL:
        return hit[1]
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client
    token = await fc.get_tenant_access_token()
    out: dict[str, dict[str, Any]] = {}
    page = ""
    for _ in range(5):
        url = (f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{tid}/fields?page_size=100"
               + (f"&page_token={page}" if page else ""))
        r = await get_client().get(url, headers={"Authorization": f"Bearer {token}"}, timeout=15.0)
        body = r.json()
        if body.get("code") != 0:
            raise RuntimeError(f"读列失败 {body.get('code')}")
        data = body.get("data") or {}
        for it in data.get("items") or []:
            if it.get("field_name"):
                out[str(it["field_name"])] = it
        page = data.get("page_token") or ""
        if not data.get("has_more"):
            break
    _fields_cache[key] = (_t.monotonic(), out)
    return out


async def _column_empty(fc: Any, app_token: str, tid: str, name: str) -> bool:
    recs = await _list_records(fc, app_token, tid)
    return not any((r.get("fields") or {}).get(name) for r in recs)


async def _set_field_type(fc: Any, app_token: str, tid: str, field: dict[str, Any], type_: int) -> bool:
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client
    token = await fc.get_tenant_access_token()
    r = await get_client().put(
        f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{tid}/fields/{field['field_id']}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"field_name": field["field_name"], "type": type_}, timeout=20.0)
    return r.json().get("code") == 0


async def _url_plan(fc: Any, app_token: str, tid: str, name: str, field: dict[str, Any] | None) -> str:
    """某个超链接值该怎么写：keep=原样 / text=写纯网址文字 / drop=这一栏不写。"""
    if field is None:
        return "keep"                                         # 表里没这列：照旧（飞书报错如实进死信）
    t = int(field.get("type") or 0)
    if t == _URL_TYPE:
        return "keep"
    if t == _TEXT_TYPE:
        return "text"
    if os.getenv("LEDGER_URL_COLUMN_REPAIR", "1") != "0" and field.get("field_id"):
        try:
            if await _column_empty(fc, app_token, tid, name) and \
                    await _set_field_type(fc, app_token, tid, field, _URL_TYPE):
                _fields_cache.pop((app_token, tid), None)
                print(f"[ledger_tables] 「{name}」列原为类型 {t} 且没有数据 → 已改成超链接列")
                return "keep"
        except Exception as e:  # noqa: BLE001
            print(f"[ledger_tables] 「{name}」列改超链接失败(跳过): {type(e).__name__}")
    print(f"[ledger_tables] 「{name}」列是类型 {t}、放不下超链接 → 这一栏不写，其余照写")
    return "drop"


async def _create_field(fc: Any, app_token: str, tid: str, field: dict[str, Any]) -> bool:
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client
    token = await fc.get_tenant_access_token()
    r = await get_client().post(
        f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{tid}/fields",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"field_name": field["field_name"], "type": int(field["type"])}, timeout=20.0)
    return r.json().get("code") == 0


async def ensure_columns(fc: Any, slug: str, sample: dict[str, Any]) -> set[str]:
    """写入前给**已经建好的老表**补上新加的几列（按样本值定类型·与建表同一个 _infer_field）。返回这几列里此刻能写的列名；表还
    没建 → 全部（write_ledger 会按记录建表、自然带上）；读不到列 / 建列失败 → 不含它（调用方把这一栏去掉再写，整行照样
    进台账、不进死信）。只在记录里真有这几列时才调（别的写入零额外调用）。绝不抛。"""
    want = set(sample)
    if not want:
        return set()
    if getattr(fc, "mock_mode", False):
        return want
    try:
        app_token = _ws.ledger_app_token()
        tid = await ensure_table(fc, slug)        # 不带样本：只找、不建
        if not (app_token and tid):
            return want
        fields = await _list_fields(fc, app_token, tid)
        have = want & set(fields)
        for name in sorted(want - have):
            try:
                if await _create_field(fc, app_token, tid, _infer_field(name, sample[name])):
                    have.add(name)
                    _fields_cache.pop((app_token, tid), None)
                    print(f"[ledger_tables] 「{_NAMES.get(slug, slug)}」补上新列「{name}」")
            except Exception as e:  # noqa: BLE001 - 建不了这一列：这一栏不写
                print(f"[ledger_tables] 「{name}」列补建失败(这一栏不写): {type(e).__name__}")
        return have
    except Exception as e:  # noqa: BLE001
        print(f"[ledger_tables] 读列失败(新列不写): {type(e).__name__}")
        return set()


async def fit_url_fields(fc: Any, app_token: str, tid: str,
                         records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按表里真实的列类型改写超链接值（见上）。不改动入参；没有超链接值 → 原样返回。绝不抛。"""
    names = {k for r in records for k, v in r.items() if _is_url_value(v)}
    if not names or not app_token or not tid:
        return records
    try:
        fields = await _list_fields(fc, app_token, tid)
        plan = {n: await _url_plan(fc, app_token, tid, n, fields.get(n)) for n in sorted(names)}
    except Exception as e:  # noqa: BLE001 - 读不到列信息 → 原样写（失败照旧进死信）
        print(f"[ledger_tables] 读列类型失败(原样写): {type(e).__name__}")
        return records
    out: list[dict[str, Any]] = []
    for r in records:
        nr: dict[str, Any] = {}
        for k, v in r.items():
            p = plan.get(k, "keep") if _is_url_value(v) else "keep"
            if p == "drop":
                continue
            nr[k] = v["link"] if p == "text" else v
        out.append(nr)
    return out


# ── 一键预建全部台账（部署完 18 张表就都建好·别等首次用到才建）──────────────
# 每 slug 一个「列齐全」样本（**必须是各写入器实际列的超集**·多一空列无害·少一列则真写崩）。
# 样本值只用于 _infer_field 定类型（建表不插数据·零价格·价格红线正交）：
#   文本"示例"→type1 / 数字 1→type2 / 日期毫秒 →type5 / [{"id"}]→人员11 / [{"file_token"}]→附件17
_DATE = 1_700_000_000_000        # 毫秒时间戳（触发日期字段）
_PERSON = [{"id": "seed"}]       # 人员字段占位（操作者）
_ATTACH = [{"file_token": "seed"}]   # 附件字段占位
# 超链接字段占位：经营建议台账的「文档链接」写入器写的是超链接值，原来样本用了附件占位 →预建出附件列，之后每次写都
# 1254069 AttachFieldConvFail 进死信（中央 8 月起 7 条全失败）
_URL = {"link": "https://www.feishu.cn", "text": "示例"}
_SEED_SAMPLES: dict[str, dict[str, Any]] = {
    "quotation": {"客户": "示例", "金额": 1, "产品款数": 1, "报价时间": _DATE,
                  "操作者": _PERSON, "报价单PDF": _ATTACH, "特批折扣": "示例", "审批单号": "示例"},   # E7 两列（文本）
    "contract": {"客户": "示例", "合同总额": 1, "产品款数": 1, "合同日期": _DATE, "操作者": _PERSON,
                 "合同附件": _ATTACH},
    "follow_up": {"客户": "示例", "跟进类型": "示例", "跟进事项": "示例", "跟进结果": "示例",
                  "优先级评分": 1, "下次跟进日期": _DATE, "跟进附件": _ATTACH},
    "combo": {"客户": "示例", "应用场景": "示例", "产品款数": 1, "方案日期": _DATE, "方案附件": _ATTACH},
    "product_image": {"产品名称": "示例", "产品ID": "示例", "规格": "示例", "适用说明": "示例",
                      "生成日期": _DATE, "产品图附件": _ATTACH},
    "marketing_ppt": {"客户": "示例", "PPT主题": "示例", "产品款数": 1, "生成日期": _DATE,
                      "PPT附件": _ATTACH},
    "enterprise_visual": {"企业名称": "示例", "物料类型": "示例", "页数": 1,
                          "价格合规抹除": "示例", "生成日期": _DATE, "物料附件": _ATTACH},
    "inventory": {"分析日期": _DATE, "断货数": 1, "危急数": 1, "偏低数": 1, "积压数": 1,
                  "重点品类": "示例", "高价值产品": "示例", "总结": "示例"},
    "periodic_report": {"报告日期": _DATE, "报告周期": "示例", "客户总数": 1, "VIP数": 1,
                        "产品数": 1, "协议数": 1, "公司": "示例", "KPI摘要": "示例",
                        "报告附件": _ATTACH},
    "management_advice": {"分析日期": _DATE, "关注领域": "示例", "文档链接": _URL},
    "analytics": {"分类名称": "示例", "分析维度": "示例", "占比": 1, "客户数": 1},
    "sales_order": {"订单号": "示例", "客户名称": "示例", "客户编号": "示例", "销售员": "示例",
                    "状态": "示例", "下单日期": _DATE, "金额": 1},
    "customer_agreement": {"协议号": "示例", "客户名称": "示例", "客户编号": "示例", "品名": "示例",
                           "品类": "示例", "生效日": "示例", "到期日": "示例", "协议价": 1},
    "content_factory": {"标题": "示例", "渠道": "示例", "选题": "示例", "字数": 1, "状态": "示例"},
    # 价格台账（B7）：列名带「日期/时间」才会建成日期字段；没有「出厂价」列=底价永不进飞书
    "price": {"产品ID": "示例", "品名": "示例", "规格": "示例", "状态": "示例", "批发价": 1,
              "零售价": 1, "会员价": 1, "生效日期": _DATE, "活动截止日期": _DATE, "更新时间": _DATE},
}


async def seed_all_tables(fc: Any) -> dict[str, Any]:
    """一键把全部业务台账 + 4 看板表在客户飞书 base 里**预先建好**（部署/开通后一次性建齐）。

    每张表走 `ensure_table`（找到就复用·没有才建·幂等），不插任何数据行（零价格·价格红线正交）。
    没接飞书业务 base（`FEISHU_LEDGER_APP_TOKEN` 空）→ 直接返回 skipped（优雅·不崩）。
    返回 {ok, created:[名], existed:[名], failed:[名], skipped:bool}。
    """
    if not _ws.ledger_app_token():
        return {"ok": False, "skipped": True, "reason": "未接飞书业务 base",
                "created": [], "existed": [], "failed": []}
    created: list[str] = []
    existed: list[str] = []
    failed: list[str] = []
    # 13 张业务台账（sample→缺表即建）
    for slug, sample in _SEED_SAMPLES.items():
        name = _NAMES.get(slug, slug)
        before = slug in _cache
        try:
            tid = await ensure_table(fc, slug, sample)
            if tid:
                (existed if before else created).append(name)
            else:
                failed.append(name)
        except Exception:  # noqa: BLE001 - 单表失败不拖垮其余
            failed.append(name)
    # 4 个看板表（各自 _ensure_table·固定 schema）
    for mod_name, label in (("project_board", "项目进度台账"), ("rbac_board", "员工权限台账"),
                            ("profile_board", "客户画像台账"), ("visit_board", "客户拜访台账")):
        try:
            mod = __import__(f"poc_pharma.feishu.{mod_name}", fromlist=["_ensure_table"])
            tid = await mod._ensure_table(fc)
            (created if tid else failed).append(label)
        except Exception:  # noqa: BLE001
            failed.append(label)
    return {"ok": not failed, "skipped": False,
            "created": created, "existed": existed, "failed": failed}
