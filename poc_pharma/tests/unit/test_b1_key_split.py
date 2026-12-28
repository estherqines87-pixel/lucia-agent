# ruff: noqa: N802
"""S8「发布钥匙分家」——行为锁（全程临时生成的钥匙·不碰仓库里的真钥匙·不生成任何真钥匙）。

查出的坑：原来的 rotate 给旧钥匙（= 网关挂着的那把·公钥文件第 1 块）写 `not-after`，宽限期一过它**整把作废**——
可网关还在用它在线签模型清单（model_fetch.verify 走同一个验签函数），新客户机的模型下载会一起验不过。
现在：rotate 写 `release-not-after`，只在**升级清单**上到期；模型清单 / 人设配置 / 提示词照旧认它。

① 全流程：导入网关那把 → 分家状态「没开始」→ rotate → 「宽限中」→ 新清单双签（sig=旧钥匙·老机器认；sigs 带新钥匙）
   → 宽限期过后：只有网关那把签的升级清单一律拒（模拟网关被攻破），新钥匙签的照认，网关签的模型清单照认 →「已分家」；
② 截止日规则：not-after 什么都不认、release-not-after 只管升级清单、写坏当已过期、两个都写取早的；
③ 桌面端：同步脚本与签名脚本按同口径取截止日；
④ release.sh 预检提醒没分家（不拦）。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

from poc_pharma.shared import release_manifest as rm

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
D = 86400.0


def _keys() -> tuple[bytes, bytes]:
    from poc_pharma.sovereign_bridge import signing
    return signing.generate_keypair()


def _manifest(version: str) -> dict[str, Any]:
    return {"version": version, "images": {"amd64": {"url": f"https://c/lucia-agent-{version}-amd64.tar.gz",
                                                     "sha256": "a" * 64}},
            "min_version": "", "notes": "", "issued_at": str(int(time.time()))}


def test_截止日规则() -> None:
    assert rm.block_cutoff({}) is None
    assert rm.block_cutoff({"not-after": "2030-01-01"}) == rm.block_cutoff({"not-after": "2030-01-01"}, rm.PURPOSE_MODELS)
    assert rm.block_cutoff({rm.RELEASE_NOT_AFTER: "2030-01-01"}, rm.PURPOSE_MODELS) is None
    both = {"not-after": "2031-01-01", rm.RELEASE_NOT_AFTER: "2030-01-01"}
    assert rm.block_cutoff(both) == rm.not_after_ts("2030-01-01")
    assert rm.block_cutoff(both, rm.PURPOSE_MODELS) == rm.not_after_ts("2031-01-01")
    assert rm.block_cutoff({rm.RELEASE_NOT_AFTER: "someday"}) == 0.0, "写坏 = 当已过期（宁可少认）"
    a_priv, a_pub = _keys()
    _, b_pub = _keys()
    bundle = (f"{rm.KEY_META_PREFIX} {rm.RELEASE_NOT_AFTER}=2000-01-01\n").encode() + a_pub + b_pub
    assert rm.live_public_keys(bundle) == [b_pub]
    assert rm.live_public_keys(bundle, purpose=rm.PURPOSE_MODELS) == [a_pub, b_pub]
    payload = rm.sign_payload(_manifest("1.0.0"), [a_priv])
    assert rm.verify_manifest(payload, bundle) is None and rm.verify_manifest(payload, a_pub) is not None
    assert rm.split_stage(b"")["stage"] == "unknown"
