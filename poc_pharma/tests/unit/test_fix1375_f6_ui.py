# ruff: noqa: N802
"""第 F6 路（界面与三语）的锁。

前端没有单测框架，界面条目按仓库惯例锁源码结构（样式跟着组件走 / 失败回滚 / 三态）；后端条目锁行为。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
FE = ROOT / "frontend" / "src"


def _fe(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


def _no_comments(src: str) -> str:
    """去掉 // 与 /* */ 注释（粗略：够查「代码里还有没有某种写法」）。"""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(ln.split("//")[0] if "://" not in ln else ln for ln in src.splitlines())


# ── Y1：手机版 ?m=1「业务」页签——分段滑块样式跟着组件走 + 手机宽度不横向溢出 ─────────────────────────
def test_y1_分段滑块样式由组件自己引入() -> None:
    """原来 .qk-seg 在 buttons.css 里，而 buttons.css 只有 2.0 外壳引入——手机版（另一个懒加载分块）用到分段滑块时没有样式。"""
    seg = _fe("SegSlide.tsx")
    assert 'import "./segslide.css"' in seg
    css = _fe("segslide.css")
    for sel in (".qk-seg {", ".qk-seg button {", ".qk-seg button.on", ".qk-seg-ind {", "@keyframes segJelly"):
        assert sel in css, sel
    # 只留一份：buttons.css 里不再有（两份会各改各的）
    assert ".qk-seg" not in _no_comments(_fe("buttons.css"))
    # 手机版确实用到了带分段滑块的组件
    mob = _fe("MobileApp.tsx")
    assert 'import BizView from "./BizView"' in mob and "SegSlide" in _fe("BizView.tsx")


# ── Y3：公司规矩 / 自动记忆——删改失败回滚并提示、读失败三态 ───────────────────────────────────────
def test_y3_自动记忆删改失败回滚并提示() -> None:
    hook = _fe("autoMemState.ts")
    code = _no_comments(hook)
    # 三个写操作都走同一个 run：失败（抛错 / 后端回 ok=false）→ 改回去 + 提示
    run = code[code.index("const run = async"):code.index("const edit =")]
    assert "const before = cur.current" in run
    assert re.search(r"r\.ok === false\) \{ put\(before\); ping\(", run)
    assert re.search(r"catch \(e: any\) \{\s*put\(before\); ping\(", run)
    for call, msg in (("api.autoMemUpdate", "没改成，请稍后再试"), ("api.autoMemDelete", "没删成，这条还在，请稍后再试"),
                      ("api.autoMemTouch", "没标成，请稍后再试")):
        assert re.search(r"run\([^\n]*" + re.escape(call) + r"\([^\n]*" + re.escape(msg), code), call
    assert ".catch(() => {" not in code            # 不许再吞掉失败
    app = _fe("LiquidApp.tsx")
    # 设置页不再自己直接调这三个写接口（原来是「先改界面 + .catch(() => {})」）
    assert not re.search(r"api\.autoMem(Update|Delete|Touch)\(", app)
    assert "amemS.remove(m.id)" in app and "amemS.edit(m.id, c)" in app and "amemS.touch(m.id)" in app


def test_y3_自动记忆读失败不显示暂无条目() -> None:
    hook = _no_comments(_fe("autoMemState.ts"))
    assert 'setSt(e?.status === 404 ? "old" : "err")' in hook
    assert "!Array.isArray(r.items)" in hook       # 回包不成形也算读不到
    app = _fe("LiquidApp.tsx")
    assert "useApiData<any>(api.autoMemList" not in app   # 原来的读法：失败 = 空对象 = 「暂无条目」
    empty = [ln for ln in app.splitlines() if "暂无条目 · 开启「自动记忆」后" in ln]
    assert len(empty) == 1 and 'amemS.st === "ok" && !amemS.items.length' in empty[0]
    assert re.search(r'amemS\.st === "err" && <LoadFail msg=\{amemS\.err\}[^\n]*onRetry=\{\(\) => void amemS\.reload\(\)\}', app)
    assert 'amemS.st === "old" &&' in app and 'amemS.st === "loading" &&' in app
    assert 'amemS.st === "ok" && amemS.items.map(' in app


# ── Y4：「信息不一致」卡 / 数据体检上的来源显示名——全系统只有 bizview_policy 那一张表 ─────────────────────
_Y4_SOURCES = ("lucia", "doc", "human", "ai", "erp:kingdee", "erp:yonyou", "erp:grasp", "erp:qbo", "erp:sql_account",
               "erp:other", "crm:hubspot", "crm:fxiaoke", "crm:zoho", "ecom:taobao", "ecom:shopee", "chat:wecom",
               "chat:wecom_external", "chat:kefu_web", "chat:messenger", "chat:sms", "chat:slack", "agent:storefront",
               "bank:bank", "bank:alipay", "logistics:carrier", "logistics:kuaidi100", "erp:*")


def test_y4_三处来源显示名同一张表() -> None:
    """审计复现：`bizview_conflicts.source_label('bank:bank')` 原来是「bank（bank）」、'chat:wecom_external' 是
    「客户聊天（wecom_external）」；数据体检走的 `datahub_common.source_label` 是「ERP·kingdee」——同一页三种叫法。"""
    from poc_pharma.shared import bizview_conflicts as bvc
    from poc_pharma.shared import bizview_policy as pol
    from poc_pharma.shared import datahub_common as dc
    for s in _Y4_SOURCES:
        assert bvc.source_label(s) == pol.source_label(s) == dc.source_label(s), s
    assert bvc.source_label("bank:bank") == "银行 / 支付流水（银行）"
    assert bvc.source_label("chat:wecom_external") == "聊天（企业微信客户）"
    assert bvc.source_label("agent:storefront") == "外部 AI（AI 买家前台）"
    assert bvc.source_label("erp:grasp") == "进销存 / 财务（管家婆）"
    assert dc.source_label("erp:kingdee") == "进销存 / 财务（金蝶）"
    # 不再各存一张表
    assert not hasattr(bvc, "SOURCE_CN") and not hasattr(bvc, "VENDOR_CN")
    # 边角：空来源 / 大写子名 / 认不出的族
    assert bvc.source_label("") == "未知来源" and bvc.source_label("chat:WhatsApp") == "聊天（WhatsApp）"
    assert dc.source_label("") == "其它" and dc.source_label("weird:x") == "其它（x）"


def test_y4_登记表里的系统都有显示名_不出机器名() -> None:
    """实际写进来的来源子名比 VENDOR_CN 多：进销存按 erp_vendors 的 family、CRM 按 crm_model.PROVIDERS、聊天按 im_channels、
    物流按查询服务名。原来查不到就把机器名放进括号（「进销存 / 财务（qbo）」「物流（carrier）」）。"""
    from poc_pharma.shared import bizview_policy as pol
    from poc_pharma.shared import crm_model, erp_vendors, im_channels

    def inner(src: str) -> str:
        lab = pol.source_label(src)
        return lab[lab.index("（") + 1:-1]

    for v in erp_vendors.VENDORS:
        got = inner(f"erp:{v.family}")
        want = pol.VENDOR_CN.get(v.family) or v.name.split("（", 1)[0].strip()
        assert got == want, (v.family, got)
        assert got != v.family or got.lower() == v.name.split("（", 1)[0].strip().lower(), v.family
    assert inner("erp:qbo") == "QuickBooks Online" and inner("erp:sql_account") == "SQL Account"
    for k, p in crm_model.PROVIDERS.items():
        assert inner(f"crm:{k}") == pol.VENDOR_CN.get(k, p["name"]), k
    for k, name in im_channels.NAMES.items():
        assert inner(f"chat:{k}") == pol.VENDOR_CN.get(k, name), k
    for sub in pol.BANK_CN:
        assert inner(f"bank:{sub}") == pol.BANK_CN[sub]
    assert inner("logistics:carrier") == "快递公司" and inner("logistics:kuaidi100") == "快递100"
    assert inner("erp:other") == "其他" and inner("erp:import") == "导入的文件"
    # 整族 / 已有的断言不变
    assert pol.source_label("erp:*") == "进销存 / 财务" and pol.source_label("bank:alipay") == "银行 / 支付流水（支付宝）"


# ── Y5：后端发到界面的固定文字（标签表 / 原因 / 报错 / 依据句）都有英文和马来语 ─────────────────────────────
# 原来三语覆盖锁只扫前端字面量与演示数据：真实数据一来，来源名、流程步骤名、依据句、编号一栏都是中文。
# 这里把「后端拼给界面的固定文字」也锁上：新加一张标签表 / 一句固定原因而没进词典，这个文件会红。
def _keys(name: str) -> dict[str, str]:
    import json
    out: dict[str, str] = {}
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', _fe(name)):   # 一行写几个词条的也认
        try:
            out[json.loads(m.group(1))] = json.loads(m.group(2))
        except ValueError:
            pass
    return out


def _cjk(s: str) -> bool:
    return any("一" <= c <= "鿿" for c in s)


# 标签表（模块, 常量名…）：值（或值里的字符串）经 td() 显示在界面上
_Y5_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("shared.bizview_policy", ("SOURCES", "VENDOR_CN", "FAMILY_CN", "BANK_CN", "SUB_CN", "CLASS_CN", "FIELD_CN")),
    ("shared.bizview_flows", ("DOC_KIND_CN", "FLOWS")),
    ("shared.bizview_conflicts", ("KIND_CN", "FIELD_CN", "STATUS_CN")),
    ("shared.bizview_actions", ("_VOUCHER_BY_KIND",)),
    ("shared.bizview_match", ("KIND_CN", "KEY_CN")),
    ("shared.data_health", ("TYPE_CN",)),
    ("shared.datahub_common", ("KIND_CN", "FAMILY_CN")),
    ("shared.action_risk", ("LEVEL_CN", "CATEGORIES", "_R")),
    ("shared.crm_model", ("KIND_CN", "ACTIVITY_CN", "ACTION_CN")),
    ("shared.approval_rules", ("ACTIONS", "KINDS", "_DECISION_CN")),
    ("shared.omni_link", ("CHANNEL_CN", "TOPIC_CN", "_KIND_CN", "_OUTCOME_CN")),
    ("shared.insights_core", ("KIND_CN",)),
    ("shared.insights", ("NEXT_STEP",)),
    ("shared.voucher_draft", ("SOURCE_CN",)),
    ("shared.ai_worklog", ("ACTORS",)),
)
# 流程表里不上界面的键（内部说法词表）
_Y5_SKIP_KEYS = {"fields", "proof", "kinds", "key", "done", "not"}


def _flat(v: object, out: list[str]) -> None:
    if isinstance(v, str):
        if _cjk(v):
            out.append(v)
    elif isinstance(v, dict):
        for k, x in v.items():
            if k not in _Y5_SKIP_KEYS:
                _flat(x, out)
    elif isinstance(v, list | tuple | set | frozenset):
        for x in v:
            _flat(x, out)


def _table_labels() -> list[str]:
    import importlib
    out: list[str] = []
    for mod, names in _Y5_TABLES:
        m = importlib.import_module(f"poc_pharma.{mod}")
        for n in names:
            _flat(getattr(m, n), out)
    # 进销存 / CRM / 聊天渠道登记表里带汉字的显示名（来源括号里现取的那一段）
    from poc_pharma.shared import bizview_policy as pol
    from poc_pharma.shared import crm_model, erp_vendors, im_channels
    out += [pol.sub_label("erp", v.family) for v in erp_vendors.VENDORS]
    out += [pol.sub_label("crm", k) for k in crm_model.PROVIDERS]
    out += [pol.sub_label("chat", k) for k in im_channels.NAMES]
    return [s for s in dict.fromkeys(out) if _cjk(s)]


# 固定原因 / 报错：按「写在哪个位置」扫常量（位置 = 关键字参数名 / 字典键 / 抛出的异常）
_Y5_WHY_SKIP: set[str] = set()


def _const(node: object) -> str | None:
    import ast
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _const(node.left), _const(node.right)
        return a + b if a is not None and b is not None else None
    return None


def _scan(rel: str, *, kwargs: tuple[str, ...] = (), dict_keys: tuple[str, ...] = (), raises: tuple[str, ...] = ()) -> list[str]:
    import ast
    out: list[str] = []
    for node in ast.walk(ast.parse((PKG / rel).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            fn = getattr(node.func, "id", getattr(node.func, "attr", ""))
            out += [s for kw in node.keywords if kw.arg in kwargs and (s := _const(kw.value))]
            if fn in raises:
                out += [s for a in node.args if (s := _const(a))]
                out += [s for kw in node.keywords if kw.arg == "detail" and (s := _const(kw.value))]
        elif isinstance(node, ast.Dict):
            out += [s for k, v in zip(node.keys, node.values, strict=True)
                    if isinstance(k, ast.Constant) and k.value in dict_keys and (s := _const(v))]
    return [s for s in out if _cjk(s)]


def _fixed_texts() -> list[str]:
    out: list[str] = []
    # ① AI 工作日志的「为什么」：任何模块调 ai_worklog.record / gov_log 写的固定原因（AiWorklogPanel 里 td(why)）
    for p in sorted(PKG.rglob("*.py")):
        if "tests" in p.parts or "scripts" in p.parts:
            continue
        src = p.read_text(encoding="utf-8")
        if "why=" in src and ("ai_worklog" in src or "gov_log" in src):
            out += _scan(p.relative_to(PKG).as_posix(), kwargs=("why",))
    # ② 业务全景 / 信息不一致 / 数据工具 / CRM 回写：报错经 td(e.detail) 直出、依据里的固定说明
    out += _scan("shared/bizview.py", dict_keys=("why",), raises=("RuleError", "PendingError"))
    out += _scan("shared/bizview_policy.py", raises=("RuleError",))
    out += _scan("shared/bizview_compare.py", kwargs=("reason",), raises=("PairVerdict",))   # 比对原因（固定的那些）
    out += _scan("shared/data_health.py", dict_keys=("detail",))
    out += _scan("shared/ai_worklog.py", dict_keys=("error",))
    out += _scan("shared/crm_writeback.py", dict_keys=("error",), raises=("HTTPException",))
    out += _scan("datahub_api.py", raises=("HTTPException",))
    out += _scan("bizview_api.py", raises=("HTTPException",))
    out += _scan("shared/voucher_draft.py", dict_keys=("name",))
    return list(dict.fromkeys(s for s in out if s not in _Y5_WHY_SKIP))


def test_y5_后端固定标签表都有英文和马来语() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    labels = _table_labels()
    assert len(labels) > 250 and "进销存 / 财务" in labels and "付款 → 发货 → 确认收货" in labels and "管家婆" in labels
    miss = [s for s in labels if s not in en or s not in ms]
    assert not miss, "后端标签表缺译：\n" + "\n".join(miss[:60])


def test_y5_后端固定原因与报错都有英文和马来语() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    texts = _fixed_texts()
    for must in ("本人在对话里要求", "审批已通过", "金额在发起人的单笔成交额度以内", "两个来源的说法不一致，需要负责人说明实际情况",
                 "不同主体各有一份，按主体分列（不是冲突）", "只有一个来源", "这个自定义属性不在了", "只有起草这条的人能确认。",
                 "这条已经处理过了。", "缺少原值", "只能撤销自己的资料改动", "Atlas（对话里起草）"):
        assert must in texts, must                 # 审计点名的那十几条都在扫描范围里
    miss = [s for s in texts if s not in en or s not in ms]
    assert not miss, "后端固定文字缺译：\n" + "\n".join(miss[:60])


# ── Y5（续）：后端拼出来的依据句——f-string 的固定部分要能对上词典里的一条句型 ─────────────────────────────
_PH = "\x00"


def _variants(node: object) -> list[str]:
    """一个字符串表达式可能拼出的样子：常量原样、f-string 里的变量记成占位、a + b 逐个相乘、x if c else y 两头都算。"""
    import ast
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else [_PH]
    if isinstance(node, ast.JoinedStr):
        return ["".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else _PH for v in node.values)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [a + b for a in _variants(node.left) for b in _variants(node.right)]
    if isinstance(node, ast.IfExp):
        return _variants(node.body) + _variants(node.orelse)
    return [_PH]


def _core(t: str) -> str:
    return re.sub(_PH + "+", _PH, t).strip(_PH)


def _sentence_templates(rel: str, funcs: tuple[str, ...], *, names: tuple[str, ...] = (), dict_keys: tuple[str, ...] = (),
                        calls: tuple[str, ...] = (), returns: bool = False) -> list[str]:
    import ast
    tree = ast.parse((PKG / rel).read_text(encoding="utf-8"))
    out: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) or (funcs and fn.name not in funcs):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign | ast.AugAssign):
                tgt = node.targets[0] if isinstance(node, ast.Assign) else node.target
                key = tgt.id if isinstance(tgt, ast.Name) else (
                    tgt.slice.value if isinstance(tgt, ast.Subscript) and isinstance(tgt.slice, ast.Constant) else None)
                if key in names:
                    out += [(_PH + v) if isinstance(node, ast.AugAssign) else v for v in _variants(node.value)]
            elif isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values, strict=True):
                    if isinstance(k, ast.Constant) and k.value in dict_keys:
                        out += _variants(v)
            elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in calls:
                for a in node.args:
                    out += _variants(a)
            elif isinstance(node, ast.Return) and returns:
                out += _variants(node.value)
    return [t for t in dict.fromkeys(out) if _cjk(t)]


# 哪些函数里的哪些位置是「拼给界面的依据句」
_Y5_SENTENCES: tuple[tuple[str, tuple[str, ...], dict[str, tuple[str, ...]]], ...] = (
    ("shared/bizview.py", ("_pick",), {"names": ("why", "wn")}),                          # 采用 / 没采用的原因
    ("shared/bizview_flows.py", ("evaluate", "_step_why"), {"names": ("why", "out")}),    # 流程走到哪一步 / 每步的凭证说明
    ("shared/data_health.py", ("run_one", "act"), {"dict_keys": ("title", "note")}),       # 数据体检每条的标题 / 定规矩的备注
    ("shared/bizview_compare.py", (), {"calls": ("PairVerdict",)}),                       # 比对原因
    ("shared/bizview.py", (), {"calls": ("RuleError", "PendingError")}),                  # 主体 / 汇率设置的报错
    ("shared/bizview_policy.py", ("validate_rule",), {"calls": ("RuleError",)}),          # 加规矩的报错
    ("shared/bizview_policy.py", ("_floor_text",), {"returns": True}),                    # 报错里引用的平台底线
)


def test_y5_待确认对齐的理由都有英文和马来语() -> None:
    """对齐理由（`bizview_match.score_pair / _name_score` 返回的那几句）：带编号种类的按种类逐条进词典，其余固定句 / 句型。"""
    import ast

    from poc_pharma.shared import bizview_match as bm
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    cores_en, cores_ms = _pattern_cores(en), _pattern_cores(ms)
    tree = ast.parse((PKG / "shared/bizview_match.py").read_text(encoding="utf-8"))
    tpls: list[str] = []
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.name in ("score_pair", "_name_score"):
            for node in ast.walk(fn):
                if isinstance(node, ast.List):
                    for el in node.elts:
                        tpls += [t for t in _variants(el) if _cjk(t)]
    assert len(tpls) >= 8, tpls
    miss: list[str] = []
    for t in dict.fromkeys(tpls):
        if _PH not in t:
            ok = t in en and t in ms
        elif _core(t) in cores_en and _core(t) in cores_ms:
            ok = True
        else:   # 「{编号种类}相同 / 不同 / 同一系统里…不同」：不做成「{a}相同」这种太宽的句型，按种类逐条列
            ok = t.count(_PH) == 1 and all(t.replace(_PH, v) in en and t.replace(_PH, v) in ms for v in bm.KEY_CN.values())
        if not ok:
            miss.append(t.replace(_PH, "{…}"))
    assert not miss, "对齐理由缺译：\n" + "\n".join(miss)


def _pattern_cores(d: dict[str, str]) -> set[str]:
    return {_core(re.sub(r"\{\w+\}", _PH, k)) for k in d if "{" in k}


def test_y5_后端拼的依据句都对得上词典句型() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    cores_en, cores_ms = _pattern_cores(en), _pattern_cores(ms)
    miss: list[str] = []
    seen = 0
    for rel, funcs, kw in _Y5_SENTENCES:
        tpls = _sentence_templates(rel, funcs, **kw)
        assert tpls, f"{rel} {funcs} 里没扫到句子（函数改名了？）"
        for t in tpls:
            seen += 1
            if _PH not in t:
                ok = t in en and t in ms                       # 整句固定：直接进词典
            else:
                c = _core(t)
                ok = c in cores_en and c in cores_ms           # 带变量：固定部分对得上一条句型（开头 / 结尾的变量不计）
            if not ok:
                miss.append(f"{rel}: {t.replace(_PH, '{…}')}")
    assert seen >= 30, seen
    assert not miss, "后端依据句没有对应的词典句型：\n" + "\n".join(miss[:40])


def _pattern_hit(s: str, d: dict[str, str]) -> str | None:
    """照前端 i18n.ts 的 _pats() 建正则：占位名 n / d 只配数字，其它配任意文字（最短），固定字多的先试。"""
    if s in d:
        return s
    pats = []
    for k in d:
        if "{" not in k:
            continue
        src = "".join(("(\\d[\\d,.]*)" if m.group(1) in ("n", "d") else "(.+?)") if (m := re.fullmatch(r"\{(\w+)\}", part))
                      else re.escape(part) for part in re.split(r"(\{\w+\})", k))
        pats.append((len(re.sub(r"\{\w+\}", "", k)), k, src))
    for _score, k, src in sorted(pats, key=lambda x: -x[0]):
        if re.fullmatch(src, s):
            return k
    return None


def test_y5_真实拼出来的句子命中句型() -> None:
    """调真实函数拼几句（规矩描述 / 来源可信度建议 / 每步凭证说明 / 来源标签），逐句要命中英文和马来语词典里的一条。"""
    from poc_pharma.shared import bizview_flows as bfs
    from poc_pharma.shared import bizview_policy as pol
    from poc_pharma.shared import bizview_trust as bt
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    samples: list[str] = [pol.source_label(s) for s in _Y4_SOURCES if ":" in s and not s.endswith("*")]
    samples += [
        pol.describe_rule({"type": "authority", "field": "status", "prefer": ["doc"], "kind": "project"}),
        pol.describe_rule({"type": "authority", "field": "status", "prefer": ["doc", "erp:*"]}),
        pol.describe_rule({"type": "authority", "field": "amount", "prefer": ["erp:kingdee"], "exclude": ["crm:*"]}),
        pol.describe_rule({"type": "authority", "field": "amount", "exclude": ["crm:hubspot"], "kind": "order"}),
        pol.describe_rule({"type": "evidence", "step": "accepted", "require": ["acceptance_form"]}, {"accepted": "验收"}),
        pol.describe_rule({"type": "evidence", "step": "accepted", "require": ["acceptance_form"], "kind": "project"},
                          {"accepted": "验收"}),
    ]
    src = {"erp:kingdee": {"right": 0, "wrong": 4}, "doc": {"right": 4, "wrong": 0}}
    samples.append(bt.suggestion_text("状态", "doc", "erp:kingdee", src))
    st = {"key": "delivered", "label": "交付"}
    samples += [
        bfs._step_why(st, "done", {"source": "doc", "evidence": {"doc_kind": "delivery_note"}}, [], None, [], [], []),
        bfs._step_why(st, "done", {"source": "erp:kingdee"}, [], None, [{"id": 1}], [], []),
        bfs._step_why(st, "claimed", None, [{"source": "crm:hubspot", "as_of": 1}], None, [], ["送货单", "快递单"], []),
        bfs._step_why(st, "claimed", None, [{"source": "crm:hubspot", "as_of": 1}], None, [], [], []),
        bfs._step_why(st, "disputed", None, [], {"source": "doc", "value": "未交付"}, [], [], []),
        bfs._step_why(st, "todo", None, [], None, [], ["送货单"], ["Lucia 系统里的记录"]),
        bfs._step_why(st, "todo", None, [], None, [], [], []),
    ]
    assert all(samples) and len(samples) > 25
    miss = [s for s in samples if not _pattern_hit(s, en) or not _pattern_hit(s, ms)]
    assert not miss, "真实句子没有命中词典句型：\n" + "\n".join(miss)
    # 对拍几句：命中的是哪条句型
    assert _pattern_hit("进销存 / 财务（QuickBooks Online）", en) == "进销存 / 财务（{x}）"
    assert _pattern_hit("「交付」有凭证：单据（送货单）", en) == "「{a}」有凭证：{b}（{c}）"
    assert _pattern_hit("CRM（HubSpot）记为「交付」，但没有送货单、快递单，不算走到这一步", en) == "{a}记为「{b}」，但没有{c}，不算走到这一步"


def test_y5_句型里拼起来的片段逐段译_编号栏与冒号() -> None:
    i18n = _fe("i18n.ts")
    # 引擎：「A > B」「A、B」「A；B」「来源 11-16」「「步骤名」」逐段译；有一段不认识就整段照原来处理
    assert "function _quietList(v: string, depth = 0): string | null" in i18n
    assert 'const _LIST_SEPS: Array<[string, string]> = [[" > ", " > "], ["；", "; "], ["、", ", "]];' in i18n
    assert "const vl = _quietList(m[i + 1]); if (vl !== null) return vl;" in i18n          # 句型里代入的片段
    assert "const ql = _quietList(s); if (ql !== null) return ql;" in i18n                 # 整句（td 送 AI 之前）
    assert i18n.index("const ql = _quietList(s)") < i18n.index('const key = _lang + ":" + s;')
    assert 'export function colon(): string { return _lang === "zh" ? "：" : ": "; }' in i18n
    # 编号一栏：后端把编号与来源分开给，前端各自显示（原来整串「C0123（进销存 / 财务（金蝶））」不过词典）
    bv = _fe("BizView.tsx")
    assert "function keyText(k: any): string" in bv and bv.count("keyText(k)") >= 2
    assert "：${k.value}" not in bv
    import inspect

    from poc_pharma.shared import bizview
    src = inspect.getsource(bizview._brief)
    assert '"code": raw' in src and '"source_label": pol.source_label(src)' in src


def test_w3_两条演示通知清洗后显示的句子都有译文() -> None:
    """演示数据把公司名换成「示例连锁」之后，这两条通知清洗后显示的句子没跟着进词典（英文演示模式下是中文）。"""
    app = _fe("LiquidApp.tsx")
    assert "内容：把 Maple Retail 的标品 A-01 协议价改成 ¥42.00" in app and "Maple Retail 维C泡腾片 协议价 **¥16.80**，明天起执行。" in app
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for s in ("把 Maple Retail 的标品 A-01 协议价改成 ¥42.00", "改价已生效 Maple Retail 维C泡腾片 协议价 ¥16.80，明天起执行。",
              "审批单 #38 老板已批准（签名：Ethan Clarke），Iris 已继续办："):
        assert s in en and s in ms, s
        assert not _cjk(en[s]) and not _cjk(ms[s])


def test_w7_本版新面板不再写死全角冒号() -> None:
    """英文界面出现「Customer code：C0123」「Why：…」——模板里写死的「：」。这几个面板改成 colon()（中文全角、其它语言半角）。"""
    for f in ("BizView.tsx", "BizConflicts.tsx", "BizDataTools.tsx", "AiWorklogPanel.tsx", "CrmCard.tsx", "MemoryReview.tsx"):
        src = _no_comments(_fe(f))
        assert re.search(r'import \{[^}]*\bcolon\b[^}]*\} from "\./i18n"', src), f
        assert "：${" not in src and "}：{" not in src, f
    assert '`${t("冲突的规矩")}${colon()}${td(m.rule_conflict.rule)}`' in _fe("LiquidApp.tsx")


# ── Y7：系统状态 / 系统上线页顶的「需要处理」并入 CRM 与进销存连接 ───────────────────────────────────
def _node_ok() -> bool:
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        return False
    try:
        v = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip().lstrip("v")
        major, minor = (int(x) for x in v.split(".")[:2])
        return (major, minor) >= (22, 6)
    except Exception:  # noqa: BLE001
        return False


def test_y7_页顶计数含CRM与进销存连接_node对拍(tmp_path) -> None:
    """审计复现：CRM 授权失效、其它都正常 → 页顶「0 需要处理」，同一页连接中心「1 个要处理」、CRM 卡「1 项需要处理」。"""
    import json
    import subprocess

    import pytest
    if not _node_ok():
        pytest.skip("需要 node ≥22.6（原生跑 .ts）")
    script = tmp_path / "y7.mjs"
    script.write_text(
        f'import * as R from {json.dumps(str(FE / "systemReport.ts"))};\n'
        r'''
const groups = [   // 连接中心接口回包的形状（connections_api.connections_overview）
  { key: "im", name: "聊天渠道", page: "系统状态", read_error: "", items: [{ key: "telegram", name: "Telegram", state: "attention", detail: "令牌失效" }] },
  { key: "publish", name: "内容发布平台", page: "内容中心", read_error: "", items: [{ key: "tiktok", name: "TikTok", state: "attention", detail: "x" }] },
  { key: "crm", name: "CRM", page: "系统状态", read_error: "", items: [
    { key: "hubspot", name: "HubSpot", state: "attention", detail: "授权过期，需要重新授权" },
    { key: "salesforce", name: "Salesforce", state: "connected", detail: "" },
    { key: "zoho", name: "Zoho CRM", state: "coming_soon", detail: "" }] },
  { key: "erp", name: "进销存 / 财务软件", page: "渠道与数据", read_error: "", items: [
    { key: "xero", name: "Xero", state: "attention", detail: "" }, { key: "qbo", name: "QuickBooks Online", state: "not_connected", detail: "" }] },
  { key: "mail", name: "邮件与短信", page: "渠道与数据", read_error: "", items: [{ key: "sms", name: "短信", state: "off", detail: "已配好但没打开" }] },
];
const out = {};
const rows = R.connectionRows(groups);
out.ids = rows.map((r) => `${r.id}=${r.state}`);
out.pages = [...new Set(rows.map((r) => r.page))];
out.reason = rows.find((r) => r.id === "connection:crm:hubspot").reason;
out.reasonDefault = rows.find((r) => r.id === "connection:erp:xero").reason;
const base = { checks: R.DEMO_GO_LIVE.checks.map((c) => ({ ...c, ok: true })), gates: [], st: R.DEMO_SYSTEM_STATUS, overseas: [], online: true };
out.before = R.summarize(R.allRows(base)).bad;                       // 不传连接 = 原来的数
out.after = R.summarize(R.allRows({ ...base, connections: groups })).bad;
const all = R.allRows({ ...base, connections: groups });
out.unique = all.length === new Set(all.map((r) => r.id)).size;
// 读不到：整份没读到 / 某一组读不到 → 不出行、不计数（那一组在连接中心自己写「读不到」）
out.none = [R.connectionRows(undefined).length, R.connectionRows(null).length, R.connectionRows([{ key: "crm", read_error: "暂时读不到", items: [] }]).length];
console.log(JSON.stringify(out));
''', encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    # 只取 CRM 与进销存两组（聊天渠道 / 发布平台已经在别的组里算过，不重复）
    assert o["ids"] == ["connection:crm:hubspot=bad", "connection:crm:salesforce=ok", "connection:crm:zoho=na",
                        "connection:erp:xero=bad", "connection:erp:qbo=off"]
    assert o["pages"] == ["系统状态", "渠道与数据"]
    assert o["reason"] == "授权过期，需要重新授权" and o["reasonDefault"] == "需要处理"
    assert o["before"] == 0 and o["after"] == 2, "页顶「需要处理」要含 CRM / 进销存里要处理的那几项"
    assert o["unique"] and o["none"] == [0, 0, 0]


def test_y7_三处页面与健康报告都把连接算进去() -> None:
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):      # 两壳系统状态页（一比一）
        src = _fe(f)
        assert "useApiData<any>(api.connectionsOverview, { groups: [] })" in src, f
        assert "const conns = connectionRows(cnL ? undefined : cn?.groups);" in src, f
        assert "summarize([...launch, ...svc, ...chans, ...pubs, ...conns])" in src, f
    app = _fe("LiquidApp.tsx")                                # 2.0 系统上线页 + 重新检查 + 健康报告的「去处理」
    assert "allRows({ checks: glChecks, gates: lgates?.gates, st: st0, overseas, online: onlineNow, publish, connections })" in app
    assert "api.connectionsOverview().catch(() => null)" in app and "if (n0) putConns(n0);" in app
    assert 'r.group === "connection" && r.state === "bad"' in app
    assert '["connection", "CRM 与进销存连接"]' in _fe("HealthReportModal.tsx")
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    assert "CRM 与进销存连接" in en and "CRM 与进销存连接" in ms


# ── ⚪ 小项 ────────────────────────────────────────────────────────────────────────────
def test_w4_三处新控件键盘到得了() -> None:
    undo = _fe("UndoableActions.tsx")
    assert re.search(r'role="button" className="qk-obtn"[^\n]*\n\s*tabIndex=\{0\} onKeyDown=', undo)      # 「撤销」
    app = _fe("LiquidApp.tsx")                                                                             # 开关（AI 买家前台等）
    assert 'role: "switch", "aria-checked": !!on, tabIndex: 0' in app and app.count("{...tgKeys(on, onClick)}") == 2
    tools = _fe("BizDataTools.tsx")                                                                        # 数据体检里可点的例子名
    assert 'role: "link", tabIndex: 0' in tools and "onOpenEntity(Number(x.entity_id)); } }" in tools
    for src in (undo, app, tools):
        assert 'e.key === "Enter" || e.key === " "' in src


def test_w5_读失败不显示框架英文_也不显示成没有() -> None:
    api = _fe("api.ts")
    # 请求层：框架默认的英文报错不当成「后端给的说明」→ 各处 `e.detail || "中文兜底"` 落到人话
    assert "const _FRAMEWORK_DETAIL = /^(Not Found|Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout|Method Not Allowed)$/i;" in api
    assert "if (!_FRAMEWORK_DETAIL.test(d.trim())) e.detail = d;" in api
    app = _fe("LiquidApp.tsx")
    assert "const empFail = !demo && !empL && !empOk;" in app and "if (empFail) return empFailEl;" in app
    assert "{empFail ? empFailEl : !(members || []).length &&" in app
    # 读不到不写「0 人」（数量 + 单位改用 tn 按数量取英文单复数——中文输出与原来 `${n} ${t("人")}` 一字不差）
    assert "${members && !empFail ? ` · ${tn(members.length, \"人\")}` : \"\"}" in app
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        src = _fe(f)
        assert "const memFail = hasBackend() && isLoggedIn() && !memL && !memOk;" in src, f
        assert src.count('memFail ? t("暂时读不到") :') == 3, f                                    # 分层 / 长期记忆 / 任务交接
        assert 'mem && "archive_entries" in mem ?' in src, f                                        # 没读到不写「0 条」
        assert "{empFail ? <LoadFail onRetry={() => reloadEmp()} /> : !members.length &&" in src, f
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    assert "暂时读不到" in en and "暂时读不到" in ms


def test_w7_CRM行授权失效时不再写已连接() -> None:
    src = _fe("CrmCard.tsx")
    assert 't(c.status === "error" ? "连接过，现在授权已失效" : "已连接")' in src
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    assert "连接过，现在授权已失效" in en and "连接过，现在授权已失效" in ms


def test_w8_AI买家前台开关在两张开关页上_开关前同一句确认() -> None:
    from poc_pharma import sys_actions_api
    from poc_pharma.shared import runtime_flags
    app = _fe("LiquidApp.tsx")
    m = re.search(r'\["FF_AGENT_STOREFRONT", "AI 买家前台", "([^"]+)"\]', app)
    assert m and "受管制品永远不报价" in m.group(1)
    desc = m.group(1)
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        src = _fe(f)
        assert 'toggleFlag("FF_AGENT_STOREFRONT")' in src and f'{{t("{desc}")}}' in src, f       # 两页说明逐字相同
        assert 'name === "FF_AGENT_STOREFRONT" && !(await uiConfirm(t(next ? STOREFRONT_ON_CONFIRM : STOREFRONT_OFF_CONFIRM)))' in src, f
    assert 'name === "FF_AGENT_STOREFRONT" && !(await uiConfirm(t(next ? STOREFRONT_ON_CONFIRM : STOREFRONT_OFF_CONFIRM)))' in app
    sf = _fe("AgentStorefront.tsx")
    assert "uiConfirm(t(STOREFRONT_ON_CONFIRM))" in sf and "uiConfirm(t(STOREFRONT_OFF_CONFIRM))" in sf     # 设置页那张卡用的是同一句
    # 出厂仍然是关（老板自己点开）；对话里的叫法、可切换名单都有
    assert "FF_AGENT_STOREFRONT" in runtime_flags.TOGGLEABLE and "FF_AGENT_STOREFRONT" not in runtime_flags._DEFAULT_ON
    assert sys_actions_api.FLAG_NAMES["AI 买家前台"] == "FF_AGENT_STOREFRONT"
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    assert desc in en and desc in ms
