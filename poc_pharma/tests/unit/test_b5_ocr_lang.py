"""更多语种：先认文字系统再挑语种（汉字简繁按把握度挑、日韩泰各自的包、拉丁字母再看越南 / 西班牙 / 德文特征）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import ocr_lang

ALL = {"chi_sim", "chi_tra", "eng", "msa", "osd", "jpn", "kor", "tha", "vie", "spa", "deu"}


@pytest.fixture()
def tess(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    import pytesseract
    st: dict[str, Any] = {"script": "Han", "have": set(ALL), "reads": [], "texts": {}, "conf": {}}
    monkeypatch.delenv("OCR_LANG", raising=False)
    monkeypatch.setattr(pytesseract, "get_languages", lambda config="": sorted(st["have"]))
    monkeypatch.setattr(pytesseract, "image_to_osd", lambda img, output_type=None: {"script": st["script"]})

    def _data(img: Any, lang: str = "", output_type: Any = None) -> dict[str, Any]:
        st["reads"].append(lang)
        words = st["texts"].get(lang, "x").split()
        n = len(words)
        return {"text": words, "conf": [st["conf"].get(lang, 50)] * n, "block_num": [1] * n, "par_num": [1] * n,
                "line_num": [1] * n}

    monkeypatch.setattr(pytesseract, "image_to_data", _data)
    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, lang="": f"fallback:{lang}")
    return st


def test_汉字_简繁各认一遍按把握度挑(tess: dict[str, Any]) -> None:
    tess["texts"] = {"chi_sim+eng": "简体 文字", "chi_tra+eng": "繁體 文字"}
    tess["conf"] = {"chi_sim+eng": 82, "chi_tra+eng": 61}
    assert ocr_lang.ocr_auto(object(), "chi_sim+chi_tra+eng+msa") == ("简体 文字", "chi_sim+eng")
    tess["conf"] = {"chi_sim+eng": 55, "chi_tra+eng": 77}
    assert ocr_lang.ocr_auto(object(), "x")[1] == "chi_tra+eng"


@pytest.mark.parametrize("script,lang", [("Japanese", "jpn+eng"), ("Hangul", "kor+eng"), ("Thai", "tha+eng")])
def test_日韩泰用各自的语言包(tess: dict[str, Any], script: str, lang: str) -> None:
    tess["script"] = script
    assert ocr_lang.ocr_auto(object(), "x")[1] == lang


@pytest.mark.parametrize("text,lang", [("Cảm ơn bạn đã đến hôm nay", "vie+eng"), ("Gracias por su visita, ¿qué precio?", "spa+eng"),
                                       ("Danke für Ihren Besuch, bitte schön und grüß", "deu+eng"), ("Thank you for coming", "eng+msa")])
def test_拉丁字母_再看越南西班牙德文特征(tess: dict[str, Any], text: str, lang: str) -> None:
    tess["script"] = "Latin"
    tess["texts"] = {"eng+msa": text, "vie+eng": text, "spa+eng": text, "deu+eng": text}
    assert ocr_lang.ocr_auto(object(), "x")[1] == lang


def test_没装语言包_认不出文字系统_配了OCR_LANG_都按原来那串(tess: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    tess["script"], tess["have"] = "Japanese", {"chi_sim", "eng"}
    assert ocr_lang.ocr_auto(object(), "chi_sim+eng") == ("fallback:chi_sim+eng", "chi_sim+eng")
    tess["script"], tess["have"] = "", set(ALL)
    assert ocr_lang.ocr_auto(object(), "fb")[1] == "fb"
    monkeypatch.setenv("OCR_LANG", "eng")
    tess["script"] = "Han"
    assert ocr_lang.ocr_auto(object(), "eng")[1] == "eng" and tess["reads"] == []


def test_本地认字入口用上自动挑语种(tess: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from PIL import Image

    from poc_pharma.shared import ocr
    monkeypatch.setattr(ocr, "tesseract_available", lambda: True)
    tess["texts"] = {"chi_sim+eng": "你好", "chi_tra+eng": "你好"}
    buf = io.BytesIO()
    Image.new("RGB", (50, 50), "white").save(buf, format="PNG")
    assert ocr.ocr_image_bytes(buf.getvalue()) == "你好"


def test_镜像装了新语言包和文字系统检测() -> None:
    src = (Path(__file__).resolve().parents[3] / "Dockerfile").read_text(encoding="utf-8")
    for lang in ocr_lang.NEW_LANGS + ("osd",):
        assert f"tesseract-ocr-{lang}" in src, lang
