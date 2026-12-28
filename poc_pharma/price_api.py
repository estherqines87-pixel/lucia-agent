"""价格管理后端 API（价格补充 组）。

批量导入（预览→提交→撤销）/ 价格列表与历史 / 上下架与取消活动 / 变更记录 CSV / 价目表 PDF。

为什么单独成模块：dashboard_api.py 文件头明文「本模块绝不查 prices / customer_agreements」且有
源码锁——价格面板是老板/经理专属的另一张皮，这里单独建 router，挂法与 dashboard_router 同款
（main.py `app.router.routes.extend`）。鉴权复用 dashboard_api 的 current_user / _biz_viewer。

价格红线（本模块第一红线·行为锁 test_price_batch_a）：
- 受管制/敏感品类（rx_categories.sensitive_categories，用前 refresh_extra）的价格数字在任何返回体 /
  预览 / CSV / 价目表里**恒不出现**，只许出现「受管制·N 条记录」这类计数；库里有价≠会报价。
- 出厂价只给老板：manager 在列表/历史/预览/CSV 里一律拿不到 factory。
- 所有查询走 tenant_and 按企业隔离；**写库只经 db/price_admin**（本模块自己不写任何一行）。
- 撤销=打标记不删（price_admin.undo_import_batch）；同一预览 token 二次提交拒绝（Redis 原子 delete）。
"""
from __future__ import annotations

import asyncio
import base64
import csv
import io
import json
import re
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import _biz_viewer
from poc_pharma.db import db_client
from poc_pharma.db import price_admin as pa
from poc_pharma.db.db_client import is_off_shelf, pick_effective_price
from poc_pharma.shared import money
from poc_pharma.shared import price_page_approval as ppa
from poc_pharma.shared import stepup as _stepup
from poc_pharma.shared.clock import now_local
from poc_pharma.shared.tenant import tenant_and

router = APIRouter()
# 高危操作再验身（shared/stepup）：改价/导入提交/撤销/结束活动 —— **老板直办那条**要最近 10 分钟内验过身（428 +
# X-QK-Reauth）；经理走审批单的不在此列（老板批准那一步在 approvals/decide 再验身）。
_price_writer = _stepup.guarded(_biz_viewer, only_if=lambda u: not ppa.needs_approval(u))

_PREVIEW_TTL = 30 * 60
_MAX_UPLOAD_BYTES = 5 * 1024 * 1024
_MAX_ROWS = 2000
_DIFF_WARN_PCT = 30.0
_TIER_LABELS = {"factory": "出厂价", "wholesale": "批发价", "retail": "零售价", "vip": "会员价"}
_PRICE_FIELDS = ("factory", "wholesale", "retail", "vip")
_RX_NOTICE = "受管制品类·价格不显示·入库后 AI 也不会报"


# ── 请求体 ───────────────────────────────────────────────────────────────
class ImportCommitBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    batch_token: str = ""
    effective_from: str | None = None
    ui: int = 0   # 新前端带 2=认识「已提交审批」；老桌面端不带 → 待批时回 409 让它把说明原样显示


class ImportUndoBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    batch_id: int | str | None = None
    ui: int = 0   # 新前端带 2=认识「已提交审批」；老桌面端不带 → 待批时回 409 让它把说明原样显示


class StatusBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    product_id: str = ""
    status: str = ""
    until: str | None = None
    ui: int = 0   # 新前端带 2=认识「已提交审批」；老桌面端不带 → 待批时回 409 让它把说明原样显示


class CancelPromoBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    product_id: str = ""
    ui: int = 0   # 新前端带 2=认识「已提交审批」；老桌面端不带 → 待批时回 409 让它把说明原样显示


class PricelistBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tier: str = "wholesale"
    customer_id: str | None = None


# ── 小工具 ───────────────────────────────────────────────────────────────
def _eid(user: dict[str, Any]) -> int | None:
    v = user.get("enterprise_id")
    return int(v) if v is not None else None


def _who(user: dict[str, Any]) -> str:
    return str(user.get("account") or user.get("name") or "")[:120]


def _is_boss(user: dict[str, Any]) -> bool:
    return user.get("role") == "boss"


def _today() -> date:
    return now_local().date()


def _f(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _d(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v)[:10]


def _ts(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.isoformat(timespec="seconds")
    return str(v)


async def _sensitive() -> frozenset[str]:
    from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
    await refresh_extra()
    return sensitive_categories()


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


def _log(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001 - 留痕失败不影响主流程
        pass


# ── 列名识别（中英文/常见别名）──────────────────────────────────────────
_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "product_id": ("product_id", "productid", "pid", "sku", "id", "产品id", "产品编号", "编号",
                   "产品编码", "编码", "货号", "产品代码", "代码", "商品编号", "商品编码"),
    "product_name": ("product_name", "productname", "name", "product", "产品名", "品名", "产品名称",
                     "名称", "商品名", "商品名称", "产品"),
    "category": ("category", "品类", "类别", "分类", "类目", "产品类别", "产品分类", "商品类别"),
    "spec": ("spec", "specification", "规格", "规格型号", "型号"),
    "manufacturer": ("manufacturer", "maker", "厂家", "生产厂家", "厂商", "制造商", "生产商"),
    "factory": ("factory", "factory_price", "factoryprice", "cost", "cost_price", "costprice",
                "出厂价", "成本价", "进价", "采购价", "成本", "进货价", "出厂"),
    "wholesale": ("wholesale", "wholesale_price", "wholesaleprice", "批发价", "批发"),
    "retail": ("retail", "retail_price", "retailprice", "零售价", "零售", "建议零售价", "标价"),
    "vip": ("vip", "vip_price", "vipprice", "member_price", "memberprice", "会员价", "vip价",
            "会员", "会员价格"),
    "effective_from": ("effective_from", "effectivefrom", "start", "start_date", "startdate", "from",
                       "生效日", "生效日期", "起始日", "开始日", "开始日期", "生效", "起始日期"),
    "effective_to": ("effective_to", "effectiveto", "end", "end_date", "enddate", "to", "结束日",
                     "结束日期", "失效日", "截止日", "截止日期", "到期日", "结束", "失效日期"),
}
_ALIAS_INDEX: dict[str, str] = {a: f for f, als in _COLUMN_ALIASES.items() for a in als}
_PAREN = re.compile(r"[（(【\[].*?[)）】\]]")


def _norm_header(h: Any) -> str:
    s = str(h or "").strip().lower()
    s = _PAREN.sub("", s)
    for ch in (" ", "　", "-", "¥", "￥", "元", ":", "：", "*", "＊"):
        s = s.replace(ch, "")
    return s


def map_columns(headers: list[Any]) -> dict[int, str]:
    """表头 → {列序号: 字段}。同一字段只认第一列；认不出的列忽略。"""
    out: dict[int, str] = {}
    taken: set[str] = set()
    for i, h in enumerate(headers):
        f = _ALIAS_INDEX.get(_norm_header(h))
        if f and f not in taken:
            out[i] = f
            taken.add(f)
    return out


def parse_table(filename: str, raw: bytes) -> list[list[Any]]:
    """xlsx（首个工作表）/ csv → 行列表；全空行丢掉。认不出的格式 → 400。"""
    name = (filename or "").lower()
    rows: list[list[Any]] = []
    if name.endswith((".xlsx", ".xlsm")):
        import openpyxl  # 懒加载（与 feishu/ingest 同口径）
        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="这个 Excel 文件打不开，请另存为 .xlsx 后重试") from exc
        try:
            ws = wb.worksheets[0]
            for r in ws.iter_rows(values_only=True):
                rows.append(list(r))
                if len(rows) > _MAX_ROWS + 1:
                    break
        finally:
            wb.close()
    elif name.endswith((".csv", ".txt")):
        text = None
        for enc in ("utf-8-sig", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise HTTPException(status_code=400, detail="文件编码认不出来，请用 Excel 另存为 .xlsx 后重试")
        for r in csv.reader(io.StringIO(text)):
            rows.append(list(r))
            if len(rows) > _MAX_ROWS + 1:
                break
    else:
        raise HTTPException(status_code=400, detail="只支持 .xlsx 或 .csv 文件")
    cleaned = [r for r in rows if any(str(c).strip() for c in r if c is not None)]
    if not cleaned:
        raise HTTPException(status_code=400, detail="文件是空的，没有读到任何内容")
    if len(cleaned) - 1 > _MAX_ROWS:
        raise HTTPException(status_code=400, detail=f"一次最多导入 {_MAX_ROWS} 行，请分批导入")
    return cleaned


def _num(v: Any) -> tuple[float | None, str | None]:
    """格子 → (数字, 错误人话)。空=None。"""
    if v is None:
        return None, None
    if isinstance(v, bool):
        return None, "不是数字"
    if isinstance(v, (int, float, Decimal)):
        return float(v), None
    s = str(v).strip()
    for ch in ("¥", "￥", ",", "，", " ", "元", "rm", "RM", "$"):
        s = s.replace(ch, "")
    if not s:
        return None, None
    try:
        return float(s), None
    except ValueError:
        return None, "不是数字"


def _date(v: Any) -> tuple[date | None, str | None]:
    if v is None:
        return None, None
    if isinstance(v, datetime):
        return v.date(), None
    if isinstance(v, date):
        return v, None
    s = str(v).strip()
    if not s:
        return None, None
    s = s.replace("/", "-").replace(".", "-").replace("年", "-").replace("月", "-").replace("日", "")
    if re.fullmatch(r"\d{8}", s):
        s = f"{s[:4]}-{s[4:6]}-{s[6:]}"
    try:
        return date.fromisoformat(s[:10]), None
    except ValueError:
        return None, "日期要写成 2026-10-20 这种格式"


def _cell(raw: list[Any], colmap: dict[int, str], field: str) -> Any:
    for i, f in colmap.items():
        if f == field:
            return raw[i] if i < len(raw) else None
    return None


def _text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


async def _all_products(eid: int | None) -> list[dict[str, Any]]:
    params: list[Any] = []
    t = tenant_and(eid, params)
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            "SELECT product_id, product_name, category, spec, status, off_shelf_until "
            f"FROM products WHERE TRUE{t}", *params)
    return [dict(r) for r in rows]


async def _prices_for(eid: int | None, pids: list[str]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    if not pids:
        return out
    params: list[Any] = [pids]
    t = tenant_and(eid, params)
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT * FROM prices WHERE product_id = ANY($1::text[]){t}", *params)
    for r in rows:
        out.setdefault(str(r["product_id"]), []).append(dict(r))
    return out


def _mask_row(row: dict[str, Any], boss: bool) -> dict[str, Any]:
    """返回给前端的行：受管制四格全 null；manager 出厂价 null。原行（存 Redis）不动。"""
    out = dict(row)
    if out.get("sensitive"):
        for k in _PRICE_FIELDS:
            out[k] = None
    elif not boss:
        out["factory"] = None
    return out


def judge_rows(
    data_rows: list[list[Any]],
    colmap: dict[int, str],
    products: list[dict[str, Any]],
    current_by_pid: dict[str, dict[str, Any] | None],
    sens: frozenset[str],
    auto_prefix: str,
) -> list[dict[str, Any]]:
    """纯函数：逐行判定 action/warnings/sensitive（行里保留真实数字·对外返回前再 _mask_row）。"""
    by_id = {str(p["product_id"]): p for p in products}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for p in products:
        by_name.setdefault(str(p.get("product_name") or "").strip().lower(), []).append(p)
    categories = {str(p.get("category") or "") for p in products}
    seen_new: set[str] = set()
    out: list[dict[str, Any]] = []
    for n, raw in enumerate(data_rows, start=2):           # 第 1 行是表头
        errors: list[str] = []
        warns: list[str] = []
        pid = _text(_cell(raw, colmap, "product_id"))[:20]
        name = _text(_cell(raw, colmap, "product_name"))[:200]
        cat_in = _text(_cell(raw, colmap, "category"))[:50]
        spec = _text(_cell(raw, colmap, "spec"))[:100]
        maker = _text(_cell(raw, colmap, "manufacturer"))[:200]
        tiers: dict[str, float | None] = {}
        for k in _PRICE_FIELDS:
            v, err = _num(_cell(raw, colmap, k))
            if err:
                errors.append(f"{_TIER_LABELS[k]}{err}")
            elif v is not None and v < 0:
                errors.append(f"{_TIER_LABELS[k]}不能是负数")
            tiers[k] = v
        d_from, err = _date(_cell(raw, colmap, "effective_from"))
        if err:
            errors.append(f"生效日{err}")
        d_to, err = _date(_cell(raw, colmap, "effective_to"))
        if err:
            errors.append(f"结束日{err}")
        if d_from and d_to and d_to < d_from:
            errors.append("结束日早于生效日")

        prod = by_id.get(pid) if pid else None
        if prod is None and name:
            cands = by_name.get(name.lower(), [])
            if len(cands) == 1 and not pid:
                prod = cands[0]
            elif len(cands) > 1 and not pid:
                errors.append(f"产品名有 {len(cands)} 个同名，请填产品ID")
        if prod is None and not pid and not name:
            errors.append("缺产品ID和产品名")

        if prod is not None:
            action = "price"
            pid = str(prod["product_id"])
            name = str(prod.get("product_name") or name)
            category = str(prod.get("category") or "")
            if cat_in and cat_in != category:
                warns.append(f"品类与库里不一致（库里是「{category}」），以库里为准")
            if str(prod.get("status") or "on_sale") == "discontinued":
                warns.append("该产品已停售")
            cur = current_by_pid.get(pid)
            # 库里品类或文件里写的品类任一在敏感名单 → 按敏感处理（宁可多藏）
            is_rx = category in sens or (bool(cat_in) and cat_in in sens)
            if errors:                             # 格子本身就有错，不再叠「没填价」类提示
                pass
            elif all(tiers[k] is None for k in _PRICE_FIELDS):
                errors.append("没有填任何价格")
            elif d_to is None and cur is None and any(tiers[k] is None for k in _PRICE_FIELDS[:3]):
                errors.append("这个产品还没有正常价，第一次录价要把出厂价、批发价、零售价三格都给齐")
            if cur and not is_rx:                  # 受管制行连「差 X%」都不给（百分比也能反推价）
                for k in _PRICE_FIELDS:
                    v, old = tiers.get(k), _f(cur.get(f"{k}_price"))
                    if v is not None and old:
                        pct = abs(v - old) / old * 100
                        if pct >= _DIFF_WARN_PCT:
                            warns.append(f"{_TIER_LABELS[k]}比当前价差 {pct:.0f}%")
                if (tiers.get("retail") is not None and tiers.get("wholesale") is None
                        and _f(cur.get("wholesale_price")) is not None
                        and tiers["retail"] < float(cur["wholesale_price"])):
                    warns.append("零售价低于当前批发价")
        else:
            action = "new_product"
            category = cat_in
            if not name:
                errors.append("新产品缺产品名")
            if not category:
                errors.append("新产品缺品类")
            elif category not in categories and category not in sens:
                warns.append("新品类，请确认")
            if not pid:
                pid = f"{auto_prefix}{n:04d}"
                warns.append(f"未给产品ID，入库时自动编号 {pid}")
            if pid in seen_new:
                action = "price"
                warns.append("同文件内重复产品，只建一次")
            else:
                seen_new.add(pid)
                if d_to is not None:
                    errors.append("新产品第一条价格必须是正常价（不要填结束日）")
                if any(tiers[k] is None for k in _PRICE_FIELDS[:3]):
                    errors.append("新产品首次录价要把出厂价、批发价、零售价三格都给齐")
            is_rx = category in sens

        w, r, f, v = tiers.get("wholesale"), tiers.get("retail"), tiers.get("factory"), tiers.get("vip")
        if w is not None and r is not None and r < w:
            errors.append("零售价低于批发价")
        if w is not None and f is not None and f > w:
            warns.append("出厂价高于批发价（亏本）")
        if w is not None and v is not None and v > w:
            warns.append("会员价高于批发价")
        if is_rx:
            warns.append(_RX_NOTICE)
        if errors:
            action = "error"
        out.append({
            "row": n, "product_id": pid, "product_name": name, "category": category,
            "spec": spec, "manufacturer": maker, "action": action,
            "factory": f, "wholesale": w, "retail": r, "vip": v,
            "effective_from": d_from.isoformat() if d_from else None,
            "effective_to": d_to.isoformat() if d_to else None,
            "warnings": warns + errors, "error": "；".join(errors), "sensitive": is_rx,
        })
    return out


def _summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "new_products": sum(1 for r in rows if r["action"] == "new_product"),
        "price_rows": sum(1 for r in rows if r["action"] == "price"),
        "errors": sum(1 for r in rows if r["action"] == "error"),
        "sensitive": sum(1 for r in rows if r["sensitive"]),
    }


def _pv_key(eid: int | None, token: str) -> str:
    return f"price_import:{eid if eid is not None else 0}:{token}"


# ── A1 导入：预览 / 提交 / 撤销 / 批次 ───────────────────────────────────
@router.post("/api/dashboard/prices/import/preview")
async def import_preview(file: UploadFile = File(...),
                         user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="文件是空的")
    if len(raw) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="文件超过 5MB，请拆小一点再传")
    filename = file.filename or "upload"
    # 解析之前先查毒（与其它上传入口同一口径 universal_reader.scan_first）——拦下 → 422 + 那句话，不解析不暂存；没配引擎 =
    # 照原样往下走，回包多一个 scan（界面显示「未启用查毒」）
    from poc_pharma.dashboard_api import _scan_or_422
    scan = await _scan_or_422(filename, raw, "price", user)
    table = await asyncio.to_thread(parse_table, filename, raw)   # 5MB xlsx 同步解析卡主循环 1~3 秒
    colmap = map_columns(table[0])
    fields = set(colmap.values())
    if "product_id" not in fields and "product_name" not in fields:
        raise HTTPException(status_code=400, detail="认不出产品列：表头需要有「产品ID」或「产品名」")
    if not fields & set(_PRICE_FIELDS):
        raise HTTPException(status_code=400, detail="认不出价格列：表头需要有批发价/零售价/会员价/出厂价之一")
    eid = _eid(user)
    products = await _all_products(eid)
    data_rows = table[1:]
    ref_ids = {_text(_cell(r, colmap, "product_id")) for r in data_rows}
    ref_names = {_text(_cell(r, colmap, "product_name")).lower() for r in data_rows}
    touched = [str(p["product_id"]) for p in products
               if str(p["product_id"]) in ref_ids
               or str(p.get("product_name") or "").strip().lower() in ref_names]
    prices = await _prices_for(eid, touched)
    today = _today()
    current = {pid: pick_effective_price(prices.get(pid, []), today) for pid in touched}
    sens = await _sensitive()
    token = secrets.token_urlsafe(12)
    auto_prefix = "IMP" + secrets.token_hex(2).upper()
    rows = judge_rows(data_rows, colmap, products, current, sens, auto_prefix)
    payload = {"filename": filename, "rows": rows, "created_by": _who(user),
               "columns": sorted(fields), "created_at": now_local().isoformat(timespec="seconds")}
    try:
        r = await _redis()
        await r.set(_pv_key(eid, token), json.dumps(payload, ensure_ascii=False), ex=_PREVIEW_TTL)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="预览暂存失败，请稍后再试") from exc
    boss = _is_boss(user)
    return {
        "batch_token": token,
        "filename": filename,
        "columns": sorted(fields),
        "rows": [_mask_row(x, boss) for x in rows],
        "summary": _summary(rows),
        "expires_in_minutes": _PREVIEW_TTL // 60,
        "scan": scan,
    }


async def _take_preview(eid: int | None, token: str) -> dict[str, Any]:
    """取走预览（原子 delete=同一 token 只能提交一次）。"""
    if not token:
        raise HTTPException(status_code=400, detail="缺少预览标识，请重新上传文件")
    r = await _redis()
    key = _pv_key(eid, token)
    blob = await r.get(key)
    if not blob:
        done = await r.get(key + ":done")
        if done:
            d0 = done.decode() if isinstance(done, bytes) else str(done)
            if d0.startswith("审批单"):
                raise HTTPException(status_code=409, detail=f"这批已经提交审批了（{d0}），审批通过后自动生效")
            raise HTTPException(status_code=409, detail=f"这批已经提交过了（批次 #{d0}），不能重复提交")
        raise HTTPException(status_code=404, detail="预览已过期（30 分钟），请重新上传文件")
    if not await r.delete(key):
        raise HTTPException(status_code=409, detail="这批正在提交或已提交，不能重复提交")
    return json.loads(blob)


async def _peek_preview(eid: int | None, token: str) -> dict[str, Any] | None:
    """只看不取（组织架构：经理额度内直办要先再验身——428 之前不能把预览取走，否则验完身预览已经没了）。"""
    if not token:
        return None
    try:
        blob = await (await _redis()).get(_pv_key(eid, token))
        return json.loads(blob) if blob else None
    except Exception:  # noqa: BLE001
        return None


async def _import_measure(eid: int | None, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """经理导入能不能按「改正常价幅度」额度直办：只认「改现有产品的正常价」——有新产品 / 活动价（带结束日）/ 受管制行 /
    改出厂价 / 改完低于出厂价（价格红线·永远只老板）/ 没有当前正常价可比 → None（没有可比的数，不接额度·照常落审批单）。
    都能比 → {"item": "price_change_pct", "value": 各行各格涨跌幅度（取绝对值）里最大的那个}。"""
    valid = [r for r in rows if r.get("action") != "error"]
    if not valid:
        return None
    for r in valid:
        if r.get("action") != "price" or r.get("sensitive") or r.get("effective_to") or r.get("factory") is not None:
            return None
    pids = sorted({str(r.get("product_id") or "") for r in valid})
    prices = await _prices_for(eid, pids)
    today = _today()
    top: float | None = None
    for r in valid:
        cur = pick_effective_price([x for x in prices.get(str(r.get("product_id") or ""), [])
                                    if x.get("effective_to") is None], today)
        if not cur:
            return None
        fac = _f(cur.get("factory_price"))
        seen = False
        for k in ("wholesale", "retail", "vip"):
            v, old = _f(r.get(k)), _f(cur.get(f"{k}_price"))
            if v is None:
                continue
            if fac is not None and v < fac:
                return None
            if old is None or old <= 0:
                return None
            pct = abs(v - old) / old * 100
            top = pct if top is None else max(top, pct)
            seen = True
        if not seen:
            return None
    return None if top is None else {"item": "price_change_pct", "value": round(top, 4)}


async def _quota_on(eid: int | None) -> bool:
    """本企业设过额度没有（总闸关 = 没有）。没有 → 价格页经理那条路与原来一字不差（一句库都不多读）。"""
    try:
        from poc_pharma.shared import quota_policy as qp
        await qp.maybe_refresh()
        return qp.active(eid)
    except Exception:  # noqa: BLE001
        return False


async def _import_quota(eid: int | None, rows: list[dict[str, Any]], user: dict[str, Any]) -> dict[str, Any] | None:
    """经理这批导入在额度里的判定（quota_policy.check·按本人账号与企业）。本企业没设额度 → None（一句库都不多读）。"""
    try:
        from poc_pharma.shared import quota_policy as qp
        if not await _quota_on(eid):
            return None
        m = await _import_measure(eid, rows)
        if m is None or user.get("user_id") is None:
            return None
        return qp.check(m["item"], m["value"], uid=int(user["user_id"]), role=str(user.get("role") or ""), eid=eid)
    except Exception:  # noqa: BLE001 - 判不了 = 照常落审批单（不放松）
        return None


@router.post("/api/dashboard/prices/import/commit")
async def import_commit(body: ImportCommitBody,
                        user: dict[str, Any] = Depends(_price_writer)) -> dict[str, Any]:
    eid = _eid(user)
    token = (body.batch_token or "").strip()
    if ppa.needs_approval(user) and await _quota_on(eid):
        # 组织架构：经理有「改正常价幅度」额度且这批在额度内 → 直办，但仍要再验身——先只看预览判一次，要验身就在取走预览之前 428
        # （验完再点一次，预览还在）
        _pk = await _peek_preview(eid, token)
        _q0 = await _import_quota(eid, list((_pk or {}).get("rows") or []), user) if _pk else None
        if _q0 is not None and _q0.get("status") == "pass":
            await _stepup.require_recent(user)
    data = await _take_preview(eid, token)
    default_from: date | None = None
    if body.effective_from:
        default_from, err = _date(body.effective_from)
        if err:
            raise HTTPException(status_code=400, detail=f"生效日{err}")
    rows: list[dict[str, Any]] = data.get("rows") or []
    filename = str(data.get("filename") or "")
    # 经理在页面导入=落审批单，老板批准后替经办人执行同一段代码。
    if ppa.needs_approval(user):
        _q = await _import_quota(eid, rows, user)
        if _q is not None and _q.get("status") == "pass":
            await _stepup.require_recent(user)    # 额度内直办仍要再验身（上面已在取走预览前问过·这里兜底）
            _log("price_import_quota_direct", by=_who(user), value=_q.get("value"), limit=_q.get("limit"),
                 source=_q.get("source"))
            return await do_import_commit(eid=eid, who=_who(user), rows=rows, filename=filename,
                                          default_from=default_from, token=token)
        if len(rows) > ppa.MAX_IMPORT_ROWS:
            raise HTTPException(status_code=413, detail=f"这批有 {len(rows)} 行，超过经理可提交审批的上限，请让老板直接导入")
        n_price = sum(1 for x in rows if x.get("action") != "error")
        n_new = sum(1 for x in rows if x.get("action") == "new_product")
        # 审计 C/D ：老板别盲批——把「波动超 30%」先写在最前面（受管制行只计数，不出百分比）
        big = [x for x in rows if x.get("action") != "error" and not x.get("sensitive")
               and any("比当前价差" in str(w) for w in (x.get("warnings") or []))]
        n_rx = sum(1 for x in rows if x.get("action") != "error" and x.get("sensitive"))
        head = ""
        if big:
            eg = "、".join(f"{x.get('product_name') or x.get('product_id')}"
                          f"（{next(str(w) for w in x['warnings'] if '比当前价差' in str(w))}）" for x in big[:3])
            head = f"⚠ {len(big)} 行波动超 {_DIFF_WARN_PCT:.0f}%：{eg}{' 等' if len(big) > 3 else ''}；"
        tail = f"；其中受管制品 {n_rx} 行（不显示价格）" if n_rx else ""
        # 本企业设了额度时带上 measure；没设 → 调用与原来一字不差
        _mkw: dict[str, Any] = {"measure": _q["measure"]} if _q is not None else {}
        res = await ppa.submit(user, "import_commit",
                               {"rows": rows, "filename": filename,
                                "effective_from": default_from.isoformat() if default_from else ""},
                               f"价格页·导入「{filename}」{head}{n_price} 条价格、{n_new} 个新产品{tail}", **_mkw)
        try:   # 同一份预览再点提交 → 提示「已提交审批」而不是「预览过期」
            r = await _redis()
            await r.set(_pv_key(eid, token) + ":done", f"审批单 #{res.get('ticket_id')}", ex=_PREVIEW_TTL)
        except Exception:  # noqa: BLE001
            pass
        return await _pending(res, body.ui)
    return await do_import_commit(eid=eid, who=_who(user), rows=rows, filename=filename,
                                  default_from=default_from, token=token)


async def do_import_commit(*, eid: int | None, who: str, rows: list[dict[str, Any]], filename: str,
                           default_from: date | None, token: str = "") -> dict[str, Any]:
    """真正写库（老板直办与审批批准后共用·同一套受管制判定与通知）。"""
    note = f"导入「{filename}」"[:200]
    await pa.ensure_import_schema()
    before = await pa.count_live_prices(eid)
    batch_id = await pa.create_import_batch(filename=filename, rows=len(rows), created_by=who,
                                            prices_before=before, eid=eid)
    inserted_products = inserted_prices = 0
    skipped: list[dict[str, Any]] = []
    for row in rows:
        if row.get("action") == "error":
            skipped.append({"row": row["row"], "reason": row.get("error") or "有错误"})
            continue
        pid = str(row.get("product_id") or "")
        if row.get("action") == "new_product":
            up = await pa.upsert_product(
                pid, str(row.get("product_name") or ""), str(row.get("category") or ""),
                spec=str(row.get("spec") or ""), manufacturer=str(row.get("manufacturer") or ""),
                changed_by=who, eid=eid, import_batch_id=batch_id, only_insert=True)
            if not up.get("ok"):
                skipped.append({"row": row["row"], "reason": up.get("error") or "产品没建起来"})
                continue
            inserted_products += 1
        d_from = date.fromisoformat(row["effective_from"]) if row.get("effective_from") else default_from
        d_to = date.fromisoformat(row["effective_to"]) if row.get("effective_to") else None
        added = await pa.add_price(
            pid, factory=row.get("factory"), wholesale=row.get("wholesale"),
            retail=row.get("retail"), vip=row.get("vip"),
            effective_from=d_from, effective_to=d_to, changed_by=who, note=note, eid=eid,
            import_batch_id=batch_id)
        if not added.get("ok"):
            skipped.append({"row": row["row"], "reason": added.get("error") or "价格没录进去"})
            continue
        inserted_prices += 1
    await pa.finish_import_batch(batch_id, inserted_products=inserted_products,
                                 inserted_prices=inserted_prices, eid=eid)
    try:
        if token:
            r = await _redis()
            await r.set(_pv_key(eid, token) + ":done", str(batch_id), ex=_PREVIEW_TTL)
    except Exception:  # noqa: BLE001 - 幂等标记写不进只影响二次提交的提示文案
        pass
    _log("price_import_commit", batch_id=batch_id, by=who, products=inserted_products,
         prices=inserted_prices, skipped=len(skipped))
    if inserted_prices or inserted_products:   # 面板改价原来不失效语义缓存（最坏 4 小时报旧价）、不通知、不镜像台账
        from poc_pharma.shared import price_events
        await price_events.on_bulk_price_change(f"导入「{filename}」新增 {inserted_prices} 条价格、{inserted_products} 个产品", eid=eid)
    return {"batch_id": batch_id, "inserted_products": inserted_products,
            "inserted_prices": inserted_prices, "skipped": skipped,
            "prices_before": before, "rows": len(rows)}


@router.post("/api/dashboard/prices/import/undo")
async def import_undo(body: ImportUndoBody,
                      user: dict[str, Any] = Depends(_price_writer)) -> dict[str, Any]:
    try:
        bid = int(body.batch_id or 0)
    except (TypeError, ValueError):
        bid = 0
    if bid <= 0:
        raise HTTPException(status_code=400, detail="缺少批次号")
    if ppa.needs_approval(user):
        # 撤销整批价格导入＝删公司数据（永不下放）：带 boss_only，只老板能批（不按上级逐级走、代批人碰不到）
        from poc_pharma.shared.org_policy import BOSS_ONLY_MEASURE
        return await _pending(await ppa.submit(user, "import_undo", {"batch_id": bid}, f"价格页·撤销导入批次 #{bid}",
                                               measure=dict(BOSS_ONLY_MEASURE)), body.ui)
    return await do_import_undo(eid=_eid(user), who=_who(user), bid=bid)


async def do_import_undo(*, eid: int | None, who: str, bid: int) -> dict[str, Any]:
    res = await pa.undo_import_batch(bid, changed_by=who, eid=eid)
    if not res.get("ok"):
        raise HTTPException(status_code=409 if res.get("already") else 404,
                            detail=res.get("error") or "撤销失败")
    _log("price_import_undo", batch_id=bid, by=who,
         voided=res["voided_prices"], retired=res["retired_products"])
    from poc_pharma.shared import price_events
    await price_events.on_bulk_price_change(f"撤销了导入批次 #{bid}（作废 {res['voided_prices']} 条价格）", eid=eid)
    return {"batch_id": bid, "voided_prices": res["voided_prices"],
            "retired_products": res["retired_products"]}


@router.get("/api/dashboard/prices/import/batches")
async def import_batches(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    items = await pa.list_import_batches(50, eid=_eid(user))
    return {"items": [{
        "batch_id": int(b["batch_id"]), "filename": b.get("filename") or "",
        "rows": int(b.get("rows") or 0),
        "inserted_products": int(b.get("inserted_products") or 0),
        "inserted_prices": int(b.get("inserted_prices") or 0),
        "prices_before": int(b.get("prices_before") or 0),
        "created_by": b.get("created_by") or "", "created_at": _ts(b.get("created_at")),
        "undone_at": _ts(b.get("undone_at")),
    } for b in items]}


# ── A2 价格管理读端点 ───────────────────────────────────────────────────
def _current_view(cur: dict[str, Any] | None, boss: bool) -> dict[str, Any] | None:
    if cur is None:
        return None
    return {
        "factory": _f(cur.get("factory_price")) if boss else None,
        "wholesale": _f(cur.get("wholesale_price")),
        "retail": _f(cur.get("retail_price")),
        "vip": _f(cur.get("vip_price")),
        "source": cur.get("price_source") or "normal",
        "promo_until": _d(cur.get("promo_until")),
        "effective_from": _d(cur.get("effective_from")),
    }


@router.get("/api/dashboard/prices")
async def list_prices(q: str = Query(default=""), status: str = Query(default=""),
                      page: int = Query(default=1, ge=1), limit: int = Query(default=20, ge=1, le=200),
                      user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    eid = _eid(user)
    params: list[Any] = []
    where = "TRUE" + tenant_and(eid, params)
    q = (q or "").strip()[:100]
    if q:
        params.append(f"%{q}%")
        where += f" AND (product_name ILIKE ${len(params)} OR product_id ILIKE ${len(params)})"
    status = (status or "").strip()
    if status in pa.PRODUCT_STATUSES:
        params.append(status)
        where += f" AND COALESCE(status, 'on_sale') = ${len(params)}"
    async with db_client.get_connection() as conn:
        total = int(await conn.fetchval(f"SELECT COUNT(*) FROM products WHERE {where}", *params) or 0)
        page_params = [*params, limit, (page - 1) * limit]
        rows = [dict(r) for r in await conn.fetch(
            "SELECT product_id, product_name, category, spec, status, off_shelf_until "
            f"FROM products WHERE {where} ORDER BY product_id "
            f"LIMIT ${len(page_params) - 1} OFFSET ${len(page_params)}", *page_params)]
    pids = [str(r["product_id"]) for r in rows]
    prices = await _prices_for(eid, pids)
    sens = await _sensitive()
    today = _today()
    boss = _is_boss(user)
    items: list[dict[str, Any]] = []
    for p in rows:
        pid = str(p["product_id"])
        rx = str(p.get("category") or "") in sens
        cur = None if rx else pick_effective_price(prices.get(pid, []), today)
        items.append({
            "product_id": pid, "product_name": p.get("product_name") or "",
            "category": p.get("category") or "", "spec": p.get("spec") or "",
            "status": p.get("status") or "on_sale", "off_shelf_until": _d(p.get("off_shelf_until")),
            "on_sale": not is_off_shelf(p, today),
            "rx": rx, "current": _current_view(cur, boss),
            "price_rows": len(prices.get(pid, [])),
        })
    return {"items": items, "total": total, "page": page, "limit": limit}


@router.get("/api/dashboard/prices/{product_id}/history")
async def price_history(product_id: str, limit: int = Query(default=30, ge=1, le=200),
                        user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    eid = _eid(user)
    params: list[Any] = [product_id]
    t = tenant_and(eid, params)
    async with db_client.get_connection() as conn:
        prod = await conn.fetchrow(
            "SELECT product_id, product_name, category, status, off_shelf_until "
            f"FROM products WHERE product_id = $1{t}", *params)
        if prod is None:
            raise HTTPException(status_code=404, detail="没找到这个产品")
        count = int(await conn.fetchval(
            f"SELECT COUNT(*) FROM prices WHERE product_id = $1{t}", *params) or 0)
        hp = [*params, limit]
        rows = [dict(r) for r in await conn.fetch(
            f"SELECT * FROM prices WHERE product_id = $1{t} "
            f"ORDER BY effective_from DESC, price_id DESC LIMIT ${len(hp)}", *hp)]
        ap: list[Any] = [product_id]
        ta = tenant_and(eid, ap, "a.")
        ags = [dict(r) for r in await conn.fetch(
            "SELECT a.customer_id, c.customer_name, a.agreed_price, a.valid_from, a.valid_until, "
            "a.voided_at, a.changed_by FROM customer_agreements a "
            "LEFT JOIN customers c ON c.customer_id = a.customer_id "
            f"WHERE a.product_id = $1{ta} ORDER BY a.valid_from DESC, a.agreement_id DESC LIMIT 50",
            *ap)]
    product = {"product_id": str(prod["product_id"]), "product_name": prod["product_name"] or "",
               "category": prod["category"] or "", "status": prod["status"] or "on_sale"}
    sens = await _sensitive()
    if product["category"] in sens:
        return {"rx": True, "count": count, "items": [], "agreements": [], "product": product}
    today = _today()
    boss = _is_boss(user)
    items = []
    for r in rows:
        live = (r.get("voided_at") is None and r.get("effective_from") is not None
                and r["effective_from"] <= today
                and (r.get("effective_to") is None or r["effective_to"] >= today))
        items.append({
            "price_id": int(r["price_id"]), "effective_from": _d(r.get("effective_from")),
            "effective_to": _d(r.get("effective_to")),
            "factory": _f(r.get("factory_price")) if boss else None,
            "wholesale": _f(r.get("wholesale_price")), "retail": _f(r.get("retail_price")),
            "vip": _f(r.get("vip_price")), "voided_at": _ts(r.get("voided_at")),
            "changed_by": r.get("changed_by") or "", "note": r.get("note") or "",
            "created_at": _ts(r.get("created_at")),
            "import_batch_id": int(r["import_batch_id"]) if r.get("import_batch_id") else None,
            "live": bool(live),
        })
    agreements = [{
        "customer_id": a.get("customer_id") or "", "customer_name": a.get("customer_name") or "",
        "agreed_price": _f(a.get("agreed_price")), "valid_from": _d(a.get("valid_from")),
        "valid_until": _d(a.get("valid_until")), "voided_at": _ts(a.get("voided_at")),
        "changed_by": a.get("changed_by") or "",
    } for a in ags]
    return {"rx": False, "count": count, "items": items, "agreements": agreements,
            "product": product}


async def _pending(res: dict[str, Any], ui: int) -> dict[str, Any]:
    """经理落单后的回复：新前端=200+pending_approval；老桌面端（前端不认 pending_approval，会弹假的「已生效/已导入 0 条」→ 经
    理重复提交）=409，它的报错提示会把这句说明原样显示。单子照样已建。"""
    if ui >= 2:
        return res
    raise HTTPException(status_code=409, detail=f"{res.get('message', '已提交审批')}（审批结果在通知中心查看；请把桌面端更新到最新版）")


async def _product_label(pid: str, eid: int | None) -> str:
    """审批单摘要用：品名（查不到回产品 ID）。只出名字不出价。"""
    try:
        row = await db_client.fetch_product_by_id(pid, eid=eid)
        name = str((row or {}).get("product_name") or "").strip()
        return f"{name}（{pid}）" if name else pid
    except Exception:  # noqa: BLE001
        return pid


@router.post("/api/dashboard/prices/status")
async def set_status(body: StatusBody, user: dict[str, Any] = Depends(_price_writer)) -> dict[str, Any]:
    pid = (body.product_id or "").strip()
    if not pid:
        raise HTTPException(status_code=400, detail="缺少产品ID")
    until: date | None = None
    if body.until:
        until, err = _date(body.until)
        if err:
            raise HTTPException(status_code=400, detail=f"恢复日{err}")
    status = (body.status or "").strip()
    if ppa.needs_approval(user):
        if status not in pa.PRODUCT_STATUSES:   # 落单前先校验，别让老板批一张注定执行失败的单
            raise HTTPException(status_code=400, detail="改不了状态")
        _lab = {"on_sale": "恢复在售", "off_shelf": "临时下架", "discontinued": "停售"}.get(status, status)
        if not await db_client.fetch_product_by_id(pid, eid=_eid(user)):   # 注定失败的单不落给老板
            raise HTTPException(status_code=404, detail="没有这个产品")
        _nm = await _product_label(pid, _eid(user))
        return await _pending(await ppa.submit(user, "status",
                                {"product_id": pid, "status": status, "until": until.isoformat() if until else ""},
                                f"价格页·「{_nm}」{_lab}" + (f"（至 {until.isoformat()}）" if until else "")), body.ui)
    return await do_set_status(eid=_eid(user), who=_who(user), pid=pid, status=status, until=until)


async def do_set_status(*, eid: int | None, who: str, pid: str, status: str,
                        until: date | None) -> dict[str, Any]:
    res = await pa.set_product_status(pid, status, until=until, changed_by=who, eid=eid)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "改不了状态")
    row = res["row"]
    _log("product_status_set", product_id=pid, status=row.get("status"), by=who)
    from poc_pharma.shared import price_events
    _st = {"on_sale": "恢复在售", "off_shelf": "临时下架", "discontinued": "停售"}.get(str(row.get("status") or ""), str(row.get("status") or ""))
    await price_events.on_price_changed("status", pid, str(row.get("product_name") or pid), _st,
                                        rx=str(row.get("category") or "") in await _sensitive(), eid=eid)
    return {"ok": True, "row": {"product_id": row.get("product_id"),
                                "product_name": row.get("product_name"),
                                "status": row.get("status"),
                                "off_shelf_until": _d(row.get("off_shelf_until"))}}


@router.post("/api/dashboard/prices/cancel-promo")
async def cancel_promo(body: CancelPromoBody,
                       user: dict[str, Any] = Depends(_price_writer)) -> dict[str, Any]:
    pid = (body.product_id or "").strip()
    if not pid:
        raise HTTPException(status_code=400, detail="缺少产品ID")
    if ppa.needs_approval(user):
        if not await db_client.fetch_product_by_id(pid, eid=_eid(user)):
            raise HTTPException(status_code=404, detail="没有这个产品")
        _nm = await _product_label(pid, _eid(user))
        return await _pending(await ppa.submit(user, "cancel_promo", {"product_id": pid},
                                               f"价格页·结束「{_nm}」的活动价"), body.ui)
    return await do_cancel_promo(eid=_eid(user), who=_who(user), pid=pid)


async def do_cancel_promo(*, eid: int | None, who: str, pid: str) -> dict[str, Any]:
    n = await pa.end_promos(pid, changed_by=who, eid=eid)
    _log("promo_cancelled", product_id=pid, ended=n, by=who)
    if n:
        from poc_pharma.shared import price_events
        await price_events.on_price_changed("cancel", pid, pid, f"活动价提前结束（{n} 条），即刻起按正常价", rx=False, eid=eid)
    return {"ok": True, "ended": int(n),
            "message": f"已结束 {n} 条活动价，今天起回到正常价" if n else "这个产品没有进行中或未开始的活动价"}


# ── A3 变更记录导出 CSV ─────────────────────────────────────────────────
def _csv_price(v: Any) -> str:
    f = _f(v)
    return "" if f is None else f"{f:.2f}"


@router.get("/api/dashboard/prices/changes.csv")
async def changes_csv(from_: str | None = Query(default=None, alias="from"),
                      to: str | None = Query(default=None),
                      user: dict[str, Any] = Depends(_biz_viewer)) -> Response:
    from poc_pharma.shared import lockdown
    if await lockdown.is_locked(user.get("enterprise_id")):   # Argus 紧急锁定：导出暂停
        raise HTTPException(status_code=423, detail=lockdown.EXPORT_PAUSED)
    today = _today()
    d_from, err = _date(from_) if from_ else (today - timedelta(days=30), None)
    if err:
        raise HTTPException(status_code=400, detail=f"开始日{err}")
    d_to, err = _date(to) if to else (today, None)
    if err:
        raise HTTPException(status_code=400, detail=f"结束日{err}")
    assert d_from is not None and d_to is not None
    if d_to < d_from:
        raise HTTPException(status_code=400, detail="结束日不能早于开始日")
    eid = _eid(user)
    lo, hi = datetime.combine(d_from, datetime.min.time()), datetime.combine(d_to + timedelta(days=1),
                                                                             datetime.min.time())
    params: list[Any] = [lo, hi]
    t = tenant_and(eid, params, "p.")
    ap: list[Any] = [lo, hi]
    ta = tenant_and(eid, ap, "a.")
    async with db_client.get_connection() as conn:
        prows = [dict(r) for r in await conn.fetch(
            "SELECT p.*, pr.product_name, pr.category FROM prices p "
            "JOIN products pr ON pr.product_id = p.product_id "
            "WHERE ((p.created_at >= $1 AND p.created_at < $2) "
            f"OR (p.voided_at >= $1 AND p.voided_at < $2)){t} ORDER BY p.created_at", *params)]
        arows = [dict(r) for r in await conn.fetch(
            "SELECT a.*, pr.product_name, pr.category, c.customer_name FROM customer_agreements a "
            "JOIN products pr ON pr.product_id = a.product_id "
            "LEFT JOIN customers c ON c.customer_id = a.customer_id "
            f"WHERE a.created_at >= $1 AND a.created_at < $2{ta} ORDER BY a.created_at", *ap)]
    sens = await _sensitive()
    boss = _is_boss(user)
    lines: list[tuple[Any, list[str]]] = []

    def _in(ts: Any) -> bool:
        if ts is None:
            return False
        t0 = ts.replace(tzinfo=None) if isinstance(ts, datetime) and ts.tzinfo else ts
        return lo <= t0 < hi

    def _price_cols(r: dict[str, Any], rx: bool) -> list[str]:
        """四个价格列（manager 没有出厂列=三个）；受管制行四格全空、备注写「受管制·不显示」。"""
        if rx:
            return ["", "", "", ""] if boss else ["", "", ""]
        cols = [_csv_price(r.get("factory_price")), _csv_price(r.get("wholesale_price")),
                _csv_price(r.get("retail_price")), _csv_price(r.get("vip_price"))]
        return cols if boss else cols[1:]

    for r in prows:
        rx = str(r.get("category") or "") in sens
        kind = "活动价" if r.get("effective_to") is not None else "正常价"
        base = [str(r.get("product_id") or ""), str(r.get("product_name") or "")]
        note = "受管制·不显示" if rx else str(r.get("note") or "")
        tail = [_d(r.get("effective_from")) or "", _d(r.get("effective_to")) or "",
                str(r.get("changed_by") or ""), note]
        cols = _price_cols(r, rx)
        if _in(r.get("created_at")):
            lines.append((r.get("created_at"), [_d(r.get("created_at")) or "", *base, kind,
                                                *cols, *tail]))
        if _in(r.get("voided_at")):
            lines.append((r.get("voided_at"), [_d(r.get("voided_at")) or "", *base, "作废",
                                               *cols, *tail]))
    for a in arows:
        rx = str(a.get("category") or "") in sens
        who_c = f"客户 {a.get('customer_id') or ''} {a.get('customer_name') or ''}".strip()
        note = ("受管制·不显示" if rx else
                f"{who_c} 协议价 {money.fmt(a.get('agreed_price'))}"
                + (f"｜{a.get('note')}" if a.get("note") else ""))
        lines.append((a.get("created_at"), [
            _d(a.get("created_at")) or "", str(a.get("product_id") or ""),
            str(a.get("product_name") or ""), "协议价", *_price_cols({}, True),
            _d(a.get("valid_from")) or "", _d(a.get("valid_until")) or "",
            str(a.get("changed_by") or ""), note]))
    lines.sort(key=lambda x: str(x[0] or ""))
    header = ["日期", "产品ID", "品名", "类型", *(["出厂"] if boss else []), "批发", "零售", "会员",
              "生效", "结束", "操作人", "备注"]
    buf = io.StringIO()
    def _cell(v: Any) -> Any:   # Excel 把 = + - @ 开头的格当公式——文本格前置单引号（orders/recent 同口径）
        s0 = str(v) if v is not None else ""
        return ("'" + s0) if s0[:1] in ("=", "+", "-", "@", "\t", "\r") else v
    w = csv.writer(buf)
    w.writerow(header)
    for _, line in lines:
        w.writerow([_cell(x) for x in line])
    fname = f"价格变更_{d_from.strftime('%Y%m%d')}-{d_to.strftime('%Y%m%d')}.csv"
    return Response(
        content=("﻿" + buf.getvalue()).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 f"attachment; filename=\"price_changes.csv\"; filename*=UTF-8''{quote(fname)}"},
    )


# ── A4 价目表 PDF ───────────────────────────────────────────────────────
@router.post("/api/dashboard/prices/pricelist")
async def pricelist(body: PricelistBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import lockdown
    if await lockdown.is_locked(user.get("enterprise_id")):   # Argus 紧急锁定：价目表导出暂停
        raise HTTPException(status_code=423, detail=lockdown.EXPORT_PAUSED)
    from poc_pharma.agents.sales.capabilities.price_list_gen import generate_price_list
    res = await generate_price_list((body.tier or "wholesale").strip().lower(),
                                    (body.customer_id or "").strip() or None, eid=_eid(user))
    if res.get("error"):
        raise HTTPException(status_code=400, detail=str(res["error"]))
    out: dict[str, Any] = {"pdf_path": res["pdf_path"], "items_count": res["items_count"],
                           "excluded_rx": res["excluded_rx"],
                           "off_shelf_excluded": res.get("off_shelf_excluded", 0),
                           "tier_label": res.get("tier_label", ""),
                           "customer_name": res.get("customer_name", "")}
    try:                                           # 面板直接下载用（与对话产出物 base64 同款）
        with open(res["pdf_path"], "rb") as fh:
            blob = fh.read(8 * 1024 * 1024 + 1)
        if len(blob) <= 8 * 1024 * 1024:
            out["pdf_b64"] = base64.b64encode(blob).decode("ascii")
            out["pdf_name"] = res["pdf_path"].rsplit("/", 1)[-1]
    except OSError:
        pass
    _log("price_list_generated", tier=body.tier, by=_who(user), items=res["items_count"])
    return out
