"""服务器出片照片 / 视频分开定价：同一个混剪单价下纯照片多收约 2.5 倍、纯视频少收约一半→ 按镜头 kind / dur 加权（照片 49、
视频 212 秒每分钟）。"""
from __future__ import annotations

import math
from typing import Any

import pytest

from poc_pharma.shared import compute_billing as cb


@pytest.fixture(autouse=True)
def _defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in cb.ENV_KEYS.values():
        monkeypatch.delenv(k, raising=False)
    cb._VENDOR.clear()


def _spec(*shots: tuple[str | None, float]) -> dict[str, Any]:
    return {"short_side": 1080, "fps": 30, "encodes": [{"name": "e0", "hdr": "sdr"}],
            "shots": [({"kind": k, "dur": d} if k else {"dur": d}) for k, d in shots]}


def test_纯照片按照片价_纯视频按视频价() -> None:
    assert cb.render_secs_per_min(_spec(("image", 12), ("image", 48))) == 49.0
    assert cb.render_secs_per_min(_spec(("video", 8), ("video", 52))) == 212.0


def test_混剪按秒数加权_与实测那条吻合() -> None:
    # 实测混剪：3 张照片各 12 秒 + 3 段视频各 8 秒 → 实测 113.5–116.3 秒/分钟
    rs = _spec(*([("image", 12.0)] * 3 + [("video", 8.0)] * 3))
    assert math.isclose(cb.render_secs_per_min(rs), 0.6 * 49 + 0.4 * 212)
    assert 113.0 <= cb.render_secs_per_min(rs) <= 117.0


def test_认不出kind或没有镜头_退回混剪单价() -> None:
    assert cb.render_secs_per_min({"shots": []}) == 114.0
    assert cb.render_secs_per_min({}) == 114.0
    assert cb.render_secs_per_min(_spec((None, 60))) == 114.0
    assert math.isclose(cb.render_secs_per_min(_spec(("image", 30), ("weird", 30))), (49 + 114) / 2)


def test_成本随分项单价走_工作量系数照乘() -> None:
    rs_img, rs_vid = _spec(("image", 60)), _spec(("video", 60))
    assert math.isclose(cb.render_cost_usd(rs_img, 60.0), 0.80 * 49 / 3600)
    assert math.isclose(cb.render_cost_usd(rs_vid, 60.0), 0.80 * 212 / 3600)
    rs4k = {**rs_vid, "short_side": 2160}
    assert math.isclose(cb.render_cost_usd(rs4k, 60.0), 0.80 * 212 / 3600 * 4)


def test_env与服务方后台可分别改两个分项(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RENDER_SECS_PER_MIN_IMAGE", "30")
    monkeypatch.setenv("RENDER_SECS_PER_MIN_VIDEO", "300")
    assert cb.render_secs_per_min(_spec(("image", 30), ("video", 30))) == 165.0
    cb._VENDOR.update({"render_secs_per_min_video": 100.0})
    assert cb.render_secs_per_min(_spec(("video", 10))) == 100.0, "服务方后台 > env"
    assert cb.RANGES["render_secs_per_min_image"] == cb.RANGES["render_secs_per_min_video"] == (1.0, 3600.0)
