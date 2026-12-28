"""通话质检界面 + 录音上传入口。

锁住：① 整个功能仍由 FF_CALL_QA 控制（出厂关·没开 403·界面只显示说明）；② 没勾「客户已同意录音」400 且录音一个字节都不落盘；
③ 录音先查毒（拦下 422·不转写）；④ 临时文件做完当场删、回包只有计数与规则命中（不带原话片段·原始转写不出这次请求）；
⑤ 价格红线：受管制品报价照样判高风险、回包里没有价格；⑥ main 上传上限表登记；界面放「助手与自动化 › 通话质检」只老板 / 经理。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import dashboard_api, recognition_api
from poc_pharma.shared import call_qa, file_guard, runtime_flags, virus_scan
from poc_pharma.tests.unit._stable import stable

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
SEGS = [{"speaker": "说话人1", "start": 3.0, "end": 6.0, "text": "这个是全网最低价，我私下给你返点"},
        {"speaker": "说话人2", "start": 7.0, "end": 9.0, "text": "管制甲片多少钱"},
        {"speaker": "说话人1", "start": 10.0, "end": 12.0, "text": "管制甲片给你 88 元一盒"},
        {"speaker": "说话人1", "start": 13.0, "end": 15.0, "text": "有效期两年"}]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"on": True, "diar": [], "files": []}
    file_guard._ALERT_AT.clear()

    async def _deliver(eid: Any, text: str, **_k: Any) -> bool:
        return True
    monkeypatch.setattr("poc_pharma.shared.argus_notify.deliver", _deliver)
    monkeypatch.setattr(call_qa, "flag_on", lambda eid: st["on"])

    async def _diar(path: str, *, enterprise_id: int) -> list[dict[str, Any]]:
        st["diar"].append(path)
        assert Path(path).is_file()
        return [dict(x) for x in SEGS]
    monkeypatch.setattr(call_qa, "diarized_segments", _diar)

    async def _names() -> set[str]:
        return {"受管制品类", "管制甲片"}
    monkeypatch.setattr(call_qa, "_restricted_names", _names)

    async def _rl(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(recognition_api, "_rate_limit", _rl)
    real_mk = tempfile.mkstemp

    def _mk(*a: Any, **k: Any) -> tuple[int, str]:
        fd, p = real_mk(*a, **k)
        st["files"].append(p)
        return fd, p
    monkeypatch.setattr(recognition_api.tempfile, "mkstemp", _mk)

    async def boss() -> dict[str, Any]:
        return {"user_id": 1, "role": "boss", "enterprise_id": 7, "name": "老板"}
    app = FastAPI()
    app.include_router(recognition_api.router)
    app.dependency_overrides[dashboard_api._biz_viewer] = boss
    st["c"] = TestClient(app)
    return st


def _up(c: TestClient, consent: bool = True, raw: bytes = b"ID3" + b"\x00" * 400, name: str = "call.mp3") -> Any:
    return c.post("/api/dashboard/callqa/upload", data={"consent_confirmed": "true" if consent else "false", "checklist": "有效期、发票"},
                  files={"file": (name, raw, "audio/mpeg")})


def test_出厂关() -> None:
    assert "FF_CALL_QA" in runtime_flags.TOGGLEABLE and "FF_CALL_QA" not in runtime_flags._DEFAULT_ON


def test_info_没开如实说(env: dict[str, Any]) -> None:
    env["on"] = False
    r = env["c"].get("/api/dashboard/callqa/info").json()
    assert r["enabled"] is False and r["checklist"] == list(call_qa.DEFAULT_CHECKLIST) and r["keeps_transcript"] is False


def test_没开_403_不落盘(env: dict[str, Any]) -> None:
    env["on"] = False
    r = _up(env["c"])
    assert r.status_code == 403 and r.json()["detail"] == recognition_api.CALLQA_OFF
    assert env["files"] == [] and env["diar"] == []


def test_没勾客户同意_400_录音一个字节都不落盘(env: dict[str, Any]) -> None:
    r = _up(env["c"], consent=False)
    assert r.status_code == 400 and r.json()["detail"] == recognition_api.CALLQA_NO_CONSENT
    assert env["files"] == [] and env["diar"] == []
    assert not [x for x in file_guard._backend.rows if x["source"] == "call_qa"]  # type: ignore[attr-defined]


def test_质检_只回计数与规则命中_不带原话_临时文件删了_价格红线不出价(env: dict[str, Any]) -> None:
    r = _up(env["c"])
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] and d["segments"] == 4 and d["speakers"] == 2
    kinds = {f["kind"] for f in d["findings"]}
    assert {"违规承诺", "返点 / 回扣", "受管制品报价"} <= kinds
    assert all(set(f) == {"speaker", "start", "kind", "severity"} for f in d["findings"])
    assert d["missing"] == ["发票"] and d["counts"]["missing"] == 1 and d["counts"]["high"] >= 3
    blob = stable(d)        # 盖掉时间戳 / 随机编号再查数字
    for seg in SEGS:
        assert seg["text"] not in blob                                      # 原话不出这次请求
    assert "88" not in blob and "全网最低价" not in blob
    assert env["files"] and all(not os.path.exists(p) for p in env["files"])   # 录音临时文件做完当场删
    rec = [x for x in file_guard._backend.rows if x["source"] == "call_qa"]  # type: ignore[attr-defined]
    assert len(rec) == 1 and rec[0]["blocked"] is False                    # 转写之前先查毒（没配引擎＝未启用查毒）


def test_查毒拦下_422_不转写_临时文件删了(env: dict[str, Any]) -> None:
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    r = _up(env["c"], raw=b"ID3" + virus_scan.EICAR)
    assert r.status_code == 422 and r.json()["detail"] == file_guard.MSG["infected"]
    assert env["diar"] == [] and all(not os.path.exists(p) for p in env["files"])


def test_空录音_与_没听出内容(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    r = _up(env["c"], raw=b"")
    assert r.status_code == 400 and r.json()["detail"] == recognition_api.CALLQA_EMPTY

    async def _none(path: str, *, enterprise_id: int) -> list[dict[str, Any]]:
        return []
    monkeypatch.setattr(call_qa, "diarized_segments", _none)
    r2 = _up(env["c"])
    assert r2.status_code == 422 and r2.json()["detail"] == recognition_api.CALLQA_NOTHING
    assert all(not os.path.exists(p) for p in env["files"])


def test_main上传上限登记() -> None:
    from poc_pharma import main
    assert main._main_cap_for("/api/dashboard/callqa/upload") >= call_qa.MAX_BYTES + 512 * 1024
    assert main._main_cap_for("/api/dashboard/callqa/uploadx") == main._MAX_BODY_BYTES


def test_界面_放助手与自动化_只老板经理_必须勾同意_不显示原话() -> None:
    hub = (SRC / "BizHub.tsx").read_text(encoding="utf-8")
    assert 'label: "通话质检", flag: "FF_CALL_QA", render: (p) => <CallQaPanel {...p} />, roles: ["boss", "manager"]' in hub
    p = (SRC / "CallQaPanel.tsx").read_text(encoding="utf-8")
    assert 'type="checkbox" checked={consent}' in p and "const canRun = consent &&" in p
    assert "quote" not in p and "text_seen" not in p
    assert "!info.enabled" in p and "LoadFail" in p and '"old"' in p
    for bad in ("window.prompt", "window.confirm", "window.alert", "alert(", " confirm("):
        assert bad not in p, bad
