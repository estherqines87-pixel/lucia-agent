"""U型思考「理解准则」注入所有 Agent（universal 层）。

让 5 个 Agent 都像人一样领会碎片化/口语/错别字/简写的真实意图（软行为引导）；
价格红线/数据真实仍由 compliance_rules + 代码强制兜底，绝不被这层软引导稀释。
"""

from __future__ import annotations

# 默认知识包包已从医药翻转为通用——本文件测的是【医药皮】的内容，显式钉医药三件套，不再依赖默认（CI 无 .env 时默认=通用
# 会假红）。
import pytest as _pytest

from poc_pharma.jinnang.jinnang_loader import load_jinnang


@_pytest.fixture(autouse=True)
def _pin_pharma_packs(monkeypatch):
    monkeypatch.setenv("JINNANG_UNIVERSAL", "pharma_base")
    monkeypatch.setenv("JINNANG_INDUSTRY", "pharma_wholesale")
    monkeypatch.setenv("JINNANG_STORE", "demo_company")
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)


# concierge 无独立 role 文件（走 universal），其余 4 个有 role；None=纯 universal
_ROLES = ["sales_role", "client_role", "cockpit_role", "orchestrator_role", None]


def test_理解准则与价格红线铁律并存_互不覆盖() -> None:
    j = load_jinnang()
    assert j.get("thinking_principles"), "universal 应有 thinking_principles"
    assert j.get("compliance_rules"), "价格红线 compliance_rules 必须仍在"
