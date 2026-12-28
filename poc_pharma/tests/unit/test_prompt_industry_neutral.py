"""人设提示词 / 通用知识包 / 工具描述 行业中性锁（L 路）。

五份对内人设 .txt 只改过品牌/链接，从未去药企——「医药健康流通企业」「医院/药店/诊所」「处方药」「发给药店老板看」共 48
行，经中央 /agent-prompt 投射给**所有客户**，与 generic 知识包「行业: 通用企业」拼在同一份 system prompt 里自相矛盾。
「去药企 0 残留」的出厂闸只扫镜像，而人设 .txt 在客户镜像里是剥掉的（① 闸要求不存在、⑨ 闸视为泄漏）→ 没有任何闸看得到
这一层。本锁在仓库侧补上（pre-push 全量 + CI 都跑）。

扫描面（全是送给模型的公共资产）：
- agents/*/prompts/*.txt（含 Ann 两份）
- 通用人设配置：jinnang/universal/generic_base.yaml、industry/generic_business.yaml、store/generic_demo.yaml、
  agent_roles/generic_*.yaml 与 orchestrator_role.yaml（只看 YAML 值，注释不进提示词）
- 六个 agent 的工具描述 + 参数说明（递归所有 description）
- 网页分诊花名册（shared/team_roster）与群分诊背景（judge_slots）行业分身（
pharma_*/medaes_*/edu_*/demo_company/product_knowledge 示例）不在扫描面——那是各行业自己的人设配置，行业能力=客户知识库
+ 行业包（「项目是什么」）。

词表=1.3.38 去药企词表（与 test_customer_delivery_clean 同源）+ 审计扩充的弱信号词。
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]   # poc_pharma/

_PHARMA_WORDS: tuple[str, ...] = (
    # 去药企词表（test_customer_delivery_clean._BANNED 同源）
    "处方药", "医药", "药企", "药房", "连锁药店", "执业药师", "医药代表", "GSP",
    "示例连锁药店B", "成都安康", "示例连锁药店J", "济世堂",
    # 审计词表扩充（医院/药店/诊所/硝苯地平/国药准字）+ 本批抓到的弱信号词
    "药店", "医院", "诊所", "硝苯地平", "国药准字", "阿莫西林", "维C银翘片", "示例药业H", "感冒灵",
    "OTC", "中药", "保健品", "保健功效", "批准文号", "适应症", "临床数据", "药品", "医疗诊断", "床位",
    "Pharma",
)

_AGENT_TOOLS = {
    "nova": ("poc_pharma.agents.orchestrator.tool_runner", "NOVA_TOOLS"),
    "aria": ("poc_pharma.agents.sales.tool_runner", "SALES_TOOLS"),
    "iris": ("poc_pharma.agents.client.tool_runner", "CLIENT_TOOLS"),
    "atlas": ("poc_pharma.agents.cockpit.tool_runner", "COCKPIT_TOOLS"),
    "concierge": ("poc_pharma.agents.concierge.agent", "CONCIERGE_TOOLS"),
    "secretary": ("poc_pharma.agents.secretary.tool_runner", "SECRETARY_TOOLS"),
}


def _prompt_files() -> list[Path]:
    return sorted(_ROOT.glob("agents/*/prompts/*.txt"))


def _hits_in_lines(label: str, lines: list[str]) -> list[str]:
    hits: list[str] = []
    for i, line in enumerate(lines, 1):
        for w in _PHARMA_WORDS:
            if w in line:
                hits.append(f"{label}:{i} 含「{w}」: {line.strip()[:70]}")
    return hits


def _descriptions(o: Any, path: str = "") -> list[tuple[str, str]]:
    """递归抓 schema 里所有 description（工具描述 + 参数说明 + 嵌套 items）。"""
    out: list[tuple[str, str]] = []
    if isinstance(o, dict):
        for k, v in o.items():
            if k == "description" and isinstance(v, str):
                out.append((path, v))
            else:
                out += _descriptions(v, f"{path}.{k}" if path else k)
    elif isinstance(o, list):
        for i, v in enumerate(o):
            out += _descriptions(v, f"{path}[{i}]")
    return out


def test_persona_prompts_industry_neutral() -> None:
    hits: list[str] = []
    for p in _prompt_files():
        text = p.read_text(encoding="utf-8", errors="replace")
        hits += _hits_in_lines(str(p.relative_to(_ROOT)), text.splitlines())
    assert not hits, (
        "人设提示词带行业词（经中央投射给所有客户=公共资产·行业味只能在行业分身知识包里）:\n" + "\n".join(hits))


def test_tool_descriptions_industry_neutral() -> None:
    hits: list[str] = []
    for who, (mod, var) in _AGENT_TOOLS.items():
        tools = getattr(importlib.import_module(mod), var)
        for t in tools:
            for where, desc in _descriptions(t):
                for w in _PHARMA_WORDS:
                    if w in desc:
                        hits.append(f"{who}.{t['name']}.{where} 含「{w}」: {desc[:60]}")
    assert not hits, "工具描述/参数说明带行业词（送模型的公共资产）:\n" + "\n".join(hits)


def test_roster_and_triage_industry_neutral() -> None:
    from poc_pharma.shared import judge_slots, team_roster

    texts = {"team_roster.dispatch_roster": team_roster.dispatch_roster(),
             "judge_slots._GROUP_CTX": judge_slots._GROUP_CTX,
             "judge_slots._ROLE_CRITERIA": json.dumps(judge_slots._ROLE_CRITERIA, ensure_ascii=False)}
    hits = [f"{k} 含「{w}」" for k, v in texts.items() for w in _PHARMA_WORDS if w in v]
    assert not hits, "\n".join(hits)
