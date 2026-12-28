"""MCP 接入首批·设置页「已接入的 MCP」端点 + 前端 + 部署编排锁。

① 端点全部老板专属；**没有任何「添加服务器」端点**（新增只能厂商随版本登记）；
② 列表：名称 / 只读 / 状态 / 钉死的指纹 / 最近调用；任何响应里都没有凭证；停用即生效；
③ 云存储：地址守卫、桶名校验、没加密密钥拒存（409）、存完立刻只读自检；清除；
④ 中央多租户栈：列表 enabled=false、写操作 409；
⑤ 前端：老板才显示、没有「添加」入口、状态与自检结果全部有英文 / 马来语；
⑥ 编排：两个隔离容器（零密钥 / 只读根 / 去权限 / 限内存进程 / 内部网）——装机编排、开发编排、OTA 覆盖片段三处一致；
   更新器把它们当可选容器（起不来不拖主程序回滚）；
⑦ 新模块进 mypy 渐进闸名单。
"""
from __future__ import annotations

import inspect
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import dashboard_api, mcp_api
from poc_pharma.shared import mcp_gateway as gw
from poc_pharma.tests.unit.test_v1020_mcp import FakeRedis

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
BOSS = {"role": "boss", "enterprise_id": 7, "account": "boss@x", "name": "老板"}
KEY = "x7dc0yCbGmQZ0D4pDUpHhJpJpCQxvF0yNBl7_V2V0Bg="


@pytest.fixture
def api_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeRedis:
    from poc_pharma.shared import field_crypto, tenant
    share = tmp_path / "share"
    share.mkdir()
    monkeypatch.setenv("MCP_TRANSPORT", "inproc")
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.setenv("LUCIA_IMPORT_DIR", "/srv/share")
    monkeypatch.setenv("MCP_FS_ROOT", str(share))
    monkeypatch.setenv("CONVO_ENC_KEY", KEY)
    field_crypto._reset_for_test()
    tenant.reset_cache()
    gw._reset_for_test()
    fake = FakeRedis()

    async def _r() -> FakeRedis:
        return fake
    monkeypatch.setattr(gw, "_redis", _r)
    yield fake
    field_crypto._reset_for_test()
    tenant.reset_cache()
    gw._reset_for_test()


def _routes() -> list[Any]:
    return [r for r in mcp_api.router.routes if "/mcp" in getattr(r, "path", "")]


def test_端点全部老板专属_没有添加服务器的端点() -> None:
    from poc_pharma.main import app
    paths = {(m, r.path) for r in _routes() for m in r.methods}
    assert paths == {("GET", "/api/dashboard/mcp/servers"), ("POST", "/api/dashboard/mcp/servers/{sid}/enabled"),
                     ("POST", "/api/dashboard/mcp/cloud"), ("POST", "/api/dashboard/mcp/cloud/clear")}
    for r in _routes():
        dep = inspect.signature(r.endpoint).parameters["user"].default
        # 云存储凭证的保存 / 清除改为老板 + 再验身；看列表与停用启用仍是老板专属
        want = dashboard_api._boss_only_stepup if r.path.startswith("/api/dashboard/mcp/cloud") else dashboard_api._boss_only
        assert dep.dependency is want, r.path
    mounted = {getattr(r, "path", "") for r in app.router.routes}
    assert {p for _m, p in paths} <= mounted
    all_mcp = [p for p in mounted if "mcp" in p.lower()]
    assert not [p for p in all_mcp if re.search(r"(add|create|register|install|new)", p)], "客户不能自己加任意 MCP"


async def test_列表_字段齐_没有凭证_停用即生效(api_env: FakeRedis) -> None:
    await gw.save_cloud(7, {"endpoint": "https://s3.example.com", "access_key_id": "AKIAEXAMPLE01",
                            "secret_access_key": "very-secret-value"}, "老板")
    out = await mcp_api.mcp_servers(refresh=1, user=BOSS)
    assert out["enabled"] is True and out["registry_ok"] is True and out["encryption_ready"] is True
    rows = {r["id"]: r for r in out["servers"]}
    assert set(rows) >= {"company_files", "cloud_storage"}
    cf = rows["company_files"]
    assert cf["read_only"] is True and cf["state"] == "ok" and re.fullmatch(r"[0-9a-f]{64}", cf["code_pin"])
    assert cf["roles"] == ["boss", "manager"] and [t["level"] for t in cf["tools"]] == ["read"] * 4
    assert rows["cloud_storage"]["config"]["key_hint"] == "AKIA…01"
    blob = json.dumps(out, ensure_ascii=False)
    assert "very-secret-value" not in blob and "AKIAEXAMPLE01" not in blob and "enc:" not in blob
    await mcp_api.mcp_set_enabled("company_files", mcp_api.EnabledBody(on=False), user=BOSS)
    rows = {r["id"]: r for r in (await mcp_api.mcp_servers(refresh=0, user=BOSS))["servers"]}
    assert rows["company_files"]["state"] == "off"
    await mcp_api.mcp_set_enabled("company_files", mcp_api.EnabledBody(on=True), user=BOSS)
    rows = {r["id"]: r for r in (await mcp_api.mcp_servers(refresh=0, user=BOSS))["servers"]}
    assert rows["company_files"]["state"] == "ok"
    with pytest.raises(HTTPException) as ei:
        await mcp_api.mcp_set_enabled("someone_elses_server", mcp_api.EnabledBody(on=True), user=BOSS)
    assert ei.value.status_code == 404


async def test_云存储_保存校验_自检_清除(api_env: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _check(eid: int) -> dict[str, Any]:
        assert (await gw.load_cloud(eid, with_secret=True))["secrets"]["secret_access_key"] == "S"
        return {"ok": True, "code": "ok", "buckets": 3}
    monkeypatch.setattr(gw, "check_cloud", _check)
    body_of = mcp_api.CloudBody
    for body, code in ((body_of(endpoint="", access_key_id="a", secret_access_key="b"), 400),
                       (body_of(endpoint="http://169.254.169.254", access_key_id="a", secret_access_key="b"), 400),
                       (body_of(endpoint="http://example.com", access_key_id="a", secret_access_key="b"), 400),
                       (body_of(endpoint="https://s3.example.com", access_key_id="a", secret_access_key="b",
                          buckets=["Bad_Bucket"]), 400)):
        with pytest.raises(HTTPException) as ei:
            await mcp_api.mcp_save_cloud(body, user=BOSS)
        assert ei.value.status_code == code
        assert ei.value.detail in mcp_api.MSG.values()
    out = await mcp_api.mcp_save_cloud(body_of(endpoint="https://s3.example.com/", region="ap-southeast-1", access_key_id="AKID1234",
                                         secret_access_key="S", buckets=["marketing", "marketing", " "]), user=BOSS)
    assert out == {"ok": True, "code": "ok", "buckets": 3}
    pub = await gw.load_cloud(7)
    assert pub["endpoint"] == "https://s3.example.com" and pub["buckets"] == ["marketing"] and "secrets" not in pub
    await mcp_api.mcp_clear_cloud(user=BOSS)
    assert await gw.load_cloud(7) is None


async def test_云存储_没加密密钥拒存(api_env: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import field_crypto
    monkeypatch.delenv("CONVO_ENC_KEY")
    field_crypto._reset_for_test()
    with pytest.raises(HTTPException) as ei:
        await mcp_api.mcp_save_cloud(mcp_api.CloudBody(endpoint="https://s3.example.com", access_key_id="a",
                                                       secret_access_key="b"), user=BOSS)
    assert ei.value.status_code == 409 and ei.value.detail == mcp_api.MSG["no_key"]
    assert api_env.d == {}


async def test_中央多租户栈_列表不开_写操作409(api_env: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID")
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    tenant.reset_cache()
    out = await mcp_api.mcp_servers(refresh=0, user=BOSS)
    assert out["enabled"] is False and out["servers"] == []
    for coro in (mcp_api.mcp_set_enabled("company_files", mcp_api.EnabledBody(on=False), user=BOSS),
                 mcp_api.mcp_save_cloud(mcp_api.CloudBody(endpoint="https://s3.example.com", access_key_id="a",
                                                          secret_access_key="b"), user=BOSS),
                 mcp_api.mcp_clear_cloud(user=BOSS)):
        with pytest.raises(HTTPException) as ei:
            await coro
        assert ei.value.status_code == 409


async def test_别家企业的账号不能操作本机(api_env: FakeRedis) -> None:
    with pytest.raises(HTTPException) as ei:
        await mcp_api.mcp_servers(refresh=0, user={**BOSS, "enterprise_id": 8})
    assert ei.value.status_code == 403


# ── 前端 ───────────────────────────────────────────────────────────────────────────────
def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (SRC / name).read_text(encoding="utf-8")):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def test_前端_老板才显示_没有添加入口_没有凭证回显() -> None:
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert 'import McpSection from "./McpPanel"' in app
    assert 'const mcpSec = myRole === "boss" ? <McpSection' in app
    assert "twoCol(<>{acctSec}{memSec}</>, <>{prefSec}{mcpSec}</>)" in app
    panel = (SRC / "McpPanel.tsx").read_text(encoding="utf-8")
    assert not re.search(r'"(添加|新增|接入新)[^"]*"', panel), "没有任何「添加 / 新增服务器」按钮"
    assert set(re.findall(r"api\.(mcp\w+)", panel)) == {"mcpServers", "mcpSetEnabled", "mcpSaveCloud", "mcpClearCloud"}
    assert "api.mcpServers" in panel and "api.mcpSetEnabled" in panel and "api.mcpSaveCloud" in panel
    assert 'type={secret ? "password" : "text"}' in panel and 'secret_access_key: ""' in panel, "Secret Key 从不回填"
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    for m in ("mcpServers:", "mcpSetEnabled:", "mcpSaveCloud:", "mcpClearCloud:"):
        assert m in api
    assert "/api/dashboard/mcp/" in api and "mcp/add" not in api


def test_前端与后端界面文字都有英文和马来语() -> None:
    """面板里每一个带中文的字符串字面量（演示数据除外）+ 后端会显示到界面的固定文字 + 能力名，都要有英文和马来语。"""
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    panel = (SRC / "McpPanel.tsx").read_text(encoding="utf-8")
    body = panel[:panel.index("const DEMO = {")] + panel[panel.index("const MONO"):]
    body = "\n".join(line.split("//", 1)[0] if line.lstrip().startswith("//") or " // " in line else line
                     for line in body.splitlines())
    labels = [json.loads(m.group(0)) for m in re.finditer(r'"(?:[^"\\\n]|\\.)*"', body)
              if re.search(r"[一-鿿]", m.group(0))]
    labels += list(mcp_api.MSG.values())
    labels += [dashboard_api._TOOL_LABELS[n] for n in ("browse_company_files", "search_company_files", "view_company_file")]
    assert len(labels) > 60
    miss = sorted({x for x in labels if x not in en or x not in ms})
    assert not miss, "缺译：\n" + "\n".join(miss)


def test_前端状态代号与后端一致() -> None:
    panel = (SRC / "McpPanel.tsx").read_text(encoding="utf-8")
    seg = panel[panel.index("export const MCP_STATE"):]
    states = set(re.findall(r"^\s+(\w+): \[", seg[:seg.index("};")], re.M))
    assert states == {"ok", "off", "not_configured", "unavailable", "frozen"}
    src = (ROOT / "poc_pharma/shared/mcp_gateway.py").read_text(encoding="utf-8")
    for s in states:
        assert f'"{s}"' in src, s


# ── 编排 ───────────────────────────────────────────────────────────────────────────────
def test_编排_MCP地址默认值与登记表一致() -> None:
    from poc_pharma.shared import mcp_registry as reg
    assert reg.SERVERS["company_files"].host_default == "http://mcpfiles:8000"
    assert reg.SERVERS["cloud_storage"].host_default == "http://mcpcloud:8000"


def test_新模块进mypy渐进闸() -> None:
    gate = (ROOT / "scripts/typecheck_gradual.sh").read_text(encoding="utf-8")
    for m in ("shared/mcp_registry.py", "shared/mcp_stdio.py", "shared/mcp_gateway.py", "shared/mcp_host.py",
              "shared/mcp_tool.py", "mcp_api.py"):
        assert f"  {m}" in gate, m
