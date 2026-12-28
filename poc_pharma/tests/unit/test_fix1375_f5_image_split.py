# ruff: noqa: N802
"""生图与对话模型的地址分开。

D5「生图改直连官方」把对话模型多供应商表里 openai 兼容那一行的默认地址也一起改了——中央一升级，被指派了这类型号的企业
AI 回复直接失败。锁：① 对话模型那一行在中央恢复升级前的默认地址（只放在中央才有的模块里·客户机取不到 → 官方）；
② 生图用自己的地址 / 钥匙变量，与对话模型那一行互不影响；③ 没写新变量时生图行为与 D5 逐字节一致。不读任何真实环境。"""
from __future__ import annotations

from pathlib import Path

import pytest

from poc_pharma.shared import model_registry as mr

ROOT = Path(__file__).resolve().parents[3]
OFFICIAL = "https://api.openai.com/v1"
ENVS = ("OPENAI_BASE_URL", "OPENAI_API_KEY", "IMAGE_BASE_URL", "IMAGE_API_KEY", "IMAGE_PROVIDER", "IMAGE_MODEL")


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


def test_对话模型那一行_显式变量优先_空值也算写了(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example.test/v1")
    assert mr._openai_chat_base() == "https://relay.example.test/v1"
    monkeypatch.setenv("OPENAI_BASE_URL", "")              # 与升级前 os.getenv(名字, 默认) 同一语义：写了空 = 空
    assert mr._openai_chat_base() == ""


def test_生图_没写新变量时与原来一致(monkeypatch: pytest.MonkeyPatch) -> None:
    assert mr.image_endpoint() == {"provider": "openai", "base_url": OFFICIAL, "key_env": "OPENAI_API_KEY",
                                   "model": "gpt-image-2", "api": "openai_images"}
    assert mr.image_available() is False
    monkeypatch.setenv("OPENAI_BASE_URL", " https://relay.example.test/v1 ")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    ep = mr.image_endpoint()                                 # 原来共用的地址变量显式写了：照旧认
    assert ep["base_url"] == "https://relay.example.test/v1" and ep["key_env"] == "OPENAI_API_KEY"


# ── upgrade ⚪1：交付包的环境变量样例里不许出现内部批次代号 ─────────────────────────────────────
