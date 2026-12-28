"""内外衔接桥：外部客服的线索/敏感事件 → 内部双落地。

口径：内外 Agent 每个功能都要衔接好。外部对话产生的商机/风险若只发一条告警，聊天记录一刷就丢了——必须同时落到台账（持久、
可盘点、Iris 晨会能看）。

双落地：
1. 「外部客服线索台账」（飞书多维表格，自动建表，与内部销售台账同一个 base）——
   Iris/销售按状态列跟进；晨会盘客户时这就是外部线索的单一来源。
2. 飞书告警群即时通知（external_gate 原有路径）——让真人第一时间知道。

落地失败静默（绝不影响给客户的回复）；台账字段零敏感扩散：客户原话截断存档，
用于销售跟进上下文（这是 B2B 商机记录，非隐私数据；脱敏回流是另一条线，见 desensitize）。

没接飞书（或台账写失败）的实例，线索原来只进本机审计日志——全仓没有读取方，访客留了电话却没人看得到。现在同时推进老板通
知中心（含联系方式·只给老板·内部面）；同一会话同一条线索一小时只推一次。
"""

from __future__ import annotations

import contextvars
import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms


# base token / URL **每次调用现读**（env→Redis 回退），绝不 import 时固化——客户标准装机顺序=容器先启动、后接飞书：
# import 时固化会恒空 → 外部线索静默全丢直到重启（与 project_board 同款病灶·功能审计抓获）。
def _app_token() -> str:
    return _ws.ledger_app_token()


def lead_board_url() -> str:
    return _ws.ledger_base_url()


_TABLE_NAME = "外部客服线索台账"
# 字段类型化：时间=日期(5)、类型/状态=单选(3，写新值自动建选项)，其余文本(1)
_FIELDS = [
    {"field_name": "时间", "type": 5},
    {"field_name": "类型", "type": 3},
    {"field_name": "客户原话", "type": 1},
    {"field_name": "联系方式", "type": 1},
    {"field_name": "会话", "type": 1},
    {"field_name": "状态", "type": 3},
]
_LABELS = {
    "rebate": "⚠️ 合规敏感(返点/回扣)",
    "bulk": "💰 大单商机",
    "rx": "🛡️ 受管制品类咨询",
    "contact": "📇 客户留资",
}
_table_id_box: dict[str, str] = {}


async def _ensure_table(fc: Any) -> str:
    """同名表存在→复用；不存在→建（幂等，进程内缓存 table_id）。"""
    if "tid" in _table_id_box:
        return _table_id_box["tid"]
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = await get_client().get(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables?page_size=100",
        headers=headers, timeout=15.0,
    )
    data = resp.json()
    for t in data.get("data", {}).get("items", []):
        if t.get("name") == _TABLE_NAME:
            _table_id_box["tid"] = t["table_id"]
            return t["table_id"]
    resp = await get_client().post(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables",
        headers=headers, json={"table": {"name": _TABLE_NAME, "fields": _FIELDS}}, timeout=15.0,
    )
    tid = resp.json()["data"]["table_id"]
    _table_id_box["tid"] = tid
    print(f"[lead_bridge] 已自动创建台账表 {_TABLE_NAME} → {tid}")
    return tid


async def feishu_ready() -> bool:
    """飞书台账这条路配齐了没有：应用凭证（环境变量，或配置助手存的那套——FeishuClient 同样会回退去取）
    + 台账 base。没配 → 只落本地、不告警。判不了（缓存库不通等）→ 按「配了」走原路（宁可多试一次飞书）。"""
    if not _app_token():
        return False
    if (os.getenv("FEISHU_APP_ID") or "").strip() and (os.getenv("FEISHU_APP_SECRET") or "").strip():
        return True
    try:
        from poc_pharma.shared import feishu_provision
        return bool(await feishu_provision.primary_credentials())
    except Exception:  # noqa: BLE001
        return True


def _fail_alert_ttl() -> int:
    try:
        return max(60, int(os.getenv("KEFU_LEAD_FAIL_ALERT_SEC", "3600")))
    except ValueError:
        return 3600


# 最近一次 record_external_lead 的线索落点（同一任务里由调用方读：找真人通知、告警群那句「记在哪」按实际写）：
# ledger=飞书线索台账 / center=老板通知中心 / local=只在本机审计日志 / ""=没记上。
_LANDED: contextvars.ContextVar[str] = contextvars.ContextVar("kefu_lead_landed", default="")


def reset_landed() -> None:
    _LANDED.set("")


def landed() -> str:
    return _LANDED.get()


async def _home_eid() -> int | None:
    try:
        from poc_pharma.shared import tenant
        return await tenant.home_eid()
    except Exception:  # noqa: BLE001
        return None


_PUSH_SUMMARY = ("外部客服线索这一小时逐条推送得比较多（同一来源反复登记，或有人在刷），这一小时余下的线索不再逐条推到"
                 "通知中心，只留在本机日志里；下一小时恢复逐条推送。本机接上飞书线索台账后，每条线索都会记进台账、"
                 "不受这个限制。")


async def _push_summary_once() -> None:
    """逐条推送到线（或这一条被上游压下）：本小时给老板发一条摘要（之后本小时不再发）。绝不抛。"""
    try:
        import time as _time

        from poc_pharma.agents.concierge import external_gate as eg
        if not await eg.throttle_once(f"leadpush:summary:{int(_time.time() // 3600)}", 3600):
            return
        from poc_pharma.shared import secretary_outbox
        await secretary_outbox.notify_secretary(_PUSH_SUMMARY, "concierge", eid=await _home_eid(), audience="boss")
    except Exception:  # noqa: BLE001
        pass


async def _push_center(category: str, message: str, session_id: str | None, contact: str) -> bool:
    """线索（含联系方式——通知中心是内部面·只给老板）推进老板通知中心。同一会话同一条线索（有联系方式按联系方式，
    没有按类别）一小时只推一次；推过 → 当已送到。返回送到没有。绝不抛。

    再按来源 IP（网页·IPv6 按 /64）与全局节流（external_gate.lead_push_capped）——没接飞书时一个 IP 换会话号经留资工具
    能刷几十条进老板通知中心。超线 → 不推（线索已在本机日志），本小时给老板一条摘要；去重键只在真推的时候才占（超线的
    那条等线放开后还能推）。"""
    try:
        from poc_pharma.agents.concierge import external_gate as eg
        sub = eg.contact_key(contact) if (contact or "").strip() else category
        key = f"leadpush:{session_id or '-'}:{sub}"
        if await eg.marked(key):
            return True
        if await eg.lead_push_capped():
            await _push_summary_once()
            return False
        if not await eg.throttle_once(key, eg._lead_ttl()):
            return True
        text = (f"外部客服线索：{_LABELS.get(category, category)}\n"
                f"联系方式：{(contact or '').strip()[:80] or '（未留）'}\n"
                f"{eg.external_excerpt(message, 160)}\n"
                f"会话：{eg.mask_session(session_id)}。本机没接飞书线索台账（或台账没写进去），请尽快人工跟进。")
        from poc_pharma.shared import secretary_outbox
        return bool(await secretary_outbox.notify_secretary(text, "concierge", eid=await _home_eid(),
                                                            audience="boss"))
    except Exception as exc:  # noqa: BLE001
        print(f"[lead_bridge] 线索推通知中心失败(忽略): {type(exc).__name__}")
        return False


async def record_external_lead(
    category: str, message: str, session_id: str | None, contact: str = "", *, push: bool = True
) -> bool:
    """外部线索落台账。category: rebate/bulk/rx/contact。返回**真登记上了没有**。
    push=False：上游节流已判这一条不逐条推送（只压通知）——线索照样落台账 / 本机日志，只是不推老板通知中心
    （本小时给老板一条摘要）。

    普查#13：原来失败只 print 后返回 None，上层无条件回客户「已记下您的联系方式」——飞书没配好时官网真实客户留的电话零
    留痕，人还收到了承诺（内部版 record_lead 就改成不谎报成功了，这条对外路径是漏网）。现在：①飞书台账写成功 → True；②
    台账失败 →本地兜底落 Postgres audit_log（线索绝不消失）+ 喊 on-call 去捞，兜底成功也算 True；
    ③两头都失败 → False，调用方按实回话。

    （渠道面）：①没配飞书（应用凭证或台账 base 缺）→ 直接只落本地、**不告警**——那不是故障，是这家本来就没接飞书；原来
    外人每留一次言就喊一次值班。②台账写失败的告警按类别一小时只喊一次（配置坏了只需知道一次，外人换会话刷不出告警风暴）。

    线索没进飞书台账（没接飞书 / 写失败）时，除了落本地，再推进老板通知中心（见 _push_center）——审计日志全仓没有读取方，
    原来等于没人看得到；落点记进 landed() 供调用方如实告诉同事。"""
    _LANDED.set("")
    try:   # 询盘自动评级和分配：另记一份打分 / 派销售 / 提醒跟进——丢后台，不拖慢、不改这里的回话
        from poc_pharma.shared import inquiry_router
        # 上游留资限流判了不逐条推（push=False）→ 询盘照样记 / 分配，只是不逐条通知销售
        inquiry_router.ingest_nowait(text=str(message or ""), contact=str(contact or ""), source=category,
                                     category=category, notify=bool(push))
    except Exception:  # noqa: BLE001
        pass
    ready = await feishu_ready()
    if ready:
        try:
            from poc_pharma.feishu.client import FeishuClient

            fc = FeishuClient(app_id=os.getenv("FEISHU_APP_ID"),
                              app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)
            tid = await _ensure_table(fc)
            await fc.write_bitable_records(_app_token(), tid, [{
                "时间": now_ms(),
                "类型": _LABELS.get(category, category),
                "客户原话": (message or "")[:300],
                "联系方式": contact or "（未留）",
                "会话": session_id or "未知",
                "状态": "待跟进",
            }])
            _LANDED.set("ledger")
            return True
        except Exception as exc:
            print(f"[lead_bridge] 线索落台账失败: {type(exc).__name__}，转本地兜底")
    # 本地兜底：audit_log 耐久留存（真实客户的联系方式一条都不许丢）。log_decision 是后台排队落库——saved=True 的语义是「已
    # 耐久留存」，必须等 INSERT 真落地才算数（改用 durable 版，库断时如实报失败而不是谎报已留存）。
    saved = False
    try:
        from poc_pharma.shared.observability import log_decision_durable
        saved = await log_decision_durable(
            "external_lead_fallback", category=category,
            contact=(contact or "")[:80], session=session_id or "未知",
            excerpt=(message or "")[:120])
    except Exception as exc:  # noqa: BLE001
        print(f"[lead_bridge] 本地兜底也失败: {type(exc).__name__}")
    if push:
        pushed = await _push_center(category, message, session_id, contact)
    else:
        pushed = False
        await _push_summary_once()
    _LANDED.set("center" if pushed else ("local" if saved else ""))
    if not ready and (saved or pushed):
        return True       # 没接飞书：本地留存 + 老板通知中心就是正路，不喊值班
    try:   # 喊 on-call：台账链路断了（不带客户联系方式）·按类别节流·带企业号（中央多租户下不带会被整条丢掉）
        from poc_pharma.agents.concierge.external_gate import throttle_once
        if await throttle_once(f"leadfail:{category}:{int(saved)}", _fail_alert_ttl()):
            from poc_pharma.shared.ops_notify import notify_oncall
            label = _LABELS.get(category, category)
            if not ready:
                msg = (f"外部客服线索没能记下（{label}）——本机没接飞书线索台账，本地留存与通知中心推送都失败了，"
                       "这条线索只剩容器日志")
            elif pushed:
                msg = (f"外部客服线索落台账失败（{label}）——线索已发到老板的通知中心"
                       + ("并本地留存" if saved else "") + "，请尽快检查飞书台账配置")
            elif saved:
                msg = f"外部客服线索落台账失败（{label}）——已本地留存到审计日志，请尽快检查飞书台账配置并跟进该线索"
            else:
                msg = f"外部客服线索落台账失败（{label}）——本地留存也失败，这条线索只剩容器日志"
            await notify_oncall(msg, eid=await _home_eid())
    except Exception:  # noqa: BLE001
        pass
    return saved or pushed
