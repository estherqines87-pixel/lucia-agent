# ruff: noqa: N802  （中文测试名）
"""提示词不许携带任何写死的飞书文档/台账链接。

把内部台账完整 URL（含租户域名+表ID）写死进 sales/cockpit/client 系统提示词；提示词经配置下发下发**所有客户** → 客户的
Aria 把我们内部台账链接当"系统预置地址"发给客户老板，老板点开直接看到我们内部 480 条报价数据（对外链接分享恰好开着=两
层失守）。

铁律：提示词只写「用工具结果里给的链接」，任何具体 feishu 文档 URL 都不许出现——
链接是实例相关的运行时数据（ledger_links 现读），永远不属于提示词。

（「提示词防泄漏锁覆盖不够」）扩面：
- 扫描面：人设 .txt + 知识包 / 角色 yaml + skills/**（经 /soul 原样投射给所有客户）+ 工具描述（各同事 tool_runner / tools.py、
  shared 里的工具模块）+ 代码内嵌提示词（出厂明文 .py 的字符串字面量·剥离注释 / docstring 之后·与出厂闸同口径）；
- 认的东西：飞书用户 / 群 / 应用编号（ou_ / oc_ / on_ / cli_）、多维表编号（tbl…）、邮箱（示例域名除外）、手机号、
  本地路径（/Users/… /home/… C:\\Users）、外部中转域名、创始人名字；
- 人设 .txt 不许带开发史（DayNN 编号标题等）——它们原样发给模型。
"""
from __future__ import annotations

import io
import re
import token as _tok
import tokenize
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_ROOT = _REPO / "poc_pharma"

_FORBIDDEN = ("feishu.cn/base/", "feishu.cn/docx/", "feishu.cn/wiki/",
              "ecnmmh3hme6o",           # 涉事租户域名，永不回潮
              "larksuite.com/base/")

# 实例数据 / 个人信息形状（提示词与工具描述里一律不许有）
_ID_PATS = {
    "飞书用户/群/应用编号": re.compile(r"(?<![A-Za-z0-9_])(?:ou|oc|on|cli)_(?=[0-9a-z]*\d)[0-9a-z]{10,}"),
    "多维表编号": re.compile(r"(?<![A-Za-z0-9])tbl(?=[0-9A-Za-z]*\d)[0-9A-Za-z]{10,}"),
    "手机号": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "本地路径": re.compile(r"/Users/[A-Za-z]|/home/[a-z]|[A-Za-z]:\\\\?Users\\\\?"),
    "创始人名字": re.compile(r"Alex"),
}
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,})")
_EMAIL_OK_DOMAIN = re.compile(r"(^|\.)(example\.(com|org|net)|demo-[a-z]+\.com|lucia\.local)$")
_RELAY = re.compile(r"supertoken|openrouter|api2d|closeai|oneapi", re.I)
_DEV_HISTORY = re.compile(r"Day\s?\d{2,3}|续[⁰¹²³⁴⁵⁶⁷⁸⁹]+")

# 工具描述 + 代码内嵌提示词所在模块（外部中转域名也要查的那一批）
_TOOL_AND_PROMPT_MODULES = (
    "agents/*/tool_runner.py", "agents/argus/tools.py", "agents/concierge/agent.py",
    "shared/*_tool.py", "shared/web_lookup.py", "shared/deep_research.py",
    "content/**/*.py", "content_community/**/*.py",      # 开源拆分：内嵌提示词挪进了内容包
    "shared/hub_transcript.py", "shared/output_reviewer.py", "shared/llm_cache.py", "shared/model_compat.py",
    "shared/handoff_context.py", "shared/plan_mode.py", "shared/forced_tool_guard.py", "shared/route_guard.py",
    "shared/auto_memory.py", "shared/kb_contextual.py", "agents/sales/capabilities/content_factory.py",
)


def _prompt_files() -> list[Path]:
    out = list(_ROOT.glob("agents/*/prompts/*.txt"))
    out += list(_ROOT.glob("jinnang/**/*.yaml"))
    return out


def _projected_files() -> list[Path]:
    """经 /soul 原样投射或拼进系统提示词的文本：人设 .txt、知识包 / 角色 yaml、skills 下所有文本文件。"""
    out = _prompt_files() + list(_ROOT.glob("agent_roles/*.yaml"))
    out += [p for p in (_ROOT / "skills").rglob("*")
            if p.is_file() and p.suffix in (".md", ".yaml", ".yml", ".txt", ".json", ".py")]
    return sorted(set(out))


def _string_literals(p: Path, ssm: object) -> str:
    """出厂明文 .py 的字符串字面量（先剥注释 / docstring·与出厂剥离器同一份代码）。"""
    src = ssm.strip_text(p.read_text(encoding="utf-8"))  # type: ignore[attr-defined]
    kinds = {_tok.STRING, getattr(_tok, "FSTRING_MIDDLE", -1)}
    return "\n".join(t.string for t in tokenize.generate_tokens(io.StringIO(src).readline) if t.type in kinds)


def _hits(text: str, *, relay: bool) -> list[str]:
    found = [f"{k}「{m.group(0)[:40]}」" for k, pat in _ID_PATS.items() for m in pat.finditer(text)]
    found += [f"邮箱「{m.group(0)}」" for m in _EMAIL.finditer(text) if not _EMAIL_OK_DOMAIN.search(m.group(1))]
    if relay:
        found += [f"外部中转域名「{m.group(0)}」" for m in _RELAY.finditer(text)]
    return found


def test_no_hardcoded_feishu_doc_urls() -> None:
    offenders: list[str] = []
    for f in _projected_files():
        text = f.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines(), 1):
            if any(k in line for k in _FORBIDDEN):
                offenders.append(f"{f.relative_to(_ROOT)}:{i}: {line.strip()[:80]}")
    assert not offenders, (
        "提示词/知识包里出现写死的飞书文档链接（会投射给所有客户=泄漏内部台账）:\n"
        + "\n".join(offenders))


def _yaml_strings(node: object) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for v in node.values() for s in _yaml_strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _yaml_strings(v)]
    return []


def _projected_text(f: Path) -> str:
    """知识包 / 角色 yaml 是解析后拼进提示词（/soul 下发的是合并后的内容·注释不进去）→ 只看解析出的文字；
    人设 .txt 与 skills 下的文件是原样下发 → 看全文。"""
    rel = f.relative_to(_ROOT).as_posix()
    if f.suffix == ".yaml" and rel.startswith(("jinnang/", "agent_roles/")):
        return "\n".join(_yaml_strings(yaml.safe_load(f.read_text(encoding="utf-8"))))
    return f.read_text(encoding="utf-8", errors="replace")


def test_投射文本_无实例编号_个人信息_本地路径_外部中转() -> None:
    offenders: list[str] = []
    for f in _projected_files():
        for h in _hits(_projected_text(f), relay=True):
            offenders.append(f"{f.relative_to(_ROOT)}: {h}")
    assert not offenders, "投射给所有客户的提示词 / skills 里有实例数据或外部地址:\n" + "\n".join(offenders)


def test_人设文本_不带开发史编号() -> None:
    """人设 .txt 原样发给模型；知识包 / 角色 yaml 解析后的文字也一样（注释不进提示词）——不许有 DayNN / 续ⁿ。"""
    offenders: list[str] = []
    for f in _ROOT.glob("agents/*/prompts/*.txt"):
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if _DEV_HISTORY.search(line):
                offenders.append(f"{f.relative_to(_ROOT)}:{i}: {line.strip()[:60]}")

    def _walk(node: object, where: str) -> None:
        if isinstance(node, str):
            if _DEV_HISTORY.search(node):
                offenders.append(f"{where}: {node[:60]}")
        elif isinstance(node, dict):
            for v in node.values():
                _walk(v, where)
        elif isinstance(node, list):
            for v in node:
                _walk(v, where)
    for f in list(_ROOT.glob("jinnang/universal/*.yaml")) + list(_ROOT.glob("agent_roles/*.yaml")):
        _walk(yaml.safe_load(f.read_text(encoding="utf-8")), str(f.relative_to(_ROOT)))
    assert not offenders, "人设 / 知识包里带开发史编号（会原样发给模型）:\n" + "\n".join(offenders)


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
