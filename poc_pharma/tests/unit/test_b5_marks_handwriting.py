"""印章和签字检测（只看有没有不判真假）+ 手写识别（白板拉平·没认准的行标待核对）。"""
from __future__ import annotations

import io
from typing import Any

import pytest

from poc_pharma.shared import doc_marks as dm
from poc_pharma.shared import doc_vision
from poc_pharma.shared import handwriting as hw


def _page(seal: str = "", red_text: bool = False) -> Any:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1000, 1400), "white")
    d = ImageDraw.Draw(img)
    for y in range(100, 1300, 40):
        d.rectangle([80, y, 900, y + 12], fill=(40, 40, 40))
    if seal == "red":
        d.ellipse([600, 1000, 820, 1220], outline=(210, 30, 30), width=10)
        d.rectangle([660, 1090, 760, 1120], fill=(210, 30, 30))
    if seal == "blue":
        d.rectangle([200, 1000, 380, 1180], outline=(30, 60, 200), width=10)
    if red_text:
        d.rectangle([100, 60, 900, 80], fill=(210, 30, 30))      # 一行红字（长条）不算章
    return img


def test_印章颜色检测_红圆章蓝方章_红字长条不算() -> None:
    red = dm.seal_boxes(_page("red"))
    assert len(red) == 1 and red[0]["color"] == "red" and red[0]["shape"] == "round"
    x0, y0, x1, y1 = red[0]["box"]
    assert 580 <= x0 <= 620 and 1180 <= y1 <= 1240
    assert [b["color"] for b in dm.seal_boxes(_page("blue"))] == ["blue"]
    assert dm.seal_boxes(_page(red_text=True)) == [] and dm.seal_boxes(_page()) == []


def _png(img: Any) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def eng(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"local": True, "cloud": False, "marks": {"ok": True, "has_seal": "no", "has_signature": "yes",
                          "signature_where": "乙方代表", "seal_where": ""},
                          "hand": {"ok": True, "lines": [{"text": "周三前交方案", "unsure": False},
                                                          {"text": "预算 □ 万", "unsure": False},
                                                          {"text": "联系王总", "unsure": True}]},
                          "ocr": "周三前交方案\n预算 5 万\n联系王总"}

    async def _ready(_e: Any) -> bool:
        return st["local"]

    async def _cloud(_e: Any, _t: str = "", _s: str = "") -> bool:
        return st["cloud"]

    async def _post(path: str, body: dict[str, Any], **kw: Any) -> Any:
        return st["marks"] if path == "/v1/marks" else st["hand"]

    async def _task(_img: Any, task: str) -> str:
        return st["ocr"]

    async def _ok(_e: Any) -> bool:
        return True

    monkeypatch.setattr(doc_vision, "local_ready", _ready)
    monkeypatch.setattr(doc_vision, "cloud_allowed", _cloud)
    monkeypatch.setattr(doc_vision, "kbv_post", _post)
    monkeypatch.setattr(doc_vision, "local_task", _task)
    monkeypatch.setattr(doc_vision, "billing_ok", _ok)
    return st


async def test_盖章签字_两路合并_汇总不说真假(eng: dict[str, Any]) -> None:
    r = await dm.check("合同.png", _png(_page("red")), eid=1)
    p = r["pages"][0]
    assert p["seal"] == "yes" and p["seal_count"] == 1 and p["seal_by"] == "颜色检测" and p["signature"] == "yes"
    assert "盖章：第 1 页有" in r["summary"] and "签字：第 1 页有" in r["summary"] and "不判断真假" in r["summary"]


async def test_盖章签字_看图模型不在_签字写没检查_不猜(eng: dict[str, Any]) -> None:
    eng["local"] = False
    r = await dm.check("合同.png", _png(_page()), eid=1)
    assert r["pages"][0]["seal"] == "no" and r["pages"][0]["signature"] == ""
    assert "签字：没检查" in r["summary"] and any("签字没检查" in n for n in r["notes"])
    assert not (await dm.check("x.png", b"broken", eid=1))["ok"]


def test_识别服务_盖章签字与手写端点_结构约束(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from poc_pharma.shared import kb_vision_server as srv
    from poc_pharma.shared import kbv_extra as kx
    seen: list[Any] = []

    async def _vl(prompt: str, image_b64: str, schema: Any, **kw: Any) -> tuple[Any, str]:
        seen.append(schema)
        if schema is kx.MARKS_SCHEMA:
            return {"has_seal": "maybe", "has_signature": "yes", "signature_where": "x" * 99, "seal_where": ""}, ""
        return {"lines": [{"text": "第一行", "unsure": False}, {"text": "  ", "unsure": True}]}, ""

    monkeypatch.setattr(kx, "vl_json", _vl)
    c = TestClient(srv.app)
    r = c.post("/v1/marks", json={"image_b64": "aGk="}).json()
    assert r["has_seal"] == "unsure" and r["has_signature"] == "yes" and len(r["signature_where"]) == 60
    r = c.post("/v1/handwriting", json={"image_b64": "aGk="}).json()
    assert r["lines"] == [{"text": "第一行", "unsure": False}]
    assert seen == [kx.MARKS_SCHEMA, kx.HAND_SCHEMA]


def test_白板拉平_背景变均匀() -> None:
    import numpy as np
    from PIL import Image, ImageDraw
    w, h = 600, 400
    grad = np.tile(np.linspace(90, 220, w, dtype=np.float32), (h, 1))
    img = Image.fromarray(grad.astype("uint8")).convert("RGB")
    ImageDraw.Draw(img).line([(100, 200), (500, 200)], fill=(20, 20, 20), width=4)
    flat = np.asarray(hw.flatten_whiteboard(img).convert("L"), dtype=np.float32)
    bg_before = np.asarray(img.convert("L"), dtype=np.float32)[50:150].std()
    assert flat[50:150].std() < bg_before / 3 and flat[200, 300] < 100


def test_手写合并_模型没把握_有认不出的字_和整页认字对不上_都标待核对() -> None:
    lines = hw.merge([{"text": "周三前交方案"}, {"text": "预算 □ 万"}, {"text": "联系王总", "unsure": True},
                      {"text": "完全不一样的一句话"}], "周三前交方案\n预算5万\n联系王总")
    assert [x["unsure"] for x in lines] == [False, True, True, True]
    assert hw.render(lines).splitlines()[1] == "【待核对】预算 □ 万"


async def test_手写_本机两路_退回整页认字_都没有如实说(eng: dict[str, Any]) -> None:
    r = await hw.read("白板.jpg", _png(_page()), eid=1)
    assert r["ok"] and r["engine"] == "local" and r["unsure"] == 2 and r["text"].startswith("周三前交方案")
    eng["hand"] = None
    r = await hw.read("白板.jpg", _png(_page()), eid=1)
    assert r["ok"] and all(x["unsure"] for x in r["lines"])
    eng["local"] = False
    assert not (await hw.read("白板.jpg", _png(_page()), eid=1))["ok"]


async def test_价格红线回归_手写里受管制品价格被抹(eng: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _names() -> set[str]:
        return {"管制甲片"}

    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    eng["hand"] = {"ok": True, "lines": [{"text": "管制甲片 ¥88.00 一盒", "unsure": False}]}
    eng["ocr"] = "管制甲片 ¥88.00 一盒"
    r = await hw.read("白板.jpg", _png(_page()), eid=1)
    assert "88" not in r["text"] and "【依规不显示】" in r["text"]


def test_工具挂载_atlas四个识别工具_计算仍在最后() -> None:
    from poc_pharma.agents.cockpit import tool_runner as kt
    from poc_pharma.shared import rbac, tool_risk
    names = [t["name"] for t in kt.COCKPIT_TOOLS]
    assert {"check_seal_signature", "read_handwriting"} <= set(names) and names[-1] == "compute_sandbox"
    assert {"check_seal_signature", "read_handwriting"} <= rbac._READONLY
    assert tool_risk.TIERS["check_seal_signature"] == tool_risk.TIERS["read_handwriting"] == "read"


async def test_内部接口_盖章签字与手写(eng: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    import poc_pharma.doc_api as api
    from poc_pharma.shared import upload_vault
    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    monkeypatch.setattr(upload_vault, "status", lambda: {"enabled": True})

    async def _list(*_a: Any) -> list[dict[str, Any]]:
        return [{"id": "d" * 32, "name": "合同.png", "mime": "image/png", "created_at": datetime.now(UTC)}]

    async def _read(_u: Any, _v: str) -> tuple[str, str, bytes]:
        return "合同.png", "image/png", _png(_page("red"))

    monkeypatch.setattr(upload_vault, "conv_uploads", _list)
    monkeypatch.setattr(upload_vault, "read", _read)
    user = {"user_id": 1, "enterprise_id": 1, "role": "boss", "conv": "c"}
    r = await api.run_action(user, "marks", "upload:latest")
    assert r["ok"] and r["result"][0]["seal"] == "yes" and "不判断真假" in r["note"]
    r = await api.run_action(user, "handwriting", "upload:latest")
    assert r["ok"] and r["untrusted_content"] and r["stats"]["unsure"] == 2 and "【待核对】" in r["confirm_hint"]
