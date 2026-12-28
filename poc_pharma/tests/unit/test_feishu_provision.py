"""飞书开箱自动化测试：应用规格/凭证校验/存取热生效/onboarding 飞书阶段/验签热加载。

钉死的契约：
  1. 权限清单**永不含 contact**（决策5 铁律——RBAC 绝不调通讯录 API）。
  2. 凭证必须真校验（换 tenant_access_token）通过才存；没校验过的绝不存。
  3. FF_FEISHU_ONBOARD 默认关 → onboarding 行为与 完全一致（向后兼容）。
  4. 开关开 + 未配飞书 → start 进 feishu_setup；注册完成 → feishu_config；
     凭证保存成功 → 自动继续原有知识库检索主流程。
  5. webhook 验签 token 运行时只增不删；路由热加载 env 来源恒在。
"""
from __future__ import annotations

import json

import pytest

from poc_pharma.shared import feishu_provision as fp
from poc_pharma.shared import onboarding, webauth


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict = {}
        self.h: dict = {}

    async def set(self, k, v, ex=None):
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)

    async def hset(self, key, field, value):
        self.h.setdefault(key, {})[field] = value

    async def hgetall(self, key):
        return dict(self.h.get(key, {}))

    async def publish(self, channel, msg):
        self.published = getattr(self, "published", [])
        self.published.append((channel, msg))
        return 1


@pytest.fixture
def fake_redis(monkeypatch):
    fr = _FakeRedis()

    async def _gr():
        return fr

    monkeypatch.setattr(webauth, "_get_redis", _gr)   # onboarding 用
    monkeypatch.setattr(fp, "_get_redis", _gr)        # feishu_provision 用
    return fr


# ---------------- 1. 应用规格 ----------------

def test_specs_七个应用_权限JSON合法():
    specs = fp.app_specs()
    # 第 7 位 Argus（安全值守）
    assert {s["role"] for s in specs} == {"orchestrator", "sales", "client", "cockpit", "concierge", "secretary", "argus"}
    for s in specs:
        data = json.loads(s["permission_json"])
        assert isinstance(data["scopes"]["tenant"], list) and data["scopes"]["tenant"]
        # M2：无隧道时 webhook 为空占位（绝不给厂商域名），配了才是 https
        assert s["webhook_url"] == "" or s["webhook_url"].startswith("https://")


def test_铁律_权限永不含contact():
    # 决策5：第2层权限判定绝不调飞书通讯录——权限清单里出现 contact 即违规
    for s in fp.app_specs():
        for scope in s["scopes"]:
            assert "contact" not in scope.lower(), f"{s['role']} 的权限含 contact：{scope}"


def test_webhook_url_优先级(monkeypatch):
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://kehu.example.com/webhook")
    assert fp.webhook_url() == "https://kehu.example.com/webhook"
    monkeypatch.delenv("FEISHU_WEBHOOK_URL")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://app.kehu.cn/")
    assert fp.webhook_url() == "https://app.kehu.cn/webhook"
    monkeypatch.delenv("PUBLIC_BASE_URL")
    # M2：无任何配置 → 空占位，**绝不回落厂商中央域名**让客户误填
    assert fp.webhook_url() == ""


# ---------------- 2. 凭证校验 ----------------

async def test_validate_格式不对_不出网():
    ok, err = await fp.validate_credentials("notcli", "x" * 20)
    assert not ok and "cli_" in err
    ok, err = await fp.validate_credentials("cli_abc123", "short")
    assert not ok


async def test_validate_真调飞书_ok与拒绝(monkeypatch):
    class _Resp:
        def __init__(self, data):
            self._d = data

        def json(self):
            return self._d

    class _Client:
        def __init__(self, data):
            self._d = data

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            return _Resp(self._d)

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: _Client({"code": 0, "tenant_access_token": "t-xyz"}))
    ok, err = await fp.validate_credentials("cli_abc123", "s" * 32)
    assert ok and err == ""
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: _Client({"code": 10003, "msg": "invalid app_secret"}))
    ok, err = await fp.validate_credentials("cli_abc123", "s" * 32)
    assert not ok and "10003" in err


# ---------------- 3. 存取 + 热生效通知 ----------------

async def test_save_load_roundtrip(fake_redis):
    assert await fp.save_credentials("sales", "cli_a1", "sec" * 8, "vt1")
    assert not await fp.save_credentials("hacker", "cli_b2", "sec" * 8)   # 未知 role 拒绝
    creds = await fp.load_all()
    assert creds == {"sales": {"app_id": "cli_a1", "app_secret": "sec" * 8, "verify_token": "vt1"}}
    assert await fp.configured_roles() == {"sales"}


async def test_notify_change_调回调(fake_redis):
    hit = {"n": 0}

    async def _cb():
        hit["n"] += 1

    fp.on_change(_cb)
    try:
        await fp.notify_change()
        assert hit["n"] == 1
        # 容器化：还要跨进程 Redis 广播（常态Agent 容器存凭证→main 经此收到热刷）
        assert (fp._CHANGE_CHANNEL, "1") in getattr(fake_redis, "published", [])
    finally:
        fp._listeners.remove(_cb)


# ---------------- 4. webhook 验签 token 热加载 ----------------

def test_webhook_runtime_tokens_只增不删(monkeypatch):
    from poc_pharma.feishu.webhook import FeishuWebhook
    monkeypatch.setenv("APP_ENV", "prod")
    wh = FeishuWebhook(verification_token="envtok")
    assert wh.token_ok({"token": "envtok"})
    assert not wh.token_ok({"token": "newtok"})
    wh.add_runtime_tokens({"newtok", "", "  "})
    assert wh.token_ok({"token": "newtok"})
    assert wh.token_ok({"token": "envtok"})     # env 的恒有效


# ---------------- 5. onboarding 飞书阶段 ----------------

def _mock_kb(monkeypatch, sources: list[str]):
    import poc_pharma.shared.knowledge_base as kb

    async def _ensure():
        return None

    async def _list(scope):
        return [{"source_name": n, "chunk_count": 3} for n in sources] if scope == "internal" else []

    monkeypatch.setattr(kb, "ensure_kb_schema", _ensure)
    monkeypatch.setattr(kb, "list_sources", _list)


async def test_显式关_行为与一致(fake_redis, monkeypatch):
    # 代码默认已改「开」——本测锁的是显式关掉时回旧行为
    monkeypatch.setenv("FF_FEISHU_ONBOARD", "0")
    _mock_kb(monkeypatch, ["a.pdf"])
    await onboarding.start(7)
    st = await onboarding.state(7)
    assert st["state"] == "ready"          # 不插飞书阶段，照旧


async def test_开关开_未配飞书_进feishu_setup(fake_redis, monkeypatch):
    monkeypatch.setenv("FF_FEISHU_ONBOARD", "1")
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    _mock_kb(monkeypatch, ["a.pdf"])
    await onboarding.start(7)
    st = await onboarding.state(7)
    assert st["state"] == "feishu_setup"
    assert "注册" in st["message"] and "飞书" in st["message"]
    # 点「飞书注册完成」→ 配置助手阶段
    r = await onboarding.confirm_feishu_registered(7)
    assert r["state"] == "feishu_config" and "配置助手" in r["message"]
    # 凭证配好 → 继续原有主流程（真扫描知识库）
    await onboarding.feishu_config_done(7)
    st = await onboarding.state(7)
    assert st["state"] == "ready"


async def test_开关开_但已配飞书env_跳过(fake_redis, monkeypatch):
    monkeypatch.setenv("FF_FEISHU_ONBOARD", "1")
    monkeypatch.setenv("FEISHU_APP_ID", "cli_existing")
    _mock_kb(monkeypatch, [])
    await onboarding.start(7)
    st = await onboarding.state(7)
    assert st["state"] == "needs_upload"   # 老部署：直接走知识库流程


async def test_开关开_Redis已有凭证_跳过(fake_redis, monkeypatch):
    monkeypatch.setenv("FF_FEISHU_ONBOARD", "1")
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    await fp.save_credentials("sales", "cli_a1", "sec" * 8)
    _mock_kb(monkeypatch, ["a.pdf"])
    await onboarding.start(7)
    st = await onboarding.state(7)
    assert st["state"] == "ready"          # 配置助手已配过 → 不再打扰


# ── 销账（全清令）：分享失败文案按真实错误码说人话 ──


def test_link_share_reason_所有权错误码不再冤枉scope():
    from poc_pharma.shared.feishu_provision import _link_share_reason
    for code in (1063002, 1063003):
        msg = _link_share_reason(code)
        assert "所有者" in msg and "可管理" in msg, "1063002/1063003=应用非所有者，必须指对路"
        assert "缺 drive 权限" not in msg, "不再拿缺权限当万能借口"
    assert "code=42" in _link_share_reason(42), "其他错误码如实带出"
    assert "code=未知" in _link_share_reason(0)
