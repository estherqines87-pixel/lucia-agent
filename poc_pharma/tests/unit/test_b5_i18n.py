"""界面会直出（td）的后端固定文字都有英文与马来语译文（单据类型 / 字段名 / 标黄原因 / 报错 / 回执）。"""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"


def _cov() -> object:
    spec = importlib.util.spec_from_file_location("cov1013", Path(__file__).with_name("test_i18n_coverage_1013.py"))
    m = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(m)
    return m


def _dict_values(path: Path, var: str) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == var for t in node.targets):
            return [v.value for v in ast.walk(node.value) if isinstance(v, ast.Constant) and isinstance(v.value, str)]
    return []


def _http_details(path: Path) -> list[str]:
    out: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("HTTPException", "RecordError"):
            for a in [*node.args[:1], *[k.value for k in node.keywords if k.arg == "detail"]]:
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    out.append(a.value)
    return out


def ui_strings() -> list[str]:
    from poc_pharma.shared import doc_fields as df
    from poc_pharma.shared import doc_types as dt
    out: list[str] = []
    for t in dt.DOC_TYPES.values():
        out += [t["label"], t["ledger"], *(f[1] for f in t["fields"]), *(f[1] for f in (t.get("items") or []))]
    out += _dict_values(BACK / "doc_api.py", "MSG") + _http_details(BACK / "doc_api.py")
    out += _dict_values(BACK / "shared/doc_records.py", "LEDGER_MSG") + _http_details(BACK / "shared/doc_records.py")
    out += [df.MSG_NO_ENGINE, df.MSG_BAD_FILE, df.MSG_FAILED, df.MSG_NO_POINTS]
    # 标黄原因（check_value / 跨字段核对 / assess 的固定说法）
    src = (BACK / "shared/doc_fields.py").read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith(
                ("对不上", "不对", "数字", "日期", "认不出来", "不像）", "认错）", "请补上", "没把握", "请核对")):
            out.append(node.value)
    out += _http_details(BACK / "voice_api.py") + [v for k, v in vars(__import__("poc_pharma.voice_api", fromlist=["x"])).items()
                                                  if k.startswith("MSG_")]
    from poc_pharma.shared import photo_quality as pq
    out += pq.sentences(list(pq.SENTENCES))
    from poc_pharma.shared import publish_redact as pr
    out += list(pr.LABELS.values()) + [pr.TEXT_VIDEO, pr.TEXT_NO_OCR, pr.TEXT_NO_FACE, pr.TEXT_NO_PLATE, pr.ERR_STRICT]
    return [s for s in dict.fromkeys(out) if any("一" <= c <= "鿿" for c in s)]


def test_界面直出的后端文字都有英马译文() -> None:
    m = _cov()
    en, ms = m._keys("i18n_en.ts"), m._keys("i18n_ms.ts")  # type: ignore[attr-defined]
    msgs = ui_strings()
    assert len(msgs) > 80
    miss = [s for s in msgs if s not in en or s not in ms]
    assert not miss, "批5 文案缺译：\n" + "\n".join(miss[:40])


def test_带变量的提示有句型译文() -> None:
    m = _cov()
    en, ms = m._keys("i18n_en.ts"), m._keys("i18n_ms.ts")  # type: ignore[attr-defined]
    from poc_pharma.shared import publish_redact as pr
    red = pr.TEXT_REDACTED.format(face="{n}", plate="{d}", phone="{x}", id_card="{y}")
    for k in ("文件共 {n} 页，只读了前 {d} 页。", "「{x}」还标着黄（{y}），请核对后勾选确认或改正", "「{x}」是必填项，请补上",
              red, pr.ERR_DECODE, pr.ERR_SAVE, *__import__("poc_pharma.shared.photo_quality", fromlist=["x"]).sentences(
                  ["blur", "dark", "glare", "skew"], 0)):
        k = k.replace("第 0 页", "第 {n} 页")
        assert k in en and k in ms, k


def test_批5新面板进了新面板扫描名单() -> None:
    m = _cov()
    assert {"DocExtractPanel.tsx", "SpeakButton.tsx"} <= set(m.NEW_PANELS)  # type: ignore[attr-defined]
