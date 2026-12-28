"""行为锁（借鉴）：mypy 渐进闸 / 端点 Pydantic 化首批 /上下文注入六条硬约束入规范。"""
from __future__ import annotations

import pathlib

_REPO = pathlib.Path(__file__).resolve().parents[3]
_ROOT = _REPO / "poc_pharma"


def test_j1_pydantic首批_四模型存在() -> None:
    from poc_pharma import dashboard_api as da

    for m in ("SetFlagBody", "ApprovalDecideBody", "CdkRedeemBody", "FeedbackBody"):
        cls = getattr(da, m)
        assert cls.model_config.get("extra") == "ignore", f"{m} 须容忍旧前端多传字段"


def test_j1_默认值与旧dict口径一致() -> None:
    from poc_pharma import dashboard_api as da

    assert da.SetFlagBody().name == "" and da.SetFlagBody().on is False
    assert da.ApprovalDecideBody().ticket == 0 and da.ApprovalDecideBody().action == ""
    assert da.CdkRedeemBody().code == "" and da.FeedbackBody().text == ""
    # 清除语义仍可表达：on 显式 null
    assert da.SetFlagBody(on=None).on is None
    # 宽收：ticket 传字符串数字不拒（沿用端点内 int() 收窄）
    assert da.ApprovalDecideBody(ticket="32").ticket == "32"


def test_j1_端点签名已挂模型_源码锁() -> None:
    src = (_ROOT / "dashboard_api.py").read_text()
    for sig in ("body: SetFlagBody", "body: ApprovalDecideBody",
                "body: CdkRedeemBody", "body: FeedbackBody"):
        assert sig in src, f"端点未挂模型: {sig}"


def test_j2_mypy闸名单续行不断() -> None:
    """合并：两路各往名单末尾加一行，合并后前一行丢了续行符——后面的文件静默不进 mypy（shell 还把它当命令执行、只报一句
    Permission denied、脚本照样 0 退出）。名单里相邻两行 .py，前一行必须以「 \\」结尾。"""
    lines = (_REPO / "scripts" / "typecheck_gradual.sh").read_text().splitlines()
    import re as _re
    py = _re.compile(r"^\s+\S+\.py(\s+\\)?$")
    for a, b in zip(lines, lines[1:]):
        if py.match(a) and py.match(b):
            assert a.rstrip().endswith("\\"), f"mypy 闸名单断行：{a.strip()!r} 后面的文件不会被检查"
