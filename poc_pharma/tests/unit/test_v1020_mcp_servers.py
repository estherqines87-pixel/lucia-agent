"""MCP 接入首批·两个自带只读服务器本身的边界（真脚本·真子进程·不联网）。

公司文件服务器（mcp_servers/fs_readonly.py）：只读根目录内；../ 穿越、绝对路径、空字节、指向根外的链接一律不行；
隐藏文件不列不搜；二进制不读（按扩展名先拦，一个字节都不读）；只有四个只读工具。
云存储（mcp_servers/s3_readonly.py）：签名 = AWS 官方 SigV4 示例逐位一致；地址守卫（回环 / 链路本地 / 云元数据 / 公网明文 http 拒）；
桶名单；不跟随重定向；列表响应带 DOCTYPE/ENTITY 拒解析；只读五个工具；凭证只从环境变量来。
"""
from __future__ import annotations

import datetime
import os
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.mcp_servers import s3_readonly as s3
from poc_pharma.shared import mcp_registry as reg
from poc_pharma.shared import mcp_stdio


async def _fs(root: Path, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    res = await mcp_stdio.run_session(reg.SERVERS["company_files"], call={"name": tool, "arguments": args},
                                      env={"MCP_FS_ROOT": str(root)}, timeout=20, max_bytes=4 << 20)
    return res["result"]


@pytest.fixture
def share(tmp_path: Path) -> Path:
    root = tmp_path / "share"
    (root / "合同" / "2026").mkdir(parents=True)
    (root / "合同" / "2026" / "框架合同.txt").write_text("第一条 双方……", encoding="utf-8")
    (root / "合同" / "说明.md").write_text("# 说明\n内容", encoding="utf-8")
    (root / "素材.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    (root / "伪装.txt").write_bytes(b"abc\x00\x01binary")
    (root / ".隐藏").write_text("secret", encoding="utf-8")
    (root / "gb.csv").write_bytes("名称,数量\n苹果,3\n".encode("gb18030"))
    outside = tmp_path / "outside.txt"
    outside.write_text("机密", encoding="utf-8")
    os.symlink(outside, root / "逃逸链接.txt")
    os.symlink(tmp_path, root / "逃逸目录")
    return root


async def test_文件服务器_列目录_隐藏与逃逸链接不列(share: Path) -> None:
    r = await _fs(share, "list_directory", {"path": ""})
    names = [e["name"] for e in r["structuredContent"]["entries"]]
    assert names == sorted(["gb.csv", "合同", "伪装.txt", "素材.mp4"], key=str.lower)
    r = await _fs(share, "list_directory", {"path": "合同"})
    assert {e["path"] for e in r["structuredContent"]["entries"]} == {"合同/2026", "合同/说明.md"}


@pytest.mark.parametrize("path", ["../outside.txt", "/etc/passwd", "合同/../../outside.txt", "逃逸链接.txt",
                                  "逃逸目录/outside.txt", "a\x00b", "C:/Windows/win.ini", "..\\outside.txt"])
async def test_文件服务器_越界一律拒(share: Path, path: str) -> None:
    for tool in ("read_text_file", "get_file_info", "list_directory"):
        r = await _fs(share, tool, {"path": path})
        assert r["isError"] is True, (tool, path)
        assert r["structuredContent"]["error"] in ("outside_root", "not_found", "not_a_directory"), (tool, path)
        assert "机密" not in str(r)


async def test_文件服务器_读文本_编码_截断_二进制不读(share: Path) -> None:
    r = await _fs(share, "read_text_file", {"path": "合同/2026/框架合同.txt"})
    assert r["structuredContent"]["text"] == "第一条 双方……" and r["structuredContent"]["encoding"] == "utf-8"
    r = await _fs(share, "read_text_file", {"path": "gb.csv"})
    assert "苹果" in r["structuredContent"]["text"] and r["structuredContent"]["encoding"] == "gb18030"
    r = await _fs(share, "read_text_file", {"path": "合同/说明.md", "max_chars": 3})
    assert r["structuredContent"]["text"] == "# 说" and r["structuredContent"]["truncated"] is True
    for p in ("素材.mp4", "伪装.txt"):
        r = await _fs(share, "read_text_file", {"path": p})
        assert r["isError"] and r["structuredContent"]["error"] == "not_text", p
    r = await _fs(share, "get_file_info", {"path": "素材.mp4"})
    info = r["structuredContent"]
    assert info["is_text"] is False and info["size"] == 76 and info["type"] == "file"


async def test_文件服务器_搜索_不跟链接_不出隐藏(share: Path) -> None:
    r = await _fs(share, "search_files", {"query": "合同"})
    paths = sorted(m["path"] for m in r["structuredContent"]["matches"])
    assert paths == ["合同", "合同/2026/框架合同.txt"]
    r = await _fs(share, "search_files", {"query": "outside"})
    assert r["structuredContent"]["matches"] == []
    r = await _fs(share, "search_files", {"query": "隐藏"})
    assert r["structuredContent"]["matches"] == []


async def test_文件服务器_根目录没挂上如实说(tmp_path: Path) -> None:
    r = await _fs(tmp_path / "nope", "list_directory", {"path": ""})
    assert r["isError"] and r["structuredContent"]["error"] == "root_unavailable"


async def test_服务器自己也不认没有的工具(share: Path) -> None:
    from poc_pharma.mcp_servers import fs_readonly
    assert set(fs_readonly._HANDLERS) == {t["name"] for t in fs_readonly.TOOLS} == {
        "list_directory", "search_files", "get_file_info", "read_text_file"}
    assert set(s3._HANDLERS) == {t["name"] for t in s3.TOOLS} == {
        "list_buckets", "list_objects", "search_objects", "head_object", "read_text_object"}
    with pytest.raises(fs_readonly.RpcError):
        fs_readonly.dispatch("tools/call", {"name": "write_file", "arguments": {}})
    with pytest.raises(s3.RpcError):
        s3.dispatch("tools/call", {"name": "delete_object", "arguments": {}})


# ── 云存储 ─────────────────────────────────────────────────────────────────────────────
def test_签名与AWS官方示例逐位一致() -> None:
    now = datetime.datetime(2013, 5, 24, tzinfo=datetime.UTC)
    ak, sk = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    h = s3.sign("GET", "examplebucket.s3.amazonaws.com", "/test.txt", {}, {"range": "bytes=0-9"},
                region="us-east-1", ak=ak, sk=sk, now=now)
    assert h["Authorization"].endswith("Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")
    h = s3.sign("GET", "examplebucket.s3.amazonaws.com", "/", {"max-keys": "2", "prefix": "J"}, {},
                region="us-east-1", ak=ak, sk=sk, now=now)
    assert h["Authorization"].endswith("Signature=34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7")


@pytest.mark.parametrize("url,why", [
    ("http://169.254.169.254", "blocked_host"), ("http://127.0.0.1:9000", "blocked_host"),
    ("https://localhost", "blocked_host"), ("http://[::1]:9000", "blocked_host"), ("http://0.0.0.0", "blocked_host"),
    ("http://8.8.8.8", "https_required"), ("http://minio.internal:9000", "https_required"),
    ("ftp://a", "bad_url"), ("https://u:p@s3.example.com", "bad_url"), ("https://s3.example.com/x", "bad_url"),
    ("https://s3.ap-southeast-1.amazonaws.com", ""), ("http://192.168.1.20:9000", ""), ("http://10.0.0.5:9000", ""),
])
def test_云存储地址守卫(url: str, why: str) -> None:
    assert s3.check_endpoint(url, resolve=False) == why


@pytest.fixture
def s3env(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str, dict[str, str]]]:
    monkeypatch.setenv("S3_ENDPOINT", "http://192.168.1.20:9000")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "AK")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "SK")
    monkeypatch.setenv("S3_BUCKETS", "")
    seen: list[tuple[str, str, str, dict[str, str]]] = []
    return seen


def _xml(body: str) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8"?>' + body).encode("utf-8")


def test_云存储_列桶_名单过滤(s3env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    body = _xml('<ListAllMyBucketsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Buckets>'
                "<Bucket><Name>marketing</Name></Bucket><Bucket><Name>finance</Name></Bucket></Buckets>"
                "</ListAllMyBucketsResult>")
    monkeypatch.setattr(s3, "_request", lambda *a, **k: (200, {}, body))
    assert s3.list_buckets({}) == {"buckets": ["finance", "marketing"]}
    monkeypatch.setenv("S3_BUCKETS", "marketing")
    assert s3.list_buckets({}) == {"buckets": ["marketing"]}
    with pytest.raises(s3.ToolError) as ei:
        s3.list_objects({"bucket": "finance"})
    assert ei.value.code == "bucket_not_allowed"


def test_云存储_列对象_翻页_搜索(s3env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    page = _xml('<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><IsTruncated>true</IsTruncated>'
                "<NextContinuationToken>tok2</NextContinuationToken>"
                "<Contents><Key>2026/报价说明.txt</Key><Size>12</Size><LastModified>2026-10-01T00:00:00Z</LastModified></Contents>"
                "<CommonPrefixes><Prefix>2026/图片/</Prefix></CommonPrefixes></ListBucketResult>")
    calls: list[dict[str, str]] = []

    def _req(cfg: dict, method: str, bucket: str, key: str, query: dict[str, str], *a: Any, **k: Any) -> Any:
        calls.append(query)
        return 200, {}, page
    monkeypatch.setattr(s3, "_request", _req)
    out = s3.list_objects({"bucket": "marketing", "prefix": "2026/", "continuation": "tok1"})
    assert out["folders"] == ["2026/图片/"] and out["objects"][0]["key"] == "2026/报价说明.txt"
    assert out["next"] == "tok2" and out["truncated"] is True
    assert calls[-1] == {"list-type": "2", "delimiter": "/", "max-keys": "200", "prefix": "2026/", "continuation-token": "tok1"}
    calls.clear()
    out = s3.search_objects({"bucket": "marketing", "keyword": "报价"})
    assert [m["key"] for m in out["matches"]] == ["2026/报价说明.txt"] * s3.SEARCH_PAGES
    assert len(calls) == s3.SEARCH_PAGES and out["truncated"] is True


def test_云存储_读文本_二进制拒_重定向拒_带实体的响应拒(s3env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s3, "_request", lambda *a, **k: (206, {"content-type": "text/csv", "content-range": "bytes 0-5/100"},
                                                          "名称,1".encode()))
    out = s3.read_text_object({"bucket": "marketing", "key": "a.csv", "max_bytes": 8})
    assert out["text"] == "名称,1" and out["size"] == 100 and out["truncated"] is True
    monkeypatch.setattr(s3, "_request", lambda *a, **k: (200, {"content-type": "video/mp4"}, b"\x00\x00ftyp"))
    with pytest.raises(s3.ToolError) as ei:
        s3.read_text_object({"bucket": "marketing", "key": "v.mp4"})
    assert ei.value.code == "not_text"
    monkeypatch.setattr(s3, "_request", lambda *a, **k: (302, {"location": "http://169.254.169.254/"}, b""))
    with pytest.raises(s3.ToolError) as ei:
        s3.head_object({"bucket": "marketing", "key": "x.txt"})
    assert ei.value.code == "redirect_refused"
    bomb = _xml('<!DOCTYPE x [<!ENTITY a "aaaa">]><ListAllMyBucketsResult>&a;</ListAllMyBucketsResult>')
    monkeypatch.setattr(s3, "_request", lambda *a, **k: (200, {}, bomb))
    with pytest.raises(s3.ToolError) as ei:
        s3.list_buckets({})
    assert ei.value.code == "bad_response"


def test_云存储_请求前就拦危险地址_不发请求(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S3_ENDPOINT", "http://169.254.169.254")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "AK")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "SK")
    import http.client

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("不许真的发请求")
    monkeypatch.setattr(http.client, "HTTPConnection", _boom)
    with pytest.raises(s3.ToolError) as ei:
        s3.list_buckets({})
    assert ei.value.code == "blocked_host"


def test_云存储_虚拟主机式与路径式的请求地址(s3env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client
    seen: list[tuple[str, str, dict[str, str]]] = []

    class _Conn:
        def __init__(self, host: str, port: Any = None, timeout: Any = None, **_k: Any) -> None:
            self.host = host

        def request(self, method: str, target: str, headers: dict[str, str]) -> None:
            seen.append((self.host, target, headers))

        def getresponse(self) -> Any:
            class R:
                status = 200

                def read(self, _n: int) -> bytes:
                    return _xml("<ListBucketResult></ListBucketResult>")

                def getheaders(self) -> list[tuple[str, str]]:
                    return []
            return R()

        def close(self) -> None:
            return None
    monkeypatch.setattr(http.client, "HTTPConnection", _Conn)
    s3.list_objects({"bucket": "marketing", "prefix": "a b/"})
    host, target, headers = seen[-1]
    assert host == "192.168.1.20" and target.startswith("/marketing?") and "prefix=a%20b%2F" in target
    assert headers["Host"] == "192.168.1.20:9000" and headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AK/")
    monkeypatch.setenv("S3_PATH_STYLE", "0")
    s3.list_objects({"bucket": "marketing"})
    host, target, headers = seen[-1]
    assert host == "marketing.192.168.1.20" and target.startswith("/?") and headers["Host"] == "marketing.192.168.1.20:9000"


async def test_云存储_没配凭证如实说_走真子进程() -> None:
    res = await mcp_stdio.run_session(reg.SERVERS["cloud_storage"], call={"name": "list_buckets", "arguments": {}},
                                      env={}, timeout=20, max_bytes=1 << 20)
    assert res["result"]["isError"] is True and res["result"]["structuredContent"]["error"] == "not_configured"
