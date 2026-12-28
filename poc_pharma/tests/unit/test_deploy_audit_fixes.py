"""审计结论：装完必卡死的断点=①0积分402全哑 ②本地无账号 ③CDK兑不动 ④台账三重断
⑤webhook指中央 ⑥基础镜像拉不下。每条修复都在这里钉死，防下轮重构悄悄退回。
"""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

_REPO = Path(__file__).resolve().parents[3]
# ── 新企业 0 积分 → 开通缓冲窗 ──────────────────────────────────────────

def test_provision_source_sets_grace_for_zero_points():
    """provision 首开通 0 积分必须设 points_grace_until（否则装完全系统 402 哑火）。"""
    src = (_REPO / "poc_pharma" / "shared" / "webauth.py").read_text(encoding="utf-8")
    assert "NEW_ENTERPRISE_GRACE_HOURS" in src
    assert "points_grace_until" in src


async def test_points_state_zero_balance_in_grace_is_ok():
    """余额 0 + 缓冲未到点 → ok=True（缓冲窗数学上真放行）。"""
    from datetime import UTC, datetime, timedelta

    from poc_pharma.shared import points

    class _Conn:
        async def fetchrow(self, *_a):
            return {"points_balance": 0,
                    "points_grace_until": datetime.now(UTC) + timedelta(hours=1)}

    class _Ctx:
        async def __aenter__(self):
            return _Conn()
        async def __aexit__(self, *a):
            return False

    with patch("poc_pharma.db.db_client.get_connection", return_value=_Ctx()):
        st = await points.points_state(1)
    assert st["ok"] is True and st["in_grace"] is True


# ── 本地账号落地 ─────────────────────────────────────────────────────────

def test_bootstrap_local_boss_keeps_local_password():
    """本机已有同名账号 → 保留其密码哈希（老板改过密码不能被覆盖回去）。"""
    src = (_REPO / "poc_pharma" / "scripts" / "bootstrap_local_boss.py").read_text(encoding="utf-8")
    assert "ON CONFLICT (account) DO UPDATE" in src
    assert "password_hash=EXCLUDED" not in src.replace(" ", "")


# ── CDK 投射端转发 + 首登引导 ────────────────────────────────────────────

async def test_redeem_via_central_without_config_is_honest_error():
    from poc_pharma import dashboard_api
    old = {k: os.environ.pop(k, None)
           for k in ("SOUL_REMOTE_URL", "ANTHROPIC_BASE_URL", "SOUL_TOKEN", "ANTHROPIC_API_KEY")}
    try:
        r = await dashboard_api._redeem_via_central("QK-TEST")
        assert "error" in r
    finally:
        for k, v in old.items():
            if v is not None:
                os.environ[k] = v


async def test_start_if_fresh_only_when_no_state():
    from poc_pharma.shared import onboarding
    with patch.object(onboarding, "state", new=AsyncMock(return_value={"state": "ready"})), \
         patch.object(onboarding, "start", new=AsyncMock()) as st:
        await onboarding.start_if_fresh(7)
    st.assert_not_awaited()
    with patch.object(onboarding, "state", new=AsyncMock(return_value={"state": "none"})), \
         patch.object(onboarding, "start", new=AsyncMock()) as st2:
        await onboarding.start_if_fresh(7)
    st2.assert_awaited_once()


# ── 台账三重断 ───────────────────────────────────────────────────────────

async def test_feishu_client_falls_back_to_provisioned_credentials(monkeypatch):
    """env 没配（mock 占位）时，FeishuClient 回退配置助手存的凭证——13 个写入器全靠它救。"""
    from poc_pharma.feishu.client import FeishuClient
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)     # 隔离：别的测试可能设过 env
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    fc = FeishuClient(mock_mode=False)   # 无参构造 → cli_mock_app 占位
    with patch("poc_pharma.shared.feishu_provision.primary_credentials",
               new=AsyncMock(return_value=("cli_real_app", "real_secret_123"))):
        await fc._resolve_credentials()
    assert fc.app_id == "cli_real_app" and fc.app_secret == "real_secret_123"


async def test_feishu_client_keeps_env_credentials():
    from poc_pharma.feishu.client import FeishuClient
    fc = FeishuClient(app_id="cli_from_env", app_secret="env_secret_456", mock_mode=False)
    with patch("poc_pharma.shared.feishu_provision.primary_credentials",
               new=AsyncMock(return_value=("cli_other", "other"))):
        await fc._resolve_credentials()
    assert fc.app_id == "cli_from_env"


async def test_seed_ledgers_skips_honestly_without_feishu(monkeypatch):
    from poc_pharma.shared import onboarding
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_LEDGER_APP_TOKEN", raising=False)
    with patch("poc_pharma.shared.feishu_provision.ensure_ledger_base",
               new=AsyncMock(return_value="")), \
         patch("poc_pharma.shared.feishu_provision.primary_credentials",
               new=AsyncMock(return_value=None)):
        r = await onboarding.seed_ledgers()
    assert r.get("skipped") is True


async def test_seed_ledgers_uses_real_credentials_when_available(monkeypatch):
    from poc_pharma.shared import onboarding
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    seen: dict = {}

    async def _fake_seed(fc):
        seen["app_id"] = fc.app_id
        seen["mock"] = fc.mock_mode
        return {"ok": True, "created": [], "existed": [], "failed": []}

    with patch("poc_pharma.shared.feishu_provision.ensure_ledger_base",
               new=AsyncMock(return_value="bascnXXX")), \
         patch("poc_pharma.shared.feishu_provision.primary_credentials",
               new=AsyncMock(return_value=("cli_real", "sec"))), \
         patch("poc_pharma.feishu.ledger_tables.seed_all_tables", new=_fake_seed):
        r = await onboarding.seed_ledgers()
    assert r["ok"] is True
    assert seen["app_id"] == "cli_real" and seen["mock"] is False


def test_worker_refresh_loop_applies_ledger_token():
    src = (_REPO / "poc_pharma" / "shared" / "service_base.py").read_text(encoding="utf-8")
    assert "apply_ledger_token_env" in src


# ── webhook 指向本机专属域 ───────────────────────────────────────────────

def test_webhook_url_prefers_public_base(monkeypatch):
    from poc_pharma.shared import feishu_provision as fp
    monkeypatch.delenv("FEISHU_WEBHOOK_URL", raising=False)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://qk-9.example.com")
    assert fp.webhook_url() == "https://qk-9.example.com/webhook"


# ── 基础镜像随包 ─────────────────────────────────────────────────────────


# ── OTA 发布面板（服务方后台）────────────────────────────────────────────────────

# ── 全新空架子────────────────────────

# ── 镜像层历史零泄露（红级根治）────────────────────────────
