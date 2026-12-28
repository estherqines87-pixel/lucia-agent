"""测试共用：把真 release.sh 的 --publish-desktop 段拷进沙箱跑（不碰真 updates/·不抢真 heavy.lock·不碰任何真钥匙）。

桌面清单要 Ed25519 签名；起签名钥匙＝口令保护的离线发布钥匙：沙箱里现生成**一次性**钥匙、用一次性口令加密放进临时
LUCIA_RELEASE_KEY_DIR，公钥文件放沙箱 keys/_public_key.pem
"""
from __future__ import annotations

import os
import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[3]
TEST_PASS = "pw-沙箱-一次性"


def make_keys(d: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    from poc_pharma.sovereign_bridge.signing import generate_keypair
    d.mkdir(parents=True, exist_ok=True)
    priv, pub = generate_keypair()
    (d / "priv.pem").write_bytes(priv)
    (d / "pub.pem").write_bytes(pub)
    return d / "priv.pem", d / "pub.pem"


def read_or_none(upd: pathlib.Path, name: str) -> str | None:
    f = upd / name
    return f.read_text() if f.exists() else None


_LUCIA_LINES_RE = re.compile(r"^x-lucia-(?:sig|signed-at):[^\n]*\n", re.M)


def strip_lucia_lines(text: str) -> str:
    """去掉 追加的两行（签名/签发时间），剩下的就是 及以前的清单形状。"""
    return _LUCIA_LINES_RE.sub("", text)


def stage_dirs(upd: pathlib.Path) -> list[str]:
    return sorted(n for n in os.listdir(upd) if n.startswith(".stage."))
