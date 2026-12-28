"""项目进度台账：企业项目进度的单一来源 + 完成/紧急自动提醒。

口径：给老板和员工做提示——工作内的事做完了要有提醒、紧急的要有提醒；企业要有项目进度，谁完成了什么/正在做什么，看得见。

设计：
1. 「项目进度台账」（飞书多维表格，自动建表，与销售业务台账同一个 base）——
   项目名为唯一键，同名即更新（upsert）；老板/员工对 Nova 说一句话即可登记/更新。
2. 状态跳变自动提醒（代码驱动，不靠 LLM 记得发）：
   - 状态变【已完成】→ 同事群发 ✅ 完成提醒（老板和员工都看见）。
   - 状态变【紧急/阻塞】→ 同事群发 🚨 提醒，请老板关注。
   - 普通进度更新（进行中→进行中）不打扰，只落台账。
3. 晨会「项目进度看板」：每天开工 Nova 晒一眼未完成项目（board_digest，空则静默）。

台账写入/提醒失败均不阻断回复（fail-open）；本台账只存项目名/负责人/进度等
经营协作信息，绝不写入任何药品价格（价格红线正交：价格根本不经过这条链路）。
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms, pct01

_TZ = ZoneInfo("Asia/Shanghai")

# 台账 token/URL **每次现读**（env→Redis），绝不 import 时固化——容器启动早于建台账时固化=恒空：写台账失败 + 蓝链空 → 模
# 型被「必带蓝链」逼出编造假链接（实测抓获，这里是漏网同款）。
def _app_token() -> str:
    return _ws.ledger_app_token()


def board_url() -> str:
    """现读台账 base URL；未接飞书/未建台账 → 空串。"""
    return _ws.ledger_base_url()


def _board_link() -> str:
    """可点蓝链；URL 空 → 诚实降级文本（绝不给模型留空链接诱发编造）。"""
    u = board_url()
    return f"[项目进度台账]({u})" if u else "项目进度台账（链接暂不可用，请先在后台完成飞书接入）"


# 中央多租户·托管企业：项目进度台账是中央自家飞书里的一张表、提醒发进中央的 AI 团队群——托管企业的项目不写进去、也读不到
# 中央的项目（含晨会看板与记忆层 L6）。
HOSTED_NOTE = ("项目进度台账在飞书里，本企业没有接入飞书台账：项目没法登记进台账，也看不到台账里的项目；"
               "回复里不要说已登记。")


_TABLE_NAME = "项目进度台账"
_COLUMNS = ("项目", "负责人", "状态", "进度", "最新动态", "更新时间")
# 字段类型化：状态=单选(5 选项 color 递增=5 色)、进度=进度条(0~1)、更新时间=日期
_FIELDS = [
    {"field_name": "项目", "type": 1},
    {"field_name": "负责人", "type": 1},
    {"field_name": "状态", "type": 3, "property": {"options": [
        {"name": "进行中", "color": 0}, {"name": "已完成", "color": 1},
        {"name": "紧急", "color": 2}, {"name": "阻塞", "color": 3},
        {"name": "暂停", "color": 4},
    ]}},
    {"field_name": "进度", "type": 2, "ui_type": "Progress", "property": {"formatter": "0%"}},
    {"field_name": "最新动态", "type": 1},
    {"field_name": "更新时间", "type": 5},
]

STATUSES = ("进行中", "已完成", "紧急", "阻塞", "暂停")
_DONE = "已完成"
_ALARM = ("紧急", "阻塞")
_ORDER = {"紧急": 0, "阻塞": 1, "进行中": 2, "暂停": 3, "已完成": 4}
_ICONS = {"紧急": "🚨", "阻塞": "⛔", "进行中": "⏳", "暂停": "⏸️", "已完成": "✅"}

_table_id_box: dict[str, str] = {}


def _client() -> Any:
    from poc_pharma.feishu.client import FeishuClient

    return FeishuClient(app_id=os.getenv("FEISHU_APP_ID"),
                        app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)


def _field_text(value: Any) -> str:
    """多维表格文本字段兼容：纯字符串或分段列表都还原成 str。"""
    if isinstance(value, list):
        return "".join(str(seg.get("text", "")) for seg in value if isinstance(seg, dict))
    return str(value or "")


def _human(col: str, value: Any) -> str:
    """类型化字段值 → 人话（读取侧）：进度 0~1 float→「30%」、更新时间毫秒→日期串。

    迁移前的旧记录可能还是文本，非数值原样走 _field_text 兜底。
    """
    if value is None:
        return ""
    if col == "进度" and isinstance(value, (int, float)):
        return f"{round(float(value) * 100, 1):g}%"
    if col == "更新时间" and isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value) / 1000, _TZ).strftime("%Y-%m-%d %H:%M")
    return _field_text(value)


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
    for t in resp.json().get("data", {}).get("items", []):
        if t.get("name") == _TABLE_NAME:
            _table_id_box["tid"] = t["table_id"]
            return t["table_id"]
    resp = await get_client().post(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables",
        headers=headers, json={"table": {"name": _TABLE_NAME, "fields": _FIELDS}}, timeout=15.0,
    )
    tid = resp.json()["data"]["table_id"]
    _table_id_box["tid"] = tid
    print(f"[project_board] 已自动创建台账表 {_TABLE_NAME} → {tid}")
    return tid


async def _list_records(fc: Any, tid: str) -> list[dict[str, Any]]:
    """读全部记录 → [{"record_id":..., "fields": {...}}]。

    普查#15：原来只查第一页 200 行——项目破 200 后「项目名唯一键 upsert」退化成重复新增，
    晨会看板重复计数。改成翻页读全量（同 kb_board/profile_board 的口径）。"""
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}"}
    out: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(20):
        url = (f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables/{tid}/records"
               f"?page_size=200" + (f"&page_token={page_token}" if page_token else ""))
        resp = await get_client().get(url, headers=headers, timeout=15.0)
        body = resp.json()
        # 读失败（token 过期/权限变化 code≠0）原来静默当空列表——上层「项目名唯一键upsert」查不到就新增 → 台账悄悄长重复行。读挂
        # 必须炸出来，让调用方走失败路径。
        if body.get("code") != 0:
            raise RuntimeError(f"项目台账读取失败: {body.get('code')} {body.get('msg')}")
        data = body.get("data", {}) or {}
        out.extend(data.get("items", []) or [])
        page_token = data.get("page_token") or ""
        if not data.get("has_more") or not page_token:
            break
    return out


async def _update_record(fc: Any, tid: str, record_id: str, fields: dict[str, Any]) -> None:
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    token = await fc.get_tenant_access_token()
    resp = await get_client().put(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables/{tid}/records/{record_id}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"fields": fields}, timeout=15.0,
    )
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"项目台账更新失败: {data.get('code')} {data.get('msg')}")


async def _remind(text: str) -> bool:
    """状态跳变提醒发进同事群（Nova 身份）。失败静默，绝不阻断台账写入。"""
    try:
        from poc_pharma.feishu.colleague import agent_group_chat_id
        from poc_pharma.feishu.messages import FeishuMessages

        chat_id = await agent_group_chat_id()
        if not chat_id:
            return False
        await FeishuMessages(_client()).send_text(chat_id, text)
        return True
    except Exception as exc:
        print(f"[project_board] 进度提醒发送失败(忽略): {exc!r}")
        return False


async def upsert_project(
    project: str,
    status: str | None = None,
    owner: str | None = None,
    progress: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """登记/更新一个项目（项目名=唯一键）。状态跳变到 已完成/紧急/阻塞 → 自动群提醒。"""
    project = (project or "").strip()
    if not project:
        return {"error": "项目名不能为空"}
    new_status = (status or "").strip()
    if new_status and new_status not in STATUSES:
        return {"error": f"状态「{new_status}」无效，可选: {'/'.join(STATUSES)}"}
    if not _ws.ledger_write_allowed():   # 托管企业：不写中央台账、不进中央群（见 HOSTED_NOTE）
        return {"reply": HOSTED_NOTE, "project": project, "recorded": False, "ledger_skipped": True,
                "reminded": False, "board_url": ""}

    fc = _client()
    tid = await _ensure_table(fc)
    rows = await _list_records(fc, tid)
    hit = next((r for r in rows
                if _field_text(r.get("fields", {}).get("项目")).strip() == project), None)
    old_status = _field_text(hit.get("fields", {}).get("状态")).strip() if hit else ""

    # 字段类型化：更新时间=毫秒、进度=0~1 float（「30%」「0.3」都收）
    fields: dict[str, Any] = {"项目": project, "更新时间": now_ms()}
    if new_status:
        fields["状态"] = new_status
    if owner and str(owner).strip():
        fields["负责人"] = str(owner).strip()
    note_text = str(note).strip() if note else ""
    progress_text = str(progress).strip() if progress else ""
    if progress_text:
        p = pct01(progress_text)
        if p is not None:
            fields["进度"] = p
        else:  # 「联调中」这类描述性进度解析不出 → 并进最新动态，不写错型值
            note_text = f"{note_text}（进度：{progress_text}）" if note_text else f"进度：{progress_text}"
    if note_text:
        fields["最新动态"] = note_text[:200]

    created = hit is None
    if created:
        fields.setdefault("状态", "进行中")
        fields.setdefault("负责人", "待定")
        fields.setdefault("最新动态", "立项登记")
        await fc.write_bitable_records(_app_token(), tid, [fields])
    else:
        await _update_record(fc, tid, hit["record_id"], fields)

    final_status = fields.get("状态") or old_status or "进行中"
    owner_show = fields.get("负责人") or (
        _field_text(hit.get("fields", {}).get("负责人")) if hit else "") or "待定"
    latest = fields.get("最新动态", "")

    # 状态跳变 → 代码驱动提醒（已完成=报喜；紧急/阻塞=请老板关注）。同状态更新不打扰。
    reminded = False
    if final_status != old_status:
        if final_status == _DONE:
            reminded = await _remind(
                f"✅ **项目完成提醒**｜「{project}」已完成 🎉\n"
                f"负责人：{owner_show}" + (f"\n收尾动态：{latest}" if latest else "") +
                f"\n📊 详情见飞书{_board_link()}\n—— 中控 Nova"
            )
        elif final_status in _ALARM:
            reminded = await _remind(
                f"🚨 **项目{final_status}提醒**｜「{project}」状态变更为【{final_status}】，"
                f"请老板和相关同事关注！\n负责人：{owner_show}" +
                (f"\n情况：{latest}" if latest else "") +
                f"\n📊 详情见飞书{_board_link()}\n—— 中控 Nova"
            )
            # 紧急/阻塞 → 主动冒给 WorkBuddy 秘书（team→老板）。best-effort·绝不阻断。走到这里的一定是中央自家（托管企业在上面就退
            # 了）→ 多租户带中央自家企业号（原来不带 → 通知链认不出归属整条丢掉）；单租户不带（调用与原来一致）。
            try:
                from poc_pharma.shared import tenant
                from poc_pharma.shared.secretary_outbox import notify_secretary
                await notify_secretary(
                    f"🚨 项目「{project}」变更为【{final_status}】，负责人 {owner_show}，请关注。", "Nova",
                    **tenant.home_eid_kw())
            except Exception:  # noqa: BLE001
                pass

    verb = "已立项登记" if created else "已更新"
    progress_show = _human("进度", fields["进度"]) if "进度" in fields else ""
    return {
        "reply": (f"✅ {verb}「{project}」：状态【{final_status}】· 负责人 {owner_show}"
                  + (f" · 进度 {progress_show}" if progress_show else "")
                  + (f" · {latest}" if latest else "")),
        "project": project, "status": final_status, "old_status": old_status,
        "created": created, "reminded": reminded, "board_url": board_url(),
    }


async def list_board() -> list[dict[str, str]]:
    """全量项目（紧急/阻塞最前，已完成最后）。供 Nova 的查询工具渲染成表格。
    托管企业的会话 → 空（中央的项目不给别家看·见 HOSTED_NOTE）。"""
    if not _ws.links_allowed():
        return []
    fc = _client()
    tid = await _ensure_table(fc)
    rows = await _list_records(fc, tid)
    items = [{c: _human(c, r.get("fields", {}).get(c)).strip() for c in _COLUMNS}
             for r in rows]
    items = [i for i in items if i["项目"]]
    items.sort(key=lambda x: _ORDER.get(x["状态"], 2))
    return items


def _days_since(shown: str) -> int:
    """「更新时间」人话串（_human 产出 'YYYY-MM-DD HH:MM'·旧记录可能是任意文本）→ 距今几天。
    解析不出/异常 → 0（=不加注）。「今天」统一走 shared/clock。"""
    s = (shown or "").strip()
    if not s:
        return 0
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:16] if fmt.endswith("%M") else s[:10], fmt).replace(tzinfo=_TZ)
        except ValueError:
            continue
        try:
            from poc_pharma.shared.clock import days_ago
            return int(days_ago(dt) or 0)
        except Exception:  # noqa: BLE001
            return 0
    return 0


async def board_digest(limit: int = 6) -> str:
    """晨会用一眼版：只列未完成项目；台账为空/全完成 → 返回空串（静默）。托管企业的会话 → 空串（同 list_board）。"""
    items = [i for i in await list_board() if i["状态"] != _DONE]
    if not items:
        return ""
    lines = []
    for i in items[:limit]:
        line = f"{_ICONS.get(i['状态'], '⏳')} **{i['项目']}**（{i['负责人'] or '待定'}）· {i['状态']}"
        if i["进度"]:
            line += f" · 进度 {i['进度']}"
        if i["最新动态"]:
            line += f" · {i['最新动态'][:40]}"
        # 时间戳：台账里本来就有「更新时间」，晨会看板顺手说一句几天没更新（今天更新过不啰嗦；旧文本记录解析不出就不加·绝不因它
        # 炸看板）
        idle = _days_since(i.get("更新时间", ""))
        if idle:
            line += f"（{idle} 天没更新）"
        lines.append(line)
    more = f"\n（还有 {len(items) - limit} 项未列出）" if len(items) > limit else ""
    return ("📋 **项目进度看板**（开工前过一眼）\n" + "\n".join(lines) + more +
            f"\n📊 全量见飞书{_board_link()}")
