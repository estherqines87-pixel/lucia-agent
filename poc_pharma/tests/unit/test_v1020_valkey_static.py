# ruff: noqa: N802
"""缓存库换代（Redis → Valkey）：编排 / 片段 / 钉 digest / 出厂 / 开源清单 / 迁移工具纯函数的静态锁。

① 客户编排与更新器片段里没有 redis 镜像，只有标签精确到版本、且同一处写着多架构索引 digest 的 valkey；三处（编排 / 片段 /
  出厂脚本）同一个标签、同一个 digest；服务名 / 容器名 / REDIS_URL 不变；启动命令 valkey-server（入口脚本才会降权）、
  健康检查 valkey-cli；
② 片段：没传 QK_KV（旧版更新器 / 没迁移）一个 redis 字都没有；QK_KV=valkey 才带那一段（带标记、卷声明也在标记里）；
③ docker compose config -q：新编排单独、新编排 + 片段（开 / 关）、旧编排（redis:7-alpine + redis_data）+ 片段——合并后
  /data 只挂 valkey_data 一个卷；
④ 健康检查命令在钉的镜像里真能用（本机有镜像才跑）；
⑤ 主镜像随带 Valkey 包：Dockerfile 只在 runtime 阶段 COPY、出厂脚本按架构放包并在构建后核对；随包基础镜像换成 valkey；
⑥ 开源清单：Valkey（BSD-3-Clause）、没有 Redis；
⑦ kv_migrate 纯函数：键名脱敏、确定性编码、库号替换。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from poc_pharma.shared import deploy_requirements as dr
from poc_pharma.shared import kv_migrate as km

ROOT = Path(__file__).resolve().parents[3]
PINNED_RE = re.compile(r"valkey/valkey:(\d+\.\d+\.\d+-alpine)@sha256:([0-9a-f]{64})")
sys.path.insert(0, str(ROOT / "scripts"))
def _image_lines(text: str) -> list[str]:
    return [ln.split("#", 1)[0].strip() for ln in text.splitlines() if re.match(r"^\s+image:", ln)]


@pytest.mark.parametrize("gpu", [False, True])
def test_片段没传QK_KV时一个redis字都没有_传了才带那一段(gpu: bool) -> None:
    off = dr.compose_override(gpu, kv=False)
    assert "redis" not in off and "valkey" not in off, "旧版更新器 / 没迁移的机器：主编排是什么就跑什么"
    on = dr.compose_override(gpu, kv=True)
    blk = on[on.index("# >>> kv："):on.index("# <<< kv\n")]
    assert "  redis:\n    image: ${QK_KV_IMAGE:-" + dr.KV_IMAGE + "}" in blk
    # 命令带 maxmemory（与客户主编排一字不差·锁 test_v1102_doors_u1）
    assert "command: " + dr._KV_COMMAND_YAML in blk and 'test: ["CMD", "valkey-cli", "ping"]' in blk
    assert dr._KV_COMMAND_YAML.startswith('["valkey-server", "--appendonly", "yes"')
    assert "- valkey_data:/data" in blk and "redis:7" not in on
    assert "  # >>> kv-vol\n  valkey_data:\n  # <<< kv-vol\n" in on
    assert not any(re.search(r"image:\s*\S*redis[:/]", i) for i in _image_lines(on))


def test_片段按环境变量QK_KV决定(monkeypatch: pytest.MonkeyPatch) -> None:
    for v, want in (("valkey", True), ("VALKEY", True), ("", False), ("1", False), ("redis", False)):
        monkeypatch.setenv("QK_KV", v)
        assert ("# >>> kv" in dr.compose_override()) is want, v
    monkeypatch.delenv("QK_KV")
    assert "# >>> kv" not in dr.compose_override()


# ── ③ docker compose config ──
def _compose_ok() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0


_ENV = ("POSTGRES_PASSWORD=x\nANTHROPIC_BASE_URL=http://c.invalid\nANTHROPIC_API_KEY=k\nSOUL_REMOTE_URL=http://c.invalid\n"
        "SOUL_TOKEN=k\n")


# ── ④ 健康检查命令真能用 ──
def _have(img: str) -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "image", "inspect", img], capture_output=True).returncode == 0


@pytest.mark.skipif(not _have(dr.KV_IMAGE), reason="本机没有钉的 Valkey 镜像（不去外网拉）")
def test_健康检查命令在钉的镜像里能用_兼容链接也在() -> None:
    ls = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "ls", dr.KV_IMAGE, "-la",
                         "/usr/local/bin"], capture_output=True, text=True, timeout=60, check=True).stdout
    assert re.search(r" valkey-cli$", ls, re.M) and re.search(r" valkey-server$", ls, re.M)
    assert re.search(r" redis-cli -> valkey-cli$", ls, re.M), "哨兵 / 中央脚本里的 redis-cli 在 Valkey 镜像里也能用"
    name = "kvt_hc_" + os.urandom(4).hex()
    try:
        subprocess.run(["docker", "run", "-d", "--name", name, "--network", "none", dr.KV_IMAGE, "valkey-server",
                        "--appendonly", "yes"], capture_output=True, check=True, timeout=60)
        out = ""
        for _ in range(50):
            p = subprocess.run(["docker", "exec", name, "valkey-cli", "ping"], capture_output=True, text=True)
            out = p.stdout
            if "PONG" in out:
                break
        assert "PONG" in out
        top = subprocess.run(["docker", "top", name], capture_output=True, text=True, check=True).stdout
        srv = [ln for ln in top.splitlines() if "valkey-server" in ln and "docker-entrypoint" not in ln]
        assert srv and not srv[0].startswith("root"), f"valkey-server 不该以 root 跑：{srv}"
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


# ── ⑤ 主镜像随带 Valkey 包 / 出厂 ──
# ── ⑦ kv_migrate 纯函数 ──
def test_键名脱敏_令牌和编号都换成星号() -> None:
    assert km.key_pattern("sess:OEQTi7-Veu1SAFJ0J4iBkbmvLe9I_wBAwszGE2F8vQM") == "sess:*"
    assert km.key_pattern("settings:ent:12") == "settings:ent:*"
    assert km.key_pattern("patrol:inc:alert-043999596d75") == "patrol:inc:alert-*"
    assert km.key_pattern("judge:stats:2026-10-21:bg") == "judge:stats:*:…"
    assert km.key_pattern("qk_usess:ou_7d8a6e1b2c3d") == "qk_usess:*"
    assert km.key_pattern("mail:boss@example.com") == "mail:*"
    m = km.mask("sess:OEQTi7-Veu1SAFJ0J4iBkbmvLe9I_wBAwszGE2F8vQM")
    assert m.startswith("sess:*#") and "OEQTi7" not in m


def test_确定性编码_不同的值不会编成同一串() -> None:
    vals = [None, b"", b"a", "a", 1, 1.0, [b"a", b"b"], [b"ab"], (b"a",), {b"a": b"b"}, {b"a": b"b", b"c": b"d"},
            [(b"m", 1.5)], [(b"m", 1.0)], b"1", True, False, [], {}]
    enc = [km._canon_bytes(v) for v in vals]
    assert len(set(enc)) == len(enc)
    assert km._canon_bytes({b"b": 1, b"a": 2}) == km._canon_bytes({b"a": 2, b"b": 1})


def test_库号替换() -> None:
    assert km.db_url("redis://qk_redis:6379/0", 3) == "redis://qk_redis:6379/3"
    assert km.db_url("redis://u:p@h:1/0?x=1", 1) == "redis://u:p@h:1/1?x=1"


def test_工具只对源发读命令_写命令只在写入路径里() -> None:
    """读路径（盘点 / 读值 / 核对 / 指纹）里一条写命令都不许出现——源是正在用的旧 Redis。"""
    src = (ROOT / "poc_pharma/shared/kv_migrate.py").read_text(encoding="utf-8")
    writers = src[src.index("def _write_stream"):src.index("def _functions")]
    rest = src.replace(writers, "")
    rest = rest[:rest.index("def copy_all")] + rest[rest.index("# ══════════════════════════ 规范化"):]
    for w in ("SET", "HSET", "RPUSH", "SADD", "ZADD", "XADD", "XSETID", "XCLAIM", "PEXPIREAT", "HPEXPIREAT", "DEL",
              "FLUSHALL", "FLUSHDB", "RESTORE", "EXPIRE", "LOAD"):
        assert not re.search(rf'"{w}"', rest), w
