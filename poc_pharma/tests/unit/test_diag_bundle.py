# ruff: noqa: N802
"""一键诊断包：只含运行状况，绝不含 .env 值/令牌/邮箱/手机号/对话；同意才上传；中央结构校验。"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from poc_pharma.shared import diag_bundle as db
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis

ROOT = Path(__file__).resolve().parents[3]
_SECRET = "zz-very-secret-api-value-77Q"
_WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/abcdef123456"


class _R(FakeRedis):
    async def ping(self) -> bool:
        return True


async def _seeded() -> _R:
    from poc_pharma.shared import error_signatures as es
    r = _R()
    h = es._hour()
    await r.hset(f"errsig:cnt:{h}", "0123456789abcdef", "5")
    await r.hset("errsig:meta", "0123456789abcdef", json.dumps({
        "id": "0123456789abcdef", "t": "KeyError", "w": "http", "c": "", "v": "1.3.69",
        "f": ["poc_pharma/shared/x.py:fn:12", "客户 王小明 13800138000 说要退款"]}))
    await r.hset(f"abuse:cnt:{h}", mapping={"login_fail": "3", "张三的邮箱 a@b.com": "1"})
    await r.hset(f"im:cnt:{h}", mapping={"feishu|ok_call": "9", "feishu|leak boss@corp.com": "1"})
    await r.hset(f"selfheal:cnt:{h}", mapping={"lock_fix": "1"})
    # 业务/对话数据就在同一个 Redis 里——诊断包绝不能把它们带出去
    await r.set("chat:dash:1:1:conv", "老板：把报价发给 boss@corp.com，电话 13912345678")
    return r


def _unzip(data: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n).decode("utf-8") for n in zf.namelist()}


async def test_诊断包_只有固定成员_不含密钥邮箱手机对话(monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", _SECRET)
    monkeypatch.setenv("VENDOR_ONCALL_WEBHOOK", _WEBHOOK)
    monkeypatch.setenv("CLIENT_VERSION", "1.3.69")
    r = await _seeded()
    data = await db.build(r, health={"redis_ok": True, "db_ok": True, "services": {"sales": True},
                                     "note": f"key={_SECRET}"})
    files = _unzip(data)
    assert set(files) == set(db.MEMBERS)
    blob = "\n".join(files.values())
    for bad in (_SECRET, _WEBHOOK, "13800138000", "13912345678", "boss@corp.com", "a@b.com", "王小明", "张三",
                "退款", "报价"):
        assert bad not in blob, bad
    errs = json.loads(files["errors.json"])
    assert errs[0]["type"] == "KeyError" and errs[0]["frames"] == ["poc_pharma/shared/x.py:fn:12"]
    cnt = json.loads(files["counters.json"])
    assert cnt["abuse"] == {"login_fail": 3} and cnt["im"] == {"feishu|ok_call": 9}
    assert json.loads(files["versions.json"])["seen"][0]["version"] == "1.3.69"
    assert db.validate(data)


def test_擦除器_样式与环境密钥都替换():
    out = db.scrub("a@b.com 13800138000 110101199003077777 6222020200112233445 qkit_ABCDEFGH12345 "
                   "Bearer abcdefghij sk-ant-api03-xyz123456 secretvalue99", extra_secrets=["secretvalue99"])
    for bad in ("a@b.com", "13800138000", "110101199003077777", "6222020200112233445", "qkit_ABCDEFGH12345",
                "abcdefghij", "sk-ant-api03", "secretvalue99"):
        assert bad not in out


def test_中央结构校验_拒多余成员_拒超限_拒非zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr("chat_history.json", "[]")
    assert not db.validate(buf.getvalue())
    assert not db.validate(b"not a zip")
    assert not db.validate(b"x" * (db.MAX_BUNDLE_BYTES + 1))
    ok = io.BytesIO()
    with zipfile.ZipFile(ok, "w") as zf:
        zf.writestr("manifest.json", "{}")
    assert db.validate(ok.getvalue())


async def test_上传要老板勾选同意():
    from fastapi import HTTPException

    from poc_pharma import dashboard_api
    with pytest.raises(HTTPException) as ei:
        await dashboard_api.diag_bundle_upload(dashboard_api.DiagUploadBody(consent=False),
                                               user={"enterprise_id": 1, "role": "boss"})
    assert ei.value.status_code == 400


def test_下载与上传端点仅老板():
    import inspect

    from poc_pharma import dashboard_api
    for fn in (dashboard_api.diag_bundle_download, dashboard_api.diag_bundle_upload,
               dashboard_api.usage_brake_status, dashboard_api.usage_brake_release):
        assert "Depends(_boss_only)" in inspect.getsource(fn)
