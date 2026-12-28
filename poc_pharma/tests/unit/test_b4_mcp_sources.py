"""文件服务器更多来源：NAS（WebDAV）/ SharePoint / 钉钉网盘·只读 MCP 服务器 + 连接信息存取。

锁住：① 三个服务器只有四个只读工具、没有任何写请求；② 路径不许 `..`；③ 网络边界（回环 / 元数据拒·公网必须 https·下载跳转只跟官方域名）；
④ 按各家官方接口的形状解析列表 / 搜索 / 信息 / 读文本；⑤ 连接信息没开加密钥匙拒存、凭证配齐才点亮、只传登记过的环境变量名；
⑥ AI 工具的 source 多了三个、仍然只有 source / path / keyword / cursor 四个参数。"""
from __future__ import annotations

import importlib.util
import inspect
import json
import re
from pathlib import Path
from typing import Any

import pytest

PKG = Path(__file__).resolve().parents[2]


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, PKG / "mcp_servers" / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(m)
    return m


WD, SP, DT = _load("webdav_readonly"), _load("sharepoint_readonly"), _load("dingtalk_drive_readonly")


def _call(m: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return m.dispatch("tools/call", {"name": name, "arguments": args})["structuredContent"]


@pytest.mark.parametrize("m", [WD, SP, DT])
def test_只有四个只读工具_没有写请求(m: Any) -> None:
    names = [t["name"] for t in m.dispatch("tools/list", {})["tools"]]
    assert names == ["list_directory", "search_files", "get_file_info", "read_text_file"]
    src = inspect.getsource(m)
    for verb in ('"PUT"', '"DELETE"', '"MOVE"', '"COPY"', '"PATCH"', '"MKCOL"', "upload", "/invite", "/permissions"):
        assert verb not in src, verb
    assert all(t["annotations"]["readOnlyHint"] for t in m.TOOLS)


@pytest.mark.parametrize("m", [WD, SP, DT])
def test_路径不许上跳(m: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in {"WEBDAV_URL": "https://nas.example.com/dav", "WEBDAV_USER": "u", "WEBDAV_PASSWORD": "p",
                 "SP_TENANT_ID": "t", "SP_CLIENT_ID": "c", "SP_CLIENT_SECRET": "s", "SP_SITE_ID": "site",
                 "DT_APP_KEY": "k", "DT_APP_SECRET": "s", "DT_SPACE_ID": "1", "DT_UNION_ID": "u"}.items():
        monkeypatch.setenv(k, v)
    assert _call(m, "list_directory", {"path": "合同/../../etc"}) == {"error": "bad_path"}


def test_没配凭证_如实说没开通(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("WEBDAV_URL", "WEBDAV_USER", "SP_TENANT_ID", "DT_APP_KEY"):
        monkeypatch.delenv(k, raising=False)
    for m in (WD, SP, DT):
        assert _call(m, "list_directory", {"path": ""}) == {"error": "not_configured"}


# ── NAS（WebDAV）───────────────────────────────────────────────────────────────

MS = b"""<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">
<d:response><d:href>/dav/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>
<d:response><d:href>/dav/%E5%90%88%E5%90%8C/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype>
<d:getlastmodified>Mon, 10 Nov 2026 08:00:00 GMT</d:getlastmodified></d:prop></d:propstat></d:response>
<d:response><d:href>/dav/%E6%8A%A5%E4%BB%B7%E8%AF%B4%E6%98%8E.txt</d:href><d:propstat><d:prop><d:resourcetype/>
<d:getcontentlength>12</d:getcontentlength><d:getcontenttype>text/plain</d:getcontenttype></d:prop></d:propstat></d:response>
</d:multistatus>"""


@pytest.fixture
def wd(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict[str, Any]]]:
    monkeypatch.setenv("WEBDAV_URL", "https://nas.example.com/dav")
    monkeypatch.setenv("WEBDAV_USER", "u")
    monkeypatch.setenv("WEBDAV_PASSWORD", "p")
    seen: list[tuple[str, str, dict[str, Any]]] = []

    def _req(cfg: dict, method: str, rel: str, headers: dict, body: bytes = b"", max_body: int = 0) -> tuple:
        seen.append((method, rel, headers))
        if method == "PROPFIND" and rel == "":
            return 207, {}, MS
        if method == "PROPFIND" and rel == "合同":
            return 207, {}, b'<d:multistatus xmlns:d="DAV:"><d:response><d:href>/dav/%E5%90%88%E5%90%8C/</d:href></d:response></d:multistatus>'
        if method == "GET":
            return 206, {"content-type": "text/plain", "content-range": "bytes 0-11/12"}, "账期月结 30 天".encode()
        return 404, {}, b""
    monkeypatch.setattr(WD, "_request", _req)
    return seen


def test_NAS_列目录_搜索_读文本(wd: list[Any]) -> None:
    r = _call(WD, "list_directory", {"path": ""})
    assert [e["name"] for e in r["entries"]] == ["合同", "报价说明.txt"] and r["entries"][0]["type"] == "dir"
    s = _call(WD, "search_files", {"query": "报价"})
    assert s["matches"][0]["name"] == "报价说明.txt"
    t = _call(WD, "read_text_file", {"path": "报价说明.txt"})
    assert t["text"].startswith("账期") and wd[-1][2]["Range"].startswith("bytes=0-")
    assert {m for m, _r, _h in wd} <= {"PROPFIND", "GET"}


def test_NAS_网络边界(monkeypatch: pytest.MonkeyPatch) -> None:
    def _gai(host: str, *_a: Any) -> list[Any]:
        return [(None, None, None, None, ({"loop.lan": "127.0.0.1", "meta.lan": "169.254.169.254",
                                           "public.example": "93.184.216.34", "nas.lan": "192.168.1.5"}[host], 0))]
    monkeypatch.setattr(WD.socket, "getaddrinfo", _gai)
    for host, scheme, code in (("loop.lan", "https", "blocked_endpoint"), ("meta.lan", "https", "blocked_endpoint"),
                               ("public.example", "http", "https_required")):
        with pytest.raises(WD.ToolError) as ei:
            WD._ip_ok(host, scheme)
        assert ei.value.code == code
    WD._ip_ok("nas.lan", "http")
    WD._ip_ok("public.example", "https")


# ── SharePoint（Microsoft Graph）────────────────────────────────────────────────

@pytest.fixture
def sp(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    for k, v in {"SP_TENANT_ID": "tid", "SP_CLIENT_ID": "cid", "SP_CLIENT_SECRET": "sec", "SP_SITE_ID": "site1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SP_DRIVE_ID", raising=False)
    calls: list[tuple[str, str, str]] = []
    state = {"redirect": "https://contoso.sharepoint.com/dl/abc?x=1"}

    def _https(host: str, method: str, path: str, headers: dict, body: bytes = b"", max_body: int = 0) -> tuple:
        if host not in (SP.LOGIN_HOST, SP.GRAPH_HOST) and not host.endswith(SP.DOWNLOAD_SUFFIXES):
            raise SP.ToolError("blocked_endpoint")
        calls.append((host, method, path))
        if host == SP.LOGIN_HOST:
            assert b"client_credentials" in body
            return 200, {}, json.dumps({"access_token": "tok"}).encode()
        if path.endswith("/root/children?$top=200"):
            return 200, {}, json.dumps({"value": [{"name": "合同", "folder": {}, "size": 0},
                                                  {"name": "价目.csv", "file": {"mimeType": "text/csv"}, "size": 9}]}).encode()
        if "search" in path:
            return 200, {}, json.dumps({"value": [{"name": "价目.csv", "parentReference": {"path": "/drive/root:/资料"}}]}).encode()
        if path.endswith(":/content"):
            return 302, {"location": state["redirect"]}, b""
        if host.endswith(".sharepoint.com"):
            return 200, {"content-type": "text/csv"}, "品名,数量".encode()
        return 404, {}, b""
    monkeypatch.setattr(SP, "_https", _https)
    return calls


def test_SharePoint_列_搜_读(sp: list[Any]) -> None:
    r = _call(SP, "list_directory", {"path": ""})
    assert [(e["name"], e["type"]) for e in r["entries"]] == [("合同", "dir"), ("价目.csv", "file")]
    assert sp[1][2].startswith("/v1.0/sites/site1/drive/root/children")
    s = _call(SP, "search_files", {"query": "价目"})
    assert s["matches"][0]["name"] == "资料/价目.csv"
    t = _call(SP, "read_text_file", {"path": "资料/价目.csv"})
    assert t["text"] == "品名,数量" and sp[-1][0] == "contoso.sharepoint.com"
    assert {m for _h, m, _p in sp} <= {"GET", "POST"} and all(h != SP.GRAPH_HOST or m == "GET" for h, m, _p in sp)


def test_SharePoint_下载跳转只跟官方域名(sp: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    real = SP._https

    def _evil(host: str, method: str, path: str, headers: dict, body: bytes = b"", max_body: int = 0) -> tuple:
        if path.endswith(":/content"):
            return 302, {"location": "https://evil.example/steal"}, b""
        return real(host, method, path, headers, body, max_body)
    monkeypatch.setattr(SP, "_https", _evil)
    assert _call(SP, "read_text_file", {"path": "a.txt"}) == {"error": "blocked_endpoint"}


# ── 钉钉网盘 ───────────────────────────────────────────────────────────────────

@pytest.fixture
def dt(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str, dict[str, Any]]]:
    for k, v in {"DT_APP_KEY": "k", "DT_APP_SECRET": "s", "DT_SPACE_ID": "88", "DT_UNION_ID": "uid1"}.items():
        monkeypatch.setenv(k, v)
    calls: list[tuple[str, str, str, dict[str, Any]]] = []
    tree = {"0": [{"id": "10", "name": "合同", "type": "FOLDER"}, {"id": "11", "name": "说明.txt", "type": "FILE", "size": 6}],
            "10": [{"id": "20", "name": "2026报价.md", "type": "FILE", "size": 4}]}

    def _https(host: str, method: str, path: str, headers: dict, body: bytes = b"", max_body: int = 0) -> tuple:
        calls.append((host, method, path, headers))
        if path == "/v1.0/oauth2/accessToken":
            return 200, {}, json.dumps({"accessToken": "at", "expireIn": 7200}).encode()
        m = re.match(r"/v1\.0/storage/spaces/88/dentries\?(.*)", path)
        if m:
            from urllib.parse import parse_qs
            q = parse_qs(m.group(1))
            assert q["unionId"] == ["uid1"]
            return 200, {}, json.dumps({"dentries": tree.get(q["parentId"][0], [])}).encode()
        if "/downloadInfos/query" in path:
            return 200, {}, json.dumps({"headerSignatureInfo": {"resourceUrls": ["https://bucket.oss-cn-hangzhou.aliyuncs.com/f?sig=1"],
                                                                "headers": {"x-oss-date": "d"}}}).encode()
        if host.endswith(".aliyuncs.com"):
            return 200, {}, "# 报价".encode()
        return 404, {}, b""
    monkeypatch.setattr(DT, "_https", _https)
    return calls


def test_钉钉网盘_按名字逐级找_列_搜_读(dt: list[Any]) -> None:
    r = _call(DT, "list_directory", {"path": "合同"})
    assert [e["name"] for e in r["entries"]] == ["2026报价.md"]
    s = _call(DT, "search_files", {"query": "报价"})
    assert s["matches"][0]["name"] == "合同/2026报价.md"
    t = _call(DT, "read_text_file", {"path": "合同/2026报价.md"})
    assert t["text"] == "# 报价" and dt[-1][3].get("x-oss-date") == "d"
    assert all(c[0] in (DT.API_HOST,) or c[0].endswith(DT.DOWNLOAD_SUFFIXES) for c in dt)
    assert not any("contact" in c[2] or "/user" in c[2] for c in dt)          # 绝不调通讯录


def test_钉钉网盘_下载地址不是官方域名就拒(dt: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    real = DT._https

    def _evil(host: str, method: str, path: str, headers: dict, body: bytes = b"", max_body: int = 0) -> tuple:
        if "/downloadInfos/query" in path:
            return 200, {}, json.dumps({"headerSignatureInfo": {"resourceUrls": ["https://evil.example/x"]}}).encode()
        return real(host, method, path, headers, body, max_body)
    monkeypatch.setattr(DT, "_https", _evil)
    assert _call(DT, "read_text_file", {"path": "说明.txt"}) == {"error": "blocked_endpoint"}


# ── 连接信息存取 ───────────────────────────────────────────────────────────────

class FakeR:
    def __init__(self) -> None:
        self.h: dict[str, dict[str, str]] = {}

    async def hset(self, k: str, mapping: dict[str, str]) -> None:
        self.h.setdefault(k, {}).update(mapping)

    async def hget(self, k: str, f: str) -> Any:
        return self.h.get(k, {}).get(f)

    async def hdel(self, k: str, f: str) -> None:
        self.h.get(k, {}).pop(f, None)


@pytest.fixture
def fr(monkeypatch: pytest.MonkeyPatch) -> FakeR:
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    from poc_pharma.shared import mcp_gateway as gw
    r = FakeR()

    async def _redis() -> FakeR:
        return r
    monkeypatch.setattr(gw, "_redis", _redis)
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    yield r
    field_crypto._reset_for_test()


async def test_连接信息_加密存_配齐才点亮_只给登记过的名字(fr: FakeR) -> None:
    from poc_pharma.shared import mcp_registry as reg
    from poc_pharma.shared import mcp_sources as ms
    assert await ms.server_env("dingtalk_drive", 1) is None                     # 没填 = 没开通
    pub = await ms.save(1, "dingtalk_drive", {"app_key": "k1", "app_secret": "SECRET-xyz", "space_id": "88", "union_id": "u"}, "boss")
    assert "secret" not in pub and pub["secret_hint"] == "…yz"
    raw = json.dumps(fr.h)
    assert "SECRET-xyz" not in raw                                             # 密钥只以密文落库
    env = await ms.server_env("dingtalk_drive", 1)
    assert env == {"DT_APP_KEY": "k1", "DT_SPACE_ID": "88", "DT_UNION_ID": "u", "DT_APP_SECRET": "SECRET-xyz"}
    assert set(env) <= reg.SERVERS["dingtalk_drive"].env_keys
    from poc_pharma.shared import mcp_gateway as gw
    assert await gw.server_env(reg.SERVERS["dingtalk_drive"], 1) == env        # 网关同一条路
    await ms.clear(1, "dingtalk_drive")
    assert await ms.server_env("dingtalk_drive", 1) is None


async def test_连接信息_校验_没加密钥匙拒存(fr: FakeR, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import mcp_gateway as gw
    from poc_pharma.shared import mcp_sources as ms
    with pytest.raises(ms.SourceError):
        ms.validate("sharepoint", {"tenant_id": "t"})
    with pytest.raises(ms.SourceError):
        ms.validate("nas_webdav", {"url": "ftp://x", "user": "u", "password": "p"})
    assert ms.validate("sharepoint", {"tenant_id": "t", "client_id": "c", "site_id": "s", "client_secret": "x"})["drive_id"] == ""
    monkeypatch.setattr(gw, "encryption_ready", lambda: False)
    with pytest.raises(ms.SourceError) as ei:
        await ms.save(1, "nas_webdav", {"url": "https://nas.lan/dav", "user": "u", "password": "p"}, "boss")
    assert ei.value.status == 409


def test_AI工具_来源多三个_参数仍只有四个() -> None:
    from poc_pharma.shared import mcp_tool as mt
    for s in mt.TOOL_SCHEMAS:
        props = s["input_schema"]["properties"]
        assert set(props) <= {"source", "path", "keyword", "cursor"}
        assert set(props["source"]["enum"]) == set(mt.SOURCES) >= {"nas_webdav", "sharepoint", "dingtalk_drive"}
