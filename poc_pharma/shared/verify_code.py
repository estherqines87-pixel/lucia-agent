"""注册 / 找回密码 的验证码。

流程：发码 → **只存哈希**进 Redis(默认 10 分钟过期) → 校验(一次性、连错 5 次作废) + 限频(同账号 60s 一次；
端点侧另有按账号/按 IP/全局的小时桶)。
发送通道**可插拔**(`VERIFY_CODE_PROVIDER`)：
  - "email"   = SMTP 邮件(Python 自带 smtplib，零依赖；需 SMTP_HOST/PORT/USER/PASS/FROM)；
  - "tencent" = 腾讯云短信(需五项凭证)；"aliyun" = 预留未接入(视同未配置)；
  - ""(出厂默认) = **未配置**：发码直接回「验证码渠道未配置，请联系管理员」、**不生成码**（fail-closed）。
    前这里是「开发模式：码经 API 回显」——出厂包与中央都没配通道 → 任何人 send-code 拿到码就能reset-password 改老板 /
    厂商账号的密码。现在回显只在 APP_ENV=dev **且** VERIFY_CODE_DEV_ECHO=1 时存在（两个条件缺一不可；生产镜像 APP_ENV
    默认 prod 永不回显；端点侧还会再剥一次 dev_code）。
  - 配了通道但发送失败 → 删掉刚存的码、回「验证码发送失败」（没送到的码留在库里只会给爆破多一扇窗）。

正交价格红线/权限：本模块只验"账号归属"，绝不碰价格/工具权限。复用 webauth 的 Redis + 账号类型。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import hmac
import os
import secrets
from typing import Any

from poc_pharma.shared.webauth import _get_redis, account_type

_TTL = int(os.getenv("VCODE_TTL_SEC", "600"))          # 验证码有效期 10 分钟（T-01：原 5 分钟·审计要求 10）
_COOLDOWN = int(os.getenv("VCODE_COOLDOWN_SEC", "60"))  # 同账号两次发码间隔
_MAX_ATTEMPTS = int(os.getenv("VCODE_MAX_ATTEMPTS", "5"))

# 发送专用小线程池（T-63）：慢 SMTP / 短信 HTTP 不再占默认线程池（登录验密 scrypt 也在默认池里）
_SEND_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=max(1, int(os.getenv("VCODE_SEND_WORKERS", "2"))), thread_name_prefix="vcode-send")

# 固定文案一处定义（端点与测试共用；前端词典 i18n_en/ms 已收录·三语）
MSG_NOT_CONFIGURED = "验证码渠道未配置，请联系管理员"
MSG_SEND_FAILED = "验证码发送失败，请稍后再试"
MSG_TOO_MANY = "发送太频繁，请稍后再试"

_TENCENT_ENV = ("TENCENT_SMS_SECRET_ID", "TENCENT_SMS_SECRET_KEY", "TENCENT_SMS_SDK_APP_ID",
                "TENCENT_SMS_SIGN_NAME", "TENCENT_SMS_TEMPLATE_ID")


def _provider() -> str:
    return os.getenv("VERIFY_CODE_PROVIDER", "").strip().lower()


def dev_echo() -> bool:
    """开发回显：**只在** APP_ENV=dev 且显式 VERIFY_CODE_DEV_ECHO=1 时为真。provider 为空 ≠ 开发模式（T-01）。"""
    return (os.getenv("APP_ENV", "prod").strip().lower() == "dev"
            and os.getenv("VERIFY_CODE_DEV_ECHO", "0").strip() == "1")


def configured() -> bool:
    """真实发送通道是否配齐（email 要 SMTP_HOST；tencent 要五项凭证；aliyun 未接入 / 空 / 未知 → False）。"""
    p = _provider()
    if p == "email":
        return bool(os.getenv("SMTP_HOST", "").strip())
    if p == "tencent":
        return all(os.getenv(k, "").strip() for k in _TENCENT_ENV)
    return False


def _gen() -> str:
    return f"{secrets.randbelow(1000000):06d}"


def _digest(account: str, purpose: str, code: str) -> str:
    """码的哈希（库里只存这个）：HMAC-SHA256，键优先 VCODE_HMAC_KEY，其次复用本实例的 CONVO_ENC_KEY；
    都没有时退回固定串（仍是哈希·不是明文）。消息里带账号与用途 = 同一个码在别的账号 / 用途上对不上。"""
    key = (os.getenv("VCODE_HMAC_KEY", "") or os.getenv("CONVO_ENC_KEY", "") or "lucia-vcode").encode("utf-8")
    msg = f"{purpose}|{(account or '').strip().lower()}|{(code or '').strip()}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


async def issue_code(account: str, purpose: str = "register") -> dict[str, Any]:
    """发一个验证码。限频；成功 → {'ok':True,'channel':...,(仅 dev 回显:'dev','dev_code')}；失败 → {'error':...}。

    fail-closed：没配真实通道且不是 dev 回显 → 直接回错、不碰 Redis、不生成码。"""
    at = account_type(account)
    if not at:
        return {"error": "请输入有效的手机号或邮箱"}
    echo = dev_echo()
    real = configured()
    if not real and not echo:
        return {"error": MSG_NOT_CONFIGURED}
    acc = account.strip()
    r = await _get_redis()
    if not await r.set(f"vcode:cd:{purpose}:{acc}", "1", nx=True, ex=_COOLDOWN):
        return {"error": f"发送太频繁，请 {_COOLDOWN} 秒后再试"}
    code = _gen()
    key = f"vcode:{purpose}:{acc}"
    await r.set(key, _digest(acc, purpose, code), ex=_TTL)
    await r.delete(f"vcode:att:{purpose}:{acc}")
    if real:
        if not await _send(acc, at, code, purpose):
            await r.delete(key)           # 没送到的码不留在库里
            return {"error": MSG_SEND_FAILED}
    else:
        print(f"[verify_code][DEV] {purpose} 验证码 for {acc}: {code}（{_TTL // 60} 分钟有效）")
    out: dict[str, Any] = {"ok": True, "channel": at}
    if echo:
        out["dev"] = True
        out["dev_code"] = code            # 只有 APP_ENV=dev + VERIFY_CODE_DEV_ECHO=1 才走到这里
    return out


async def check_code(account: str, code: str, purpose: str = "register") -> bool:
    """校验验证码：对 → True(一次性，立即作废)；错/过期/超次 → False。库里是哈希，恒定时间比对。"""
    acc, c = (account or "").strip(), (code or "").strip()
    if not acc or not c:
        return False
    r = await _get_redis()
    key = f"vcode:{purpose}:{acc}"
    real = await r.get(key)
    if not real:
        return False
    real_s = real.decode() if isinstance(real, (bytes, bytearray)) else str(real)
    if len(c) == 6 and c.isdigit() and hmac.compare_digest(_digest(acc, purpose, c), real_s):
        await r.delete(key)
        return True
    att = await r.incr(f"vcode:att:{purpose}:{acc}")
    await r.expire(f"vcode:att:{purpose}:{acc}", _TTL)
    if att >= _MAX_ATTEMPTS:               # 连错 N 次：作废，逼重新发码(防爆破)
        await r.delete(key)
    return False


# ── 发送通道（可插拔；只在 configured() 为真时被调用）──
async def _send(account: str, channel: str, code: str, purpose: str) -> bool:
    p = _provider()
    loop = asyncio.get_running_loop()
    try:
        if p == "email":
            return bool(await loop.run_in_executor(_SEND_POOL, _send_email, account, code, purpose))
        if p == "tencent":
            return bool(await loop.run_in_executor(_SEND_POOL, _send_sms_tencent, account, code, purpose))
        if p == "aliyun":
            # 阿里云短信预留：配齐 AccessKey/签名/模板后接。未实现 → 视同未配置（configured() 已拦在前面）。
            print("[verify_code] 短信通道 'aliyun' 待接入")
    except Exception as exc:  # noqa: BLE001 - 发送失败不抛（调用方删码并回「发送失败」）；绝不把码打进日志
        print(f"[verify_code] 发送失败({p}): {type(exc).__name__}")
        return False
    return False


def _send_sms_tencent(account: str, code: str, purpose: str) -> bool:
    """腾讯云短信 SendSms（TC3-HMAC-SHA256 签名·stdlib 零依赖，不引 tencentcloud-sdk）。

    需 env：TENCENT_SMS_SECRET_ID / TENCENT_SMS_SECRET_KEY / TENCENT_SMS_SDK_APP_ID /
    TENCENT_SMS_SIGN_NAME / TENCENT_SMS_TEMPLATE_ID；可选 TENCENT_SMS_REGION(默认 ap-guangzhou)、
    TENCENT_SMS_PREFIX(区号，默认 +86)。凭证任一缺 → 回 False（退开发日志，绝不静默吞）。
    模板形如「您的验证码为{1}，{2}分钟内有效」→ 参数集 = [验证码, 有效分钟数]。
    成功=SendStatusSet 全为 Ok；成功后**绝不把验证码打进日志**（安全）。
    """
    import hashlib
    import hmac
    import json
    import time
    import urllib.request

    sid = os.getenv("TENCENT_SMS_SECRET_ID", "")
    skey = os.getenv("TENCENT_SMS_SECRET_KEY", "")
    app_id = os.getenv("TENCENT_SMS_SDK_APP_ID", "")
    sign = os.getenv("TENCENT_SMS_SIGN_NAME", "")
    tpl = os.getenv("TENCENT_SMS_TEMPLATE_ID", "")
    if not all((sid, skey, app_id, sign, tpl)):
        print("[verify_code] VERIFY_CODE_PROVIDER=tencent 但腾讯云短信凭证未配齐，走开发日志")
        return False
    region = os.getenv("TENCENT_SMS_REGION", "ap-guangzhou")
    prefix = os.getenv("TENCENT_SMS_PREFIX", "+86")
    phone = account if account.startswith("+") else prefix + account

    host, service, action, version = "sms.tencentcloudapi.com", "sms", "SendSms", "2021-01-11"
    ct = "application/json; charset=utf-8"
    payload = json.dumps({
        "PhoneNumberSet": [phone],
        "SmsSdkAppId": app_id,
        "SignName": sign,
        "TemplateId": tpl,
        "TemplateParamSet": [code, str(_TTL // 60)],
    }, ensure_ascii=False)
    ts = int(time.time())
    date = time.strftime("%Y-%m-%d", time.gmtime(ts))

    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    def _sha(s: str) -> str:
        return hashlib.sha256(s.encode("utf-8")).hexdigest()

    # 1) 规范请求串
    canonical_headers = f"content-type:{ct}\nhost:{host}\nx-tc-action:{action.lower()}\n"
    signed_headers = "content-type;host;x-tc-action"
    canonical_request = "\n".join(["POST", "/", "", canonical_headers, signed_headers, _sha(payload)])
    # 2) 待签字符串
    scope = f"{date}/{service}/tc3_request"
    string_to_sign = "\n".join(["TC3-HMAC-SHA256", str(ts), scope, _sha(canonical_request)])
    # 3) 逐级派生签名密钥
    secret_signing = _hmac(_hmac(_hmac(("TC3" + skey).encode("utf-8"), date), service), "tc3_request")
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    # 4) Authorization
    authorization = (f"TC3-HMAC-SHA256 Credential={sid}/{scope}, "
                     f"SignedHeaders={signed_headers}, Signature={signature}")

    req = urllib.request.Request(
        f"https://{host}", data=payload.encode("utf-8"), method="POST",
        headers={
            "Authorization": authorization, "Content-Type": ct, "Host": host,
            "X-TC-Action": action, "X-TC-Timestamp": str(ts),
            "X-TC-Version": version, "X-TC-Region": region,
        })
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - 固定腾讯云 https 端点
        body = json.loads(resp.read().decode("utf-8"))
    r = body.get("Response") or {}
    if r.get("Error"):
        err = r["Error"]
        print(f"[verify_code] 腾讯云短信失败：{err.get('Code')} {err.get('Message')}")
        return False
    statuses = r.get("SendStatusSet") or []
    ok = bool(statuses) and all(s.get("Code") == "Ok" for s in statuses)
    if not ok:
        print(f"[verify_code] 腾讯云短信未成功：{statuses}")
    return ok


def _send_email(account: str, code: str, purpose: str) -> bool:
    """SMTP 发邮件验证码（stdlib，零依赖）。需 env：SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASS/SMTP_FROM。"""
    import smtplib
    from email.mime.text import MIMEText

    host = os.getenv("SMTP_HOST", "")
    if not host:
        print("[verify_code] VERIFY_CODE_PROVIDER=email 但未配 SMTP_HOST，走开发日志")
        return False
    port = int(os.getenv("SMTP_PORT", "465"))
    user = os.getenv("SMTP_USER", "")
    pwd = os.getenv("SMTP_PASS", "")
    sender = os.getenv("SMTP_FROM", user)
    action = "找回密码" if purpose == "reset" else "注册"
    msg = MIMEText(f"您的 Lucia {action}验证码：{code}，{_TTL // 60} 分钟内有效。请勿泄露。", "plain", "utf-8")
    msg["Subject"] = f"Lucia {action}验证码"
    msg["From"] = sender
    msg["To"] = account
    with smtplib.SMTP_SSL(host, port, timeout=10) as s:
        if user:
            s.login(user, pwd)
        s.sendmail(sender, [account], msg.as_string())
    return True
