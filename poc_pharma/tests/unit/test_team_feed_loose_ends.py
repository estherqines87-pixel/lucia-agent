"""钉子：事件驱动团队动态(team_feed) + 遗漏巡检(loose_ends)。

口径：像真员工随时随地沟通——办成事当场说、有遗漏主动补、汇报老板；但绝不刷屏（白名单+节流+安静时段）、绝不影响工具主流
程（纯旁路 fail-open）。
"""
from __future__ import annotations

from poc_pharma.agents.orchestrator import loose_ends
from poc_pharma.shared import team_feed


async def test_feed_FF关_零动作(monkeypatch) -> None:
    monkeypatch.setenv("FF_TEAM_FEED", "0")   # 默认已开，显式关测旧行为
    calls: list = []
    monkeypatch.setattr(team_feed, "_announce", lambda a, t: calls.append(1))
    team_feed.on_tool_done("sales", "generate_quotation", ok=True)
    assert calls == []


async def test_feed_白名单外与失败事件_不报(monkeypatch) -> None:
    monkeypatch.setenv("FF_TEAM_FEED", "1")
    spawned: list = []
    monkeypatch.setattr(team_feed, "_announce", lambda a, t: spawned.append(t))
    team_feed.on_tool_done("sales", "query_product", ok=True)     # 查询类不值得说
    team_feed.on_tool_done("sales", "generate_quotation", ok=False)  # 办砸的不吹
    assert spawned == []


async def test_feed_值得说的事_推老板并群同步(monkeypatch) -> None:
    monkeypatch.setenv("FF_TEAM_FEED", "1")
    boss_notes: list = []
    group_posts: list = []

    async def _notify(text, from_agent="team"):
        boss_notes.append(text)

    async def _chat():
        return "oc_g"

    async def _throttle(agent):
        return True

    async def _phrase(name, label):
        return f"刚把{label}弄完了，需要的自取～ —— {name}"

    async def _post(persona, chat_id, text):
        group_posts.append((persona, text))

    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    import poc_pharma.feishu.colleague as col
    monkeypatch.setattr(col, "agent_group_chat_id", _chat)
    monkeypatch.setattr(team_feed, "_throttled", _throttle)
    monkeypatch.setattr(team_feed, "_phrase", _phrase)
    monkeypatch.setattr(team_feed, "_quiet_now", lambda: False)
    import poc_pharma.agents.orchestrator.standup as st
    monkeypatch.setattr(st, "_post_as", _post)
    await team_feed._announce("sales", "generate_quotation")
    assert boss_notes and "报价单" in boss_notes[0]          # 老板通道必达
    assert group_posts and group_posts[0][0] == "sales"      # 群里由当事同事说


async def test_feed_安静时段_只报老板不进群(monkeypatch) -> None:
    monkeypatch.setenv("FF_TEAM_FEED", "1")
    boss_notes: list = []
    group_posts: list = []

    async def _notify(text, from_agent="team"):
        boss_notes.append(text)

    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    monkeypatch.setattr(team_feed, "_quiet_now", lambda: True)
    import poc_pharma.agents.orchestrator.standup as st

    async def _post(persona, chat_id, text):
        group_posts.append(text)
    monkeypatch.setattr(st, "_post_as", _post)
    await team_feed._announce("sales", "generate_contract")
    assert boss_notes and not group_posts                    # 深夜不吵群，老板通道照记


async def test_feed_节流不过_不发群(monkeypatch) -> None:
    monkeypatch.setenv("FF_TEAM_FEED", "1")
    group_posts: list = []

    async def _notify(text, from_agent="team"):
        pass

    async def _throttle(agent):
        return False

    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    monkeypatch.setattr(team_feed, "_quiet_now", lambda: False)
    monkeypatch.setattr(team_feed, "_throttled", _throttle)
    import poc_pharma.agents.orchestrator.standup as st

    async def _post(persona, chat_id, text):
        group_posts.append(text)
    monkeypatch.setattr(st, "_post_as", _post)
    await team_feed._announce("sales", "generate_quotation")
    assert group_posts == []                                 # 30 分钟内第二件事不再刷群


def test_feed_旁路挂在采集咽喉_不影响主流程(monkeypatch) -> None:
    """signals.record_tool_result 里 team_feed 炸了也绝不冒泡（工具主流程保命）。"""
    from poc_pharma.shared import signals

    def _boom(agent, tool, ok):
        raise RuntimeError("旁路炸了")
    monkeypatch.setattr(team_feed, "on_tool_done", _boom)
    signals.record_tool_result("sales", "generate_quotation", {"ok": 1})   # 不抛=通过


async def test_巡检_FF关_零动作(monkeypatch) -> None:
    monkeypatch.delenv("FF_LOOSE_ENDS", raising=False)
    assert await loose_ends.run_loose_ends("am") is False


async def test_巡检_盘面干净_完全静默(monkeypatch) -> None:
    monkeypatch.setenv("FF_LOOSE_ENDS", "1")
    posts: list = []

    async def _chat():
        return "oc_g"

    async def _dedupe(slot):
        return True

    class _Iris:
        async def _ask_once(self, prompt, **kw):
            return "【无】"

    class _Nova:
        workers = {"iris": _Iris()}

    import poc_pharma.feishu.colleague as col
    monkeypatch.setattr(col, "agent_group_chat_id", _chat)
    monkeypatch.setattr(loose_ends, "_dedupe", _dedupe)
    import poc_pharma.agents.orchestrator.standup as st
    monkeypatch.setattr(st, "_get_nova", lambda: _Nova())

    async def _post(persona, chat_id, text):
        posts.append(text)
    monkeypatch.setattr(st, "_post_as", _post)
    import poc_pharma.feishu.project_board as pb

    async def _digest():
        return ""
    monkeypatch.setattr(pb, "board_digest", _digest)
    assert await loose_ends.run_loose_ends("am") is False
    assert posts == []                                       # 没遗漏就一个字不说


async def test_巡检_有遗漏_补活并说话并汇报老板(monkeypatch) -> None:
    monkeypatch.setenv("FF_LOOSE_ENDS", "1")
    posts: list = []
    boss_notes: list = []

    async def _chat():
        return "oc_g"

    async def _dedupe(slot):
        return True

    class _Iris:
        async def _ask_once(self, prompt, **kw):
            return "查漏发现 3 个客户超期没跟进，档案我已补齐记台账，建议销售今天回访。—— 客户管家 Iris"

    class _Nova:
        workers = {"iris": _Iris()}

    import poc_pharma.feishu.colleague as col
    monkeypatch.setattr(col, "agent_group_chat_id", _chat)
    monkeypatch.setattr(loose_ends, "_dedupe", _dedupe)
    import poc_pharma.agents.orchestrator.standup as st
    monkeypatch.setattr(st, "_get_nova", lambda: _Nova())

    async def _post(persona, chat_id, text):
        posts.append((persona, text))
    monkeypatch.setattr(st, "_post_as", _post)
    import poc_pharma.shared.secretary_outbox as so

    async def _notify(text, from_agent="team"):
        boss_notes.append(text)
    monkeypatch.setattr(so, "notify_secretary", _notify)
    import poc_pharma.feishu.project_board as pb

    async def _digest():
        return "🚨 紧急阻塞：新品上线卡在物料审批"
    monkeypatch.setattr(pb, "board_digest", _digest)
    assert await loose_ends.run_loose_ends("pm") is True
    assert any("超期" in t for _, t in posts)                # Iris 把遗漏说清了
    assert any("卡" in t for _, t in posts)                  # Nova 催办了卡点
    assert boss_notes                                        # 老板通道收到汇报


def test_值得说清单_全在RBAC工具表里() -> None:
    """白名单里的工具名必须是真实存在的工具（拼错=永远不触发,静默失效）。"""
    from poc_pharma.shared import rbac
    all_tools: set[str] = set()
    for tools in rbac.ROLE_TOOLS.values():
        if tools != "*":
            all_tools |= set(tools)
    unknown = set(team_feed._ANNOUNCE) - all_tools
    assert not unknown, f"白名单里有拼错/不存在的工具: {unknown}"
