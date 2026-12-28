"""对外发布前自动打码：找号码 / 车牌 / 人脸 → 打马赛克换图 → 去不掉不许提交、没检查的如实提醒。"""
from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import publish_redact as pr
from poc_pharma.shared import redact_detect as rd


def _id18(p17: str) -> str:
    return p17 + "10X98765432"[sum(int(c) * w for c, w in zip(p17, rd._ID_W, strict=True)) % 11]


def test_找号码_手机_身份证校验位_马来身份证_车牌() -> None:
    good = _id18("11010119900307123")
    bad = good[:-1] + ("0" if good[-1] != "0" else "1")
    hits = rd.find_sensitive(f"电话13800138000身份证{good}")
    assert [k for k, _a, _b in hits] == ["id_card", "phone"]
    assert rd.find_sensitive(f"号码{bad}") == []
    assert [k for k, *_ in rd.find_sensitive("IC900307-14-5678")] == ["id_card"]
    assert [k for k, *_ in rd.find_sensitive("IC900307145678")] == ["id_card"]
    assert [k for k, *_ in rd.find_sensitive("HP0123456789")] == ["phone"]
    assert [k for k, *_ in rd.find_sensitive("车牌粤B12345")] == ["plate"]
    assert rd.find_sensitive("订单号 20261115 金额 1280") == []


def _words(*items: tuple[str, tuple[int, int, int, int]], line: int = 1) -> list[dict[str, Any]]:
    return [{"text": t, "box": b, "line": (1, 1, line)} for t, b in items]


def test_按行拼起来找_合成一个框_正文公开的号码不打() -> None:
    w = _words(("电话", (10, 10, 50, 30)), ("138", (60, 10, 90, 30)), ("0013", (95, 10, 135, 30)),
               ("8000", (140, 10, 180, 30)))
    hits = rd.text_hits(w)
    assert len(hits) == 1 and hits[0].kind == "phone" and hits[0].box == (60, 10, 180, 30)
    assert rd.text_hits(w, keep={"138-0013-8000"}) == []


def test_人脸模型输出解码_与opencv同一公式() -> None:
    import numpy as np
    side = 64
    outs: dict[str, Any] = {}
    for s in (8, 16, 32):
        n = (side // s) ** 2
        outs[f"cls_{s}"] = np.zeros((n, 1))
        outs[f"obj_{s}"] = np.zeros((n, 1))
        outs[f"bbox_{s}"] = np.zeros((n, 4))
    idx = 2 * (side // 8) + 3                      # 第 2 行第 3 列（步长 8）
    outs["cls_8"][idx], outs["obj_8"][idx] = 0.9, 0.9
    outs["bbox_8"][idx] = [0.5, 0.5, np.log(2.0), np.log(3.0)]
    boxes = rd.decode_yunet(outs, (side, side), 0.6)
    assert len(boxes) == 1
    x0, y0, x1, y1, sc = boxes[0]
    assert (round(x0), round(y0), round(x1), round(y1)) == (20, 8, 36, 32) and round(sc, 2) == 0.9


def test_端到端车牌输出解码_两种列序_去重叠() -> None:
    six = [[10, 10, 50, 30, 0.9, 0], [12, 11, 51, 31, 0.8, 0], [100, 100, 120, 110, 0.2, 0]]
    assert [tuple(round(v) for v in b[:4]) for b in rd.decode_end2end(six, 0.5)] == [(10, 10, 50, 30)]
    seven = [[0, 10, 10, 50, 30, 0, 0.7]]
    assert len(rd.decode_end2end(seven, 0.5)) == 1


def test_模型没上架_如实说没检查() -> None:
    rd._SESS.clear()
    from PIL import Image
    img = Image.new("RGB", (32, 32))
    assert rd.detect_faces(img) is None and rd.detect_plates(img) is None
    assert rd.models_status() == {"face": False, "plate": False}


def test_马赛克不可逆_框外不动() -> None:
    import numpy as np
    from PIL import Image
    rng = np.random.default_rng(1)
    img = Image.fromarray(rng.integers(0, 255, (100, 100, 3), dtype=np.uint8))
    before = np.asarray(img).copy()
    pr.pixelate(img, (40, 40, 80, 80), pad=0)
    after = np.asarray(img)
    assert (after[:40] == before[:40]).all()
    blk = after[40:80, 40:80].reshape(-1, 3)
    assert len({tuple(p) for p in blk}) <= 25 < len({tuple(p) for p in before[40:80, 40:80].reshape(-1, 3)})


def _jpeg(w: int = 200, h: int = 120) -> bytes:
    import numpy as np
    from PIL import Image
    buf = io.BytesIO()
    Image.fromarray(np.random.default_rng(3).integers(0, 255, (h, w, 3), dtype=np.uint8)).save(
        buf, format="JPEG", exif=b"Exif\x00\x00MM\x00*\x00\x00\x00\x08\x00\x00")
    return buf.getvalue()


@pytest.fixture()
def det(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"words": [], "ocr": True, "faces": None}
    monkeypatch.setattr(rd, "ocr_words", lambda img: (st["words"] if st["ocr"] else None))
    monkeypatch.setattr(rd, "detect_faces", lambda img: st["faces"])
    monkeypatch.setattr(rd, "detect_plates", lambda img: None)
    return st


def test_打码后的图_只动命中处_不带元数据(det: dict[str, Any]) -> None:
    import numpy as np
    from PIL import Image
    det["words"] = _words(("13800138000", (20, 20, 120, 40)))
    r = pr.redact_bytes("a.jpg", _jpeg())
    assert r["found"] == {"phone": 1} and r["checked"] == {"text": True, "face": False, "plate": False}
    out = Image.open(io.BytesIO(r["data"]))
    assert r["ext"] == "jpg" and "exif" not in out.info
    a = np.asarray(out.convert("RGB")).astype(int)
    src = np.asarray(Image.open(io.BytesIO(_jpeg())).convert("RGB")).astype(int)
    assert np.abs(a[100:, 150:] - src[100:, 150:]).mean() < 12
    det["words"] = []
    assert pr.redact_bytes("a.jpg", _jpeg())["data"] == b""
    with pytest.raises(ValueError):
        pr.redact_bytes("a.jpg", b"not an image")


# ── 草稿那一步（替身内容库）────────────────────────────────────────────────────
@pytest.fixture()
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    from poc_pharma.shared import content_store as cs
    (tmp_path / "p1.jpg").write_bytes(_jpeg())
    draft = {"id": 5, "eid": 2, "kind": "post", "title": "", "body": "", "hashtags": [], "status": "draft",
             "media": [{"id": "m1", "kind": "image", "name": "p1.jpg", "sha256": "s1", "label": "店里.jpg",
                        "original": {"name": "p1.dng"}}]}
    st: dict[str, Any] = {"draft": draft, "edits": 0, "as_edit": None}
    monkeypatch.setattr(cs, "safe_file", lambda e, d, n, draft=None: (tmp_path / n) if (tmp_path / n).is_file() else None)
    monkeypatch.setattr(cs, "media_dir", lambda e, d, create=True: tmp_path)

    async def _edit(eid: Any, did: Any, fn: Any, *, as_edit: bool = True, attempts: int = 5) -> Any:
        media, _v = await fn(st["draft"])
        before = st["draft"]
        st["draft"] = {**before, "media": media, "status": "draft" if as_edit else before["status"]}
        st["edits"] += 1
        st["as_edit"] = as_edit
        return before, st["draft"]

    monkeypatch.setattr(cs, "edit_media", _edit)
    monkeypatch.setattr(pr, "enabled", lambda _e: True)
    return st


async def test_草稿_有号码就换成打码图_原图不再引用_提醒写明(store: dict[str, Any], det: dict[str, Any]) -> None:
    det["words"] = _words(("13800138000", (20, 20, 120, 40)))
    d, warns = await pr.prepare_draft(2, store["draft"])
    m = d["media"][0]
    assert m["name"].startswith("rd_") and m["sha256"] != "s1" and "original" not in m and store["as_edit"] is True
    assert m["redact"]["from_sha"] == "s1" and m["redact"]["found"] == {"phone": 1} and m["rel_path"].endswith(m["name"])
    rules = [w["rule"] for w in warns]
    assert rules.count(pr.RULE_REDACTED) == 1 and "手机号 1 处" in warns[0]["detail"]
    assert sum(w["rule"] == pr.RULE_UNVERIFIED for w in warns) == 2        # 人脸 / 车牌模型没上架
    d2, _w = await pr.prepare_draft(2, d)                                  # 打码后的图再提交：再查一遍（模型没上架）但不会再换
    assert d2["media"][0]["name"] == m["name"]


async def test_草稿_没命中只打已查标记_指纹不变(store: dict[str, Any], det: dict[str, Any]) -> None:
    det["faces"] = []
    d, warns = await pr.prepare_draft(2, store["draft"])
    assert d["media"][0]["name"] == "p1.jpg" and d["media"][0]["sha256"] == "s1" and store["as_edit"] is False
    assert all(w["rule"] != pr.RULE_REDACTED for w in warns)


async def test_草稿_读不出来不许提交_从严模式没装检测不许提交(store: dict[str, Any], det: dict[str, Any],
                                           monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from poc_pharma.shared import content_store as cs
    (tmp_path / "p1.jpg").write_bytes(b"broken")
    with pytest.raises(cs.ContentError) as e:
        await pr.prepare_draft(2, store["draft"])
    assert "第 1 张图片读不出来" in str(e.value)
    (tmp_path / "p1.jpg").write_bytes(_jpeg())
    monkeypatch.setenv("PUBLISH_REDACT_STRICT", "1")
    with pytest.raises(cs.ContentError) as e:
        await pr.prepare_draft(2, store["draft"])
    assert str(e.value) == pr.ERR_STRICT


async def test_草稿_正文写出的号码图里不打_视频只提醒_开关关原样(store: dict[str, Any], det: dict[str, Any],
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    det["words"] = _words(("13800138000", (20, 20, 120, 40)))
    store["draft"]["body"] = "到店咨询请打 138-0013-8000"
    d, _w = await pr.prepare_draft(2, store["draft"])
    assert d["media"][0]["name"] == "p1.jpg"
    v, w = await pr.prepare_draft(2, {**store["draft"], "kind": "video"})
    assert [x["rule"] for x in w] == [pr.RULE_VIDEO]
    monkeypatch.setattr(pr, "enabled", lambda _e: False)
    same, w = await pr.prepare_draft(2, store["draft"])
    assert same is store["draft"] and w == []


def test_接线_提交审批先打码再过安全闸_提醒并进报告_开关默认开() -> None:
    from poc_pharma.shared import publish_approval, runtime_flags
    src = Path(publish_approval.__file__).read_text(encoding="utf-8")
    i_red, i_chk = src.index("publish_redact.prepare_draft(eid, d)"), src.index("publish_guard.check_draft(d)")
    assert i_red < i_chk and 'report["warnings"] = list(report.get("warnings") or []) + redact_warns' in src
    assert "FF_PUBLISH_REDACT" in runtime_flags.TOGGLEABLE and "FF_PUBLISH_REDACT" in runtime_flags._DEFAULT_ON
