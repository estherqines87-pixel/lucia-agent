# ruff: noqa: N802
"""计算环境进客户机发布链（计算沙箱原定）——行为锁。

覆盖：编排三处（中央 / 客户主编排 / 更新器覆盖片段）同一形状、出厂打包与硬闸接线、发布链（中央清单 compute_images /
取货证白名单 / 网关附取货地址 / 运维组件透传 / 服务方后台列包）、客户机更新器（整份 auto_update.sh 在临时部署目录里真跑，
docker / curl / sleep 换成假命令）：同版本补装并启用、第二轮同一份不重下、名字不对拒用、明确关掉、起不来防抖与停用、
新镜像起不来退回上一个、升级失败回滚撤配置、起栈失败去掉可选容器重试、磁盘守护保留当前 + 上一个。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
CUST = ROOT / "deploy/customer"
SOCK = "/run/qk/compute/agent.sock"


def _yaml(txt: str) -> Any:
    import yaml
    return yaml.safe_load(txt)


def test_覆盖片段里计算容器不随显卡等条件变化() -> None:
    from poc_pharma.shared import deploy_requirements as dr
    a = _yaml(dr.compose_override(gpu=False, wsl=False, subpath=False, kv=False, hostsync=False))["services"]["compute"]
    b = _yaml(dr.compose_override(gpu=True, wsl=True, subpath=True, kv=True, hostsync=True))["services"]["compute"]
    assert a == b


# ═══════════════ 中央发布链 ═══════════════
def _mk_pkgs(d: Path, version: str, names: list[str]) -> None:
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        (d / n.format(v=version)).write_bytes(n.encode() * 3)


def _signed(manifest: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from poc_pharma.shared import release_manifest as rm
    k = Ed25519PrivateKey.generate()
    priv = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    pub = k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return rm.sign_payload(manifest, [priv]), pub


def test_客户端判定_升级轮与同版本轮都给计算镜像地址() -> None:
    from poc_pharma.shared import release_manifest as rm
    man = {"version": "1.3.74", "images": {"amd64": {"url": "https://x.invalid/a", "sha256": "a" * 64}},
           "min_version": "", "notes": "", "issued_at": "",
           "compute_images": {"amd64": {"url": "https://x.invalid/c", "sha256": "c" * 64}}}
    payload, pub = _signed(man)
    up = rm.decide_update("1.3.73", payload, pub, "amd64")
    assert up["update"] is True and up["compute_url"] == "https://x.invalid/c" and up["compute_sha256"] == "c" * 64
    same = rm.decide_update("1.3.74", payload, pub, "amd64")
    assert same["update"] is False and same["compute_url"] == "https://x.invalid/c", "同版本补装轮也给"
    other = rm.decide_update("1.3.74", payload, pub, "arm64")
    assert "compute_url" not in other, "本架构没有就不给"
    newer = rm.decide_update("1.3.75", payload, pub, "amd64")
    assert "compute_url" not in newer, "版本不等绝不给（计算镜像与主程序同版发布）"


def test_运维组件透传取货地址_只挑本架构() -> None:
    from poc_pharma.shared import constant_agent as ca
    d: dict[str, Any] = {"compute_url": "https://x.invalid/c"}
    ca._pick_direct_urls({"compute_url_direct": {"amd64": "https://x.invalid/d/amd", "arm64": "https://x.invalid/d/arm"}},
                         d, "arm64")
    assert d["compute_url_direct"] == "https://x.invalid/d/arm"
    d2: dict[str, Any] = {}
    ca._pick_direct_urls({"compute_url_direct": {"amd64": "u"}}, d2, "amd64")
    assert "compute_url_direct" not in d2, "公开地址不在结果里就不透传"


def test_取货证白名单认计算镜像包名() -> None:
    from poc_pharma.shared import server_feed as sf
    assert sf.is_server_asset("lucia-compute-1.3.74-amd64.tar.gz")
    assert sf.is_server_asset("lucia-compute-1.3.74-arm64.tar.gz")
    assert not sf.is_server_asset("lucia-compute-1.3.74-amd64.tar.gz.sha256")
    assert not sf.is_server_asset("lucia-computer-1.3.74-amd64.tar.gz")
    assert not sf.is_server_asset("../lucia-compute-1.3.74-amd64.tar.gz")


# ═══════════════ 客户机更新器（真跑 auto_update.sh）═══════════════
FAKE_DOCKER = r'''#!@PY@
import hashlib, json, os, subprocess, sys
D = os.environ["FAKE_DIR"]
a = sys.argv[1:]
with open(os.path.join(D, "docker.log"), "a") as f:
    f.write(" ".join(a) + "\n")
imgs_p = os.path.join(D, "images")
imgs = [x for x in open(imgs_p).read().split("\n") if x] if os.path.exists(imgs_p) else []
def save():
    open(imgs_p, "w").write("\n".join(sorted(set(imgs))) + "\n")
def env_file():
    try:
        return dict(l.split("=", 1) for l in open(".env").read().splitlines() if "=" in l)
    except OSError:
        return {}
def profs():
    return env_file().get("COMPOSE_PROFILES", "").split(",")
if a[:3] == ["exec", "-i", "qk_constant"]:
    sys.stdout.write(open(os.path.join(D, "decide")).read()); sys.exit(0)
if a[:2] == ["image", "inspect"]:
    ref = a[-1]
    if ref not in imgs:
        sys.exit(1)
    if "-f" in a:
        print("sha256:" + hashlib.sha256(ref.encode()).hexdigest())
    sys.exit(0)
if a[0] == "load":
    ref = open(a[a.index("-i") + 1]).read().split("IMAGE=", 1)[1].split()[0]
    imgs.append(ref); save(); print("Loaded image: " + ref); sys.exit(0)
if a[0] == "tag":
    if a[1] in imgs:
        imgs.append(a[2]); save(); sys.exit(0)
    sys.exit(1)
if a[0] == "version":
    print("29.4.1"); sys.exit(0)
if a[0] == "info":
    if "{{.NCPU}}" in a:
        print(os.environ.get("FAKE_NCPU", "8")); sys.exit(0)
    if "{{.MemTotal}}" in a:
        print(""); sys.exit(0)
    if "{{.OperatingSystem}}" in a:
        print("Ubuntu 24.04.1 LTS"); sys.exit(0)
    print("Runtimes: runc"); sys.exit(0)
if a[0] == "run":
    if "--gpus" in a or "--device" in a:
        sys.exit(125)
    if "poc_pharma.shared.deploy_requirements" in a:
        env = dict(os.environ, PYTHONPATH=os.environ["FAKE_REPO"])
        for i, x in enumerate(a):
            if x == "-e":
                k, v = a[i + 1].split("=", 1); env[k] = v
        r = subprocess.run([os.environ["FAKE_PY"], "-m", "poc_pharma.shared.deploy_requirements"], env=env,
                           capture_output=True, text=True, cwd=os.environ["FAKE_REPO"])
        sys.stdout.write(r.stdout); sys.stderr.write(r.stderr); sys.exit(r.returncode)
    sys.exit(0)
if a[0] == "create":
    print("cid-create"); sys.exit(0)
if a[0] == "cp":
    src = os.environ.get("FAKE_IMG_SCRIPTS")
    if not src:
        sys.exit(1)
    import shutil
    for n in os.listdir(src):
        if n.endswith(".sh"):
            shutil.copy(os.path.join(src, n), os.path.join(a[2], n))
    sys.exit(0)
if a[0] == "inspect":
    tgt, fmt = a[-1], a[a.index("-f") + 1] if "-f" in a else ""
    if tgt == "qk_compute":
        if not os.path.exists(os.path.join(D, "upped")) and os.environ.get("FAKE_COMPUTE_DOWN_BEFORE_UP") == "1":
            print("exited"); sys.exit(0)
        if fmt == "{{.State.Status}}":
            print(os.environ.get("FAKE_COMPUTE_STATUS", "running"))
        else:
            img = env_file().get("QK_COMPUTE_IMAGE", "")
            badimg = os.environ.get("FAKE_COMPUTE_BAD_IMAGE", "")
            print("unhealthy" if (badimg and img == badimg) else os.environ.get("FAKE_COMPUTE_HEALTH", "healthy"))
        sys.exit(0)
    if tgt in ("qk_render", "qk_hostsync"):
        print(""); sys.exit(0)
    if fmt.startswith("{{.Name}} {{.State.Status}}"):
        print("/qk_main running healthy"); sys.exit(0)
    print("/qk_main:running"); sys.exit(0)
if a[0] == "compose":
    if a[1:3] == ["version", "--short"]:
        print("5.1.3"); sys.exit(0)
    if "config" in a and "--services" in a:
        svcs = ["postgres", "redis", "main"] + (["compute"] if "compute" in profs() else [])
        print("\n".join(svcs)); sys.exit(0)
    if "config" in a:
        sys.exit(0)
    if "ps" in a:
        print("cid-main"); sys.exit(0)
    if "up" in a:
        open(os.path.join(D, "upped"), "w").close()
        explicit = a[a.index("-d") + 1:]
        with open(os.path.join(D, "up.log"), "a") as f:
            f.write(" ".join(explicit) + "|" + ",".join(profs()) + "\n")
        if os.environ.get("FAKE_UP_FAIL_WITH_COMPUTE") == "1" and "compute" in profs() and not explicit:
            sys.exit(1)
        sys.exit(int(os.environ.get("FAKE_UP_RC", "0")))
    sys.exit(0)
if a[0] == "rm":
    sys.exit(0)
sys.exit(0)
'''
FAKE_CURL = r'''#!@PY@
import json, os, shutil, sys
D = os.environ["FAKE_DIR"]
a = sys.argv[1:]
url = [x for x in a if x.startswith("http")][-1]
with open(os.path.join(D, "curl.log"), "a") as f:
    f.write(("POST " if "POST" in a else "GET ") + url + "\n")
if "-o" in a:
    urls = json.load(open(os.path.join(D, "urls.json")))
    if url not in urls:
        sys.exit(22)
    shutil.copyfile(urls[url], a[a.index("-o") + 1]); sys.exit(0)
if "/health" in url:
    sys.exit(int(os.environ.get("FAKE_HEALTH_RC", "0")))
sys.exit(0)
'''


def _write(p: Path, txt: str, mode: int = 0o755) -> None:
    p.write_text(txt, encoding="utf-8")
    p.chmod(mode)


_need_bash = pytest.mark.skipif(not shutil.which("bash"), reason="需要 bash")


if os.name == "nt":  # pragma: no cover
    pytestmark = pytest.mark.skip(reason="需要 bash")


def test_自检导库_不直接用只读预建缓存_root时降成代理身份_1115() -> None:
    """出厂闸 C1 以去掉全部能力的 root 在只读根里跑 --selftest：导库子进程原来 MPLCONFIGDIR=只读预建缓存 → 两架构出厂必失败。
    现在：拷一份到可写临时目录再导入；以 root 跑时子进程先降成代理身份（真作业从不以 root 导库）。真容器版见
    test_compute_container_e2e.test_自检_按出厂闸C1同一套限制能过_1115（设 LUCIA_TEST_COMPUTE_IMAGE 才跑）。"""
    import inspect

    from poc_pharma.shared import compute_agent as ca
    src = inspect.getsource(ca.selftest)
    assert '"MPLCONFIGDIR": mpl_seed()' not in src
    assert "copytree" in src and "os.environ['MPLCONFIGDIR'] = d" in src
    assert "preexec_fn=_selftest_as_agent if os.geteuid() == 0 else None" in src
    helper = inspect.getsource(ca._selftest_as_agent)
    assert "agent_ids()" in helper and "setresuid(au, au, au)" in helper and "setgroups([])" in helper
