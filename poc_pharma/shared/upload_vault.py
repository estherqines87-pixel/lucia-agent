"""对话中枢上传的原件加密留存 7 天。

起因：对话中枢收到文件只读一遍、提取内容后就把原件丢掉——想就同一份图纸 / 文件再追问时原件已经没了。
折中：原件**加密**留 7 天，只有上传者本人能看、能重新读取、能提前删除。

存哪：客户自己服务器硬盘上的专用目录（独立 Docker 卷，只挂 main·`UPLOAD_VAULT_DIR`，默认 /var/lib/qk/upload_vault）；
  每家企业一个子目录 `e<企业号>/`（托管多租户按企业分开·单租户就是一个子目录）；**不放缓存库**（内存小、满了会挤掉、大文件撑爆）。
  磁盘路径只有随机编号（128 位十六进制），原文件名不进路径。
加密：每个文件单独一把钥匙（主钥匙 CONVO_ENC_KEY → field_crypto.subkey 派生 → 每文件随机盐再派生），AES-256-GCM 分块
  （4MB 一块·每文件随机 nonce 前缀 + 块序号·末块单独标记=截断 / 调换顺序都解不开）；原文件名用同一把子钥匙单独加密存库。
  **没钥匙就不存**——行为与原来完全一样（只读一遍），日志里记一次。
登记：数据库 chat_upload_vault（迁移 0026·代码首次读写也幂等建表）只有登记信息，文件本身不在库里；
  内容校验值是带钥匙的 HMAC-SHA256（库被拖走也没法拿已知文件去比对「谁传过这份」），同一人同一份文件 7 天内只存一份。
谁能用：只按会话本人（user_id）+ 企业过滤；别人的编号一律「不在了」（不区分「不是你的」与「不存在」，猜编号没有信号）。
  老板也看不到别人的文件。共享令牌 / 厂商账号不存。
删除：满 7 天由 main 生命周期循环自动删（每小时一趟·`UPLOAD_VAULT_SWEEP_SEC`）；可提前删；删除账户时连带删
  （account_lifecycle.execute_deletion → forget_user）。删 = 先在库里标删除时间（谁抢到谁删文件·并发删只删一次）再删磁盘文件，
  文件名与校验值同时清空；登记行保留 30 天后彻底清掉。
不进备份：备份脚本只导数据库 / 缓存库 / 素材目录（/var/spool/qk/content），这个卷不在任何备份里。容量：每企业总量上限
`UPLOAD_VAULT_MAX_GB`（默认 5）——存新文件超了只删**本人**最旧的（审计起·本人的删光也放不下＝这份不留存、绝不删别人的）；
磁盘余量低于 `UPLOAD_VAULT_MIN_FREE_MB`（默认 1024）就这次不存。单文件沿用对话上传的上限。
换钥匙：旧文件新钥匙解不开 → 列表里显示「已无法读取」，点重新读取照实说并当场清理；到期照常自动删。
总开关：`UPLOAD_VAULT=0` 整个关（上传照常·只是不存原件）。

同事生成的文件：对话中枢里同事产出的表格 / 图片 / 文档（shared/output_files 打包随回复带回）在 main 转给浏览器之前也存
  一份进这里——**同一张登记表、同一套加密与目录**，只多一个字段 origin 区分：upload=上传原件（默认·原有行全是它）/
  output=同事生成。生成的文件默认留 90 天（`OUTPUT_FILES_KEEP_DAYS`·0=不存），跟对话一起删：界面删会话（forget_convs）、
  删除账户（forget_user 本来就不分来源）、企业保留期（purge_outputs_for）；企业总量上限把两种都算进去（超了只删本人最
  旧的）。「最近 7 天上传的文件」列表 / 重新读取 / 计算沙箱取原件只认上传原件，生成的文件只经 read_output 按编号取。取
  不到时：别人的 / 别的企业的 / 编号不存在 → 404（与上传原件同口径·不给信号）；自己的但过期 / 删了 → 410。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

RETENTION_DAYS = 7
CHUNK = 4 * 1024 * 1024
_MAGIC = b"LUV1"
_SALT_LEN = 16
_PREFIX_LEN = 8
_HDR_LEN = len(_MAGIC) + _SALT_LEN + _PREFIX_LEN + 4
_TAG = 16
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_CONV_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,80}$")
_PURPOSE = "chat-upload-vault-v1"
UPLOAD = "upload"     # origin：上传原件（原有行的默认值）
OUTPUT = "output"     # origin：同事生成的文件
OUTPUT_KEEP_DAYS_DEFAULT = 90
DELETED_ROW_KEEP_DAYS = 30
ORPHAN_GRACE_SEC = 3600
CONV_DEL_SKEW_SEC = 86400   # 删会话时刻来自浏览器时钟：往后放宽一天，浏览器时钟慢几分钟时刚生成的文件也一起删

# 给用户看的固定文案（经 td() 直出界面·英 / 马词典里都有·锁 test_upload_vault_1106）
MSG: dict[str, str] = {
    "not_found": "这份文件已不在了（可能已到期自动删除）",
    "unreadable": "这份文件已无法读取，已为你清理",
    "off": "这台服务器暂未开启原件保存，上传的文件只读取一次、不保存",
    "personal": "请使用个人账号登录后再查看",
    "output_gone": "文件已过期或已被删除",
    # 对话里分片发的大视频也按这里的规矩留存——太大的不整份读进内存（视频 / 录音走按路径重读）
    "too_big": "这份文件太大，不能整份读进来",
}


class VaultError(Exception):
    """给用户看的错误（message=人话·status=建议的 HTTP 状态）。"""

    def __init__(self, key: str, status: int) -> None:
        super().__init__(MSG[key])
        self.key = key
        self.message = MSG[key]
        self.status = status


# ── 配置 ─────────────────────────────────────────────────────────────────────
def enabled() -> bool:
    return os.getenv("UPLOAD_VAULT", "1").strip() != "0"


def root() -> Path:
    return Path(os.getenv("UPLOAD_VAULT_DIR", "/var/lib/qk/upload_vault"))


def cap_bytes() -> int:
    try:
        gb = float(os.getenv("UPLOAD_VAULT_MAX_GB", "5"))
    except ValueError:
        gb = 5.0
    return max(0, int(gb * 1024 * 1024 * 1024))


def _min_free() -> int:
    try:
        return max(0, int(os.getenv("UPLOAD_VAULT_MIN_FREE_MB", "1024"))) * 1024 * 1024
    except ValueError:
        return 1024 * 1024 * 1024


def output_keep_days() -> int:
    """同事生成的文件留几天（`OUTPUT_FILES_KEEP_DAYS`·默认 90·0=不存·坏值按默认）。"""
    try:
        return max(0, int(os.getenv("OUTPUT_FILES_KEEP_DAYS", str(OUTPUT_KEEP_DAYS_DEFAULT))))
    except ValueError:
        return OUTPUT_KEEP_DAYS_DEFAULT


def _sweep_sec() -> int:
    try:
        return int(os.getenv("UPLOAD_VAULT_SWEEP_SEC", "3600"))
    except ValueError:
        return 3600


_logged: set[str] = set()


def _log_once(kind: str, msg: str) -> None:
    """同一类情况只在日志里记一次（没钥匙 / 目录不可写这类每次上传都会碰到的）。"""
    if kind in _logged:
        return
    _logged.add(kind)
    print(f"[upload_vault] {msg}")


# ── 钥匙 ─────────────────────────────────────────────────────────────────────
def _subkey() -> bytes | None:
    from poc_pharma.shared import field_crypto
    return field_crypto.subkey(_PURPOSE)


def key_fp(sub: bytes) -> str:
    """当前钥匙的指纹（登记进库·换了钥匙一比就知道旧文件解不开·指纹推不出钥匙）。"""
    return hmac.new(sub, b"fingerprint", hashlib.sha256).hexdigest()[:16]


def _derive(sub: bytes, info: bytes, salt: bytes | None = None) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(sub)


def content_mac(sub: bytes, raw: bytes) -> str:
    return hmac.new(_derive(sub, b"content-mac"), raw, hashlib.sha256).hexdigest()


def content_mac_file(sub: bytes, path: Path, block: int = 8 * 1024 * 1024) -> str:
    """同 content_mac，按文件边读边算（大视频不进内存）。与对整份字节算的结果逐位相同。"""
    h = hmac.new(_derive(sub, b"content-mac"), b"", hashlib.sha256)
    with open(path, "rb") as f:
        while True:
            b = f.read(block)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def encrypt_name(sub: bytes, vault_id: str, name: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    ct = AESGCM(_derive(sub, b"name")).encrypt(nonce, (name or "").encode("utf-8"), vault_id.encode("ascii"))
    return "v1:" + base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def decrypt_name(sub: bytes, vault_id: str, blob: str) -> str | None:
    if not blob or not blob.startswith("v1:"):
        return None
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        raw = base64.urlsafe_b64decode(blob[3:].encode("ascii"))
        return AESGCM(_derive(sub, b"name")).decrypt(raw[:12], raw[12:], vault_id.encode("ascii")).decode("utf-8")
    except Exception:  # noqa: BLE001 钥匙换了 / 数据坏了
        return None


# ── 文件格式（分块 AES-256-GCM）───────────────────────────────────────────────
def _aad(header: bytes, i: int, final: bool) -> bytes:
    return header + i.to_bytes(4, "big") + (b"\x01" if final else b"\x00")


def _file_key(sub: bytes, salt: bytes, vault_id: str) -> bytes:
    return _derive(sub, b"file:" + vault_id.encode("ascii"), salt=salt)


def _encrypt_stream(path: Path, n: int, pieces: Any, sub: bytes, vault_id: str, chunk: int) -> int:
    """按块加密写到 path（先写同目录临时文件再原子改名·半截文件永远不会被当成成品）。pieces=依次给出每块明文的迭代器
    （共 max(1, ceil(n/chunk)) 块·最后一块可以短）；块数或总长对不上 → OSError（源文件中途变了）。返回落盘字节数。"""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, prefix = secrets.token_bytes(_SALT_LEN), secrets.token_bytes(_PREFIX_LEN)
    header = _MAGIC + salt + prefix + chunk.to_bytes(4, "big")
    aes = AESGCM(_file_key(sub, salt, vault_id))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{vault_id}.tmp")
    count = max(1, -(-n // chunk))
    written = 0
    total = 0
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(header)
            written += len(header)
            it = iter(pieces)
            for i in range(count):
                piece = next(it, b"")
                total += len(piece)
                ct = aes.encrypt(prefix + i.to_bytes(4, "big"), piece, _aad(header, i, i == count - 1))
                f.write(ct)
                written += len(ct)
            if total != n or next(it, b""):
                raise OSError("source changed while encrypting")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return written


def encrypt_to(path: Path, raw: bytes, sub: bytes, vault_id: str, chunk: int = CHUNK) -> int:
    """把 raw 加密写到 path。返回落盘字节数。"""
    n = len(raw)
    mv = memoryview(raw)
    return _encrypt_stream(path, n, (bytes(mv[i * chunk:(i + 1) * chunk]) for i in range(max(1, -(-n // chunk)))),
                           sub, vault_id, chunk)


def encrypt_file_to(path: Path, src: Path, sub: bytes, vault_id: str, chunk: int = CHUNK) -> int:
    """把磁盘上的 src 按块边读边加密写到 path（大视频不进内存·格式与 encrypt_to 完全相同）。"""
    n = os.path.getsize(src)

    def _pieces() -> Any:
        with open(src, "rb") as f:
            while True:
                b = f.read(chunk)
                if not b:
                    return
                yield b

    return _encrypt_stream(path, n, _pieces(), sub, vault_id, chunk)


class Unreadable(Exception):  # noqa: N818 - 语义=「解不开」
    """文件解不开（钥匙换了 / 被改过 / 被截断 / 格式不对）。"""


def _decrypt_iter(path: Path, sub: bytes, vault_id: str) -> Any:
    """逐块解密，依次给出明文块（任何一块解不开 / 被截断 / 顺序被调换 → Unreadable）。"""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    with open(path, "rb") as f:
        header = f.read(_HDR_LEN)
        if len(header) != _HDR_LEN or header[:4] != _MAGIC:
            raise Unreadable("bad header")
        salt = header[4:4 + _SALT_LEN]
        prefix = header[4 + _SALT_LEN:4 + _SALT_LEN + _PREFIX_LEN]
        chunk = int.from_bytes(header[-4:], "big")
        if not (1024 <= chunk <= 64 * 1024 * 1024):
            raise Unreadable("bad chunk size")
        aes = AESGCM(_file_key(sub, salt, vault_id))
        block = chunk + _TAG
        cur = f.read(block)
        i = 0
        while True:
            nxt = f.read(block) if len(cur) == block else b""
            final = not nxt
            if len(cur) < _TAG:
                raise Unreadable("truncated")
            try:
                yield aes.decrypt(prefix + i.to_bytes(4, "big"), cur, _aad(header, i, final))
            except InvalidTag as exc:
                raise Unreadable("tag") from exc
            if final:
                break
            cur, i = nxt, i + 1


def decrypt_from(path: Path, sub: bytes, vault_id: str) -> bytes:
    return b"".join(_decrypt_iter(path, sub, vault_id))


def decrypt_to_file(path: Path, sub: bytes, vault_id: str, out: Path) -> int:
    """解密写到 out（大视频按块解、不进内存）。解不开 → Unreadable 且 out 不留半截。返回明文字节数。"""
    n = 0
    try:
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            for piece in _decrypt_iter(path, sub, vault_id):
                f.write(piece)
                n += len(piece)
    except BaseException:
        try:
            out.unlink()
        except OSError:
            pass
        raise
    return n


def _path(eid: Any, vault_id: str) -> Path:
    """磁盘路径：只由企业号（整数）与随机编号（32 位十六进制）拼成——任何外来字符串都进不了路径。"""
    if not _ID_RE.match(vault_id or ""):
        raise ValueError("bad vault id")
    e = int(eid) if eid is not None else 0
    if e < 0:
        raise ValueError("bad enterprise id")
    base = root().resolve()
    p = (base / f"e{e}" / vault_id[:2] / f"{vault_id}.luv").resolve()
    if base not in p.parents:
        raise ValueError("path escapes vault root")
    return p


def _root_ok() -> bool:
    """保存目录可用：存在、可写、并且是单独挂进来的卷（防没挂卷时写进容器自身那层·重建即丢还占系统盘）。"""
    r = root()
    try:
        r.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        _log_once("root", f"原件保存目录 {r} 建不出来——本次只读一遍不保存（检查编排是否挂了 upload_vault 卷）")
        return False
    if not os.access(r, os.W_OK | os.X_OK):
        _log_once("root_w", f"原件保存目录 {r} 不可写——本次只读一遍不保存")
        return False
    if not os.path.ismount(r) and os.getenv("UPLOAD_VAULT_ALLOW_UNMOUNTED", "0") != "1":
        _log_once("mount", f"原件保存目录 {r} 不是单独挂进来的卷——不保存（防写进容器自身）")
        return False
    return True


def _unlink(eid: Any, vault_id: str) -> None:
    try:
        _path(eid, vault_id).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


# ── 登记表（Postgres·可替换后端·单测用内存版）──────────────────────────────────
_DDL = (
    "CREATE TABLE IF NOT EXISTS chat_upload_vault ("
    " vault_id TEXT PRIMARY KEY, enterprise_id INTEGER, owner_uid INTEGER NOT NULL,"
    " conv_id TEXT NOT NULL DEFAULT '', name_enc TEXT NOT NULL DEFAULT '', mime TEXT NOT NULL DEFAULT '',"
    " size_bytes BIGINT NOT NULL DEFAULT 0, sha256_keyed TEXT NOT NULL DEFAULT '', key_fp TEXT NOT NULL DEFAULT '',"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL,"
    " deleted_at TIMESTAMPTZ, delete_reason TEXT NOT NULL DEFAULT '')",
    "CREATE INDEX IF NOT EXISTS idx_chat_upload_vault_owner ON chat_upload_vault"
    " (owner_uid, created_at DESC) WHERE deleted_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_chat_upload_vault_ent ON chat_upload_vault"
    " (enterprise_id, created_at) WHERE deleted_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_chat_upload_vault_exp ON chat_upload_vault (expires_at) WHERE deleted_at IS NULL",
    # 迁移 0029：区分上传原件 / 同事生成（原有行=上传原件）
    "ALTER TABLE chat_upload_vault ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'upload'",
)
_COLS = ("vault_id", "enterprise_id", "owner_uid", "conv_id", "name_enc", "mime", "size_bytes",
         "sha256_keyed", "key_fp", "created_at", "expires_at", "origin")
_GONE = "deleted_at=now(), delete_reason=$2, name_enc='', sha256_keyed=''"


def _lock_key(eid: Any) -> int:
    """同一企业存原件串行用的咨询锁号（高位固定前缀 + 企业号低 24 位·落在 bigint 范围内）。"""
    return (0x51554C56 << 24) | ((int(eid) if eid is not None else 0) & 0xFFFFFF)


class _PgBackend:
    _ddl_done = False

    @staticmethod
    def _conn() -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if _PgBackend._ddl_done:
            return
        try:
            # 排队 + 逐句；最后那句补列（origin·迁移 0029）先于前面三句建索引执行（语句不变）
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, _DDL, label="上传原件")
            _PgBackend._ddl_done = True
        except Exception as exc:  # noqa: BLE001
            print(f"[upload_vault] 建表失败(忽略): {type(exc).__name__}")

    async def find_dup(self, eid: Any, uid: int, mac: str, fp: str) -> str | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "SELECT vault_id FROM chat_upload_vault WHERE owner_uid=$1 AND enterprise_id IS NOT DISTINCT FROM $2"
                " AND sha256_keyed=$3 AND key_fp=$4 AND origin='upload' AND deleted_at IS NULL AND expires_at > now()"
                " ORDER BY created_at DESC LIMIT 1", int(uid), eid, mac, fp)
        return str(v) if v else None

    async def refresh(self, vault_id: str, uid: int, conv: str, expires_at: datetime, name_enc: str, mime: str) -> bool:
        """同一人 7 天内又传了同一份：不再存第二份，只把这份当成刚传的（时间 / 到期 / 文件名 / 会话号换新）。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchval(
                "UPDATE chat_upload_vault SET created_at=now(), expires_at=$3,"
                " conv_id=CASE WHEN $4='' THEN conv_id ELSE $4 END, name_enc=$5, mime=$6"
                " WHERE vault_id=$1 AND owner_uid=$2 AND deleted_at IS NULL RETURNING vault_id",
                vault_id, int(uid), expires_at, conv, name_enc, mime)
        return bool(r)

    async def insert_with_cap(self, row: dict[str, Any], cap: int) -> list[dict[str, Any]] | None:
        """同一企业串行（事务级咨询锁）：企业总量放不下时**只删本人**最旧的（原件 / 生成的文件都算）直到放得下，再登记新的。返回
        被挤掉的行；本人的全删了也放不下（企业空间被别人占满）→ None＝这一份不留存、谁的都不删（原来按创建时间删同企业
        最旧的——别人传一个大文件，能把你还在用的原件挤掉）。"""
        eid = row["enterprise_id"]
        async with self._conn() as conn:
            await self._ensure(conn)
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock($1)", _lock_key(eid))
                used = int(await conn.fetchval(
                    "SELECT COALESCE(SUM(size_bytes),0) FROM chat_upload_vault"
                    " WHERE enterprise_id IS NOT DISTINCT FROM $1 AND deleted_at IS NULL", eid) or 0)
                evicted: list[dict[str, Any]] = []
                need = used + int(row["size_bytes"]) - cap
                if need > 0:
                    rows = await conn.fetch(
                        "SELECT vault_id, size_bytes FROM chat_upload_vault WHERE enterprise_id IS NOT DISTINCT FROM $1"
                        " AND owner_uid=$2 AND deleted_at IS NULL ORDER BY created_at ASC, vault_id ASC",
                        eid, int(row["owner_uid"]))
                    if sum(int(r["size_bytes"]) for r in rows) < need:
                        return None   # 本人的全删了也放不下：不删任何人的，这一份不留存
                    ids: list[str] = []
                    freed = 0
                    for r in rows:
                        if freed >= need:
                            break
                        ids.append(str(r["vault_id"]))
                        freed += int(r["size_bytes"])
                    if ids:
                        gone = await conn.fetch(
                            f"UPDATE chat_upload_vault SET {_GONE} WHERE vault_id = ANY($1::text[])"
                            " AND deleted_at IS NULL RETURNING vault_id, enterprise_id", ids, "capacity")
                        evicted = [dict(g) for g in gone]
                cols = ", ".join(_COLS)
                ph = ", ".join(f"${i + 1}" for i in range(len(_COLS)))
                await conn.execute(f"INSERT INTO chat_upload_vault({cols}) VALUES({ph})", *[row[c] for c in _COLS])
        return evicted

    async def get_live(self, vault_id: str, eid: Any, uid: int, origin: str = UPLOAD) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow(
                "SELECT * FROM chat_upload_vault WHERE vault_id=$1 AND owner_uid=$2"
                " AND enterprise_id IS NOT DISTINCT FROM $3 AND origin=$4 AND deleted_at IS NULL AND expires_at > now()",
                vault_id, int(uid), eid, origin)
        return dict(r) if r else None

    async def get_owned(self, vault_id: str, eid: Any, uid: int, origin: str) -> bool:
        """本人这份（不管过没过期、删没删·登记行还没清掉）在不在——只用来区分「过期 / 删了（410）」与「不是你的 / 没有（404）」。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "SELECT 1 FROM chat_upload_vault WHERE vault_id=$1 AND owner_uid=$2"
                " AND enterprise_id IS NOT DISTINCT FROM $3 AND origin=$4", vault_id, int(uid), eid, origin)
        return bool(v)

    async def list_live(self, eid: Any, uid: int, origin: str = UPLOAD) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT * FROM chat_upload_vault WHERE owner_uid=$1 AND enterprise_id IS NOT DISTINCT FROM $2"
                " AND origin=$3 AND deleted_at IS NULL AND expires_at > now() ORDER BY created_at DESC LIMIT 200",
                int(uid), eid, origin)
        return [dict(r) for r in rows]

    async def mark_deleted(self, vault_id: str, reason: str, *, eid: Any = None, uid: int | None = None,
                           any_owner: bool = False) -> dict[str, Any] | None:
        """标删除（只有从「在」变成「删」的那一次返回行——并发删只有一个调用方去删文件）。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            if any_owner:
                r = await conn.fetchrow(
                    f"UPDATE chat_upload_vault SET {_GONE} WHERE vault_id=$1 AND deleted_at IS NULL"
                    " RETURNING vault_id, enterprise_id", vault_id, reason)
            else:
                r = await conn.fetchrow(
                    f"UPDATE chat_upload_vault SET {_GONE} WHERE vault_id=$1 AND owner_uid=$3"
                    " AND enterprise_id IS NOT DISTINCT FROM $4 AND deleted_at IS NULL"
                    " RETURNING vault_id, enterprise_id", vault_id, reason, int(uid or 0), eid)
        return dict(r) if r else None

    async def delete_owner(self, uid: int, reason: str) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"UPDATE chat_upload_vault SET {_GONE} WHERE owner_uid=$1 AND deleted_at IS NULL"
                " RETURNING vault_id, enterprise_id", int(uid), reason)
        return [dict(r) for r in rows]

    async def delete_conv_outputs(self, eid: Any, uid: int, items: list[tuple[str, float]]) -> list[dict[str, Any]]:
        """界面删会话：本人这些会话里、删除时刻（+ 时钟放宽）之前生成的文件（会话号日后被重新用上时之后的新文件不受影响）。"""
        if not items:
            return []
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "UPDATE chat_upload_vault v SET deleted_at=now(), delete_reason=$2, name_enc='', sha256_keyed=''"
                " FROM unnest($3::text[], $4::double precision[]) AS d(conv, ms)"
                " WHERE v.owner_uid=$5 AND v.enterprise_id IS NOT DISTINCT FROM $1 AND v.origin='output'"
                " AND v.conv_id=d.conv AND v.created_at <= to_timestamp(d.ms / 1000.0 + $6) AND v.deleted_at IS NULL"
                " RETURNING v.vault_id, v.enterprise_id",
                eid, "conv_deleted", [c for c, _ in items], [float(ms) for _, ms in items], int(uid), float(CONV_DEL_SKEW_SEC))
        return [dict(r) for r in rows]

    async def purge_outputs(self, eid: int | None, days: int) -> list[dict[str, Any]]:
        """企业保留期：这家企业生成满 days 天的文件（eid=None＝本机全部·单租户 Argus 一键删除用）。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"UPDATE chat_upload_vault SET {_GONE} WHERE ($1::int IS NULL OR enterprise_id=$1) AND origin='output'"
                " AND created_at < now() - make_interval(days => $3) AND deleted_at IS NULL"
                " RETURNING vault_id, enterprise_id", int(eid) if eid is not None else None, "retention", int(days))
        return [dict(r) for r in rows]

    async def delete_expired(self, limit: int = 500) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"UPDATE chat_upload_vault SET {_GONE} WHERE vault_id IN (SELECT vault_id FROM chat_upload_vault"
                " WHERE deleted_at IS NULL AND expires_at <= now() ORDER BY expires_at LIMIT $1)"
                " AND deleted_at IS NULL RETURNING vault_id, enterprise_id", int(limit), "expired")
        return [dict(r) for r in rows]

    async def live_ids(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT vault_id FROM chat_upload_vault WHERE vault_id = ANY($1::text[]) AND deleted_at IS NULL", ids)
        return {str(r["vault_id"]) for r in rows}

    async def purge_rows(self, days: int) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.execute(
                "DELETE FROM chat_upload_vault WHERE deleted_at IS NOT NULL AND deleted_at < now() - make_interval(days => $1)",
                int(days))
        try:
            return int(str(r).split()[-1])
        except (ValueError, IndexError):
            return 0

    async def live_expiry(self, eid: Any, uid: int, ids: list[str]) -> dict[str, datetime]:
        if not ids:
            return {}
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT vault_id, expires_at FROM chat_upload_vault WHERE vault_id = ANY($1::text[]) AND owner_uid=$2"
                " AND enterprise_id IS NOT DISTINCT FROM $3 AND deleted_at IS NULL AND expires_at > now()",
                ids, int(uid), eid)
        return {str(r["vault_id"]): r["expires_at"] for r in rows}

    async def claim(self, eid: Any, uid: int, ids: list[str], conv: str) -> int:
        if not ids:
            return 0
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.execute(
                "UPDATE chat_upload_vault SET conv_id=$4 WHERE vault_id = ANY($1::text[]) AND owner_uid=$2"
                " AND enterprise_id IS NOT DISTINCT FROM $3 AND conv_id='' AND deleted_at IS NULL", ids, int(uid), eid, conv)
        try:
            return int(str(r).split()[-1])
        except (ValueError, IndexError):
            return 0

    async def rebind(self, eid: Any, uid: int, ids: list[str], conv: str) -> int:
        if not ids:
            return 0
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.execute(
                "UPDATE chat_upload_vault SET conv_id=$4 WHERE vault_id = ANY($1::text[]) AND owner_uid=$2"
                " AND enterprise_id IS NOT DISTINCT FROM $3 AND deleted_at IS NULL AND conv_id <> $4", ids, int(uid), eid, conv)
        try:
            return int(str(r).split()[-1])
        except (ValueError, IndexError):
            return 0


class MemBackend:
    """内存版（单测用·与 _PgBackend 同接口同语义：按本人 + 企业过滤、只有第一次标删除返回行、同企业串行）。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    def _live(self, r: dict[str, Any]) -> bool:
        return r.get("deleted_at") is None and r["expires_at"] > self._now()

    def _gone(self, r: dict[str, Any], reason: str) -> dict[str, Any]:
        r.update(deleted_at=self._now(), delete_reason=reason, name_enc="", sha256_keyed="")
        return {"vault_id": r["vault_id"], "enterprise_id": r["enterprise_id"]}

    async def find_dup(self, eid: Any, uid: int, mac: str, fp: str) -> str | None:
        hits = [r for r in self.rows.values() if r["owner_uid"] == uid and r["enterprise_id"] == eid
                and r["sha256_keyed"] == mac and r["key_fp"] == fp and r.get("origin", UPLOAD) == UPLOAD and self._live(r)]
        hits.sort(key=lambda r: r["created_at"], reverse=True)
        return hits[0]["vault_id"] if hits else None

    async def refresh(self, vault_id: str, uid: int, conv: str, expires_at: datetime, name_enc: str, mime: str) -> bool:
        r = self.rows.get(vault_id)
        if not r or r["owner_uid"] != uid or r.get("deleted_at") is not None:
            return False
        r.update(created_at=self._now(), expires_at=expires_at, name_enc=name_enc, mime=mime)
        if conv:
            r["conv_id"] = conv
        return True

    async def insert_with_cap(self, row: dict[str, Any], cap: int) -> list[dict[str, Any]] | None:
        async with self._lock:
            eid = row["enterprise_id"]
            live = sorted((r for r in self.rows.values() if r["enterprise_id"] == eid and r.get("deleted_at") is None),
                          key=lambda r: (r["created_at"], r["vault_id"]))
            need = sum(int(r["size_bytes"]) for r in live) + int(row["size_bytes"]) - cap
            mine = [r for r in live if r["owner_uid"] == row["owner_uid"]]
            if need > 0 and sum(int(r["size_bytes"]) for r in mine) < need:
                return None   # 本人的全删了也放不下：谁的都不删，这一份不留存（与 _PgBackend 同语义）
            out: list[dict[str, Any]] = []
            for r in mine:
                if need <= 0:
                    break
                need -= int(r["size_bytes"])
                out.append(self._gone(r, "capacity"))
            self.rows[row["vault_id"]] = {**row, "deleted_at": None, "delete_reason": ""}
            return out

    async def get_live(self, vault_id: str, eid: Any, uid: int, origin: str = UPLOAD) -> dict[str, Any] | None:
        r = self.rows.get(vault_id)
        if (r and r["owner_uid"] == uid and r["enterprise_id"] == eid and r.get("origin", UPLOAD) == origin
                and self._live(r)):
            return dict(r)
        return None

    async def get_owned(self, vault_id: str, eid: Any, uid: int, origin: str) -> bool:
        r = self.rows.get(vault_id)
        return bool(r and r["owner_uid"] == uid and r["enterprise_id"] == eid and r.get("origin", UPLOAD) == origin)

    async def list_live(self, eid: Any, uid: int, origin: str = UPLOAD) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.rows.values() if r["owner_uid"] == uid and r["enterprise_id"] == eid
                and r.get("origin", UPLOAD) == origin and self._live(r)]
        return sorted(rows, key=lambda r: r["created_at"], reverse=True)[:200]

    async def mark_deleted(self, vault_id: str, reason: str, *, eid: Any = None, uid: int | None = None,
                           any_owner: bool = False) -> dict[str, Any] | None:
        r = self.rows.get(vault_id)
        if not r or r.get("deleted_at") is not None:
            return None
        if not any_owner and (r["owner_uid"] != uid or r["enterprise_id"] != eid):
            return None
        return self._gone(r, reason)

    async def delete_owner(self, uid: int, reason: str) -> list[dict[str, Any]]:
        return [self._gone(r, reason) for r in self.rows.values() if r["owner_uid"] == uid and r.get("deleted_at") is None]

    async def delete_conv_outputs(self, eid: Any, uid: int, items: list[tuple[str, float]]) -> list[dict[str, Any]]:
        cut = {c: datetime.fromtimestamp(ms / 1000.0 + CONV_DEL_SKEW_SEC, UTC) for c, ms in items}
        return [self._gone(r, "conv_deleted") for r in self.rows.values()
                if r["owner_uid"] == uid and r["enterprise_id"] == eid and r.get("origin", UPLOAD) == OUTPUT
                and r.get("deleted_at") is None and r.get("conv_id") in cut and r["created_at"] <= cut[r["conv_id"]]]

    async def purge_outputs(self, eid: int | None, days: int) -> list[dict[str, Any]]:
        cut = self._now() - timedelta(days=days)
        return [self._gone(r, "retention") for r in self.rows.values()
                if (eid is None or r["enterprise_id"] == eid) and r.get("origin", UPLOAD) == OUTPUT
                and r.get("deleted_at") is None and r["created_at"] < cut]

    async def delete_expired(self, limit: int = 500) -> list[dict[str, Any]]:
        now = self._now()
        hit = [r for r in self.rows.values() if r.get("deleted_at") is None and r["expires_at"] <= now][:limit]
        return [self._gone(r, "expired") for r in hit]

    async def live_ids(self, ids: list[str]) -> set[str]:
        return {i for i in ids if i in self.rows and self.rows[i].get("deleted_at") is None}

    async def purge_rows(self, days: int) -> int:
        cut = self._now() - timedelta(days=days)
        old = [k for k, r in self.rows.items() if r.get("deleted_at") is not None and r["deleted_at"] < cut]
        for k in old:
            del self.rows[k]
        return len(old)

    async def live_expiry(self, eid: Any, uid: int, ids: list[str]) -> dict[str, datetime]:
        out: dict[str, datetime] = {}
        for i in ids:
            r = self.rows.get(i)
            if r and r["owner_uid"] == uid and r["enterprise_id"] == eid and self._live(r):
                out[i] = r["expires_at"]
        return out

    async def claim(self, eid: Any, uid: int, ids: list[str], conv: str) -> int:
        n = 0
        for i in ids:
            r = self.rows.get(i)
            if (r and r["owner_uid"] == uid and r["enterprise_id"] == eid and r.get("deleted_at") is None
                    and not r.get("conv_id")):
                r["conv_id"] = conv
                n += 1
        return n

    async def rebind(self, eid: Any, uid: int, ids: list[str], conv: str) -> int:
        n = 0
        for i in ids:
            r = self.rows.get(i)
            if (r and r["owner_uid"] == uid and r["enterprise_id"] == eid and r.get("deleted_at") is None
                    and r.get("conv_id") != conv):
                r["conv_id"] = conv
                n += 1
        return n


_backend: Any = _PgBackend()


# ── 对外接口 ─────────────────────────────────────────────────────────────────
def _owner(user: dict[str, Any]) -> tuple[Any, int] | None:
    """会话本人（个人账号）→ (企业号, user_id)；共享令牌 / 厂商 / 没有 user_id 的一律 None（不存、不给看）。"""
    if not isinstance(user, dict) or user.get("legacy") or str(user.get("role") or "") == "vendor":
        return None
    uid = user.get("user_id")
    try:
        uid_i = int(uid) if uid is not None else None
    except (TypeError, ValueError):
        uid_i = None
    if uid_i is None:
        return None
    eid = user.get("enterprise_id")
    try:
        eid_i = int(eid) if eid is not None else None
    except (TypeError, ValueError):
        return None
    return eid_i, uid_i


def _iso(v: Any) -> str:
    return v.isoformat() if isinstance(v, datetime) else str(v or "")


def _days_left(exp: Any) -> int:
    if not isinstance(exp, datetime):
        return 0
    left = (exp - datetime.now(UTC)).total_seconds()
    return max(1, min(RETENTION_DAYS, int(-(-left // 86400)))) if left > 0 else 0


def status() -> dict[str, Any]:
    """前端据此显示「已开启 / 未开启」（不说为什么·技术原因只进日志）。"""
    return {"enabled": bool(enabled() and _subkey() is not None), "days": RETENTION_DAYS}


async def store(user: dict[str, Any], filename: str, mime: str, raw: bytes, conv: str = "") -> dict[str, Any] | None:
    """上传读完后调：加密留存一份原件。存了返回 {id, days, expires_at}；不存（没钥匙 / 没个人账号 / 磁盘不够 / 出错）返回 None。
    永不抛（原件保存失败绝不影响这次上传读取）。"""
    try:
        return await _store(user, filename, mime, raw, conv)
    except Exception as exc:  # noqa: BLE001
        _log_once("store_err:" + type(exc).__name__, f"原件保存失败（{type(exc).__name__}）——本次只读一遍不保存")
        return None


async def _store(user: dict[str, Any], filename: str, mime: str, raw: bytes, conv: str) -> dict[str, Any] | None:
    if not enabled() or not raw:
        return None
    who = _owner(user)
    if who is None:
        return None
    sub = _subkey()
    if sub is None:
        _log_once("no_key", "没配加密钥匙（CONVO_ENC_KEY）——对话上传的原件不保存，只读一遍（与原来一样）")
        return None
    eid, uid = who
    size = len(raw)
    cap = cap_bytes()
    if size > cap:
        _log_once("too_big", "单个文件超过本企业原件保存总量上限——这一份不保存")
        return None
    conv_s = conv if isinstance(conv, str) and _CONV_RE.match(conv) else ""
    fp = key_fp(sub)
    mac = await asyncio.to_thread(content_mac, sub, raw)
    expires = datetime.now(UTC) + timedelta(days=RETENTION_DAYS)
    name, mime_s = (filename or "file")[:255], (mime or "")[:100]
    dup = await _backend.find_dup(eid, uid, mac, fp)
    if dup and not _path(eid, dup).exists():   # 登记还在、文件没了（磁盘被动过）→ 这条作废，照常新存一份
        await _drop(dup, eid, uid, "missing")
        dup = None
    if dup and await _backend.refresh(dup, uid, conv_s, expires, encrypt_name(sub, dup, name), mime_s):
        return {"id": dup, "days": RETENTION_DAYS, "expires_at": _iso(expires)}
    got = await _write_new(eid, uid, sub, raw, name=name, mime=mime_s, conv=conv_s, expires=expires,
                           origin=UPLOAD, mac=mac, fp=fp, cap=cap)
    if got is None:
        return None
    vid, evicted = got
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("upload_vault_store", user_id=uid, size=size, evicted=evicted)
    except Exception:  # noqa: BLE001
        pass
    return {"id": vid, "days": RETENTION_DAYS, "expires_at": _iso(expires)}


async def store_path(user: dict[str, Any], filename: str, mime: str, src: Path, conv: str = "") -> dict[str, Any] | None:
    """同 store，原件在磁盘上（对话里分片发的大视频）：边读边算校验值、边读边加密，不进内存。规矩与 store 完全相同（只有本人
    能看·7 天·企业总量超了只删本人最旧的·放不下＝不留存·没钥匙不存）。永不抛。"""
    try:
        return await _store_path(user, filename, mime, Path(src), conv)
    except Exception as exc:  # noqa: BLE001
        _log_once("store_err:" + type(exc).__name__, f"原件保存失败（{type(exc).__name__}）——本次只读一遍不保存")
        return None


async def _store_path(user: dict[str, Any], filename: str, mime: str, src: Path, conv: str) -> dict[str, Any] | None:
    if not enabled():
        return None
    who = _owner(user)
    if who is None:
        return None
    sub = _subkey()
    if sub is None:
        _log_once("no_key", "没配加密钥匙（CONVO_ENC_KEY）——对话上传的原件不保存，只读一遍（与原来一样）")
        return None
    eid, uid = who
    size = os.path.getsize(src)
    if size <= 0:
        return None
    cap = cap_bytes()
    if size > cap:
        _log_once("too_big", "单个文件超过本企业原件保存总量上限——这一份不保存")
        return None
    conv_s = conv if isinstance(conv, str) and _CONV_RE.match(conv) else ""
    fp = key_fp(sub)
    mac = await asyncio.to_thread(content_mac_file, sub, src)
    expires = datetime.now(UTC) + timedelta(days=RETENTION_DAYS)
    name, mime_s = (filename or "file")[:255], (mime or "")[:100]
    dup = await _backend.find_dup(eid, uid, mac, fp)
    if dup and not _path(eid, dup).exists():
        await _drop(dup, eid, uid, "missing")
        dup = None
    if dup and await _backend.refresh(dup, uid, conv_s, expires, encrypt_name(sub, dup, name), mime_s):
        return {"id": dup, "days": RETENTION_DAYS, "expires_at": _iso(expires)}
    got = await _write_new_any(eid, uid, sub, size, lambda path, vid: encrypt_file_to(path, src, sub, vid),
                               name=name, mime=mime_s, conv=conv_s, expires=expires, origin=UPLOAD, mac=mac, fp=fp, cap=cap)
    if got is None:
        return None
    vid, evicted = got
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("upload_vault_store", user_id=uid, size=size, evicted=evicted)
    except Exception:  # noqa: BLE001
        pass
    return {"id": vid, "days": RETENTION_DAYS, "expires_at": _iso(expires)}


async def _write_new(eid: Any, uid: int, sub: bytes, raw: bytes, *, name: str, mime: str, conv: str,
                     expires: datetime, origin: str, mac: str, fp: str, cap: int) -> tuple[str, int] | None:
    """新存一份（上传原件 / 同事生成共用）：目录可用 + 磁盘余量够 → 加密写盘 → 登记（同企业串行·超总量只删本人最旧的·本人删光也放不下＝不留存）。
    存了返回 (编号, 挤掉几份)；目录 / 磁盘 / 写盘不行 → None；登记失败把刚写的文件删掉再抛。"""
    return await _write_new_any(eid, uid, sub, len(raw), lambda path, vid: encrypt_to(path, raw, sub, vid),
                                name=name, mime=mime, conv=conv, expires=expires, origin=origin, mac=mac, fp=fp, cap=cap)


async def _write_new_any(eid: Any, uid: int, sub: bytes, size: int, writer: Any, *, name: str, mime: str, conv: str,
                         expires: datetime, origin: str, mac: str, fp: str, cap: int) -> tuple[str, int] | None:
    """同 _write_new，写盘那一步由 writer(路径, 编号) 做（大视频从磁盘边读边加密·不进内存）。"""
    if not _root_ok():
        return None
    try:
        free = shutil.disk_usage(root()).free
    except OSError:
        free = 0
    if free - size < _min_free():
        _log_once("disk", "服务器磁盘余量不足——这一份原件不保存（不影响读取）")
        return None
    vid = secrets.token_hex(16)
    path = _path(eid, vid)
    try:
        await asyncio.to_thread(writer, path, vid)
    except OSError as exc:
        _log_once("write:" + type(exc).__name__, f"原件写盘失败（{type(exc).__name__}）——这一份不保存")
        return None
    row = {
        "vault_id": vid, "enterprise_id": eid, "owner_uid": uid, "conv_id": conv,
        "name_enc": encrypt_name(sub, vid, name), "mime": mime,
        "size_bytes": size, "sha256_keyed": mac, "key_fp": fp,
        "created_at": datetime.now(UTC), "expires_at": expires, "origin": origin,
    }
    try:
        evicted = await _backend.insert_with_cap(row, cap)
    except Exception:
        _unlink(eid, vid)
        raise
    if evicted is None:   # 企业保存空间被别人占满、本人的删光也放不下：这一份不留存（不删别人的·读取照常）
        _unlink(eid, vid)
        _log_once("cap_full", "本企业原件保存空间已满（只会删本人自己的旧文件腾地方）——这一份不保存，不影响读取")
        return None
    for ev in evicted:
        _unlink(ev.get("enterprise_id"), str(ev.get("vault_id") or ""))
    return vid, len(evicted)


async def list_mine(user: dict[str, Any]) -> dict[str, Any]:
    """本人最近 7 天的原件：{enabled, days, files:[{id,name,size,mime,created_at,expires_at,days_left,readable}]}。"""
    st = status()
    who = _owner(user)
    if who is None:
        return {**st, "enabled": False, "personal": False, "files": []}
    eid, uid = who
    sub = _subkey()
    fp = key_fp(sub) if sub else ""
    out: list[dict[str, Any]] = []
    for r in await _backend.list_live(eid, uid):
        vid = str(r["vault_id"])
        readable = bool(sub) and r.get("key_fp") == fp
        name = decrypt_name(sub, vid, str(r.get("name_enc") or "")) if (sub and readable) else None
        if name is None:
            readable = False
        out.append({"id": vid, "name": name or "", "size": int(r.get("size_bytes") or 0),
                    "mime": str(r.get("mime") or ""), "created_at": _iso(r.get("created_at")),
                    "expires_at": _iso(r.get("expires_at")), "days_left": _days_left(r.get("expires_at")),
                    "readable": readable})
    return {**st, "personal": True, "files": out}


async def read(user: dict[str, Any], vault_id: str) -> tuple[str, str, bytes]:
    """本人取回原件明文 → (原文件名, 类型, 内容)。不在 / 不是本人的 → VaultError(not_found)；解不开 → 当场清理 + VaultError(unreadable)。"""
    who = _owner(user)
    if who is None:
        raise VaultError("personal", 403)
    if not _ID_RE.match(str(vault_id or "")):
        raise VaultError("not_found", 404)
    eid, uid = who
    row = await _backend.get_live(vault_id, eid, uid)
    if not row:
        raise VaultError("not_found", 404)
    sub = _subkey()
    if sub is None:
        raise VaultError("off", 409)
    if row.get("key_fp") != key_fp(sub):
        await _drop(vault_id, eid, uid, "key_changed")
        raise VaultError("unreadable", 410)
    if int(row.get("size_bytes") or 0) > read_max():   # 大视频不整份解进内存（重读走 read_to_path）
        raise VaultError("too_big", 413)
    name = decrypt_name(sub, vault_id, str(row.get("name_enc") or ""))
    try:
        raw = await asyncio.to_thread(decrypt_from, _path(eid, vault_id), sub, vault_id)
    except FileNotFoundError:
        await _drop(vault_id, eid, uid, "missing")
        raise VaultError("not_found", 404) from None
    except (Unreadable, ValueError, OSError):
        await _drop(vault_id, eid, uid, "unreadable")
        raise VaultError("unreadable", 410) from None
    if name is None:
        name = "file"
    return name, str(row.get("mime") or ""), raw


def read_max() -> int:
    """整份读进内存的上限（与对话单请求上传的单文件上限同一个 env DASH_UPLOAD_MAX_MB·默认 100MB）。"""
    try:
        return max(1, int(float(os.getenv("DASH_UPLOAD_MAX_MB", "100")))) * 1024 * 1024
    except ValueError:
        return 100 * 1024 * 1024


async def size_of(user: dict[str, Any], vault_id: str) -> int | None:
    """本人这份原件多大（字节）；不在 / 不是本人的 → None（重读前判要不要走按路径重读）。"""
    who = _owner(user)
    if who is None or not _ID_RE.match(str(vault_id or "")):
        return None
    eid, uid = who
    row = await _backend.get_live(vault_id, eid, uid)
    return int(row.get("size_bytes") or 0) if row else None


async def read_to_path(user: dict[str, Any], vault_id: str, dest_dir: Path) -> tuple[str, str, Path]:
    """同 read，但解密写到 dest_dir 下的临时文件（按块解·不进内存·大视频重读用）→ (原文件名, 类型, 路径)。调用方用完负责删掉
    这个文件。错误口径与 read 相同。"""
    who = _owner(user)
    if who is None:
        raise VaultError("personal", 403)
    if not _ID_RE.match(str(vault_id or "")):
        raise VaultError("not_found", 404)
    eid, uid = who
    row = await _backend.get_live(vault_id, eid, uid)
    if not row:
        raise VaultError("not_found", 404)
    sub = _subkey()
    if sub is None:
        raise VaultError("off", 409)
    if row.get("key_fp") != key_fp(sub):
        await _drop(vault_id, eid, uid, "key_changed")
        raise VaultError("unreadable", 410)
    name = decrypt_name(sub, vault_id, str(row.get("name_enc") or "")) or "file"
    out = Path(dest_dir) / f"vr_{secrets.token_hex(8)}{Path(name).suffix.lower()[:12]}"
    try:
        await asyncio.to_thread(decrypt_to_file, _path(eid, vault_id), sub, vault_id, out)
    except FileNotFoundError:
        await _drop(vault_id, eid, uid, "missing")
        raise VaultError("not_found", 404) from None
    except (Unreadable, ValueError, OSError):
        await _drop(vault_id, eid, uid, "unreadable")
        raise VaultError("unreadable", 410) from None
    return name, str(row.get("mime") or ""), out


async def _drop(vault_id: str, eid: Any, uid: int, reason: str) -> bool:
    got = await _backend.mark_deleted(vault_id, reason, eid=eid, uid=uid)
    if got:
        _unlink(got.get("enterprise_id"), vault_id)
    return bool(got)


async def delete(user: dict[str, Any], vault_id: str) -> bool:
    """本人提前删除。删掉了 True；不在 / 不是本人的 / 已被另一次删掉 → False。"""
    who = _owner(user)
    if who is None or not _ID_RE.match(str(vault_id or "")):
        return False
    eid, uid = who
    ok = await _drop(vault_id, eid, uid, "user")
    if ok:
        try:
            from poc_pharma.shared.observability import log_decision
            log_decision("upload_vault_delete", user_id=uid)
        except Exception:  # noqa: BLE001
            pass
    return ok


# ── 同事生成的文件：对话中枢里同事产出的表格 / 图片 / 文档随对话保留，翻回旧对话还能看 ─────────────
async def store_output(user: dict[str, Any], filename: str, mime: str, raw: bytes, conv: str) -> dict[str, Any] | None:
    """main 把同事回复转给浏览器之前调：加密存一份生成的文件。存了返回引用 {id, name, mime, size}；
    不存（总开关关 / 留存天数 0 / 没钥匙 / 没个人账号 / 磁盘不够 / 出错）返回 None。永不抛（存不下绝不影响这次回复）。"""
    try:
        return await _store_output(user, filename, mime, raw, conv)
    except Exception as exc:  # noqa: BLE001
        _log_once("out_err:" + type(exc).__name__, f"生成的文件保存失败（{type(exc).__name__}）——这一份只当场显示")
        return None


async def _store_output(user: dict[str, Any], filename: str, mime: str, raw: bytes, conv: str) -> dict[str, Any] | None:
    days = output_keep_days()
    if not enabled() or days <= 0 or not raw:
        return None
    who = _owner(user)
    if who is None:
        return None
    sub = _subkey()
    if sub is None:
        _log_once("no_key_out", "没配加密钥匙（CONVO_ENC_KEY）——对话里同事生成的文件不保存，只当场显示（与原来一样）")
        return None
    eid, uid = who
    cap = cap_bytes()
    if len(raw) > cap:
        _log_once("too_big_out", "单个生成的文件超过本企业保存总量上限——这一份不保存")
        return None
    name, mime_s = (filename or "file")[:255], (mime or "")[:100]
    conv_s = conv if isinstance(conv, str) and _CONV_RE.match(conv) else ""
    mac = await asyncio.to_thread(content_mac, sub, raw)
    got = await _write_new(eid, uid, sub, raw, name=name, mime=mime_s, conv=conv_s,
                           expires=datetime.now(UTC) + timedelta(days=days), origin=OUTPUT, mac=mac, fp=key_fp(sub), cap=cap)
    if got is None:
        return None
    vid, evicted = got
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("output_vault_store", user_id=uid, size=len(raw), evicted=evicted)
    except Exception:  # noqa: BLE001
        pass
    return {"id": vid, "name": name, "mime": mime_s, "size": len(raw), "days": days}   # days：界面「保留 N 天」照这台的设置说


async def read_output(user: dict[str, Any], vault_id: str) -> tuple[str, str, bytes]:
    """本人按编号取回生成的文件 → (文件名, 类型, 内容)。
    不是本人的 / 别的企业的 / 编号不存在 / 是上传原件的编号 → VaultError(not_found·404)；
    本人的但过期 / 删了 / 解不开 / 磁盘上没了 / 这台机器现在没钥匙 → VaultError(output_gone·410)（解不开与没了当场清理）。"""
    who = _owner(user)
    if who is None:
        raise VaultError("personal", 403)
    if not _ID_RE.match(str(vault_id or "")):
        raise VaultError("not_found", 404)
    eid, uid = who
    row = await _backend.get_live(vault_id, eid, uid, OUTPUT)
    if not row:
        if await _backend.get_owned(vault_id, eid, uid, OUTPUT):
            raise VaultError("output_gone", 410)
        raise VaultError("not_found", 404)
    sub = _subkey()
    if sub is None:            # 钥匙暂时不在（配置出错）：不清理，钥匙回来还能读
        raise VaultError("output_gone", 410)
    if row.get("key_fp") != key_fp(sub):
        await _drop(vault_id, eid, uid, "key_changed")
        raise VaultError("output_gone", 410)
    name = decrypt_name(sub, vault_id, str(row.get("name_enc") or ""))
    try:
        raw = await asyncio.to_thread(decrypt_from, _path(eid, vault_id), sub, vault_id)
    except FileNotFoundError:
        await _drop(vault_id, eid, uid, "missing")
        raise VaultError("output_gone", 410) from None
    except (Unreadable, ValueError, OSError):
        await _drop(vault_id, eid, uid, "unreadable")
        raise VaultError("output_gone", 410) from None
    return name or "file", str(row.get("mime") or ""), raw


def _conv_items(dels: Any) -> list[tuple[str, float]]:
    """对话同步推上来的删除墓碑 {会话号: 删除毫秒} → [(会话号, 毫秒)]——直接用 hub_transcript.del_items（同一套清洗·最多 1000 条）。
    审计起 chat-sync 传进来的是 hub_transcript.effective_dels（服务器记下的删除时刻·第一次见到＝max(客户端, 服务器此刻)）。"""
    from poc_pharma.shared.hub_transcript import del_items
    return del_items(dels)


async def forget_convs(eid: Any, uid: Any, dels: Any) -> int:
    """界面删会话（chat-sync 的 dels 墓碑）→ 删本人这些会话在删除时刻之前生成的文件。返回删了几份；删失败 → -1（下次推送再试）。
    上传原件不在这里删（它有自己的 7 天与列表里的删除）。永不抛。"""
    try:
        if uid is None:
            return 0
        items = _conv_items(dels)
        if not items:
            return 0
        eid_i = int(eid) if eid is not None else None
        rows = await _backend.delete_conv_outputs(eid_i, int(uid), items)
    except Exception as exc:  # noqa: BLE001
        print(f"[upload_vault] 按会话删生成的文件失败(下次推送再试): {type(exc).__name__}")
        return -1
    for r in rows:
        _unlink(r.get("enterprise_id"), str(r.get("vault_id") or ""))
    return len(rows)


async def purge_outputs_for(eid: int | None, days: int) -> int:
    """企业保留期（convo_retention_days>0）/ Argus 一键删除超保存期聊天：这家企业生成满 days 天的文件跟对话记录一起删。
    eid=None＝本机全部（单租户客户机）。永不抛。"""
    try:
        if int(days) <= 0:
            return 0
        rows = await _backend.purge_outputs(int(eid) if eid is not None else None, int(days))
    except Exception as exc:  # noqa: BLE001
        print(f"[upload_vault] 按企业保留期删生成的文件失败(明天再试): {type(exc).__name__}")
        return 0
    for r in rows:
        _unlink(r.get("enterprise_id"), str(r.get("vault_id") or ""))
    return len(rows)


async def forget_user(user_id: int) -> int:
    """删除账户时连带删这个人的全部原件与生成的文件（account_lifecycle.execute_deletion 调·不分来源·永不抛）。返回删了几份。"""
    try:
        rows = await _backend.delete_owner(int(user_id), "account_deleted")
    except Exception as exc:  # noqa: BLE001
        print(f"[upload_vault] 删除账户连带删原件失败(下一趟清理兜底): {type(exc).__name__}")
        return 0
    for r in rows:
        _unlink(r.get("enterprise_id"), str(r.get("vault_id") or ""))
    return len(rows)


# ── 对话连续性用（shared/hub_transcript）：只读登记信息，永不碰文件内容 ─────────────
async def expiry_of(eid: Any, uid: int, ids: list[str]) -> dict[str, datetime]:
    """本人这些原件里还在的 → {编号: 到期时间}（不在 / 不是本人的不出现）。永不抛。"""
    try:
        ok = [i for i in ids if _ID_RE.match(str(i or ""))][:200]
        return dict(await _backend.live_expiry(eid, int(uid), ok)) if ok else {}
    except Exception:  # noqa: BLE001
        return {}


async def bind_to_conv(eid: Any, uid: int, ids: list[str], conv: str) -> int:
    """这轮消息确实带着这几份原件读出的内容（按指纹精确对上）→ 改登记到这轮所在的会话，不管它原来登记在哪个会话。网页上传用了
    上一个对话留下的旧会话号，原件登记在旧会话下，新对话里 Atlas 写程序算时「没有可用的上传原件」。只动本人、没删的；
    按文件名猜的不走这里（用 claim_conv·只认领没归属的）。永不抛。"""
    try:
        ok = [i for i in ids if _ID_RE.match(str(i or ""))][:200]
        if not ok or not (isinstance(conv, str) and _CONV_RE.match(conv)):
            return 0
        return int(await _backend.rebind(eid, int(uid), ok, conv))
    except Exception:  # noqa: BLE001
        return 0


async def claim_conv(eid: Any, uid: int, ids: list[str], conv: str) -> int:
    """上传时还没有会话号（新对话第一条）的原件 → 归到这轮所在的会话。只动本人、还没归属的。永不抛。"""
    try:
        ok = [i for i in ids if _ID_RE.match(str(i or ""))][:200]
        if not ok or not (isinstance(conv, str) and _CONV_RE.match(conv)):
            return 0
        return int(await _backend.claim(eid, int(uid), ok, conv))
    except Exception:  # noqa: BLE001
        return 0


async def conv_uploads(eid: Any, uid: int, conv: str, since: datetime | None) -> list[dict[str, Any]]:
    """本人在这个会话（或 30 分钟内还没归属会话）里、since 之后新存的原件 → [{id, name, mime, created_at, conv_id}]。
    文件名要钥匙解开（没钥匙 / 换过钥匙 → 名字为空）。永不抛。"""
    try:
        sub = _subkey()
        cut30 = datetime.now(UTC) - timedelta(minutes=30)
        out: list[dict[str, Any]] = []
        for r in await _backend.list_live(eid, int(uid)):
            created, c = r.get("created_at"), str(r.get("conv_id") or "")
            if not isinstance(created, datetime) or (since is not None and created <= since):
                continue
            if not (c == conv or (c == "" and created > cut30)):
                continue
            vid = str(r["vault_id"])
            name = decrypt_name(sub, vid, str(r.get("name_enc") or "")) if sub and r.get("key_fp") == key_fp(sub) else None
            out.append({"id": vid, "name": name or "", "mime": str(r.get("mime") or ""),
                        "created_at": created, "conv_id": c})
        return out
    except Exception:  # noqa: BLE001
        return []


def _scan_files() -> list[tuple[int, str, Path, float]]:
    """磁盘上现有的原件与临时文件：[(企业号, 编号或空, 路径, 修改时间)]。只认本模块自己的命名。"""
    out: list[tuple[int, str, Path, float]] = []
    base = root()
    if not base.is_dir():
        return out
    for ed in base.iterdir():
        m = re.fullmatch(r"e(\d{1,9})", ed.name)
        if not m or not ed.is_dir() or ed.is_symlink():
            continue
        for sd in ed.iterdir():
            if not re.fullmatch(r"[0-9a-f]{2}", sd.name) or not sd.is_dir() or sd.is_symlink():
                continue
            for f in sd.iterdir():
                try:
                    mt = f.stat().st_mtime
                except OSError:
                    continue
                fm = re.fullmatch(r"([0-9a-f]{32})\.luv", f.name)
                tm = re.fullmatch(r"\.([0-9a-f]{32})\.tmp", f.name)
                if fm:
                    out.append((int(m.group(1)), fm.group(1), f, mt))
                elif tm:
                    out.append((int(m.group(1)), "", f, mt))
    return out


async def sweep() -> dict[str, int]:
    """一趟清理：①到期的删；②磁盘上没有登记（或已标删除）的孤儿文件删（写盘后进程崩了 / 恢复了旧库）；③标删除满 30 天的登记行清掉。"""
    expired = 0
    while True:
        rows = await _backend.delete_expired(500)
        for r in rows:
            _unlink(r.get("enterprise_id"), str(r.get("vault_id") or ""))
        expired += len(rows)
        if len(rows) < 500:
            break
    orphans = 0
    files = await asyncio.to_thread(_scan_files)
    cutoff = time.time() - ORPHAN_GRACE_SEC
    ids = [vid for _e, vid, _p, mt in files if vid and mt < cutoff]
    live: set[str] = set()
    for i in range(0, len(ids), 500):
        live |= await _backend.live_ids(ids[i:i + 500])
    for _e, vid, p, mt in files:
        if mt >= cutoff or (vid and vid in live):
            continue
        try:
            p.unlink(missing_ok=True)
            orphans += 1
        except OSError:
            pass
    purged = await _backend.purge_rows(DELETED_ROW_KEEP_DAYS)
    return {"expired": expired, "orphans": orphans, "purged_rows": purged}


async def loop() -> None:
    """main 生命周期常驻：启动 2 分钟后第一趟，之后每小时一趟（UPLOAD_VAULT_SWEEP_SEC=0 关）。到期删除不依赖开关与钥匙。"""
    if _sweep_sec() <= 0:
        return
    await asyncio.sleep(120)
    while True:
        try:
            got = await sweep()
            if any(got.values()):
                print(f"[upload_vault] 清理：到期 {got['expired']} 份 · 孤儿文件 {got['orphans']} 个 · 旧登记 {got['purged_rows']} 行")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台循环绝不退出
            print(f"[upload_vault] 清理异常(继续): {type(exc).__name__}")
        await asyncio.sleep(max(60, _sweep_sec()))
