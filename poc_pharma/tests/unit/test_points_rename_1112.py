"""「我的订阅」改名「我的积分」。

计费只按积分之后这一页早就只有积分（余额 / 约可用天数 / 近 30 天 / 钱花在哪 / 充值 / 兑换 / 明细），名字还叫「订阅」会误导。锁住：
① 界面（客户界面 + 2.0 外壳 + 两壳老面板 + 原型页 + 服务方后台 + 三语与服务方后台词典）扫不到旧名，唯一例外是旧名映射表那一行；
② 旧页名能落到新页：所有 setPage 都经 canonPage（老同事回复里的「打开」按钮 / 旧通知 / 别处按名字跳转不会跳空页）；
③ 英文 / 马来语叫「My points」/「Mata Saya」；
④ Nova / Esther「Lucia 怎么用」写的真实菜单路径、后端发给客户的话术、客户 / 厂商手册（含 PDF）都跟着改了。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]          # poc_pharma/
REPO = ROOT.parent
SRC = REPO / "frontend" / "src"
OLD, NEW = "我的订阅", "我的积分"
LEGACY_LINE = 'const LEGACY_PAGE: Record<string, string> = { "我的订阅": "我的积分" };'


def test_界面扫不到旧名_只剩旧名映射那一行() -> None:
    hits = []
    for f in sorted(SRC.glob("*.ts*")) + sorted(SRC.glob("*.css")):
        if f.name == "api-types.gen.ts":       # 生成文件（OpenAPI 文档串）·下面单独查
            continue
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if OLD in line and line.strip() != LEGACY_LINE:
                hits.append(f"{f.name}:{i}: {line.strip()[:80]}")
    assert not hits, "界面里还有旧名：\n" + "\n".join(hits)
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert app.count(LEGACY_LINE) == 1
    assert OLD not in (SRC / "api-types.gen.ts").read_text(encoding="utf-8")   # 接口文档串也跟着改了


def test_新页名在侧栏_权限表_图标表_通知跳转_页体都对上() -> None:
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert '"安全值守", "成本与用量", "我的积分"] }' in app                    # 侧栏「管理」组
    assert '"行为监控": ["boss"], "我的积分": ["boss"],' in app                  # 只给老板
    assert '"我的积分": "M3 6h18v12H3zM3 10h18M7 15h3"' in app                   # 图标
    assert 'billing: "我的积分"' in app                                          # 通知点击跳页
    assert 'case "我的积分": {' in app                                           # 页体
    assert 'setPage("我的积分")' in app                                          # 侧栏积分卡「去看看」
    chat = (SRC / "LiquidChat.tsx").read_text(encoding="utf-8")
    # 起对话中枢的上传提示搬进共用钩子 chatAttach（拖放 / 「+」/ 粘贴同一条路）
    att = (SRC / "chatAttach.tsx").read_text(encoding="utf-8")
    assert 'goPage("我的积分")' in chat and 't("积分不足，请到「我的积分」充值后再传附件")' in att
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert 'sub: "我的积分"' in (SRC / f).read_text(encoding="utf-8"), f
    assert 't("我的积分")' in (SRC / "ModuleDeck.tsx").read_text(encoding="utf-8")
    proto = (SRC / "IntroPreview.tsx").read_text(encoding="utf-8")
    assert 'case "我的积分": return (<>' in proto and 'setPage("我的积分")' in proto


def test_旧页名一律经canonPage落到新页() -> None:
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert "const canonPage = (p: string): string => LEGACY_PAGE[p] || p;" in app
    assert "const setPage = useMemo(() => (p: string) => setPageRaw(canonPage(p)), []);" in app
    assert app.count("setPageRaw(") == 1, "绕过 canonPage 直接改页名=旧名会跳空页"
    assert "const [page, setPage] = useState(" not in app


def test_旧页名映射_真跑一遍() -> None:
    """把映射表那两行抠出来用 node 真跑：旧名 → 新名，其它页名原样。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node")
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    canon = next(ln for ln in app.splitlines() if ln.startswith("const canonPage"))
    js = (LEGACY_LINE.replace(": Record<string, string>", "") + "\n"
          + canon.replace("(p: string): string", "(p)") + "\n"
          + 'console.log(JSON.stringify(["我的订阅", "我的积分", "经营概览", "价格管理"].map(canonPage)));')
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == ["我的积分", "我的积分", "经营概览", "价格管理"]


def _keys(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', (SRC / name).read_text(encoding="utf-8")):
        try:
            out[json.loads(m.group(1))] = json.loads(m.group(2))
        except ValueError:
            pass
    return out
