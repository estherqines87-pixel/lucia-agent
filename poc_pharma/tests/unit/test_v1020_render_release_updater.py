# ruff: noqa: N802
"""渲染容器接进客户机升级链：更新器 / 装机脚本的行为锁（有 NVIDIA 显卡的客户机默认开渲染容器·所有客户机都启用，显卡只决定
加不加速——全设备的专项锁在 test_v1020_render_alldevices*.py）。

整份 auto_update.sh 在临时部署目录里真跑，docker / nvidia-smi / curl / sleep 换成假命令（记下每次调用）：
① 有显卡 + 容器工具：下载渲染镜像 → 载入 → 按本机情况生成编排片段 → .env 写 COMPOSE_PROFILES=render 与 QK_RENDER_SOCK；
   第二轮清单里还是同一份（sha 相同）→ 不下载、不改任何东西；
② 没显卡：照样下载启用（CPU 版），片段里没有显卡申请；
③ 有显卡但没装 NVIDIA 容器工具（docker 申请显卡失败）：照样启用 CPU 版，不申请显卡；
④ Docker <26（或 compose <2.25）：编排片段退回整卷挂载（没有子目录挂载这个键）；
⑤ WSL 宿主才挂 /usr/lib/wsl/lib，原生 Linux 不挂；
⑥ COMPOSE_PROFILES 与原有的合并、停用时只拿掉 render；
⑦ 新渲染镜像起不来 → 退回 lucia-render:prev 那份、记下坏的 sha 不再重下；
⑧ 升级主程序失败回滚时，这一轮才启用的渲染配置一起撤掉；起栈失败时去掉渲染容器重试。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SOCK = "/var/spool/qk/content/_render/agent.sock"
pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="需要 bash")

# ── 假命令 ──────────────────────────────────────────────────────────────────────────────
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
def prof_render():
    return "render" in env_file().get("COMPOSE_PROFILES", "").split(",")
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
    print(os.environ.get("FAKE_ENGINE", "29.4.1")); sys.exit(0)
if a[0] == "info":
    if "{{.MemTotal}}" in a:
        print(os.environ.get("FAKE_DOCKER_MEM", "")); sys.exit(int(os.environ.get("FAKE_DOCKER_INFO_RC", "0")))
    if "{{.OperatingSystem}}" in a:
        print(os.environ.get("FAKE_DOCKER_OS", "Ubuntu 24.04.1 LTS")); sys.exit(0)
    print("Runtimes: io.containerd.runc.v2 runc"); sys.exit(0)
if a[0] == "run":
    if "--gpus" in a:
        sys.exit(int(os.environ.get("FAKE_GPU_RC", "0")))
    if "--device" in a:
        sys.exit(int(os.environ.get("FAKE_DRI_RC", "0")))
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
    if tgt == "qk_render":
        if fmt == "{{.State.Status}}":
            upped = os.path.exists(os.path.join(D, "upped"))
            if os.environ.get("FAKE_RENDER_DOWN_BEFORE_UP") == "1" and not upped:
                print("exited"); sys.exit(0)
            print(os.environ.get("FAKE_RENDER_STATUS", "running"))
        else:
            print(os.environ.get("FAKE_RENDER_HEALTH", "healthy"))
        sys.exit(0)
    if fmt.startswith("{{.Name}} {{.State.Status}}"):
        print("/qk_main running healthy"); sys.exit(0)
    print("/qk_main:running"); sys.exit(0)
if a[0] == "compose":
    if a[1:3] == ["version", "--short"]:
        print(os.environ.get("FAKE_COMPOSE", "5.1.3")); sys.exit(0)
    if "config" in a and "--services" in a:
        svcs = ["postgres", "redis", "main"] + (["render", "renderprep"] if prof_render() else [])
        print("\n".join(svcs)); sys.exit(0)
    if "config" in a:
        sys.exit(0)
    if "ps" in a:
        print("cid-main"); sys.exit(0)
    if "up" in a:
        open(os.path.join(D, "upped"), "w").close()
        explicit = a[a.index("-d") + 1:]
        if os.environ.get("FAKE_UP_FAIL_WITH_RENDER") == "1" and prof_render() and not explicit:
            sys.exit(1)
        sys.exit(int(os.environ.get("FAKE_UP_RC", "0")))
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
FAKE_NVSMI = "#!/usr/bin/env bash\necho 'GPU 0: NVIDIA GeForce RTX 4070 (UUID: GPU-0000)'\n"


def _write(p: Path, txt: str, mode: int = 0o755) -> None:
    p.write_text(txt, encoding="utf-8")
    p.chmod(mode)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _yaml(txt: str) -> dict:
    import yaml
    return yaml.safe_load(txt)


# ── ① 有显卡 + 容器工具：自动启用；同一份不重下 ──────────────────────────────────────────
# ── ② 没显卡（全设备适配）：照样启用 CPU 版，片段里没有显卡申请 ───────────────────────────
# ── ④ Docker <26 / compose <2.25：整卷挂载 ────────────────────────────────────────────
# ── ⑤ WSL 才挂库 ─────────────────────────────────────────────────────────────────────
# ── ⑥ COMPOSE_PROFILES 合并不覆盖 ────────────────────────────────────────────────────
# ── ⑦ 回滚锚点：新渲染镜像起不来 → 退回上一个，坏的不再重下 ───────────────────────────────
# ── ⑧ 升级主程序：渲染一起上；主程序回滚时渲染配置一起撤 ─────────────────────────────────
# ── 老客户机：更新器升级一次，下一轮新更新器自动补上（不用人到现场）──────────────────
# ── 装机脚本：与更新器同一套判断（函数取自更新器） ─────────────────────────────────────────
@pytest.mark.skipif(sys.platform == "darwin", reason="macOS 上跑这条要 GNU 工具")
def test_旧更新器路径_片段默认最保守写法() -> None:
    """旧版更新器只传 QK_HOST_GPU：片段必须是整卷挂载、不挂 WSL 库（任何 compose 版本都校验得过）。"""
    env = {k: v for k, v in os.environ.items() if k not in ("QK_HOST_WSL", "QK_RENDER_SUBPATH")}
    out = subprocess.run([sys.executable, "-m", "poc_pharma.shared.deploy_requirements"], cwd=ROOT,
                         env={**env, "QK_HOST_GPU": "1", "PYTHONPATH": str(ROOT)}, capture_output=True, text=True,
                         check=True).stdout
    assert "subpath" not in out and "/usr/lib/wsl/lib" not in out
    r = _yaml(out)["services"]["render"]
    assert r["volumes"] == ["media_spool:/var/spool/qk"] and r["profiles"] == ["render"]
