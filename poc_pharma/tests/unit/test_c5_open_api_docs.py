"""开放接口公开文档。

锁住：① 产品内说明（三语）与真实 /v1 路由一一对应（加接口忘了写说明就红）；② 文档 / 说明 / 导出的 OpenAPI 子集都不出现模型名、厂商名、
tokens、美元；③ 导出子集只含 /v1、带钥匙认证与统一错误结构、引用闭包完整；④ 文档里每个接口都写到；⑤ 说明接口只给老板。"""
from __future__ import annotations

import inspect
import json
import re
import sys
from pathlib import Path

from poc_pharma import open_api
from poc_pharma.shared import open_api_catalog as cat

ROOT = Path(__file__).resolve().parents[3]
BANNED = re.compile(r"(?i)claude|anthropic|openai|\bgpt|gemini|haiku|sonnet|opus|tokens?\b|美元|\bUSD\b")


def _routes() -> set[tuple[str, str]]:
    out = set()
    for r in open_api.router.routes:
        for m in getattr(r, "methods", set()) or set():
            if m in ("GET", "POST", "DELETE"):
                out.add((m, r.path))
    return out


def test_产品内说明与真实路由一一对应() -> None:
    cat_set = {(m, p) for m, p, _s, _d, _b in cat.ENDPOINTS}
    assert cat_set == _routes()
    for _m, _p, scope, desc, bill in cat.ENDPOINTS:
        assert set(desc) == {"zh", "en", "ms"} and bill in cat.BILLING
        assert scope == "" or scope in open_api.ok.SCOPES


def test_三语说明_不出现模型名厂商名() -> None:
    for lang in ("zh", "en", "ms"):
        v = cat.view(lang, "https://x.example")
        assert not BANNED.search(json.dumps(v, ensure_ascii=False)), lang
        assert all(e["desc"] and e["billing"] for e in v["endpoints"])
    for f in ("open_api.py", "open_api_admin.py", "shared/open_api_keys.py", "shared/open_api_jobs.py",
              "shared/open_api_safety.py", "shared/open_api_catalog.py"):
        src = (ROOT / "poc_pharma" / f).read_text(encoding="utf-8")
        assert not re.search(r"(?i)claude|anthropic|openai|haiku|sonnet|opus", src), f


def test_示例_curl单引号里没有撇号() -> None:
    for lang in ("zh", "en", "ms"):
        curl = cat.examples("https://x.example", lang)["curl"]
        body = curl.split("-d '", 1)[1].rsplit("'", 1)[0]
        assert "'" not in body and json.loads(body)["message"]


def test_文档每个接口都写到_不出现模型名() -> None:
    doc = (ROOT / "docs" / "开放接口_API文档.md").read_text(encoding="utf-8")
    for _m, p in _routes():
        assert p in doc, p
    for code in ("rate_min", "no_points", "use_async", "self_approve", "X-Lucia-Signature", "job.finished",
                 "approval.decided"):
        assert code in doc
    assert not BANNED.search(doc)


def test_导出的OpenAPI子集_只含v1_带认证_引用闭包完整(monkeypatch) -> None:  # noqa: ANN001
    sys.path.insert(0, str(ROOT / "scripts"))
    import export_open_api_v1 as ex

    from poc_pharma.main import app
    sub = ex.subset(app.openapi())
    assert sub["paths"] and all(p.startswith("/v1/") for p in sub["paths"])
    assert {p for _m, p in _routes()} == set(sub["paths"])
    assert sub["components"]["securitySchemes"]["LuciaKey"]["scheme"] == "bearer"
    refs: set[str] = set()
    ex._refs(sub, refs)
    assert refs <= set(sub["components"]["schemas"])
    assert "OpenApiError" in sub["components"]["schemas"]
    assert not BANNED.search(json.dumps(sub, ensure_ascii=False))
    committed = json.loads((ROOT / "docs" / "open_api_v1.json").read_text(encoding="utf-8"))
    assert set(committed["paths"]) == set(sub["paths"])          # 提交进仓库的那份没落后


def test_说明接口只给老板() -> None:
    from poc_pharma import open_api_admin as adm
    assert "Depends(_boss_only)" in inspect.getsource(adm.open_api_docs)
