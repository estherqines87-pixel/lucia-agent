# ruff: noqa: N802
"""公开演示版（官网 demo 子域·npm run build:demo → frontend/dist-demo/）。

任何人打开网址直接进装满演示数据的工作台（老板视角），不注册、不登录、绝不向任何后端发请求。开关是构建变量
VITE_PUBLIC_DEMO=1（vite.config.ts 把它 define 成字面量 __PUBLIC_DEMO__），关着时所有演示版分支在压缩阶段折叠掉——正常
构建产物与改动前相比只多了三条词典译文（正常版 / 客户版逐文件对比，抹掉文件名哈希后其余逐字节相同）。

锁：① 开关只认字面量 "1"、开着强制客户版剥离 + 后端地址为空 + 产物进 dist-demo + 产物闸查后端地址 + 页面多一条内容安全策略；
② 数据层地址在演示版恒为空（不读本机记住的地址 / 登录凭据）；③ 断网闸是 main.tsx 第一个 import、五种出网方式都拦；
④ 演示版只挂 2.0 外壳 + 横幅，开场过后直接进工作台、不走登录卡；⑤ 账户类入口（退出登录 / 个人资料 / 改密码 / 二次验证 /
绑定 / 兑换 / 充值 / 反馈 / 邀请）只提示「演示版不可用」，没有假成功；⑥ 「预约演示」链接是构建变量、默认占位地址，
不写死真实域名；⑦ 演示版分支一律写成能折叠的形状（if (__PUBLIC_DEMO__) {…} / __PUBLIC_DEMO__ ? 演示 : 原样）。
"""
from __future__ import annotations

import re
from pathlib import Path

FE = Path(__file__).resolve().parents[3] / "frontend"
SRC = FE / "src"


def _r(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_2_数据层_演示版地址与凭据恒为空() -> None:
    api = _r("api.ts")
    assert 'let API_BASE: string = __PUBLIC_DEMO__ ? "" : (() => {' in api
    assert 'try { _token = __PUBLIC_DEMO__ ? "" : localStorage.getItem(TOKEN_KEY) || ""; }' in api
    i = api.index("export function setApiBase(")
    assert "if (__PUBLIC_DEMO__) return;" in api[i:i + 200]


def test_3_断网闸_第一个import_五种出网方式都拦() -> None:
    main = _r("main.tsx")
    first = next(ln for ln in main.splitlines() if ln.startswith("import "))
    assert first == 'import "./publicDemoGuard";'
    g = _r("publicDemoGuard.ts")
    assert g.count("if (__PUBLIC_DEMO__) {") == 1 and "\nexport {};" in g             # 正常构建整段折叠、文件为空
    assert not re.search(r"^\s*import\b|\bimport\s*\(", g, flags=re.M)              # 不依赖任何模块（保证最先求值）
    for k in ("window.fetch =", "XP.open =", "XP.send =", "nav.sendBeacon =", "(window as any).WebSocket =", "(window as any).EventSource ="):
        assert k in g, k
    assert 'u.origin !== window.location.origin' in g and "/\\/api\\//i.test(u.pathname)" in g


def test_5_账户类入口只提示演示版不可用_没有假成功() -> None:
    app = _r("LiquidApp.tsx")
    na = "if (__PUBLIC_DEMO__) { demoUnavailable(); return; }"
    i = app.index("const openClaim = async () => {")
    assert na in app[i:i + 120]                                                     # 绑定飞书
    assert 'if (tg === "@pw") { ' + na in app                                       # 对话里「打开改密码」
    assert '"去修改", () => { ' + na in app                                         # 设置 › 账号与安全
    assert "{__PUBLIC_DEMO__ ? null : <Row2 i={7}>" in app                          # 设置页「退出登录」整行不出现
    assert 'const logout = () => { ' + na in app
    assert '(__PUBLIC_DEMO__ ? [["设置", () => { setUser(false); setPage("设置"); }]]' in app   # 用户菜单只剩「设置」
    assert "const copyInvite = () => { " + na in app                                # 邀请员工
    assert app.count(na) >= 9
    i = app.index("const sendFb = async () => {")
    assert na in app[i:i + 260]                                                     # 意见反馈
    assert '"充值", demo ? (__PUBLIC_DEMO__ ? demoUnavailable : () => act(' in app
    assert "onClick={__PUBLIC_DEMO__ ? demoUnavailable : () => act(() => api.renewRequest(12, \"contact\")" in app
    prof = _r("ProfilePage.tsx")
    i = prof.index("export function openProfilePanel(")
    assert "if (__PUBLIC_DEMO__) { demoUnavailable(); return () => {}; }" in prof[i:i + 300]   # 个人资料 / 账户 / 二次验证 / 设备
    wal = _r("WalletCard.tsx")
    assert wal.count(na) == 2                                                       # 兑换 / 通知服务台
    fb = _r("feedback.ts")
    assert 'demo: __PUBLIC_DEMO__ ? "演示版不可用" : "反馈已提交（演示）",' in fb


def test_6_横幅三语_预约链接是构建变量_默认占位() -> None:
    pd = _r("publicDemo.tsx")
    assert 'export const DEMO_BOOK_URL: string = __DEMO_BOOK_URL__;' in pd
    assert 't("演示数据 · 所有操作都不会保存")' in pd and 't("预约演示")' in pd and 't("演示版不可用")' in pd
    assert "useLang();" in pd                                                       # 切语言即时跟随
    assert 'rel="noopener noreferrer"' in pd
    assert not re.search(r"https?://", pd)                                          # 源码里不写任何真实地址
    cfg = (FE / "vite.config.ts").read_text(encoding="utf-8")
    assert "String(process.env.VITE_DEMO_BOOK_URL) : 'https://example.com'" in cfg
    for d in ("i18n_en.ts", "i18n_ms.ts"):
        s = _r(d)
        for k in ("演示数据 · 所有操作都不会保存", "预约演示", "演示版不可用"):
            assert s.count(f'"{k}":') == 1, (d, k)


def test_7_演示版分支都写成能折叠的形状() -> None:
    """关着时 __PUBLIC_DEMO__ = false：只许 `if (__PUBLIC_DEMO__) {…}`（整段删掉）或 `__PUBLIC_DEMO__ ? 演示 : 原样`（只剩原样）
    或 `(__PUBLIC_DEMO__ ? false : x)`——不许 `!__PUBLIC_DEMO__ && …` / `__PUBLIC_DEMO__ && …` 这种会留下残渣、改变正常构建产物的写法。"""
    bad: list[str] = []
    for p in SRC.rglob("*"):
        if p.suffix not in (".ts", ".tsx") or p.name == "vite-env.d.ts":
            continue
        for n, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            code = ln.split("//")[0]
            for m in re.finditer(r"__PUBLIC_DEMO__", code):
                before, after = code[:m.start()].rstrip(), code[m.end():].lstrip()
                ok = (before.endswith("if (") and after.startswith(")")) \
                    or (before.endswith(("(", "=", ":", "{")) and after.startswith("?"))
                if not ok:
                    bad.append(f"{p.name}:{n}: {ln.strip()[:100]}")
    assert not bad, "演示版分支写法不能折叠：\n" + "\n".join(bad)
