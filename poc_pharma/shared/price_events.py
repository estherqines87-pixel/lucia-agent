"""改价事件钩子（价格补充/B7/B8）——写入口改完价后「顺手该做的三件事」只有一个出处。

主线（db/price_admin + agents/client/capabilities/price_admin）改完价调 `on_price_changed`，本模块做：
① 通知中心推一条（以 Iris 身份·按企业分桶）；② 语义缓存整体失效（旧回复里的旧价永不再命中）；
③ 飞书「价格台账」镜像该产品一行（fire-and-forget·不拖主路径）。
三件事各自 try/except，整体再兜一层——**改价主路径永远不因这里失败受影响**。

价格红线：受管制/敏感品类（rx=True）的通知只写「受管制品类·价格不显示」，summary（含数字）整段不进；
台账镜像在 price_ledger 里再按品类判一次（整行不进）。本模块不出任何出厂价。

B8 `true_original_price`：促销「原价」的真实基准=促销开始前 7 天内该产品最低的正常价批发价
（《规范促销行为暂行规定》折价基准=前 7 日最低价）。纯函数，主线在报价说明里调。
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

_KIND_LABEL = {
    "normal": "正常价更新",
    "promo": "活动价更新",
    "agreement": "协议价更新",
    "cancel": "价格取消/撤回",
    "status": "上下架变更",
}
_RX_NOTE = "受管制品类·价格不显示"
_BG: set[Any] = set()   # fire-and-forget 任务引用（防 GC）


async def _notify(kind: str, product_id: str, product_name: str, summary: str,
                  *, rx: bool, eid: int | None) -> bool:
    from poc_pharma.shared.secretary_outbox import notify_secretary
    label = _KIND_LABEL.get(kind, "价格变更")
    name = (product_name or product_id or "").strip()
    if rx:
        text = f"💱 {label}：{name}（{_RX_NOTE}）已变更，详情请到后台价格页核对。"
    else:
        body = (summary or "").replace("\n", " ").strip()
        text = f"💱 {label}：{name}（{product_id}）——{body}" if body else f"💱 {label}：{name}（{product_id}）"
    return bool(await notify_secretary(text[:1500], from_agent="Iris", eid=eid))


async def _bump_cache() -> bool:
    from poc_pharma.shared import semantic_cache
    await semantic_cache.bump_version()
    return True


def _mirror_background(product_id: str, eid: int | None) -> None:
    """台账镜像丢后台：飞书慢/没接飞书都不拖改价回执。"""
    from poc_pharma.feishu.price_ledger import mirror_product
    t = asyncio.get_running_loop().create_task(mirror_product(product_id, eid))
    _BG.add(t)
    t.add_done_callback(_BG.discard)


async def on_price_changed(kind: str, product_id: str, product_name: str, summary: str,
                           *, rx: bool, eid: int | None) -> None:
    """改价后钩子：通知中心 + 语义缓存失效 + 台账镜像。全程不抛。

    kind ∈ normal / promo / agreement / cancel / status。rx=True 时 summary 不进任何文案。
    """
    try:
        try:
            await _notify(kind, product_id, product_name, summary, rx=rx, eid=eid)
        except Exception as exc:  # noqa: BLE001
            print(f"[price_events] 通知失败(忽略): {type(exc).__name__}")
        try:
            await _bump_cache()
        except Exception as exc:  # noqa: BLE001
            print(f"[price_events] 语义缓存失效失败(忽略): {type(exc).__name__}")
        try:
            _mirror_background(product_id, eid)
        except Exception as exc:  # noqa: BLE001
            print(f"[price_events] 台账镜像未排队(忽略): {type(exc).__name__}")
        try:   # C11-4：业务视图记一笔「哪个产品·哪类价·何时」（不带任何价格数字·丢后台）
            from poc_pharma.shared import omni_events
            omni_events.price_change_nowait(eid, kind=kind, product_id=product_id, product_name=product_name, rx=rx)
        except Exception as exc:  # noqa: BLE001
            print(f"[price_events] 业务视图未记(忽略): {type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001 - 最外层兜底：钩子绝不反噬改价主路径
        print(f"[price_events] 钩子异常(忽略): {type(exc).__name__}")


async def on_bulk_price_change(summary: str, *, eid: int | None) -> None:
    """面板批量改价（导入/撤销）后钩子：语义缓存失效 + 一条汇总通知 + 后台全量镜像台账。全程不抛。"""
    try:
        try:
            await _bump_cache()
        except Exception as exc:  # noqa: BLE001
            print(f"[price_events] 语义缓存失效失败(忽略): {type(exc).__name__}")
        try:
            from poc_pharma.shared.secretary_outbox import notify_secretary
            await notify_secretary(f"💰 价格更新：{summary}", from_agent="client", eid=eid)
        except Exception as exc:  # noqa: BLE001
            print(f"[price_events] 通知失败(忽略): {type(exc).__name__}")
        try:
            import asyncio as _aio

            from poc_pharma.feishu import price_ledger
            _t = _aio.create_task(price_ledger.sync_all(eid))
            _BG.add(_t)
            _t.add_done_callback(_BG.discard)
        except Exception as exc:  # noqa: BLE001
            print(f"[price_events] 台账镜像未排队(忽略): {type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001
        print(f"[price_events] 批量钩子异常(忽略): {type(exc).__name__}")


_BG: set = set()


# ── B8 「原价」真实基准（纯函数）────────────────────────────────────────────

def _normal_on(rows: list[dict[str, Any]], day: date) -> dict[str, Any] | None:
    """某天生效的正常价行（没结束日·没作废·起始日 ≤ 当天）：起始日最晚→后录的赢。"""
    live = [r for r in rows
            if r.get("voided_at") is None and r.get("effective_to") is None
            and r.get("effective_from") is not None and r["effective_from"] <= day]
    if not live:
        return None
    return max(live, key=lambda r: (r["effective_from"], int(r.get("price_id") or 0)))


def true_original_price(rows: list[dict[str, Any]], promo_from: Any) -> float | None:
    """促销「原价」基准：促销开始前 7 天（promo_from-7 … promo_from-1）每天生效的正常价批发价取最低。

    rows=该产品全部价格行（任意顺序·含活动/作废行，函数自己过滤）；promo_from=date。
    前 7 天一天都没有正常价 → None（主线如实说「无原价基准」，绝不拿活动价冒充原价）。
    """
    if promo_from is None or not rows:
        return None
    try:
        start = promo_from if isinstance(promo_from, date) else date.fromisoformat(str(promo_from)[:10])
    except (TypeError, ValueError):
        return None
    lows: list[float] = []
    for i in range(1, 8):
        r = _normal_on(rows, start - timedelta(days=i))
        if r is None or r.get("wholesale_price") is None:
            continue
        try:
            lows.append(float(r["wholesale_price"]))
        except (TypeError, ValueError):
            continue
    return min(lows) if lows else None
