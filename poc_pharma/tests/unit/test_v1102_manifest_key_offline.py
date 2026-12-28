# ruff: noqa: N802
"""客户机升级清单的签名私钥离线保管——行为锁。

以前：gateway 容器挂着 私钥，/update/manifest 每次请求现签 → 进得了容器 / 读得到中央 .env 就能签任何清单。现在：清单在
发版机宿主用口令保护的离线钥匙预签、整份存进发布记录，网关只原样下发。

① 预签清单验签通过 / 改一字节拒；② 网关没有私钥 env 也能下发预签清单，签名部分逐字节不变；
③ 缺预签清单 → 503「清单未签」+ 告警，**不**退回现场签（私钥摆在那也不用）；库里被改 / 版本不一致 / 公钥读不到都 503；
④ 实例专属字段（取货凭证）只在签名区外，不影响签名部分；⑤ 公钥文件多把钥匙 + not-after 宽限 + sigs 多签（旧客户端只看 sig 照常）；
⑥ release_key.py 对假钥匙的 init / check / show-pub / rotate / retire-prev（口令错拒·不回显私钥·0600）；
⑦ sign_release_manifest 自验（钥匙不在公钥文件里拒签）+ 轮换期双签；⑧ 服务方后台「发布」没预签 400、预签与包不一致 400；
⑨ release.sh：预检口令 → 4c 签 → 5/9 带清单发布 → 8/9 核对，dry-run 不碰钥匙，口令不进命令行。
全程用临时生成的钥匙，不碰仓库里的真钥匙。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _keys() -> tuple[bytes, bytes]:
    from poc_pharma.sovereign_bridge import signing
    return signing.generate_keypair()


def _manifest(version: str = "1.3.73") -> dict[str, Any]:
    return {"version": version,
            "images": {"amd64": {"url": f"https://c/updates/server/lucia-agent-{version}-amd64.tar.gz", "sha256": "a" * 64},
                       "arm64": {"url": "", "sha256": ""}},
            "min_version": "", "notes": "稳定性与安全增强", "issued_at": str(int(time.time()))}


def _patch_gates(mp: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import instance_gate, points, webauth
    mp.setattr(instance_gate, "is_active", lambda: True)

    async def _by_tok(tok: str) -> dict[str, Any] | None:
        return {"enterprise_id": 7, "status": "active"} if tok == "good" else None

    async def _active(eid: int) -> bool:
        return True

    async def _pstate(eid: int) -> dict[str, Any]:
        return {"ok": True, "balance": 100}

    mp.setattr(webauth, "get_enterprise_by_gateway_token", _by_tok)
    mp.setattr(webauth, "enterprise_active", _active)
    mp.setattr(points, "points_state", _pstate)


# ═══ ① 预签清单：验签通过 / 改一字节拒 ══════════════════════════════════════════════════════
def test_预签清单_验签通过_改一字节拒() -> None:
    from poc_pharma.shared import release_manifest as rm
    priv, pub = _keys()
    signed = rm.sign_payload(_manifest(), [priv])
    assert rm.verify_manifest(signed, pub) == signed["manifest"]
    blob = json.dumps(signed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    # 清单正文任何一字节（版本 / sha 的一位 / 备注一个字）→ 拒
    for old, new in (('"version":"1.3.73"', '"version":"1.3.74"'), ('"sha256":"' + "a" * 64, '"sha256":"b' + "a" * 63),
                     ("稳定性与安全增强", "稳定性与安全增弓")):
        assert blob.count(old) == 1, old
        assert rm.verify_manifest(json.loads(blob.replace(old, new)), pub) is None
    # 签名本身改一字节也拒；模拟中央用自己的钥匙签也拒
    bad = dict(signed)
    bad["sig"] = ("B" if signed["sig"][0] != "B" else "C") + signed["sig"][1:]
    assert rm.verify_manifest(bad, pub) is None
    evil, _ = _keys()
    assert rm.verify_manifest(rm.sign_payload(_manifest(), [evil]), pub) is None


# ═══ ⑤ 公钥多把 + not-after 宽限 + sigs 多签 ═════════════════════════════════════════════
def test_公钥多把轮换_旧钥匙宽限期内认_过期不认_旧客户端只看sig照常() -> None:
    from poc_pharma.shared import release_manifest as rm
    from poc_pharma.sovereign_bridge import signing
    p_old, u_old = _keys()
    p_new, u_new = _keys()
    bundle = (b"# lucia-release-key: id=old not-after=2026-12-01\n" + u_old
              + b"# lucia-release-key: id=new\n" + u_new)
    before, after = 1796000000.0, 1797000000.0        # （not-after=2026-12-01 当天结束）
    assert [m.get("id") for m, _ in rm.pem_blocks(bundle)] == ["old", "new"]
    assert len(rm.live_public_keys(bundle, before)) == 2 and len(rm.live_public_keys(bundle, after)) == 1
    man = _manifest()
    # 轮换期：sig=旧钥匙（旧客户端只认旧公钥·只看 sig）、sigs=新+旧
    dual = rm.sign_payload(man, [p_new, p_old], compat_index=1)
    assert dual["sig"] == dual["sigs"][1] and len(dual["sigs"]) == 2
    assert rm.verify_manifest(dual, u_old) is not None, "旧客户端（单把旧公钥）照常验过"
    assert rm.verify_manifest({"manifest": man, "sig": dual["sig"]}, u_old) is not None
    assert rm.verify_manifest(dual, bundle, now_ts=before) is not None
    assert rm.verify_manifest(dual, bundle, now_ts=after) is not None, "过期后靠 sigs 里的新签名"
    # 只有旧钥匙签的：宽限期内认，过期不认
    only_old = rm.sign_payload(man, [p_old])
    assert rm.verify_manifest(only_old, bundle, now_ts=before) is not None
    assert rm.verify_manifest(only_old, bundle, now_ts=after) is None
    # 只有新钥匙签的：任何时候都认（新公钥没写 not-after）
    only_new = rm.sign_payload(man, [p_new])
    assert rm.verify_manifest(only_new, bundle, now_ts=before) and rm.verify_manifest(only_new, bundle, now_ts=after)
    assert rm.verify_manifest(only_new, u_old) is None, "没升级到带新公钥那一版的机器不认新钥匙（fail-closed）"
    # not-after 写坏 = 当已过期（宁可少认）；sigs 不是列表 / 塞垃圾不崩
    broken = b"# lucia-release-key: not-after=someday\n" + u_old
    assert rm.verify_manifest(only_old, broken) is None
    assert rm.verify_manifest({**only_old, "sigs": "junk"}, u_old) is not None
    assert rm.verify_manifest({**only_old, "sigs": [1, None, "AAAA"] * 10}, u_old) is not None
    # 标准 PEM 读取器仍取第一块 → 人设配置 / 提示词验签用的还是第一把（注释行不碍事）
    assert signing.load_public_key(bundle).public_bytes_raw() == signing.load_public_key(u_old).public_bytes_raw()
    # 旧的单签名单钥匙清单与旧公钥文件走的还是同一条路
    assert rm.decide_update("1.3.72", only_old, u_old, "amd64", now_ts=before)["update"] is True
    # 模型清单同一条验签路也认多把
    from poc_pharma.shared import model_fetch
    mm = {"kind": model_fetch.KIND, "models": [], "note": "", "issued_at": "1"}
    assert model_fetch.verify(model_fetch.sign_manifest(mm, p_new), bundle) is not None


@pytest.fixture
def keyenv(tmp_path: Path) -> dict[str, Any]:
    priv, pub = _keys()
    (tmp_path / "ceo_priv.pem").write_bytes(priv)
    (tmp_path / "bundle.pem").write_bytes(pub)
    kd = tmp_path / "kd"
    return {"priv": priv, "pub": pub, "kd": kd, "bundle": tmp_path / "bundle.pem", "src": tmp_path / "ceo_priv.pem",
            "env": {"LUCIA_RELEASE_KEY_DIR": str(kd), "LUCIA_SIGN_PASS": "pw-测试-1"}}


# ═══ ⑦ sign_release_manifest：自验 + 双签 + 文件落点 ═══════════════════════════════════
def _fake_updates(tmp_path: Path, version: str = "1.3.73") -> Path:
    d = tmp_path / "updates" / "server"
    d.mkdir(parents=True, exist_ok=True)
    for n in (f"lucia-agent-{version}-amd64.tar.gz", f"lucia-agent-{version}-arm64.tar.gz",
              f"lucia-kbvision-{version}-amd64.tar.gz", f"lucia-render-{version}-amd64.tar.gz",
              f"lucia-render-{version}-amd64-amd.tar.gz"):
        (d / n).write_bytes(n.encode())
    return tmp_path / "updates"
