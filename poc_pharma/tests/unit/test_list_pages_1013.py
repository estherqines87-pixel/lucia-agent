"""前端行为用源码锁（与 test_ui_motion_rollout 同法）。"""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


# ---------- 台账与价格：翻页合并 ----------

def test_浅色合并成一页_价格管理旧跳转照常可用() -> None:
    app = _read("LiquidApp.tsx")
    assert 'const pageKey = !dark && page === "价格管理" ? "台账中心" : page;' in app
    assert "switch (pageKey) {" in app and "usePageLeave(pageKey)" in app       # 两页之间翻动不触发整页淡出重挂
    assert '(dark || it !== "价格管理")' in app                                    # 浅色侧栏不再单列价格管理
    assert 'onIndex={(i) => setPage(i ? "价格管理" : "台账中心")}' in app
    assert 'NOTIFY_PAGE' in app and 'prices: "价格管理"' in app                    # 通知跳价格仍落到第 2 页
    assert '{ key: "prices", title: t("价格管理"), render: () => panelWrap("prices") }' in app   # 价格页=原真身零改动


def test_价格页仍只给老板经理_深色主题原样两页() -> None:
    app = _read("LiquidApp.tsx")
    assert 'const priceOk = MENU_ROLES["价格管理"].includes(myRole);' in app
    assert "if (dark || !priceOk) return ledgerBody;" in app
    assert '"价格管理": ["boss", "manager"]' in app


def test_翻页_只在翻动时加位移模糊_停下恢复普通排版() -> None:
    s = _read("PageFlip.tsx")
    assert "style={anim ? { transform: `translateX(${railX}%)` } : undefined}" in s   # 停下后祖先无 transform（页内弹窗 fixed 定位正常）
    assert 'style={shown(i) ? undefined : { display: "none" }}' in s                 # 不在当前的页隐藏但保留状态
    assert "seen[i] || i === cur ? p.render() : null" in s                            # 没打开过的页不挂载
    assert "canScrollX(" in s                                                         # 宽表格自己横滚时不抢手势
    assert "prefers-reduced-motion: reduce" in s
    css = _read("buttons.css")
    assert ".qk-flip-track.moving .qk-flip-page:not(.cur) { opacity: .2; filter: blur(10px)" in css
    assert ".qk-flip-track.moving { overflow: hidden;" in css


def test_翻页栏毛玻璃_底色几乎不透明_不加颗粒() -> None:
    css = _read("buttons.css")
    bar = css[css.index(".qk-flip-bar {"):css.index(".qk-flip-sw {")]
    alpha = float(re.search(r"rgba\(255, 255, 255, (\.\d+)\) 0%", bar).group(1))
    assert alpha >= .9                       # 虚化失效也不透字
    assert "backdrop-filter: blur(" in bar
    assert "noise" not in bar and "url(" not in bar   # 不加颗粒/噪点纹理（禁「代码质感」）


# ---------- 其他列表页按审批记录样式（RecList 公共骨架） ----------

def test_公共骨架_筛选带数量_按天分组前先按时间排() -> None:
    k = _read("listKit.tsx")
    assert "export function RecList<T>(" in k and "groupByDay(list, ts)" in k
    assert ".sort((a, b) => (b.d - a.d) || (a.i - b.i))" in k        # 后端不按时间给也不会出现「今天/10月4日/昨天」乱序
    assert "const showF = opts.length > 2;" in k                       # 不足两档不出筛选
    assert 'className="qs qk-rec" style={style}' in k                  # 老面板拷贝传各壳色值


def test_浅色各页列表都换成统一骨架_深色原样() -> None:
    app = _read("LiquidApp.tsx")
    for k in ('order={[["in", "收入"], ["out", "支出"]]}',              # 积分明细 + 全部流水
              'order={[["warn", "需关注"], ["ok", "正常"]]}',            # 行为监控名单
              'order={[["run", "进行中"], ["done", "已完成"]]}',         # 项目交付
              # 团队成员（多一档「已停用」）
              'order={[["pending", "待审批"], ["bound", "已绑飞书"], ["unbound", "未绑飞书"], ["disabled", "已停用"]]}'):
        assert k in app, k
    assert app.count("{dark && ") >= 5                                  # 深色主题保留原来的行


def test_两份老面板拷贝同处同改() -> None:
    a, b = _read("ModuleDetail.tsx"), _read("LiquidModules.tsx")
    for k in ('order={[["VIP", "VIP"], ["老客", "老客"], ["新客", "新客"], ["流失", "流失"]]}',   # 客户名册
              "(assetData?.recent || assetData?.assets || [])",                                    # 团队资产
              "ts={(c: any) => c.last_at}",                                                        # 历史会话
              "ts={(b: any) => b.created_at}",                                                     # 最近导入
              "const ORDER_ST_ZH: Record<string, string> =",                                       # 经营周报订单状态
              "{person(h.changed_by) ? `${td(person(h.changed_by))} · ` : \"\"}"):                  # 价格历史改价人
        assert a.count(k) == 1 and b.count(k) == 1, k


def test_修掉的三个数据bug() -> None:
    app = _read("LiquidApp.tsx")
    assert "String(r.at || r.ts || \"\").slice(5, 10)" in app            # 积分明细：后端字段是 at（原读 ts=日期恒空）
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):                 # 团队资产：后端回 recent/use_count/total（原读 assets=恒空）
        s = _read(f)
        assert "assetData?.recent" in s and "a.use_count ?? a.reuse" in s
    assert "<MonitorDetail key={k} initialView=" in _read("LiquidModules.tsx")   # 行为监控三个子视图互切原来不换页


def test_机器编号一律不露() -> None:
    app = _read("LiquidApp.tsx")
    assert "{person(pp.name) || t(\"未登记的员工\")}" in app               # 监控明细
    assert "person(pp.name) || person(pp.operator_name) || t(\"未登记的员工\")" in app   # 行为监控名单（原回落 operator=open_id）
    assert "pp.name || pp.open_id" not in app
    g = _read("GoalsPanel.tsx")
    assert "{person(c.by) || \"—\"}" in g                                 # 开关改动记录
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert "person(a.created_by)" in _read(f)                         # 团队资产创建人


def test_通知中心_分段筛选与按天分组() -> None:
    n = _read("NotifyPanel.tsx")
    assert '<SegSlide size="sm" value={tab} options={tabs}' in n
    assert "groupByDay(fresh, (n) => n.ts || null)" in n
    assert 'useEffect(() => { if (!tabs.some(([k]) => k === tab)) setTab("all"); });' in n
