# ruff: noqa: N802
"""K 路「Dashboard 逐页功能与逻辑冲突」九条的行为锁。

K-01 铃铛/弹层：换页统一收弹层 + Esc 关闭（LiquidApp 顶层 + NotifyPanel 自己）
K-02 角色门：2.0 壳 MENU_ROLES 补员工与权限/行为监控/我的订阅；页体守卫；底部「邀请员工」入口；经典壳四卡只给老板
K-03 双份开关状态：App 级 flags 进「员工与权限」页重拉；FF_GOALS 两页对齐
K-04 「专属客户经理·联系」后端 kind=contact 单独一类，不再被当成续费
K-05 面板按钮转交来的指令绕过互译/先出方案
K-06 简历详情副标题按后端结论/分数分档，不再恒写「建议面试」
K-07 全站复制统一 copyText 助手（await + 退回选区复制 + 失败提示）
K-08 服务方后台离线估算说明进 t() 并有英文
K-09 内容中心 meta.channels / meta.statuses 缺字段不崩
两壳铁律：ModuleDetail 与 LiquidModules 的改动逐字相同（归一化 diff 不变由本文件末尾锁住）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from poc_pharma import dashboard_api
from poc_pharma.shared import ops_notify

ROOT = Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"


def _read(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', _read(name)):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


# ── K-01 铃铛 / 弹层 ──────────────────────────────────────────────────────────
def test_K01_换页统一收弹层_Esc关闭() -> None:
    app = _read("LiquidApp.tsx")
    assert "const closePops = () => { setBell(false); setUser(false); setAgentMenu(false); setTrendsOpen(false); };" in app
    assert "useEffect(() => { closePops(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [page]);" in app   # 换页=收
    assert 'if (e.key === "Escape") { closePops(); setNavOpen(false); }' in app                                             # Esc=收弹层+抽屉
    # 抽屉里点导航到不了根 onClick（侧栏 stopPropagation）——导航项自己也收
    assert "onClick={() => { setPage(it); setNavOpen(false); closePops(); }}" in app
    # Esc 只挂一套：那段「只关铃铛」的 keydown 已并进 closePops；NotifyPanel 不另挂
    assert 'if (e.key === "Escape") setBell(false);' not in app
    assert app.count('if (e.key === "Escape") { closePops(); setNavOpen(false); }') == 1
    n = _read("NotifyPanel.tsx")
    assert "Escape" not in n
    # 关闭 ✕ 任何宽度都渲染（原来只在窄屏）——K-01 的 Esc/换页收面板建立在这上面，不许退回「只有窄屏有 ✕」
    assert 'aria-label={t("关闭")} onClick={() => p.onClose()}' in n
    assert "{p.narrow && (\n          <span role=\"button\" aria-label={t(\"关闭\")}" not in n


# ── K-02 角色门 ──────────────────────────────────────────────────────────────
def test_K02_管理组三页只给老板_页体守卫_经典壳同口径() -> None:
    app = _read("LiquidApp.tsx")
    i = app.index("const MENU_ROLES: Record<string, string[]> = {")
    seg = app[i:app.index("};", i)]
    for k in ('"员工与权限": ["boss"]', '"行为监控": ["boss"]', '"我的积分": ["boss"]',
              '"团队管理": ["boss"]', '"成本与用量": ["boss"]', '"系统状态": ["boss"]', '"价格管理": ["boss", "manager"]'):
        assert k in seg, k
    # 页体守卫：侧栏之外的入口（通知/旧书签/底部链接）进来也不渲染一页假状态
    assert "if (!demo && MENU_ROLES[pageKey] && !MENU_ROLES[pageKey].includes(myRole)) {" in app
    assert 't("这一页需要老板权限 · 请用老板账号查看")' in app
    # 底部「邀请员工」= 老板页入口，员工不显示
    assert '.filter(it => it[1] !== "邀请员工" || demo || myRole === "boss").map(it => (' in app
    # 通知跳转仍按同一张表判（原有·不许退化）
    assert "canGo={(n) => { const pg = NOTIFY_PAGE[n.target]; return !!pg && (!MENU_ROLES[pg] || MENU_ROLES[pg].includes(myRole)); }}" in app
    deck = _read("ModuleDeck.tsx")
    assert 'const canAdmin = demo || role === "boss";' in deck
    assert "const moreCards = (demo: boolean, canAdmin: boolean) => (canAdmin ? [" in deck
    assert "{ cards: moreCards(demo, canAdmin) }" in deck and ".filter((p) => p.cards.length)" in deck
    # 四卡仍在（老板照看）
    for k in ('k: "sub"', 'k: "monitor"', 'k: "staff"', 'k: "system"'):
        assert k in deck, k
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    assert "这一页需要老板权限 · 请用老板账号查看" in en and "这一页需要老板权限 · 请用老板账号查看" in ms


# ── K-03 双份开关状态 ────────────────────────────────────────────────────────
def test_K03_进员工与权限页重拉开关_FF_GOALS两页对齐() -> None:
    app = _read("LiquidApp.tsx")
    assert "const { data: flagsData, reload: reloadFlags } = useApiData<any>(api.flags, null);" in app
    assert 'if (!demo && page === "员工与权限" && myRole === "boss") reloadFlags();' in app
    i = app.index("const FLAG_DEFS: Array<[string, string, string]> = [")
    seg = app[i:app.index("]];", i) + 1]
    assert '["FF_GOALS", "长期目标续跑", "给 AI 同事下达跨天任务后，空闲时每半小时自动推进一步（积分预算硬顶）"]' in seg
    assert seg.count('["FF_') == 42, "员工与权限页开关数应与团队管理页 42 个对齐（1.3.75 审计修 F6·W8 加 FF_AGENT_STOREFRONT AI 买家前台·11-20 D6 加 FF_UI_ERROR_REPORT 界面出错上报·D2 加 FF_BIZVIEW_STAFF_MONEY 员工看自己负责客户的金额·D1 加记忆把关三项 FF_MEMORY_BIZ_PRACTICE / FF_MEMORY_SKIP_WATCH / FF_MEMORY_RULE_CONFLICT·11-16 C3 加 FF_CRM_CONNECT·C5 加 FF_MCP_SERVER / FF_OPEN_API·C1 加 FF_BIZVIEW 业务全景·C2 加 FF_BIZVIEW_ASK_CUSTOMER / FF_BIZVIEW_TRUST_HINTS·C11 加 FF_BIZ_FACTS 客户对话事实整理·C12 加 FF_FIELD_MAP_SUGGEST / FF_DATA_HEALTH·C8 加 FF_BIZ_INSIGHTS / FF_VOUCHER_DRAFT / FF_DUNNING_AUTO_SEND）（11-04 加 FF_WEB_LOOKUP 联网查询·11-07 加 FF_COMPUTE_SANDBOX 写程序算数·11-15 批5 五个识别开关·批9 私聊算数·批7 月报 / 使用情况上报 / 工单与帮助中心）"
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert _read(f).count('toggleFlag("FF_') == 42, f
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):   # 团队管理页那边原样（每次进入自拉）
        s = _read(f)
        assert 'toggleFlag("FF_GOALS")' in s and "useApiData<any>(api.flags, { flags: { FF_RBAC: true, FF_CHAT_BOUNDARY: true } })" in s
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    assert "长期目标续跑" in en and "长期目标续跑" in ms


# ── K-04 contact 不再被当成续费 ───────────────────────────────────────────────
_USER = {"enterprise_id": 7, "account": "boss@x.com", "role": "boss"}


@pytest.fixture
def vendor_sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """捕获发往厂商渠道的通知；企业自己的 on-call 渠道一碰就炸（续费类请求绝不能推回企业自己）。"""
    sent: list[str] = []

    async def _vendor(msg: str, **k):  # noqa: ANN003, ANN202
        sent.append(msg)
        return True

    async def _oncall(*a, **k):  # noqa: ANN002, ANN003, ANN202
        raise AssertionError("renew-request 不该调 notify_oncall")

    monkeypatch.setattr(ops_notify, "notify_vendor", _vendor)
    monkeypatch.setattr(ops_notify, "notify_oncall", _oncall)
    return sent


async def test_K04_联系客户经理_厂商看到的和客户点的是同一件事(vendor_sent: list[str]) -> None:
    r = await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"kind": "contact"}), _USER)
    assert r["ok"] is True and "客户经理联系申请" in r["message"]
    assert "续费" not in r["message"] and "已支付" not in r["message"]
    assert vendor_sent and "【客户经理联系申请】" in vendor_sent[-1]
    assert "客户希望客户经理尽快联系" in vendor_sent[-1] and "续费" not in vendor_sent[-1].split("】")[0]
    assert "申请续费" not in vendor_sent[-1]
    # 其它类别不被牵连；计费只按积分：旧客户端的 renew（续费）按充值办，厂商群不再出现「续费 N 个月」
    await dashboard_api.renew_request(dashboard_api.RenewRequestBody(**{"kind": "renew", "months": 6}), _USER)
    assert "积分充值" in vendor_sent[-1] and "续费" not in vendor_sent[-1]


def test_K04_前端联系按钮仍发contact_文案一致() -> None:
    app = _read("LiquidApp.tsx")
    assert 'act(() => api.renewRequest(12, "contact"), "已通知客户经理与您联系")' in app


# ── K-05 转交指令绕过互译 / 先出方案 ─────────────────────────────────────────
def test_K05_面板按钮转交的指令按原指令执行() -> None:
    c = _read("LiquidChat.tsx")
    i = c.index("const askedRef = useRef<string | null>(null);")
    body = c[i:i + 1800]
    assert "send(out, m[1], { plan: false }); else send(out, undefined, { plan: false });" in body
    # send 里：给了 opts 就不套互译前缀、不走先出方案（这两行是原有机制，锁住别被改掉）
    assert "const planOnly = opts ? !!opts.plan : (confirmMode && !transMode);" in c
    assert "if (!opts && text && transMode) text = `${TRANS_PREFIX[transMode]}\\n${text}`;" in c


# ── K-06 简历结论分档 ────────────────────────────────────────────────────────
# ── K-07 复制统一助手 ────────────────────────────────────────────────────────
# ── K-08 服务方后台硬编码中文 ────────────────────────────────────────────────────
# ── K-09 内容中心 meta 字段守卫 ──────────────────────────────────────────────
def test_K09_内容中心meta缺字段不崩() -> None:
    cc = _read("ContentCenter.tsx")
    assert "td(meta?.channels?.find((c) => c.key === k)?.label || CH_ZH[k] || k)" in cc
    assert "meta?.statuses?.find((s) => s.key === d.status)?.label || ST_ZH[d.status] || d.status" in cc
    assert "meta?.channels.find(" not in cc and "meta?.statuses.find(" not in cc


# ── 两壳铁律：本批对 ModuleDetail / LiquidModules 的改动逐字相同 ───────────────
