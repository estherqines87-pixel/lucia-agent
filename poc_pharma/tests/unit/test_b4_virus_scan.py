"""外来文件先查毒再识别。

锁住：① 没配引擎 = 「未启用查毒」、绝不显示安全；② 引擎真扫过且干净才「已查毒·安全」；③ 病毒 / 伪装程序 / 压缩包藏程序 → 拦下、
不识别、不留存；④ 宏 / PDF 脚本只标记不拦；⑤ clamd 公开协议（INSTREAM / VERSION）按字节对；⑥ 五个入口都先经统一读取层查毒；
⑦ 记录里文件名没钥匙存打码名、删账户连带去标识；⑧ 测试引擎不能经环境变量装上（防生产误配后显示「安全」）。"""
from __future__ import annotations

import asyncio
import inspect
import io
import struct
import zipfile
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import file_guard, file_risk, universal_reader, virus_scan

PKG = Path(__file__).resolve().parents[2]


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _quiet_argus(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []
    file_guard._ALERT_AT.clear()

    async def _deliver(eid: Any, text: str, **_k: Any) -> bool:
        sent.append(text)
        return True
    monkeypatch.setattr("poc_pharma.shared.argus_notify.deliver", _deliver)
    return sent


# ── ① ② 状态与徽章 ─────────────────────────────────────────────────────────────

async def test_没配引擎_未启用查毒_不说安全_照常放行() -> None:
    r = await file_guard.check("报价.docx", _zip({"word/document.xml": b"<w/>"}), source="chat", enterprise_id=7)
    assert r["state"] == "skipped" and r["label"] == "未启用查毒"
    assert r["safe"] is False and r["blocked"] is False
    st = await file_guard.status()
    assert st["state"] == "not_configured" and st["engine"]["configured"] is False


async def test_替身引擎干净_才显示已查毒安全() -> None:
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = await file_guard.check("a.txt", b"hello", source="kb", enterprise_id=7)
    assert r["state"] == "clean" and r["safe"] is True and r["label"] == "已查毒·安全"


async def test_病毒_拦下_告诉老板_有记录(_quiet_argus: list[str]) -> None:
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = await file_guard.check("简历.txt", b"xx" + virus_scan.EICAR, source="resume", enterprise_id=7, user_id=3)
    assert r["state"] == "infected" and r["blocked"] is True and r["signature"]
    assert "病毒" in r["message"]
    assert _quiet_argus and "已拦下" in _quiet_argus[0]
    rows = await file_guard.records(7)
    assert rows[0]["state"] == "infected" and rows[0]["label"] == "发现病毒·已拦下"


async def test_引擎出错_默认放行但如实说未确认安全_可配成拦下(monkeypatch: pytest.MonkeyPatch) -> None:
    virus_scan.set_engine(virus_scan.EicarTestEngine(fail=True))
    r = await file_guard.check("a.txt", b"x", source="chat", enterprise_id=1)
    assert r["state"] == "error" and r["blocked"] is False and r["safe"] is False
    assert r["label"] == "查毒没完成·未确认安全"
    monkeypatch.setenv("VIRUS_SCAN_ON_ERROR", "block")
    r2 = await file_guard.check("a.txt", b"x", source="chat", enterprise_id=1)
    assert r2["blocked"] is True and r2["label"] == "查毒没完成·已拦下"


async def test_超过上限_文件太大未查毒(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIRUS_SCAN_MAX_MB", "1")
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = await file_guard.check("big.txt", b"a" * (1024 * 1024 + 5), source="kb", enterprise_id=1)
    assert r["state"] == "too_large" and r["safe"] is False and r["label"] == "文件太大·未查毒"


async def test_总闸关_查毒已关闭_不说安全(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_VIRUS_SCAN", "0")
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = await file_guard.check("a.txt", b"x" + virus_scan.EICAR, source="chat", enterprise_id=1)
    assert r["state"] == "disabled" and r["safe"] is False and r["label"] == "查毒已关闭"


def test_测试引擎不能经环境变量装上(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIRUS_SCAN_ENGINE", "test")
    assert virus_scan.configured_engine() is None
    monkeypatch.setenv("VIRUS_SCAN_ENGINE", "clamd")
    monkeypatch.setenv("CLAMD_ADDR", "tcp://filescan:3310")
    assert isinstance(virus_scan.configured_engine(), virus_scan.ClamdEngine)
    monkeypatch.setenv("CLAMD_ADDR", "")
    assert virus_scan.configured_engine() is None


def test_源码里没有连续的测试病毒串() -> None:
    """客户用杀毒软件扫我们的镜像不能误报：EICAR 只在运行时拼起来。"""
    whole = b"".join((b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$", b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"))
    for f in (PKG / "shared").glob("*.py"):
        assert whole not in f.read_bytes(), f
    assert whole not in Path(__file__).read_bytes()
    assert virus_scan.EICAR == whole


# ── ③ ④ 结构风险 ─────────────────────────────────────────────────────────────

def test_可执行程序_伪装_压缩包藏程序_都拦() -> None:
    assert file_risk.blocking(file_risk.inspect("setup.exe", b"MZ\x90\x00"))
    assert [f["code"] for f in file_risk.inspect("简历.pdf", b"MZ\x90\x00rest")] == ["exec_disguised"]
    assert [f["code"] for f in file_risk.inspect("a.docx", b"\x7fELF\x02\x01")] == ["exec_disguised"]
    z = _zip({"资料/说明.txt": b"hi", "资料/安装.exe": b"MZ.."})
    assert [f["code"] for f in file_risk.inspect("资料.zip", z)] == ["exec_in_archive"]
    z2 = _zip({"a/readme.txt": b"hi", "a/run.dat": b"MZ\x90\x00"})        # 改了扩展名藏在包里
    assert file_risk.blocking(file_risk.inspect("a.zip", z2))
    inner = _zip({"x.scr": b"MZ"})
    assert file_risk.blocking(file_risk.inspect("outer.zip", _zip({"in.zip": inner})))


def test_宏和PDF脚本只标记不拦_网页项目带js不误拦() -> None:
    f = file_risk.inspect("报表.xlsm", _zip({"xl/workbook.xml": b"<x/>", "xl/vbaProject.bin": b"\x00"}))
    assert [x["code"] for x in f] == ["macro"] and not file_risk.blocking(f)
    f2 = file_risk.inspect("说明.pdf", b"%PDF-1.7\n1 0 obj << /OpenAction << /S /JavaScript /JS (app.alert(1)) >> >>")
    assert [x["code"] for x in f2] == ["pdf_script"] and not file_risk.blocking(f2)
    web = _zip({"index.html": b"<html>hi</html>", "app.js": b"console.log(1)", "style.css": b"a{}"})
    assert file_risk.inspect("site.zip", web) == []
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64 + "_VBA_PROJECT".encode("utf-16-le") + b"\x00\x00"
    assert [x["code"] for x in file_risk.inspect("老合同.doc", ole)] == ["macro"]
    assert file_risk.inspect("坏.zip", b"PK\x03\x04garbage") == []


async def test_有宏_已查毒未发现病毒_列出提示() -> None:
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = await file_guard.check("a.docm", _zip({"word/vbaProject.bin": b"\x00"}), source="kb", enterprise_id=1)
    assert r["state"] == "clean" and r["label"] == "已查毒·未发现病毒" and r["blocked"] is False
    assert r["findings"][0]["label"].startswith("含宏")


async def test_结构风险拦下_即使没配引擎() -> None:
    r = await file_guard.check("简历.pdf", b"MZ\x90\x00", source="resume", enterprise_id=1)
    assert r["state"] == "suspicious" and r["blocked"] is True and r["label"] == "有风险·已拦下"


# ── ⑤ clamd 协议 ─────────────────────────────────────────────────────────────

def test_clamd回包解析() -> None:
    assert virus_scan.parse_scan_reply("stream: OK\x00") == ("clean", "")
    assert virus_scan.parse_scan_reply("stream: Win.Test.EICAR_HDB-1 FOUND\x00") == ("infected", "Win.Test.EICAR_HDB-1")
    assert virus_scan.parse_scan_reply("INSTREAM size limit exceeded. ERROR\x00")[0] == "too_large"
    assert virus_scan.parse_scan_reply("garbage ERROR")[0] == "error"
    v = virus_scan.parse_version("ClamAV 1.4.1/27452/Thu Nov 13 09:25:42 2026\x00")
    assert v["engine_version"] == "ClamAV 1.4.1" and v["db_version"] == "27452" and v["db_time"]


async def test_clamd真协议_替身守护进程(tmp_path: Path) -> None:
    sock = str(tmp_path / "clamd.sock")
    got: list[bytes] = []

    async def _serve(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        cmd = b""
        while not cmd.endswith(b"\x00"):
            cmd += await r.read(1)
        if cmd == b"zINSTREAM\x00":
            data = b""
            while True:
                n = struct.unpack("!L", await r.readexactly(4))[0]
                if n == 0:
                    break
                data += await r.readexactly(n)
            got.append(data)
            w.write(b"stream: Eicar-Signature FOUND\x00" if virus_scan.EICAR in data else b"stream: OK\x00")
        elif cmd == b"zPING\x00":
            w.write(b"PONG\x00")
        elif cmd == b"zVERSION\x00":
            w.write(b"ClamAV 1.4.1/27452/Thu Nov 13 09:25:42 2026\x00")
        await w.drain()
        w.close()

    srv = await asyncio.start_unix_server(_serve, path=sock)
    try:
        eng = virus_scan.ClamdEngine("unix://" + sock)
        assert (await eng.scan_bytes(b"hello" * 100000)).state == "clean"
        assert got[-1] == b"hello" * 100000
        bad = await eng.scan_bytes(b"a" + virus_scan.EICAR)
        assert bad.state == "infected" and bad.signature == "Eicar-Signature"
        p = tmp_path / "f.bin"
        p.write_bytes(b"x" * 600000)
        assert (await eng.scan_path(str(p))).state == "clean" and got[-1] == b"x" * 600000
        info = await eng.info()
        assert info["available"] and info["db_version"] == "27452"
    finally:
        srv.close()
        await srv.wait_closed()
    dead = virus_scan.ClamdEngine("unix://" + str(tmp_path / "none.sock"))
    assert (await dead.scan_bytes(b"x")).state == "error"
    assert (await dead.info())["available"] is False


# ── ⑥ 五个入口都先查毒 ─────────────────────────────────────────────────────────

def test_五个入口都经统一读取层查毒() -> None:
    from poc_pharma import dashboard_api
    from poc_pharma.channels import router as ch
    from poc_pharma.feishu import ingest
    from poc_pharma.wecom import service as wcs
    src = inspect.getsource(dashboard_api.dashboard_upload)
    assert src.index("_universal_scan(") < src.index("_ingest_one(")
    kb = inspect.getsource(dashboard_api.kb_upload)
    assert kb.count('_universal_scan(') == 2 and '"scans": _scans' in kb      # 文档字节 + 音视频落盘件
    hr = inspect.getsource(dashboard_api.hr_screen)
    assert hr.index('_universal_scan(nm, None, "resume"') < hr.index("picked.append")
    assert "universal_reader.scan_first" in inspect.getsource(dashboard_api._universal_scan)
    fs = inspect.getsource(ingest._handle_file)
    assert fs.index("scan_first(") < fs.index("_handle_file_inner(")
    ws = inspect.getsource(wcs.handle_media)
    assert ws.index("scan_first(") < ws.index("read_any(")
    cs = inspect.getsource(ch.materialize)
    assert cs.index('scan_first(name, raw, source="channel")') < cs.index("read_any(")


async def test_统一读取层_拦下就不识别() -> None:
    text, notes = await universal_reader.read_any("x.exe", b"MZ\x00", scan_source="wecom", enterprise_id=1)
    assert text == "" and "风险" in notes[0]


class _Up:
    def __init__(self, name: str, data: bytes) -> None:
        self.filename, self.content_type, self._d = name, "application/octet-stream", data

    async def read(self, n: int = -1) -> bytes:
        return self._d


async def test_对话中枢上传_拦下的不识别_干净的带徽章(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as da
    from poc_pharma.shared import dashboard_ingest
    seen: list[str] = []

    async def _ing(filename: str, raw: bytes, mime: str = "") -> dict[str, Any]:
        seen.append(filename)
        return {"name": filename, "kind": "file", "blocks": [], "derived": "ok", "note": ""}
    monkeypatch.setattr(dashboard_ingest, "ingest_upload", _ing)
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = await da.dashboard_upload(files=[_Up("a.txt", b"hi"), _Up("b.txt", virus_scan.EICAR)],
                                  user={"enterprise_id": 7, "user_id": 3, "role": "staff"})
    a, b = r["files"]
    assert a["scan"]["label"] == "已查毒·安全" and seen == ["a.txt"]
    assert b["scan"]["blocked"] is True and b["derived"] == "" and "病毒" in b["note"]


async def test_飞书文件_拦下直接回_干净附一句备注(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import ingest
    virus_scan.set_engine(virus_scan.EicarTestEngine())

    class _Fc:
        def __init__(self, data: bytes) -> None:
            self.data = data

        async def download_resource(self, *_a: Any, **_k: Any) -> bytes:
            return self.data
    bad = await ingest._handle_file(_Fc(virus_scan.EICAR), {"file_name": "x.txt", "file_key": "k"}, {"message_id": "m"})
    assert bad["derived_text"] == "" and bad["content_blocks"] is None and "病毒" in bad["notes"][0]
    ok = await ingest._handle_file(_Fc("你好".encode()), {"file_name": "y.txt", "file_key": "k"}, {"message_id": "m"})
    assert "文件已查毒，未发现病毒" in ok["notes"]


async def test_飞书文件_没配引擎不附备注() -> None:
    from poc_pharma.feishu import ingest

    class _Fc:
        async def download_resource(self, *_a: Any, **_k: Any) -> bytes:
            return "你好".encode()
    ok = await ingest._handle_file(_Fc(), {"file_name": "y.txt", "file_key": "k"}, {"message_id": "m"})
    assert not any("查毒" in n for n in ok["notes"])


# ── ⑦ 记录与隐私 ─────────────────────────────────────────────────────────────

async def test_没钥匙存打码名_删账户去标识(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    from poc_pharma.shared import field_crypto
    field_crypto._reset_for_test()
    await file_guard.check("张三简历.pdf", b"%PDF-1.4 hi", source="resume", enterprise_id=7, user_id=9)
    be = file_guard._backend
    assert be.rows[0]["name_enc"] == "mask:张….pdf"
    rows = await file_guard.records(7, user_id=9)
    assert rows[0]["name"] == "张….pdf" and rows[0]["source_label"] == "简历"
    assert await file_guard.records(8) == []                    # 别的企业看不到
    assert await file_guard.forget_user(9) == 1
    assert be.rows[0]["user_id"] is None


async def test_接口_非老板只看自己的_老板可看全部() -> None:
    from poc_pharma import file_scan_api as api
    await file_guard.check("a.txt", b"x", source="chat", enterprise_id=7, user_id=1)
    await file_guard.check("b.txt", b"y", source="chat", enterprise_id=7, user_id=2)
    staff = await api.file_scan_records(scope="all", limit=50, user={"enterprise_id": 7, "user_id": 2, "role": "staff"})
    assert staff["scope"] == "mine" and len(staff["items"]) == 1 and "user_id" not in staff["items"][0]
    boss = await api.file_scan_records(scope="all", limit=50, user={"enterprise_id": 7, "user_id": 1, "role": "boss"})
    assert boss["scope"] == "all" and len(boss["items"]) == 2
    st = await api.file_scan_status(user={"enterprise_id": 7, "user_id": 2, "role": "staff"})
    assert st["last30"]["total"] == 2 and st["state"] == "not_configured"


def test_迁移_schema_代码自愈同一份() -> None:
    mig = (PKG / "db/migrations/0058_file_scan_log.sql").read_text(encoding="utf-8")
    sch = (PKG / "db/schema.sql").read_text(encoding="utf-8")
    for col in ("name_enc", "sha256", "findings", "blocked", "db_version"):
        assert col in mig and col in sch and col in file_guard.DDL[0]
    assert "ddl_guard.run(conn, DDL" in inspect.getsource(file_guard._PgBackend._ensure)


async def test_拦下提醒_十分钟一条不刷屏(_quiet_argus: list[str]) -> None:
    for _ in range(3):
        await file_guard.check("x.exe", b"MZ", source="channel", enterprise_id=5)
    assert len(_quiet_argus) == 1 and len(await file_guard.records(5)) == 3


def test_账户删除连带() -> None:
    from poc_pharma.shared import account_lifecycle
    assert "file_guard.forget_user(uid)" in inspect.getsource(account_lifecycle.execute_deletion)
