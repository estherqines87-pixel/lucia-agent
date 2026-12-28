"""六路各自按「有就用、没有就降级」写、互不知情；合并后单测全绿不等于接得上。这里把合并时逐条对过的接口钉住：
① 开关：四路共加 5 个（D1 三个 / D2 一个 / D6 一个）+ D3 改一个出厂默认——界面两处、运行时表、对话里的叫法、升级提醒同一套；
② 自动动作：D3 自动催收与 D6 自动回执都登记在「对外消息」类（共用熔断上限）、各自模块里的动作名与登记表同字、界面名有英马译文；
③ 积分明细用途名：本机登记表与中央网关白名单同名同字，发布就绪核对的用途都在网关白名单里（D5）；
④ Iris / Esther 出口那一道（D6）取「本轮用户给的文字」只用入参原话——D1 / 分层记忆每轮追加到用户消息末尾的块不算用户给的；
⑤ 系统会话口径：D5 给员工 AI 工具接入加的会话号尾巴仍被认成机器会话（D1 的「想跳过流程」不记、自动记忆不学）；
⑥ 迁移：D1 0069、D3 顺延成 0070，编号连续；
⑦ D3 进「数据去向」的固定文字与退出演练里快照那一句有英马译文（合并时查出 D3 漏了六条）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

PKG = Path(__file__).resolve().parents[2]
ROOT = PKG.parent
FE = ROOT / "frontend" / "src"

D_FLAGS = ("FF_MEMORY_BIZ_PRACTICE", "FF_MEMORY_SKIP_WATCH", "FF_MEMORY_RULE_CONFLICT",
           "FF_BIZVIEW_STAFF_MONEY", "FF_UI_ERROR_REPORT")


def _dict(lang: str) -> str:
    return (FE / f"i18n_{lang}.ts").read_text(encoding="utf-8")


def _translated(text: str) -> bool:
    k = json.dumps(text, ensure_ascii=False) + ":"
    return k in _dict("en") and k in _dict("ms")


# ═══ ① 开关 ═══
def test_开关_界面两处与运行时表同一套_六路加的都在() -> None:
    from poc_pharma import sys_actions_api
    from poc_pharma.shared import runtime_flags, upgrade_notices
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    i = app.index("const FLAG_DEFS: Array<[string, string, string]> = [")
    keys = re.findall(r'\["(FF_[A-Z0-9_]+)"', app[i:app.index("]];", i) + 1])
    assert len(keys) == len(set(keys)) == 42                       # W8 AI 买家前台
    for shell in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        got = re.findall(r'toggleFlag\("(FF_[A-Z0-9_]+)"', (FE / shell).read_text(encoding="utf-8"))
        assert len(got) == len(set(got)) and set(got) == set(keys), shell
    cn = {flag: name for name, flag in sys_actions_api.FLAG_NAMES.items()}     # 对话里的叫法（界面名）→ 开关
    for f in D_FLAGS:
        assert f in keys and f in runtime_flags.TOGGLEABLE and f in runtime_flags._DEFAULT_ON and f in cn, f
    noticed = {row[0]: row[1] for row in upgrade_notices.NEW_DEFAULTS_1375}
    for f in (*D_FLAGS, "FF_DUNNING_AUTO_SEND"):                   # 本版新出厂开的：升级提醒里用界面名告诉老板
        assert f in runtime_flags._DEFAULT_ON and noticed.get(f) == cn[f], f
    assert len(runtime_flags.TOGGLEABLE) == len(set(runtime_flags.TOGGLEABLE))
    assert len(runtime_flags._DEFAULT_ON) == len(set(runtime_flags._DEFAULT_ON))


# ═══ ② 自动动作 ═══
def test_自动催收与自动回执_同在对外消息类_动作名与登记表同字_界面名有译文() -> None:
    from poc_pharma.channels import email_receipt
    from poc_pharma.shared import action_risk, insights_dunning
    assert insights_dunning.AUTO_ACTION == "dunning_auto_send" and email_receipt.ACTION_KEY == "email_auto_receipt"
    for key in (insights_dunning.AUTO_ACTION, email_receipt.ACTION_KEY):
        assert action_risk.known(key) and action_risk.category_of(key) == "external_msg", key
        assert action_risk.adjustable(key), key                    # 企业可以调严成「一键审批」＝不再自动发
    miss = [v[0] for v in action_risk._R.values() if not _translated(v[0])]
    assert not miss, f"自动化分级页的动作名缺英 / 马译文：{miss}"


def test_两路发信都走同一个邮箱出口_催收的就绪判定仍在() -> None:
    from poc_pharma.channels import email_api, email_box
    assert callable(email_api.runnable) and callable(email_box.send)
    dun = (PKG / "shared/insights_dunning.py").read_text(encoding="utf-8")
    rec = (PKG / "channels/email_receipt.py").read_text(encoding="utf-8")
    assert "email_api.runnable()" in dun and "email_box" in dun and "await email_box.send(msg)" in rec
    assert "action_risk.begin(" in dun and "action_risk.begin(" in rec


# ═══ ④ Iris / Esther 出口 ═══
def test_没查工具就报数那一道_本轮用户给的文字只取入参原话_每轮追加的块不算() -> None:
    from poc_pharma.shared import forced_tool_guard as g
    from poc_pharma.shared.handoff_context import PACK_HEAD
    for rel in ("agents/client/agent.py", "agents/secretary/agent.py"):
        src = (PKG / rel).read_text(encoding="utf-8")
        assert "_sys, messages = turn_request(cached_system(self.system_prompt), messages)" in src, rel
        assert "given=forced_tool_guard.given_text(message, content_blocks))" in src, rel      # 不是 messages（那里带追加块）
        assert src.index("turn_request(cached_system") < src.index("forced_tool_guard.given_text("), rel
    given = g.given_text("把正常价改成 50", [{"type": "text", "text": f"备注 8 折\n{PACK_HEAD}\n上次报过 999"},
                                        {"type": "image", "source": {}}])
    assert "50" in given and "8 折" in given and "999" not in given          # 前情里的数字不算本轮给的


# ═══ ⑤ 系统会话口径 ═══
def test_员工AI工具接入的会话号尾巴_仍是机器会话_想跳过流程不记() -> None:
    from poc_pharma.shared import colleague_habits, open_api_keys, usage_tracker
    cid = open_api_keys.chat_id_for(7, 20, "abcdefghijkl", "c1", via="mcp")
    assert cid.endswith(open_api_keys.MCP_CHAT_TAIL) and open_api_keys.MCP_CHAT_TAIL == usage_tracker._MCP_CHAT_TAIL
    assert ":sys:api" in cid and colleague_habits.machine_session(cid)
    assert colleague_habits.machine_session(open_api_keys.chat_id_for(7, 20, "abcdefghijkl", "c1"))
    mg = (PKG / "shared/memory_guard.py").read_text(encoding="utf-8")
    assert "colleague_habits.machine_session(chat_id)" in mg       # D1 的监控钩子按同一个判定排除


# ═══ ⑥ 迁移 ═══
def test_迁移编号_D1占0069_D3顺延0070_连续() -> None:
    names = sorted(p.name for p in (PKG / "db/migrations").glob("[0-9][0-9][0-9][0-9]_*.sql"))
    nums = [int(n[:4]) for n in names]
    assert "0069_memory_guard.sql" in names and "0070_data_snapshot_erasures.sql" in names
    assert nums[-1] == 70 and len(set(nums)) == len(nums)
    assert nums[nums.index(61):] == list(range(61, 71))
    schema = (PKG / "db/schema.sql").read_text(encoding="utf-8")
    assert schema.index("CREATE TABLE IF NOT EXISTS biz_practice_inbox") < schema.index(
        "CREATE TABLE IF NOT EXISTS data_snapshot_erasures")
    assert not re.search(r"^={7}$", schema, re.M) and "<<<<<<<" not in schema


# ═══ ⑦ 译文 ═══
def test_数据去向与退出演练里合并后补的固定文字_英马都有() -> None:
    from poc_pharma.shared import argus_egress, exit_drill
    texts = [argus_egress.PROTECTIONS[k] for k in (
        "dunning_confirm", "dunning_auto", "pay_min", "image_no_price", "image_key_gate", "ui_error_only",
        "email_receipt_fixed")]
    for d in argus_egress.DESTS:
        if d["key"] in ("dunning", "email", "pay", "ai_image"):
            texts += [d["name"], *d.get("categories", []), d.get("note", "")]
    texts.append(exit_drill.RETAIN_WHY["data_snapshots"])
    miss = [t for t in texts if t and not _translated(t)]
    assert not miss, miss
    assert "到期前不许删" not in exit_drill.RETAIN_WHY["data_snapshots"]      # D3 起：只有老板能删、删必留记录
    keys = [d["key"] for d in argus_egress.DESTS]
    assert len(keys) == len(set(keys)) and len(argus_egress.PROTECTIONS) >= 7
