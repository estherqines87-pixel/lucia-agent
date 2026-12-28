"""本机登录账号落地（install.sh 安装时调·stdin 读开通信息 JSON）。

开通信息里带了老板注册时的账号与密码哈希（哈希不可逆·密码本身从不传输）——
在本机库落地同一套企业+老板账号，装完老板直接用注册账号密码登录本机后台。

幂等：重跑不重复建；本机已有同名账号时**保留其密码哈希**（老板可能改过密码），
只确保 角色=boss、状态=active、归属正确。任何失败退出码 1（install.sh 提示走自助注册兜底）。
"""
from __future__ import annotations

import asyncio
import json
import sys


async def _run(info: dict) -> int:
    account = str(info.get("boss_account") or "").strip()
    pw_hash = str(info.get("boss_password_hash") or "").strip()
    if not account or not pw_hash:
        print("开通信息不含账号，跳过")
        return 0
    ent_name = str(info.get("enterprise_name") or "我的企业").strip() or "我的企业"
    invite = str(info.get("invite_code") or "").strip()
    boss_name = str(info.get("boss_name") or "").strip()
    acc_type = str(info.get("boss_account_type") or "phone").strip() or "phone"
    if not invite:
        # 邀请码列有 UNIQUE 约束，没带就本机生成一个（员工「凭码加入」也用它）
        import secrets
        import string
        invite = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(10))

    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        ent = await conn.fetchrow(
            "INSERT INTO enterprises(name, invite_code, status, plan) "
            "VALUES ($1,$2,'active','standard') "
            "ON CONFLICT (invite_code) DO UPDATE SET status='active', name=EXCLUDED.name "
            "RETURNING enterprise_id", ent_name, invite)
        eid = int(ent["enterprise_id"])
        user = await conn.fetchrow(
            "INSERT INTO app_users(account, account_type, password_hash, role, name, "
            "enterprise_id, status, verified) "
            "VALUES ($1,$2,$3,'boss',$4,$5,'active',TRUE) "
            "ON CONFLICT (account) DO UPDATE SET role='boss', status='active', "
            "enterprise_id=EXCLUDED.enterprise_id "  # 刻意不动 password_hash：本机改过密码要保留
            "RETURNING user_id", account, acc_type, pw_hash, boss_name, eid)
        await conn.execute(
            "UPDATE enterprises SET boss_user_id=$1 WHERE enterprise_id=$2 "
            "AND (boss_user_id IS NULL OR boss_user_id=$1)", int(user["user_id"]), eid)
    print(f"账号已就绪（企业 #{eid}·员工邀请码 {invite}）")
    return 0


def main() -> int:
    try:
        info = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        print("开通信息解析失败", file=sys.stderr)
        return 1
    try:
        return asyncio.run(_run(info if isinstance(info, dict) else {}))
    except Exception as exc:  # noqa: BLE001
        print(f"落地失败：{type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
