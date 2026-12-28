"""根因：界面串词典缺译时 t()/td() 会临时请 AI 翻译——AI 不可用（余额不足）就一直停在中文。修法=词典补全（不靠 AI）+ 带占
位的句型（数字/名字原样代入）。这里锁住：
① 2.0 界面里每个 t("中文") 都有英文和马来语译文（新功能不能再带着缺译上线）；
② 句型机制在 td() 送 AI 之前生效；③ 金额「万」与秘书英文名这类只照顾英文、漏了马来语的分支不再回来。"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
# 含汉字或中文标点（只有？这类标点的拼接片段也要有译文——马来语删除确认框就是漏在这里）
T_CALL = re.compile(r'(?<![\w.])t\("((?:[^"\\]|\\.)*[一-鿿\u3000-\u303f\uff00-\uffef](?:[^"\\]|\\.)*)"\)')


def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (SRC / name).read_text(encoding="utf-8")):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def test_句型机制在送AI之前生效() -> None:
    s = (SRC / "i18n.ts").read_text(encoding="utf-8")
    assert "export function tf(" in s
    i_pat, i_queue = s.index("const pt = _byPattern(s); if (pt !== null) return pt;"), s.index("_pending.add(key)")
    assert i_pat < i_queue
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for k in ("审批单 #{n} 待您批复", "{n} 张审批单超过一天未处理", "已收录 {n} 个资料片段", "{n} 人", "（{x} 提交）"):
        assert k in en and k in ms, k


def test_只照顾英文漏了马来语的分支已修() -> None:
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert 'if (getLang() !== "zh") return v >= 1000' in app                        # 金额：马来语原来显示「万」
    # 两壳的金额缩写规矩原样搬进 money.fmtMoney（符号跟企业本币），两壳只剩一行调用
    money = (SRC / "money.ts").read_text(encoding="utf-8")
    assert 'if (getLang() !== "zh") {                       // 英文 / 马来语等：万 → K / M' in money
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        s = (SRC / f).read_text(encoding="utf-8")
        assert "const wan = (n: any) => fmtMoney(n);" in s
        assert 'mi: "Esther" };   // 秘书已改名 Esther' in s and 'mi: "Mia"' not in s
    chat = (SRC / "LiquidChat.tsx").read_text(encoding="utf-8")
    assert '{getLang() === "zh" ? "，" : ", "}' in chat


def test_同事选择菜单_宽度随内容_三语不折行() -> None:
    chat = (SRC / "LiquidChat.tsx").read_text(encoding="utf-8")
    i = chat.index("const agentDrop = (bottom: number) => agentMenu && (")
    seg = chat[i:i + 2200]
    assert 'minWidth: 220, width: "max-content", maxWidth: "min(420px, 92vw)"' in seg   # 原固定 200：Esther 行折行、「在线」挤成两行
    assert "width: 200," not in seg
    assert seg.count('whiteSpace: "nowrap"') >= 3


# ---------- 后端发到界面上的固定文字（第二步：AI 临时翻译不可用时全停在中文） ----------
BACK = Path(__file__).resolve().parents[2]


def _py_dict_values(path: Path, var: str) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        tgt = node.target if isinstance(node, ast.AnnAssign) else (node.targets[0] if isinstance(node, ast.Assign) else None)
        if isinstance(tgt, ast.Name) and tgt.id == var and isinstance(node.value, ast.Dict):
            return [v.value for v in node.value.values if isinstance(v, ast.Constant) and isinstance(v.value, str)]
    raise AssertionError(f"{path.name} 里没找到 {var}")


def _cjk(s: str) -> bool:
    return any("一" <= c <= "鿿" for c in s)


def test_后端固定标签都有英文和马来语() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    labels: list[str] = []
    # 能力目录 47 个能力名（表从 dashboard_api 搬到 shared/tool_labels·dashboard_api 原名照旧从那里取）
    labels += _py_dict_values(BACK / "shared" / "tool_labels.py", "TOOL_LABELS")
    labels += _py_dict_values(BACK / "shared" / "tool_labels.py", "PROGRESS_EXTRA_LABELS")   # 对话进度专用的几项
    # 素材库接口的报错文案经 td(e.detail) 直出界面——MSG 表整表要有译文
    labels += _py_dict_values(BACK / "media_library_api.py", "MSG")
    # 成本与用量·后台任务（name/schedule/note）
    tree = ast.parse((BACK / "dashboard_api.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            ks = [k.value for k in node.keys if isinstance(k, ast.Constant)]
            if "schedule" in ks and "name" in ks:
                labels += [v.value for k, v in zip(node.keys, node.values)
                           if isinstance(k, ast.Constant) and k.value in ("name", "schedule", "note")
                           and isinstance(v, ast.Constant) and isinstance(v.value, str)]
    labels = [s for s in labels if _cjk(s)]
    assert len(labels) > 50
    miss = [s for s in labels if s not in en or s not in ms]
    assert not miss, "后端固定标签缺译：\n" + "\n".join(miss[:30])


def test_常见后端句子有句型() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for k in ("{n} 个品类不在价格红线内，看一眼要不要加", "已停滞 {n} 天", "{x}刚完成{y}，已按流程记录。",
              "客户『{x}』的{y}流程停在第 {n} 步「{z}」已 {d} 天没动，要不要让对口同事跟进一下？",
              "批发价 {x} 低于出厂价 {y}（亏本）", "积分余额剩 {x}", "Lucia 桌面端（{x}）", "微信（iOS）"):
        assert k in en and k in ms, k
    s = (SRC / "i18n.ts").read_text(encoding="utf-8")
    assert "_quiet(m[i + 1])" in s                                     # 代入的流程名/步骤名一并译
    assert "const v2 = td(v); if (_CJK.test(v2)) wait = true; return v2;" in s   # 词典没有的名字单独送翻译管道
    assert "if (wait) return r;" in s                                  # 等翻译的不进缓存（译好重渲染时重新代入）
    assert "if (s.length > 120) return (s.length <= 400 && _byPattern(s)) || s;" in s   # 长句也认句型


def test_译文里没有乱码字母() -> None:
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        s = (SRC / name).read_text(encoding="utf-8")
        for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', s):
            v = json.loads(m.group(2))
            assert not re.search(r"[Ͱ-ϿЀ-ӿ]", v), (name, v)   # 曾有「Kangtai Liansuо」带西里尔字母


# ---------- （前端）：新面板不只 t("…") 字面量 ----------原锁只认 t("中文")；组织 / 审批 / 安全值守这批新面板大量走
# link("…") / run(fn, "…") / t(变量) / t(条件 ? "…" : "…") /常量表（状态名、变更记录事件名）——这些串缺译时 AI 一不可用
# 就停在中文。这里改成：这些文件里注释以外的每一个带汉字的双引号串都要有英文和马来语译文（演示数据也算：英文态人名也要
# 拼音）。新面板加进 NEW_PANELS。
NEW_PANELS = ("OrgPanel.tsx", "CapabilityPanel.tsx", "QuotaPanel.tsx", "DelegationPanel.tsx", "AdminPanel.tsx",
              "ApprovalBoxes.tsx", "TeamPage.tsx", "ArgusPage.tsx", "ComputeRuns.tsx", "ColleagueHabits.tsx",
              "UploadVault.tsx", "OutputFile.tsx", "KbContextNote.tsx", "orgPhase4.ts", "panelState.tsx",
              "chatAttach.tsx", "CommunityCost.tsx",
              # （助手与自动化 / 手机版）
              "BizHub.tsx", "AssistantsPanel.tsx", "bizKit.tsx", "FaceMeetingPanel.tsx", "InquiryPanel.tsx", "TriggersPanel.tsx", "MiniAppsPanel.tsx", "IssuesPanel.tsx", "BookingPanel.tsx", "ProspectsPanel.tsx", "MobileApp.tsx",
              # 渠道与数据接入
              "ChannelCredsConnect.tsx", "DataHub.tsx", "EmailInbox.tsx", "SmsPanel.tsx", "EcomOrders.tsx", "ReconPanel.tsx", "EcomKefu.tsx",
              "DocExtractPanel.tsx", "SpeakButton.tsx", "CloudVisionEstimate.tsx",   # 单据识别 / 朗读 / 估积分
              "UnifiedSearch.tsx",
              "ComputeHub.tsx",   # 「分析工具」
              # 商业化与客户成功
              "Recharge.tsx", "commerceApi.ts", "AiReport.tsx", "InvoiceRequest.tsx", "SupportPage.tsx", "HelpCenter.tsx",
              # 隔离区与演练
              "ScanBadge.tsx", "FileScanPanel.tsx", "IsolationCenter.tsx", "isolationApi.ts",
              "DemoEnterprisePanel.tsx", "RuleSimPanel.tsx", "TrialBenchPanel.tsx", "ViewAsPanel.tsx", "CostEstimatePanel.tsx",
              "BroadcastPreviewPanel.tsx", "KbImpactPanel.tsx", "ChannelTrialPanel.tsx", "ExitDrillPanel.tsx", "ZonesCard.tsx", "IsolationSwitches.tsx", "AttackDrillPanel.tsx",
              "McpSourcesPanel.tsx", "FlowTrialPanel.tsx",
              "AgentStorefront.tsx",   # 设置页「AI 买家前台」
              "BizConflicts.tsx",   # 业务全景·信息不一致（挂在 C1 的「业务全景」页里）
              "BizView.tsx", "bizviewApi.ts",   # 业务全景
              # 自动化治理
              "ApprovalRulesPanel.tsx", "AutomationPanel.tsx", "AiWorklogPanel.tsx", "UndoableActions.tsx",
              # 全渠道客户身份
              "OmniIdentityPanel.tsx",
              "ErpImport.tsx",   # 渠道与数据 → 数据导入
              "BizDataTools.tsx",   # 数据中枢：字段映射 / 跨系统报表 / 数据体检
              # ERP 之上的经营增值：经营提醒 / 凭证草稿
              "BizInsights.tsx", "VoucherDrafts.tsx", "insightsApi.ts",
              # 设置页「开放接口」
              "OpenApiSection.tsx", "openApiApi.ts", "McpTokens.tsx",
              "MemoryReview.tsx",   # 设置页「待你处理的业务做法」「与公司规矩冲突的记忆」
              # 遗留补齐
              "c10Api.ts", "PhotoCheck.tsx", "CallQaPanel.tsx", "BeaconPreview.tsx",
              "CrmCard.tsx",   # 系统页「CRM」一组
              "ConnectionCenter.tsx",   # 连接中心（系统状态页最上面）
              "autoMemState.ts",   # 自动记忆读取三态 + 删改失败提示
              "publicDemo.tsx",   # 公开演示版：顶部横幅 /「演示版不可用」提示
              "CurrencySetting.tsx", "money.ts")   # 设置页「本币」+ 金额格式化（币种中文名）


def _dq_strings(src: str) -> list[str]:
    """注释以外的双引号字符串（模板字符串 `…${…}` 里面的也扫：不把反引号当字符串跳过）。"""
    out: list[str] = []
    i, n = 0, len(src)
    while i < n:
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        c = src[i]
        if c in "\"'":
            j, buf = i + 1, []
            while j < n and src[j] != c and src[j] != "\n":
                if src[j] == "\\":
                    buf.append(src[j:j + 2])
                    j += 2
                    continue
                buf.append(src[j])
                j += 1
            if c == '"':
                out.append("".join(buf))
            i = j + 1
            continue
        i += 1
    return out


def test_新面板里每一句中文都有英文和马来语_含辅助函数与变量() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    miss: list[str] = []
    for f in NEW_PANELS:
        for raw in _dq_strings((SRC / f).read_text(encoding="utf-8")):
            try:
                k = json.loads(f'"{raw}"')
            except ValueError:
                continue
            if _cjk(k) and (k not in en or k not in ms):
                miss.append(f"{f}: {k}")
    assert not miss, "新面板缺译：\n" + "\n".join(miss[:40])
    # 扫描器自检：注释里的不算、模板字符串里的要算
    assert _dq_strings('a // "注释"\nb /* "块" */ `${t(x ? "甲" : "乙")}`') == ["甲", "乙"]


def _const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _const_str(node.left), _const_str(node.right)
        return a + b if a is not None and b is not None else None
    return None


def test_新接口报错文案都有英文和马来语() -> None:
    """组织 / 额度 / 下发 / 代批 / 临时破例 / 我的团队 / 安全值守 / 同事性格这批接口的报错与提示，前端一律 td(e.detail) 直出：
    MSG 表整表 + HTTPException(detail="…") + 回包里的 error / note + 模块级中文常量（如开员工异常前的法律告知）都要有译文。"""
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    msgs: list[str] = []
    for f in ("org_api.py", "team_api.py", "shared/org.py", "shared/org_import.py", "shared/org_grants.py",
              "shared/delegation.py", "shared/temp_exceptions.py",
              # 信息不一致：报错经 td(e.detail) 直出
              "shared/bizview_conflicts.py", "shared/bizview_actions.py", "shared/bizview_trust.py",
              "shared/approval_rules.py", "shared/auto_breaker.py", "shared/ai_worklog.py"):
        msgs += _py_dict_values(BACK / f, "MSG")
    for f in ("argus_api.py", "grant_api.py", "quota_api.py", "capability_api.py", "colleague_habits_api.py",
              "team_api.py", "org_api.py", "governance_api.py",
              "memory_guard_api.py"):   # 记忆把关
        tree = ast.parse((BACK / f).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "HTTPException":
                msgs += [s for kw in node.keywords if kw.arg == "detail" and (s := _const_str(kw.value))]
            elif isinstance(node, ast.Dict):
                msgs += [s for k, v in zip(node.keys, node.values)
                         if isinstance(k, ast.Constant) and k.value in ("error", "note") and (s := _const_str(v))]
            elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id.isupper():
                if (s := _const_str(node.value)):
                    msgs.append(s)
    msgs = [s for s in dict.fromkeys(msgs) if _cjk(s)]
    assert len(msgs) > 60
    assert any(s.startswith("按法律要求，开启前需要告知员工：") for s in msgs)      # argus_api.STAFF_WATCH_NOTICE 在扫描范围里
    miss = [s for s in msgs if s not in en or s not in ms]
    assert not miss, "新接口文案缺译：\n" + "\n".join(miss[:30])
