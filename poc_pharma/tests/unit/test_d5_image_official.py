"""D5-7 生成图片改直连官方（B「谁的生图能力最强就用谁的」）。

锁：① 默认地址是官方地址，全仓出厂代码里不再有第三方转发地址；`OPENAI_BASE_URL` 仍可覆盖（中央现用转发商钥匙时显式写）；
② 「生图供应方可切换」的最小结构：登记表一行一个供应方、默认官方、`IMAGE_PROVIDER` 只认表里的名字、本次没接新供应方；
③ 出图调用每次现读登记表（地址 / 钥匙 / 型号），不认识的接口形状不出图；没钥匙不建连接；
④ 技能脚本的默认地址跟着同一个出处；⑤ Argus 数据去向与对外版子处理方清单有对应条目，客户可见文字不出厂商名与模型名。
"""
from __future__ import annotations

import inspect
import re
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.generators import ai_image
from poc_pharma.shared import model_registry as mr

ROOT = Path(__file__).resolve().parents[3]
OFFICIAL = "https://api.openai.com/v1"
_RELAY = re.compile(r"supertoken|openrouter|api2d|closeai|oneapi", re.I)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("OPENAI_BASE_URL", "IMAGE_PROVIDER", "IMAGE_MODEL", "OPENAI_API_KEY", "IMAGE_BASE_URL", "IMAGE_API_KEY"):
        monkeypatch.delenv(k, raising=False)


# ═══ ① 默认官方 ═══
def test_默认地址是官方_可覆盖(monkeypatch: pytest.MonkeyPatch) -> None:
    ep = mr.image_endpoint()
    assert ep == {"provider": "openai", "base_url": OFFICIAL, "key_env": "OPENAI_API_KEY", "model": "gpt-image-2",
                  "api": "openai_images"}
    monkeypatch.setenv("OPENAI_BASE_URL", " https://relay.example.test/v1 ")
    monkeypatch.setenv("IMAGE_MODEL", "some-image-model")
    ep = mr.image_endpoint()                                   # 每次现读：改了环境变量不用重启进程里的常量
    assert ep["base_url"] == "https://relay.example.test/v1" and ep["model"] == "some-image-model"
    monkeypatch.setenv("OPENAI_BASE_URL", "   ")
    assert mr.image_endpoint()["base_url"] == OFFICIAL


# ═══ ② 供应方可切换的最小结构 ═══
def test_登记表_一行一个供应方_默认官方_本次没接新的(monkeypatch: pytest.MonkeyPatch) -> None:
    assert set(mr.IMAGE_PROVIDERS) == {"openai"} and mr.IMAGE_PROVIDER_DEFAULT == "openai"
    for name, p in mr.IMAGE_PROVIDERS.items():
        assert {"base_url", "base_env", "key_env", "model", "api"} <= set(p) <= {
            "base_url", "base_env", "key_env", "model", "api", "legacy_base_env", "legacy_key_env"}, name
        assert p["base_url"].startswith("https://") and not _RELAY.search(p["base_url"])
    for v in ("", "OpenAI", " openai ", "nonexistent", "../x"):
        monkeypatch.setenv("IMAGE_PROVIDER", v)
        assert mr.image_provider_name() == "openai", v                            # 只认表里的名字·不认识回默认


def test_表里加一行就能切过去_调用方不用改(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(mr.IMAGE_PROVIDERS, "acme", {"base_url": "https://img.acme.example/v1", "base_env": "ACME_IMG_BASE",
                                                    "key_env": "ACME_IMG_KEY", "model": "acme-img-1", "api": "acme_v1"})
    monkeypatch.setenv("IMAGE_PROVIDER", "acme")
    ep = mr.image_endpoint()
    assert ep["provider"] == "acme" and ep["base_url"] == "https://img.acme.example/v1" and ep["key_env"] == "ACME_IMG_KEY"
    assert mr.image_available() is False
    monkeypatch.setenv("ACME_IMG_KEY", "k")
    monkeypatch.setenv("OPENAI_API_KEY", "")                                      # 钥匙各认各的
    assert mr.image_available() is True
    # 这种接口形状出图模块还没接：不出图（调用方回退本机绘制），绝不拿别的地址硬试
    assert ai_image.generate_image("x", Path("/nonexistent/never.png")) == {"ok": False, "in_tokens": 0, "out_tokens": 0}


# ═══ ③ 出图调用现读登记表 ═══
class _FakeOpenAI:
    seen: list[dict[str, Any]] = []

    def __init__(self, **kw: Any) -> None:
        _FakeOpenAI.seen.append({"init": kw})
        self.images = self

    def generate(self, **kw: Any) -> Any:
        _FakeOpenAI.seen.append({"gen": kw})
        import base64
        return types.SimpleNamespace(data=[types.SimpleNamespace(b64_json=base64.b64encode(b"PNG").decode(), url=None)],
                                     usage=types.SimpleNamespace(input_tokens=11, output_tokens=22))


@pytest.fixture
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> type[_FakeOpenAI]:
    _FakeOpenAI.seen = []
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_FakeOpenAI))
    return _FakeOpenAI


def test_出图_默认连官方地址_钥匙与型号取登记表(tmp_path: Path, fake_sdk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    out = tmp_path / "a" / "x.png"
    r = ai_image.generate_image("a poster, NO price numbers", out, "1024x1024", "medium")
    assert r == {"ok": True, "in_tokens": 11, "out_tokens": 22} and out.read_bytes() == b"PNG"
    assert fake_sdk.seen[0] == {"init": {"base_url": OFFICIAL, "api_key": "sk-test-not-real"}}
    assert fake_sdk.seen[1]["gen"]["model"] == "gpt-image-2"


def test_出图_覆盖地址当场生效(tmp_path: Path, fake_sdk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example.test/v1")
    assert ai_image.generate_image("x", tmp_path / "y.png")["ok"] is True
    assert fake_sdk.seen[0]["init"]["base_url"] == "https://relay.example.test/v1"


def test_没钥匙_不建连接_回退本机(fake_sdk: Any) -> None:
    assert ai_image.gpt_image_available() is False
    assert ai_image.generate_image("x", Path("/nonexistent/z.png")) == {"ok": False, "in_tokens": 0, "out_tokens": 0}
    assert fake_sdk.seen == []
    src = inspect.getsource(ai_image)
    assert "\n_BASE_URL" not in src and not hasattr(ai_image, "_BASE_URL")       # 不再有导入时定死的地址常量
    assert "model_registry.image_endpoint()" in src


# ═══ ⑤ 数据去向与合规文档 ═══
def test_数据去向有图片生成服务一行_不出厂商名与模型名() -> None:
    from poc_pharma.shared import argus_egress as eg
    d = next(x for x in eg.DESTS if x["key"] == "ai_image")
    assert d["protections"] == ["image_no_price", "image_key_gate"] and d["source"] is None
    text = d["name"] + "".join(d["categories"]) + "".join(eg.PROTECTIONS[p] for p in d["protections"]) + d["note"]
    assert not re.search(r"(?i)openai|gpt|anthropic|claude|dall|token|美元|\$", text)
    assert "待法务" not in text
