"""后台真鉴权·核心模块（P1-a）：账号 + 密码 + 会话。

替换临时密码三件套里的「前端假密码 / 共享 DASHBOARD_TOKEN」——给后台做真正的登录：
每人一个账号(手机号或邮箱) + 自己的密码(scrypt 哈希存,偷不走) + 登录后发会话 token(Redis,可吊销)。
角色(boss/manager/sales/ops/default)与 RBAC 同口径，登录后即知"谁是谁"、按身份放行。

**零新依赖**：密码用 Python 自带 `hashlib.scrypt`，会话用现有 Redis，用户存现有 Postgres。
**价格红线正交**：本模块只管"谁能进后台"，不碰处方药价/RBAC 工具判定(那是另一层)。
注册时的手机/邮箱**验证码**(真实注册)与找回，待接短信/邮件服务后在 P1 后续块补；本模块先备好 verified 字段与 set_password。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import string
from typing import Any

# scrypt 参数（OWASP 推荐档；够强又不至于把请求拖太慢）
_N, _R, _P, _DKLEN = 2 ** 14, 8, 1, 32
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
_SESSION_TTL = int(os.getenv("SESSION_TTL_SEC", str(7 * 24 * 3600)))  # 默认 7 天
_SESS_PREFIX = "sess:"

_redis: Any = None

# 企业邀请码字母表（去掉易混的 0/O/1/I/L）+ 身份证脱敏/哈希
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_ID_RE = re.compile(r"^\d{17}[\dXx]$")

# 身份证哈希盐（PIPL·防离线爆破）：身份证号低熵（地区码+生日+序号），若全网镜像共用一个
# 【写死的默认盐】，谁拿到镜像+一份客户库就能离线反推出身份证号。故**绝不硬编码固定默认**：
# 优先级 = env `ID_HASH_PEPPER`（运维可钉）> 本地库持久化的【每实例随机盐】（首次自动生成·
# 存客户自己的 Postgres·不进镜像·各家不同）。盐必须稳定（换盐会让旧哈希对不上·去重失效），
# 故持久化复用。全新实例空库→首次注册时生成，之后恒定。
_pepper_cache: str | None = None


async def _id_pepper() -> str:
    """解析本实例的身份证哈希盐（env > 本地库随机·缓存）。异步：可能要读/写本地库。"""
    global _pepper_cache
    if _pepper_cache:
        return _pepper_cache
    env = os.getenv("ID_HASH_PEPPER", "").strip()
    if env:
        _pepper_cache = env
        return env
    # 本地库取或建（instance_secrets 单键表·随镜像不带·每实例独有）
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS instance_secrets ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT NOW())")
        val = await conn.fetchval("SELECT value FROM instance_secrets WHERE key='id_pepper'")
        if not val:
            val = secrets.token_hex(32)
            # ON CONFLICT：并发首注册时只落一行，撞上就取现有（保证全实例同一盐）
            await conn.execute(
                "INSERT INTO instance_secrets(key, value) VALUES('id_pepper',$1) "
                "ON CONFLICT (key) DO NOTHING", val)
            val = await conn.fetchval("SELECT value FROM instance_secrets WHERE key='id_pepper'")
    _pepper_cache = val
    return val


# ── 账号类型 ──
def account_type(account: str) -> str | None:
    """手机号→'phone'，邮箱→'email'，都不是→None(非法账号)。"""
    a = (account or "").strip()
    if _PHONE_RE.match(a):
        return "phone"
    if _EMAIL_RE.match(a):
        return "email"
    return None


# ── 密码强度策略（≥8 位 + 大写 + 小写 + 数字 + 符号）──
_PW_MIN = int(os.getenv("PASSWORD_MIN_LEN", "8"))


def password_problem(password: str) -> str | None:
    """密码强度校验：≥8 位 + 大写/小写/数字/符号 四类里至少占 3 类（四选三）。
    合规 → None；不合规 → 中文原因（供注册/改密直接回显）。"""
    pw = password or ""
    if len(pw) < _PW_MIN:
        return f"密码至少 {_PW_MIN} 位"
    kinds = sum((
        any(c.islower() for c in pw),
        any(c.isupper() for c in pw),
        any(c.isdigit() for c in pw),
        any(c in string.punctuation for c in pw),
    ))
    if kinds < 3:
        return "密码需含大写、小写、数字、符号中的至少 3 类"
    return None


# ── 密码哈希（scrypt + 随机盐；自描述串，便于将来调参不破旧密码）──
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """常数时间比对；格式坏/算法不符 → False(绝不抛)。"""
    try:
        algo, n, r, p, salt_hex, hash_hex = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(bytes.fromhex(hash_hex)),
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:  # noqa: BLE001
        return False


# ── 身份证：脱敏 + 加盐哈希（PIPL 合规——绝不存明文）──
def mask_id_card(id_card: str) -> str:
    """18 位身份证→保留前 6 后 4、中间打码（110101********1234）；非法格式→空串。"""
    a = (id_card or "").strip().upper()
    if not _ID_RE.match(a):
        return ""
    return a[:6] + "*" * 8 + a[-4:]


async def hash_id_card(id_card: str) -> str:
    """HMAC-SHA256(每实例盐, 身份证) 十六进制——去重/将来实名核验用，不可逆、不存明文。非法→空串。
    盐是本实例专属（非全网固定默认·见 _id_pepper），防离线爆破。"""
    a = (id_card or "").strip().upper()
    if not _ID_RE.match(a):
        return ""
    pepper = await _id_pepper()
    return hmac.new(pepper.encode(), a.encode(), hashlib.sha256).hexdigest()


def gen_invite_code(n: int = 8) -> str:
    """企业邀请码：去混淆字母表随机 n 位（唯一性由调用方按 DB 约束重试保证）。"""
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(n))


# ── 用户 CRUD（Postgres app_users）──
async def create_user(
    account: str, password: str, *, role: str = "default", name: str = "",
    status: str = "active", verified: bool = False, feishu_open_id: str = "",
    enterprise_id: int | None = None, position: str = "",
    id_card_masked: str = "", id_card_hash: str = "",
) -> dict[str, Any]:
    """注册一个账号。账号非法/已存在 → 返回 {'error':...}；成功 → {'ok':True,'user':{...}}。"""
    atype = account_type(account)
    if not atype:
        return {"error": "账号必须是有效的手机号或邮箱"}
    _pw_prob = password_problem(password)
    if _pw_prob:
        return {"error": _pw_prob}
    from poc_pharma.db import db_client
    acc = account.strip()
    pwhash = hash_password(password)
    async with db_client.get_connection() as conn:
        if await conn.fetchrow("SELECT user_id FROM app_users WHERE account=$1", acc):
            return {"error": "该账号已注册"}
        row = await conn.fetchrow(
            "INSERT INTO app_users(account,account_type,password_hash,role,name,feishu_open_id,"
            "enterprise_id,position,id_card_masked,id_card_hash,status,verified) "
            "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) "
            "RETURNING user_id, account, account_type, role, name, status, verified, "
            "feishu_open_id, enterprise_id, position, id_card_masked",
            acc, atype, pwhash, role, name, feishu_open_id,
            enterprise_id, position, id_card_masked, id_card_hash, status, verified,
        )
    # 新账号的通知已读水位从「当前最新」起算——加入已有企业的人不该一登录就是 100 条未读（那是他来之前的通知）。新建企业的老
    # 板不用（他那一桶本来就是空的）。失败不影响开户。
    try:
        from poc_pharma.shared import secretary_outbox
        await secretary_outbox.center_read_mark_seed(row["user_id"])
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "user": dict(row)}


async def rotate_invite_code(enterprise_id: int) -> dict[str, Any]:
    """换新企业邀请码：旧码立即失效，已注册员工不受影响（码只在注册那一刻用）。返回 {'ok':True,'invite_code':新码}。"""
    import asyncpg

    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        for _try in range(8):
            code = gen_invite_code(8)
            try:
                row = await conn.fetchrow(
                    "UPDATE enterprises SET invite_code=$1 WHERE enterprise_id=$2 "
                    "RETURNING invite_code", code, int(enterprise_id))
                if row is None:
                    return {"error": "找不到该企业"}
                return {"ok": True, "invite_code": row["invite_code"]}
            except asyncpg.UniqueViolationError:   # 撞了别家的码 → 换一个重试
                continue
    return {"error": "生成失败，请重试"}


# ── 注册邀请码（邀请制·厂商发码、注册凭码、用过作废）──
_SIGNUP_DDL = (
    "CREATE TABLE IF NOT EXISTS signup_codes ("
    "code VARCHAR(32) PRIMARY KEY, status VARCHAR(12) DEFAULT 'unused', "
    "note VARCHAR(80) DEFAULT '', used_by_enterprise INTEGER, "
    "used_account VARCHAR(120), used_at TIMESTAMPTZ, created_at TIMESTAMPTZ DEFAULT NOW(), "
    "expires_at TIMESTAMPTZ)"
)
_signup_ready: dict[str, bool] = {}


def signup_code_valid_days() -> int:
    """邀请码有效期（天·env SIGNUP_CODE_VALID_DAYS 默认 30）。≤0=不过期(expires_at 存 NULL)。"""
    try:
        return int(os.getenv("SIGNUP_CODE_VALID_DAYS", "30"))
    except ValueError:
        return 30


def _signup_expires_at() -> Any:
    """新码到期时刻；不过期 → None。"""
    from datetime import timedelta

    from poc_pharma.shared import clock
    d = signup_code_valid_days()
    return clock.now_local() + timedelta(days=d) if d > 0 else None


def _is_past(ts: Any) -> bool:
    """到期判定：NULL=不过期(存量老码)；naive 时间按应用时区理解。"""
    if not ts:
        return False
    from poc_pharma.shared import clock
    try:
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=clock.tz())
        return ts <= clock.now_local()
    except Exception:  # noqa: BLE001 - 形状不对(测试桩/脏数据)→当作不过期，拒绝口径不扩面
        return False


async def _ensure_signup_codes(conn: Any) -> None:
    """幂等建表（实测「生成失败」）：线上库没跑过迁移 → 表缺失直接炸。首次触达自建（与 schema.sql 同结构），每进程只跑一次。
    **须在事务外调。**时间戳：顺手给老库补 expires_at 列（存量老码 NULL=不过期）。"""
    if not _signup_ready.get("ok"):
        await conn.execute(_SIGNUP_DDL)
        await conn.execute("ALTER TABLE signup_codes ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ")
        _signup_ready["ok"] = True


def _signup_select_cols() -> str:
    """事务内不能跑 DDL：本进程确认过列在位才选 expires_at，否则只选 status（老口径·永不炸事务）。"""
    return "status, expires_at" if _signup_ready.get("ok") else "status"


def _signup_row_usable(row: Any) -> bool:
    """未用且未过期才算有效（过期码不改状态·只拒）。"""
    if row is None or row["status"] != "unused":
        return False
    try:
        exp = row["expires_at"]
    except (KeyError, IndexError, TypeError):
        exp = None
    return not _is_past(exp)


async def _consume_signup_code(conn: Any, code: str, account: str) -> bool:
    """在已开事务内一次性消费邀请码（行锁防并发重复用）。无效/已用/已过期 → False（调用方回滚）。"""
    code = (code or "").strip()
    if not code:
        return False
    row = await conn.fetchrow(
        f"SELECT {_signup_select_cols()} FROM signup_codes WHERE code=$1 FOR UPDATE", code)
    if not _signup_row_usable(row):
        return False
    await conn.execute(
        "UPDATE signup_codes SET status='used', used_account=$2, used_at=NOW() WHERE code=$1",
        code, (account or "")[:120])
    return True


async def signup_code_valid(code: str) -> bool:
    """快速预检：邀请码存在、未用且未过期（非原子，最终原子性在 _consume_signup_code）。"""
    code = (code or "").strip()
    if not code:
        return False
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        try:   # 事务外：顺手补列（老库自愈）；补不上不拦预检
            await _ensure_signup_codes(conn)
        except Exception as exc:  # noqa: BLE001
            print(f"[webauth] 邀请码表自愈失败(忽略): {type(exc).__name__}")
        row = await conn.fetchrow(
            f"SELECT {_signup_select_cols()} FROM signup_codes WHERE code=$1", code)
    return _signup_row_usable(row)


async def consume_signup_code(code: str, account: str) -> bool:
    """独立原子消费一张邀请码（自带事务·行锁）。供首注册等不在大事务里的路径用——防同码被用两次。"""
    code = (code or "").strip()
    if not code:
        return False
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        try:   # 事务外先自愈列（进事务后不再跑 DDL）
            await _ensure_signup_codes(conn)
        except Exception as exc:  # noqa: BLE001
            print(f"[webauth] 邀请码表自愈失败(忽略): {type(exc).__name__}")
        async with conn.transaction():
            return await _consume_signup_code(conn, code, account)


# ── 企业（药企）：老板建企业发邀请码 / 员工凭码归入 / 厂商分组总览 ──
class _RegError(Exception):
    """事务内业务失败信号：raise 它触发回滚，外层捕获转成 {'error': msg}。"""


_ENT_NAME_MAX = 80
_ENT_NAME_BAD = re.compile(r"[<>\"'`\\\x00-\x1f\x7f  ]")


def enterprise_name_problem(name: str) -> str | None:
    """企业名称写入侧字符集/长度闸：≤80 字、不许 < > \" ' ` \\ 与控制符——它会出现在厂商监控页、通知、告警里，写入处先卡一道（
    渲染侧另有 textContent/转义，两道正交）。只拦新写入，不动既有数据。"""
    n = (name or "").strip()
    if len(n) > _ENT_NAME_MAX:
        return f"企业名称最长 {_ENT_NAME_MAX} 个字"
    if _ENT_NAME_BAD.search(n):
        return "企业名称不能包含 < > \" ' ` \\ 或控制字符"
    return None


async def create_enterprise(
    name: str, boss_account: str, password: str, *, boss_name: str = "", signup_code: str = "",
) -> dict[str, Any]:
    """老板注册一家药企：建企业行(发唯一邀请码) + 建 boss 账号(role=boss/active) + 回填 boss_user_id。

    全程一个事务，任一步失败整体回滚。返回 {'ok':True,'enterprise':{...},'user':{...}}。
    """
    name = (name or "").strip()
    if not name:
        return {"error": "请填写企业名称"}
    _np = enterprise_name_problem(name)
    if _np:
        return {"error": _np}
    atype = account_type(boss_account)
    if not atype:
        return {"error": "老板账号必须是有效的手机号或邮箱"}
    _pw_prob = password_problem(password)
    if _pw_prob:
        return {"error": _pw_prob}
    from poc_pharma.db import db_client
    from poc_pharma.shared import edition
    community = edition.is_community()
    acc = boss_account.strip()
    pwhash = hash_password(password)
    # 事务内的失败分支必须 raise（不能 return）——否则 async with transaction 正常退出 = 提交，
    # 会把已消费的邀请码 / 半建的企业行误提交。统一 raise _RegError → 外层转成 {"error":...} 并已回滚。
    try:
        async with db_client.get_connection() as conn:
            async with conn.transaction():
                if await conn.fetchrow("SELECT user_id FROM app_users WHERE account=$1", acc):
                    raise _RegError("该账号已注册")
                if community:   # 社区版一套系统一家企业：第一家注册即开通，之后不再开放——否则公网上的陌生人能注册第二家、用掉主人的模型钥匙
                    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('lucia:community:first-enterprise'))")
                    if await conn.fetchrow("SELECT 1 FROM enterprises LIMIT 1"):
                        raise _RegError("这套系统已经有企业了，请向老板要企业邀请码，注册时选「凭邀请码加入」")
                # 邀请制：传了 signup_code 就必须有效未用，并在本事务内原子消费（用过作废）
                if signup_code and not await _consume_signup_code(conn, signup_code, acc):
                    raise _RegError("注册邀请码无效或已被使用")
                ent = None
                for _ in range(8):  # 邀请码唯一性：撞了重试
                    code = gen_invite_code()
                    if not await conn.fetchrow(
                        "SELECT 1 FROM enterprises WHERE invite_code=$1", code
                    ):
                        ent = await conn.fetchrow(
                            "INSERT INTO enterprises(name,invite_code,status) VALUES($1,$2,'pending') "
                            "RETURNING enterprise_id, name, invite_code, plan, status, created_at",
                            name, code,
                        )
                        break
                if ent is None:
                    raise _RegError("邀请码生成失败，请重试")
                if community:   # 没有服务方来开通：注册即开通
                    ent = await conn.fetchrow(
                        "UPDATE enterprises SET status='active' WHERE enterprise_id=$1 "
                        "RETURNING enterprise_id, name, invite_code, plan, status, created_at", ent["enterprise_id"])
                user = await conn.fetchrow(
                    "INSERT INTO app_users(account,account_type,password_hash,role,name,"
                    "enterprise_id,status,verified) VALUES($1,$2,$3,'boss',$4,$5,'active',FALSE) "
                    "RETURNING user_id, account, account_type, role, name, status, enterprise_id",
                    acc, atype, pwhash, boss_name or "老板", ent["enterprise_id"],
                )
                await conn.execute(
                    "UPDATE enterprises SET boss_user_id=$1 WHERE enterprise_id=$2",
                    user["user_id"], ent["enterprise_id"],
                )
    except _RegError as e:
        return {"error": str(e)}
    try:   # E4-1：这一版之后新开通的企业——本币没设过时按公司所在地区推（存量企业不打标 = 照旧人民币）
        from poc_pharma.shared import ent_currency
        await ent_currency.mark_new(ent["enterprise_id"])
    except Exception:  # noqa: BLE001 - 打标失败不影响开通
        pass
    return {"ok": True, "enterprise": dict(ent), "user": dict(user),
            "invite_code": ent["invite_code"]}


async def get_enterprise_by_code(invite_code: str) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    code = (invite_code or "").strip().upper()
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM enterprises WHERE invite_code=$1", code
        )
    return dict(row) if row else None


# ── 实例 token（私有化·混合远程下发）──
# 每客户实例一个 gateway_token：客户机凭它向中央 LLM 网关取大脑、向人设配置服务取知识包。
# 与 invite_code 分离（邀请码是给员工注册的、会发给一群人；实例 token 是机器对机器的密钥）。
# ── 令牌落库防泄(运营层#14c·防中央库泄露)：查询走哈希列、可读走加密列,明文不再落库。
#    懒迁移零停机:老行按明文命中→当场转哈希+加密并清明文,活跃实例下次调用自动完成迁移。
#    加密钥匙=中央 .env GW_TOKEN_ENC_KEY——库单独泄露(不带 .env)时令牌不可用。未配=legacy 明文。

def _gwtok_hash(tok: str) -> str:
    import hashlib
    return hashlib.sha256(tok.encode("utf-8")).hexdigest()


def _gwtok_key() -> bytes | None:
    raw = os.getenv("GW_TOKEN_ENC_KEY", "").strip()
    if not raw:
        return None
    import hashlib
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _gwtok_enc(tok: str) -> str | None:
    key = _gwtok_key()
    if not key:
        return None
    import base64
    import os as _os

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = _os.urandom(12)
    return base64.b64encode(nonce + AESGCM(key).encrypt(nonce, tok.encode("utf-8"), b"gwtok")).decode()


def _gwtok_dec(blob: str) -> str | None:
    key = _gwtok_key()
    if not key or not blob:
        return None
    try:
        import base64

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        raw = base64.b64decode(blob)
        return AESGCM(key).decrypt(raw[:12], raw[12:], b"gwtok").decode("utf-8")
    except Exception:  # noqa: BLE001
        return None


_GWTOK_COLS_DONE = False


async def _ensure_gwtok_cols(conn: Any) -> None:
    # 进程内只跑一次:本函数挂在网关鉴权咽喉(每次 /v1/messages 都过),而 ALTER TABLE 即便no-op 也取 ACCESS EXCLUSIVE 表锁——高
    # 并发下每次鉴权抢表级排他锁=自伤式串行。列一旦存在就永远存在,确保一次即可。
    global _GWTOK_COLS_DONE
    if _GWTOK_COLS_DONE:
        return
    try:
        await conn.execute(
            "ALTER TABLE enterprises ADD COLUMN IF NOT EXISTS gateway_token_hash VARCHAR(64)")
        await conn.execute(
            "ALTER TABLE enterprises ADD COLUMN IF NOT EXISTS gateway_token_enc TEXT")
        # 令牌哈希反查每次鉴权都走、原来无索引=全表扫；公开路径被高频打时会占满网关连接池。幂等建索引（表小·进程内只跑一次）；
        # schema.sql 同款语句给新装机。
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS enterprises_gateway_token_hash_idx "
            "ON enterprises (gateway_token_hash)")
        _GWTOK_COLS_DONE = True
    except Exception:  # noqa: BLE001
        pass


async def get_enterprise_by_gateway_token(token: str) -> dict[str, Any] | None:
    """凭实例 token 反查企业。token 区分大小写、原样比对（不像邀请码 upper）。空/查不到=None。"""
    tok = (token or "").strip()
    if not tok:
        return None
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure_gwtok_cols(conn)
        row = await conn.fetchrow(
            "SELECT * FROM enterprises WHERE gateway_token_hash=$1", _gwtok_hash(tok))
        if not row:
            row = await conn.fetchrow(
                "SELECT * FROM enterprises WHERE gateway_token=$1", tok)
            if row and _gwtok_key():
                try:   # 懒迁移(尽力而为):明文→哈希+加密,明文清空
                    await conn.execute(
                        "UPDATE enterprises SET gateway_token_hash=$1, gateway_token_enc=$2, "
                        "gateway_token=NULL WHERE enterprise_id=$3",
                        _gwtok_hash(tok), _gwtok_enc(tok), row["enterprise_id"])
                except Exception:  # noqa: BLE001
                    pass
    return dict(row) if row else None


async def issue_gateway_token(enterprise_id: int) -> str:
    """给某企业签发/轮换实例 token（写库返回明文，仅此一次可见）。撤销=置空（断该客户）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure_gwtok_cols(conn)
        for _ in range(6):  # 唯一约束撞了就重生成
            tok = "qkit_" + gen_invite_code(40)
            if _gwtok_key():
                h = _gwtok_hash(tok)
                row = await conn.fetchrow(
                    "UPDATE enterprises SET gateway_token=NULL, gateway_token_hash=$1, "
                    "gateway_token_enc=$2 WHERE enterprise_id=$3 "
                    "AND NOT EXISTS (SELECT 1 FROM enterprises WHERE gateway_token_hash=$1) "
                    "RETURNING enterprise_id", h, _gwtok_enc(tok), enterprise_id)
            else:
                row = await conn.fetchrow(
                    "UPDATE enterprises SET gateway_token=$1 WHERE enterprise_id=$2 "
                    "AND NOT EXISTS (SELECT 1 FROM enterprises WHERE gateway_token=$1) "
                    "RETURNING enterprise_id", tok, enterprise_id)
            if row:
                return tok
        raise RuntimeError("issue_gateway_token: 多次生成均冲突，请重试")


async def ensure_tunnel(enterprise_id: int) -> dict[str, Any] | None:
    """确保该企业有一条 Cloudflare 隧道（专属子域 lucia-<编号>（存量 demo1 不变）·每家唯一）。

    **幂等**：已建过（库里有 hostname+令牌）→ 直接复用，**绝不重复建**（重复建会撞 DNS）。
    没建过 → 调 cf_tunnel 程序化建隧道+配子域+建 DNS → 把 hostname+连接器令牌存回企业行，返回。
    CF 未配 / 建失败 / 任何异常 → None（回退手工流·**绝不阻断开通**）。开通/重取安装命令都走它=单一真相。
    """
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版不代建隧道
        return None
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT tunnel_hostname, tunnel_connector_token FROM enterprises "
                "WHERE enterprise_id=$1", enterprise_id)
        if row and row["tunnel_hostname"] and row["tunnel_connector_token"]:
            return {"hostname": row["tunnel_hostname"],
                    "connector_token": row["tunnel_connector_token"], "reused": True}
        from poc_pharma.shared import cf_tunnel
        if not cf_tunnel.configured():
            return None
        tun = await cf_tunnel.provision_tunnel(f"lucia-{int(enterprise_id)}")   # 子域=Lucia 品牌前缀(改名·只影响新开通·存量 demo1 域名已记库不动)
        if not tun:
            return None
        async with db_client.get_connection() as conn:
            await conn.execute(
                "UPDATE enterprises SET tunnel_hostname=$1, tunnel_connector_token=$2 "
                "WHERE enterprise_id=$3", tun["hostname"], tun["connector_token"], enterprise_id)
        return {"hostname": tun["hostname"], "connector_token": tun["connector_token"],
                "reused": False}
    except Exception as exc:  # noqa: BLE001 - 隧道是尽力而为·任何异常回退手工·绝不阻断开通/发码
        print(f"[tunnel] ensure_tunnel 失败(回退手工): {type(exc).__name__}")
        return None


async def provision_existing_enterprise(
    enterprise_id: int, *, days: int = 365, points: int = 0,
) -> dict[str, Any]:
    """一键开通一个**已存在**的企业（注册后 pending → 厂商点开通）：激活 + 盖开通标记
    + 确保有实例 token。**单一真相**：provision_instance 脚本 与 厂商后台「开通」按钮都走它。

    计费只按积分：paid_until 列不再是「服务费付到哪天」，只当「开通过」的内部标记（ensure_boot_grace 靠它判断首开·任何
    界面都不再显示成付费到期）。

    **不送积分**（决策）：`points` 默认 0——开通不白送用量额度，企业必须自己充值/兑 CDK才能用。调用方要给试用额度才显式
    传 points>0。

    **真幂等**（防重复点「开通」造成免费充值/billing 错乱）：用「有没有令牌」判定首次 vs 重复——
    - 首次开通（无令牌）：激活 + 设付费到期 + 按传入 points（默认 0）设余额 + 签发令牌。
    - 重复开通（已有令牌）：**只确保激活**，绝不重置积分/到期/不轮换令牌（改额度走充值/改付费端点）。
    """
    from datetime import date, timedelta

    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure_gwtok_cols(conn)
        row = await conn.fetchrow(
            "SELECT enterprise_id, status, gateway_token, gateway_token_enc, points_balance, "
            "paid_until FROM enterprises WHERE enterprise_id=$1", enterprise_id)
        if not row:
            return {"error": "找不到该企业"}
        if str(row["status"] or "") == "banned":
            # 永久封禁=终态：开通按钮不能变成解封后门（否则封禁只挡到下一次误点「开通」）
            return {"error": "该企业已永久封禁，不能开通"}
        first_time = not (row["gateway_token"] or row["gateway_token_enc"])
        if first_time:
            paid_until = date.today() + timedelta(days=days)
            await conn.execute(
                "UPDATE enterprises SET status='active', paid_until=$1, points_balance=$2 "
                "WHERE enterprise_id=$3", paid_until, points, enterprise_id)
            if points <= 0:
                # 开通体验缓冲（部署审计）：0 积分开通若不给缓冲窗，中央网关积分闸会把大脑+人设配置一起 402——客户装完即全哑；而 4h 缓冲
                # 只在扣分动作里才被设置，对「从未有过积分的新企业」永不触发。这里给开通缓冲窗：窗内欠账照记（负余额累积），充值后抵扣—
                # —**不是送积分**，只是别让刚装好的系统哑火。
                grace_h = int(os.getenv("NEW_ENTERPRISE_GRACE_HOURS", "72") or 72)
                await conn.execute(
                    "UPDATE enterprises SET points_grace_until = NOW() + make_interval(hours => $1) "
                    "WHERE enterprise_id=$2 AND points_grace_until IS NULL",
                    grace_h, enterprise_id)
        else:
            # 重复开通：只翻成 active，积分/到期保持原值（不免费续命/充值）
            await conn.execute(
                "UPDATE enterprises SET status='active' WHERE enterprise_id=$1", enterprise_id)
            paid_until = row["paid_until"]
    token = (row["gateway_token"] or _gwtok_dec(row["gateway_token_enc"] or "")
             or await issue_gateway_token(enterprise_id))
    return {"ok": True, "enterprise_id": enterprise_id, "gateway_token": token,
            "first_time": first_time,
            "paid_until": str(paid_until) if paid_until else None,
            "points": points if first_time else int(row["points_balance"] or 0),
            "grace_hours": (int(os.getenv("NEW_ENTERPRISE_GRACE_HOURS", "72") or 72)
                            if (first_time and points <= 0) else None)}


async def ensure_boot_grace(enterprise_id: int) -> bool:
    """兑开通码装机时补「开通体验缓冲窗」。

    顺序 bug：服务方后台「取安装命令」(boot-code) 会先签出网关令牌 →
    `provision_existing_enterprise` 以"有无令牌"判首次 → 被当成重复开通 →
    72h 宽限窗永远设不上 → 0 积分新客户装完即被网关 402 断头。

    boot-code 端点有「零副作用」契约锁不能动，故补窗挂在**兑码时刻**（客户机真装机时，
    时间语义也更准：72h 从装机起算）。条件与 provision 首开同策略且幂等：
    从未开通（无 paid_until）+ 0 积分 + 无宽限窗 才补；欠账照记、不是送积分。
    """
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT paid_until, points_balance, points_grace_until "
            "FROM enterprises WHERE enterprise_id=$1", enterprise_id)
        if (not row or row["paid_until"] is not None
                or int(row["points_balance"] or 0) > 0
                or row["points_grace_until"] is not None):
            return False
        grace_h = int(os.getenv("NEW_ENTERPRISE_GRACE_HOURS", "72") or 72)
        await conn.execute(
            "UPDATE enterprises SET points_grace_until = NOW() + make_interval(hours => $1) "
            "WHERE enterprise_id=$2 AND points_grace_until IS NULL",
            grace_h, enterprise_id)
        return True


async def register_employee(
    invite_code: str, account: str, password: str, *,
    name: str, position: str = "", id_card: str = "",
) -> dict[str, Any]:
    """员工凭企业邀请码注册：自动归入该药企，角色 default、状态 pending(待老板审批分配角色)。

    真实信息必填：姓名 + 身份证（合规存脱敏+哈希，不存明文）。职位建议填。
    """
    ent = await get_enterprise_by_code(invite_code)
    if not ent:
        return {"error": "企业邀请码无效，请向贵司管理员核对"}
    from poc_pharma.shared import edition
    if ent.get("status") == "suspended" and not edition.is_community():
        return {"error": "该企业已停用，无法加入"}
    if not (name or "").strip():
        return {"error": "请填写真实姓名"}
    if not (position or "").strip():
        return {"error": "请填写职位"}
    masked, idhash = mask_id_card(id_card), await hash_id_card(id_card)
    if not masked:                       # 身份证硬必填（实名）：缺失或格式错都拦
        return {"error": "请填写有效的 18 位身份证号（实名）"}
    r = await create_user(
        account, password, role="default", name=name.strip(),
        status="pending", enterprise_id=ent["enterprise_id"],
        position=(position or "").strip(), id_card_masked=masked, id_card_hash=idhash,
    )
    if "error" in r:
        return r
    return {"ok": True, "user": r["user"], "enterprise_name": ent["name"],
            "pending": True}


async def approve_member(
    user_id: int, role: str, *, enterprise_id: int | None = None,
) -> dict[str, Any]:
    """老板审批员工：设角色；**只有待审批的才激活**（status pending→active）。enterprise_id 给定则作用域限本企业。

    原来无条件 `status='active'`——给已注销（disabled）的人「改角色」会把账号复活。现在：已停用的不动（返回找不到）、在
    职的只改角色、待审批的改角色并激活。"""
    from poc_pharma.db import db_client
    _set = ("SET role=$1, status=CASE WHEN status='pending' THEN 'active' ELSE status END "
            "WHERE user_id=$2 AND COALESCE(status,'active') <> 'disabled'")
    async with db_client.get_connection() as conn:
        if enterprise_id is not None:
            row = await conn.fetchrow(
                f"UPDATE app_users {_set} AND enterprise_id=$3 "
                "RETURNING user_id, account, role, name, status, enterprise_id",
                role, user_id, enterprise_id,
            )
        else:
            row = await conn.fetchrow(
                f"UPDATE app_users {_set} "
                "RETURNING user_id, account, role, name, status, enterprise_id",
                role, user_id,
            )
    if not row:
        return {"error": "找不到该员工，或不属于贵司"}
    return {"ok": True, "user": dict(row)}


async def admin_reset_password(
    account: str, new_password: str, *, enterprise_id: int | None = None,
) -> dict[str, Any]:
    """老板替本企业员工重置密码（无需原密码；作用域限本企业）。"""
    _pw_prob = password_problem(new_password)
    if _pw_prob:
        return {"error": _pw_prob}
    from poc_pharma.db import db_client
    acc = (account or "").strip()
    async with db_client.get_connection() as conn:
        if enterprise_id is not None:
            row = await conn.fetchrow(
                "UPDATE app_users SET password_hash=$1 WHERE account=$2 AND enterprise_id=$3 "
                "RETURNING user_id",
                hash_password(new_password), acc, enterprise_id,
            )
        else:
            row = await conn.fetchrow(
                "UPDATE app_users SET password_hash=$1 WHERE account=$2 RETURNING user_id",
                hash_password(new_password), acc,
            )
    if not row:
        return {"error": "找不到该员工，或不属于贵司"}
    return {"ok": True, "user_id": row["user_id"]}   # 调用方据此踢掉他已登录的会话


def _public_member(row: dict[str, Any]) -> dict[str, Any]:
    """对外可见的成员字段（绝不含 password_hash / id_card_hash / 明文身份证）。"""
    return {
        "user_id": row.get("user_id"),
        "account": row.get("account"),
        "name": row.get("name", ""),
        "role": row.get("role", "default"),
        "position": row.get("position", ""),
        "status": row.get("status", ""),
        "verified": bool(row.get("verified")),
        "id_card_masked": row.get("id_card_masked", ""),
        # 是否已认领绑定飞书（开 FF_RBAC 前老板据此判断谁还没绑——没绑会被当 default 只读）。
        # 只回布尔，绝不外泄原始 open_id。
        "bound": bool((row.get("feishu_open_id") or "").strip()),
        "created_at": (row.get("created_at").isoformat()
                       if row.get("created_at") else None),
        # 时间戳：最后登录（老板看谁闲着）；没记过=None（前端随下个 tag 展示·后端先带）。
        "last_login_at": (row.get("last_login_at").isoformat()
                          if row.get("last_login_at") else None),
    }


async def list_enterprise_members(enterprise_id: int) -> list[dict[str, Any]]:
    """某药企的全部成员（老板用——本企业员工管理）。脱敏字段，无密码/明文身份证。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import account_watch
    async with db_client.get_connection() as conn:
        # 时间戳：老库先幂等补 last_login_at；补不上就选 NULL 顶位（名单主功能不受影响）。
        ll = "last_login_at" if await account_watch.ensure_cols(conn) else "NULL::timestamptz AS last_login_at"
        rows = await conn.fetch(
            "SELECT user_id, account, name, role, position, status, verified, "
            f"id_card_masked, feishu_open_id, created_at, {ll} FROM app_users WHERE enterprise_id=$1 "
            "ORDER BY created_at ASC",
            enterprise_id,
        )
        # 个人资料批：附全名+头像（员工列表显示用）。单独查、失败即不附（老库无列不连累名单）。
        extra: dict[Any, dict[str, Any]] = {}
        try:
            from poc_pharma.shared import user_profile
            erows = await conn.fetch(
                "SELECT user_id, display_name, avatar_key FROM app_users WHERE enterprise_id=$1", enterprise_id)
            extra = {r["user_id"]: {"display_name": r["display_name"] or "",
                                    "avatar": user_profile.avatar_view(r["user_id"], r["avatar_key"])}
                     for r in erows}
        except Exception:  # noqa: BLE001
            extra = {}
    out = []
    for r in rows:
        m = _public_member(dict(r))
        if extra:
            m.update(extra.get(r["user_id"], {}))
        out.append(m)
    return out


async def get_enterprise_subscription(enterprise_id: int) -> dict[str, Any]:
    """某企业的积分账户（老板「我的积分」用）：只有积分口径。

    计费只按积分（开工）：这里不再有月费 / 付费到期 / 套餐价。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT name, points_balance FROM enterprises WHERE enterprise_id=$1",
            enterprise_id)
    if not row:
        return {}
    from poc_pharma.shared import points
    pst = await points.points_state(enterprise_id)
    balance = int(row.get("points_balance") or 0)
    # 投射部署：本地库是"永远充不进的影子账本"，真实余额在中央——覆盖为中央值，让老板「我的积分」看到真实积分。拉不到中央 →
    # 回退本地显示，绝不阻断。自托管(非投射)保持本地零变化。
    if points.is_projection_client():
        central = await points.fetch_central_points_state()
        if central is not None:
            balance = int(central.get("balance", balance))
            pst = central
    return {
        "enterprise_id": enterprise_id, "name": row["name"],
        "billing": "points",                       # 唯一计费方式：按积分消耗
        "points_balance": balance,
        "points_ok": pst.get("ok", True), "points_in_grace": pst.get("in_grace", False),
        "points_grace_until": pst.get("grace_until"),
    }


# ── 厂商对企业的开关：pending(待开通)/suspended(厂商停用) 都登不进；active 才放行 ──
_ENT_STATUS = {"active", "suspended"}


async def enterprise_id_of(operator: str = "", chat_id: str = "") -> int | None:
    """解析请求归属的企业 ID：chat_id `dash:{eid}:..`(后端派生·不可伪造)优先 →再用 operator 反查 app_users。查不到/异常 →
    None（调用方据此 fail-open 放行）。供 CDK 激活门等判定用。

    双认 open_id 与 account（真根因第三层）：飞书路径 operator=ou_…，网页路径 operator=登录账号（email/手机号·后端从
    session 填·非用户可伪造）——原来只认open_id，网页端全部解析不出归属 → 多租户栈上 current_eid 恒 None → 数据层
    fail-closed→ 产品/价格/客户「系统全返回 0 条」。"""
    if chat_id and chat_id.startswith("dash:"):
        parts = chat_id.split(":")
        if len(parts) >= 3 and parts[1].isdigit():
            return int(parts[1])
    if not operator:
        return None
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT enterprise_id FROM app_users "
                "WHERE feishu_open_id=$1 OR account=$1 LIMIT 1", operator)
        return row["enterprise_id"] if row else None
    except Exception:  # noqa: BLE001
        return None


async def enterprise_status(enterprise_id: int | None) -> str | None:
    """取企业状态串(active/pending/suspended)。无 enterprise_id 或查不到→None。"""
    if not enterprise_id:
        return None
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT status FROM enterprises WHERE enterprise_id=$1", enterprise_id
        )
    from poc_pharma.shared import edition
    if row and edition.is_community():   # 待开通 / 停用 / 封禁都是服务方的动作，社区版没有服务方
        return "active"
    return row["status"] if row else None


async def enterprise_active(enterprise_id: int | None) -> bool:
    """该企业能否登录。无 enterprise_id(vendor/旧账号)或查不到→放行(防误锁)；仅 active 放行。"""
    st = await enterprise_status(enterprise_id)
    return st in (None, "active")


async def get_enterprise_name(enterprise_id: int | None) -> str | None:
    """取企业名（新客户上线通知用）。无 id/查不到/异常→None（调用方 fail-open）。"""
    if not enterprise_id:
        return None
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT name FROM enterprises WHERE enterprise_id=$1", enterprise_id
            )
        return row["name"] if row else None
    except Exception:  # noqa: BLE001
        return None


# ── 飞书认领绑定（P1-e）：网页发认领码 → 员工在飞书发「绑定 <码>」→ open_id 入账 ──
_CLAIM_PREFIX = "fsclaim:"
_CLAIM_TTL = int(os.getenv("FEISHU_CLAIM_TTL_SEC", "600"))  # 默认 10 分钟


async def issue_claim_code(account: str) -> str:
    """给已登录用户发一个一次性认领码（存 Redis，TTL 10 分钟）。员工去飞书发「绑定 <码>」。"""
    code = gen_invite_code(6)
    r = await _get_redis()
    await r.set(f"{_CLAIM_PREFIX}{code}", (account or "").strip(), ex=_CLAIM_TTL)
    return code


async def claim_code_valid(code: str) -> bool:
    """认领码是否有效（peek·不消费）。给「裸码也能绑」用：非法裸码→False→当普通消息处理。"""
    c = (code or "").strip().upper()
    if not c:
        return False
    try:
        r = await _get_redis()
        return bool(await r.get(f"{_CLAIM_PREFIX}{c}"))
    except Exception:  # noqa: BLE001 - Redis 异常→当不是认领码，走正常聊天
        return False


async def consume_claim_code(code: str) -> str | None:
    """飞书侧用认领码换回账号（一次性：取到即删）。无效/过期 → None。"""
    c = (code or "").strip().upper()
    if not c:
        return None
    r = await _get_redis()
    key = f"{_CLAIM_PREFIX}{c}"
    account = await r.get(key)
    if account:
        await r.delete(key)
    return account or None


_BIND_APP_COL_DONE = False
_UNION_COL_DONE = False   # app_users.feishu_union_id 列已确认存在（main 也会懒补）


async def bind_feishu(account: str, open_id: str, source_app_id: str = "") -> dict[str, Any]:
    """把飞书 open_id 绑到某网页账号（一个飞书身份只认一个账号：先从别处解绑再绑本账号）。

    存进我们自己的 app_users.feishu_open_id（非飞书通讯录）。返回账号的角色，供回执话术用。bug①：open_id 是**按应用的
    命名空间**（同一个人在六个 bot 眼里 open_id 各不同），这里同时记 feishu_bind_app_id=经哪个应用绑的——建群拉老板/台
    账分享按来源应用用对 token。
    """
    global _BIND_APP_COL_DONE
    oid = (open_id or "").strip()
    if not oid:
        return {"error": "缺少飞书身份"}
    acc = (account or "").strip()
    sap = (source_app_id or "").strip()
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        if not _BIND_APP_COL_DONE:
            try:  # DDL 在事务外；IF NOT EXISTS 幂等，绑定低频不抢锁
                await conn.execute(
                    "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS feishu_bind_app_id TEXT DEFAULT ''")
                _BIND_APP_COL_DONE = True
            except Exception:  # noqa: BLE001
                pass
        global _UNION_COL_DONE
        if not _UNION_COL_DONE:
            try:
                await conn.execute(
                    "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS feishu_union_id VARCHAR(120) DEFAULT ''")
                _UNION_COL_DONE = True
            except Exception:  # noqa: BLE001
                pass
        # 飞书 union_id（跨机器人认人用）跟着 open_id 一起换：失去 / 换上 open_id 的账号都先清空，同一个事务里做——
        # 否则改绑后账号上还留着前一个人的 union_id，前一个人会被认成新绑的这个人（主服务随后按事件再记新的）。
        _uni = ", feishu_union_id=''" if _UNION_COL_DONE else ""
        try:
            async with conn.transaction():
                await conn.execute(
                    f"UPDATE app_users SET feishu_open_id='', feishu_bind_app_id=''{_uni} "
                    "WHERE feishu_open_id=$1 AND account<>$2",
                    oid, acc,
                )
                row = await conn.fetchrow(
                    f"UPDATE app_users SET feishu_open_id=$1, feishu_bind_app_id=$3{_uni} WHERE account=$2 "
                    "RETURNING user_id, account, role, name, status, enterprise_id",
                    oid, acc, sap,
                )
        except Exception:  # noqa: BLE001 - 新列没建成(无 DDL 权限的老库)→退回旧单列写法，绑定不倒
            async with conn.transaction():
                await conn.execute(
                    "UPDATE app_users SET feishu_open_id='' WHERE feishu_open_id=$1 AND account<>$2",
                    oid, acc,
                )
                row = await conn.fetchrow(
                    "UPDATE app_users SET feishu_open_id=$1 WHERE account=$2 "
                    "RETURNING user_id, account, role, name, status, enterprise_id",
                    oid, acc,
                )
    if not row:
        return {"error": "账号不存在"}
    return {"ok": True, "user": dict(row)}


async def bind_feishu_by_code(code: str, open_id: str, source_app_id: str = "") -> dict[str, Any]:
    """飞书侧一步到位：认领码 → 账号 → 绑 open_id（记录经手应用）。码无效→error；成功→{ok,user}。"""
    account = await consume_claim_code(code)
    if not account:
        return {"error": "认领码无效或已过期，请在中控台重新获取"}
    return await bind_feishu(account, open_id, source_app_id)


async def bind_wecom(account: str, userid: str) -> dict[str, Any]:
    """把企业微信 userid 绑到某网页账号（一个企微身份只认一个账号：先从别处解绑再绑本账号）。

    与 bind_feishu 同构，写 app_users.wecom_userid（第二 IM 通道）。
    """
    uid = (userid or "").strip()
    if not uid:
        return {"error": "缺少企业微信身份"}
    acc = (account or "").strip()
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE app_users SET wecom_userid='' WHERE wecom_userid=$1 AND account<>$2",
                uid, acc,
            )
            row = await conn.fetchrow(
                "UPDATE app_users SET wecom_userid=$1 WHERE account=$2 "
                "RETURNING user_id, account, role, name, status, enterprise_id",
                uid, acc,
            )
    if not row:
        return {"error": "账号不存在"}
    return {"ok": True, "user": dict(row)}


async def bind_wecom_by_code(code: str, userid: str) -> dict[str, Any]:
    """企业微信侧一步到位：认领码（与飞书同一张）→ 账号 → 绑 wecom_userid。"""
    account = await consume_claim_code(code)
    if not account:
        return {"error": "认领码无效或已过期，请在中控台重新获取"}
    return await bind_wecom(account, userid)


async def any_user_exists() -> bool:
    """系统里有没有任何账号——注册引导用：第一个注册的人=老板(boss)，之后须老板建号。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        return await conn.fetchrow("SELECT 1 FROM app_users LIMIT 1") is not None


async def get_user(account: str) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow("SELECT * FROM app_users WHERE account=$1", (account or "").strip())
    return dict(row) if row else None


async def authenticate(account: str, password: str) -> dict[str, Any] | None:
    """账号+密码核对。禁用/不存在/密码错 → None。

    #5(登录高并发)：scrypt(N=2¹⁴) 一次 ~50-100ms 且是同步 CPU 活——原来直接在事件循环里跑,同企业多员工同一瞬间登录会串
    行卡顿,连聊天/飞书 bot 一起顿。移线程池:并发登录真并行,事件循环不再被卡。价格红线/隔离正交。"""
    import asyncio as _aio
    u = await get_user(account)
    if not u or u.get("status") == "disabled":
        return None
    if not await _aio.to_thread(verify_password, password, str(u.get("password_hash", ""))):
        return None
    return u


async def change_password(account: str, old_password: str, new_password: str) -> dict[str, Any]:
    """登录态自助改密：必须验原密码。"""
    _pw_prob = password_problem(new_password)
    if _pw_prob:
        return {"error": _pw_prob}
    if not await authenticate(account, old_password):
        return {"error": "原密码不正确"}
    await _store_password(account, new_password)
    return {"ok": True}


async def set_password(account: str, new_password: str) -> dict[str, Any]:
    """忘记密码找回用（调用方须先验过手机/邮箱验证码）。不验原密码。"""
    _pw_prob = password_problem(new_password)
    if _pw_prob:
        return {"error": _pw_prob}
    if not await get_user(account):
        return {"error": "账号不存在"}
    await _store_password(account, new_password)
    return {"ok": True}


async def _store_password(account: str, new_password: str) -> None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await conn.execute(
            "UPDATE app_users SET password_hash=$1 WHERE account=$2",
            hash_password(new_password), (account or "").strip(),
        )


# ── 会话（Redis；登录发 token、可吊销）──
async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis
        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True,
        )
    return _redis


def session_sid(token: str) -> str:
    """会话的公开编号（令牌哈希前 16 位）：「活跃会话」列表/单个退出用，令牌本身绝不下发。"""
    return hashlib.sha256(("qk-sess:" + (token or "")).encode()).hexdigest()[:16]


async def create_session(user: dict[str, Any], extra: dict[str, Any] | None = None) -> str:
    """登录成功→发随机会话 token（存 Redis，带 TTL）。token 放 httpOnly cookie。

    created_at：签发时刻——「在所有设备上退出登录」写作废水位，早于水位签发的一律失效。extra：附加字段（如 dh=设备号哈
    希，受信任设备判定用）——只许白名单键，绝不覆盖身份/角色字段。
    """
    import time as _time
    token = secrets.token_urlsafe(32)
    data: dict[str, Any] = {
        "user_id": user.get("user_id"),
        "account": user.get("account"),
        "role": user.get("role", "default"),
        "name": user.get("name", ""),
        "open_id": user.get("feishu_open_id", ""),
        "enterprise_id": user.get("enterprise_id"),
        "created_at": _time.time(),
    }
    for k, v in (extra or {}).items():
        if k in ("dh", "reauth_at"):
            data[k] = v
    r = await _get_redis()
    await r.set(f"{_SESS_PREFIX}{token}", json.dumps(data), ex=_SESSION_TTL)
    return token


# 会话里允许事后改写的字段（二次验证批）：reauth_at=最近一次验过身的时刻（高危操作 10 分钟窗）；tfa_setup=登录时被「老
# 板强制二次验证」标记为须先去开启。身份/角色字段绝不在此列。
_SESSION_PATCH_KEYS = ("reauth_at", "tfa_setup")


async def update_session(token: str | None, **fields: Any) -> bool:
    """改写会话里的白名单字段（值为 None=删掉该字段），保留剩余 TTL。会话不存在 → False。"""
    if not token:
        return False
    r = await _get_redis()
    key = f"{_SESS_PREFIX}{token}"
    raw = await r.get(key)
    if not raw:
        return False
    try:
        sess = json.loads(raw)
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(sess, dict):
        return False
    for k, v in fields.items():
        if k not in _SESSION_PATCH_KEYS:
            continue
        if v is None:
            sess.pop(k, None)
        else:
            sess[k] = v
    try:
        ttl = int(await r.ttl(key) or 0)
    except Exception:  # noqa: BLE001
        ttl = 0
    await r.set(key, json.dumps(sess), ex=ttl if ttl > 0 else _SESSION_TTL)
    return True


async def get_session(token: str | None) -> dict[str, Any] | None:
    """凭 token 取会话(谁、什么角色)。无/过期/已被「全部退出」作废 → None。"""
    if not token:
        return None
    r = await _get_redis()
    raw = await r.get(f"{_SESS_PREFIX}{token}")
    if not raw:
        return None
    try:
        sess = json.loads(raw)
    except Exception:  # noqa: BLE001
        return None
    # 作废水位（全部退出）：早于水位签发的会话（含功能上线前没有 created_at 的老会话）一律失效
    try:
        uid = sess.get("user_id") if isinstance(sess, dict) else None
        if uid is not None:
            mn = await r.get(f"qk_sess_min:{uid}")
            if mn and float(sess.get("created_at") or 0) < float(mn):
                await r.delete(f"{_SESS_PREFIX}{token}")
                return None
    except Exception:  # noqa: BLE001 - 水位读不到不误杀正常会话
        pass
    return sess


async def revoke_session(token: str | None) -> None:
    """登出/吊销（顺手从本人的「活跃会话」台账里摘掉·台账摘不掉不影响吊销）。"""
    if not token:
        return
    r = await _get_redis()
    try:
        raw = await r.get(f"{_SESS_PREFIX}{token}")
        uid = json.loads(raw).get("user_id") if raw else None
        if uid is not None:
            await r.hdel(f"qk_usess:{uid}", session_sid(token))
    except Exception:  # noqa: BLE001
        pass
    await r.delete(f"{_SESS_PREFIX}{token}")
