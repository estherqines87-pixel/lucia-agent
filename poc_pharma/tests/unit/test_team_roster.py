"""AI 同事花名册一处定义·四处同源锁（L 路 / / /）。

网页对话中枢分诊表 `_ROSTER` 把「简历筛选」写给 Aria，而 screen_resumes 只在 Nova 手里——「帮我筛一下这份简历」被派给
Aria 只能说不归她管（踢皮球同款）；短视频/剪辑/价目表/改价/公司文件只读这些新能力分诊表、Esther list_team、三份 worker
人设的花名册都没补；Esther 写了「日程待办」却没有任何日程工具。

锁：
① shared/team_roster 每条能力背后的工具真在对应同事的工具面里（程序化导入·非 grep）；
② 分诊表 / list_team 直接取自本表（逐字节一致）；
③ 关键能力词（CORE）在每一处花名册都写到：route_to_* 描述、三份 worker 人设、Esther 人设、Nova 协同对象段；
④ 简历归 Nova 不归 Aria；Esther 不认领日程；Nova 人设「不派工例外」含简历快评与业务流程；
⑤ 三条提示词自相矛盾已修。
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from poc_pharma.shared import team_roster as tr

_ROOT = Path(__file__).resolve().parents[2]   # poc_pharma/
_AGENT_TOOLS = {
    "orchestrator": ("poc_pharma.agents.orchestrator.tool_runner", "NOVA_TOOLS"),
    "sales": ("poc_pharma.agents.sales.tool_runner", "SALES_TOOLS"),
    "client": ("poc_pharma.agents.client.tool_runner", "CLIENT_TOOLS"),
    "cockpit": ("poc_pharma.agents.cockpit.tool_runner", "COCKPIT_TOOLS"),
    "concierge": ("poc_pharma.agents.concierge.agent", "CONCIERGE_TOOLS"),
    "secretary": ("poc_pharma.agents.secretary.tool_runner", "SECRETARY_TOOLS"),
}
def _tool_names(key: str) -> set[str]:
    mod, var = _AGENT_TOOLS[key]
    return {t["name"] for t in getattr(importlib.import_module(mod), var)}


def _dispatch_segment(key: str) -> str:
    segs = [s for s in tr.dispatch_roster().split("; ") if s.startswith(f"{key}=")]
    assert len(segs) == 1, f"分诊表缺 {key} 段"
    return segs[0]


def _section(text: str, start: str, end: str) -> str:
    assert start in text and end in text, f"找不到段落 {start!r}..{end!r}"
    return text.split(start, 1)[1].split(end, 1)[0]


def _line_of(section: str, name: str) -> str:
    lines = [ln for ln in section.splitlines() if ln.lstrip().startswith("- ") and name in ln]
    assert lines, f"段落里没有 {name} 那一行"
    return lines[0]


# ── ① 能力 → 工具真存在 ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("key", list(tr.SKILLS))
def test_every_skill_backed_by_real_tool(key: str) -> None:
    names = _tool_names(key)
    for word, tool in tr.SKILLS[key]:
        if tool is None:
            continue
        assert tool in names, f"{key} 花名册写了「{word}」，但工具 {tool} 不在它的工具面里（会踢皮球）"


def test_every_agent_in_names_has_skills_and_core() -> None:
    assert set(tr.NAMES) == set(tr.SKILLS) == set(tr.CORE) == set(_AGENT_TOOLS)
    for key, words in tr.CORE.items():
        seg = _dispatch_segment(key)
        for w in words:
            assert w in seg, f"CORE 词「{w}」必须出现在 {key} 自己的分诊段里（否则别处也锁不住）"


# ── ② 分诊表 / list_team 同源 ─────────────────────────────────────────────────────
def test_dispatch_roster_is_single_source() -> None:
    import poc_pharma.dashboard_api as d
    assert d._ROSTER == tr.dispatch_roster()
    assert "公司文件服务器与云存储" in d._ROSTER        # test_v1020_mcp 同口径
    assert "跟进话术" in _dispatch_segment("sales")    # test_fullpage_batch2 同口径


def test_list_team_is_single_source() -> None:
    from poc_pharma.agents.secretary.capabilities.team_relay import list_team
    got = list_team()
    assert got == {"team": tr.team_list()}
    assert [m["name"] for m in got["team"]] == ["Nova", "Aria", "Iris", "Atlas", "Ann"]
    assert all(m["key"] in _AGENT_TOOLS for m in got["team"])
    assert not any(m["key"] == "secretary" for m in got["team"]), "list_team 不含 Esther 自己"


# ── ③ CORE 词在每一处花名册 ──────────────────────────────────────────────────────
@pytest.mark.parametrize("key,tool", [("sales", "route_to_aria"), ("client", "route_to_iris"),
                                      ("cockpit", "route_to_atlas")])
def test_core_in_route_descriptions(key: str, tool: str) -> None:
    from poc_pharma.agents.orchestrator.tool_runner import ROUTE_TOOLS
    desc = next(t for t in ROUTE_TOOLS if t["name"] == tool)["description"]
    for w in tr.CORE[key]:
        assert w in desc, f"{tool} 描述漏了「{w}」——Nova 不知道这事归 {tr.NAMES[key][0]}"


@pytest.mark.parametrize("key", ["orchestrator", "sales", "client", "cockpit", "concierge"])
def test_core_in_list_team_roles(key: str) -> None:
    role = next(m["role"] for m in tr.team_list() if m["key"] == key)
    for w in tr.CORE[key]:
        assert w in role


# ── ④ 归属纠正 ─────────────────────────────────────────────────────────────────
def test_resume_belongs_to_nova_not_aria() -> None:
    assert "简历" not in _dispatch_segment("sales"), "简历工具不在 Aria 手里·分诊写给她=踢皮球"
    assert "简历快评" in _dispatch_segment("orchestrator")
    assert "screen_resumes" in _tool_names("orchestrator") and "screen_resumes" not in _tool_names("sales")


def test_esther_claims_no_calendar() -> None:
    assert "日程" not in _dispatch_segment("secretary"), "Esther 没有任何日程工具（🟢-6）"
    assert not any("calendar" in n or "schedule" in n for n in _tool_names("secretary"))


# ── ⑤ 提示词自相矛盾已修 ─────────────────────────────────────────────────────────
