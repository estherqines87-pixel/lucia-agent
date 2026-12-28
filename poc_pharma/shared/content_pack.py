"""内容包的唯一读取口：发给模型的整段文字（提示词 / 规矩 / 判断题 / 宪法）不写在程序里，放在内容包里按键名取。

两个包，结构相同（Python 模块里放大写常量）：
  poc_pharma/content/            商业版内容（随商业镜像发，不进开源包）
  poc_pharma/content_community/  社区版示例内容（随开源包发，不进商业镜像）
**按整个包选，不按键混用**：content 在就只认 content（少了哪个键当场报错），content 不在才用 content_community；两个都没有就报错。
这样商业版漏了一条会立刻被发现，不会悄悄换成示例文字。

键名 = 「模块.名字」（小写），对应内容包里 <模块>.py 的大写常量：text("hub.honest_rule") → content/hub.py 的 HONEST_RULE。
带占位的文字原样返回，由调用处自己 .format(...)。本模块只用标准库、无副作用，任何进程都能 import。
"""
from __future__ import annotations

import importlib
import importlib.util
import re
from types import ModuleType

COMMERCIAL = "poc_pharma.content"
COMMUNITY = "poc_pharma.content_community"

_NAME = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*")


class ContentMissingError(RuntimeError):
    """内容包不在、或包里没有要的那一条。"""


def _exists(package: str) -> bool:
    if not package:
        return False
    try:
        spec = importlib.util.find_spec(package)
    except ModuleNotFoundError:
        return False
    # 只剩空文件夹（没有 __init__.py）会被当成命名空间包：不算存在
    return spec is not None and spec.origin is not None


def package() -> str:
    """当前用哪个内容包（包名）；两个都没有 → ContentMissingError。"""
    if _exists(COMMERCIAL):
        return COMMERCIAL
    if _exists(COMMUNITY):
        return COMMUNITY
    raise ContentMissingError("内容包不存在：poc_pharma/content 与 poc_pharma/content_community 都没有，无法取得提示词")


def is_community() -> bool:
    """现在用的是不是社区版示例内容。两个包都没有 → False（调用方照旧按「取不到就拒绝」处理）。"""
    return not _exists(COMMERCIAL) and _exists(COMMUNITY)


def module(name: str) -> ModuleType:
    """内容包里的一个模块（名字如 "constitutions.risk"·只许小写字母数字下划线和点）。"""
    if not _NAME.fullmatch(name or ""):
        raise ValueError(f"bad content module: {name!r}")
    full = f"{package()}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as e:
        if e.name and (full == e.name or full.startswith(e.name + ".")):
            raise ContentMissingError(f"内容包里没有这个模块：{full}") from None
        raise


def text(key: str) -> str:
    """按键名取一段文字（原样，不做任何加工）。没有 / 不是文字 → ContentMissingError。"""
    mod, _, name = (key or "").rpartition(".")
    if not mod or name != name.lower():
        raise ValueError(f"bad content key: {key!r}")
    value = getattr(module(mod), name.upper(), None)
    if not isinstance(value, str):
        raise ContentMissingError(f"内容包里没有这一条：{package()} · {key}")
    return value
