"""桌面端自动更新清单 Ed25519 验签行为锁（代码签名证书到手前的过渡）。

链路：验不过 / 没 .sig =不下载、不弹更新、只上报固定枚举的错误签名；版本比较（不许降级）仍交 electron-updater。

锁死：
- 公钥一致：manifest_sig.cjs 内嵌两段由 sync_desktop_release_keys.py 从 keys/_public_key.pem（客户机镜像 COPY 的那份）
  生成——第 1 块=LEGACY、第 2 块起=RELEASE_KEYS（轮换细节锁在 test_s5_1105_desktop_release_key）；
- 签名脚本：正签可验、字段与旁路同值、幂等、私钥缺/公钥不配对 → 退出非零且清单一个字节不动；
- release.sh：签名在发布（mv 进 updates/）之前、两份清单都签、没签成退出非零且旧清单不动、暂存目录清理、bash -n；
- update_feed：.sig 与清单同闸（公开路径 403·签名通道 200·server/ 不受影响）；
- manifest_sig.cjs 用 node 真跑：正签通过 / 改一字节拒 / 缺 sig 拒 / 签名坏形状拒 / 降级标记 upgrade=false /
  一次性钥匙签的对内嵌公钥必拒；infoMatches 对照 electron-updater 的 UpdateInfo；
- main.cjs：所有 checkForUpdates 都先过验签、autoDownload 关、update-available 先对照再 downloadUpdate、
  Mac 手动通道同样验、不设 allowDowngrade=true、上报只带枚举不带内容。
"""
from __future__ import annotations

import shutil

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma.shared import update_feed

VER = "9.9.9"
X64 = f"LuciaAI-Setup-{VER}.exe"
MAC_ARM = f"LuciaAI-{VER}-arm64-mac.zip"
MAC_X64 = f"LuciaAI-{VER}-x64-mac.zip"
_BASE = {X64: b"x64-installer-bytes" * 50, MAC_ARM: b"mac-arm", MAC_X64: b"mac-x64"}

_need_node = pytest.mark.skipif(not shutil.which("node"), reason="需要 node 跑 manifest_sig.cjs")

_SAMPLE_WIN = (f"version: {VER}\nfiles:\n  - url: {X64}\n    sha512: AAA=\n    size: 5\n"
               f"path: {X64}\nsha512: AAA=\nreleaseDate: '2026-11-02T00:00:00.000Z'\n")
_SAMPLE_MAC = (f"version: {VER}\nfiles:\n  - url: {MAC_ARM}\n    sha512: BBB=\n  - url: {MAC_X64}\n    sha512: CCC=\n"
               f"path: {MAC_ARM}\nsha512: BBB=\nreleaseDate: '2026-11-02T00:00:00.000Z'\n")


# ───────────────────────── 三处公钥一致 ─────────────────────────

# ───────────────────────── 签名脚本 ─────────────────────────

# ───────────────────────── release.sh ─────────────────────────

# ───────────────────────── update_feed：.sig 同闸 ─────────────────────────

@pytest.mark.parametrize("path,expected", [
    ("latest.yml.sig", True), ("/latest-mac.yml.sig", True), ("LATEST.YML.SIG", True),
    ("server/latest.yml.sig", False), ("foo.sig", False), ("latest-linux.yml.sig", False),
])
def test_sig旁路文件_归桌面闸(path, expected) -> None:
    assert update_feed.is_desktop_asset(path) is expected


def test_sig旁路文件_公开路径403_签名通道200(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UPDATES_FEED_SECRET", "test-feed-secret-sig")
    monkeypatch.setenv("FF_UPDATES_GATE", "1")
    (tmp_path / "latest.yml").write_text("version: 9.9.9\n")
    (tmp_path / "latest.yml.sig").write_text("AAAA\n")
    (tmp_path / "server").mkdir()
    (tmp_path / "server" / "latest.yml.sig").write_text("srv")
    from poc_pharma.main import _GatedUpdates
    app = FastAPI()
    app.mount("/updates", _GatedUpdates(directory=str(tmp_path)), name="updates")
    c = TestClient(app)
    assert c.get("/updates/latest.yml.sig").status_code == 403, "裸访问 .sig 与清单一样 403"
    # server/* 另有服务端镜像闸（test_v1102_doors_u3）——把它单独关掉，核对桌面闸本身不碰 server/
    monkeypatch.setenv("FF_UPDATES_SERVER_GATE", "0")
    assert c.get("/updates/server/latest.yml.sig").status_code == 200, "server/* 不归桌面闸"
    monkeypatch.delenv("FF_UPDATES_SERVER_GATE", raising=False)
    import poc_pharma.main as m
    monkeypatch.setattr(m, "_updates_dir", str(tmp_path))
    c2 = TestClient(m.app)
    tok = update_feed.make_token(3600)
    r = c2.get(f"/updates/d/{tok}/latest.yml.sig")
    assert r.status_code == 200 and r.text.strip() == "AAAA"
    assert c2.head(f"/updates/d/{tok}/latest.yml.sig").status_code == 200
    assert c2.get("/updates/d/bad.token/latest.yml.sig").status_code == 403
    assert c2.get(f"/updates/d/{tok}/foo.sig").status_code == 404


# ───────────────────────── manifest_sig.cjs：node 真跑 ─────────────────────────

_NODE_HARNESS = r"""
const m = require(process.argv[1]);
const c = JSON.parse(process.argv[2]);
const out = {};
out.good = m.evaluate(c.text, c.sig, "1.3.72", c.pub);
out.good_default_key = m.evaluate(c.text, c.sig, "1.3.72");           // 一次性钥匙签的对内嵌公钥必拒
out.tamper_byte = m.evaluate(c.text.replace("sha512: AAA=", "sha512: AAB="), c.sig, "1.3.72", c.pub);
out.tamper_version = m.evaluate(c.text.replace("version: 9.9.9", "version: 9.9.8"), c.sig, "1.3.72", c.pub);
const bare = c.text.replace(/^x-lucia-sig:[^\n]*\n/m, "");   // 只剩旁路签名（清单内那行也带着合法签名）
out.no_sig = m.evaluate(bare, "", "1.3.72", c.pub);
out.null_sig = m.evaluate(bare, null, "1.3.72", c.pub);
out.bad_b64 = m.evaluate(bare, "not base64!!", "1.3.72", c.pub);
out.short_sig = m.evaluate(bare, Buffer.from("x").toString("base64"), "1.3.72", c.pub);
out.sig_flip = m.evaluate(bare, (() => { const b = Buffer.from(c.sig.trim(), "base64"); b[0] ^= 1; return b.toString("base64"); })(), "1.3.72", c.pub);
out.other_key_sig = m.evaluate(bare, c.other_sig, "1.3.72", c.pub);
out.line_only = m.evaluate(c.text, "", "1.3.72", c.pub);       // 旁路缺、清单内那行有合法签名 → 认
out.line_garbage_only = m.evaluate(bare + "x-lucia-sig: garbage AAAA\n", "", "1.3.72", c.pub);
out.downgrade = m.evaluate(c.text, c.sig, "10.0.0", c.pub);
out.same = m.evaluate(c.text, c.sig, "9.9.9", c.pub);
out.no_embedded_field = m.evaluate(c.text.replace(/^x-lucia-sig:[^\n]*\n/m, ""), c.sig, "1.3.72", c.pub);
out.extra_sig_line = m.evaluate(c.text + "x-lucia-sig: garbage\n", c.sig, "1.3.72", c.pub);
out.empty = m.evaluate("", c.sig, "1.3.72", c.pub);
out.mac = m.evaluate(c.mac_text, c.mac_sig, "1.3.72", c.pub);
out.upgrade_cases = [["1.3.72","1.3.73"],["1.3.72","1.3.72"],["1.3.72","1.3.71"],["1.3.9","1.3.10"],["1.3.72","2.0.0"],["1.3.72",""]].map(([a,b]) => m.isUpgrade(a,b));
const v = out.good;
out.match_ok = m.infoMatches({ version: "9.9.9", files: [{ url: c.x64, sha512: "AAA=", size: 5 }] }, v);
out.match_sha = m.infoMatches({ version: "9.9.9", files: [{ url: c.x64, sha512: "ZZZ=" }] }, v);
out.match_ver = m.infoMatches({ version: "9.9.10", files: [{ url: c.x64, sha512: "AAA=" }] }, v);
out.match_extra = m.infoMatches({ version: "9.9.9", files: [{ url: c.x64, sha512: "AAA=" }, { url: "evil.exe", sha512: "AAA=" }] }, v);
out.match_none = m.infoMatches({ version: "9.9.9", files: [{ url: c.x64, sha512: "AAA=" }] }, null);
out.match_nofiles = m.infoMatches({ version: "9.9.9", files: [] }, v);
process.stdout.write(JSON.stringify(out));
"""


# ───────────────────────── main.cjs 接线锁 ─────────────────────────
