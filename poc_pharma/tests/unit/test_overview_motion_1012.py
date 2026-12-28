"""三张截图后的一批：
① 经营概览客户主角卡「里面的粒子做成动态的」+ 宽屏中间空白 → 星图常动 + 中间客户分布条；
② 第二排「这里也是」→ 营收柱/销售排行数据动画（滚到眼前才播）；
③ 「审批记录这种页面怎么做才会更美观」→ 列表页统一做法（按天分组/类型标签/头像/筛选/箭头）+ 机器编号绝不给人看。
前端行为用源码锁（与 test_ui_motion_rollout 同法）；后端提交人换名用真函数 + 假库实测。"""
from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Any

import pytest

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


# ---------- ① 客户主角卡：星图常动、不空转、不造数 ----------

def test_星图粒子沿轨道持续流动_内圈快外圈慢() -> None:
    s = _read("OverviewHero.tsx")
    ws = [float(x) for x in re.findall(r'k: "[^"]+", r: \[[^\]]+\], w: ([\d.]+)', s)]
    assert len(ws) == 4 and ws == sorted(ws, reverse=True) and ws[-1] > 0, ws   # VIP→流失 角速度递减且都在动
    assert "p.a + s * TIERS[p.ti].w * p.v" in s            # 每个客户点按本档角速度绕行
    assert "Math.sin(s * 1.6 + p.ph)" in s                 # 轻微闪烁
    assert "rot = s * TIERS[o.ti].w * .3" in s             # 轨道点阵慢转


def test_星图不在屏幕上就停画_减少动态效果时静止() -> None:
    s = _read("OverviewHero.tsx")
    assert "IntersectionObserver" in s and "visibilitychange" in s
    assert "if (onScreen && !document.hidden && !reduce) raf = requestAnimationFrame(frame);" in s
    assert "prefers-reduced-motion: reduce" in s


def test_名牌轮播只挂真实客户名_避开圈层名字() -> None:
    s = _read("OverviewHero.tsx")
    assert "tagName.current.textContent = td(who.name)" in s
    assert "> .75) break;" in s                            # 跳过顶部圈层名字附近的点
    assert 'TIERS[p.ti].k === "流失"' in s and "const spot = risk.length ? risk" in s


def test_分布条数字来自名册计数_没客户不画假点() -> None:
    s = _read("OverviewHero.tsx")
    assert '<CountUp text={String(cnt[tr.k])}' in s
    assert "{total > 0 && (" in s                          # 没有客户就不出分布条
    assert 't("暂无客户数据")' in s
    assert "Math.random" not in s                          # 星图位置用固定种子，不随机造数


def test_主角卡宽屏三栏_按卡片宽度换栏() -> None:
    css = _read("buttons.css")
    assert "container-type: inline-size" in css
    assert "@container (max-width: 980px)" in css and "@container (max-width: 600px)" in css
    assert ".qk-hero-m {" in css


# ---------- ② 第二排数据动画：只给浅色外壳、滚到眼前才播 ----------

def test_营收柱与排行条_滚到眼前才开播() -> None:
    s = _read("OverviewCharts.tsx")
    assert "new IntersectionObserver" in s
    css = _read("buttons.css")
    assert ".qk-bars:not(.in) .qk-bar .col b" in css and "animation-play-state: paused" in css
    app = _read("LiquidApp.tsx")
    # 浅色外壳的营收图换成点阵粒子图（DotMatrix·同样滚到眼前才亮）；暖金老版原样
    assert "dark ? <Bars vals={months}" in app and "<DotMatrix vals={months} labels={mLabels} />" in app
    assert "<RankName name=" in app and "<InViewCount text=" in app


def test_团队动态日期不折行() -> None:
    app = _read("LiquidApp.tsx")
    assert 'flex: "0 0 auto", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>{t(String(r.t))}' in app


# ---------- ③ 列表页统一做法 + 机器编号不露 ----------

def test_审批记录_按天分组_类型标签_筛选_箭头() -> None:
    s = _read("ApprovalSheets.tsx")
    assert "groups.push({ key, label: dayLabel(d), rows: [it] })" in s
    assert 'className="qs-kind"' in s and "splitKind(" in s
    assert "<SegSlide size=\"sm\" value={flt}" in s
    assert "onClick={() => setOpen(it)} go" in s
    sysui = _read("SysUI.tsx")
    assert 'go && onClick ? <span className="qs-row-go"' in sysui


def test_前端兜底_飞书机器编号一律不显示() -> None:
    s = _read("ApprovalSheets.tsx")
    m = re.search(r"const MACHINE = (/.+/i);", _read("listKit.tsx"))   # 公共小件搬到 listKit
    assert m
    rx = re.compile(m.group(1)[1:-2], re.I)
    assert rx.match("ou_582f763fcf87bfb4be8ad9e70dab603a")
    assert not rx.match("李娜") and not rx.match("Zhang San")
    assert '["提交人", td(person(it.requester)) || "—"]' in s     # 人名也过翻译（英/马界面显示译名）
    assert "rq = person(it.requester)" in s


def test_明细表_状态做成胶囊_客户构成可按分级筛选() -> None:
    app = _read("LiquidApp.tsx")
    assert 'file: "客户构成", pill: 1, facet: 1' in app
    # 订单明细分「今日/本月/近 30 天」三种，文件名跟标题走；状态胶囊列与自适应列不变
    assert 'file: title, pill: 5, fit: [0, 1, 3]' in app
    assert 'className="qk-sheet-t"' in app


async def test_后端_审批列表提交人换成员工姓名_查不到就留空(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import approval_gate, rbac

    oid_known, oid_unknown = "ou_582f763fcf87bfb4be8ad9e70dab603a", "ou_ffffffffffffffffffffffffffffffff"
    rows = [
        {"ticket_id": 3, "status": "PENDING", "agent": "sales", "task_text": "t", "reason": "r", "requester": oid_known},
        {"ticket_id": 2, "status": "APPROVED", "agent": "sales", "task_text": "t", "reason": "r", "requester": oid_unknown},
        {"ticket_id": 1, "status": "REJECTED", "agent": "client", "task_text": "t", "reason": "r", "requester": "李娜"},
    ]

    async def _list(status: Any, eid: Any = None) -> list[dict[str, Any]]:
        return rows

    seen: dict[str, Any] = {}

    class _Conn:
        async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
            seen["sql"], seen["args"] = sql, a
            return [{"feishu_open_id": oid_known, "name": "王磊"}] if oid_known in a[0] else []

    @contextlib.asynccontextmanager
    async def _gc(*_a: Any, **_k: Any):  # type: ignore[no-untyped-def]
        yield _Conn()

    monkeypatch.setattr(approval_gate, "list_requests", _list)
    monkeypatch.setattr(d.db_client, "get_connection", _gc)
    monkeypatch.setattr(rbac, "name_of", lambda _o: "")
    out = await d.approvals_list(all=1, user={"enterprise_id": 7, "role": "boss"})   # 角色空不再当老板
    got = {it["ticket"]: it["requester"] for it in out["items"]}
    assert got == {3: "王磊", 2: "", 1: "李娜"}
    assert "enterprise_id = $2" in seen["sql"] and seen["args"][1] == 7   # 多租户只查本企业
    assert not any(re.match(r"^o[unc]_", str(v)) for v in got.values())


async def test_后端_查名失败也不影响审批列表(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import approval_gate

    async def _list(status: Any, eid: Any = None) -> list[dict[str, Any]]:
        return [{"ticket_id": 9, "status": "PENDING", "agent": "sales", "task_text": "t", "reason": "r",
                 "requester": "ou_582f763fcf87bfb4be8ad9e70dab603a"}]

    @contextlib.asynccontextmanager
    async def _boom(*_a: Any, **_k: Any):  # type: ignore[no-untyped-def]
        raise RuntimeError("db down")
        yield  # pragma: no cover

    monkeypatch.setattr(approval_gate, "list_requests", _list)
    monkeypatch.setattr(d.db_client, "get_connection", _boom)
    out = await d.approvals_list(all=0, user={"enterprise_id": None, "role": "boss"})
    assert out["items"][0]["requester"] == "" and out["pending"] == 1


# ---------- ④ 对话中枢会话栏：与左侧导航同款弹出 ----------

def test_会话栏_滑动高光与左侧弹出预览卡() -> None:
    chat = _read("LiquidChat.tsx")
    assert '<SideGlide host={convBox} info={convInfo} enabled={!dark} label={(k) => k} sel=".qk-cv" side="left" />' in chat
    assert "data-nav={c.id}" in chat and "data-nav={`agent:${k}`}" in chat
    assert "label: dayLabel(d), rows: [c]" in chat            # 按天分组
    assert 'className="qk-cv-x"' in chat and "void delConv(c.id)" in chat   # 删除仍走二次确认
    glide = _read("SideGlide.tsx")
    assert 'side === "left" ? window.innerWidth - b.left + 10 : b.right + 10' in glide
    assert "closest<HTMLElement>(sel)" in glide


def test_会话预览卡只放本机真实会话内容() -> None:
    chat = _read("LiquidChat.tsx")
    i = chat.index("const convInfo = (k: string): NavInfo | null => {")
    body = chat[i:i + 1400]
    assert "convs.find((x) => x.id === k)" in body and "ms.length" in body
    assert "api." not in body                                   # 不为预览额外发请求、不编数据


def test_删除按钮触屏常显_悬停才出现() -> None:
    css = _read("buttons.css")
    assert ".qk-cv:hover .qk-cv-x, .qk-cv.hov .qk-cv-x, .qk-cv:focus-within .qk-cv-x { opacity: 1;" in css
    assert "@media (hover: none) { .qk-cv-x { opacity: 1;" in css
    assert ".qk-navpop.l {" in css
