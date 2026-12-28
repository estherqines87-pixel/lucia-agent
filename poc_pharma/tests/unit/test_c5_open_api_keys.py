"""开放接口钥匙。

锁住：① 明文钥匙只在创建回包里出现一次、库里只存哈希、视图里没有哈希与回调密钥；② 认钥匙各道闸（格式 / 哈希 / 作废 / 过期 /
托管不开放 / 企业开关 / 紧急锁定 / IP 白名单 / 代表的账号停用即拒）；③ 代表的账号只能是老板自己或本企业在职非老板账号；
④ 轮换：旧钥匙立刻作废或宽限 N 小时；⑤ 每分钟 / 每天上限 429；⑥ 回调签名密钥只在配了加密钥匙时生成且加密存；
⑦ 建 / 作废 / 轮换要再验身（老板 + stepup）、开关关着不能新建但能作废；⑧ Argus 动态一条（不带明文）；⑨ 留痕不带原文。"""
from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from poc_pharma.shared import open_api_keys as ok
from poc_pharma.tests.unit._c5_fakes import BOSS, setup_c5


@pytest.fixture()
def c5(monkeypatch: pytest.MonkeyPatch) -> Any:
    return setup_c5(monkeypatch)


async def _mk(**kw: Any) -> dict[str, Any]:
    args = {"name": "OA 对接", "subject_uid": 2, "scopes": ["ask", "kb.search"]} | kw
    return await ok.create(7, BOSS, **args)


async def test_明文只出现一次_库里只存哈希(c5: Any) -> None:
    out = await _mk()
    key = out["key"]
    assert key.startswith("lk_") and ok.parse_key(key)
    kid, secret = ok.parse_key(key)  # type: ignore[misc]
    row = c5["mem"].keys[kid]
    assert row["secret_hash"] == ok.hash_secret(secret) and secret not in repr(row)
    v = out["item"]
    assert "secret_hash" not in v and "hook_secret" not in v and secret not in repr(v)
    assert v["masked"].endswith("••••") and v["state"] == "active" and v["scopes"] == ["ask", "kb.search"]
    listed = await ok.list_keys(7)
    assert len(listed) == 1 and secret not in repr(listed)


async def test_认钥匙通过_返回代表的账号(c5: Any) -> None:
    out = await _mk()
    got = await ok.authenticate(out["key"], ip="203.0.113.5")
    assert got["user"]["user_id"] == 2 and got["user"]["role"] == "sales" and got["key"]["enterprise_id"] == 7


@pytest.mark.parametrize("bad", ["", "lk_x", "Bearer x", "lk_abcdefghijkm_short"])
async def test_格式不对_401(c5: Any, bad: str) -> None:
    with pytest.raises(ok.KeyAuthError) as e:
        await ok.authenticate(bad)
    assert e.value.status == 401


async def test_密钥错一个字_401(c5: Any) -> None:
    out = await _mk()
    k = out["key"]
    wrong = k[:-1] + ("A" if k[-1] != "A" else "B")
    with pytest.raises(ok.KeyAuthError) as e:
        await ok.authenticate(wrong)
    assert e.value.status == 401 and e.value.code == "bad_key"


async def test_作废_过期_都401(c5: Any) -> None:
    out = await _mk()
    kid = out["item"]["key_id"]
    c5["mem"].keys[kid]["expires_at"] = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(ok.KeyAuthError) as e:
        await ok.authenticate(out["key"])
    assert e.value.code == "expired"
    c5["mem"].keys[kid]["expires_at"] = None
    await ok.revoke(7, kid, BOSS)
    with pytest.raises(ok.KeyAuthError) as e2:
        await ok.authenticate(out["key"])
    assert e2.value.code == "revoked" and e2.value.status == 401


async def test_开关关_托管_锁定_各自拒(c5: Any) -> None:
    out = await _mk()
    c5["flag"] = False
    with pytest.raises(ok.KeyAuthError) as e:
        await ok.authenticate(out["key"])
    assert (e.value.status, e.value.code) == (403, "off")
    c5["flag"], c5["hosted"] = True, True
    with pytest.raises(ok.KeyAuthError) as e2:
        await ok.authenticate(out["key"])
    assert e2.value.code == "hosted"
    c5["hosted"], c5["locked"] = False, True
    with pytest.raises(ok.KeyAuthError) as e3:
        await ok.authenticate(out["key"])
    assert e3.value.status == 423


async def test_实例停用_402(c5: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    out = await _mk()
    from poc_pharma.shared import instance_gate
    monkeypatch.setattr(instance_gate, "is_active", lambda: False)
    with pytest.raises(ok.KeyAuthError) as e:
        await ok.authenticate(out["key"])
    assert e.value.status == 402


async def test_IP白名单(c5: Any) -> None:
    out = await _mk(ip_allow=["203.0.113.0/24", "2001:db8::1"])
    assert (await ok.authenticate(out["key"], ip="203.0.113.77"))["user"]["user_id"] == 2
    assert await ok.authenticate(out["key"], ip="2001:db8::1")
    with pytest.raises(ok.KeyAuthError) as e:
        await ok.authenticate(out["key"], ip="198.51.100.1")
    assert e.value.code == "ip" and e.value.status == 403
    with pytest.raises(ok.KeyAuthError):
        ok.clean_ips(["不是IP"])
    assert ok.clean_ips("10.0.0.1, 10.0.0.0/8") == ["10.0.0.1/32", "10.0.0.0/8"]


async def test_代表的账号停用_钥匙立刻不能用(c5: Any) -> None:
    out = await _mk()
    c5["disabled"].add(2)
    with pytest.raises(ok.KeyAuthError) as e:
        await ok.authenticate(out["key"])
    assert e.value.code == "subject" and e.value.status == 403


async def test_只能代表老板自己或在职非老板账号(c5: Any) -> None:
    assert (await _mk(subject_uid=1))["item"]["subject_uid"] == 1        # 老板自己
    assert (await _mk(subject_uid=4))["item"]["subject_uid"] == 4        # 经理
    with pytest.raises(ok.KeyAuthError) as e:
        await _mk(subject_uid=3)                                         # 另一位老板
    assert e.value.code == "bad_subject"
    with pytest.raises(ok.KeyAuthError):
        await _mk(subject_uid=99)                                        # 不存在 / 别家
    c5["disabled"].add(2)
    with pytest.raises(ok.KeyAuthError):
        await _mk(subject_uid=2)                                         # 停用


async def test_参数校验(c5: Any) -> None:
    for kw, code in (({"name": ""}, "name"), ({"name": "x" * 31}, "name"), ({"scopes": []}, "scopes"),
                     ({"scopes": ["drop_db"]}, "bad_scope"), ({"per_min": 0}, "limit"), ({"per_day": 10**9}, "limit"),
                     ({"expires_days": 9999}, "expire")):
        with pytest.raises(ok.KeyAuthError) as e:
            await _mk(**kw)
        assert e.value.code == code, kw
    out = await _mk(scopes=["price.lookup", "ask", "ask"], expires_days=30)
    assert out["item"]["scopes"] == ["ask", "price.lookup"] and out["item"]["expires_at"]


async def test_每家最多20把(c5: Any) -> None:
    for i in range(ok.MAX_ACTIVE_KEYS):
        await _mk(name=f"k{i}")
    with pytest.raises(ok.KeyAuthError) as e:
        await _mk(name="多一把")
    assert e.value.status == 409


async def test_轮换_立刻作废或宽限(c5: Any) -> None:
    a = await _mk()
    r = await ok.rotate(7, a["item"]["key_id"], BOSS, grace_hours=0)
    assert r["item"]["rotated_from"] == a["item"]["key_id"] and r["key"] != a["key"]
    with pytest.raises(ok.KeyAuthError):
        await ok.authenticate(a["key"])
    assert (await ok.authenticate(r["key"]))["user"]["user_id"] == 2
    b = await _mk(name="另一把")
    r2 = await ok.rotate(7, b["item"]["key_id"], BOSS, grace_hours=24)
    assert await ok.authenticate(b["key"])                              # 宽限期里旧钥匙照用
    exp = c5["mem"].keys[b["item"]["key_id"]]["expires_at"]
    assert timedelta(hours=23) < exp - datetime.now(UTC) <= timedelta(hours=24)
    assert r2["item"]["scopes"] == b["item"]["scopes"]
    with pytest.raises(ok.KeyAuthError):
        await ok.rotate(7, b["item"]["key_id"], BOSS, grace_hours=99)


async def test_别家的钥匙管不了(c5: Any) -> None:
    a = await _mk()
    with pytest.raises(ok.KeyAuthError) as e:
        await ok.revoke(8, a["item"]["key_id"], BOSS)
    assert e.value.status == 404


async def test_每分钟每天上限_429(c5: Any) -> None:
    a = await _mk(per_min=2, per_day=3)
    row = (await ok.authenticate(a["key"]))["key"]
    t = 1_800_000_000.0
    await ok.check_rate(row, now=t)
    await ok.check_rate(row, now=t + 1)
    with pytest.raises(ok.KeyAuthError) as e:
        await ok.check_rate(row, now=t + 2)
    assert e.value.status == 429 and e.value.code == "rate_min" and 1 <= e.value.retry_after <= 60
    await ok.check_rate(row, now=t + 61)
    with pytest.raises(ok.KeyAuthError) as e2:
        await ok.check_rate(row, now=t + 62)
    assert e2.value.code == "rate_day" and e2.value.retry_after >= 60
    await ok.check_rate(row, now=t + 125, daily=False)      # 查任务状态不占每天次数（每分钟仍算）


async def test_缓存库不可用_进程内计数照样拦(c5: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom() -> Any:
        raise ConnectionError("no redis")
    monkeypatch.setattr(ok, "_redis", _boom)
    a = await _mk(per_min=1)
    row = (await ok.authenticate(a["key"]))["key"]
    await ok.check_rate(row, now=1_800_000_123.0)
    with pytest.raises(ok.KeyAuthError):
        await ok.check_rate(row, now=1_800_000_124.0)


async def test_回调密钥_没配加密钥匙不生成_配了才加密存(c5: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import field_crypto
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    field_crypto._reset_for_test()
    a = await _mk()
    assert a["hook_secret"] is None and not a["item"]["callbacks"]
    from cryptography.fernet import Fernet
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    try:
        b = await _mk(name="带回调")
        hs = b["hook_secret"]
        row = c5["mem"].keys[b["item"]["key_id"]]
        assert hs and hs.startswith("whsec_") and row["hook_secret"].startswith("enc:") and hs not in row["hook_secret"]
        assert ok.hook_secret_of(row) == hs and b["item"]["callbacks"]
    finally:
        monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
        field_crypto._reset_for_test()


async def test_Argus动态_不带明文(c5: Any) -> None:
    a = await _mk()
    await ok.revoke(7, a["item"]["key_id"], BOSS)
    titles = [f.title for _e, f in c5["signals"]]
    assert titles == ["开放接口钥匙已创建", "开放接口钥匙已作废"]
    secret = ok.parse_key(a["key"])[1]  # type: ignore[index]
    assert all(secret not in f.detail and f.severity == "info" for _e, f in c5["signals"])
    assert "接口专用" in c5["signals"][0][1].detail


async def test_留痕不记原文_用量汇总(c5: Any) -> None:
    a = await _mk()
    kid = a["item"]["key_id"]
    await ok.log_call(7, kid, "kb.search", 200, 120, billable=False)
    await ok.log_call(7, kid, "ask", 500, 300, billable=True)
    assert set(c5["mem"].calls[0]) == {"enterprise_id", "key_id", "endpoint", "status_code", "ms", "billable",
                                       "job_id", "created_at"}
    await ok.add_points(f"dash:7:2:sys:api{kid}xmain", 3.5)
    u = await ok.usage(7, 7)
    d = u["keys"][kid]
    assert (d["calls"], d["errors"], d["billable"], d["avg_ms"], d["points"]) == (2, 1, 1, 210, 3.5)
    assert ok.key_of_chat(f"dash:7:2:sys:api{kid}xabc") == (7, kid) and ok.key_of_chat("dash:7:2:main") is None


def test_管理接口_建作废轮换要再验身_只老板() -> None:
    from poc_pharma import open_api_admin as adm
    for fn in (adm.open_api_key_create, adm.open_api_key_revoke, adm.open_api_key_rotate):
        assert "_boss_only_stepup" in inspect.getsource(fn)
    for fn in (adm.open_api_overview, adm.open_api_key_rename, adm.open_api_usage):
        assert "Depends(_boss_only)" in inspect.getsource(fn)


async def test_管理接口_开关关着不能新建但能作废(c5: Any) -> None:
    from fastapi import HTTPException

    from poc_pharma import open_api_admin as adm
    a = await _mk()
    c5["flag"] = False
    with pytest.raises(HTTPException) as e:
        await adm.open_api_key_create(adm.OpenApiKeyCreateBody(name="x", scopes=["ask"]), user=BOSS)
    assert e.value.status_code == 403
    r = await adm.open_api_key_revoke(a["item"]["key_id"], user=BOSS)
    assert r["ok"] and r["item"]["state"] == "revoked"
    ov = await adm.open_api_overview(user=BOSS)
    assert ov["enabled"] is False and ov["keys"] and "accounts" in ov and ov["scopes"][0]["key"] == "ask"


async def test_管理接口_不传账号就代表老板自己(c5: Any) -> None:
    from poc_pharma import open_api_admin as adm
    r = await adm.open_api_key_create(adm.OpenApiKeyCreateBody(name="我的", scopes=["translate"]), user=BOSS)
    assert r["item"]["subject_uid"] == 1 and r["key"].startswith("lk_")


def test_出厂关_不在默认开表_进了可开关白名单() -> None:
    from poc_pharma.shared import runtime_flags
    assert "FF_OPEN_API" in runtime_flags.TOGGLEABLE and "FF_OPEN_API" not in runtime_flags._DEFAULT_ON
    from poc_pharma import sys_actions_api as sa
    assert sa.FLAG_NAMES["开放接口"] == "FF_OPEN_API"


def test_三保险_迁移与代码自愈与schema同一份() -> None:
    from pathlib import Path

    from poc_pharma.shared import ddl_guard
    root = Path(__file__).resolve().parents[2]

    def _n(s: str) -> str:
        import re
        return re.sub(r"\s+", " ", re.sub(r"--[^\n]*", "", s)).strip().rstrip(";").strip()
    mig = {_n(x) for x in ddl_guard.split_statements((root / "db/migrations/0066_open_api.sql").read_text("utf-8"))}
    sch = {_n(x) for x in ddl_guard.split_statements((root / "db/schema.sql").read_text("utf-8"))}
    code = {_n(x) for x in ok.DDL}
    from poc_pharma.shared import (  # 异步任务表（C5-3）/ 事件订阅表（C5-7）·同一个迁移
        open_api_hooks,
        open_api_jobs,
    )
    code |= {_n(x) for x in open_api_jobs.DDL} | {_n(x) for x in open_api_hooks.DDL}
    norm = {x.replace(" (", "(").replace("( ", "(").replace(" )", ")").replace(", ", ",") for x in code}
    for st in mig:
        s2 = st.replace(" (", "(").replace("( ", "(").replace(" )", ")").replace(", ", ",")
        assert s2 in norm, st[:80]
        assert st in sch, st[:80]
