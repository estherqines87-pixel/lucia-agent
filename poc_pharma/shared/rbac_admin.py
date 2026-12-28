"""员工能力权限白名单 —— Dashboard「权限开关」预留接口（ay59）。

员工权限走**系统白名单 + Dashboard 开关**，不以飞书台账为源。两层正交：
- 第 1 层 飞书 OA（进哪个群 / 看哪个云文档）：你在飞书后台配，我们不碰。
- 第 2 层 Agent 能力权限（能不能让 Aria 出合同 / 让 Atlas 看经营数据）：**系统白名单说了算**。

将来 Dashboard 的「权限开关」直接调本模块——本次只**预留接口 + 持久化**，UI 后做：
- list_roster()：给 Dashboard 显示当前每位员工的有效角色 + 来源；
- set_role(open_id, role)：打开/改某员工的能力（写系统白名单，最高优先）；
- revoke(open_id)：关闭其特设权限（回落环境变量/默认）。

写入 rbac._ADMIN_ROLES（运行时最高优先，压过台账与 env）+ best-effort 持久化本地 JSON
（重启不丢，无需台账、无需改 .env）。正交价格红线/风控：本层只管"能不能调工具"。
"""
from __future__ import annotations

import json
import os
from typing import Any

from poc_pharma.shared import rbac

# 可设角色（与 rbac.ROLE_TOOLS 对齐）
ROLES: tuple[str, ...] = ("boss", "manager", "sales", "ops", "default")


def _path() -> str:
    return os.getenv(
        "RBAC_WHITELIST_FILE",
        os.path.join(os.path.dirname(__file__), "..", "data", "rbac_whitelist.json"),
    )


def _persist() -> None:
    """把系统白名单（角色 + 展示名）落地本地 JSON（best-effort；失败只 log，内存仍生效）。"""
    try:
        p = _path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(
                {"roles": rbac._ADMIN_ROLES, "names": rbac._MEMBER_NAMES},
                f, ensure_ascii=False, indent=2,
            )
    except Exception as exc:  # noqa: BLE001
        print(f"[rbac_admin] 持久化失败(内存仍生效): {exc!r}")


def load() -> int:
    """启动时载入本地白名单（service_base 可在 lifespan 调一次）。无文件/读失败 → 保留内存。

    兼容两种盘上格式：新 {"roles":{...},"names":{...}} 与旧扁平 {open_id:role}。
    """
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            roles = data.get("roles") if "roles" in data else data  # 旧扁平格式兜底
            names = data.get("names", {}) if "roles" in data else {}
            if isinstance(roles, dict):
                rbac._ADMIN_ROLES.update(
                    {str(k): str(v) for k, v in roles.items() if v in ROLES}
                )
            if isinstance(names, dict):
                rbac._MEMBER_NAMES.update({str(k): str(v) for k, v in names.items()})
    except FileNotFoundError:
        pass
    except Exception as exc:  # noqa: BLE001
        print(f"[rbac_admin] 载入白名单失败(忽略): {exc!r}")
    return len(rbac._ADMIN_ROLES)


def set_role(open_id: str, role: str, name: str = "") -> dict[str, Any]:
    """Dashboard 权限开关：给某员工设/改能力角色（=打开对应能力），可顺手登记展示名。"""
    oid = (open_id or "").strip()
    if not oid:
        return {"error": "缺少员工 open_id"}
    if role not in ROLES:
        return {"error": f"未知角色 {role!r}，可选：{'/'.join(ROLES)}"}
    rbac._ADMIN_ROLES[oid] = role
    if name.strip():
        rbac._MEMBER_NAMES[oid] = name.strip()
    _persist()
    return {"ok": True, "open_id": oid, "role": role, "name": rbac.name_of(oid)}


def revoke(open_id: str) -> dict[str, Any]:
    """关闭某员工的特设权限（从系统白名单移除，回落 env/默认）。展示名一并清除。"""
    oid = (open_id or "").strip()
    rbac._ADMIN_ROLES.pop(oid, None)
    rbac._MEMBER_NAMES.pop(oid, None)
    _persist()
    return {"ok": True, "open_id": oid}


def list_roster() -> list[dict[str, str]]:
    """给 Dashboard 显示：每位已知员工的有效角色 + 展示名 + 来源（dashboard/registered/台账/env）。"""
    env, cache, users, admin = (
        rbac._env_members(), rbac._ROLE_CACHE, rbac._USER_ROLES, rbac._ADMIN_ROLES,
    )
    rows = []
    for oid in {*env, *cache, *users, *admin}:
        src = ("dashboard" if oid in admin else "registered" if oid in users
               else "bitable" if oid in cache else "env")
        rows.append({"open_id": oid, "role": rbac.role_of(oid),
                     "name": rbac.name_of(oid), "source": src})
    return sorted(rows, key=lambda r: r["open_id"])
