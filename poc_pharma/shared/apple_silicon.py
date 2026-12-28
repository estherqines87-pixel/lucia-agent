"""苹果芯片本机识别——判断走哪条路的纯函数（没有 Mac 实测）。

Mac 上整套系统跑在 Docker Desktop 的 Linux 虚拟机里，容器拿不到苹果芯片的 GPU（Metal）。方案是把识别服务搬到 Mac 宿主上原生跑
（llama.cpp Metal / MLX），main 只把 KB_VISION_URL 指到 host.docker.internal。这里只做判断：是不是 M 芯片 Mac + Docker Desktop、
统一内存够开哪档模型、main 该用哪个地址。宿主服务本体与安装步骤要 Mac 才能做。
"""
from __future__ import annotations

from typing import Any

HOST_PORT = 8790


def plan_for(*, os_name: str, arch: str, docker_os: str = "", mem_gb: float = 0.0) -> dict[str, Any]:
    """宿主信息 → {native: 要不要宿主原生识别, vision_tier, kb_vision_url, why}。
    os_name = 宿主系统（Darwin / Linux / Windows）；arch = arm64 / x86_64；docker_os = docker info 的 OperatingSystem。"""
    mac = os_name.strip().lower() == "darwin"
    apple = arch.strip().lower() in ("arm64", "aarch64")
    dd = "docker desktop" in docker_os.lower() or mac
    if not (mac and apple and dd):
        return {"native": False, "vision_tier": "", "kb_vision_url": "",
                "why": "不是苹果芯片的 Mac：识别照旧在容器里跑（有 NVIDIA 显卡的机器用显卡）"}
    tier = "large" if mem_gb >= 24 else ("standard" if mem_gb >= 16 else "light")
    return {"native": True, "vision_tier": tier, "kb_vision_url": f"http://host.docker.internal:{HOST_PORT}",
            "why": {"large": "统一内存 ≥24GB：宿主原生跑看图 8B + 中文语音",
                    "standard": "统一内存 16–24GB：宿主原生跑看图 4B + 中文语音（与现有「≥20GB 才用 8B」同口径往下取）",
                    "light": "统一内存不到 16GB：宿主原生只跑认字与轻量转写，看图走云端或不开"}[tier]}


__all__ = ["HOST_PORT", "plan_for"]
