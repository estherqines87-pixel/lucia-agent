"""单据上的经办人署名。

问题：经营提醒的阈值改动、催收稿、凭证草稿、导入记录都把「姓名，没有姓名就用登录账号」直接写进单据——
① 账号删除后账号行已去标识，这些单据里还显示他的真名；② 没填姓名的账号存进去的是登录账号本身（手机号 / 邮箱）。

现在：
  · 写：只存姓名快照（`name_of`·永不回落到登录账号）+ 账号号（`uid_of`·键名 `<署名键>_uid`）；
  · 读：`show()` 按账号号现查——账号已去标识（账户名 deleted- 开头 / 姓名是「已删除成员」）或查不到 → 「已离开的同事」；
        在职 → 用他现在的姓名（没填姓名的显示「同事」，绝不显示登录账号）；查库失败 → 用存下的姓名快照（仍不会是账号）；
  · 老数据（只有署名、没有账号号）：署名长得像手机号 / 邮箱的显示「同事」，其余原样（没法知道是谁——见交接）。
`show()` 只改传进来的视图字典，不写库；账号号键用完即从视图里去掉（不出接口）。
"""
from __future__ import annotations

import re
from typing import Any

GONE = "已离开的同事"
NO_NAME = "同事"
KEYS: tuple[str, ...] = ("by", "sent_by", "edited_by", "closed_by")
_DELETED_NAME = "已删除成员"          # account_lifecycle.DELETED_NAME（这里不 import：那个模块很重）
_ACCOUNT_LIKE = re.compile(r"^\s*(\+?\d[\d\s\-]{5,}\d|[^@\s]+@[^@\s]+\.[^@\s]+)\s*$")


def name_of(user: dict[str, Any] | None) -> str:
    """存进单据的姓名快照：只取姓名。没填姓名 → 空串（登录账号是手机号 / 邮箱，不进业务单据）。"""
    n = str((user or {}).get("name") or "").strip()[:40]
    return "" if _ACCOUNT_LIKE.match(n) else n


def uid_of(user: dict[str, Any] | None) -> int | None:
    try:
        return int((user or {}).get("user_id") or 0) or None
    except (TypeError, ValueError):
        return None


def stamp(user: dict[str, Any] | None, key: str = "by") -> dict[str, Any]:
    """{key: 姓名快照, key_uid: 账号号}——直接并进单据的 data。"""
    return {key: name_of(user), f"{key}_uid": uid_of(user)}


async def _lookup(uids: set[int]) -> dict[int, tuple[str, bool]] | None:
    """账号号 → (现在的姓名, 是否已去标识)。查不了 → None（调用方用快照）。"""
    if not uids:
        return {}
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            rows = await conn.fetch("SELECT user_id, name, account FROM app_users WHERE user_id = ANY($1::bigint[])",
                                    sorted(uids))
    except Exception:  # noqa: BLE001 - 库不在 / 读不到：用快照
        return None
    out: dict[int, tuple[str, bool]] = {}
    for r in rows:
        name = str(r["name"] or "").strip()
        gone = str(r["account"] or "").startswith("deleted-") or name == _DELETED_NAME
        out[int(r["user_id"])] = (name, gone)
    return out


def _legacy(v: Any) -> Any:
    return NO_NAME if isinstance(v, str) and _ACCOUNT_LIKE.match(v) else v


async def show(*views: Any, keys: tuple[str, ...] = KEYS) -> None:
    """读出口：把视图（字典 / 字典的列表·可嵌套一层 log）里的署名换成此刻该显示的，并去掉账号号键。绝不抛。"""
    flat: list[dict[str, Any]] = []

    def walk(v: Any, depth: int = 0) -> None:
        if isinstance(v, dict):
            flat.append(v)
            if depth < 3:
                for x in v.values():
                    if isinstance(x, dict | list):
                        walk(x, depth + 1)
        elif isinstance(v, list):
            for x in v:
                walk(x, depth)
    for v in views:
        walk(v)
    want: set[int] = set()
    for d in flat:
        for k in keys:
            u = d.get(f"{k}_uid")
            if isinstance(u, int) and not isinstance(u, bool) and u > 0:
                want.add(u)
    found = await _lookup(want)
    for d in flat:
        for k in keys:
            uk = f"{k}_uid"
            has_uid = uk in d
            u = d.pop(uk, None)
            if k not in d and not has_uid:
                continue
            if not (isinstance(u, int) and not isinstance(u, bool) and u > 0):
                if k in d:
                    d[k] = _legacy(d[k])
                continue
            snap = str(d.get(k) or "")
            if found is None:
                d[k] = _legacy(snap) or NO_NAME
            elif u not in found or found[u][1]:
                d[k] = GONE
            else:
                d[k] = _legacy(found[u][0] or snap) or NO_NAME


__all__ = ["GONE", "KEYS", "NO_NAME", "name_of", "show", "stamp", "uid_of"]
