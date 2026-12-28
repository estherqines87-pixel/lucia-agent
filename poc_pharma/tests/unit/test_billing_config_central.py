"""T1：计费秘密常量下沉中央——源码/.so 只留中性占位，真值从 env(中央)或运行时注入内存。"""
from __future__ import annotations

import inspect

from poc_pharma.shared import points


def test_源码无真锚点倍率汇率字面量() -> None:
    """points.py 源码里绝不能出现真值(否则编进 .so 被 strings 读出)。"""
    src = inspect.getsource(points)
    # 只看代码/docstring 里的裸数字（真值 0.01/1.4/7.2 不得作为字面量出现）
    for secret in ("0.01", "1.4", "7.2"):
        assert secret not in src, f"points.py 源码泄漏计费真值 {secret}（会编进 .so）"


def test_中性占位_env未配时不泄真值(monkeypatch) -> None:
    """无 env 无注入 → 中性占位(1.0)，不是真锚点。"""
    for k in ("POINTS_YUAN_PER_POINT", "POINTS_TOKEN_MARKUP", "POINTS_USD_CNY"):
        monkeypatch.delenv(k, raising=False)
    points._CFG.clear()
    assert points.yuan_per_point() == points._NEUTRAL_ANCHOR
    assert points._markup() == points._NEUTRAL_MARKUP
    assert points.usd_cny() == points._NEUTRAL_FX


def test_env真值优先于占位(monkeypatch) -> None:
    """中央角色：env 有真值 → 用真值。"""
    monkeypatch.setenv("POINTS_YUAN_PER_POINT", "0.01")
    monkeypatch.setenv("POINTS_TOKEN_MARKUP", "1.4")
    points._CFG.clear()
    assert points.yuan_per_point() == 0.01
    assert points._markup() == 1.4


def test_运行时注入优先于env(monkeypatch) -> None:
    """客户端：从中央拉到的真值(内存 _CFG)优先级最高。"""
    monkeypatch.setenv("POINTS_YUAN_PER_POINT", "0.02")   # env 是别的值
    points._CFG.clear()
    points.apply_billing_config(anchor=0.01, markup=1.4, fx=7.2)
    assert points.yuan_per_point() == 0.01                # 内存注入胜出
    assert points._markup() == 1.4
    points._CFG.clear()


def test_apply_billing_config_只收正值() -> None:
    points._CFG.clear()
    points.apply_billing_config(anchor=0, markup=-1, fx=None)   # 非法值不写
    assert "anchor" not in points._CFG and "markup" not in points._CFG
    points.apply_billing_config(anchor=0.01)
    assert points._CFG["anchor"] == 0.01
    points._CFG.clear()


async def test_refresh_无远程源时跳过(monkeypatch) -> None:
    """中央/开发机（无 SOUL_REMOTE_URL）→ refresh 直接返回 False，不报错。"""
    for k in ("SOUL_REMOTE_URL", "ANTHROPIC_BASE_URL", "SOUL_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert await points.refresh_billing_from_central() is False


async def test_refresh_从中央拉到真值注入内存(monkeypatch) -> None:
    monkeypatch.setenv("SOUL_REMOTE_URL", "http://central")
    monkeypatch.setenv("SOUL_TOKEN", "qkit_test")
    points._CFG.clear()

    class _Resp:
        status_code = 200

        def json(self):
            return {"anchor": 0.01, "markup": 1.4, "fx": 7.2}

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            assert url.endswith("/config/billing")
            return _Resp()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    assert await points.refresh_billing_from_central() is True
    assert points._CFG["anchor"] == 0.01 and points._CFG["markup"] == 1.4
    points._CFG.clear()


def test_billing_configured_护栏(monkeypatch) -> None:
    """F1 命脉护栏：漏配 env 且无注入 → billing_configured False（权威路径据此告警/拒发）。"""
    for k in ("POINTS_YUAN_PER_POINT", "POINTS_TOKEN_MARKUP", "POINTS_USD_CNY"):
        monkeypatch.delenv(k, raising=False)
    points._CFG.clear()
    assert points.billing_configured() is False        # 漏配→护栏识别
    monkeypatch.setenv("POINTS_YUAN_PER_POINT", "0.01")
    monkeypatch.setenv("POINTS_TOKEN_MARKUP", "1.4")
    assert points.billing_configured() is True          # env 到位→已配置
    monkeypatch.delenv("POINTS_YUAN_PER_POINT", raising=False)
    monkeypatch.delenv("POINTS_TOKEN_MARKUP", raising=False)
    points.apply_billing_config(anchor=0.01, markup=1.4)
    assert points.billing_configured() is True          # 运行时注入也算已配置
    points._CFG.clear()


def test_计费数学_钉真值后与旧版一致(monkeypatch) -> None:
    """真值到位后，扣分数学和 T1 前完全一致（不改定价·只改真值来源）。"""
    monkeypatch.setenv("POINTS_YUAN_PER_POINT", "0.01")
    monkeypatch.setenv("POINTS_TOKEN_MARKUP", "1.4")
    monkeypatch.setenv("POINTS_USD_CNY", "7.2")
    points._CFG.clear()
    assert points.points_for_tokens(1000) == 1400          # ×1.4 同旧版


# ── 投射客户端=非计费权威（中央网关唯一权威·不本地扣分/门禁）──
def test_is_projection_client_看SOUL_REMOTE_URL(monkeypatch) -> None:
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    assert points.is_projection_client() is False          # 自托管/中央/开发机=非投射，本地计费照旧
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central")
    assert points.is_projection_client() is True           # 配了配置下发=投射客户端


async def test_投射态本地积分闸不拦人(monkeypatch) -> None:
    """投射部署：即便本地 operator_state 判 not-ok，_blocked_by_points 也放行（中央 402 才是权威·
    本地幽灵钱包绝不误停 bot）。"""
    from poc_pharma.shared import service_base

    async def _blocked(_op):
        return {"ok": False}                               # 本地余额判"不能用"
    monkeypatch.setattr(points, "operator_state", _blocked)

    monkeypatch.setenv("SOUL_REMOTE_URL", "https://central")
    assert await service_base._blocked_by_points("ou_emp", "") is False   # 投射态：放行

    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    assert await service_base._blocked_by_points("ou_emp", "") is True    # 自托管：照拦
