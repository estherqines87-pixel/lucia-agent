"""（候选）：对话中枢分片上传先查毒+ 查毒层不卡主服务、大文件只读头部与目录+ tar / tgz 里的程序也拦（后半）。"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import tarfile
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import file_guard, file_risk, virus_scan

ME = {"user_id": 7, "enterprise_id": 1, "role": "sales", "open_id": "ou_me"}


def _tar(files: dict[str, bytes], mode: str = "w") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for n, d in files.items():
            ti = tarfile.TarInfo(n)
            ti.size = len(d)
            tf.addfile(ti, io.BytesIO(d))
    return buf.getvalue()


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return buf.getvalue()


# ───────────── tar / tgz 里的程序（字节与落盘两条路同口径）─────────────
@pytest.mark.parametrize("mode", ["w", "w:gz", "w:bz2", "w:xz"])
def test_tar系压缩包_里面藏程序都拦_干净的不误拦(mode: str, tmp_path: Path) -> None:  # noqa: N802
    cases = {
        "按扩展名": ({"资料/说明.txt": b"hi", "资料/安装.exe": b"MZ.."}, True),
        "改了扩展名": ({"a/readme.txt": b"hi", "a/run.dat": b"MZ\x90\x00"}, True),
        "ELF": ({"bin/tool": b"\x7fELF\x02\x01\x01"}, True),
        "包里再套 zip 藏程序": ({"in.zip": _zip({"x.scr": b"MZ"})}, True),
        "网页项目带 js 不误拦": ({"index.html": b"<html/>", "app.js": b"console.log(1)", "run.sh": b"#!/bin/sh\n"}, False),
    }
    for label, (files, blocked) in cases.items():
        raw = _tar(files, mode)
        assert file_risk.blocking(file_risk.inspect("资料.tgz", raw)) is blocked, (mode, label)
        p = tmp_path / f"{label}.bin"
        p.write_bytes(raw)
        assert file_risk.blocking(file_risk.inspect_path("资料.tgz", str(p))) is blocked, (mode, label, "落盘")


def test_gz压着的单个程序也拦_压着的文档不拦() -> None:  # noqa: N802
    assert file_risk.blocking(file_risk.inspect("setup.gz", gzip.compress(b"MZ\x90\x00" + b"\x00" * 100)))
    assert file_risk.inspect("log.gz", gzip.compress(b"2026-11-15 hello\n" * 10)) == []
    assert file_risk.inspect("坏.tgz", b"\x1f\x8b\x08garbage") == []


def test_zip超过两千条_后面的成员名照样看() -> None:  # noqa: N802
    files = {f"d/{i}.txt": b"x" for i in range(2100)}
    files["d/zz_run.exe"] = b"MZ"
    assert file_risk.blocking(file_risk.inspect("大包.zip", _zip(files)))


# ───────────── 落盘件只读头部与压缩包目录：与整份字节同口径 ─────────────
def test_落盘件结构检查与整份字节结果一致(tmp_path: Path) -> None:  # noqa: N802
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * (5 * 1024 * 1024) + "_VBA_PROJECT".encode("utf-16-le") + b"\x00\x00"
    samples = {
        "伪装程序.pdf": b"MZ\x90\x00rest",
        "资料.zip": _zip({"资料/说明.txt": b"hi", "资料/安装.exe": b"MZ.."}),
        "报表.xlsm": _zip({"xl/workbook.xml": b"<x/>", "xl/vbaProject.bin": b"\x00"}),
        "说明.pdf": b"%PDF-1.7\n1 0 obj << /OpenAction << /S /JavaScript /JS (app.alert(1)) >> >>",
        "老合同.doc": ole,                                            # 特征串跨了 4MB 分块边界之后
        "嵌对象.rtf": b"{\\rtf1 " + b"a" * (4 * 1024 * 1024 - 3) + b"\\objdata 0102}",
        "site.zip": _zip({"index.html": b"<html/>", "app.js": b"1"}),
        "普通.txt": b"hello",
        "包.tar.gz": _tar({"x/a.exe": b"MZ"}, "w:gz"),
    }
    for name, raw in samples.items():
        p = tmp_path / ("f_" + hashlib.sha1(name.encode()).hexdigest())
        p.write_bytes(raw)
        assert file_risk.inspect_path(name, str(p)) == file_risk.inspect(name, raw), name


def test_两百MB的视频_只读文件头_不整份读(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    p = tmp_path / "big.mp4"
    with p.open("wb") as fh:                    # 稀疏文件：200MB（≤ 原来整份读的 256MB 线）只占几个块
        fh.write(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
        fh.seek(200 * 1024 ** 2)
        fh.write(b"\x00")
    reads: list[int] = []
    real_open = Path.open

    def spy(self: Path, *a: Any, **k: Any) -> Any:
        fh = real_open(self, *a, **k)
        if self == p:
            orig = fh.read

            def rd(n: int = -1) -> bytes:
                reads.append(n)
                return orig(n)
            fh.read = rd  # type: ignore[method-assign]
        return fh
    monkeypatch.setattr(Path, "open", spy)
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(AssertionError("不许整份读")))
    assert file_risk.inspect_path("big.mp4", str(p)) == []
    assert reads and all(0 < n <= 512 for n in reads), reads


# ───────────── 查毒层的指纹与结构检查在线程里（不卡主服务事件循环）─────────────
async def test_查毒层_指纹与结构检查都不在事件循环线程(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}
    real_dp, real_db = file_guard._digest_path, file_guard._digest_bytes
    real_ip, real_i = file_risk.inspect_path, file_risk.inspect

    def wrap(key: str, fn: Any) -> Any:
        def inner(*a: Any, **k: Any) -> Any:
            seen[key] = threading.get_ident()
            return fn(*a, **k)
        return inner
    monkeypatch.setattr(file_guard, "_digest_path", wrap("digest_path", real_dp))
    monkeypatch.setattr(file_guard, "_digest_bytes", wrap("digest_bytes", real_db))
    monkeypatch.setattr(file_risk, "inspect_path", wrap("inspect_path", real_ip))
    monkeypatch.setattr(file_risk, "inspect", wrap("inspect", real_i))
    p = tmp_path / "a.txt"
    p.write_bytes(b"hello")
    r1 = await file_guard.check("a.txt", path=str(p), source="chat", enterprise_id=1)
    r2 = await file_guard.check("b.txt", b"hello", source="chat", enterprise_id=1)
    assert r1["state"] == r2["state"] == "skipped"
    assert set(seen) == {"digest_path", "digest_bytes", "inspect_path", "inspect"}
    assert all(t != loop_thread for t in seen.values()), seen
    rows = file_guard._backend.rows  # type: ignore[attr-defined]
    assert rows[-2]["sha256"] == rows[-1]["sha256"] == hashlib.sha256(b"hello").hexdigest()


# ───────────── 对话中枢分片上传：收尾读之前先查毒 ─────────────
@pytest.fixture
def up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from poc_pharma.shared import chat_upload as cu
    d = tmp_path / "chat_uploads"
    monkeypatch.setenv("CHAT_UPLOAD_DIR", str(d))
    for k in ("CHAT_BIG_UPLOAD", "CHAT_BIG_UPLOAD_HOSTED", "FF_CHAT_BIG_UPLOAD", "CHAT_UPLOAD_QUOTA_GB"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(cu, "_ram_disk", lambda p: False)
    monkeypatch.setattr(cu, "DISK_RESERVE_GB", 0.0)
    monkeypatch.setattr(cu, "DISK_RESERVE_PCT", 0.0)
    monkeypatch.setattr(cu, "CHUNK_BYTES", 16)
    monkeypatch.setattr(cu, "single_max", lambda: 100)
    monkeypatch.setattr(cu, "_SEM", None)
    for t in (cu._TASKS, cu._RESULTS, cu._PROGRESS, cu._LOCKS, cu._HASH_STOP):
        t.clear()
    yield d
    cu.set_processor(None)
    for t in (cu._TASKS, cu._RESULTS, cu._PROGRESS, cu._LOCKS, cu._HASH_STOP):
        t.clear()


async def _upload(name: str, data: bytes, mime: str = "application/octet-stream") -> dict[str, Any]:
    from poc_pharma.shared import chat_upload as cu

    async def body(b: bytes):  # noqa: ANN202
        yield b
    sid = (await cu.create(ME, name=name, size=len(data), mime=mime))["id"]
    for i in range(-(-len(data) // 16)):
        part = data[i * 16:(i + 1) * 16]
        await cu.put_chunk(ME, sid, i, body(part), hashlib.sha256(part).hexdigest())
    await cu.complete(ME, sid, hashlib.sha256(data).hexdigest())
    for _ in range(300):
        g = cu.get(ME, sid)
        if g["upload"]["state"] in ("done", "failed"):
            return {"sid": sid, **g}
        await asyncio.sleep(0.01)
    raise AssertionError("一直没读完")


async def test_分片上传_拦下的标失败_不识别_不留存_数据删掉(up: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma import chat_upload_api as api
    from poc_pharma import dashboard_api
    from poc_pharma.shared import chat_upload as cu
    from poc_pharma.shared import upload_vault
    calls: list[str] = []

    async def one(fname: str, raw: bytes, ctype: str) -> dict[str, Any]:
        calls.append("ingest")
        return {"name": fname, "kind": "file", "blocks": [], "derived": "文字", "note": ""}

    async def store(*a: Any, **k: Any) -> Any:
        calls.append("vault")
        return None
    monkeypatch.setattr(dashboard_api, "_ingest_one", one)
    monkeypatch.setattr(upload_vault, "store", store)
    monkeypatch.setattr(upload_vault, "store_path", store)
    cu.set_processor(api.process)
    g = await _upload("简历.pdf", b"MZ\x90\x00" + b"\x00" * 60)       # 伪装成 PDF 的程序（结构风险·没配引擎也拦）
    assert g["upload"]["state"] == "failed" and g["upload"]["error"] == file_guard.MSG["suspicious"]
    assert calls == [], "拦下的不识别、不留存"
    assert not (up / str(ME["enterprise_id"])).exists() or not any(up.rglob("data.part")), "数据当场删"
    rows = file_guard._backend.rows  # type: ignore[attr-defined]
    assert rows[-1]["blocked"] is True and rows[-1]["source"] == "chat" and rows[-1]["user_id"] == 7


async def test_分片上传_病毒引擎拦下_干净的带徽章(up: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma import chat_upload_api as api
    from poc_pharma import dashboard_api
    from poc_pharma.shared import chat_upload as cu

    async def one(fname: str, raw: bytes, ctype: str) -> dict[str, Any]:
        return {"name": fname, "kind": "file", "blocks": [], "derived": "文字", "note": ""}
    monkeypatch.setattr(dashboard_api, "_ingest_one", one)
    monkeypatch.setattr("poc_pharma.shared.argus_notify.deliver", lambda *a, **k: asyncio.sleep(0, True))
    cu.set_processor(api.process)
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    bad = await _upload("x.txt", virus_scan.EICAR)
    assert bad["upload"]["state"] == "failed" and bad["upload"]["error"] == file_guard.MSG["infected"]
    good = await _upload("说明.txt", b"hello world 123")
    assert good["upload"]["state"] == "done" and good["item"]["scan"]["label"] == "已查毒·安全"


def test_分片上传_查毒在读取与留存之前() -> None:  # noqa: N802
    import inspect

    from poc_pharma import chat_upload_api as api
    src = inspect.getsource(api.process)
    i = src.index('_universal_scan(name, None, "chat", user, path=str(path))')
    assert i < src.index("_read_big(") and i < src.index("_ingest_one(") and i < src.index("upload_vault.store(")
    assert 'item["scan"] = scan' in src
