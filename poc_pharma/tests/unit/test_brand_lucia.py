"""品牌 Lucia 迁移行为锁。

口径：显示名/资产名/包名=Lucia；appId/qk_键/存量子域=不动；发布端 lucia 优先 lucia 兜底。"""
from __future__ import annotations

import pathlib

_REPO = pathlib.Path(__file__).resolve().parents[3]
_ROOT = _REPO / "poc_pharma"


def test_品牌_新客户隧道前缀lucia_存量不动() -> None:
    wa = (_ROOT / "shared" / "webauth.py").read_text()
    assert 'provision_tunnel(f"lucia-{int(enterprise_id)}")' in wa
    assert "存量" in wa.split('provision_tunnel(f"lucia-', 1)[1][:120], "注释须写明只影响新开通"


def test_品牌_桌面userData钉扎_禁迁移禁改名() -> None:
    """定案：productName 不进 asar，app.name 恒为"frontend"，userData 恒为 <appData>/frontend——数据天然连续，任何「迁移」都是
    在制造搬家。"""
    mc = (_REPO / "frontend" / "electron" / "main.cjs").read_text()
    code = "\n".join(ln for ln in mc.splitlines() if not ln.lstrip().startswith("//"))
    assert "app.setName" not in code and 'setPath("userData"' not in code, \
        "改 app 名/userData 路径=把存量用户切到空目录·登录态全丢"
    assert "frontend" in mc.split("数据目录结论", 1)[1][:600], "钉扎注释须在场（防后人好心加迁移）"
    pkg = (_REPO / "frontend" / "package.json").read_text()
    assert "extraMetadata" not in pkg, "extraMetadata.productName 会改打包后 app.name=真搬家"


# ── 补锁（三路审计对穿后）──────────────────────────────
