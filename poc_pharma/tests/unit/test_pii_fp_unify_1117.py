"""手机 / 邮箱指纹四路合成一个（shared/pii_fp）。

原来：C1 业务视图 64 位（加密钥匙派生）、C11 渠道 32 位（实例盐）、C7 买家前台另一把钥匙且不分企业（键名 contact_hmac·业务视图不认）、
C3 CRM 调业务视图时不带企业号——同一个号四个指纹，跨渠道认不出同一个客户；C1 匹配只认 64 位，C11 的 32 位整条被忽略。
锁：同一个号（各种写法）经四路算出来一模一样、业务视图认得（is_fp）、不同企业不同、没钥匙一律不出。
"""
from __future__ import annotations

import pytest

KEY = __import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key().decode()   # 每次跑现生成
WAYS = ["+60 12-345 6789", "012-345 6789", "60123456789", "(+60) 123456789", "0060 12 345 6789"]


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_ENC_KEY", KEY)


def test_同一个号各种写法_业务视图与统一模块指纹相同() -> None:
    from poc_pharma.shared import bizview, bizview_match, pii_fp
    fps = {pii_fp.fingerprint("phone", w, eid=7) for w in WAYS} | {bizview.fingerprint("phone", w, eid=7) for w in WAYS}
    assert len(fps) == 1
    fp = fps.pop()
    assert fp and bizview_match.is_fp(fp)
    assert pii_fp.fingerprint("phone", WAYS[0], eid=8) != fp      # 按企业隔开
    assert bizview_match.norm_phone("+62 812-3456-789") == bizview_match.norm_phone("0812 3456 789")


async def test_渠道_买家前台_CRM_三路与业务视图同一个指纹() -> None:
    from poc_pharma.shared import agent_storefront, bizview, crm_model, crm_store, omni_link
    want_p = bizview.fingerprint("phone", "+86 138 1234 5678", eid=7)
    want_e = bizview.fingerprint("email", "Tom@X.com", eid=7)
    # C11 渠道
    assert await omni_link.phone_fp(7, "13812345678") == want_p
    assert await omni_link.email_fp(7, " tom@x.com ") == want_e
    h = await omni_link.hints_for(7, channel="whatsapp", uid="wa:1", phone="+86 13812345678", email="TOM@x.com")
    assert h["phone_fp"] == want_p and h["email_fp"] == want_e
    assert h["channel_uid"] == bizview.fingerprint("channel", "whatsapp|wa:1", eid=7)   # = C1 对原始编号算的
    # C7 AI 买家前台（键名改成业务视图认得的 phone_fp / email_fp）
    assert agent_storefront.contact_fps("电话 138-1234-5678 邮箱 tom@x.com", 7) == {"phone_fp": want_p, "email_fp": want_e}
    # C3 CRM（先过 CRM 自己的规范化——大陆号补 86——再算，仍对得上）
    assert await crm_store.fingerprint("phone", crm_model.canon_phone("138 1234 5678"), 7) == want_p
    assert await crm_store.fingerprint("email", crm_model.canon_email("Tom@x.com"), 7) == want_e


async def test_C11_交给业务视图时_带上_channel_fp_不再被套一层(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    from poc_pharma import shared
    from poc_pharma.shared import omni_link
    seen: list[dict[str, object]] = []

    async def _resolve(eid: int, kind: str, hints: dict[str, object]) -> dict[str, object]:
        seen.append(hints)
        return {"entity_id": 1, "confidence": 0.95}
    fake = types.SimpleNamespace(resolve_entity=_resolve, enabled=lambda eid: True)
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", fake)
    monkeypatch.setattr(shared, "bizview", fake, raising=False)
    h = await omni_link.hints_for(7, channel="line", uid="U123")
    await omni_link.resolve(7, "customer", h)
    assert seen and seen[0]["channel_fp"] == h["channel_uid"]


def test_没配加密钥匙_四路都不出指纹(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    from poc_pharma.shared import agent_storefront, bizview, pii_fp
    assert pii_fp.fingerprint("phone", "13812345678", eid=7) is None
    assert bizview.fingerprint("phone", "13812345678", eid=7) is None
    assert agent_storefront.contact_fps("13812345678", 7) == {}


def test_别处不许再自己算联系方式指纹() -> None:
    """新代码要算手机 / 邮箱指纹一律调 shared/pii_fp——源码里不许再出现原来那几把各自的钥匙 / 盐。"""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2] / "shared"
    bad = []
    for f in root.glob("*.py"):
        s = f.read_text(encoding="utf-8")
        if f.name == "pii_fp.py":
            continue
        for needle in ('subkey("agent-storefront-contact")', 'f"bizfp|', 'bizview|{int(eid)}|{kind}', 'subkey("bizview-fp")'):
            if needle in s:
                bad.append(f"{f.name}: {needle}")
    assert not bad, bad
