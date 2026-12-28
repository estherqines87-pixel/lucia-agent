"""飞书文档链接：没配企业子域名时不再拼出「https://.feishu.cn/…」（台账写入 1254069 进死信）。"""
from __future__ import annotations


def test_doc_url_without_subdomain(monkeypatch):
    from poc_pharma.feishu import docs
    monkeypatch.setattr(docs, "TENANT_SUBDOMAIN", "")
    monkeypatch.delenv("FEISHU_DOMAIN", raising=False)
    assert docs.doc_url("ABC") == "https://www.feishu.cn/docx/ABC"
    monkeypatch.setenv("FEISHU_DOMAIN", "lark")
    assert docs.doc_url("ABC") == "https://www.larksuite.com/docx/ABC"
    monkeypatch.setattr(docs, "TENANT_SUBDOMAIN", "acme")
    monkeypatch.delenv("FEISHU_DOMAIN", raising=False)
    assert docs.doc_url("ABC") == "https://acme.feishu.cn/docx/ABC"


def test_desktop_download_is_direct_with_request_fallback():
    """点「下载桌面版」只给服务台发申请（厂商自己点=自己给自己发）→ 登录后走签名通道直接下，拿不到才发申请。"""
    import pathlib
    app = (pathlib.Path(__file__).resolve().parents[3] / "frontend" / "src" / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert "async function downloadDesktopDirect(kind: string)" in app
    assert "if (await downloadDesktopDirect(kind)) { ping(t(\"开始下载桌面版安装包…\")); return; }" in app
    assert "api.renewRequest(12, kind)" in app
