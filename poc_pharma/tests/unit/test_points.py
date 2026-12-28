"""CDK + 积分钱包测试。

纯规则：markup(×1.4 ceil) / 档位积分 / 缓冲转移；引擎：兑换激活(防重复) / 扣分置缓冲 / 充值抵欠账 /
积分态(ok·缓冲·硬停)。价格红线正交：只商务积分，无药品价。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from poc_pharma.shared import points


# ── 纯规则 ──
def test_points_for_tokens_markup(monkeypatch):
    # T1：计价系数真值下沉中央（代码默认=中性占位）→ 测试显式钉真值验数学。
    monkeypatch.setenv("POINTS_TOKEN_MARKUP", "1.4")
    assert points.points_for_tokens(1000) == 1400          # ×1.4
    assert points.points_for_tokens(0) == 0
    monkeypatch.setenv("POINTS_TOKEN_MARKUP", "1.5")
    assert points.points_for_tokens(1000) == 1500          # 倍率可配


def _clear_pricing_env(monkeypatch):
    # T1：锚点/倍率/汇率真值下沉中央后，代码默认=中性占位(1.0)。测试显式钉【真值】验 billing 数学
    #（测试源码有真值无妨——泄漏风险只在客户镜像 .so；真值不在源码/.so 里）。
    monkeypatch.setenv("POINTS_TOKEN_MARKUP", "1.4")
    monkeypatch.setenv("POINTS_YUAN_PER_POINT", "0.01")
    monkeypatch.setenv("POINTS_USD_CNY", "7.2")
    for fam in ("OPUS", "SONNET", "HAIKU"):
        for kind in ("IN", "OUT", "CACHE"):
            monkeypatch.delenv(f"MODEL_COST_{fam}_{kind}", raising=False)


def test_points_for_usage_cost_x_markup_by_model(monkeypatch):
    # 各模型按各自成本×1.4：扣分=本次真实成本(按所用模型)×加价÷锚点。锚点 ¥0.01·汇率 7.2·加价 1.4。
    _clear_pricing_env(monkeypatch)
    op = "claude-opus-4-8"
    # 改口径：4.8 官方 5/25/0.5，原 76/16 是按老 Opus 4 的 15/75 算的Opus 4.8 输出 0.025$/千 ×7.2×1.4 /0.01 = 25.2 → 1000
    # 输出 → ceil 26
    assert points.points_for_usage(op, 0, 1000, 0) == 26
    # Opus 4.8 输入 0.005$/千 → 5.04 → 1000 输入 → ceil 6
    assert points.points_for_usage(op, 1000, 0, 0) == 6
    # 输出比输入贵
    assert points.points_for_usage(op, 0, 1000, 0) > points.points_for_usage(op, 1000, 0, 0)
    # 缓存读按真实缓存成本计价(Opus 4.8 cache 0.5$ ≪ 输入 5$) → 比同量输入扣得少
    assert points.points_for_usage(op, 0, 0, 1000) < points.points_for_usage(op, 1000, 0, 0)
    # 便宜模型扣分远少于 Opus（DeepSeek 输出 1.2$ vs Opus 4.8 25$）→ 客户账单更低
    assert points.points_for_usage("deepseek-chat", 0, 1000, 0) < points.points_for_usage(op, 0, 1000, 0)


def test_charge_is_cost_x_markup_every_model(monkeypatch):
    # 越便宜的模型客户账单越低。
    _clear_pricing_env(monkeypatch)
    for mid in ("claude-opus-4-8", "claude-haiku-4-5-20251001", "deepseek-chat"):
        pts = points.points_for_usage(mid, 1000, 1000, 0)
        charge_cny = pts * points.yuan_per_point()                       # 客户被扣的钱
        cost_cny = points.cost_usd_for_usage(mid, 1000, 1000, 0) * points.usd_cny()  # 我们成本
        assert charge_cny > cost_cny
        # 计费 ≈ 成本×1.4（向上取整带微小误差）→ 利润 ≈ 成本×0.4
        assert abs(charge_cny - cost_cny * 1.4) < 0.01
    # 便宜模型客户扣分更少（DeepSeek < Opus）
    assert points.points_for_usage("deepseek-chat", 1000, 1000, 0) < \
        points.points_for_usage("claude-opus-4-8", 1000, 1000, 0)
    # 真实成本(USD)：100 万输出 Opus 4.8 $25（改官方价·原 $75=老 Opus 4 价）/ Haiku $5
    assert points.cost_usd_for_usage("claude-opus-4-8", 0, 1_000_000, 0) == 25.0
    assert points.cost_usd_for_usage("claude-haiku-4-5-20251001", 0, 1_000_000, 0) == 5.0


def test_points_for_images_token_based(monkeypatch):
    # 出图按 token：成本=文字输入×$5 + 图像输出×$40 (/百万)，再×7.2汇率×1.4加价÷0.01锚点
    # T1：钉计费真值（下沉中央后代码默认=中性占位）；IMAGE_* 默认未变故清掉走默认
    monkeypatch.setenv("POINTS_TOKEN_MARKUP", "1.4")
    monkeypatch.setenv("POINTS_YUAN_PER_POINT", "0.01")
    monkeypatch.setenv("POINTS_USD_CNY", "7.2")
    for k in ("IMAGE_TOKEN_TEXT_IN_USD_PM", "IMAGE_TOKEN_IMG_OUT_USD_PM", "IMAGE_PROMPT_TOKENS_EST"):
        monkeypatch.delenv(k, raising=False)
    # 输出图像 token 数：medium 1024²=1056·high=4160·尺寸越大越多
    assert points.image_output_tokens_for("1024x1024", "medium") == 1056
    assert points.image_output_tokens_for("1024x1024", "high") == 4160
    assert points.image_output_tokens_for("1536x864", "medium") > 1056
    # 成本(USD)：in=120,out=1056 → (120×5+1056×40)/1e6 = $0.04284
    assert abs(points.image_usage_cost_usd(120, 1056) - 0.04284) < 1e-6
    # 积分：0.04284×7.2×1.4÷0.01 = 43.18 → ceil 44
    assert points.points_for_image_usage(120, 1056) == 44
    assert points.points_for_image_usage(0, 0) == 0
    # 便捷 count 接口：1 张 medium 1024² = 44
    assert points.points_for_images(1, "1024x1024", "medium") == 44
    assert points.points_for_images(0) == 0
    # 输出 token 越多扣分越多(质量/尺寸越高越贵)
    assert points.points_for_image_usage(120, 4160) > points.points_for_image_usage(120, 1056)
    # token 单价可 env 配
    monkeypatch.setenv("IMAGE_TOKEN_IMG_OUT_USD_PM", "80")
    assert points.points_for_image_usage(120, 1056) > 44


def test_tier_label_只剩旧码显示用_积分码面额文字(monkeypatch):
    """计费只按积分：时长档赠分（tier_points / POINTS_GIFT）随时长码一起删；tier_label 只留给清单认出存量旧码，新码显示「N 积
    分」。"""
    assert not hasattr(points, "tier_points") and not hasattr(points, "gift_enabled")
    assert points.tier_label(12) == "1年" and points.tier_label(3) == "3个月"
    assert points.cdk_label(0, 10000) == "10,000 积分"
    assert points.cdk_label(12, 0) == "旧时长码·1年"


def test_gen_code_format():
    c = points.gen_code()
    assert len(c) == 19 and c.count("-") == 3              # 4组4位
    assert "0" not in c and "O" not in c and "1" not in c  # 去易混


def test_grace_after_transitions(monkeypatch):
    monkeypatch.setenv("POINTS_GRACE_HOURS", "4")
    assert points._grace_after(100, None) is None          # 余额正→无缓冲
    g = points._grace_after(-5, None)                       # 首次≤0→置 now+4h
    assert g is not None and g > datetime.now(UTC)
    keep = datetime.now(UTC) + timedelta(hours=1)
    assert points._grace_after(-9, keep) == keep           # 已在缓冲且仍≤0→保持
    assert points._grace_after(50, keep) is None           # 充值转正→清缓冲


# ── 有状态 FakeConn：模拟 cdk_codes / enterprises / ledger ──
class _FakeConn:
    def __init__(self, state):
        self.s = state

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, sql, *a):
        if "FROM cdk_codes" in sql:
            return self.s["cdk"].get(a[0])
        if "FROM enterprises" in sql:
            return self.s["ent"].get(a[0])
        return None

    async def fetchval(self, sql, *a):
        if "FROM app_users" in sql:
            return self.s["users"].get(a[0])
        return None

    async def execute(self, sql, *a):
        if sql.startswith("UPDATE enterprises SET paid_until"):
            raise AssertionError("11-12 起兑码不许再动 paid_until（不再有付费到期）")
        if sql.startswith("UPDATE enterprises SET status = CASE"):   # 兑积分码：加积分 + pending→active
            ent = self.s["ent"][a[2]]
            if ent.get("status") not in ("suspended", "banned"):
                ent["status"] = "active"
            ent.update(points_balance=a[0], points_grace_until=a[1])
        elif sql.startswith("UPDATE enterprises SET points_balance"):
            self.s["ent"][a[2]].update(points_balance=a[0], points_grace_until=a[1])
        elif sql.startswith("UPDATE cdk_codes SET status='used'"):
            self.s["cdk"][a[1]].update(status="used", used_by_enterprise=a[0])
        elif sql.startswith("INSERT INTO points_ledger"):
            self.s["ledger"].append({"eid": a[0], "delta": a[1], "reason": a[2], "after": a[3]})


def _patch(monkeypatch, state):
    @asynccontextmanager
    async def fake_conn():
        yield _FakeConn(state)
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake_conn)


async def test_redeem_cdk_activates_and_grants(monkeypatch):
    """积分码兑换：面额全额到账 + 待开通企业转 active + 记账本；不看任何送分开关（这是买来的积分不是赠分）。"""
    monkeypatch.delenv("POINTS_GIFT", raising=False)
    state = {
        "cdk": {"AAAA-BBBB-CCCC-DDDD": {"tier_months": 0, "points": 10000, "status": "unused"}},
        "ent": {1: {"points_balance": 0, "points_grace_until": None, "status": "pending"}},
        "ledger": [], "users": {},
    }
    _patch(monkeypatch, state)
    r = await points.redeem_cdk("aaaa-bbbb-cccc-dddd", 1)   # 小写也行(内部 upper)
    assert r == {"ok": True, "points_granted": 10000, "balance": 10000}
    assert "tier_months" not in r and "paid_until" not in r   # 不再延长任何时长
    assert state["ent"][1]["status"] == "active"
    assert state["cdk"]["AAAA-BBBB-CCCC-DDDD"]["status"] == "used"
    assert state["ledger"][-1] == {"eid": 1, "delta": 10000, "reason": "cdk_grant", "after": 10000}
    # 防重复兑换
    again = await points.redeem_cdk("AAAA-BBBB-CCCC-DDDD", 1)
    assert "error" in again
    # 无效码
    assert "error" in await points.redeem_cdk("ZZZZ-ZZZZ-ZZZZ-ZZZZ", 1)


async def test_停用企业兑积分码_只加积分不复活(monkeypatch):
    """口径不变：厂商停用（suspended）的企业兑码只加积分，状态保持停用（解停权在厂商）。"""
    state = {
        "cdk": {"AAAA-BBBB-CCCC-DDDD": {"tier_months": 0, "points": 3000, "status": "unused"}},
        "ent": {1: {"points_balance": 0, "points_grace_until": None, "status": "suspended"}},
        "ledger": [], "users": {},
    }
    _patch(monkeypatch, state)
    r = await points.redeem_cdk("AAAA-BBBB-CCCC-DDDD", 1)
    assert r["ok"] and state["ent"][1]["status"] == "suspended" and state["ent"][1]["points_balance"] == 3000


async def test_recharge_offsets_debt_and_clears_grace(monkeypatch):
    past = datetime.now(UTC) - timedelta(hours=1)
    state = {"cdk": {}, "ent": {1: {"points_balance": -900, "points_grace_until": past}}, "ledger": [], "users": {}}
    _patch(monkeypatch, state)
    r = await points.recharge(1, 5000)                      # -900 + 5000 = 4100
    assert r["balance"] == 4100
    assert state["ent"][1]["points_grace_until"] is None    # 转正清缓冲(欠账已抵)


async def test_points_state_ok_grace_block(monkeypatch):
    future = datetime.now(UTC) + timedelta(hours=2)
    past = datetime.now(UTC) - timedelta(hours=1)
    # 余额正 → ok
    _patch(monkeypatch, {"cdk": {}, "ent": {1: {"points_balance": 100, "points_grace_until": None}}, "ledger": [], "users": {}})
    assert (await points.points_state(1))["ok"] is True
    # 余额≤0 但缓冲内 → ok(缓冲中)
    _patch(monkeypatch, {"cdk": {}, "ent": {1: {"points_balance": -50, "points_grace_until": future}}, "ledger": [], "users": {}})
    st = await points.points_state(1)
    assert st["ok"] is True and st["in_grace"] is True
    # 余额≤0 且缓冲过点 → 硬停
    _patch(monkeypatch, {"cdk": {}, "ent": {1: {"points_balance": -50, "points_grace_until": past}}, "ledger": [], "users": {}})
    assert (await points.points_state(1))["ok"] is False


async def test_operator_state_failopen(monkeypatch):
    assert (await points.operator_state(""))["ok"] is True   # 无 operator(系统)→放行
    past = datetime.now(UTC) - timedelta(hours=1)
    # operator→企业1·余额正 → 放行
    _patch(monkeypatch, {"cdk": {}, "ent": {1: {"points_balance": 100, "points_grace_until": None}}, "ledger": [], "users": {"ou_x": 1}})
    assert (await points.operator_state("ou_x"))["ok"] is True
    # 余额≤0·缓冲过 → 停
    _patch(monkeypatch, {"cdk": {}, "ent": {1: {"points_balance": -5, "points_grace_until": past}}, "ledger": [], "users": {"ou_x": 1}})
    assert (await points.operator_state("ou_x"))["ok"] is False
    # operator 查不到企业 → 放行(fail-open)
    _patch(monkeypatch, {"cdk": {}, "ent": {}, "ledger": [], "users": {}})
    assert (await points.operator_state("ou_unknown"))["ok"] is True

# ── 计费只按积分：存量旧时长码不兑、不烧（原「送分默认关·只延时长」两条锁随时长码取消改写）──
async def test_旧时长码_不兑不烧_提示换积分码(monkeypatch):
    """旧码（tier_months>0）里没有积分可给，兑了只会白烧——拒兑、码保持 unused、余额与账本都不动。"""
    state = {
        "cdk": {"AAAA-BBBB-CCCC-DDDD": {"tier_months": 12, "points": 10000, "status": "unused"}},
        "ent": {1: {"points_balance": 0, "points_grace_until": None, "status": "pending"}},
        "ledger": [], "users": {},
    }
    _patch(monkeypatch, state)
    r = await points.redeem_cdk("AAAA-BBBB-CCCC-DDDD", 1)
    assert "error" in r and r.get("legacy_time_code") is True and "积分码" in r["error"]
    assert state["cdk"]["AAAA-BBBB-CCCC-DDDD"]["status"] == "unused"
    assert state["ent"][1] == {"points_balance": 0, "points_grace_until": None, "status": "pending"}
    assert state["ledger"] == []
