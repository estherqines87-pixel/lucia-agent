"""文件上传防炸弹（下载字节上限 + Office zip 炸弹防护）。

恶意/超大飞书上传能撑爆 main 容器内存。两道：
1. download_resource：下载字节上限（Content-Length 预检 + 读后兜底）。
2. _zip_bomb_guard：docx/pptx/xlsx(都是 zip)解压前查解压后总大小,防小包炸成几 GB。
"""

from __future__ import annotations

import io
import zipfile

import pytest

# ---------------- 1. 下载字节上限 ----------------


class _StreamResp:
    """普查#18 后 download_resource 走 client.stream()——桩也换成流式形态。"""

    def __init__(self, chunks: list[bytes], headers: dict, status_code: int = 200):
        self._chunks = chunks
        self.headers = headers
        self.status_code = status_code
        self.pulled = 0          # 被真正读走了几块（验证「超限即断，不整份进内存」）

    async def aread(self) -> bytes:
        return b"".join(self._chunks)

    async def aiter_bytes(self, n: int = 65536):
        for c in self._chunks:
            self.pulled += 1
            yield c


class _StreamHttp:
    def __init__(self, resp: _StreamResp):
        self._resp = resp

    def stream(self, *a, **k):
        resp = self._resp

        class _CM:
            async def __aenter__(self):
                return resp

            async def __aexit__(self, *e):
                return False

        return _CM()


@pytest.mark.asyncio
async def test_下载_Content_Length超限_拒绝(monkeypatch) -> None:
    import poc_pharma.feishu.client as fc_mod

    monkeypatch.setenv("MAX_DOWNLOAD_BYTES", "1000000")  # 1MB
    resp = _StreamResp([b"x" * 1000], {"content-type": "application/octet-stream",
                                       "content-length": "99999999"})  # 声明 ~100MB
    fc = fc_mod.FeishuClient(app_id="a", app_secret="s", mock_mode=False)
    monkeypatch.setattr(fc_mod.FeishuClient, "get_tenant_access_token", lambda self: _token())
    monkeypatch.setattr(fc_mod, "get_client", lambda: _StreamHttp(resp))

    with pytest.raises(RuntimeError, match="过大"):
        await fc.download_resource("m1", "f1")
    assert resp.pulled == 0, "Content-Length 预检该在读任何字节之前拒绝"


@pytest.mark.asyncio
async def test_下载_无Content_Length但内容超限_边读边斩(monkeypatch) -> None:
    """普查#18：原来是「整份读完再看大小」——300MB body 实测把 RSS 顶到 711MB。
    现在必须边读边计数，超限当场断，绝不整份进内存。"""
    import poc_pharma.feishu.client as fc_mod

    monkeypatch.setenv("MAX_DOWNLOAD_BYTES", "1000")  # 1KB
    resp = _StreamResp([b"x" * 500] * 10,  # 5KB，10 块
                       {"content-type": "application/octet-stream"})  # 没 content-length
    fc = fc_mod.FeishuClient(app_id="a", app_secret="s", mock_mode=False)
    monkeypatch.setattr(fc_mod.FeishuClient, "get_tenant_access_token", lambda self: _token())
    monkeypatch.setattr(fc_mod, "get_client", lambda: _StreamHttp(resp))

    with pytest.raises(RuntimeError, match="过大"):
        await fc.download_resource("m1", "f1")
    assert resp.pulled <= 3, f"超限后还在继续读（读走了 {resp.pulled} 块）——等于整份进内存"


@pytest.mark.asyncio
async def test_下载_正常大小_放行(monkeypatch) -> None:
    import poc_pharma.feishu.client as fc_mod

    monkeypatch.setenv("MAX_DOWNLOAD_BYTES", "60000000")
    resp = _StreamResp([b"hello" * 50, b"hello" * 50],
                       {"content-type": "application/octet-stream", "content-length": "1024"})
    fc = fc_mod.FeishuClient(app_id="a", app_secret="s", mock_mode=False)
    monkeypatch.setattr(fc_mod.FeishuClient, "get_tenant_access_token", lambda self: _token())
    monkeypatch.setattr(fc_mod, "get_client", lambda: _StreamHttp(resp))

    out = await fc.download_resource("m1", "f1")
    assert out == b"hello" * 100


async def _token() -> str:
    return "t"


# ---------------- 2. zip 炸弹防护 ----------------


def _make_zip(uncompressed_bytes: int) -> bytes:
    """造一个解压后约 uncompressed_bytes 的 zip（高压缩比的 0 字节流→模拟炸弹）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.bin", b"\0" * uncompressed_bytes)  # 全 0 压缩比极高
    return buf.getvalue()


def test_zip炸弹_解压后超限_拒绝(monkeypatch) -> None:
    from poc_pharma.feishu import ingest

    monkeypatch.setattr(ingest, "MAX_UNCOMPRESSED_BYTES", 1_000_000)  # 1MB
    bomb = _make_zip(5_000_000)  # 解压后 5MB（压缩后很小）
    with pytest.raises(ValueError, match="zip 炸弹"):
        ingest._zip_bomb_guard(bomb)


def test_zip正常_放行(monkeypatch) -> None:
    from poc_pharma.feishu import ingest

    monkeypatch.setattr(ingest, "MAX_UNCOMPRESSED_BYTES", 200_000_000)
    normal = _make_zip(10_000)  # 解压后 10KB
    ingest._zip_bomb_guard(normal)  # 不抛


def test_非zip坏文件_放过交下游报错() -> None:
    from poc_pharma.feishu import ingest

    ingest._zip_bomb_guard(b"this is not a zip file")  # BadZipFile → return，不抛
