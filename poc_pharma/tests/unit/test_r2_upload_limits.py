"""凡带 UploadFile 的路由都必须登记上传上限（不登记 = main 2MB 全局上限 413）。

起因：照片、扫描件超过 2MB 一律被 413（同一个坑第四次）。
"""
from __future__ import annotations

import inspect
import re

import pytest
from fastapi.routing import APIRoute

_MiB = 1024 * 1024


@pytest.fixture(scope="module")
def m():
    from poc_pharma import main
    return main


def _upload_routes(app) -> list[str]:
    out = []
    for r in app.routes:
        if not isinstance(r, APIRoute):
            continue
        sig = inspect.signature(r.endpoint)
        if any("UploadFile" in str(p.annotation) for p in sig.parameters.values()):
            out.append(r.path)
    return out


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


def test_every_upload_route_registered(m):
    paths = _upload_routes(m.app)
    assert len(paths) >= 19, f"上传路由数量不对（枚举逻辑失效？）：{paths}"
    missing = [p for p in paths if m._main_cap_for(_concrete(p)) <= m._MAX_BODY_BYTES]
    assert not missing, f"这些上传接口没登记上限，超过 2MB 会被 413：{missing}"


def test_seven_new_and_three_old_endpoints(m):
    for p in ("/api/dashboard/doc/extract", "/api/dashboard/visual/similar", "/api/dashboard/visual/product",
              "/api/dashboard/visual/site-check", "/api/dashboard/erp/preview", "/api/dashboard/ecom/import/preview",
              "/api/dashboard/recon/import", "/api/dashboard/prices/import/preview",
              "/api/dashboard/org/import/upload", "/api/content/drafts/12/lut"):
        assert m._main_cap_for(p) > m._MAX_BODY_BYTES, p
    # 精确路径：前缀相同的别的接口不跟着放大
    assert m._main_cap_for("/api/dashboard/doc/extractx") == m._MAX_BODY_BYTES
    assert m._main_cap_for("/api/content/drafts/12/lut/x") == m._MAX_BODY_BYTES


def test_caps_not_below_endpoint_own_limits(m):
    from poc_pharma import doc_api, price_api, recognition_api
    from poc_pharma.shared import org_import, tabular, video_lut
    want = {
        "/api/dashboard/doc/extract": doc_api.MAX_INPUT,
        "/api/dashboard/visual/similar": recognition_api.MAX_IMG,
        "/api/dashboard/visual/product": recognition_api.MAX_IMG,
        "/api/dashboard/visual/site-check": recognition_api.MAX_IMG,
        "/api/dashboard/erp/preview": recognition_api.ERP_MAX_UPLOAD,   # 30MB → 95MB·边收边写盘
        "/api/dashboard/ecom/import/preview": tabular.MAX_BYTES,
        "/api/dashboard/recon/import": tabular.MAX_BYTES,
        "/api/dashboard/prices/import/preview": price_api._MAX_UPLOAD_BYTES,
        "/api/dashboard/org/import/upload": org_import.MAX_BYTES,
        "/api/content/drafts/3/lut": video_lut.MAX_BYTES,
    }
    for p, own in want.items():
        cap = m._main_cap_for(p)
        assert cap >= own + 512 * 1024, f"{p}: 上限 {cap} 低于端点自己的上限 {own} + multipart 余量"
        assert cap <= own + 4 * _MiB, f"{p}: 上限放得太宽（{cap}）"


def test_content_length_precheck_uses_new_tier(m):
    """content-length 预检：3MB 的单据照片不再在中间件就 413（走到鉴权）。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    app = FastAPI()

    @app.middleware("http")
    async def _pre(request: Request, call_next):  # 与 main._limit_body_size 同一个判定
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > m._main_cap_for(request.url.path):
            return JSONResponse({"detail": "too large"}, status_code=413)
        return await call_next(request)

    @app.post("/api/dashboard/doc/extract")
    async def _ok():
        return {"ok": True}

    c = TestClient(app)
    body = b"x" * (3 * _MiB)
    assert c.post("/api/dashboard/doc/extract", content=body).status_code == 200
    assert c.post("/api/dashboard/doc/extract", content=b"x" * (42 * _MiB)).status_code == 413
