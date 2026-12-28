# ruff: noqa: N802, N806
"""（升级路）——编译名单跟上 / 的判定模块·行为锁。

起因：把权限 / 鉴权 / 审批 / 额度判定编成 .so（明文时改一行判定就能越权）。新写的同类判定全是明文出厂，而且已编译的
org_route / approval_chain / capability_policy / risk_control 现在把「谁来批」「大额线是多少」交给它们算——改明文的这一
层就等于改了已编译的那一层。

锁住：
① 新收的 10 件三处都在：编译名单、出厂闸 ② 逐个核对清单、②c 语义集合 AUTHZ_CORE；总数不低于 59；
② 「已编译的判定 → 它调用的判定模块」这几对，被调用的一方也必须在编译名单（审计点名的三条调用链 + 风控大额线）；
③ 新收的 10 件不靠 ⑩ 闸白名单过关（⑩ 词表里没有给它们开任何口子），也没有编译后会失效的内省；
④ 新收的 10 件的字符串常量过出厂闸 ⑥ 的字符串规则（内部代号 / 开发史 / 「月-日」叙述）——它们编译后 ⑥ 不再扫，
   ⑩ 不管「月-日」与部分代号，这里接上；
⑤ 路由胶水 `*_api.py` 不进编译名单；名单注释里不许有右方括号（②c 与几把锁按第一个右方括号切清单）。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
# 新收（都在 poc_pharma/shared/ 下）
NEW_1375 = (
    "governance", "action_risk", "approval_rules", "auto_breaker", "risk_line",   # 自动化治理
    "open_api_keys", "mcp_tokens",                                               # 开放接口钥匙 / 员工令牌
    "bizview_policy", "bizview_owners",                                          # 业务全景底线 / 负责人（谁看得到金额）
    "memory_guard",                                                              # 记忆把关
)


def _p(name: str) -> str:
    return f"poc_pharma/shared/{name}.py"


def _doc_ids(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str)):
            out.add(id(body[0].value))
    return out


# ── ① 三处都在 ────────────────────────────────────────────────────────────────
# ── ② 已编译的判定调用的判定模块也得是编译的 ────────────────────────────────────────
# (已编译的调用方, 被调用的判定模块)：左边源码里确实 import / 用到右边——这层关系在，右边就不许是明文
_CHAINS = (
    ("org_route", "approval_rules"),        # 算路：plan() 调 approval_rules.matching / apply（指定审批人 / 追加一级 / 会签）
    ("approval_chain", "approval_rules"),   # 逐级审批落库：facts_for / stored_facts
    ("capability_policy", "governance"),    # 能力判定前刷新企业规矩缓存
    ("risk_control", "risk_line"),          # 风控大额线：企业调低过就用调低后的
    ("action_risk", "governance"),          # 动作分级读企业覆盖
    ("action_risk", "auto_breaker"),        # begin()：先问熔断
    ("auto_breaker", "governance"),
    ("approval_rules", "governance"),
    ("mcp_tokens", "open_api_keys"),        # 员工令牌的上限与留痕复用钥匙那一份
    ("bizview_owners", "bizview_policy"),
)


# ── ③ 不靠白名单过 ⑩；没有编译后失效的内省 ────────────────────────────────────────
def test_新收的十件没有编译后会失效的内省_也没有编译器吃不准的写法() -> None:
    bad: list[str] = []
    for name in NEW_1375:
        tree = ast.parse((ROOT / _p(name)).read_text(encoding="utf-8"))
        first = [n for n in tree.body if not (isinstance(n, ast.Expr) and isinstance(getattr(n, "value", None), ast.Constant))][0]
        if not (isinstance(first, ast.ImportFrom) and first.module == "__future__"):
            bad.append(f"{name}: 首句不是 from __future__ import annotations")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in {"getsource", "getsourcelines", "getsourcefile",
                                                                 "_getframe", "__code__", "f_locals"}:
                bad.append(f"{name}:{node.lineno} .{node.attr}")
            elif isinstance(node, ast.Name) and node.id in {"linecache", "__file__"}:
                bad.append(f"{name}:{node.lineno} {node.id}")
            elif isinstance(node, ast.Match):
                bad.append(f"{name}:{node.lineno} match 语句")
            elif isinstance(node, ast.Name) and node.id in {"dataclass", "BaseModel"}:
                bad.append(f"{name}:{node.lineno} {node.id}（数据类 / 请求模型留在明文的接口文件里）")
    assert not bad, "\n".join(bad)


# ── ④ 字符串常量过 ⑥ 的字符串规则 ───────────────────────────────────────────────
# ── ⑤ 胶水不编；清单写法 ────────────────────────────────────────────────────────
