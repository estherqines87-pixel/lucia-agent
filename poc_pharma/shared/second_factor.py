"""二次验证·账户层（之一）。

算法在 shared/totp（RFC 6238·纯标准库）；本模块管「谁开了、密钥怎么存、码怎么验」：
- **开启**：老板/经理在「个人资料 › 账户」点开启 → 服务端生成密钥（**field_crypto 加密落库**·复用 CONVO_ENC_KEY·
  没配钥匙一律拒开）→ 给 otpauth 链接 + 手动输入密钥（不做二维码图）→ 输入一次验证码确认才生效 →
  给 8 个一次性恢复码（只显示一次·库里只存哈希）。关闭要再验一次码。
- **登录**：密码对了且账号开了二次验证 → 登录端点回 428 + `X-QK-2FA: 1`（与受信任设备 428 同款「需要第二步」回包），
  前端登录卡多一步输 6 位码或恢复码。
- **验码纪律**：30 秒窗 ±1 步；**防重放**（对上的那一步记进 last_step·不大于它的码一律拒）；
  每账号 5 分钟内错 5 次锁 15 分钟（Redis 计数·锁着时连对的码也不收）；恢复码用一次作废。
- **老板强制策略** `FF_REQUIRE_2FA_BOSS`（面板开关·出厂默认关·多租户按企业覆盖层）：开了之后老板/经理没开二次验证，
  登录只拿到「须先去开启」的会话——除账户/个人资料/登出等几条路径外，其余请求 428 + `X-QK-2FA-Setup: 1`。
- **高危操作再验身**在 shared/stepup：验过码/密码的时刻记进会话 `reauth_at`，10 分钟内有效。

飞书/企业微信/WorkBuddy 入口的身份来自平台，不经本模块，不受影响。全部 fail-soft 的只有「通知本人」那一段；验码本身出
错一律按「不通过」处理（安全侧）。
"""
from __future__ import annotations

import hmac
import json
import re
from datetime import UTC, datetime
from typing import Any

from poc_pharma.shared import totp as _totp

MAX_FAILS = 5                 # 5 分钟内错 5 次
FAIL_WINDOW = 5 * 60
LOCK_SECONDS = 15 * 60        # 锁 15 分钟
PENDING_TTL = 15 * 60         # 「开始设置」后 15 分钟内要输码确认，过期重来
RECOVERY_COUNT = 8
ELIGIBLE_ROLES = ("boss", "manager")
FLAG = "FF_REQUIRE_2FA_BOSS"
_B32 = re.compile(r"^[A-Z2-7]{16,64}$")

MSG_CODE_REQUIRED = "请输入验证器 App 里的 6 位验证码（或一个恢复码）"
MSG_CODE_WRONG = "验证码不正确，请看一下验证器里最新的 6 位数字再试"
MSG_CODE_REUSED = "这个验证码刚用过，请等验证器刷新出新的一组再试"
MSG_LOCKED = "验证码错误次数过多，请 15 分钟后再试"
MSG_NO_KEY = "服务器还没有配置加密密钥，暂时不能开启二次验证，请联系管理员"
MSG_NOT_PENDING = "请先点「开始设置」获取密钥，再输入验证码"
MSG_PENDING_EXPIRED = "设置已超时，请重新点「开始设置」"
MSG_ALREADY = "二次验证已经开启"
MSG_NOT_ENABLED = "二次验证尚未开启"
MSG_ROLE = "二次验证目前只对管理员和经理账号开放"
MSG_SETUP_REQUIRED = "管理员要求管理人员开启二次验证——请先在「个人资料 › 账户」里开启，再继续使用"
MSG_FORCE_SELF_FIRST = "请先为自己开启二次验证，再要求全体管理人员开启"
NOTICE_ON = ("您的账号已开启二次验证：从现在起登录时除密码外还需输入验证器里的 6 位验证码。"
             "如果不是您本人操作，请立即修改密码并联系管理员。")
NOTICE_OFF = "您的账号已关闭二次验证。如果不是您本人操作，请立即修改密码并联系管理员。"

# 「须先开启二次验证」的会话仍放行的路径前缀（账户分区要能打开、要能登出、要能拉版本/翻译）
SETUP_ALLOWED_PREFIXES = ("/api/auth/", "/api/dashboard/me/", "/api/version", "/api/i18n/",
                          "/api/dashboard/desktop-feed", "/api/dashboard/announcements")

_DDL = (
    "CREATE TABLE IF NOT EXISTS user_second_factor ("
    " user_id INTEGER PRIMARY KEY, enterprise_id INTEGER,"
    " secret_enc TEXT NOT NULL DEFAULT '', enabled BOOLEAN NOT NULL DEFAULT FALSE,"
    " pending_secret_enc TEXT NOT NULL DEFAULT '', pending_at TIMESTAMPTZ, confirmed_at TIMESTAMPTZ,"
    " recovery_hashes TEXT NOT NULL DEFAULT '[]', last_step BIGINT NOT NULL DEFAULT 0,"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
)
_COLUMNS = ("secret_enc", "enabled", "pending_secret_enc", "pending_at", "confirmed_at",
            "recovery_hashes", "last_step")
_DDL_DONE = False


class SecondFactorError(Exception):
    """二次验证相关错误（message=给用户看的人话）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class CodeError(SecondFactorError):
    """码不对 / 重放。"""


class LockedError(SecondFactorError):
    """错太多次被锁。"""


class SetupError(SecondFactorError):
    """开启/关闭流程里的状态错误（没钥匙 / 没开始设置 / 超时 / 角色不符）。"""


class SecondFactorRequired(SecondFactorError):  # noqa: N818 - 语义=「需要第二步」而非错误
    """登录：密码对了但还没给验证码。"""


# ── 存储（Postgres user_second_factor·密钥加密）────────────────────────────────
async def ensure_tables(conn: Any) -> None:
    global _DDL_DONE
    if _DDL_DONE:
        return
    try:
        await conn.execute(_DDL)
        _DDL_DONE = True
    except Exception as exc:  # noqa: BLE001
        print(f"[second_factor] 建表失败(忽略): {type(exc).__name__}")


async def _load(uid: int) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        row = await conn.fetchrow("SELECT * FROM user_second_factor WHERE user_id=$1", int(uid))
    return dict(row) if row else None


async def _save(uid: int, eid: Any, fields: dict[str, Any]) -> None:
    """按列白名单 upsert（列名来自 _COLUMNS·绝不来自请求）。"""
    bad = [k for k in fields if k not in _COLUMNS]
    if bad:
        raise ValueError(f"unknown column(s): {bad}")
    cols = ["user_id", "enterprise_id", *fields.keys()]
    vals: list[Any] = [int(uid), int(eid) if eid is not None else None, *fields.values()]
    ph = ", ".join(f"${i + 1}" for i in range(len(vals)))
    sets = ", ".join(f"{c}=EXCLUDED.{c}" for c in fields) or "enterprise_id=EXCLUDED.enterprise_id"
    sql = (f"INSERT INTO user_second_factor({', '.join(cols)}) VALUES({ph}) "
           f"ON CONFLICT (user_id) DO UPDATE SET {sets}, updated_at=now()")
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        await conn.execute(sql, *vals)


async def _delete(uid: int) -> None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        await conn.execute("DELETE FROM user_second_factor WHERE user_id=$1", int(uid))


def _encrypt(secret: str) -> str:
    from poc_pharma.shared import field_crypto
    return field_crypto.encrypt(secret)


def _decrypt(blob: str) -> str:
    """解出密钥；解不出（没钥匙/钥匙换了/被改坏）→ 空串＝任何验证器码都不会通过（恢复码走哈希仍可用）。"""
    if not blob:
        return ""
    from poc_pharma.shared import field_crypto
    try:
        s = _totp.normalize_secret(field_crypto.decrypt(blob))
    except Exception:  # noqa: BLE001
        return ""
    return s if _B32.match(s) else ""


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(v: Any) -> str | None:
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v) if v else None


def _hashes(row: dict[str, Any] | None) -> list[str]:
    raw = (row or {}).get("recovery_hashes")
    if isinstance(raw, list):
        return [str(x) for x in raw]
    try:
        out = json.loads(str(raw or "[]"))
    except ValueError:
        return []
    return [str(x) for x in out] if isinstance(out, list) else []


# ── 锁定计数（Redis）────────────────────────────────────────────────────────
async def _redis() -> Any:
    from poc_pharma.shared import webauth
    return await webauth._get_redis()


async def _locked(uid: int) -> bool:
    try:
        r = await _redis()
        return bool(await r.exists(f"qk_2fa_lock:{uid}"))
    except Exception:  # noqa: BLE001 - Redis 不可达：按没锁（密码仍是第一道·验证器码本身 10^6 空间）
        return False


async def _fail(uid: int) -> None:
    try:
        r = await _redis()
        n = int(await r.incr(f"qk_2fa_fail:{uid}"))
        if n == 1:
            await r.expire(f"qk_2fa_fail:{uid}", FAIL_WINDOW)
        if n >= MAX_FAILS:
            await r.set(f"qk_2fa_lock:{uid}", "1", ex=LOCK_SECONDS)
            await r.delete(f"qk_2fa_fail:{uid}")
    except Exception:  # noqa: BLE001
        pass


async def _clear_fails(uid: int) -> None:
    try:
        r = await _redis()
        await r.delete(f"qk_2fa_fail:{uid}")
    except Exception:  # noqa: BLE001
        pass


# ── 验码核心 ───────────────────────────────────────────────────────────────
async def _check(uid: int, row: dict[str, Any], code: str, *, secret_blob: str,
                 consume: bool = True) -> str:
    """验证器码（±1 步·防重放）或恢复码（一次性）。通过 → 'totp' / 'recovery'；否则抛 CodeError / LockedError。"""
    if await _locked(uid):
        raise LockedError(MSG_LOCKED)
    c = str(code or "").strip()
    eid = row.get("enterprise_id")
    secret = _decrypt(secret_blob)
    digits = _totp.normalize_code(c)
    if secret and len(digits) == _totp.DIGITS and not _totp.looks_like_recovery(c):
        step = _totp.verify(secret, digits, window=1)
        if step is not None:
            if step <= int(row.get("last_step") or 0):
                await _fail(uid)
                raise CodeError(MSG_CODE_REUSED)
            if consume:
                await _save(uid, eid, {"last_step": int(step)})
                await _clear_fails(uid)
            return "totp"
    hashes = _hashes(row)
    if _totp.looks_like_recovery(c) and hashes:
        h = _totp.hash_recovery(c)
        hit = next((x for x in hashes if hmac.compare_digest(x, h)), None)
        if hit is not None:
            if consume:
                left = [x for x in hashes if x != hit]
                await _save(uid, eid, {"recovery_hashes": json.dumps(left)})
                await _clear_fails(uid)
            return "recovery"
    await _fail(uid)
    raise CodeError(MSG_CODE_WRONG)


# ── 查询 ────────────────────────────────────────────────────────────────────
async def is_enabled(uid: int) -> bool:
    row = await _load(int(uid))
    return bool(row and row.get("enabled"))


async def status(uid: int) -> dict[str, Any]:
    row = await _load(int(uid))
    pending_at = (row or {}).get("pending_at")
    pending = bool(row and row.get("pending_secret_enc") and isinstance(pending_at, datetime)
                   and (_now() - pending_at).total_seconds() < PENDING_TTL)
    return {
        "enabled": bool(row and row.get("enabled")),
        "confirmed_at": _iso((row or {}).get("confirmed_at")),
        "recovery_left": len(_hashes(row)) if row and row.get("enabled") else 0,
        "pending": pending,
    }


def eligible(user: dict[str, Any]) -> bool:
    return str(user.get("role") or "") in ELIGIBLE_ROLES


def enforced(eid: Any) -> bool:
    """老板为管理人员强制开启（FF_REQUIRE_2FA_BOSS·企业覆盖层优先·单租户=全局键）。默认关。"""
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(int(eid) if eid is not None else None, FLAG, default=False)
    except Exception:  # noqa: BLE001
        return False


async def setup_required(user: dict[str, Any]) -> bool:
    """策略开着、角色在范围内、本人还没开 → 登录后只能先去开。判不了（库故障）按不要求（不把人锁在门外）。"""
    uid = user.get("user_id")
    if uid is None or not eligible(user) or not enforced(user.get("enterprise_id")):
        return False
    try:
        return not await is_enabled(int(uid))
    except Exception:  # noqa: BLE001
        return False


def path_allowed_during_setup(path: str) -> bool:
    p = str(path or "")
    return any(p.startswith(x) for x in SETUP_ALLOWED_PREFIXES)


async def panel(user: dict[str, Any]) -> dict[str, Any]:
    """给「个人资料 › 账户」分区的一块。"""
    uid = user.get("user_id")
    st: dict[str, Any] = {"enabled": False, "confirmed_at": None, "recovery_left": 0, "pending": False}
    if uid is not None:
        try:
            st = await status(int(uid))
        except Exception as exc:  # noqa: BLE001 - 表读不到（老库/故障）：面板按「未开启」显示，不拖垮整个账户分区
            print(f"[second_factor] 读取状态失败(按未开启): {type(exc).__name__}")
    eid = user.get("enterprise_id")
    return {
        **st,
        "allowed": eligible(user),
        "enforced": enforced(eid),
        "setup_required": await setup_required(user),
        "can_force": str(user.get("role") or "") == "boss",
    }


# ── 开启 / 确认 / 关闭 ──────────────────────────────────────────────────────
async def begin_setup(uid: int, eid: Any, account: str, *, role: str = "") -> dict[str, Any]:
    """生成密钥（加密落库为「待确认」）→ 返回手动输入密钥 + otpauth 链接。已开启的账号要先关再开。"""
    if role and role not in ELIGIBLE_ROLES:
        raise SetupError(MSG_ROLE)
    from poc_pharma.shared import field_crypto
    if not field_crypto.encryption_on():
        raise SetupError(MSG_NO_KEY)
    row = await _load(int(uid))
    if row and row.get("enabled"):
        raise SetupError(MSG_ALREADY)
    secret = _totp.generate_secret()
    await _save(int(uid), eid, {"pending_secret_enc": _encrypt(secret), "pending_at": _now()})
    return {
        "secret": _totp.group_secret(secret),
        "otpauth": _totp.otpauth_uri(secret, account or f"user-{uid}"),
        "issuer": _totp.ISSUER,
        "account": account,
        "expires_in": PENDING_TTL,
    }


async def confirm_setup(uid: int, eid: Any, code: str) -> list[str]:
    """输入一次验证码确认 → 正式生效，返回 8 个恢复码（仅此一次·库里只存哈希）。"""
    row = await _load(int(uid))
    if row and row.get("enabled"):
        raise SetupError(MSG_ALREADY)
    if not row or not row.get("pending_secret_enc"):
        raise SetupError(MSG_NOT_PENDING)
    pending_at = row.get("pending_at")
    if not isinstance(pending_at, datetime) or (_now() - pending_at).total_seconds() > PENDING_TTL:
        raise SetupError(MSG_PENDING_EXPIRED)
    blob = str(row["pending_secret_enc"])
    probe = {**row, "recovery_hashes": "[]", "last_step": 0}
    await _check(int(uid), probe, code, secret_blob=blob, consume=False)
    step = int(_totp.verify(_decrypt(blob), _totp.normalize_code(code), window=1) or 0)
    codes = _totp.generate_recovery_codes(RECOVERY_COUNT)
    await _save(int(uid), eid, {
        "secret_enc": blob, "enabled": True, "pending_secret_enc": "",
        "pending_at": None, "confirmed_at": _now(),
        "recovery_hashes": json.dumps([_totp.hash_recovery(c) for c in codes]), "last_step": step,
    })
    await _clear_fails(int(uid))
    await _notify(int(uid), "twofa_on", NOTICE_ON)
    return codes


async def disable(uid: int, eid: Any, code: str) -> None:
    """关闭要再验一次码（验证器码或恢复码）。"""
    row = await _load(int(uid))
    if not row or not row.get("enabled"):
        raise SetupError(MSG_NOT_ENABLED)
    await _check(int(uid), row, code, secret_blob=str(row.get("secret_enc") or ""), consume=True)
    await _save(int(uid), eid, {"secret_enc": "", "enabled": False, "pending_secret_enc": "",
                                "pending_at": None, "confirmed_at": None, "recovery_hashes": "[]",
                                "last_step": 0})
    await _notify(int(uid), "twofa_off", NOTICE_OFF)


async def verify(uid: int, code: str) -> str:
    """登录第二步 / 再验身用：'totp' | 'recovery'；没开 → SetupError；错/锁 → CodeError / LockedError。"""
    row = await _load(int(uid))
    if not row or not row.get("enabled"):
        raise SetupError(MSG_NOT_ENABLED)
    return await _check(int(uid), row, code, secret_blob=str(row.get("secret_enc") or ""), consume=True)


async def login_step(user: dict[str, Any], code: str) -> bool:
    """登录端点在密码与状态闸之后调用：没开二次验证 → False（照常）；开了 → 没给码抛 SecondFactorRequired，
    码错抛 CodeError / 锁着抛 LockedError，对了 → True。"""
    uid = user.get("user_id")
    if uid is None:
        return False
    try:
        enabled = await is_enabled(int(uid))
    except Exception:  # noqa: BLE001 - 表读不到（老库/故障）：按没开——不能让全员登不进
        return False
    if not enabled:
        return False
    if not str(code or "").strip():
        raise SecondFactorRequired(MSG_CODE_REQUIRED)
    await verify(int(uid), code)
    return True


async def forget_user(uid: int) -> None:
    """删除账户：密钥与恢复码一并清掉。"""
    try:
        await _delete(int(uid))
    except Exception:  # noqa: BLE001
        pass


# ── 通知本人（与「新设备登录」同款：安全提示 + 飞书/企业微信私信·fail-soft）─────────
async def _notify(uid: int, kind: str, text: str) -> None:
    try:
        from poc_pharma.shared import account_security
        await account_security.push_notice(uid, kind, text)

        async def _bg() -> None:
            try:
                await account_security._dm(await account_security.bindings(uid), "【Lucia 安全提醒】" + text)
            except Exception:  # noqa: BLE001
                pass
        account_security._spawn(_bg())
    except Exception:  # noqa: BLE001
        pass
