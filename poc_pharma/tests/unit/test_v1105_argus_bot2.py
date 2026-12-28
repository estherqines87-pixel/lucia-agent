# ruff: noqa: N802
"""测试数据只在这里构造，不调真飞书。"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import argus_bot
from poc_pharma.tests.unit.argus_fakes import FakeConn, FakeRedis, patch_db, patch_redis

ROOT = Path(__file__).resolve().parents[3]
AID = "cli_argus0000000test"
VT = "argus-verify-token-01"
EK = "argus-encrypt-key-0001"
BOSS = {"user_id": 1, "role": "boss", "enterprise_id": 1, "name": "王总", "union_id": "on_boss"}


@pytest.fixture
def fr(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.setenv(argus_bot.APP_ID_ENV, AID)
    monkeypatch.setenv(argus_bot.APP_SECRET_ENV, "s" * 24)
    monkeypatch.setenv(argus_bot.VERIFY_TOKEN_ENV, VT)
    monkeypatch.setenv(argus_bot.ENCRYPT_KEY_ENV, EK)
    argus_bot.reset_cache()
    argus_bot._seen_mem.clear()
    argus_bot._rl_mem.clear()
    return patch_redis(monkeypatch)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []

    async def _rich(fc: Any, rid: str, rtype: str, text: str) -> bool:
        out.append((rid, rtype, text))
        return True

    async def _cli() -> object:
        return object()
    import poc_pharma.feishu.group_post as gp
    monkeypatch.setattr(gp, "_send_rich", _rich)
    monkeypatch.setattr(argus_bot, "_client", _cli)
    return out


def _msg(chat_type: str, text: str, mentions: list | None = None, mid: str = "om_1") -> dict:
    return {"chat_id": "oc_attacker" if chat_type == "p2p" else "oc_group", "chat_type": chat_type,
            "message_type": "text", "content": json.dumps({"text": text}), "mentions": mentions or [], "message_id": mid}


def _boss_is(monkeypatch: pytest.MonkeyPatch, who: dict | None = BOSS) -> None:
    async def _b(uni: str, oid: str) -> Any:
        return dict(who) if who and uni == who.get("union_id") else None
    monkeypatch.setattr(argus_bot, "boss_user", _b)


def _asks(monkeypatch: pytest.MonkeyPatch, answer: str = "一切正常") -> list[tuple[str, bool]]:
    got: list[tuple[str, bool]] = []

    async def _ask(q: str, *, user: dict, channel: str) -> dict:
        got.append((q, argus_bot.feishu_signed()))
        return {"answer": answer, "cards": []}
    import poc_pharma.agents.argus.agent as aa
    monkeypatch.setattr(aa, "ask", _ask)
    return got


# ══════════ Y2：token 必须是 Argus 自己的 ══════════
async def test_事件token必须是Argus自己的_别的应用的token不能背书(fr: FakeRedis) -> None:
    good = {"header": {"app_id": AID, "token": VT}}
    assert await argus_bot.event_token_ok(good)
    assert not await argus_bot.event_token_ok({"header": {"app_id": AID, "token": "nova-token"}})
    assert not await argus_bot.event_token_ok({"header": {"app_id": AID, "token": "老板令牌"}})   # 非 ASCII 不抛
    assert not await argus_bot.event_token_ok({"header": {"app_id": AID}})


async def test_没配Argus自己的token_一律不认它的事件(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(argus_bot.VERIFY_TOKEN_ENV, "")
    argus_bot.reset_cache()

    async def _la() -> dict:
        return {}
    from poc_pharma.shared import feishu_provision as fp
    monkeypatch.setattr(fp, "load_all", _la)
    assert not await argus_bot.event_token_ok({"header": {"app_id": AID, "token": ""}})
    assert not await argus_bot.event_token_ok({"header": {"app_id": AID, "token": VT}})


async def test_配置助手存的token与EncryptKey也认(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in (argus_bot.VERIFY_TOKEN_ENV, argus_bot.ENCRYPT_KEY_ENV, argus_bot.APP_ID_ENV, argus_bot.APP_SECRET_ENV):
        monkeypatch.setenv(k, "")
    argus_bot.reset_cache()

    async def _la() -> dict:
        return {"argus": {"app_id": AID, "app_secret": "x" * 20, "verify_token": "stored-vt", "encrypt_key": "stored-ek"}}
    from poc_pharma.shared import feishu_provision as fp
    monkeypatch.setattr(fp, "load_all", _la)
    assert await argus_bot.verify_token() == "stored-vt" and await argus_bot.encrypt_key() == "stored-ek"
    assert await argus_bot.event_token_ok({"header": {"token": "stored-vt"}})


# ══════════ Y2：自己的加密推送才算签过名 ══════════
def _encrypt(payload: dict, key: str) -> str:
    import base64

    from Crypto.Cipher import AES  # type: ignore[import-not-found]
    raw = json.dumps(payload).encode()
    k = hashlib.sha256(key.encode()).digest()
    pad = 16 - len(raw) % 16
    iv = b"0123456789abcdef"
    ct = AES.new(k, AES.MODE_CBC, iv).encrypt(raw + bytes([pad]) * pad)
    return base64.b64encode(iv + ct).decode()


def _signed_headers(raw: bytes, key: str, ts: str | None = None) -> dict[str, str]:
    ts = ts or str(int(time.time()))
    nonce = "n1"
    sig = hashlib.sha256((ts + nonce + key).encode() + raw).hexdigest()
    return {"X-Lark-Signature": sig, "X-Lark-Request-Timestamp": ts, "X-Lark-Request-Nonce": nonce}


class _BT:
    def __init__(self) -> None:
        self.tasks: list[tuple[Any, tuple, dict]] = []

    def add_task(self, fn: Any, *a: Any, **k: Any) -> None:
        self.tasks.append((fn, a, k))


def _event(app_id: str = AID, token: str = VT) -> dict:
    return {"schema": "2.0", "header": {"app_id": app_id, "token": token, "event_type": "im.message.receive_v1"},
            "event": {"sender": {"sender_type": "user", "sender_id": {"open_id": "ou_x", "union_id": "on_boss"}},
                      "message": _msg("p2p", "现在安全吗")}}


@pytest.mark.skipif(not __import__("importlib").util.find_spec("Crypto"), reason="需要 pycryptodome 造加密体")
async def test_自己的加密推送_验签解密都过_才算签过名(fr: FakeRedis) -> None:
    body = {"encrypt": _encrypt(_event(), EK)}
    raw = json.dumps(body).encode()
    bt = _BT()
    r = await argus_bot.intercept_webhook(raw, _signed_headers(raw, EK), body, bt)
    assert r is not None and r.status_code == 200 and bt.tasks and bt.tasks[0][2] == {"signed": True}
    # 别的应用的 Encrypt Key 签的 → 不是它的（原路自己处理）
    assert await argus_bot.intercept_webhook(raw, _signed_headers(raw, "other-key"), body, _BT()) is None
    # 解得开但事件头 app_id 是别家 → 不是它的
    b2 = {"encrypt": _encrypt(_event(app_id="cli_nova"), EK)}
    r2 = json.dumps(b2).encode()
    assert await argus_bot.intercept_webhook(r2, _signed_headers(r2, EK), b2, _BT()) is None
    # token 不是它自己的 → 401；没签名头 → 401；时间戳过期 → 401
    b3 = {"encrypt": _encrypt(_event(token="nova-token"), EK)}
    r3 = json.dumps(b3).encode()
    assert (await argus_bot.intercept_webhook(r3, _signed_headers(r3, EK), b3, _BT())).status_code == 401
    assert (await argus_bot.intercept_webhook(raw, {}, body, _BT())).status_code == 401
    old = _signed_headers(raw, EK, ts=str(int(time.time()) - 3600))
    assert (await argus_bot.intercept_webhook(raw, old, body, _BT())).status_code == 401


async def test_明文体与没配EncryptKey_交回原路(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    assert await argus_bot.intercept_webhook(b"{}", {}, _event(), _BT()) is None
    monkeypatch.setenv(argus_bot.ENCRYPT_KEY_ENV, "")
    argus_bot.reset_cache()

    async def _la() -> dict:
        return {}
    from poc_pharma.shared import feishu_provision as fp
    monkeypatch.setattr(fp, "load_all", _la)
    assert await argus_bot.intercept_webhook(b"{}", {}, {"encrypt": "xx"}, _BT()) is None


async def test_拦截出错绝不抛(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom() -> str:
        raise RuntimeError("x")
    monkeypatch.setattr(argus_bot, "encrypt_key", _boom)
    assert await argus_bot.intercept_webhook(b"{}", {}, {"encrypt": "x"}, _BT()) is None


# ══════════ Y2：回复只发老板本人 / 没签名不认确认 / 没签名不记 open_id ══════════
async def test_回复只发认出的老板本人_不用事件里的chat_id(fr: FakeRedis, sent: list, monkeypatch: pytest.MonkeyPatch) -> None:
    _boss_is(monkeypatch)
    asked = _asks(monkeypatch)
    await argus_bot.handle_message({}, _msg("p2p", "现在安全吗"), raw_open_id="ou_forged", union_id="on_boss", signed=False)
    assert asked == [("现在安全吗", False)]
    assert sent == [("on_boss", "union_id", "一切正常")]               # 没签名：不记它给的 open_id，按 union_id 发
    assert "argus:boss_oid:1" not in fr.kv
    await argus_bot.handle_message({}, _msg("p2p", "再问一次", mid="om_2"), raw_open_id="ou_real", union_id="on_boss",
                                   signed=True)
    assert fr.kv["argus:boss_oid:1"] == "ou_real" and asked[-1] == ("再问一次", True)
    assert sent[-1] == ("ou_real", "open_id", "一切正常")
    assert all(rid != "oc_attacker" for rid, _t, _x in sent)


async def test_没签名的确认一律请到网页_签过名才交给锁定模块(fr: FakeRedis, sent: list, monkeypatch: pytest.MonkeyPatch) -> None:
    _boss_is(monkeypatch)
    asked = _asks(monkeypatch)
    from poc_pharma.shared import lockdown
    calls: list[str] = []

    async def _fc(boss: dict, text: str) -> Any:
        calls.append(text)
        return "已锁定"
    monkeypatch.setattr(lockdown, "feishu_confirm", _fc)
    await argus_bot.handle_message({}, _msg("p2p", "确认锁定 123456"), raw_open_id="ou_x", union_id="on_boss", signed=False)
    assert calls == [] and asked == [] and "网页版" in sent[-1][2]
    await argus_bot.handle_message({}, _msg("p2p", "confirm 123456"), raw_open_id="ou_x", union_id="on_boss", signed=False)
    assert calls == [] and "Security Watch" in sent[-1][2]            # 英文说的 → 英文提示
    await argus_bot.handle_message({}, _msg("p2p", "确认 123456"), raw_open_id="ou_x", union_id="on_boss", signed=True)
    assert calls == ["确认 123456"] and sent[-1][2] == "已锁定"


async def test_群里老板at它_私信老板不在群里出声_非老板与按名字不理(fr: FakeRedis, sent: list,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    _boss_is(monkeypatch)
    _asks(monkeypatch)

    async def _me() -> str:
        return "ou_argusbot"
    monkeypatch.setattr(argus_bot, "bot_open_id", _me)
    me = [{"name": "随便", "id": {"open_id": "ou_argusbot"}}]
    named = [{"name": "Argus", "id": {"open_id": "ou_other"}}]
    await argus_bot.handle_message({}, _msg("group", "@_user_1 安全吗", named), raw_open_id="ou_a", union_id="on_boss")
    await argus_bot.handle_message({}, _msg("group", "@_user_1 安全吗", me), raw_open_id="ou_b", union_id="on_staff")
    assert sent == []
    await argus_bot.handle_message({}, _msg("group", "@_user_1 安全吗", me), raw_open_id="ou_a", union_id="on_boss")
    assert sent == [("on_boss", "union_id", argus_bot.GROUP_REPLY)]


async def test_非老板只回一句说明且每人每小时一次(fr: FakeRedis, sent: list, monkeypatch: pytest.MonkeyPatch) -> None:
    _boss_is(monkeypatch)
    replies: list[tuple[str, str]] = []

    async def _reply(chat_id: str, text: str) -> bool:
        replies.append((chat_id, text))
        return True
    monkeypatch.setattr(argus_bot, "reply", _reply)
    for i in range(3):
        await argus_bot.handle_message({}, _msg("p2p", "hello there", mid=f"m{i}"), raw_open_id="ou_s", union_id="on_s")
    assert replies == [("oc_attacker", argus_bot.REPLIES["not_boss"]["en"])]
    await argus_bot.handle_message({}, _msg("p2p", "绑定 123456"), raw_open_id="ou_t", union_id="on_t")
    assert replies[-1][1] == argus_bot.BIND_REPLY and sent == []


# ══════════ Y13：先认人再按人限速 ══════════
async def test_限速按人分桶_一位老板问满不影响另一位(fr: FakeRedis, sent: list, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGUS_RATE_PER_MIN", "2")
    boss2 = {**BOSS, "user_id": 2, "union_id": "on_boss2"}

    async def _b(uni: str, oid: str) -> Any:
        return {"on_boss": dict(BOSS), "on_boss2": dict(boss2)}.get(uni)
    monkeypatch.setattr(argus_bot, "boss_user", _b)
    asked = _asks(monkeypatch)
    for i in range(3):
        await argus_bot.handle_message({}, _msg("p2p", f"问题{i}", mid=f"a{i}"), raw_open_id="ou_1", union_id="on_boss")
    assert len(asked) == 2 and sent[-1][2] == argus_bot.RATE_REPLY
    await argus_bot.handle_message({}, _msg("p2p", "另一位老板", mid="b0"), raw_open_id="ou_2", union_id="on_boss2")
    assert len(asked) == 3
    assert any(k.startswith("argus:rl:feishu:u1:") for k in fr.kv) and any(k.startswith("argus:rl:feishu:u2:") for k in fr.kv)


async def test_终审_问得太快了每人每分钟只回一次_之后静默丢弃(fr: FakeRedis, sent: list, monkeypatch: pytest.MonkeyPatch) -> None:
    """超过每分钟上限后原来每条都回「问得太快了」（借它刷屏 / 刷飞书配额）→ 每人每分钟最多回一次。"""
    monkeypatch.setenv("ARGUS_RATE_PER_MIN", "1")
    boss2 = {**BOSS, "user_id": 2, "union_id": "on_boss2"}

    async def _b(uni: str, oid: str) -> Any:
        return {"on_boss": dict(BOSS), "on_boss2": dict(boss2)}.get(uni)
    monkeypatch.setattr(argus_bot, "boss_user", _b)
    asked = _asks(monkeypatch)
    now = {"t": 1_800_000_000.0}
    monkeypatch.setattr(argus_bot.time, "time", lambda: now["t"])
    for i in range(5):
        await argus_bot.handle_message({}, _msg("p2p", f"问题{i}", mid=f"a{i}"), raw_open_id="ou_1", union_id="on_boss")
    rate_msgs = [x for _r, _t, x in sent if x == argus_bot.RATE_REPLY]
    assert len(asked) == 1 and len(rate_msgs) == 1 and len(sent) == 2       # 1 条回答 + 1 次提示，其余静默
    await argus_bot.handle_message({}, _msg("p2p", "too fast?", mid="b0"), raw_open_id="ou_2", union_id="on_boss2")
    await argus_bot.handle_message({}, _msg("p2p", "too fast?", mid="b1"), raw_open_id="ou_2", union_id="on_boss2")
    assert sent[-1][2] == argus_bot.REPLIES["rate"]["en"] and len(sent) == 4   # 另一位老板单独算
    now["t"] += 60                                                           # 下一分钟：名额与提示都重新算
    await argus_bot.handle_message({}, _msg("p2p", "问题5", mid="a5"), raw_open_id="ou_1", union_id="on_boss")
    await argus_bot.handle_message({}, _msg("p2p", "问题6", mid="a6"), raw_open_id="ou_1", union_id="on_boss")
    await argus_bot.handle_message({}, _msg("p2p", "问题7", mid="a7"), raw_open_id="ou_1", union_id="on_boss")
    assert len(asked) == 3 and len([x for _r, _t, x in sent if x == argus_bot.RATE_REPLY]) == 2


async def test_终审_缓存库挂了_问得太快了也只回一次(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom() -> Any:
        raise ConnectionError("kv down")
    monkeypatch.setattr(argus_bot, "_redis", _boom)
    argus_bot._rate_note_mem.clear()
    assert await argus_bot.rate_note_once("feishu:u9") is True
    assert await argus_bot.rate_note_once("feishu:u9") is False
    assert await argus_bot.rate_note_once("feishu:u8") is True


def test_终审_确认口令按那个词定语言() -> None:
    assert argus_bot.text_lang("sahkan 123456") == "ms"            # 「sahkan」本身判不出马来语
    assert argus_bot.text_lang("SAHKAN: 123456") == "ms"
    assert argus_bot.text_lang("Confirm 123456") == "en"
    assert argus_bot.text_lang("确认锁定 123456") == "zh"
    assert argus_bot.text_lang("berapa log masuk") == "ms" and argus_bot.text_lang("现在安全吗") == "zh"


async def test_终审_签过名的confirm与sahkan_交给锁定模块执行(fr: FakeRedis, sent: list, monkeypatch: pytest.MonkeyPatch) -> None:
    _boss_is(monkeypatch)
    asked = _asks(monkeypatch)
    from poc_pharma.shared import lockdown
    calls: list[str] = []

    async def _fc(boss: dict, text: str, **kw: Any) -> Any:
        calls.append(text)
        m = lockdown._CONFIRM_RE.match(text)
        return f"done-{lockdown.confirm_word_lang(m.group('kw'))}" if m else None
    monkeypatch.setattr(lockdown, "feishu_confirm", _fc)
    await argus_bot.handle_message({}, _msg("p2p", "confirm 123456"), raw_open_id="ou_x", union_id="on_boss", signed=True)
    await argus_bot.handle_message({}, _msg("p2p", "Sahkan 654321", mid="m2"), raw_open_id="ou_x", union_id="on_boss",
                                   signed=True)
    assert calls == ["confirm 123456", "Sahkan 654321"] and asked == []
    assert [x for _r, _t, x in sent] == ["done-en", "done-ms"]
    assert await argus_bot.boss_lang(1) == "ms"                     # 回 sahkan 的老板记成马来语（不是英文）


# ══════════ Y15：固定话术与推送署名三语 ══════════
async def test_固定话术按说话语言_推送署名按老板最近的语言(fr: FakeRedis, sent: list, monkeypatch: pytest.MonkeyPatch) -> None:
    _boss_is(monkeypatch)
    _asks(monkeypatch)
    await argus_bot.handle_message({}, {**_msg("p2p", ""), "message_type": "image", "content": "{}"},
                                   raw_open_id="ou_x", union_id="on_boss")
    assert sent[-1][2] == argus_bot.NON_TEXT_REPLY                      # 没记录语言 → 中文
    await argus_bot.handle_message({}, _msg("p2p", "berapa banyak log masuk luar biasa?", mid="m2"),
                                   raw_open_id="ou_x", union_id="on_boss")
    assert await argus_bot.boss_lang(1) == "ms"
    from poc_pharma.shared import argus_notify
    patch_db(monkeypatch, FakeConn(lambda sql, a: [{"user_id": 1, "uni": "on_boss"}]))
    assert await argus_bot.send_to_boss(None, "有人在反复试密码：…", sign=argus_notify.sign_for) == 1
    assert sent[-1][2].startswith("[Argus · Pengawal Keselamatan]") and sent[-1][2].endswith("有人在反复试密码：…")
    assert argus_notify.sign_for("zh") == argus_notify.SIGN and argus_notify.sign_for("xx") == argus_notify.SIGN


# ══════════ 验签按字节 / App ID 不重复 / 配置助手 ══════════
def test_验签按字节比较_非ASCII当不匹配不抛(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import encryption
    raw = b'{"a":1}'
    sig = hashlib.sha256(("1" + "n" + "k").encode() + raw).hexdigest()
    assert encryption.signature_ok("1", "n", raw, sig, "k")
    assert not encryption.signature_ok("1", "n", raw, "签名", "k")
    assert not encryption.signature_ok("1", "n", raw, sig + "0", "k")
    monkeypatch.setenv("FEISHU_ENCRYPT_KEYS", "z,k")
    assert encryption.verify_signature("1", "n", raw, sig) and not encryption.verify_signature("1", "n", raw, "错")
    src = (ROOT / "poc_pharma" / "feishu" / "encryption.py").read_text()
    assert "hexdigest() == signature" not in src and "hmac.compare_digest" in src


async def test_同一个AppID不能填给两位同事(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import constant_agent
    from poc_pharma.shared import feishu_provision as fp

    async def _all() -> dict:
        return {"orchestrator": {"app_id": "cli_nova", "app_secret": "x"}}
    monkeypatch.setattr(fp, "all_configured", _all)
    assert await fp.duplicate_role("argus", "cli_nova") == "Nova"
    assert await fp.duplicate_role("orchestrator", "cli_nova") is None
    assert await fp.save_credentials("argus", "cli_nova", "s" * 20) is False
    validated: list[str] = []

    async def _val(a: str, s: str) -> tuple[bool, str]:
        validated.append(a)
        return True, ""
    monkeypatch.setattr(fp, "validate_credentials", _val)
    res = await constant_agent._cap_feishu_config({"role": "argus", "app_id": "cli_nova", "app_secret": "s" * 20})
    assert res["ok"] is False and "Nova" in res["error"] and validated == []


async def test_EncryptKey只在给了时才存_其余同事存储形状不变(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import feishu_provision as fp
    r = FakeRedis()

    async def _g() -> FakeRedis:
        return r

    async def _all() -> dict:
        return {}
    monkeypatch.setattr(fp, "_get_redis", _g)
    monkeypatch.setattr(fp, "all_configured", _all)
    assert await fp.save_credentials("sales", "cli_aria", "s" * 20, "vt")
    assert json.loads(r.h[fp._KEY]["sales"]) == {"app_id": "cli_aria", "app_secret": "s" * 20, "verify_token": "vt"}
    assert await fp.save_credentials("argus", "cli_argus", "s" * 20, "vt2", "ek2")
    loaded = await fp.load_all()
    assert loaded["argus"]["encrypt_key"] == "ek2" and "encrypt_key" not in loaded["sales"]
    spec = next(s for s in fp.app_specs() if s["role"] == "argus")
    assert spec["optional"] is True and spec["needs_encrypt_key"] is True
    assert all(not s.get("optional") for s in fp.app_specs() if s["role"] != "argus")
    src = (ROOT / "poc_pharma" / "shared" / "constant_agent.py").read_text()
    assert 'ekey = str(params.get("encrypt_key", "") or "").strip()' in src


# ══════════ main：拦截位置 / Argus 路由校验自己的 token / 群里 @ 别的机器人静默 / 锁定话术三语 ══════════
def test_main_自己通道先拦_路由处只认自己的token且按未签名处理() -> None:
    src = (ROOT / "poc_pharma" / "main.py").read_text()
    i_pre = src.index("_argus_pre.intercept_webhook(raw, request.headers, body, background_tasks)")
    i_enc = src.index("    if encryption.enabled():")
    assert i_pre < i_enc
    seg = src[src.index('    if route["name"] == "argus":'):]
    seg = seg[:seg.index('return JSONResponse({"code": 0, "msg": "argus"})')]
    assert "await _argus_bot.event_token_ok(body)" in seg and "signed=False" in seg and "except Exception" in seg


def test_群里at的是别的机器人_六位同事静默() -> None:
    import poc_pharma.main as m
    assert m._mentions_foreign_bot([{"key": "@_user_1", "name": "运维告警机器人", "id": {"open_id": "ou_bot"}}])
    assert not m._mentions_foreign_bot([{"key": "@_user_1", "name": "Aria", "id": {"open_id": "ou_bot"}}])   # 本系统同事
    assert not m._mentions_foreign_bot([{"key": "@_user_1", "name": "张三",
                                         "id": {"open_id": "ou_p", "union_id": "on_p"}}])                   # 真人
    assert not m._mentions_foreign_bot([{"key": "@_all", "name": "所有人", "id": {}}])
    assert not m._mentions_foreign_bot(None) and not m._mentions_foreign_bot([{"id": "坏数据"}])
    src = (ROOT / "poc_pharma" / "main.py").read_text()
    i, j = src.index("            if _m_targets:\n                return JSONResponse"), src.index("if _mentions_foreign_bot(mentions):")
    assert i < j < src.index('if not ff("GROUP_FREECHAT", default=True):')


def test_锁定话术按员工说话的语言() -> None:
    import poc_pharma.main as m

    def msg(t: str) -> dict:
        return {"message_type": "text", "content": json.dumps({"text": t})}
    assert m._locked_reply_for(msg("报价单发我")).startswith("系统已临时锁定")
    assert m._locked_reply_for(msg("send me the quote")).startswith("The system is temporarily locked")
    assert m._locked_reply_for(msg("boleh saya dapat harga")).startswith("Sistem dikunci")


# ══════════ 前端：两壳同改·Argus 可选不拖「全部接好」·多一栏 Encrypt Key ══════════
def test_配置助手两壳_Argus可选且收EncryptKey() -> None:
    src = ROOT / "frontend" / "src"
    snippets = ('const isOptional = (a: AppSpec) => !!a.optional || a.role === "argus";',
                'const allDone = required.length > 0 && required.every((a) => doneApps.includes(a));',
                "<button onClick={autoConfig} disabled={everyDone}",
                '{needsEk(a) && <input value={c.encrypt_key || ""} onChange={(e) => setC(a.role, "encrypt_key", e.target.value)} type="password"',
                't("Encrypt Key（建议填·同一页复制；不填时锁定和踢人只能在网页里确认）")')
    for f in ("FeishuSetup.tsx", "LiquidFeishuSetup.tsx"):
        s = (src / f).read_text()
        for x in snippets:
            assert s.count(x) == 1, (f, x)
        assert "doneApps.length === apps.length" not in s, f
