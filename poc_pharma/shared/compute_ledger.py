"""计算结果写回飞书台账——先弹确认卡，人点「确认」才写。

流程：程序里 lucia.save_table(表, 名字, ledger="台账名") → main 照常逐格检查出 xlsx / csv 附件 → 另外把**检查过的那份**
存一个快照（缓存库·10 分钟·与确认卡同寿）→ 对话里弹确认卡（复用对话控制系统的确认卡：只认发起人·只执行一次·
10 分钟过期·按钮不经 AI）→ 点「确认」时 sys_actions_api 调 write() 真写。
- 只写本企业的业务台账 base（`FEISHU_LEDGER_APP_TOKEN`·中央多租户下托管企业一律不写·与 ledger_tables.write_allowed 同口径）；
- 写进一张单独的表「计算结果·<名字>」（没有就按列推断类型新建；有就追加，表里没有的列不写并说明）——不碰报价 / 合同等业务台账；
- **受管制品类的价格不写**：快照本来就是置空后的；真写之前再按此刻的受管制名单重扫一遍（名单读不到 → 不写）；
- **出厂价 / 底价 / 成本 / 毛利这类内部价格列整列不写**（弹卡时去掉并在卡上写明·真写前再去一遍）；
- 只有老板与经理能确认（写全公司都看得到的台账）；**输入用到了系统价格数据（live:prices / 价格快照）只许老板本人确认**
（xa）；每次最多 2000 行 × 50 列，分批写（每批 500 行）。开关 FF_COMPUTE_LEDGER（企业级·出厂开）。
"""
from __future__ import annotations

import json
import os
import re
import secrets
from typing import Any

FLAG = "FF_COMPUTE_LEDGER"
ACTION = "compute_ledger_write"
SNAP_TTL = 600
MAX_ROWS = 2000
MAX_COLS = 50
BATCH = 500
PREFIX = "计算结果·"
_NAME = re.compile(r"^[A-Za-z0-9_\-一-鿿]{1,60}$")
# 出厂价 / 底价 / 进价 / 成本 / 毛利 / 利润 / 返点这类**内部价格**列整列不写——台账全公司都看得到，出厂价可见性只到老板
# 与经理（经理的 live:prices 带 factory_price）；毛利 / 利润能和售价一起倒推出成本。确认卡里写明去掉了哪几列。（xa）：
# 放宽——原来漏「出厂单价 / 出厂含税价 / 出廠價 / 工厂价 / 厂价 / ex-works / 供货价 / 结算价 / 拿货价」与繁体写法。「出
# 厂 … 价」要在 6 个字以内见到「价」才算（「出厂日期 / 出厂编号」这类不是价格的列照写）；「进货量」这类不是价格的列照写。
_GAP = r"[^，,;；|/]{0,6}?"
INTERNAL_COL = re.compile(
    r"出[厂廠]" + _GAP + r"[价價]|[厂廠][价價]|底[价價]|[进進][货貨]?[价價]|[采採][购購]" + _GAP + r"[价價]|"
    r"供[货貨]" + _GAP + r"[价價]|[结結]算" + _GAP + r"[价價]|拿[货貨]" + _GAP + r"[价價]|成本|毛利|利[润潤]|返[点點]|"
    r"ex[-_ ]?works|(?<![a-z])exw(?![a-z])|factory|floor[ _]?price|cost|cogs|margin|profit|"
    r"rebate|(?<![a-z])kos(?![a-z])|untung|harga\s*kilang", re.I)
# 输入用到这些系统价格数据（live:prices / 价格快照）时，写回全公司都看得到的台账只许老板本人确认（xa·两样都做）
PRICE_DATASET_TOOL = "dataset:prices"


def drop_internal(cols: list[Any], rows: list[list[Any]]) -> tuple[list[Any], list[list[Any]], list[str]]:
    """去掉内部价格列 → (列, 行, 去掉的列名)。没有这类列 → 原样返回（逐字节不变）。"""
    keep = [i for i, c in enumerate(cols) if not INTERNAL_COL.search(str(c))]
    if len(keep) == len(cols):
        return cols, rows, []
    dropped = [str(cols[i]) for i in range(len(cols)) if i not in keep]
    return [cols[i] for i in keep], [[r[i] if i < len(r) else None for i in keep] for r in rows], dropped


def on(eid: int) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(int(eid), FLAG)
    except Exception:  # noqa: BLE001
        return False


def table_name(name: str) -> str:
    return PREFIX + name


def ledger_request(raw: bytes) -> str | None:
    """表格中间格式里带的 ledger 名（只认合规名字）。"""
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    led = d.get("ledger") if isinstance(d, dict) else None
    name = led.get("name") if isinstance(led, dict) else None
    return name if isinstance(name, str) and _NAME.match(name) else None


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


def uses_price_data(datas: list[dict[str, Any]]) -> bool:
    """这次计算的输入里有没有系统价格数据（live:prices / snapshot:…:prices·compute_api.resolve_datasets 的 tool 字段）。"""
    return any(str((d or {}).get("tool") or "") == PRICE_DATASET_TOOL for d in datas or [])


MSG_PRICE_BOSS = ("「{name}」是用系统价格数据（价格表 / 价格快照）算出来的，写回全公司都看得到的台账要老板本人在对话里确认；"
                  "这次只作为附件给了用户，回复里不要说已写入台账。")


async def propose(user: dict[str, Any], chat_id: str, name: str, table: dict[str, Any], cells_hidden: int, *,
                  price_inputs: bool = False) -> str:
    """存快照 + 弹确认卡 → 给同事的一句说明（成功 / 为什么没弹）。永不抛。
    price_inputs：输入用到了系统价格数据 → 只有老板能确认写回（经理不弹卡、如实说）。"""
    eid = int(user["enterprise_id"])
    try:
        from poc_pharma.feishu import ledger_tables
        from poc_pharma.feishu import workspace as ws
        if not on(eid):
            return f"老板关了「计算结果写回飞书台账」，「{name}」只作为附件给了用户。"
        if str(user.get("role") or "") not in ("boss", "manager"):
            return f"写回飞书台账要老板或经理在对话里确认；「{name}」已作为附件给了用户。"
        if price_inputs and str(user.get("role") or "") != "boss":
            return MSG_PRICE_BOSS.format(name=name)
        if not ledger_tables.write_allowed(eid) or not ws.ledger_app_token():
            return f"本企业还没接入飞书台账，「{name}」没法写回，只作为附件给了用户；回复里不要说已写入台账。"
        cols, rows, internal = drop_internal(list(table.get("columns") or []), list(table.get("rows") or []))
        if internal and not cols:
            return (f"「{name}」只有出厂价 / 底价 / 成本这类内部价格列，按规定不写进全公司都看得到的台账；"
                    "只作为附件给了用户，回复里不要说已写入台账。")
        if not cols or not rows:
            return f"「{name}」没有表头或没有数据，没法写回台账。"
        if len(rows) > MAX_ROWS or len(cols) > MAX_COLS:
            return f"「{name}」有 {len(rows)} 行 × {len(cols)} 列，超过写回台账的上限（{MAX_ROWS} 行 × {MAX_COLS} 列），请先汇总再写。"
        sid = secrets.token_urlsafe(12)
        snap = {"eid": eid, "uid": int(user["user_id"]), "name": name, "columns": cols, "rows": rows,
                **({"price_inputs": True} if price_inputs else {})}
        await (await _redis()).set(f"compute:ledger:{sid}", json.dumps(snap, ensure_ascii=False, default=str), ex=SNAP_TTL)
        lines = [f"写进：飞书业务台账里的「{table_name(name)}」（没有就新建一张；有就接着往下追加）",
                 f"共 {len(rows)} 行 × {len(cols)} 列：" + "、".join(str(c) for c in cols[:8]) + ("…" if len(cols) > 8 else ""),
                 "受管制 / 敏感品类的价格与金额不写" + (f"（已置空 {cells_hidden} 处）" if cells_hidden else ""),
                 *(["这几列是出厂价 / 底价 / 成本等内部价格，整列不写（台账全公司都看得到）：" + "、".join(internal[:8])
                    + ("…" if len(internal) > 8 else "")] if internal else []),
                 "只写本企业的台账；点「确认」才写，10 分钟内有效"]
        from poc_pharma import sys_actions_api as sa
        res = await sa.propose_in_turn(user, ACTION, {"snap": sid, "name": name}, f"把「{name}」写回飞书台账", lines,
                                       chat_id)
        if res.get("error"):
            return str(res["error"])
        return (f"已在对话里弹出确认卡「把「{name}」写回飞书台账」，用户点「确认」才会写；请告诉用户去点确认，别说已经写好。"
                + (f"出厂价 / 底价 / 成本等内部价格列（{'、'.join(internal[:8])}）不会写进台账，卡片上已写明。" if internal else ""))
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_ledger] 弹确认卡失败: {type(exc).__name__}")
        return f"这次没能弹出写回台账的确认卡，「{name}」只作为附件给了用户。"


def _field_type(values: list[Any]) -> int:
    first = next((v for v in values if v is not None and v != ""), None)
    if isinstance(first, bool) or first is None:
        return 1
    if isinstance(first, (int, float)) and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                                               for v in values if v is not None):
        return 2
    return 1


def records_of(cols: list[str], rows: list[list[Any]], types: dict[str, int]) -> list[dict[str, Any]]:
    """行 → 飞书记录：空格子不写；数字列写数字，其它一律写文字（含 bool → 是 / 否）。"""
    out = []
    for r in rows:
        rec: dict[str, Any] = {}
        for c, v in zip(cols, r, strict=False):
            if v is None or v == "" or c not in types:
                continue
            if types[c] == 2:
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    rec[c] = v                       # 数字列只写数字（文字写进数字列飞书会整批拒）
            else:
                rec[c] = ("是" if v else "否") if isinstance(v, bool) else str(v)[:5000]
        if rec:
            out.append(rec)
    return out


async def write(user: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """确认卡点「确认」后由 sys_actions_api._execute 调（发起人 / 角色已核过）。业务拒绝 → {"ok": False, "error"}。"""
    from poc_pharma.feishu import ledger_tables
    from poc_pharma.feishu import workspace as ws
    from poc_pharma.shared import compute_guard as g
    sid = str(params.get("snap") or "")
    r = await _redis()
    raw = await r.get(f"compute:ledger:{sid}") if re.fullmatch(r"[A-Za-z0-9_\-]{8,40}", sid) else None
    if not raw:
        return {"ok": False, "error": "这张表的内容已过期（10 分钟），请在对话里重新算一次再写。"}
    snap = json.loads(raw)
    eid = int(user["enterprise_id"])
    if int(snap.get("eid") or -1) != eid or int(snap.get("uid") or -1) != int(user["user_id"]):
        return {"ok": False, "error": "只有发起计算的人能把这张表写回台账。"}
    if not on(eid):
        return {"ok": False, "error": "老板关了「计算结果写回飞书台账」。"}
    if snap.get("price_inputs") and str(user.get("role") or "") != "boss":
        return {"ok": False, "error": "这张表是用系统价格数据算出来的，写回台账要老板本人确认。"}
    if not ledger_tables.write_allowed(eid):
        return {"ok": False, "error": "本企业没有接入飞书台账，没法写回。"}
    app_token = ws.ledger_app_token()
    if not app_token:
        return {"ok": False, "error": "还没配置飞书业务台账，没法写回。"}
    names = await g.restricted_names()
    if names is None:
        return {"ok": False, "error": "这会儿读不到受管制品名单，按规定先不写台账（请稍后再点确认或重新算）。"}
    gt, _info = g.guard_table({"columns": snap["columns"], "rows": snap["rows"], "fmt": "xlsx"}, names)   # 写之前按此刻名单再扫一遍
    if gt is None:
        return {"ok": False, "error": "按此刻的受管制品名单检查没通过，没有写。"}
    # 内部价格列再去一遍（快照在弹卡时已经去过；这里兜修复前弹出、还没过期的旧快照）
    gcols, rows, internal = drop_internal(list(gt["columns"]), list(gt["rows"]))
    if not gcols:
        return {"ok": False, "error": "这张表只有出厂价 / 底价 / 成本这类内部价格列，按规定不写台账。"}
    cols = [str(c)[:100] or f"列{i + 1}" for i, c in enumerate(gcols)]
    tname = table_name(str(snap.get("name") or "结果"))
    from poc_pharma.feishu.client import FeishuClient
    fc = FeishuClient(app_id=os.getenv("FEISHU_APP_ID"), app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)
    existing = {t.get("name"): t.get("table_id") for t in await ledger_tables._list_tables(fc, app_token)}
    dropped: list[str] = []
    if tname in existing:
        tid = str(existing[tname])
        fields = await ledger_tables._list_fields(fc, app_token, tid)
        # 已有的表：只往文字列 / 数字列里写（日期、人员、附件等列类型对不上就不写这一栏）
        types = {c: int((fields.get(c) or {}).get("type") or 1) for c in cols
                 if c in fields and int((fields.get(c) or {}).get("type") or 1) in (1, 2)}
        dropped = [c for c in cols if c not in types]
    else:
        types = {c: _field_type([row[i] if i < len(row) else None for row in rows]) for i, c in enumerate(cols)}
        tid = await ledger_tables._create_table(fc, app_token, tname,
                                                [{"field_name": c, "type": types[c]} for c in cols])
    recs = records_of(cols, rows, types)
    written = 0
    for i in range(0, len(recs), BATCH):
        await fc.write_bitable_records(app_token, tid, recs[i:i + BATCH])
        written += len(recs[i:i + BATCH])
    await r.delete(f"compute:ledger:{sid}")
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("compute_ledger_write", uid=user.get("user_id"), eid=eid, rows=written, cols=len(cols),
                     created=tname not in existing)
    except Exception:  # noqa: BLE001
        pass
    out: dict[str, Any] = {"ok": True, "table": tname, "rows": written, "created": tname not in existing}
    if dropped:
        out["note"] = "台账里原来没有这些列，这次没写：" + "、".join(dropped[:10])
    if internal:
        out["note"] = ((out.get("note") or "") + ("；" if out.get("note") else "")
                       + "出厂价 / 底价 / 成本等内部价格列整列没写：" + "、".join(internal[:10]))
    return out
