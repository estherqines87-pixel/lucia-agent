"""D5-10 文字核对。

R3：对外一律叫「凭证草稿」，不说「记账」——凭证功能的客户可见文字（能力说明 / 工具显示名 / 给同事的工具说明与回执 /
界面与开关说明 / 英马译文）里不再出现「记账」；全仓客户界面与后端发到界面的固定文字里，「记账」只许出现在核对过的名单里
（客户自己从会计软件导出的「记账流水」这种**文件类型名**——说的是客户的数据，不是我们做记账）。
R4：隐私政策第 7 条「中央保留最近问答节选、7 天」表述保留——政策 / 保存期限表 / 产品内合规说明 / 子处理方清单与代码默认值一致。
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"

# 核对过、保留的客户可见用法（说的是客户自己会计软件里的「记账流水」这种导出文件，不是我们的功能）
_ALLOWED = ("记账流水", "记账软件")


def _strip_comments_ts(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("//"))


def _left(text: str) -> str:
    for a in _ALLOWED:
        text = text.replace(a, "")
    return text


# ═══ R3 ═══
def test_凭证功能_后端发到界面与同事的文字不说记账() -> None:
    from poc_pharma.shared import capability_policy as cp
    from poc_pharma.shared import tool_labels, voucher_draft
    name, desc, tools = cp.GROUPS["voucher"]
    assert name == "凭证起草" and "凭证草稿" in desc and "不入账" in desc and "记账" not in desc
    assert tools == frozenset({"voucher_draft"})
    assert tool_labels.TOOL_LABELS["voucher_draft"] == "起草凭证草稿"
    code = "\n".join(ln.split("  # ")[0] for ln in inspect.getsource(voucher_draft).splitlines()[3:]
                     if not ln.lstrip().startswith("#"))
    strings = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', code))
    assert "记账" not in strings, "给同事的工具说明 / 回执里还有「记账」"
    assert "对用户说的时候一律叫「凭证草稿」" in strings and "没有入账，也没有写进任何会计软件" in strings


def test_凭证功能_界面文字不说记账_两壳同句() -> None:
    for f in ("VoucherDrafts.tsx", "ModuleDetail.tsx", "LiquidModules.tsx", "LiquidApp.tsx", "FeishuSetup.tsx",
              "LiquidFeishuSetup.tsx"):
        code = _strip_comments_ts((SRC / f).read_text(encoding="utf-8"))
        code = re.sub(r"//[^\n]*", "", code)
        assert "记账" not in _left(code), f
    want = "按规则把确认过的发票、对账配上的收款起草成凭证草稿，导出给会计软件导入；只出草稿不入账，永远不写进任何会计软件（老板和经理能用）"
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx", "LiquidApp.tsx"):
        assert want in (SRC / f).read_text(encoding="utf-8"), f                   # 两壳与开关表同一句
    for f in ("FeishuSetup.tsx", "LiquidFeishuSetup.tsx"):
        assert 't("，AI 自动写入记录")' in (SRC / f).read_text(encoding="utf-8"), f


def test_全仓客户界面与词典_记账只剩核对过的用法() -> None:
    bad: list[str] = []
    for p in sorted(SRC.rglob("*.ts*")):
        rel = p.relative_to(SRC).as_posix()
        text = p.read_text(encoding="utf-8")
        if rel.startswith("i18n_") or rel.startswith("locales/"):
            keys = re.findall(r'^\s+"((?:[^"\\]|\\.)+)":', text, re.M)
            bad += [f"{rel}: {k[:30]}" for k in keys if "记账" in _left(k)]
            continue
        code = re.sub(r"//[^\n]*", "", _strip_comments_ts(text))
        if "记账" in _left(code):
            bad.append(rel)
    assert not bad, bad


def test_后端发到界面的固定文字_记账只剩核对过的用法() -> None:
    from poc_pharma.shared import action_risk, exit_drill
    assert "记账" not in repr(exit_drill.RETAIN_WHY)
    assert exit_drill.RETAIN_WHY["points_ledger"] == "积分流水（计费凭据）"
    src = inspect.getsource(exit_drill)
    assert '"积分流水（计费凭据）"' in src and '"用量记录（对账用）"' in src
    assert '"动钱（付款 / 退款 / 开票 / 入账）"' in inspect.getsource(action_risk)


def test_凭证功能_英马译文不说记账式的叫法() -> None:
    for f, banned in (("i18n_en.ts", ("bookkeeping", "accounting voucher")), ("i18n_ms.ts", ("simpan kira", "baucar perakaunan"))):
        text = (SRC / f).read_text(encoding="utf-8")
        rows = [ln for ln in text.splitlines() if "凭证草稿" in ln.split('": "')[0] or "起草凭证" in ln.split('": "')[0]]
        assert len(rows) >= 4, f
        low = "\n".join(r.split('": "', 1)[1] for r in rows if '": "' in r).lower()
        for b in banned:
            assert b not in low, (f, b)
