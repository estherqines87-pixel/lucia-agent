"""四个老上传入口接查毒：价格导入 / 头像 / 内容中心素材（单请求 + 分片）/ 组织导入。

锁住：
① 没配引擎 = 照原样放行：业务结果（回包其余字段 / 暂存 / 保存的东西）与「不接查毒」逐字节一样（对拍），回包多一个 scan「未启用查毒」；
② 命中 = 拒收（422 + 拦下时那句话）+ 查毒记录里有一条 blocked（来源分得清）+ 什么都不保存；
③ 四个来源都登记进 file_guard.SOURCES（查毒记录页按来源显示）。
"""
from __future__ import annotations

import copy
import hashlib
import io
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import dashboard_api, org_api, profile_api
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import content_upload as cu
from poc_pharma.shared import file_guard, virus_scan
from poc_pharma.tests.unit import test_content_center_1018 as cc_t
from poc_pharma.tests.unit.test_price_batch_a import (  # noqa: F401 (world=夹具)
    _HEAD,
    _client,
    _csv_bytes,
    world,
)
from poc_pharma.tests.unit.test_v1020_upload import (  # noqa: F401 (cli=夹具)
    CH,
    MP4,
    _body,
    _draft,
    _put,
    _wait,
    cli,
)

mem = cc_t.mem


@pytest.fixture(autouse=True)
def _quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    file_guard._ALERT_AT.clear()

    async def _deliver(eid: Any, text: str, **_k: Any) -> bool:
        return True
    monkeypatch.setattr("poc_pharma.shared.argus_notify.deliver", _deliver)


def _rows() -> list[dict[str, Any]]:
    return list(file_guard._backend.rows)  # type: ignore[attr-defined]


def _no_scan(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """「原来」＝不接查毒：把共用的查毒入口换成什么都不做（只记被叫过），用来对拍其余行为一字不差。"""
    seen: list[str] = []

    async def _skip(name: str, raw: Any, source: str, user: dict[str, Any], path: Any = None) -> dict[str, Any]:
        seen.append(source)
        return {}
    monkeypatch.setattr(dashboard_api, "_scan_or_422", _skip)
    return seen


def _eicar_csv() -> bytes:
    return _csv_bytes([_HEAD, ["P1", "", "", "", "", "48", "", "", "", ""]]) + b"\n" + virus_scan.EICAR


def test_四个来源都登记了() -> None:
    for k, v in {"price": "价格导入", "avatar": "头像", "content": "内容中心素材", "org": "组织导入"}.items():
        assert file_guard.SOURCES[k] == v and len(k) <= 16           # 记录表 source 列宽 16


# ══ 价格导入 ══════════════════════════════════════════════════════════════════════════════════
_PRICE_ROWS = [["P1", "", "", "", "", "48", "", "", "", ""], ["", "普通品A", "", "", "", "33", "", "", "", ""]]


def _price(c: TestClient, raw: bytes, name: str = "价格.csv") -> Any:
    return c.post("/api/dashboard/prices/import/preview", files={"file": (name, raw, "text/csv")})


def _strip(d: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in d.items() if k not in ("scan", "batch_token")}
    return copy.deepcopy(out)


def test_价格导入_没配引擎_对拍逐字节一样_只多一个未启用查毒(world, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    raw = _csv_bytes([_HEAD, *_PRICE_ROWS])
    got = _price(_client(), raw)
    assert got.status_code == 200, got.text
    a = got.json()
    assert a["scan"]["state"] == "skipped" and a["scan"]["label"] == "未启用查毒" and a["scan"]["blocked"] is False
    stored_a = {k: v for k, v in world.redis.store.items()}
    rec = [r for r in _rows() if r["source"] == "price"]
    assert len(rec) == 1 and rec[0]["blocked"] is False and rec[0]["state"] == "skipped"

    seen = _no_scan(monkeypatch)
    world.redis.store.clear()
    b = _price(_client(), raw).json()
    assert seen == ["price"]
    assert _strip(a) == _strip(b)                                      # 回包其余字段一字不差
    import json
    pa_ = [json.loads(v) for v in stored_a.values()]
    pb_ = [json.loads(v) for v in world.redis.store.values()]
    for p in (*pa_, *pb_):
        p.pop("created_at", None)
    assert pa_ == pb_                                                  # 暂存的预览一字不差


def test_价格导入_命中_422_不解析不暂存_有拦下记录(world, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = _price(_client(), _eicar_csv())
    assert r.status_code == 422 and r.json()["detail"] == file_guard.MSG["infected"]
    assert world.redis.store == {}
    rec = [x for x in _rows() if x["source"] == "price"]
    assert rec and rec[-1]["blocked"] is True and rec[-1]["state"] == "infected"


def test_价格导入_伪装成表格的程序_没配引擎也按结构风险拦(world) -> None:  # noqa: F811
    r = _price(_client(), b"MZ\x90\x00" + b"\x00" * 200, name="价格.csv")
    assert r.status_code == 422 and r.json()["detail"] == file_guard.MSG["suspicious"]   # 与知识库等其它入口同一口径
    assert world.redis.store == {}


# ══ 头像 ═════════════════════════════════════════════════════════════════════════════════════
def _avatar_app(monkeypatch: pytest.MonkeyPatch, saved: list[Any]) -> TestClient:
    from poc_pharma.shared import avatar_media, user_profile

    async def fake_user() -> dict[str, Any]:
        return {"user_id": 5, "role": "staff", "enterprise_id": 7, "name": "员工"}

    async def _proc(data: bytes) -> Any:
        if not data:
            raise avatar_media.AvatarError("没收到图片")
        return {"bytes": hashlib.sha256(data).hexdigest()}

    async def _set(uid: int, eid: Any, av: Any) -> dict[str, Any]:
        saved.append((uid, eid, av))
        return {"kind": "upload", "url": f"/api/dashboard/avatars/{uid}?v=x"}
    monkeypatch.setattr(avatar_media, "process_async", _proc)
    monkeypatch.setattr(user_profile, "set_avatar_upload", _set)
    app = FastAPI()
    app.include_router(profile_api.router)
    app.dependency_overrides[dashboard_api.current_user] = fake_user
    return TestClient(app)


def _png(extra: bytes = b"") -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(buf, format="PNG")
    return buf.getvalue() + extra


def test_头像_没配引擎_对拍_只多一个未启用查毒(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[Any] = []
    c = _avatar_app(monkeypatch, saved)
    a = c.post("/api/dashboard/me/avatar", files={"file": ("me.png", _png(), "image/png")}).json()
    assert a["scan"]["label"] == "未启用查毒" and a["scan"]["blocked"] is False
    assert [r for r in _rows() if r["source"] == "avatar"][0]["user_id"] == 5
    seen = _no_scan(monkeypatch)
    b = c.post("/api/dashboard/me/avatar", files={"file": ("me.png", _png(), "image/png")}).json()
    assert seen == ["avatar"]
    assert {k: v for k, v in a.items() if k != "scan"} == {k: v for k, v in b.items() if k != "scan"}
    assert saved[0] == saved[1]                                         # 保存的头像一字不差


def test_头像_空文件照原样交给转码报错_不记查毒(monkeypatch: pytest.MonkeyPatch) -> None:
    c = _avatar_app(monkeypatch, [])
    r = c.post("/api/dashboard/me/avatar", files={"file": ("me.png", b"", "image/png")})
    assert r.status_code == 400 and r.json()["detail"] == "没收到图片"
    assert not [x for x in _rows() if x["source"] == "avatar"]


def test_头像_命中_422_不保存(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[Any] = []
    c = _avatar_app(monkeypatch, saved)
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = c.post("/api/dashboard/me/avatar", files={"file": ("me.png", _png(virus_scan.EICAR), "image/png")})
    assert r.status_code == 422 and r.json()["detail"] == file_guard.MSG["infected"]
    assert saved == []
    assert [x for x in _rows() if x["source"] == "avatar"][-1]["blocked"] is True


# ══ 组织导入 ═════════════════════════════════════════════════════════════════════════════════
def _org_app(monkeypatch: pytest.MonkeyPatch, calls: list[Any]) -> TestClient:
    from poc_pharma.shared import org_import as oi

    async def fake_user() -> dict[str, Any]:
        return {"user_id": 1, "role": "boss", "enterprise_id": 7, "name": "老板"}

    async def _up(eid: int, uid: Any, platform: str, filename: str, raw: bytes, viewer: Any = None) -> dict[str, Any]:
        if platform not in oi.PLATFORMS:
            raise oi.OrgImportError("bad_platform")
        calls.append((eid, uid, platform, filename, hashlib.sha256(raw).hexdigest()))
        return {"batch_id": 3, "platform": platform, "rows": 2, "columns": ["姓名", "部门"]}
    monkeypatch.setattr(oi, "upload", _up)
    app = FastAPI()
    app.include_router(org_api.router)
    app.dependency_overrides[org_api._org_importer_stepup] = fake_user
    return TestClient(app)


def test_组织导入_没配引擎_对拍_只多一个未启用查毒(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    c = _org_app(monkeypatch, calls)
    raw = "姓名,部门\n张三,销售部\n".encode()
    a = c.post("/api/dashboard/org/import/upload", data={"platform": "feishu"}, files={"file": ("员工.csv", raw, "text/csv")}).json()
    assert a["scan"]["label"] == "未启用查毒"
    seen = _no_scan(monkeypatch)
    b = c.post("/api/dashboard/org/import/upload", data={"platform": "feishu"}, files={"file": ("员工.csv", raw, "text/csv")}).json()
    assert seen == ["org"] and calls[0] == calls[1]
    assert {k: v for k, v in a.items() if k != "scan"} == {k: v for k, v in b.items() if k != "scan"}


def test_组织导入_命中_422_不建批次_来源不对不查毒(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    c = _org_app(monkeypatch, calls)
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = c.post("/api/dashboard/org/import/upload", data={"platform": "feishu"},
               files={"file": ("员工.csv", b"name\n" + virus_scan.EICAR, "text/csv")})
    assert r.status_code == 422 and calls == []
    assert [x for x in _rows() if x["source"] == "org"][-1]["blocked"] is True
    n = len(_rows())
    r2 = c.post("/api/dashboard/org/import/upload", data={"platform": "nope"}, files={"file": ("a.csv", b"x", "text/csv")})
    assert r2.status_code == 400 and len(_rows()) == n                 # 原来的报错原样·不记查毒


# ══ 内容中心素材 ═════════════════════════════════════════════════════════════════════════════
def test_内容中心_单请求_没配引擎_对拍_只多一个未启用查毒(cli: tuple, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    c, who = cli
    did = _draft(c)
    data = _body(3000)
    a = c.post(f"/api/content/drafts/{did}/media", files={"file": ("a.mp4", data, "video/mp4")})
    assert a.status_code == 200, a.text
    ja = a.json()
    assert ja["scan"]["label"] == "未启用查毒" and ja["scan"]["blocked"] is False
    rec = [r for r in _rows() if r["source"] == "content"]
    assert len(rec) == 1 and rec[0]["user_id"] == who["u"]["user_id"]

    async def _off(eid: int, uid: Any, name: str, path: Path) -> dict[str, Any]:   # 「原来」＝不查毒
        return {}
    monkeypatch.setattr(cu, "_scan_path", _off)
    did2 = _draft(c)
    jb = c.post(f"/api/content/drafts/{did2}/media", files={"file": ("a.mp4", data, "video/mp4")}).json()
    ma, mb = dict(ja["media"]), dict(jb["media"])
    for k in ("id", "name", "rel_path", "added_at", "url", "thumb_url", "preview_url"):
        ma.pop(k, None)
        mb.pop(k, None)
    assert ma == mb                                                     # 素材条目（去掉随机编号 / 时间）一字不差


def test_内容中心_单请求_命中_422_文件当场删(cli: tuple) -> None:  # noqa: F811
    c, _ = cli
    did = _draft(c)
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = c.post(f"/api/content/drafts/{did}/media", files={"file": ("a.mp4", MP4 + virus_scan.EICAR, "video/mp4")})
    assert r.status_code == 422 and r.json()["detail"] == file_guard.MSG["infected"]
    assert list(cs.media_dir(7, did).iterdir()) == []
    assert c.get(f"/api/content/drafts/{did}").json()["media"] == []
    assert [x for x in _rows() if x["source"] == "content"][-1]["blocked"] is True


def _chunked(c: TestClient, did: int, data: bytes) -> dict[str, Any]:
    r = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "clip.mp4", "size": len(data)})
    assert r.status_code == 200, r.text
    uid = r.json()["id"]
    for i in range(0, len(data), CH):
        assert _put(c, did, uid, i // CH, data[i:i + CH]).status_code == 200
    r = c.post(f"/api/content/drafts/{did}/uploads/{uid}/complete", json={"sha256": hashlib.sha256(data).hexdigest()})
    assert r.status_code == 200, r.text
    return _wait(c, did, uid)


def test_内容中心_分片_没配引擎照常入库_结果标未启用查毒(cli: tuple) -> None:  # noqa: F811
    c, who = cli
    did = _draft(c)
    j = _chunked(c, did, _body(2 * CH + 100))
    assert j["upload"]["state"] == "done" and j["upload"]["scan"]["label"] == "未启用查毒"
    assert len(c.get(f"/api/content/drafts/{did}").json()["media"]) == 1
    assert [r for r in _rows() if r["source"] == "content"][-1]["user_id"] == who["u"]["user_id"]


def test_内容中心_分片_命中_标失败_数据删掉_不进素材(cli: tuple) -> None:  # noqa: F811
    c, _ = cli
    did = _draft(c)
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    data = (MP4 + virus_scan.EICAR + _body(2 * CH))[: 2 * CH + 100]
    j = _chunked(c, did, data)
    assert j["upload"]["state"] == "failed" and j["upload"]["error"] == file_guard.MSG["infected"]
    assert j["upload"]["scan"]["blocked"] is True
    assert c.get(f"/api/content/drafts/{did}").json()["media"] == []
    assert list(cs.media_dir(7, did).iterdir()) == []
