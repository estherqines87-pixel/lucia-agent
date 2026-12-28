"""在线充值：金额换算 / 档位 / 下单闸 / 五家渠道验签 / 幂等入账 / 金额不符 / 并发三路只入一次 /迟到付款 / 退款先人工 / 对
账 / 客户侧接口 / 迁移三保险。全部用替身（零真网络·零真库）。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


# ═════════════ 公共夹具 ═════════════
def _rsa() -> Any:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _write_priv(tmp: Path, name: str, key: Any) -> str:
    p = tmp / name
    p.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    return str(p)


def _write_pub(tmp: Path, name: str, key: Any) -> str:
    p = tmp / name
    p.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                serialization.PublicFormat.SubjectPublicKeyInfo))
    return str(p)


def _sign(key: Any, msg: bytes) -> str:
    return base64.b64encode(key.sign(msg, padding.PKCS1v15(), hashes.SHA256())).decode()


def _wx_headers(platform: Any, body: bytes, *, ts: int | None = None, serial: str = "PUB_KEY_ID_0001") -> dict[str, str]:
    ts_s, nonce = str(ts if ts is not None else int(time.time())), "nonce123"
    sig = _sign(platform, ts_s.encode() + b"\n" + nonce.encode() + b"\n" + body + b"\n")
    return {"Wechatpay-Timestamp": ts_s, "Wechatpay-Nonce": nonce, "Wechatpay-Signature": sig,
            "Wechatpay-Serial": serial}


def _wx_notify(platform: Any, order_no: str, *, total: int = 10000, state: str = "SUCCESS", mchid: str = "1900000001",
               ev_id: str = "EV-1", event_type: str = "TRANSACTION.SUCCESS", ts: int | None = None) -> tuple[dict, bytes]:
    txn = {"appid": "wxappid000001", "mchid": mchid, "out_trade_no": order_no, "transaction_id": "4200000001",
           "trade_state": state, "amount": {"total": total, "payer_total": total, "currency": "CNY"}}
    nonce, ad = "abcdefabcdef", "transaction"
    ct = AESGCM(b"0123456789abcdef0123456789abcdef").encrypt(nonce.encode(), json.dumps(txn).encode(), ad.encode())
    body = json.dumps({"id": ev_id, "event_type": event_type, "resource_type": "encrypt-resource",
                       "resource": {"algorithm": "AEAD_AES_256_GCM", "ciphertext": base64.b64encode(ct).decode(),
                                    "associated_data": ad, "original_type": "transaction", "nonce": nonce}}).encode()
    return _wx_headers(platform, body, ts=ts), body


# ═════════════ Stripe ═════════════
@pytest.fixture
def stripe_env(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("PAY_STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setenv("PAY_STRIPE_WEBHOOK_SECRET", "whsec_abc")
    return "whsec_abc"


def _stripe_sig(secret: str, body: bytes, ts: int | None = None) -> str:
    t = str(ts if ts is not None else int(time.time()))
    return f"t={t},v1=" + hmac.new(secret.encode(), t.encode() + b"." + body, hashlib.sha256).hexdigest()


def _stripe_event(order_no: str, *, typ: str = "checkout.session.completed", status: str = "paid", amount: int = 1499,
                  cur: str = "usd", ev: str = "evt_1", pi: str = "pi_1") -> bytes:
    return json.dumps({"id": ev, "type": typ, "data": {"object": {
        "id": "cs_test_1", "client_reference_id": order_no, "metadata": {"order_no": order_no},
        "amount_total": amount, "currency": cur, "payment_status": status, "payment_intent": pi,
        "status": "complete"}}}).encode()


_PP_HDR = {"PAYPAL-AUTH-ALGO": "SHA256withRSA", "PAYPAL-CERT-URL": "https://api.paypal.com/cert",
           "PAYPAL-TRANSMISSION-ID": "t1", "PAYPAL-TRANSMISSION-SIG": "sig", "PAYPAL-TRANSMISSION-TIME": "now"}


def _pp_handler(order_no: str, *, verify: str = "SUCCESS", value: str = "14.99", calls: list | None = None) -> Any:
    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if calls is not None:
            calls.append((req.method, p))
        if p == "/v1/oauth2/token":
            return httpx.Response(200, json={"access_token": "A", "expires_in": 3600})
        if p == "/v1/notifications/verify-webhook-signature":
            assert json.loads(req.content)["webhook_id"] == "WH-1"
            return httpx.Response(200, json={"verification_status": verify})
        if p.endswith("/capture"):
            assert req.headers["PayPal-Request-Id"] == f"cap-{order_no}"
            return httpx.Response(201, json={"id": "PO-1", "status": "COMPLETED", "purchase_units": [{
                "reference_id": order_no, "custom_id": order_no, "payments": {"captures": [{
                    "id": "CAP-1", "status": "COMPLETED", "amount": {"currency_code": "USD", "value": value}}]}}]})
        if p.startswith("/v2/checkout/orders/"):
            return httpx.Response(200, json={"id": "PO-1", "status": "APPROVED"})
        raise AssertionError(p)
    return handler


# ═════════════ Billplz ═════════════
@pytest.fixture
def bz(monkeypatch: pytest.MonkeyPatch) -> str:
    for k, v in (("PAY_BILLPLZ_API_KEY", "k"), ("PAY_BILLPLZ_COLLECTION_ID", "col"), ("PAY_BILLPLZ_XSIGN_KEY", "xs"),
                 ("PAY_BILLPLZ_EMAIL", "billing@example.test")):
        monkeypatch.setenv(k, v)
    return "xs"


# ═════════════ 客户侧接口（私有化经中央 / 托管直接调） ═════════════
async def test_客户侧接口_私有化经中央转_只发档位编号与渠道(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import commerce_api
    from poc_pharma.shared import commerce_client as cc
    sent: list = []

    async def fake_call(method: str, path: str, **kw: Any) -> tuple[int, Any]:
        sent.append((method, path, kw.get("json")))
        if path == "/pay/orders" and method == "POST":
            return 200, {"ok": True, "order_no": "LP20261115ABCDEFGHJK"}
        return 200, {"enabled": True, "channels": [], "packages": []}
    monkeypatch.setattr(cc, "relays", lambda: True)
    monkeypatch.setattr(cc, "call", fake_call)
    user = {"enterprise_id": 5, "user_id": 7, "role": "boss", "account": "13800000000"}
    body = commerce_api.PayOrderBody(package_id="cny100", channel="wechat", currency="CNY", amount_minor=1)  # type: ignore[call-arg]
    r = await commerce_api.pay_create(body, user)
    assert r["ok"]
    j = sent[0][2]
    # D5（C7）：多带公司所在国家 / 地区代码（本机存的·没设就是空串），中央按它只许当地货币
    assert set(j) == {"package_id", "channel", "currency", "op", "region"} and "13800000000" not in json.dumps(j)


async def test_客户侧接口_中央没这组路由_显示即将开放(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import commerce_api
    from poc_pharma.shared import commerce_client as cc

    async def c404(*a: Any, **k: Any) -> tuple[int, Any]:
        return 404, None

    async def c0(*a: Any, **k: Any) -> tuple[int, Any]:
        return 0, None
    monkeypatch.setattr(cc, "relays", lambda: True)
    monkeypatch.setattr(cc, "call", c404)
    user = {"enterprise_id": 5, "user_id": 7, "role": "boss"}
    assert (await commerce_api.pay_channels(user))["enabled"] is False
    monkeypatch.setattr(cc, "call", c0)
    with pytest.raises(HTTPException) as ei:
        await commerce_api.pay_channels(user)
    assert ei.value.status_code == 503      # 连不上 ≠ 「没有渠道」


def test_客户侧接口只给老板() -> None:
    src = (PKG / "commerce_api.py").read_text(encoding="utf-8")
    assert src.count("Depends(_boss_only)") >= 4 and "current_user)" not in src


# ═════════════ 真库实现：入账在一个事务里、顺序对、重复回调早退 ═════════════
class _ScriptConn:
    """记录每条 SQL 是否在事务里；按 SQL 片段回预设结果（只验 PgStore 的执行顺序与事务边界）。"""

    def __init__(self, order: dict | None, ent: dict | None, ev_new: bool = True) -> None:
        self.log: list[tuple[bool, str]] = []
        self.depth = 0
        self.order, self.ent, self.ev_new = order, ent, ev_new

    def transaction(self) -> Any:
        conn = self

        class _T:
            async def __aenter__(self) -> None:
                conn.depth += 1

            async def __aexit__(self, *a: Any) -> bool:
                conn.depth -= 1
                return False
        return _T()

    def _rec(self, sql: str) -> None:
        self.log.append((self.depth > 0, " ".join(sql.split())))

    async def execute(self, sql: str, *a: Any) -> str:
        self._rec(sql)
        return "UPDATE 1"

    async def fetchval(self, sql: str, *a: Any) -> Any:
        self._rec(sql)
        if sql.startswith("INSERT INTO pay_events"):
            return 1 if self.ev_new else None
        return None

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        self._rec(sql)
        if "FROM pay_orders" in sql:
            return self.order
        if "FROM enterprises" in sql:
            return self.ent
        return None


# ═════════════ 界面文案三语 ═════════════
def _keys(name: str) -> set[str]:
    import re as _re
    out: set[str] = set()
    for m in _re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (ROOT / "frontend" / "src" / name).read_text(encoding="utf-8")):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out
