"""邮件通道·收发底层：IMAP 收 / SMTP 发，直连客户自己的邮箱服务器，不经任何第三方 SaaS。

只用标准库 imaplib / smtplib / email（阻塞调用一律丢线程·asyncio.to_thread），不加任何依赖。

纪律：
- **只读收件箱**：EXAMINE（只读选中）+ BODY.PEEK[]（不把邮件标成已读）——AI 不改客户邮箱里的任何状态，员工照常在自己的邮箱客户端里看信。
- 第一次连上**不回灌历史**：从当前最大 UID 开始，只处理之后新来的信（老信成百上千封全起草一遍 = 白花积分）。
- 一轮最多取 `EMAIL_BATCH`（默认 20）封；单封超过 `EMAIL_MAX_MB`（默认 10MB）只取信头、正文标「太大没读」。
- 自动发出的信（Auto-Submitted / Precedence: bulk·list·junk / 群发列表 List-Id / 退信）不起草——防两边自动回复互相打乒乓、白花积分。
- 正文只取文字（text/plain 优先；只有 HTML 时剥标签）；附件只记名字 / 类型 / 大小，不下载内容。
- 凭证只从 base.env（覆盖层优先）读；任何日志只打异常类型名（异常文本可能带服务器地址与账号）。
"""
from __future__ import annotations

import asyncio
import email
import email.policy
import email.utils
import html
import imaplib
import re
import smtplib
import ssl
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import Any

from poc_pharma.channels import base

REQUIRED = ("EMAIL_IMAP_HOST", "EMAIL_USER", "EMAIL_PASSWORD", "EMAIL_SMTP_HOST")
BODY_MAX_CHARS = 20000


# ── 配置 ──────────────────────────────────────────────────────────────────────
def configured() -> bool:
    return all(base.env(k) for k in REQUIRED)


def missing() -> list[str]:
    return [k for k in REQUIRED if not base.env(k)]


def mailbox() -> str:
    """本企业收件邮箱地址（发信人默认也用它）。"""
    return (base.env("EMAIL_FROM") or base.env("EMAIL_USER")).strip()


def enabled() -> bool:
    """企业级总开关 FF_EMAIL_CHANNEL（出厂开·凭证没配齐时本来就不动）。"""
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on("FF_EMAIL_CHANNEL")
    except Exception:  # noqa: BLE001
        return True


_CFG_KEYS = ("EMAIL_IMAP_HOST", "EMAIL_IMAP_PORT", "EMAIL_IMAP_SECURITY", "EMAIL_IMAP_FOLDER", "EMAIL_USER",
             "EMAIL_PASSWORD", "EMAIL_SMTP_HOST", "EMAIL_SMTP_PORT", "EMAIL_SMTP_SECURITY", "EMAIL_SMTP_USER",
             "EMAIL_SMTP_PASSWORD")


def current_cfg(override: dict[str, str] | None = None) -> dict[str, str]:
    """这一次连接要用的配置（覆盖层 / 环境变量；override = 粘贴配置时还没保存的那一组·不碰全局覆盖层）。"""
    cfg = {k: base.env(k) for k in _CFG_KEYS}
    if override is not None:
        cfg = {k: str(override.get(k) or "").strip() for k in _CFG_KEYS}
    return cfg


def _int(v: str, default: int) -> int:
    return int(v) if str(v or "").isdigit() else default


def _timeout() -> float:
    return base.env_float("EMAIL_TIMEOUT_SEC", 30.0)


# ── 解析 ──────────────────────────────────────────────────────────────────────
@dataclass
class Mail:
    uid: int
    message_id: str = ""
    in_reply_to: str = ""
    references: str = ""
    from_addr: str = ""
    from_name: str = ""
    to_addrs: list[str] = field(default_factory=list)
    subject: str = ""
    body: str = ""
    received_at: float = 0.0
    attachments: list[dict[str, Any]] = field(default_factory=list)
    auto: str = ""          # 非空 = 自动发出的信（原因：auto_submitted / bulk / list / bounce）
    truncated: bool = False


class _Text(HTMLParser):
    """HTML → 纯文字（丢 script/style·块级标签换行）。"""
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style", "head", "title"):
            self._skip += 1
        elif tag in self._BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head", "title") and self._skip:
            self._skip -= 1
        elif tag in self._BLOCK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.out.append(data)


def html_to_text(raw: str) -> str:
    p = _Text()
    try:
        p.feed(raw or "")
        p.close()
    except Exception:  # noqa: BLE001 - 坏 HTML：退回粗暴剥标签
        return re.sub(r"<[^>]+>", " ", html.unescape(raw or ""))
    text = "".join(p.out)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t ]+", " ", text)).strip()


def _auto_reason(msg: Any) -> str:
    auto = str(msg.get("Auto-Submitted") or "").strip().lower()
    if auto and auto != "no":
        return "auto_submitted"
    prec = str(msg.get("Precedence") or "").strip().lower()
    if prec in ("bulk", "list", "junk", "auto_reply"):
        return "bulk"
    if msg.get("List-Id") or msg.get("List-Unsubscribe"):
        return "list"
    if msg.get("X-Autoreply") or msg.get("X-Autorespond"):
        return "auto_submitted"
    ctype = str(msg.get_content_type() or "")
    sender = str(msg.get("From") or "").lower()
    if ctype == "multipart/report" or "mailer-daemon" in sender or "postmaster@" in sender:
        return "bounce"
    return ""


def _decode_text(part: Any) -> str:
    """文字段解码：先按声明的字符集；没声明 / 声明错了（中文邮件常见·标 ascii 或 gb2312 实为 GBK）→ 依次试 utf-8、gb18030。"""
    try:
        content = str(part.get_content())
    except Exception:  # noqa: BLE001
        content = ""
    if content and "\ufffd" not in content:
        return content
    raw = part.get_payload(decode=True) or b""
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse(uid: int, raw: bytes, *, headers_only: bool = False) -> Mail:
    """一封原始邮件 → Mail（纯函数）。"""
    msg = email.message_from_bytes(raw or b"", policy=email.policy.default)
    name, addr = email.utils.parseaddr(str(msg.get("From") or ""))
    tos = [a for _n, a in email.utils.getaddresses([str(msg.get("To") or ""), str(msg.get("Cc") or "")]) if a]
    try:
        dt = email.utils.parsedate_to_datetime(str(msg.get("Date") or ""))
        ts = dt.timestamp() if dt else time.time()
    except (TypeError, ValueError):
        ts = time.time()
    m = Mail(uid=int(uid), message_id=str(msg.get("Message-ID") or "").strip()[:300],
             in_reply_to=str(msg.get("In-Reply-To") or "").strip()[:300],
             references=" ".join(str(msg.get("References") or "").split())[:2000],
             from_addr=addr.strip().lower()[:200], from_name=str(name or "").strip()[:120],
             to_addrs=[a.lower()[:200] for a in tos][:20], subject=str(msg.get("Subject") or "").strip()[:500],
             received_at=min(ts, time.time()), auto=_auto_reason(msg), truncated=headers_only)
    if headers_only:
        return m
    plain: list[str] = []
    htmls: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        disp = str(part.get_content_disposition() or "")
        fname = part.get_filename()
        ctype = str(part.get_content_type() or "")
        if disp == "attachment" or fname:
            try:
                size = len(part.get_payload(decode=True) or b"")
            except Exception:  # noqa: BLE001
                size = 0
            m.attachments.append({"name": str(fname or "")[:200], "type": ctype[:100], "size": size})
            continue
        if ctype not in ("text/plain", "text/html"):
            continue
        (plain if ctype == "text/plain" else htmls).append(_decode_text(part))
    body = "\n\n".join(plain).strip() or html_to_text("\n".join(htmls))
    m.body = body[:BODY_MAX_CHARS]
    m.attachments = m.attachments[:30]
    return m


# ── IMAP 收 ───────────────────────────────────────────────────────────────────
def _imap_connect(cfg: dict[str, str]) -> imaplib.IMAP4:
    host = cfg["EMAIL_IMAP_HOST"]
    tls = cfg.get("EMAIL_IMAP_SECURITY", "").lower() == "starttls"
    port = _int(cfg.get("EMAIL_IMAP_PORT", ""), 143 if tls else 993)
    if tls:
        conn: imaplib.IMAP4 = imaplib.IMAP4(host, port, timeout=_timeout())
        conn.starttls(ssl_context=ssl.create_default_context())
    else:
        conn = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=_timeout())
    conn.login(cfg["EMAIL_USER"], cfg["EMAIL_PASSWORD"])
    return conn


def _uidvalidity(conn: imaplib.IMAP4) -> int:
    typ, data = conn.response("UIDVALIDITY")
    try:
        return int((data or [b"0"])[0])
    except (TypeError, ValueError):
        return 0


def _fetch_sync(cfg: dict[str, str], last_uid: int | None, batch: int, max_bytes: int) -> tuple[int, int, list[Mail]]:
    """(uidvalidity, 新的最大 UID, 新邮件)。last_uid=None → 第一次：不回灌，只记下当前最大 UID。"""
    conn = _imap_connect(cfg)
    try:
        typ, _ = conn.select(cfg.get("EMAIL_IMAP_FOLDER") or "INBOX", readonly=True)
        if typ != "OK":
            raise RuntimeError("select_failed")
        validity = _uidvalidity(conn)
        typ, data = conn.uid("SEARCH", None, "ALL")
        uids = sorted(int(x) for x in (data[0] or b"").split() if x.isdigit()) if typ == "OK" and data else []
        top = uids[-1] if uids else 0
        if last_uid is None:
            return validity, top, []
        fresh = [u for u in uids if u > last_uid][-batch:]
        out: list[Mail] = []
        for u in fresh:
            typ, sz = conn.uid("FETCH", str(u), "(RFC822.SIZE)")
            size = 0
            mm = re.search(rb"RFC822\.SIZE (\d+)", (sz or [b""])[0] if isinstance((sz or [b""])[0], bytes) else b"")
            if mm:
                size = int(mm.group(1))
            part = "BODY.PEEK[HEADER]" if size > max_bytes else "BODY.PEEK[]"
            typ, data = conn.uid("FETCH", str(u), f"({part})")
            raw = b""
            for item in data or []:
                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                    raw = item[1]
                    break
            if raw:
                out.append(parse(u, raw, headers_only=size > max_bytes))
        return validity, max([top, *[m.uid for m in out]]) if (top or out) else 0, out
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass


async def fetch_new(last_uid: int | None) -> tuple[int, int, list[Mail]]:
    batch = max(1, min(100, base.env_int("EMAIL_BATCH", 20)))
    max_bytes = max(1, base.env_int("EMAIL_MAX_MB", 10)) * 1024 * 1024
    return await asyncio.to_thread(_fetch_sync, current_cfg(), last_uid, batch, max_bytes)


# ── SMTP 发 ───────────────────────────────────────────────────────────────────
def build_reply(to_addr: str, subject: str, body: str, *, in_reply_to: str = "", references: str = "") -> EmailMessage:
    """回复邮件（纯函数）：Re: 主题、In-Reply-To / References 让对方邮箱串成同一个会话。"""
    msg = EmailMessage()
    sender = mailbox()
    name = base.env("EMAIL_FROM_NAME")
    msg["From"] = email.utils.formataddr((name, sender)) if name else sender
    msg["To"] = to_addr
    subj = (subject or "").strip()
    msg["Subject"] = subj if re.match(r"(?i)^(re|回复|答复)\s*[:：]", subj) else f"Re: {subj}"
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=(sender.rsplit("@", 1)[-1] or None) if "@" in sender else None)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = f"{references} {in_reply_to}".strip()[:2000]
    msg["Auto-Submitted"] = "no"          # 是人确认后发的，不是自动回复
    msg.set_content(body)
    return msg


def _smtp_login(cfg: dict[str, str]) -> smtplib.SMTP:
    host = cfg["EMAIL_SMTP_HOST"]
    tls = cfg.get("EMAIL_SMTP_SECURITY", "").lower() == "starttls"
    port = _int(cfg.get("EMAIL_SMTP_PORT", ""), 587 if tls else 465)
    ctx = ssl.create_default_context()
    if tls:
        s: smtplib.SMTP = smtplib.SMTP(host, port, timeout=_timeout())
        s.starttls(context=ctx)
    else:
        s = smtplib.SMTP_SSL(host, port, context=ctx, timeout=_timeout())
    s.login(cfg.get("EMAIL_SMTP_USER") or cfg["EMAIL_USER"], cfg.get("EMAIL_SMTP_PASSWORD") or cfg["EMAIL_PASSWORD"])
    return s


class SendResult(tuple[bool, str]):
    """send() 的返回：照旧是 (成功, 失败类别) 这一对（原来的写法 `ok, why = await send(msg)` 不变），另带几个属性：
    · handed_over——失败时邮件正文是不是已经开始交给对方服务器（进了 DATA 阶段）之后才出的错。True = 连接断在数据交出之后，
      对方**可能已经收到**（调用方别当成「确定没发出」去重发）；登录 / 连接 / 对方明确拒收阶段出的错恒为 False。
    · stage——失败出在哪一步："login"（连接 / TLS 握手 / 登录）· "mail"（登录之后、还没轮到任何收件人）·
      "rcpt"（到了收件人那一步）· "data"（正文阶段）；成功或不知道 = ""。
    · code——对方服务器明确回的拒绝码（4xx = 临时：邮箱满 / 灰名单 / 稍后再试；5xx = 永久：地址不存在 / 策略拒绝）；没有 = 0。
    · mailbox_fault——这次失败是不是「自己这个邮箱的问题」（登录失败，或者还没轮到收件人就失败了），和发给谁无关。
    · temporary——对方的拒绝是不是临时的（4xx）。"""
    handed_over: bool
    stage: str
    code: int

    def __new__(cls, ok: bool, why: str, handed_over: bool = False, *, stage: str = "", code: int = 0) -> SendResult:
        self = super().__new__(cls, (ok, why))
        self.handed_over = bool(handed_over) and not ok
        self.stage = "" if ok else str(stage or "")
        self.code = 0 if ok else int(code or 0)
        return self

    @property
    def mailbox_fault(self) -> bool:
        return (not self[0]) and (not self.handed_over) and (self[1] == "auth" or self.stage in ("login", "mail"))

    @property
    def temporary(self) -> bool:
        return (not self[0]) and self[1] == "rejected" and 400 <= self.code < 500


def _stage_of(flags: dict[str, bool]) -> str:
    return "data" if flags.get("data") else "rcpt" if flags.get("rcpt") else "mail" if flags.get("login") else "login"


def _refusal_code(exc: Exception) -> int:
    """对方明确拒绝时回的码：收件人被拒取各收件人里最重的那个（5xx 压过 4xx）；发件人 / 正文被拒取异常上的码。读不出 = 0。"""
    try:
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            return max((int(v[0]) for v in (exc.recipients or {}).values()), default=0)
        return int(getattr(exc, "smtp_code", 0) or 0)
    except (TypeError, ValueError, IndexError):
        return 0


def _send_sync(cfg: dict[str, str], msg: EmailMessage, stage: dict[str, bool] | None = None) -> None:
    s = _smtp_login(cfg)
    if stage is not None:
        stage["login"] = True
        rcpt, data = s.rcpt, s.data

        def _rcpt(*a: Any, **kw: Any) -> Any:  # 走到收件人这一步 = 连接、登录、发件人都没问题
            stage["rcpt"] = True
            return rcpt(*a, **kw)

        def _data(body: Any) -> Any:           # 走到 DATA = 发件人 / 收件人都已被对方接受，正文开始交出去
            stage["data"] = True
            return data(body)
        s.rcpt = _rcpt  # type: ignore[method-assign]
        s.data = _data  # type: ignore[method-assign]
    try:
        s.send_message(msg)
    finally:
        try:
            s.quit()
        except Exception:  # noqa: BLE001
            pass


async def send(msg: EmailMessage) -> SendResult:
    """发出去。返回 (成功, 失败类别)：auth / network / rejected / other。失败类别与原来逐字相同；
    另带 `.handed_over` / `.stage` / `.code`（见 SendResult）：network / other 这两类里「正文交出之后才断开」的那一种 =
    对方可能已经收到；对方明确拒收（rejected）与登录失败（auth）是确定没发出，handed_over 恒为 False。"""
    stage: dict[str, bool] = {}
    try:
        await asyncio.to_thread(_send_sync, current_cfg(), msg, stage)
        return SendResult(True, "")
    except smtplib.SMTPAuthenticationError:
        return SendResult(False, "auth", stage="login")
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
        return SendResult(False, "rejected", stage=_stage_of(stage), code=_refusal_code(exc))
    except (OSError, smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected, TimeoutError):
        return SendResult(False, "network", bool(stage.get("data")), stage=_stage_of(stage))
    except Exception as exc:  # noqa: BLE001
        print(f"[email] 发送失败: {type(exc).__name__}")
        return SendResult(False, "other", bool(stage.get("data")), stage=_stage_of(stage))


def _probe_sync(cfg: dict[str, str]) -> None:
    s = _smtp_login(cfg)
    try:
        s.quit()
    except Exception:  # noqa: BLE001
        pass


async def probe_send() -> SendResult:
    """只连上发信服务器并登录、**不发任何东西**：自己这个邮箱此刻通不通（自动催收在邮箱出过问题之后，每轮开头先探这一下）。
    失败类别与 send 同一套（auth / network / other）。"""
    try:
        await asyncio.to_thread(_probe_sync, current_cfg())
        return SendResult(True, "")
    except smtplib.SMTPAuthenticationError:
        return SendResult(False, "auth", stage="login")
    except (OSError, TimeoutError):
        return SendResult(False, "network", stage="login")
    except Exception as exc:  # noqa: BLE001
        print(f"[email] 发信服务器探测失败: {type(exc).__name__}")
        return SendResult(False, "other", stage="login")


def _check_sync(cfg: dict[str, str]) -> str:
    """连通自检（粘贴配置时）：IMAP 登录 + 选中收件箱、SMTP 登录。返回失败类别，空串=都通。不碰全局覆盖层。"""
    try:
        conn = _imap_connect(cfg)
        try:
            typ, _ = conn.select(cfg.get("EMAIL_IMAP_FOLDER") or "INBOX", readonly=True)
            if typ != "OK":
                return "imap_folder"
        finally:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001
                pass
    except imaplib.IMAP4.error:
        return "imap_auth"
    except (OSError, TimeoutError):
        return "imap_network"
    try:
        s = _smtp_login(cfg)
        try:
            s.quit()
        except Exception:  # noqa: BLE001
            pass
    except smtplib.SMTPAuthenticationError:
        return "smtp_auth"
    except (OSError, TimeoutError, smtplib.SMTPException):
        return "smtp_network"
    return ""


async def check_credentials(values: dict[str, str]) -> str:
    return await asyncio.to_thread(_check_sync, current_cfg(values))
