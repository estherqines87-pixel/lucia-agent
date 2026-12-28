# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么（与同类测试文件同口径）
"""对话中枢里同事生成的附件、以及「用了 N 步」随对话保留。

起因：实测 Atlas 算出的「R1 按房间统计.xlsx」与红点位置图 png，当场能看能下，重新点进这个对话附件就没了（前端保存对话
时把附件和步骤整个剥掉；文件本身只随那一次回复以 base64 带回）。锁住：
① 存储：复用上传原件那套（shared/upload_vault·同表同加密同目录），origin=output 区分；默认 90 天（OUTPUT_FILES_KEEP_DAYS 可调·0=不存）；
   磁盘无明文与文件名；没钥匙 / 没个人账号不存；
② 取文件只本人：别人 / 别企业 / 老板 → 404（不给信号）；自己的过期 / 删了 / 解不开 → 410；上传原件编号与生成文件编号互不通用；
③ 跟对话一起删：界面删会话（chat-sync dels）/ 删账户 / 企业保留期；企业总量上限把生成文件算进去（超了先删最旧）；
④「最近 7 天上传的文件」与计算沙箱取原件只认上传原件；
⑤ main 两个入口（/ask、/ask-multi·多任务汇总的附件也算）在转给浏览器之前存，帧里 base64 与引用同时在；只有界面声明 keep_files 才存；
⑥ 取文件接口：字节 + 类型白名单 + RFC 5987 中文文件名 + 不让浏览器按内容渲染；
⑦ 迁移 0029 / schema / 代码自愈同一句；
⑧ 前端：两个对话界面共用 chatAtts（保存时只剥 base64、留引用与步骤·1.6MB 截断不单独丢它们·node 真跑）、按引用取回、过期灰字、三语。
数据库用内存后端（与 _PgBackend 同接口），另有一组用假连接核对新 SQL 都带本人与企业条件。"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet

from poc_pharma.shared import upload_vault as uv

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
ME = {"user_id": 7, "enterprise_id": 1, "role": "sales", "open_id": "ou_me"}
PEER = {"user_id": 8, "enterprise_id": 1, "role": "sales"}
BOSS = {"user_id": 1, "enterprise_id": 1, "role": "boss"}
OTHER_ENT = {"user_id": 7, "enterprise_id": 2, "role": "sales"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("UPLOAD_VAULT", "1")
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("UPLOAD_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("UPLOAD_VAULT_ALLOW_UNMOUNTED", "1")
    monkeypatch.setenv("UPLOAD_VAULT_MIN_FREE_MB", "0")
    monkeypatch.delenv("UPLOAD_VAULT_MAX_GB", raising=False)
    monkeypatch.delenv("OUTPUT_FILES_KEEP_DAYS", raising=False)
    monkeypatch.setattr(uv, "_backend", uv.MemBackend())
    uv._logged.clear()
    return tmp_path / "vault"


def _files(d: Path) -> list[Path]:
    return [f for f in d.rglob("*") if f.is_file()] if d.exists() else []


def _live(owner: int | None = None) -> set[str]:
    return {k for k, r in uv._backend.rows.items() if r["deleted_at"] is None and (owner is None or r["owner_uid"] == owner)}


# ═══════════════ ① 存储 ═══════════════
async def test_存进去加密_磁盘无明文与文件名_来源为生成_默认留90天(vault: Path) -> None:
    raw = b"PK\x03\x04 R1-room-stats SECRET-CELL " * 40
    ref = await uv.store_output(ME, "R1按房间统计.xlsx", XLSX, raw, "c1abc")
    assert ref and set(ref) == {"id", "name", "mime", "size", "days"} and ref["days"] == 90   # days 给界面说「保留 N 天」
    assert re.fullmatch(r"[0-9a-f]{32}", ref["id"]) and ref["name"] == "R1按房间统计.xlsx"
    assert ref["mime"] == XLSX and ref["size"] == len(raw)
    [fp] = _files(vault)
    assert fp.name == f"{ref['id']}.luv" and "R1" not in str(fp) and fp.parent.parent.name == "e1"
    assert b"SECRET-CELL" not in fp.read_bytes() and raw[:20] not in fp.read_bytes()
    row = uv._backend.rows[ref["id"]]
    assert row["origin"] == "output" and row["conv_id"] == "c1abc" and row["owner_uid"] == 7
    assert "R1按房间统计" not in row["name_enc"] and row["sha256_keyed"]   # 整段文件名（随机密文里碰巧出现「R1」两个字符会误报）
    left = (row["expires_at"] - datetime.now(UTC)).total_seconds() / 86400
    assert 89.9 < left <= 90.0
    assert await uv.read_output(ME, ref["id"]) == ("R1按房间统计.xlsx", XLSX, raw)


async def test_保留天数可调_0不存_坏值按默认(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OUTPUT_FILES_KEEP_DAYS", "30")
    ref = await uv.store_output(ME, "a.png", "image/png", b"\x89PNG..", "c1")
    left = (uv._backend.rows[ref["id"]]["expires_at"] - datetime.now(UTC)).total_seconds() / 86400
    assert 29.9 < left <= 30.0
    monkeypatch.setenv("OUTPUT_FILES_KEEP_DAYS", "0")
    assert await uv.store_output(ME, "b.png", "image/png", b"\x89PNG..", "c1") is None
    monkeypatch.setenv("OUTPUT_FILES_KEEP_DAYS", "abc")
    assert uv.output_keep_days() == 90
    monkeypatch.setenv("UPLOAD_VAULT", "0")                        # 总开关关了：两种都不存
    assert await uv.store_output(ME, "c.png", "image/png", b"x", "c1") is None


async def test_没钥匙不存_没个人账号不存(vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    for who in ({"enterprise_id": 1, "role": "boss"}, {"user_id": 3, "enterprise_id": 1, "role": "vendor"},
                {"user_id": 3, "enterprise_id": 1, "legacy": True}):
        assert await uv.store_output(who, "a.png", "image/png", b"x", "c1") is None
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    assert await uv.store_output(ME, "a.png", "image/png", b"x", "c1") is None
    assert await uv.store_output(ME, "b.png", "image/png", b"y", "c1") is None
    assert _files(vault) == [] and uv._backend.rows == {}
    assert capsys.readouterr().out.count("同事生成的文件不保存") == 1   # 日志只记一次


async def test_写盘失败或登记失败_不留半截(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(row: dict[str, Any], cap: int) -> list[dict[str, Any]]:
        raise RuntimeError("db down")
    monkeypatch.setattr(uv._backend, "insert_with_cap", fail)
    assert await uv.store_output(ME, "a.png", "image/png", b"x" * 100, "c1") is None   # 永不抛
    assert _files(vault) == []


async def test_同一份字节_生成文件不跟上传原件去重(vault: Path) -> None:
    up = await uv.store(ME, "a.png", "image/png", b"same-bytes", "c1")
    out = await uv.store_output(ME, "a.png", "image/png", b"same-bytes", "c1")
    assert up and out and up["id"] != out["id"]
    up2 = await uv.store(ME, "a.png", "image/png", b"same-bytes", "c1")   # 上传原件去重只在上传原件里找
    assert up2["id"] == up["id"] and uv._backend.rows[out["id"]]["origin"] == "output"


# ═══════════════ ② 只本人 / 404 与 410 ═══════════════
@pytest.mark.parametrize("who", [PEER, BOSS, OTHER_ENT])
async def test_别人别企业老板都取不到_404不给信号(vault: Path, who: dict[str, Any]) -> None:
    ref = await uv.store_output(ME, "a.png", "image/png", b"hello", "c1")
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(who, ref["id"])
    assert ei.value.status == 404 and ei.value.key == "not_found"
    uv._backend.rows[ref["id"]]["expires_at"] = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(who, ref["id"])
    assert ei.value.status == 404                                   # 别人的过期文件也只是 404（不泄露「它存在过」）


@pytest.mark.parametrize("bad", ["../../etc/passwd", "A" * 32, "a" * 31, "", "%2e%2e" + "a" * 26])
async def test_猜编号与路径穿越404(vault: Path, bad: str) -> None:
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(ME, bad)
    assert ei.value.status == 404


async def test_没有个人账号403(vault: Path) -> None:
    ref = await uv.store_output(ME, "a.png", "image/png", b"hello", "c1")
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output({"enterprise_id": 1, "role": "boss", "legacy": True}, ref["id"])
    assert ei.value.status == 403


async def test_上传原件与生成文件编号互不通用(vault: Path) -> None:
    up = await uv.store(ME, "u.txt", "text/plain", b"uploaded")
    out = await uv.store_output(ME, "o.txt", "text/plain", b"generated", "c1")
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(ME, up["id"])                         # 上传原件不能从生成文件接口取
    assert ei.value.status == 404
    with pytest.raises(uv.VaultError) as ei:
        await uv.read(ME, out["id"])                               # 生成文件不能被「重新读取 / 计算沙箱」当原件取
    assert ei.value.status == 404


async def test_自己的过期410_删了410_登记清掉后404(vault: Path) -> None:
    a = await uv.store_output(ME, "a.png", "image/png", b"aaa", "c1")
    b = await uv.store_output(ME, "b.png", "image/png", b"bbb", "c1")
    uv._backend.rows[a["id"]]["expires_at"] = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(ME, a["id"])
    assert ei.value.status == 410 and ei.value.message == "文件已过期或已被删除"
    assert (await uv.sweep())["expired"] == 1 and [p.stem for p in _files(vault)] == [b["id"]]
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(ME, a["id"])
    assert ei.value.status == 410
    uv._backend.rows[a["id"]]["deleted_at"] = datetime.now(UTC) - timedelta(days=31)
    await uv.sweep()                                                # 标删除满 30 天的登记行清掉
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(ME, a["id"])
    assert ei.value.status == 404


async def test_换钥匙_文件坏了_文件没了_都410并清理(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = await uv.store_output(ME, "a.png", "image/png", b"aaa" * 50, "c1")
    b = await uv.store_output(ME, "b.png", "image/png", b"bbb" * 50, "c1")
    c = await uv.store_output(ME, "c.png", "image/png", b"ccc" * 50, "c1")
    pb = uv._path(1, b["id"])
    data = bytearray(pb.read_bytes())
    data[-1] ^= 0xFF
    pb.write_bytes(bytes(data))
    uv._path(1, c["id"]).unlink()
    for ref, why in ((b, "unreadable"), (c, "missing")):
        with pytest.raises(uv.VaultError) as ei:
            await uv.read_output(ME, ref["id"])
        assert ei.value.status == 410 and uv._backend.rows[ref["id"]]["delete_reason"] == why
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(ME, a["id"])
    assert ei.value.status == 410 and uv._backend.rows[a["id"]]["delete_reason"] == "key_changed"
    assert _files(vault) == []


async def test_钥匙暂时不在_410但不清理(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = await uv.store_output(ME, "a.png", "image/png", b"aaa", "c1")
    key = os.environ["CONVO_ENC_KEY"]
    monkeypatch.delenv("CONVO_ENC_KEY")
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(ME, a["id"])
    assert ei.value.status == 410 and uv._backend.rows[a["id"]]["deleted_at"] is None
    monkeypatch.setenv("CONVO_ENC_KEY", key)
    assert (await uv.read_output(ME, a["id"]))[2] == b"aaa"


# ═══════════════ ③ 跟对话一起删 / 总量 ═══════════════
async def test_删会话连带删_只删该会话删除时刻之前生成的(vault: Path) -> None:
    old = await uv.store_output(ME, "old.png", "image/png", b"o", "cA")
    other_conv = await uv.store_output(ME, "x.png", "image/png", b"x", "cB")
    peer_same_conv = await uv.store_output(PEER, "p.png", "image/png", b"p", "cA")
    up_same_conv = await uv.store(ME, "up.txt", "text/plain", b"u", "cA")
    ts = datetime.now(UTC).timestamp() * 1000 - 120_000                  # 浏览器时钟慢 2 分钟：刚生成的也要删
    newer = await uv.store_output(ME, "new.png", "image/png", b"n", "cA")   # 会话号日后被重新用上：删除之后的新文件不受影响
    uv._backend.rows[newer["id"]]["created_at"] = datetime.now(UTC) + timedelta(days=2)
    assert await uv.forget_convs(1, 7, {"cA": ts}) == 1
    live = _live()
    assert old["id"] not in live and uv._backend.rows[old["id"]]["delete_reason"] == "conv_deleted"
    assert {other_conv["id"], peer_same_conv["id"], up_same_conv["id"], newer["id"]} <= live
    assert not uv._path(1, old["id"]).exists()
    with pytest.raises(uv.VaultError) as ei:
        await uv.read_output(ME, old["id"])
    assert ei.value.status == 410
    assert await uv.forget_convs(2, 7, {"cB": ts + 10**6}) == 0     # 别的企业同号不动本企业的
    assert other_conv["id"] in _live()


async def test_删会话_墓碑清洗_坏数据不抛_失败返回负一(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ref = await uv.store_output(ME, "a.png", "image/png", b"a", "cA1")
    ts = datetime.now(UTC).timestamp() * 1000 + 1
    assert await uv.forget_convs(1, 7, {"c-A'1;--": ts, "x": "nope", "": 5, "y": -1}) == 1   # 只留字母数字（与对话记录删除同一套）
    assert ref["id"] not in _live()
    assert await uv.forget_convs(1, None, {"cA1": ts}) == 0
    assert await uv.forget_convs(1, 7, ["not", "dict"]) == 0

    async def boom(*a: Any) -> list[Any]:
        raise RuntimeError("db down")
    monkeypatch.setattr(uv._backend, "delete_conv_outputs", boom)
    assert await uv.forget_convs(1, 7, {"cA1": ts}) == -1


async def test_删账户连带删生成的文件(vault: Path) -> None:
    for i in range(2):
        await uv.store_output(ME, f"o{i}.png", "image/png", os.urandom(30), "c1")
    await uv.store(ME, "u.txt", "", os.urandom(30))
    keep = await uv.store_output(PEER, "p.png", "image/png", os.urandom(30), "c1")
    assert await uv.forget_user(7) == 3
    assert [p.stem for p in _files(vault)] == [keep["id"]]


async def test_企业保留期连带删_只删本企业满期的生成文件(vault: Path) -> None:
    old = await uv.store_output(ME, "old.png", "image/png", b"o", "c1")
    fresh = await uv.store_output(ME, "new.png", "image/png", b"n", "c1")
    old_up = await uv.store(ME, "up.txt", "", b"u")
    other = await uv.store_output(OTHER_ENT, "e2.png", "image/png", b"e", "c1")
    for vid in (old["id"], old_up["id"], other["id"]):
        uv._backend.rows[vid]["created_at"] = datetime.now(UTC) - timedelta(days=40)
    assert await uv.purge_outputs_for(1, 30) == 1
    assert _live() == {fresh["id"], old_up["id"], other["id"]}
    assert uv._backend.rows[old["id"]]["delete_reason"] == "retention" and not uv._path(1, old["id"]).exists()
    assert await uv.purge_outputs_for(1, 0) == 0                    # 0=永久不删


def test_企业保留期清理里接上了() -> None:
    src = (ROOT / "poc_pharma/db/conversation_store.py").read_text(encoding="utf-8")
    body = src[src.index("async def purge_expired"):]
    assert "upload_vault.purge_outputs_for(int(e[\"enterprise_id\"]), int(e[\"convo_retention_days\"]))" in body


async def test_企业保留期_purge_expired真调到(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import conversation_store as cs
    from poc_pharma.db import db_client
    from poc_pharma.shared import hub_transcript

    class _C:
        async def fetch(self, q: str, *a: Any) -> list[dict[str, Any]]:
            return [{"enterprise_id": 5, "convo_retention_days": 30}]

        async def execute(self, q: str, *a: Any) -> str:
            return "DELETE 0"

    @asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield _C()
    seen: list[tuple[int, int]] = []

    async def _po(eid: int, days: int) -> int:
        seen.append((eid, days))
        return 0

    async def _ht(eid: int, days: int) -> int:
        return 0
    monkeypatch.setattr(db_client, "get_connection", _gc)
    monkeypatch.setattr(uv, "purge_outputs_for", _po)
    monkeypatch.setattr(hub_transcript, "purge_expired_for", _ht)
    await cs.purge_expired()
    assert seen == [(5, 30)]


async def test_企业总量封顶_生成文件也算_超了先删最旧(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """超了只删**本人**最旧的（原件 / 生成的文件都算）——别人的一份都不动。"""
    monkeypatch.setenv("UPLOAD_VAULT_MAX_GB", str(1200 / 1024 ** 3))   # 约 1200 字节
    up = await uv.store(ME, "u", "", os.urandom(500))
    o1 = await uv.store_output(PEER, "o1.png", "image/png", os.urandom(500), "c1")
    o2 = await uv.store_output(ME, "o2.png", "image/png", os.urandom(500), "c1")
    assert up and o1 and o2
    assert _live() == {o1["id"], o2["id"]} and uv._backend.rows[up["id"]]["delete_reason"] == "capacity"
    o3 = await uv.store_output(ME, "o3.png", "image/png", os.urandom(500), "c1")
    assert _live() == {o1["id"], o3["id"]} and uv._backend.rows[o2["id"]]["delete_reason"] == "capacity"
    assert uv._backend.rows[o1["id"]].get("deleted_at") is None, "别人的（PEER）一份都不删"
    assert sorted(p.stem for p in _files(vault)) == sorted([o1["id"], o3["id"]])
    assert await uv.store_output(ME, "huge.png", "image/png", os.urandom(2000), "c1") is None   # 单个比上限还大：不存


# ═══════════════ ④ 上传原件列表不混入 ═══════════════
async def test_最近7天上传的文件只列上传原件_计算沙箱取原件也只认上传原件(vault: Path) -> None:
    up = await uv.store(ME, "图纸.dxf", "image/vnd.dxf", b"0\nSECTION\n", "c1")
    await uv.store_output(ME, "R1按房间统计.xlsx", XLSX, b"PK..", "c1")
    lst = await uv.list_mine(ME)
    assert [f["id"] for f in lst["files"]] == [up["id"]] and lst["days"] == 7
    assert [x["id"] for x in await uv.conv_uploads(1, 7, "c1", None)] == [up["id"]]


# ═══════════════ 真 SQL：新语句都带本人与企业条件 ═══════════════
class _RecConn:
    def __init__(self) -> None:
        self.sql: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, q: str, *a: Any) -> str:
        self.sql.append((q, a))
        return "UPDATE 0"

    async def fetchval(self, q: str, *a: Any) -> Any:
        self.sql.append((q, a))
        return None

    async def fetchrow(self, q: str, *a: Any) -> Any:
        self.sql.append((q, a))
        return None

    async def fetch(self, q: str, *a: Any) -> list[Any]:
        self.sql.append((q, a))
        return []


async def test_PG后端新SQL都带本人企业与来源条件(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import db_client
    conn = _RecConn()

    @asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield conn
    monkeypatch.setattr(db_client, "get_connection", _gc)
    monkeypatch.setattr(uv._PgBackend, "_ddl_done", True)
    be = uv._PgBackend()
    await be.get_live("a" * 32, 1, 7, uv.OUTPUT)
    await be.get_owned("a" * 32, 1, 7, uv.OUTPUT)
    await be.list_live(1, 7)
    await be.delete_conv_outputs(1, 7, [("cA", 1.0)])
    for q, args in conn.sql:
        assert "owner_uid=" in q and "enterprise_id IS NOT DISTINCT FROM" in q, q
        assert 7 in args
    assert conn.sql[0][1][-1] == "output" and conn.sql[2][1][-1] == "upload"     # 按编号取 / 列表都带来源
    assert "origin='output'" in conn.sql[3][0]
    conn.sql.clear()
    await be.purge_outputs(1, 30)
    await be.find_dup(1, 7, "m", "fp")
    assert "($1::int IS NULL OR enterprise_id=$1) AND origin='output'" in conn.sql[0][0]
    assert "origin='upload'" in conn.sql[1][0]                                   # 上传原件去重不去找生成的文件


# ═══════════════ ⑤ main 两个入口 ═══════════════
def _att(name: str, mime: str, raw: bytes) -> dict[str, Any]:
    return {"name": name, "mime": mime, "size": len(raw), "b64": base64.b64encode(raw).decode()}


async def test_keep_outputs_存了加引用_base64照旧保留(vault: Path) -> None:
    from poc_pharma import dashboard_api as da
    png, xlsx = b"\x89PNG red dots", b"PK room stats"
    atts = [_att("红点位置图.png", "image/png", png), _att("R1按房间统计.xlsx", XLSX, xlsx),
            {"name": "大.pdf", "mime": "application/pdf", "size": 99, "b64": "", "too_large": True},
            {"name": "坏.png", "mime": "image/png", "b64": "@@@not base64@@@"}]
    out = await da._keep_outputs(dict(ME), "c1abc", atts, True)
    assert out[0]["b64"] == atts[0]["b64"] and out[1]["b64"] == atts[1]["b64"]        # 当场照旧内联
    assert out[0]["ref"]["name"] == "红点位置图.png" and out[0]["ref"]["mime"] == "image/png"
    assert out[1]["ref"]["size"] == len(xlsx)
    assert "ref" not in out[2] and "ref" not in out[3]                               # 过大 / 坏数据：原样
    assert await uv.read_output(ME, out[0]["ref"]["id"]) == ("红点位置图.png", "image/png", png)
    assert uv._backend.rows[out[1]["ref"]["id"]]["conv_id"] == "c1abc"
    assert "ref" not in atts[0]                                                      # 不改调用方的原对象


async def test_keep_outputs_界面没声明不存_没钥匙原样(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as da
    atts = [_att("a.png", "image/png", b"x")]
    assert await da._keep_outputs(dict(ME), "c1", atts, False) is atts and uv._backend.rows == {}
    monkeypatch.delenv("CONVO_ENC_KEY")
    assert await da._keep_outputs(dict(ME), "c1", atts, True) == atts and uv._backend.rows == {}
    assert await da._keep_outputs(dict(ME), "c1", [], True) == []


def test_请求体有keep_files_默认不存() -> None:
    from poc_pharma import dashboard_api as da
    assert da.DashboardAskBody().keep_files is False and da.DashboardAskMultiBody(keep_files=True).keep_files is True


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def incr(self, k: str) -> int:
        self.kv[k] = int(self.kv.get(k, 0)) + 1
        return self.kv[k]

    async def expire(self, *a: Any) -> None:
        return None

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, ex: Any = None) -> None:
        self.kv[k] = v

    async def delete(self, k: str) -> None:
        self.kv.pop(k, None)


@pytest.fixture
def multi_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma import dashboard_api as dapi
    from poc_pharma.shared import webauth
    r = _FakeRedis()

    async def _r() -> Any:
        return r
    monkeypatch.setattr(dapi, "_stick_r", _r)
    monkeypatch.setattr(webauth, "_get_redis", _r)
    monkeypatch.setattr(dapi, "_hub_on", lambda cid: False)

    async def _noop(*a: Any, **k: Any) -> Any:
        return None
    import poc_pharma.compute_api as ca
    import poc_pharma.sys_actions_api as sa
    monkeypatch.setattr(sa, "note_client_cards", _noop)
    monkeypatch.setattr(ca, "note_live_turn", _noop)

    async def _cards(*a: Any, **k: Any) -> list[Any]:
        return []
    monkeypatch.setattr(sa, "pop_turn_cards", _cards)
    return dapi


async def _sse_frames(resp: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    async for chunk in resp.body_iterator:
        s = chunk if isinstance(chunk, str) else chunk.decode()
        for part in s.split("\n\n"):
            if part.startswith("data: "):
                out.append(json.loads(part[6:]))
    return out


async def test_ask_multi_单任务_done帧同时带base64与引用(vault: Path, multi_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    dapi = multi_env

    async def _split(message: str, locked: Any, stick: Any = None, context: Any = None,
                     eid: Any = None) -> list[dict[str, str]]:   # 拆任务多传企业号（跟着指派模型）
        return [{"agent": "cockpit", "task": message}]

    async def _st(url: str, *a: Any, **k: Any):
        yield ("done", {"ok": True, "reply": "算好了", "attachments": [_att("R1按房间统计.xlsx", XLSX, b"PK1")]})
    monkeypatch.setattr(dapi, "_split_tasks", _split)
    monkeypatch.setattr(dapi, "_stream_task", _st)
    resp = await dapi.dashboard_ask_multi(dapi.DashboardAskMultiBody(message="按房间统计", conv="c1abc", keep_files=True), user=dict(ME))
    done = (await _sse_frames(resp))[-1]
    [a] = done["attachments"]
    assert a["b64"] == base64.b64encode(b"PK1").decode() and a["ref"]["name"] == "R1按房间统计.xlsx"
    assert uv._backend.rows[a["ref"]["id"]]["conv_id"] == "c1abc"
    # 浮层面板 / 旧桌面包不声明 → 不存（与原来逐字节一样）
    resp = await dapi.dashboard_ask_multi(dapi.DashboardAskMultiBody(message="按房间统计", conv="panel-x"), user=dict(ME))
    done = (await _sse_frames(resp))[-1]
    assert "ref" not in done["attachments"][0] and len(uv._backend.rows) == 1


async def test_ask_multi_多任务汇总的附件也存(vault: Path, multi_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    dapi = multi_env

    async def _split(message: str, locked: Any, stick: Any = None, context: Any = None,
                     eid: Any = None) -> list[dict[str, str]]:   # 拆任务多传企业号（跟着指派模型）
        return [{"agent": "sales", "task": "报价"}, {"agent": "cockpit", "task": "统计"}]

    async def _st(url: str, *a: Any, **k: Any):
        att = _att("报价单.pdf", "application/pdf", b"%PDF q") if "sales" in url else _att("图.png", "image/png", b"\x89PNG")
        yield ("done", {"ok": True, "reply": "好了", "attachments": [att]})

    async def _agg(message: str, items: list[dict[str, Any]]) -> str:
        return "都办好了"
    monkeypatch.setattr(dapi, "_split_tasks", _split)
    monkeypatch.setattr(dapi, "_stream_task", _st)
    monkeypatch.setattr(dapi, "_aggregate_replies", _agg)
    resp = await dapi.dashboard_ask_multi(dapi.DashboardAskMultiBody(message="报价和统计", conv="c2", keep_files=True), user=dict(ME))
    done = (await _sse_frames(resp))[-1]
    assert done["reply"] == "都办好了" and sorted(a["ref"]["name"] for a in done["attachments"]) == ["图.png", "报价单.pdf"]
    assert all(a["b64"] for a in done["attachments"])


async def test_ask_非流式入口也存(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from poc_pharma import dashboard_api as da

    class _Resp:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {"reply": "图来了", "attachments": [_att("红点位置图.png", "image/png", b"\x89PNG dots")]}

    class _C:
        def __init__(self, *a: Any, **k: Any) -> None: ...

        async def __aenter__(self) -> _C:
            return self

        async def __aexit__(self, *a: Any) -> bool:
            return False

        async def post(self, *a: Any, **k: Any) -> _Resp:
            return _Resp()
    monkeypatch.setattr(httpx, "AsyncClient", _C)
    r = await da.dashboard_ask(da.DashboardAskBody(message="画图", conv="c9", keep_files=True), user=dict(ME))
    [a] = r["attachments"]
    assert a["b64"] and a["ref"]["mime"] == "image/png"
    assert (await uv.read_output(ME, a["ref"]["id"]))[2] == b"\x89PNG dots"


async def test_chat_sync删会话_连带删生成的文件(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as da
    from poc_pharma.shared import hub_transcript
    ref = await uv.store_output(ME, "a.png", "image/png", b"a", "cDel")
    keep = await uv.store_output(ME, "b.png", "image/png", b"b", "cKeep")

    async def _hub(*a: Any) -> int:
        return 0
    monkeypatch.setattr(hub_transcript, "forget_convs", _hub)
    from poc_pharma.db import (
        conversation_store,  # 老底账同一批墓碑也删（这里没库·给个成功）
    )

    async def _old(*a: Any) -> int:
        return 0
    monkeypatch.setattr(conversation_store, "forget_hub_convs", _old)
    da._HUB_DELS_SEEN.clear()
    ts = int(datetime.now(UTC).timestamp() * 1000) + 5
    da._hub_sync_dels(dict(ME), json.dumps({"v": 2, "convs": [], "dels": {"cDel": ts}}))
    await asyncio.gather(*list(da._HUB_TASKS))
    assert ref["id"] not in _live() and keep["id"] in _live()
    assert da._HUB_DELS_SEEN.get("1:7")                                  # 两边都删成了才记「处理过」


# ═══════════════ ⑥ 取文件接口 ═══════════════
async def test_取文件接口_原字节_类型_中文文件名(vault: Path) -> None:
    from poc_pharma import dashboard_api as da
    xlsx = b"PK\x03\x04 xlsx body"
    ref = await uv.store_output(ME, "R1按房间统计.xlsx", XLSX, xlsx, "c1")
    r = await da.output_file_get(ref["id"], user=dict(ME))
    assert r.body == xlsx and r.media_type == XLSX
    cd = r.headers["content-disposition"]
    assert cd.startswith("attachment; ") and "filename*=UTF-8''R1%E6%8C%89%E6%88%BF%E9%97%B4%E7%BB%9F%E8%AE%A1.xlsx" in cd
    assert 'filename="R1_____.xlsx"' in cd                                   # ASCII 兜底名：非 ASCII 一字一个下划线
    assert r.headers["x-content-type-options"] == "nosniff" and "no-store" in r.headers["cache-control"]
    assert "sandbox" in r.headers["content-security-policy"]
    png = await uv.store_output(ME, "红点.png", "image/png", b"\x89PNG", "c1")
    r2 = await da.output_file_get(png["id"], user=dict(ME))
    assert r2.media_type == "image/png" and r2.headers["content-disposition"].startswith("inline; ")   # 图片可直接显示


@pytest.mark.parametrize("mime", ["text/html", "image/svg+xml", "application/javascript", "", "text/html; charset=utf-8"])
async def test_取文件接口_不认识的类型按二进制下载(vault: Path, mime: str) -> None:
    from poc_pharma import dashboard_api as da
    ref = await uv.store_output(ME, 'x"\r\nSet-Cookie: a=b.html', mime, b"<script>alert(1)</script>", "c1")
    r = await da.output_file_get(ref["id"], user=dict(ME))
    assert r.media_type == "application/octet-stream" and r.headers["content-disposition"].startswith("attachment; ")
    assert "\r" not in r.headers["content-disposition"] and "\n" not in r.headers["content-disposition"]


async def test_取文件接口_别人404_过期410人话(vault: Path) -> None:
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as da
    ref = await uv.store_output(ME, "a.png", "image/png", b"x", "c1")
    for who in (PEER, BOSS, OTHER_ENT):
        with pytest.raises(HTTPException) as ei:
            await da.output_file_get(ref["id"], user=dict(who))
        assert ei.value.status_code == 404
    uv._backend.rows[ref["id"]]["expires_at"] = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(HTTPException) as ei:
        await da.output_file_get(ref["id"], user=dict(ME))
    assert ei.value.status_code == 410 and ei.value.detail == "文件已过期或已被删除"


def test_取文件接口挂在登录依赖上() -> None:
    from poc_pharma import dashboard_api as da
    paths = {(r.path, tuple(sorted(r.methods))) for r in da.router.routes if hasattr(r, "methods")}
    assert ("/api/dashboard/output-files/{file_id}", ("GET",)) in paths
    src = (ROOT / "poc_pharma/dashboard_api.py").read_text(encoding="utf-8")
    sig = src[src.index("async def output_file_get("):]
    assert "Depends(current_user)" in sig[:200]


# ═══════════════ ⑦ 迁移 / schema / 代码自愈 ═══════════════
def test_迁移0029_与schema与代码自愈同一句_客户机也跑() -> None:
    from poc_pharma.db import migrate
    stmt = "ALTER TABLE chat_upload_vault ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'upload'"
    mig = (ROOT / "poc_pharma/db/migrations/0029_chat_vault_origin.sql").read_text(encoding="utf-8")
    assert stmt + ";" in mig and "@central-only" not in mig and "0029_chat_vault_origin.sql" not in migrate.CENTRAL_ONLY_FILES
    assert stmt in uv._DDL and uv._DDL[0].startswith("CREATE TABLE IF NOT EXISTS chat_upload_vault")
    schema = (ROOT / "poc_pharma/db/schema.sql").read_text(encoding="utf-8")
    assert stmt + ";" in schema and schema.index(stmt) > schema.index("CREATE TABLE IF NOT EXISTS chat_upload_vault")
    assert "origin" in uv._COLS
    for word in ("Boss", "价格红线", "Lucia"):
        assert word not in mig


def test_后端给界面的话有英文和马来语_不含技术词() -> None:
    en, ms = _dict("i18n_en.ts"), _dict("i18n_ms.ts")
    assert uv.MSG["output_gone"] in en and uv.MSG["output_gone"] in ms
    for bad in ("密钥", "钥匙", "数据库", "卷", "base64", "token"):
        assert bad not in uv.MSG["output_gone"]


# ═══════════════ ⑧ 前端 ═══════════════
def _dict(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', (SRC / name).read_text(encoding="utf-8")):
        try:
            out[json.loads(m.group(1))] = json.loads(m.group(2))
        except ValueError:
            pass
    return out


def test_前端_两个对话界面_保存走chatAtts_声明keep_files_按引用取回() -> None:
    for f in ("LiquidChat.tsx", "ChatHub.tsx"):
        s = (SRC / f).read_text(encoding="utf-8")
        assert 'import { fitSyncPayload, liteConvs } from "./chatAtts";' in s, f
        assert "const liteConvs" not in s and "const fitSyncPayload" not in s and "SYNC_BYTE_CAP" not in s, f   # 不再各写一份
        assert "atts: undefined" not in s and "steps: undefined" not in s, f
        assert "JSON.stringify(liteConvs(cs))" in s and "fitSyncPayload(convs, getDels())" in s, f
        assert "extra.keep_files = true;" in s, f
        assert s.index("extra.keep_files = true;") < s.index("api.askMulti({ message: text"), f   # 流式与兜底 /ask 都带（同一个 extra）
        assert "if (!src && a?.ref) {" in s and "<RefAtt key={i} att={a}" in s, f
    lc = (SRC / "LiquidChat.tsx").read_text(encoding="utf-8")
    assert "onOpen={(u, n) => setLightbox({ src: u, name: n })}" in lc        # 2.0：点图放大预览（与当场一致）
    assert "onOpen={saveObjectUrl}" in (SRC / "ChatHub.tsx").read_text(encoding="utf-8")   # 旧版：点图下载（与当场一致）
    of = (SRC / "OutputFile.tsx").read_text(encoding="utf-8")
    # 天数由后端随引用下发（ref.days·旧后端没给就不写天数）；403（不是本人的）= 取不到、不给重试
    assert 'tf("文件已过期（保留 {n} 天）", { n: days })' in of and 't("文件已过期")' in of and 't("暂时取不到，点一下重试")' in of
    assert 't("文件已过期（保留 90 天）")' not in of                          # 不再写死 90 天
    assert "e?.status === 404 || e?.status === 410" in of                    # 只有真不在了才说过期；网络问题给重试
    assert 'e?.status === 403 ? "deny"' in of and 't("这份文件取不到")' in of
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    i = api.index("export function fetchOutputFileUrl(")
    body = api[i:i + 1500]
    assert "/api/dashboard/output-files/${id}" in body and '"X-Session-Token"' in body and "URL.createObjectURL" in body
    assert "/^[0-9a-f]{32}$/.test(" in body                                 # 云同步拉来的编号先校验形状再拼路径


def test_前端_新字三语齐全() -> None:
    en, ms = _dict("i18n_en.ts"), _dict("i18n_ms.ts")
    for k in ("文件已过期（保留 {n} 天）", "文件已过期", "这份文件取不到", "暂时取不到，点一下重试", "下载", "请稍候…"):
        assert k in en and k in ms, k


_NODE_CHECK = r"""
import { liteMsg, liteConvs, fitSyncPayload, refIdOf, SYNC_BYTE_CAP, utf8Bytes } from "%s";
const ID = "a".repeat(32), ID2 = "b".repeat(32);
const steps = [{ key: "0:1", kind: "tool", phase: "ok", label: "销售分析", who: "Atlas", x: "", n: 0, i: 0 }];
const big = "QUJD".repeat(50000);
const ai = { role: "ai", agent: "atlas", text: "算好了", steps,
  atts: [{ name: "R1按房间统计.xlsx", mime: "x", size: 3, b64: big, ref: { id: ID, name: "R1按房间统计.xlsx", mime: "x", size: 3 } },
         { name: "没存下.png", mime: "image/png", b64: big },
         { name: "过大.pdf", too_large: true, b64: "" },
         { name: "坏引用", b64: big, ref: { id: "../../etc" } }] };
const out = {};
out.lite = liteMsg(ai);
out.noAtts = liteMsg({ role: "ai", text: "x", atts: [{ name: "a", b64: big }], steps });
out.user = liteMsg({ role: "user", text: "hi", files: ["a.pdf"] });
out.refIds = [refIdOf({ ref: { id: ID } }), refIdOf({ ref: { id: "zz" } }), refIdOf(null), refIdOf({ ref: "x" })];
const convs = Array.from({ length: 60 }, (_, i) => ({ id: "c" + i, title: "t", updated: 1000 - i,
  msgs: [{ role: "user", text: "长".repeat(6000) }, { ...ai, atts: [{ ...ai.atts[0], ref: { ...ai.atts[0].ref, id: i %% 2 ? ID : ID2 } }] }] }));
out.liteLen = liteConvs(convs).length;
const s = fitSyncPayload(convs, { gone: 1 });
const p = JSON.parse(s);
out.bytes = utf8Bytes(s); out.cap = SYNC_BYTE_CAP;
out.kept = p.convs.length;
out.allHaveRefAndSteps = p.convs.every((c) => { const m = c.msgs[c.msgs.length - 1]; return m.atts && m.atts[0].ref && m.atts[0].ref.id.length === 32 && !("b64" in m.atts[0]) && m.steps && m.steps.length === 1; });
out.noB64 = !s.includes("QUJDQUJD");
out.dels = p.dels;
console.log(JSON.stringify(out));
"""


def test_前端保存只剥base64_留引用与步骤_截断不丢它们_node真跑(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node")
    js = tmp_path / "check.mjs"
    js.write_text(_NODE_CHECK % (SRC / "chatAtts.ts").as_uri(), encoding="utf-8")
    run = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    out = json.loads(run.stdout.strip().splitlines()[-1])
    lite = out["lite"]
    assert lite["steps"] and lite["steps"][0]["label"] == "销售分析"                      # 步骤保留
    assert lite["atts"] == [{"name": "R1按房间统计.xlsx", "mime": "x", "size": 3,
                             "ref": {"id": "a" * 32, "name": "R1按房间统计.xlsx", "mime": "x", "size": 3}}]   # 只剥 base64
    assert "atts" not in out["noAtts"] and out["noAtts"]["steps"]                         # 没引用的附件照旧不进历史
    assert out["user"] == {"role": "user", "text": "hi", "files": ["a.pdf"]}               # 没附件的消息原样
    assert out["refIds"] == ["a" * 32, "", "", ""]
    assert out["liteLen"] == 50
    assert out["bytes"] <= out["cap"] and 0 < out["kept"] <= 50
    assert out["allHaveRefAndSteps"] is True and out["noB64"] is True and out["dels"] == {"gone": 1}
