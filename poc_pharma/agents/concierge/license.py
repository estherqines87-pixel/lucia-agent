"""正式签名许可：Ed25519 签名 license——开箱即用、付费解锁、停付停用。

商业模型（订阅制非买断）：
- 用私钥按月签发 license 文件；客户付费 → 收到当期 license。
- 客户侧只带公钥：验签通过 + 未过期 → 服务可用；停付 = 下一期没有新 license → 到期自然停。
- 改文件/伪造 → 验签失败 → 不激活。私钥永远只在 手里，客户侧无法自己续期。

license 文件格式（JSON）：
  {"payload": {"license_id": "...", "tenant": "...", "expires": "YYYY-MM-DD"},
   "signature": "<base64,对 payload 的紧凑 JSON 串签名>"}

校验顺序（shared/instance_gate.license_ok）：配了 LICENSE_FILE → 走签名校验（最高优先）；
否则退回 v1 时间锁（LICENSE_EXPIRES，开发/演示环境用）。任何异常=不激活（宁可误停不可误放）。

计费只按积分：月度许可已取消、不再签发；对外客服（本目录的 service.py）不再看它。现在只剩整实例许可门
instance_gate.license_ok 还调本模块（默认不配=放行·客户包从不配），要不要一起退役待定。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Kuala_Lumpur")


def canonical_payload(payload: dict) -> str:
    """签名用的规范串：键排序+紧凑分隔，签发与校验两侧必须一字不差。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def verify_license_file(license_path: str, pubkey_path: str) -> tuple[bool, str]:
    """验签名 license。返回 (是否有效, 人话原因)。任何异常 → 无效。"""
    try:
        from poc_pharma.sovereign_bridge.signing import verify_signature

        doc = json.loads(Path(license_path).read_text(encoding="utf-8"))
        payload = doc.get("payload") or {}
        sig = str(doc.get("signature") or "")
        pub = Path(pubkey_path).read_bytes()
        if not verify_signature(pub, canonical_payload(payload), sig):
            return False, "签名校验失败（文件被改动或非官方签发）"
        exp = str(payload.get("expires") or "")
        deadline = datetime.strptime(exp, "%Y-%m-%d").replace(tzinfo=_TZ) + timedelta(days=1)
        if datetime.now(_TZ) >= deadline:
            return False, f"许可已于 {exp} 到期（换上新的 license 文件即恢复）"
        return True, f"有效至 {exp}（tenant={payload.get('tenant', '?')}）"
    except Exception as exc:
        return False, f"许可文件不可用: {exc}"


def signed_license_ok() -> bool | None:
    """配了 LICENSE_FILE → 返回签名校验结果；没配 → None（让调用方退回 v1 时间锁）。"""
    lf = os.getenv("LICENSE_FILE", "").strip()
    if not lf:
        return None
    pub = os.getenv("LICENSE_PUBKEY_FILE", "keys/ceo_public_key.pem").strip()
    ok, reason = verify_license_file(lf, pub)
    if not ok:
        print(f"[license] 未激活: {reason}")
    return ok
