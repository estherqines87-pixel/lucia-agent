"""行业分身：教育/医美两套知识包皮可加载、system prompt 无跨行业泄漏、env 切换生效、药企默认零变化。价格红线正交：换行业
不碰价格逻辑（本测试不涉价）。
"""
from __future__ import annotations

from poc_pharma.jinnang.jinnang_loader import build_system_prompt, load_jinnang

_PHARMA_LEAK = ("处方药", "阿莫西林", "医药", "保健品", "GSP")


def test_default_is_generic_pharma_via_env(monkeypatch):
    """契约翻转：不配 env → 加载**通用**三层（新客户零药味）；药企（如本机演示集团）在 .env 显式钉 pharma 三件套。取代 的「默
    认=药企」旧契约。"""
    for k in ("JINNANG_UNIVERSAL", "JINNANG_INDUSTRY", "JINNANG_STORE", "SOUL_REMOTE_URL"):
        monkeypatch.delenv(k, raising=False)
    j = load_jinnang(agent_role="sales_role")
    assert j["_meta"]["industry"] == "generic_business"
    assert j["_meta"]["universal"] == "generic_base"
    monkeypatch.setenv("JINNANG_UNIVERSAL", "pharma_base")
    monkeypatch.setenv("JINNANG_INDUSTRY", "pharma_wholesale")
    monkeypatch.setenv("JINNANG_STORE", "demo_company")
    j2 = load_jinnang(agent_role="sales_role")
    assert j2["_meta"]["industry"] == "pharma_wholesale"
    assert j2["_meta"]["universal"] == "pharma_base"


def test_education_skin_loads_and_no_pharma_leak():
    j = load_jinnang(universal_name="edu_base", industry_name="edu_training", store_name="edu_demo")
    assert j["_meta"]["industry"] == "edu_training"
    prompt = build_system_prompt(j)
    assert prompt.strip()
    for bad in _PHARMA_LEAK:
        assert bad not in prompt, f"教育分身泄漏药企词：{bad}"
    # 教育红线应在（升学/保过类）
    assert "升学" in prompt or "保过" in prompt or "承诺" in prompt


def test_medaes_skin_loads_and_no_pharma_leak():
    j = load_jinnang(universal_name="medaes_base", industry_name="medaes_clinic", store_name="medaes_demo")
    assert j["_meta"]["industry"] == "medaes_clinic"
    prompt = build_system_prompt(j)
    assert prompt.strip()
    for bad in ("处方药", "阿莫西林", "GSP"):
        assert bad not in prompt, f"医美分身泄漏药企词：{bad}"
    # 医美红线应在（面诊/效果/资质类）
    assert "面诊" in prompt or "效果" in prompt or "资质" in prompt


def test_env_switches_industry(monkeypatch):
    """.env 配 JINNANG_INDUSTRY 等 → load_jinnang(默认参数) 自动跟随（6 Agent 一处切换）。"""
    monkeypatch.setenv("JINNANG_UNIVERSAL", "edu_base")
    monkeypatch.setenv("JINNANG_INDUSTRY", "edu_training")
    monkeypatch.setenv("JINNANG_STORE", "edu_demo")
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    j = load_jinnang()   # 全默认 → 从 env 解析
    assert j["_meta"]["industry"] == "edu_training"
    assert j["_meta"]["universal"] == "edu_base"


def test_compliance_notes_render():
    """行业 yaml 的 compliance.notes 会渲染进 system prompt（追加通道）。"""
    prompt = build_system_prompt({"compliance": {"notes": ["不承诺保过", "价格以官方为准"]}})
    assert "不承诺保过" in prompt and "价格以官方为准" in prompt


def test_industry_roles_no_pharma_leak(monkeypatch):
    """行业分身第4层(agent_role)也换皮：edu/医美 的 Aria/Iris/Atlas 不得自报药企身份。"""
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    monkeypatch.delenv("JINNANG_ROLE_PREFIX", raising=False)
    cases = [
        ("edu_base", "edu_training", "edu_demo"),
        ("medaes_base", "medaes_clinic", "medaes_demo"),
    ]
    for uni, ind, sto in cases:
        for role in ("sales_role", "client_role", "cockpit_role"):
            j = load_jinnang(universal_name=uni, industry_name=ind, store_name=sto, agent_role=role)
            prompt = build_system_prompt(j)
            for bad in ("处方药", "阿莫西林", "医药", "GSP", "保健品"):
                assert bad not in prompt, f"{ind}/{role} 角色层泄漏药企词：{bad}"
            # 用了行业专属角色文件（前缀派生生效）
            assert any(str(m).startswith("agent_role:") for m in j["_meta"]["layers_merged"])


def test_pharma_role_unchanged_no_prefix(monkeypatch):
    """药企行业（显式指定）不配前缀→仍加载原 sales_role（零变化），且带药企身份。
    默认行业=generic_business（空架子），药企 role 只在识别/指定医药行业时使用。"""
    monkeypatch.delenv("JINNANG_ROLE_PREFIX", raising=False)
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    j = load_jinnang(universal_name="pharma_base", industry_name="pharma_wholesale",
                     store_name="demo_company", agent_role="sales_role")
    assert "agent_role:sales_role" in j["_meta"]["layers_merged"]


def test_thinking_principles_present_all_industries():
    """U 型思考在三套行业都在（通用资产复用）。"""
    for u, i, s in [("pharma_base", "pharma_wholesale", "demo_company"),
                    ("edu_base", "edu_training", "edu_demo"),
                    ("medaes_base", "medaes_clinic", "medaes_demo")]:
        j = load_jinnang(universal_name=u, industry_name=i, store_name=s)
        assert j.get("thinking_principles"), f"{i} 缺 thinking_principles"
