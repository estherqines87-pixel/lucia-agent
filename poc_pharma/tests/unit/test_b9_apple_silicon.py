# ruff: noqa: N802
"""苹果芯片本机识别——判断函数（方案稿·没有 Mac 实测）。"""
from __future__ import annotations

from poc_pharma.shared import apple_silicon as ap


def test_只有M芯片Mac才建议宿主原生_内存定档() -> None:
    assert ap.plan_for(os_name="Linux", arch="x86_64")["native"] is False
    assert ap.plan_for(os_name="Darwin", arch="x86_64")["native"] is False, "Intel Mac 没有 Metal 大模型优势"
    p = ap.plan_for(os_name="Darwin", arch="arm64", docker_os="Docker Desktop", mem_gb=32)
    assert p["native"] and p["vision_tier"] == "large" and p["kb_vision_url"].startswith("http://host.docker.internal:")
    assert ap.plan_for(os_name="Darwin", arch="arm64", mem_gb=16)["vision_tier"] == "standard"
    assert ap.plan_for(os_name="Darwin", arch="arm64", mem_gb=8)["vision_tier"] == "light"
