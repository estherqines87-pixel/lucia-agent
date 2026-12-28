"""项目交付协同（方案）行为锁。

铁律：①SOP 模板七步齐全且全 manual（文档类交付物无本地凭据·留痕推进）；
②措辞只用我们自己的组件（项目进度台账/知识库）——绝不出现「乐享/项目资料库/事项」
等腾讯系组件名（照抄外来稿会让 AI 引用不存在的功能=幻觉）；
③三位的提示词各拿各的阶段；
④不承诺铁律三处都在（范围/排期/价格不替公司承诺）。
"""

from __future__ import annotations

from pathlib import Path

from poc_pharma.shared import flow_engine

_ROOT = Path(flow_engine.__file__).resolve().parent.parent
_TENCENT_WORDS = ("乐享", "项目资料库", "创建为事项")   # 外来稿组件名·我们没有这些功能


def test_模板七步齐全_全manual留痕():
    t = flow_engine.load_template("project_delivery")
    assert t and t["name"] == "项目交付协同"
    keys = [s["key"] for s in t["steps"]]
    assert keys == ["handover", "clarify", "plan", "execute", "sync", "accept", "retro"]
    assert all(s["check"] == "manual" for s in t["steps"])   # 文档类交付物无本地凭据
    assert all(s.get("sla_days") for s in t["steps"])        # 每步都有 SLA(巡检点名依据)


def test_模板在列表里_与新客户开发并排():
    names = {t["name"] for t in flow_engine.list_templates()}
    assert {"项目交付协同", "新客户开发"} <= names


def test_旧模板称呼已换英文名():
    t = flow_engine.load_template("new_customer")
    hints = " ".join(s.get("hint", "") for s in t["steps"])
    assert "小易" not in hints and "Iris" in hints
