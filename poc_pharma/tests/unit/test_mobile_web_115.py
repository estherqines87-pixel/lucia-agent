# ruff: noqa: N802
"""手机版：?m=1 入口 / 可添加到主屏幕（清单 + 图标）/ 复用现有接口与再验身 / 不用原生弹框 / 读不到如实说。"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


def test_复用现有接口_写操作走再验身_不用原生弹框() -> None:
    src = (SRC / "MobileApp.tsx").read_text(encoding="utf-8")
    for call in ("api.login(", "api.approvalsDecide(", "api.approvalsList(", "api.approvalsBox(", "api.salesOverview(",
                 "api.notifyCenter(", "bizApi.miniInbox("):
        assert call in src, call
    assert not re.search(r"(?<![\w.])(prompt|confirm|alert)\(", src)     # 原生弹框一个都没有
    assert "LoadFail" in src and "需要升级服务端" in src                    # 读不到三态
    assert "content_pub" in src                                            # 对外发布只能在电脑版预览里确认
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    assert re.search(r"approvalsDecide:[\s\S]{0,200}withReauth", api)


def test_手机版有业务全景与AI工作日志_1117() -> None:
    """手机版补新功能入口——「业务」页签 = 业务全景（含信息不一致提醒·员工只看自己负责的客户）；「数据」页签下老板 / 经理多一
    块 AI 工作日志；轻提示自己画，不用原生弹框。一键审批原来就在「审批」页签（后端规则同一套）。"""
    src = (SRC / "MobileApp.tsx").read_text(encoding="utf-8")
    assert '["biz", "业务"]' in src and '<BizView narrow notify={mNotify} />' in src
    assert '(me.role === "boss" || me.role === "manager") && <AiWorklogPanel narrow />' in src
    assert "function mNotify(" in src and not re.search(r"(?<![\w.])(prompt|confirm|alert)\(", src)
