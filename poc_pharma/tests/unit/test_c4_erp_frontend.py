# ruff: noqa: N802
"""「渠道与数据 → 数据导入」页签的结构锁——挂进 DataHub、读失败三态、不用原生弹框、确认导入与撤销都先确认、列对应可改、官
方接口与本地软件指引都在、接口走 erpApi。"""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _r(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_挂在渠道与数据页签里() -> None:
    hub = _r("DataHub.tsx")
    assert 'import ErpImport from "./ErpImport"' in hub and '["erp", "数据导入"]' in hub
    assert '{tab === "erp" && <ErpImport demo={demo} isBoss={isBoss} notify={notify} />}' in hub


def test_读失败三态_不用原生弹框_确认走uiConfirm() -> None:
    s = _r("ErpImport.tsx")
    assert re.search(r"\b(window\.)?(prompt|alert)\(", s) is None
    assert "window.confirm" not in s and re.search(r"[^.\w]confirm\(", s) is None
    assert "err?.status === 404" in s and "<LoadFail" in s
    assert s.count("await uiConfirm(") >= 3          # 确认导入 / 撤销 / 断开


def test_功能齐_上传_认家认表_列对应_样本_确认导入_批次_官方接口_本地指引() -> None:
    s = _r("ErpImport.tsx")
    for k in ("erpApi.preview(", "erpApi.remap(", "erpApi.commit(", "erpApi.batches(", "erpApi.revoke(", "erpApi.resume(",
              "erpApi.apiStatus(", "erpApi.apiStart(", "erpApi.apiProgress(", "erpApi.apiDirect(", "erpApi.apiSync(",
              "erpApi.apiDisconnect(", "meta.guides", "pv.check_fields" if "pv.check_fields" in s else "BASIS[",
              "legal_entity", "数据截至"):
        assert k in s, k
    api = _r("api.ts")
    assert "export const erpApi" in api and "withReauth(() => req(`/api/dashboard/erp/api/" in api


def test_没有深色_没有发光圈_浅色瓷面卡片() -> None:
    s = _r("ErpImport.tsx")
    assert "QsCard" in s and "box-shadow" not in s and "boxShadow" not in s
