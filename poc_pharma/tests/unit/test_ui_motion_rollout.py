"""对话中枢思考胶囊只用真实信号、侧栏滑动高光+真实数据预览、四组筛选换分段滑块、开关果冻。"""
from __future__ import annotations

import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[3] / "frontend" / "src"
CHAT = (SRC / "LiquidChat.tsx").read_text(encoding="utf-8")
APP = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
MOD = (SRC / "LiquidModules.tsx").read_text(encoding="utf-8")
CSS = (SRC / "buttons.css").read_text(encoding="utf-8")
GLIDE = (SRC / "SideGlide.tsx").read_text(encoding="utf-8")


def test_think_island_driven_by_real_frames_only() -> None:
    assert "<ThinkIsland prev={think.prev} cur={think.cur} />" in CHAT
    # setThink 只出现在：发送开始 / plan 帧 / task_done 帧（不放定时器假进度）
    assert CHAT.count("setThink(") == 4
    assert "setInterval" not in CHAT[CHAT.index("const send = async"):CHAT.index("// 其它页面工具按钮转交来的指令")]


def test_sidebar_glide_wired_with_real_data_only() -> None:
    assert "<SideGlide host={navBoxRef} info={navInfo} enabled={!dark && !mobileNav}" in APP
    assert "data-nav={it}" in APP
    body = APP[APP.index("const navInfo = (it: string)"):APP.index("return { desc: t(d[0])")]
    assert "if (!demo) {" in body          # 演示态不放数字
    assert "window.clearTimeout(timers.current.dwell); setOpen(false);" in GLIDE   # 点击不残留弹出卡


def test_toggles_and_buttons_jelly_hooks() -> None:
    assert "qk-tg-k" in APP and "qk-tg-k" in MOD and ".qk-calm .qs-sw::after" in CSS
    assert 'className={dark ? undefined : "qk-obtn"} role="button"' in APP   # 顶栏图标


def test_third_batch_morph_wallet_hero_light_island() -> None:
    hero = (SRC / "OverviewHero.tsx").read_text(encoding="utf-8")
    wallet = (SRC / "WalletCard.tsx").read_text(encoding="utf-8")
    notify = (SRC / "NotifyPanel.tsx").read_text(encoding="utf-8")
    # 审批：批完原地变形显示结果再收走（两处）
    assert "<Morph k={decidedAppr[tk] || \"pending\"}>" in APP and "<Morph k={ds}>" in notify
    assert "!hiddenAppr[r.ticket]" in APP
    # 积分卡：真接口兑换 + 通知服务台
    assert "api.redeemCdk(c)" in wallet and 'api.renewRequest(12, "recharge")' in wallet
    # 主角卡：只用真实客户名册（演示态才用演示名册）；没有客户出空状态
    assert "api.vipCustomers()" in hero and "useState<Cust[] | null>(demo ? DEMO : null)" in hero
    assert "暂无客户数据" in hero
    # 思考气泡：浅色、放在回复将出现的位置（头像旁）
    assert ".ti { background: #fff;" in CSS
    i = CHAT.index("<ThinkIsland prev={think.prev} cur={think.cur} />")
    assert "<Ava k={typing === \"team\" ? \"nova\" : typing} />" in CHAT[i - 300:i]
    # 侧栏弹出卡几乎不透明（浏览器不支持虚化也不透字）
    pop = CSS[CSS.index(".qk-navpop {"):]
    alpha = float(re.search(r"background: linear-gradient\(160deg, rgba\(255, 255, 255, (\.\d+)\) 0%", pop).group(1))
    assert alpha >= .95   # 弹出卡几乎不透明（浏览器里虚化失效会透字）
