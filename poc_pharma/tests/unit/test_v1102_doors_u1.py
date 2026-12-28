# ruff: noqa: N802
"""T-01 匿名重置任意账号密码：出厂与中央 VERIFY_CODE_PROVIDER 都为空 → 原「开发模式」把码回显 → reset-password 改老板 /
     厂商密码。现在：没配真实通道 → send-code 回「验证码渠道未配置，请联系管理员」且**不生成码**；回显只在 APP_ENV=dev
     且VERIFY_CODE_DEV_ECHO=1（端点侧再剥一次）；码只存 HMAC 哈希、一次性、10 分钟、连错 5 次作废；发送失败删码；reset
     成功作废该账号全部会话 + 本人安全提示 + 飞书/企微私信。T-63 send-code 限流：按 IP / 按账号 / 全局三只小时桶（
     Redis·带 TTL），超限 429 同一句话；reset-password 另有 IP 桶。T-07 审批「同句 ≥0.9」可换数字套用：改「结构等价」—
     —金额 / 数量 / 百分比 / 日期 / 引号内名字 / 编号 / 风控命中词逐一全等才看其余文本 ≥0.9；标点与空格差异仍核销。代
     码里只留扩展点注释。T-66 Valkey maxmemory：客户编排与更新器片段一字不差（400mb / volatile-lru）；中央编排留
     CENTRAL_KV_ARGS 旋钮，默认渲染逐字节不变（锁 test_v1025_central_kv_switch 仍绿）；central_kv_lib.expect 只容忍
     maxmemory 两对参数。全程不连库：Redis 用内存假库，DB 调用全桩。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from poc_pharma import dashboard_api
from poc_pharma.shared import account_security as acs
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import verify_code, webauth
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
ACC = "13800138000"


# ══════════════ 夹具 ══════════════
@pytest.fixture
def fr(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    r = FakeRedis()

    async def _gr():
        return r
    monkeypatch.setattr(webauth, "_get_redis", _gr)
    monkeypatch.setattr(verify_code, "_get_redis", _gr)
    return r


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    """出厂口径：没配通道、APP_ENV=prod、没开回显；不让宿主 .env 的通道配置泄进来。"""
    for k in ("VERIFY_CODE_PROVIDER", "VERIFY_CODE_DEV_ECHO", "SMTP_HOST", "VCODE_HMAC_KEY", "CONVO_ENC_KEY",
              *verify_code._TENCENT_ENV):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.delenv("FF_VERIFY_CODE", raising=False)


@pytest.fixture
def app() -> FastAPI:
    a = FastAPI()
    a.include_router(dashboard_api.router)
    return a


async def _post(app: FastAPI, path: str, body: dict, ip: str = "") -> object:
    headers = {"cf-connecting-ip": ip} if ip else {}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        return await ac.post(path, json=body, headers=headers)


def _real_channel(monkeypatch: pytest.MonkeyPatch) -> dict:
    """配好邮件通道、把真正发信桩掉（记下发出去的码）。"""
    sent: dict = {}
    monkeypatch.setenv("VERIFY_CODE_PROVIDER", "email")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")

    def _fake_email(account: str, code: str, purpose: str) -> bool:
        sent["account"], sent["code"], sent["purpose"] = account, code, purpose
        return sent.get("_ok", True)
    monkeypatch.setattr(verify_code, "_send_email", _fake_email)
    return sent


# ══════════════ T-01 ══════════════
async def test_t01_出厂未配通道_发码直接拒_不生成码_不回显(app, fr):
    r = await _post(app, "/api/auth/send-code", {"account": ACC, "purpose": "reset"})
    assert r.status_code == 400 and r.json()["detail"] == verify_code.MSG_NOT_CONFIGURED
    assert not [k for k in fr.kv if k.startswith("vcode:")], "fail-closed：一个码都不生成、冷却桶也不碰"
    assert "dev_code" not in r.text
    # 发码层自己也拒（不只靠端点）
    assert (await verify_code.issue_code(ACC, "reset")) == {"error": verify_code.MSG_NOT_CONFIGURED}


@pytest.mark.parametrize("env", [
    {"APP_ENV": "prod", "VERIFY_CODE_DEV_ECHO": "1"},   # 只开回显开关、不是 dev
    {"APP_ENV": "dev"},                                  # 只是 dev、没开回显开关
    {"APP_ENV": "dev", "VERIFY_CODE_DEV_ECHO": "0"},
    {"APP_ENV": "DEV ", "VERIFY_CODE_DEV_ECHO": "yes"},
])
async def test_t01_回显两个条件缺一不可(app, fr, monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert verify_code.dev_echo() is False
    r = await _post(app, "/api/auth/send-code", {"account": ACC, "purpose": "reset"})
    assert r.status_code == 400 and r.json()["detail"] == verify_code.MSG_NOT_CONFIGURED


async def test_t01_dev双条件_才回显_库里仍只存哈希(app, fr, monkeypatch):
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("VERIFY_CODE_DEV_ECHO", "1")
    r = await _post(app, "/api/auth/send-code", {"account": ACC, "purpose": "reset"})
    assert r.status_code == 200
    code = r.json()["dev_code"]
    assert len(code) == 6 and code.isdigit() and r.json()["dev"] is True
    stored = fr.kv[f"vcode:reset:{ACC}"]
    assert stored != code and re.fullmatch(r"[0-9a-f]{64}", stored)


@pytest.mark.parametrize("provider", ["aliyun", "email", "tencent", "sms", "EMAIL "])
async def test_t01_通道名写了但凭证没配齐_视同未配置(app, fr, monkeypatch, provider):
    monkeypatch.setenv("VERIFY_CODE_PROVIDER", provider)
    assert verify_code.configured() is False
    r = await _post(app, "/api/auth/send-code", {"account": "a@b.com", "purpose": "register"})
    assert r.status_code == 400 and r.json()["detail"] == verify_code.MSG_NOT_CONFIGURED
    assert not [k for k in fr.kv if k.startswith("vcode:")]


async def test_t01_真通道_发码不回显_哈希落库_十分钟_一次性(app, fr, monkeypatch):
    sent = _real_channel(monkeypatch)
    r = await _post(app, "/api/auth/send-code", {"account": ACC, "purpose": "reset"})
    assert r.status_code == 200 and r.json() == {"ok": True, "channel": "phone"}, "生产面没有 dev / dev_code"
    code = sent["code"]
    assert len(code) == 6 and sent["purpose"] == "reset"
    key = f"vcode:reset:{ACC}"
    assert fr.kv[key] != code and re.fullmatch(r"[0-9a-f]{64}", fr.kv[key]), "库里只有 HMAC 哈希"
    assert verify_code._TTL == 600 and 590 <= await fr.ttl(key) <= 600, "10 分钟过期"
    assert code not in json.dumps(fr.kv), "明文码不落库"
    # 一次性：对一次就作废
    assert await verify_code.check_code(ACC, code, "reset") is True
    assert await verify_code.check_code(ACC, code, "reset") is False
    assert key not in fr.kv


async def test_t01_连错五次作废_恒定时间比对不看形状(fr, monkeypatch):
    _real_channel(monkeypatch)
    sent = _real_channel(monkeypatch)
    assert (await verify_code.issue_code(ACC, "reset"))["ok"]
    code = sent["code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(verify_code._MAX_ATTEMPTS - 1):
        assert await verify_code.check_code(ACC, wrong, "reset") is False
    assert await verify_code.check_code(ACC, "abc", "reset") is False     # 第 5 次：形状不对也算一次
    assert f"vcode:reset:{ACC}" not in fr.kv, "连错 5 次 → 码作废"
    assert await verify_code.check_code(ACC, code, "reset") is False


async def test_t01_发送失败_删码回错(app, fr, monkeypatch):
    sent = _real_channel(monkeypatch)
    sent["_ok"] = False
    r = await _post(app, "/api/auth/send-code", {"account": ACC, "purpose": "reset"})
    assert r.status_code == 400 and r.json()["detail"] == verify_code.MSG_SEND_FAILED
    assert f"vcode:reset:{ACC}" not in fr.kv, "没送到的码不留在库里"


async def test_t01_端点侧再剥一次dev_code(app, fr, monkeypatch):
    """发码层哪怕被改坏回了 dev_code，非 dev 回显的端点也剥掉（双保险）。"""
    _real_channel(monkeypatch)

    async def _leaky(account, purpose="register"):
        return {"ok": True, "channel": "phone", "dev": True, "dev_code": "123456"}
    monkeypatch.setattr(verify_code, "issue_code", _leaky)
    r = await _post(app, "/api/auth/send-code", {"account": ACC, "purpose": "reset"})
    assert r.status_code == 200 and r.json() == {"ok": True, "channel": "phone"}


async def test_t01_重置成功_旧会话全部失效_本人提醒_私信(app, fr, monkeypatch):
    user = {"user_id": 7, "account": ACC, "role": "boss", "name": "老板", "enterprise_id": 1}
    sent = _real_channel(monkeypatch)
    assert (await verify_code.issue_code(ACC, "reset"))["ok"]
    code = sent["code"]
    # 两台设备的旧会话
    tok1 = await webauth.create_session(user)
    tok2 = await webauth.create_session(user, extra={"dh": "d" * 64})
    assert await webauth.get_session(tok1) and await webauth.get_session(tok2)
    await asyncio.sleep(0.01)

    async def _get_user(account):
        return dict(user) if account == ACC else None

    async def _set_pw(account, new):
        return {"ok": True}

    async def _bindings(uid):
        return {"_open_id": "ou_boss"}
    dms: list = []

    async def _dm(bind, text):
        dms.append((bind, text))
        return True
    monkeypatch.setattr(webauth, "get_user", _get_user)
    monkeypatch.setattr(webauth, "set_password", _set_pw)
    monkeypatch.setattr(acs, "bindings", _bindings)
    monkeypatch.setattr(acs, "_dm", _dm)
    r = await _post(app, "/api/auth/reset-password", {"account": ACC, "code": code, "new": "NewPw#2026"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert await webauth.get_session(tok1) is None and await webauth.get_session(tok2) is None, "旧会话全部作废"
    assert fr.kv.get("qk_sess_min:7"), "作废水位已写（与「全部退出」同款）"
    notes = await acs.list_notices(7)
    assert notes and notes[0]["kind"] == "password_reset" and "找回密码" in notes[0]["text"]
    for _ in range(3):
        await asyncio.sleep(0)
    assert dms and dms[0][0] == {"_open_id": "ou_boss"} and "【Lucia 安全提醒】" in dms[0][1]
    # 同一个码第二次不能再用
    r2 = await _post(app, "/api/auth/reset-password", {"account": ACC, "code": code, "new": "NewPw#2027"})
    assert r2.status_code == 400


async def test_t01_重置后续处理出错不影响重置本身(app, fr, monkeypatch):
    sent = _real_channel(monkeypatch)
    assert (await verify_code.issue_code(ACC, "reset"))["ok"]

    async def _boom(account):
        raise RuntimeError("db down")

    async def _set_pw(account, new):
        return {"ok": True}
    monkeypatch.setattr(webauth, "get_user", _boom)
    monkeypatch.setattr(webauth, "set_password", _set_pw)
    r = await _post(app, "/api/auth/reset-password", {"account": ACC, "code": sent["code"], "new": "NewPw#2026"})
    assert r.status_code == 200


def test_t01_源码锁_provider为空不再是开发模式():
    src = (PKG / "shared/verify_code.py").read_text(encoding="utf-8")
    assert "def _dev()" not in src and 'VERIFY_CODE_DEV_ECHO' in src and '"APP_ENV", "prod"' in src
    assert "hmac.compare_digest(" in src and "_digest(" in src
    api = (PKG / "dashboard_api.py").read_text(encoding="utf-8")
    body = api.split("async def send_code(")[1].split("\n@router")[0]
    assert "verify_code.configured()" in body and 'r.pop("dev_code", None)' in body
    rst = api.split("async def reset_password(")[1].split("\n@router")[0]
    assert "_after_password_reset(account)" in rst
    assert "revoke_all(uid)" in api.split("async def _after_password_reset(")[1].split("\n@router")[0]
    # 三语：后端回给界面的固定句都进了英 / 马词典
    for f in ("frontend/src/i18n_en.ts", "frontend/src/i18n_ms.ts"):
        t = (ROOT / f).read_text(encoding="utf-8")
        for s in (verify_code.MSG_NOT_CONFIGURED, verify_code.MSG_SEND_FAILED, verify_code.MSG_TOO_MANY,
                  "尝试太频繁，请稍后再试", "您的账户密码刚刚通过「找回密码」重置",
                  "所有设备已退出登录，请用新密码重新登录", "如果不是您本人操作，请立即联系管理员"):
            assert f'"{s}":' in t, (f, s)


# ══════════════ T-63 ══════════════
async def test_t63_同账号小时桶_超限429_同一句话不泄露账号(app, fr, monkeypatch):
    _real_channel(monkeypatch)
    n = dashboard_api._VCODE_ACCT_PER_HOUR
    codes = []
    for i in range(n):
        r = await _post(app, "/api/auth/send-code", {"account": ACC, "purpose": "reset"}, ip="1.2.3.4")
        codes.append(r.status_code)
    assert codes[0] == 200 and all(c == 400 for c in codes[1:]), "60s 冷却仍在（桶照数）"
    r = await _post(app, "/api/auth/send-code", {"account": ACC, "purpose": "reset"}, ip="1.2.3.4")
    assert r.status_code == 429 and r.json()["detail"] == verify_code.MSG_TOO_MANY
    # 不存在的账号撞到桶顶也是同一句话
    for _ in range(n):
        await _post(app, "/api/auth/send-code", {"account": "nobody@x.com", "purpose": "reset"}, ip="5.6.7.8")
    r2 = await _post(app, "/api/auth/send-code", {"account": "nobody@x.com", "purpose": "reset"}, ip="5.6.7.8")
    assert r2.status_code == 429 and r2.json()["detail"] == verify_code.MSG_TOO_MANY
    assert 0 < await fr.ttl(f"vcode:rl:acct:reset:{ACC}") <= 3600, "桶带 TTL"


async def test_t63_同IP跨账号小时桶_别的IP不受影响(app, fr, monkeypatch):
    _real_channel(monkeypatch)
    n = dashboard_api._VCODE_IP_PER_HOUR
    for i in range(n):
        r = await _post(app, "/api/auth/send-code", {"account": f"u{i}@x.com", "purpose": "register"}, ip="9.9.9.9")
        assert r.status_code == 200, i
    r = await _post(app, "/api/auth/send-code", {"account": "u-last@x.com", "purpose": "register"}, ip="9.9.9.9")
    assert r.status_code == 429 and r.json()["detail"] == verify_code.MSG_TOO_MANY
    assert 0 < await fr.ttl("vcode:rl:ip:9.9.9.9") <= 3600
    other = await _post(app, "/api/auth/send-code", {"account": "u-last@x.com", "purpose": "register"}, ip="8.8.8.8")
    assert other.status_code == 200, "按 IP 分桶：别的 IP 正常"


async def test_t63_全局小时上限(app, fr, monkeypatch):
    _real_channel(monkeypatch)
    monkeypatch.setattr(dashboard_api, "_VCODE_GLOBAL_PER_HOUR", 3)
    for i in range(3):
        assert (await _post(app, "/api/auth/send-code", {"account": f"g{i}@x.com"}, ip=f"10.0.0.{i}")).status_code == 200
    r = await _post(app, "/api/auth/send-code", {"account": "g9@x.com"}, ip="10.0.0.9")
    assert r.status_code == 429


async def test_t63_reset_password_按IP桶(app, fr, monkeypatch):
    n = dashboard_api._VCODE_RESET_IP_PER_HOUR
    for i in range(n):
        r = await _post(app, "/api/auth/reset-password", {"account": f"v{i}@x.com", "code": "000000", "new": "Pw#123456"},
                        ip="7.7.7.7")
        assert r.status_code == 400
    r = await _post(app, "/api/auth/reset-password", {"account": "v99@x.com", "code": "000000", "new": "Pw#123456"},
                    ip="7.7.7.7")
    assert r.status_code == 429


# ══════════════ T-07 ══════════════
_A = "【改价】把产品 P00001（保温杯）的正常价设为 批发价 ¥32.00，从 2026-11-02 起长期有效"


@pytest.mark.parametrize("a, b", [
    (_A, _A.replace("¥32.00", "¥3.00")),                       # 换金额（原相似 0.991）
    (_A, _A.replace("¥32.00", "¥12.00")),                      # 0.982
    (_A, _A.replace("P00001（保温杯）", "P00002（保温壶）")),      # 换产品（0.964）
    (_A, _A.replace("2026-11-02", "2026-11-03")),               # 换日期
    (_A, _A.replace("长期", "永久")),                            # 换时效词
    ("给华东代理商安排 3 个点的返点，本月执行", "给华东代理商安排 9 个点的返点，本月执行"),   # 返点 3→9（0.968）
    ("给华东代理商安排 3% 的返点，本月执行", "给华东代理商安排 9% 的返点，本月执行"),         # 百分比
    ("给康泰连锁 50 万的合同，返点 3 个点", "给康泰连锁 500 万的合同，返点 3 个点"),          # 50 万→500 万（0.984）
    ("给客户 C123 出 30万 的合同", "给客户 C124 出 30万 的合同"),                            # 换客户编号
    ("给「康泰连锁」出30万的合同", "给「康德连锁」出30万的合同"),                            # 换引号里的客户名（0.935）
    ("给华东代理返点3个点", "给华东代理回扣3个点"),                                           # 换风控命中词
    ("给三十万的合同", "给五十万的合同"),                                                    # 中文数词
    ("给华东代理商安排 3 个点的返点，本月执行", "给华东代理商安排 3 个点的返点，下月执行"),   # 相对时间词
    ("11月2日起 A 产品 ¥32", "11月3日起 A 产品 ¥32"),                                       # 中文日期
])
def test_t07_换关键字段_不是同一句(a, b):
    assert ag._same_sentence(a, b) is False
    assert ag._key_fields(a) != ag._key_fields(b)


@pytest.mark.parametrize("a, b", [
    (_A, _A + "。"),
    (_A, _A.replace("，", ",").replace(" ", "")),              # 标点与空格
    (_A, _A.replace("¥32.00", "¥32")),                          # 同值不同写法
    (_A, _A.replace("（保温杯）", "(保温杯)")),                    # 全角 / 半角括号
    (_A, _A.replace("2026-11-02", "2026/11/2")),                # 日期写法
    ("给华东代理商安排 3 个点的返点，本月执行", "给华东代理商安排3个点的返点，本月执行"),
    ("帮我给康泰连锁出30万的组合方案合同", "帮我给康泰连锁出 30万 的组合方案合同"),         # 既有锁：重敲只差空格
    ("给客户出 ¥80,000 的报价", "给客户出¥80000的报价"),
])
def test_t07_只差标点空格写法_仍是同一句(a, b):
    assert ag._same_sentence(a, b) is True


def test_t07_既有相似不同句仍不核销_措辞改多了也不认():
    assert ag._same_sentence("帮我给康泰连锁出30万的组合方案合同", "给康泰连锁出 30万 组合方案合同") is False
    for a, b in [("给华东代理返点3个点", "给华北代理返点8个点"), ("给张三特批5万额度", "给李四特批50万额度"),
                 ("给客户A出30万的合同", "给客户B出80万的合同"),
                 ("请给华东代理商安排3%的返点，下周执行", "请给华南代理商安排15%的返点，明天执行")]:
        assert ag._same_sentence(a, b) is False
    assert ag._same_sentence("", "x") is False and ag._same_sentence("x", "") is False


class _Conn:
    def __init__(self, rows=None, grace_text=None):
        self.rows, self.grace_text, self.consumed = list(rows or []), grace_text, []

    async def fetch(self, sql, *a):
        return list(self.rows)

    async def fetchrow(self, sql, *a):
        if "SELECT task_text" in sql:
            return {"task_text": self.grace_text} if self.grace_text is not None else None
        if "UPDATE approval_requests SET status='CONSUMED'" in sql:
            self.consumed.append(int(a[0]))
            for r in self.rows:
                if r["ticket_id"] == a[0]:
                    return {**r, "status": "CONSUMED"}
        return None

    async def execute(self, sql, *a):
        return None


def _cm(conn):
    @contextlib.asynccontextmanager
    async def _c():
        yield conn
    return _c


async def test_t07_核销链_换数字不核销_标点差异核销(fr, monkeypatch):
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "_schema_ready", True)
    row = {"ticket_id": 3, "task_text": _A, "status": "APPROVED", "chat_id": "oc_1", "agent": "client"}
    conn = _Conn(rows=[row])
    monkeypatch.setattr(ag, "get_connection", _cm(conn))
    assert await ag.consume_approved("oc_1", _A.replace("¥32.00", "¥3.00")) is None
    assert await ag.consume_approved("oc_1", _A.replace("P00001（保温杯）", "P00002（保温壶）")) is None
    assert conn.consumed == []
    got = await ag.consume_approved("oc_1", _A.replace("，", ", ") + "。")
    assert got and got["ticket_id"] == 3 and conn.consumed == [3]
    assert fr.kv.get("approval:grace:oc_1") == "3"


async def test_t07_放行窗_换数字不放_同句才放(fr, monkeypatch):
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "_schema_ready", True)
    await fr.set("approval:grace:oc_1", "7", ex=600)
    conn = _Conn(rows=[], grace_text=_A)
    monkeypatch.setattr(ag, "get_connection", _cm(conn))
    assert await ag.grace_matches("oc_1", _A.replace("¥32.00", "¥3.00")) is False
    assert await ag.grace_matches("oc_1", _A.replace("2026-11-02", "2026-11-03")) is False
    assert await ag.consume_approved("oc_1", _A.replace("¥32.00", "¥3.00")) is None, "窗开着但换了数字 → 走 DB → 没批 → 拦"
    assert await ag.grace_matches("oc_1", _A + "。") is True
    assert await ag.consume_approved("oc_1", _A.replace(" ", "")) == {"ticket_id": 7, "grace": True, "task_text": _A}, \
        "放行窗命中带回单子原文（S5 复查 11-05：派工只派原文）"


# ══════════════ T-66 ══════════════
def _mb(v: str) -> int:
    m = re.fullmatch(r"(\d+)(mb|gb)", v)
    assert m, v
    return int(m.group(1)) * (1024 if m.group(2) == "gb" else 1)


def _compose_ok() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0
