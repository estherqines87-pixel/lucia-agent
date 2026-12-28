"""注册/找回 验证码测试：发码(dev 回显)/限频/一次性/错N次作废/过期键。

provider 为空不再是「开发模式」——回显只在 APP_ENV=dev 且 VERIFY_CODE_DEV_ECHO=1；本文件的回显用例显式开这两个 env，未
配通道即拒的用例见 test_v1102_doors_u1。Redis mock 掉，纯逻辑离线跑。价格红线正交：只验账号归属，不碰价格。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import verify_code


class _FakeRedis:
    def __init__(self):
        self.kv: dict = {}

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)

    async def delete(self, k):
        self.kv.pop(k, None)

    async def incr(self, k):
        n = int(self.kv.get(k, 0)) + 1
        self.kv[k] = n
        return n

    async def expire(self, k, ttl):
        return True


@pytest.fixture
def fake_redis(monkeypatch):
    fr = _FakeRedis()

    async def _gr():
        return fr

    monkeypatch.setattr(verify_code, "_get_redis", _gr)
    monkeypatch.delenv("VERIFY_CODE_PROVIDER", raising=False)  # 没配通道
    monkeypatch.setenv("APP_ENV", "dev")                        # dev 回显=两个条件都要有（T-01）
    monkeypatch.setenv("VERIFY_CODE_DEV_ECHO", "1")
    return fr


async def test_issue_dev_returns_code(fake_redis):
    r = await verify_code.issue_code("13800138000", "register")
    assert r["ok"] and r.get("dev") is True
    assert len(r["dev_code"]) == 6 and r["dev_code"].isdigit()
    assert r["channel"] == "phone"
    # 库里只有哈希，没有明文码
    stored = fake_redis.kv["vcode:register:13800138000"]
    assert stored != r["dev_code"] and len(stored) == 64


async def test_issue_invalid_account(fake_redis):
    assert "error" in await verify_code.issue_code("notvalid")


async def test_cooldown(fake_redis):
    assert (await verify_code.issue_code("a@b.com"))["ok"]
    assert "error" in await verify_code.issue_code("a@b.com")     # 60s 限频


async def test_check_correct_is_one_time(fake_redis):
    code = (await verify_code.issue_code("a@b.com"))["dev_code"]
    assert await verify_code.check_code("a@b.com", code) is True
    assert await verify_code.check_code("a@b.com", code) is False  # 一次性，已作废


async def test_check_wrong_then_maxattempts_invalidates(fake_redis):
    code = (await verify_code.issue_code("a@b.com"))["dev_code"]
    wrong = "999999" if code != "999999" else "888888"
    for _ in range(verify_code._MAX_ATTEMPTS):
        assert await verify_code.check_code("a@b.com", wrong) is False
    # 连错 N 次后真码也作废（防爆破）
    assert await verify_code.check_code("a@b.com", code) is False


async def test_check_empty_or_expired(fake_redis):
    assert await verify_code.check_code("a@b.com", "123456") is False  # 没发过
    assert await verify_code.check_code("", "123456") is False


async def test_purposes_isolated(fake_redis):
    reg = (await verify_code.issue_code("a@b.com", "register"))["dev_code"]
    rst = (await verify_code.issue_code("a@b.com", "reset"))["dev_code"]
    # 注册码不能用于找回（键按 purpose 隔离）
    assert await verify_code.check_code("a@b.com", reg, "reset") is False
    assert await verify_code.check_code("a@b.com", rst, "reset") is True


def test_tencent_sms_missing_creds_returns_false(monkeypatch):
    """腾讯短信凭证未配齐 → False（退开发日志），绝不静默吞、不抛。"""
    for k in ("TENCENT_SMS_SECRET_ID", "TENCENT_SMS_SECRET_KEY", "TENCENT_SMS_SDK_APP_ID",
              "TENCENT_SMS_SIGN_NAME", "TENCENT_SMS_TEMPLATE_ID"):
        monkeypatch.delenv(k, raising=False)
    assert verify_code._send_sms_tencent("13800138000", "123456", "register") is False


def test_tencent_sms_success_signs_and_sends(monkeypatch):
    """凭证齐 + 腾讯返回 SendStatusSet=Ok → True；校验请求带 TC3 Authorization 头。"""
    import json

    monkeypatch.setenv("TENCENT_SMS_SECRET_ID", "AKIDxxxx")
    monkeypatch.setenv("TENCENT_SMS_SECRET_KEY", "seckeyxxxx")
    monkeypatch.setenv("TENCENT_SMS_SDK_APP_ID", "1400000000")
    monkeypatch.setenv("TENCENT_SMS_SIGN_NAME", "Lucia")
    monkeypatch.setenv("TENCENT_SMS_TEMPLATE_ID", "2000000")

    captured: dict = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"Response": {
                "SendStatusSet": [{"Code": "Ok", "Message": "send success"}],
                "RequestId": "abc"}}).encode()

    def _fake_urlopen(req, timeout=None):
        captured["auth"] = req.headers.get("Authorization")
        captured["action"] = req.headers.get("X-tc-action")
        captured["body"] = req.data.decode()
        return _Resp()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    ok = verify_code._send_sms_tencent("13800138000", "654321", "register")
    assert ok is True
    assert captured["auth"].startswith("TC3-HMAC-SHA256 Credential=AKIDxxxx/")
    assert "+8613800138000" in captured["body"]        # 自动补 +86 区号
    assert "654321" in captured["body"]                # 验证码进模板参数
