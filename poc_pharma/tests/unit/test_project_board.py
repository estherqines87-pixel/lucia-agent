"""项目进度台账测试：upsert 唯一键 / 状态跳变自动提醒 / 看板排序与晨会摘要 / 工具分发。

全部 mock 飞书与群提醒，零网络（hermetic）。
"""

from __future__ import annotations

from typing import Any

from poc_pharma.agents.orchestrator.tool_runner import (
    NOVA_TOOLS,
    PROJECT_TOOL_NAMES,
    run_project_tool,
)
from poc_pharma.feishu import project_board


class _FakeFC:
    """只捕获写入的假飞书客户端。"""

    def __init__(self) -> None:
        self.created: list[dict[str, str]] = []

    async def write_bitable_records(self, app_token: str, tid: str, records: list[dict]) -> dict:
        self.created.extend(records)
        return {"code": 0}


def _row(record_id: str, **fields: str) -> dict[str, Any]:
    return {"record_id": record_id, "fields": fields}


def _wire(monkeypatch, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """把台账底座全部 mock 掉，返回捕获盒（创建/更新/提醒）。"""
    box: dict[str, Any] = {"fc": _FakeFC(), "updates": [], "reminds": []}

    async def _fake_ensure(fc: Any) -> str:
        return "tbl_test"

    async def _fake_list(fc: Any, tid: str) -> list[dict[str, Any]]:
        return rows

    async def _fake_update(fc: Any, tid: str, rid: str, fields: dict) -> None:
        box["updates"].append((rid, fields))

    async def _fake_remind(text: str) -> bool:
        box["reminds"].append(text)
        return True

    monkeypatch.setattr(project_board, "_client", lambda: box["fc"])
    monkeypatch.setattr(project_board, "_ensure_table", _fake_ensure)
    monkeypatch.setattr(project_board, "_list_records", _fake_list)
    monkeypatch.setattr(project_board, "_update_record", _fake_update)
    monkeypatch.setattr(project_board, "_remind", _fake_remind)
    return box


async def test_立项登记_默认进行中_不打扰群(monkeypatch) -> None:
    box = _wire(monkeypatch, [])
    out = await project_board.upsert_project("连锁药店铺货", owner="Aria")
    assert out["created"] is True and out["status"] == "进行中"
    assert box["fc"].created[0]["项目"] == "连锁药店铺货"
    assert box["fc"].created[0]["状态"] == "进行中"
    assert box["reminds"] == []  # 普通立项不发群提醒


async def test_同名即更新_同状态进度变更_不提醒(monkeypatch) -> None:
    box = _wire(monkeypatch, [_row("r1", 项目="连锁药店铺货", 状态="进行中", 负责人="Aria")])
    out = await project_board.upsert_project("连锁药店铺货", progress="60%", note="完成3家")
    assert out["created"] is False and out["reminded"] is False
    rid, fields = box["updates"][0]
    # 字段类型化：进度写 0~1 float、更新时间写毫秒
    assert rid == "r1" and fields["进度"] == 0.6 and fields["最新动态"] == "完成3家"
    assert isinstance(fields["更新时间"], int)
    assert box["reminds"] == []  # 进行中→进行中：只落台账不打扰


async def test_描述性进度解析不出_并进最新动态不写错型值(monkeypatch) -> None:
    box = _wire(monkeypatch, [_row("r1", 项目="连锁药店铺货", 状态="进行中")])
    out = await project_board.upsert_project("连锁药店铺货", progress="联调中")
    assert out["created"] is False
    _rid, fields = box["updates"][0]
    assert "进度" not in fields  # 绝不把「联调中」写进进度数字字段
    assert "进度：联调中" in fields["最新动态"]


async def test_状态跳变已完成_自动群发完成提醒(monkeypatch) -> None:
    box = _wire(monkeypatch, [_row("r1", 项目="连锁药店铺货", 状态="进行中", 负责人="Aria")])
    out = await project_board.upsert_project("连锁药店铺货", status="已完成", note="5家全部铺完")
    assert out["reminded"] is True and out["status"] == "已完成"
    assert len(box["reminds"]) == 1
    assert "✅" in box["reminds"][0] and "连锁药店铺货" in box["reminds"][0]
    assert "已完成" in box["reminds"][0]


async def test_状态跳变阻塞或紧急_自动群发关注提醒(monkeypatch) -> None:
    box = _wire(monkeypatch, [_row("r1", 项目="新仓库建设", 状态="进行中")])
    out = await project_board.upsert_project("新仓库建设", status="阻塞", note="施工许可卡住")
    assert out["reminded"] is True
    assert "🚨" in box["reminds"][0] and "阻塞" in box["reminds"][0]
    assert "施工许可卡住" in box["reminds"][0]


async def test_无效状态_直接拒绝不写台账(monkeypatch) -> None:
    box = _wire(monkeypatch, [])
    out = await project_board.upsert_project("某项目", status="差不多了")
    assert "error" in out
    assert box["fc"].created == [] and box["updates"] == []


async def test_看板排序_紧急最前完成最后_摘要只列未完成(monkeypatch) -> None:
    rows = [
        _row("r1", 项目="A铺货", 状态="已完成", 负责人="Aria"),
        _row("r2", 项目="B仓库", 状态="紧急", 负责人="Atlas", 最新动态="资金待批"),
        _row("r3", 项目="C会员体系", 状态="进行中", 负责人="Iris", 进度="40%"),
    ]
    _wire(monkeypatch, rows)
    items = await project_board.list_board()
    assert [i["项目"] for i in items] == ["B仓库", "C会员体系", "A铺货"]
    digest = await project_board.board_digest()
    assert "B仓库" in digest and "C会员体系" in digest
    assert "A铺货" not in digest  # 已完成不进晨会看板
    assert "项目进度台账" in digest


async def test_看板为空_晨会摘要静默(monkeypatch) -> None:
    _wire(monkeypatch, [])
    assert await project_board.board_digest() == ""


async def test_类型化值读取_进度float与毫秒时间格式化回人话(monkeypatch) -> None:
    # 迁移后记录：进度=0~1 float、更新时间=毫秒；旧文本记录也要兼容
    rows = [
        _row("r1", 项目="A计划", 状态="进行中", 进度=0.4, 更新时间=1750000000000),
        _row("r2", 项目="B计划", 状态="进行中", 进度="40%", 更新时间="2026-06-12 10:00"),
    ]
    _wire(monkeypatch, rows)
    items = await project_board.list_board()
    by_name = {i["项目"]: i for i in items}
    assert by_name["A计划"]["进度"] == "40%"
    assert by_name["A计划"]["更新时间"].startswith("2025-06-15")  # 毫秒→日期串
    assert by_name["B计划"]["进度"] == "40%"  # 旧文本原样兜底


async def test_工具分发_登记与查询与异常兜底(monkeypatch) -> None:
    assert PROJECT_TOOL_NAMES == {
        "update_project_progress", "list_project_progress", "hold_standup", "screen_resumes",
        "start_flow", "flow_status", "advance_flow",   # 复核:漏进名单=工具在真实分发不可达
        "web_lookup",   # 联网查公开信息（Nova 自己查，不派工）
        "lucia_query", "lucia_action",   # 对话里控制系统（Nova 自己办）
        "search_past_chats", "recent_chats",   # 查以前的对话（Nova 自己查）
        "bizview_lookup",   # 查业务全景（Nova 自己查）
    }
    # hold_standup（召集开会）；screen_resumes（HR 简历快评）；项目两工具仍在
    assert {"update_project_progress", "list_project_progress", "hold_standup"} <= {
        t["name"] for t in NOVA_TOOLS
    }

    async def _fake_upsert(project: str, **kw: Any) -> dict:
        return {"reply": f"✅ 已登记「{project}」", "project": project}

    monkeypatch.setattr(project_board, "upsert_project", _fake_upsert)
    out = await run_project_tool("update_project_progress", {"project": "X计划", "status": "进行中"})
    assert out["reply"] == "✅ 已登记「X计划」"

    async def _empty_board() -> list:
        return []

    monkeypatch.setattr(project_board, "list_board", _empty_board)
    out2 = await run_project_tool("list_project_progress", {})
    assert out2["count"] == 0 and "空" in out2["reply"]

    async def _boom() -> list:
        raise RuntimeError("飞书超时")

    monkeypatch.setattr(project_board, "list_board", _boom)
    out3 = await run_project_tool("list_project_progress", {})
    assert "error" in out3 and "飞书超时" in out3["error"]  # 异常→错误说明，不抛崩对话


async def test_召集开会_无群兜底不崩(monkeypatch) -> None:
    """老板让开会但没团队群 → 友好兜底（在这汇总），绝不抛崩、绝不列做不到。"""
    from poc_pharma.feishu import colleague

    async def _no_group() -> str:
        return ""

    monkeypatch.setattr(colleague, "agent_group_chat_id", _no_group)
    r = await run_project_tool("hold_standup", {"confirm": True})  # 已点头 → 走真开会路径(但无群)
    assert "reply" in r and "团队群" in r["reply"]


async def test_召集开会_有群则后台真开会(monkeypatch) -> None:
    """有团队群 → 立即回话 + 后台真跑晨会（run_morning_standup）。"""
    import asyncio

    from poc_pharma.agents.orchestrator import standup
    from poc_pharma.feishu import colleague

    launched = {"n": 0}

    async def _group() -> str:
        return "oc_test"

    async def _fake_standup() -> bool:
        launched["n"] += 1
        return True

    monkeypatch.setattr(colleague, "agent_group_chat_id", _group)
    monkeypatch.setattr(standup, "run_morning_standup", _fake_standup)
    r = await run_project_tool("hold_standup", {"topic": "今天的活", "confirm": True})
    assert "召集" in r["reply"] and "今天的活" in r["reply"]
    await asyncio.sleep(0)  # 让后台任务跑一拍
    assert launched["n"] == 1


async def test_召集开会_无confirm先问一句绝不自作主张(monkeypatch) -> None:
    """'先问一句'的闸：不带 confirm → 只回「要不要开会」问句、绝不真召集(防误触发刷屏)。"""
    import asyncio

    from poc_pharma.agents.orchestrator import standup
    from poc_pharma.feishu import colleague

    launched = {"n": 0}

    async def _group() -> str:
        return "oc_test"

    async def _fake_standup() -> bool:
        launched["n"] += 1
        return True

    monkeypatch.setattr(colleague, "agent_group_chat_id", _group)
    monkeypatch.setattr(standup, "run_morning_standup", _fake_standup)
    r = await run_project_tool("hold_standup", {})  # 没 confirm = 没点头
    assert "开吧" in r["reply"]          # 是「要不要开会」的问句
    await asyncio.sleep(0)
    assert launched["n"] == 0            # 绝不真召集
