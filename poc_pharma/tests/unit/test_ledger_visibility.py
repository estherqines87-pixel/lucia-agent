"""台账蓝链恒空 + 假链接 + 可见性根治（测试实例实测抓获）。

三层病：①project/visit/rbac 三板子 APP_TOKEN/BOARD_URL import 时固化→容器先启动后建台账=恒空；
②模型拿到空链接又被「必带蓝链」逼出编造假链接（pharma.feishu.cn/base/project_progress 实测）；
③应用建的台账归应用所有，没分享→老板云文档看不到。本文件把三层全部钉死。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from poc_pharma.feishu import project_board, rbac_board, visit_board, workspace

_FEISHU_DIR = Path(project_board.__file__).parent


# ---------------- ① 结构锁：不许再出现 import 时固化 ----------------

def test_三板子无import时固化() -> None:
    """模块级 `APP_TOKEN = ` / `BOARD_URL = ` 赋值=固化病灶，静态扫描钉死不许回潮。"""
    offenders = []
    for name in ("project_board.py", "visit_board.py", "rbac_board.py"):
        src = (_FEISHU_DIR / name).read_text(encoding="utf-8")
        for i, line in enumerate(src.splitlines(), 1):
            if line.startswith("APP_TOKEN = ") or line.startswith("BOARD_URL = "):
                offenders.append(f"{name}:{i}: {line.strip()}")
    assert not offenders, "台账 token/URL 又被 import 时固化了(蓝链会恒空):\n" + "\n".join(offenders)


# ---------------- ② 现读：后建台账也能拿到真链接 ----------------

def test_建台账晚于import也能现读到真token(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_LEDGER_APP_TOKEN", "tokLATE123")
    monkeypatch.delenv("FEISHU_LEDGER_TENANT", raising=False)
    assert "tokLATE123" in project_board.board_url()
    assert "tokLATE123" in project_board._app_token()
    assert "tokLATE123" in visit_board._board_url()
    assert "tokLATE123" in rbac_board._app_token()


# ---------------- ③ 防幻觉：空链接给诚实文本，绝不留空 markdown 链 ----------------

def test_无台账时蓝链降级为诚实文本_不产生空链接(monkeypatch) -> None:
    monkeypatch.delenv("FEISHU_LEDGER_APP_TOKEN", raising=False)
    monkeypatch.setattr(workspace, "_ledger_token_from_redis", lambda: "")
    for link in (project_board._board_link(), visit_board._board_link()):
        assert "]()" not in link, "空 URL 拼进 markdown=诱发模型编造假链接"
        assert "暂不可用" in link


async def test_tool结果board_url空时明示不要编造(monkeypatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner

    async def _fake_list():
        return [{"项目": "测试项目", "负责人": "Aria", "状态": "进行中",
                 "进度": "30%", "最新动态": "推进中", "更新时间": ""}]

    monkeypatch.setattr(project_board, "list_board", _fake_list)
    monkeypatch.setattr(project_board, "board_url", lambda: "")
    r = await tool_runner.run_project_tool("list_project_progress", {})
    assert "编造" in str(r.get("board_url", "")), "空链接必须显式告诉模型别编"


# ---------------- ④ 可见性分享：未接飞书如实 skip、绝不抛 ----------------

async def test_share_未接飞书_如实skip(monkeypatch) -> None:
    from poc_pharma.shared import feishu_provision as fp

    async def _no_base():
        return ""

    monkeypatch.setattr(fp, "ensure_ledger_base", _no_base)
    r = await fp.share_ledger_base()
    assert r["link_share"] is False and r["boss_shared"] is False
    assert "未接飞书" in str(r["reason"])


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
