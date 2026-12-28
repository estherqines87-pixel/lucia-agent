"""（商业化与客户成功）在 main 里的后台循环统一入口：main 生命周期只调一次 `start()`，逻辑都在各自模块里。

  · AI 同事月度表现报告：月初推上个月的报告给老板与经理（`ai_report.loop`·每企业每月一次·零 AI 调用）。
  · 客户健康上报：私有化客户机每天报一次档位计数给服务方（`health_beacon.loop`·只在客户实例跑·老板可关）。
每个循环自己兜底、永不因单次异常退出；起不来只打一行日志，绝不拖垮 main 启动。
"""
from __future__ import annotations

import asyncio
from typing import Any


def start() -> list[Any]:
    tasks: list[Any] = []
    try:
        from poc_pharma.shared import ai_report
        tasks.append(asyncio.create_task(ai_report.loop()))
    except Exception as exc:  # noqa: BLE001
        print(f"[commerce_bg] 月报循环跳过: {type(exc).__name__}")
    try:
        from poc_pharma.shared import health_beacon
        tasks.append(asyncio.create_task(health_beacon.loop()))
    except Exception as exc:  # noqa: BLE001
        print(f"[commerce_bg] 健康上报循环跳过: {type(exc).__name__}")
    return tasks
