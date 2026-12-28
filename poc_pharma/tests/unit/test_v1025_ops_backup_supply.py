# ruff: noqa: N802
"""I 路修复 的行为锁：

B-1 客户机备份只备 Postgres → 现在四段：数据库 / 缓存库快照（--rdb 失败退 BGSAVE）/ .env 加密包（有口令才做·没口令日志
    + 缓存库状态提醒老板抄 CONVO_ENC_KEY）/ 素材增量镜像（排除可重生成件与暂存·余量不够只提醒）；恢复脚本按新格式演练；
    宿主脚本随镜像带走（hostsync / _sync_host_scripts 的 *.sh 口径）；Mac bash 3.2 真跑。S-1 Electron 44.10.0（42 线已
    EOL）/ electron-builder 26.18.0 / electron-updater 6.8.11（锁文件同步）。S-2 基础镜像 digest 换到上游当前值 + 根
    Dockerfile rtdeps 阶段 apt-get upgrade + 出厂脚本显式传 PY_BASE 并先核对。B-4 磁盘守护：告警里附「空间都去哪了」（
    素材按类型 / 模型 / 备份目录 / 镜像 / 缓存库）、自家日志封顶、仍一个数据卷都不碰。整份 backup_customer.sh 在假客户
    机（假 docker）上真跑；素材镜像那段在容器里跑的小脚本也真跑（假 docker 把 -v 映射成本机目录）。
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from poc_pharma.shared import backup_status

ROOT = Path(__file__).resolve().parents[3]
CUST = ROOT / "deploy/customer"
pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="需要 bash")

_FAKE_DOCKER = r'''#!/usr/bin/env bash
# 假 docker：记录每次调用；按 $FAKE_ROOT 下的文件模拟容器 / 镜像；docker run 把容器里要跑的小脚本在本机真跑
echo "$*" >> "$FAKE_ROOT/docker.log"
cmd="${1:-}"; shift || true
_last() { local x; for x in "$@"; do :; done; printf '%s' "$x"; }
case "$cmd" in
  info) echo "/" ;;
  inspect)
    name="$(_last "$@")"
    [ -f "$FAKE_ROOT/containers/$name" ] || { echo "Error: No such object: $name" >&2; exit 1; }
    case "$*" in
      *State.Running*) cat "$FAKE_ROOT/containers/$name" ;;
      *Config.Image*) cat "$FAKE_ROOT/containers/$name.image" 2>/dev/null || echo "valkey/valkey:9.1.2-alpine" ;;
      *) echo "[]" ;;
    esac ;;
  create)   # 一次性容器：create --name NAME … → 先是停着的
    while [ $# -gt 0 ]; do [ "$1" = --name ] && { echo "true" > "$FAKE_ROOT/containers/$2"; echo "$2" > "$FAKE_ROOT/containers/$2.stopped"; }; shift; done ;;
  start) name="$(_last "$@")"; rm -f "$FAKE_ROOT/containers/$name.stopped"; echo "true" > "$FAKE_ROOT/containers/$name" ;;
  rm) name="$(_last "$@")"; rm -f "$FAKE_ROOT/containers/$name" "$FAKE_ROOT/containers/$name.stopped" ;;
  logs) exit 0 ;;
  image)
    sub="$1"; shift
    name="$(_last "$@")"
    case "$sub" in
      inspect) [ -f "$FAKE_ROOT/images/$(printf '%s' "$name" | tr '/:' '__')" ] && exit 0; echo "Error: No such image" >&2; exit 1 ;;
      prune) exit 0 ;;
    esac ;;
  images) exit 0 ;;
  ps) exit 0 ;;
  compose) case "$*" in *"config --services"*) printf 'postgres\nredis\nmain\norchestrator\nkbvision\nhostsync\n' ;; *) exit 0 ;; esac ;;
  system) printf 'Images\t25GB\t5GB\n' ;;
  exec)
    c="$1"; shift
    case "$c" in
      qk_postgres|lucia_restore_drill_pg)
        case "$*" in
          pg_dump*) [ "${FAKE_PGDUMP_RC:-0}" = 0 ] || exit "$FAKE_PGDUMP_RC"
                    out=""; while [ $# -gt 0 ]; do [ "$1" = -f ] && out="$2"; shift; done
                    mkdir -p "$FAKE_ROOT/fs/qk_postgres$(dirname "$out")"; printf 'PGDMP-fake-%s' "$(date +%s)" > "$FAKE_ROOT/fs/qk_postgres$out" ;;
          *pg_isready*) exit 0 ;;
          *pg_restore*) echo "pg_restore $c" >> "$FAKE_ROOT/seq.log"; exit 0 ;;
          *psql*) case "$*" in *"DROP DATABASE"*) echo "recreate" >> "$FAKE_ROOT/seq.log" ;; *COUNT*) echo 5 ;; esac ;;
          *) exit 0 ;;
        esac ;;
      lucia_restore_drill_kv)
        case "$*" in *ping*) echo PONG ;; *DBSIZE*) echo 41 ;; *) exit 0 ;; esac ;;
      qk_redis)
        case "$*" in
          *"command -v valkey-cli"*) echo /usr/local/bin/valkey-cli ;;
          *"--rdb"*) [ "${FAKE_RDB_FAIL:-0}" = 1 ] && exit 1; mkdir -p "$FAKE_ROOT/fs/qk_redis/tmp"; printf 'REDIS0011fake-kv' > "$FAKE_ROOT/fs/qk_redis/tmp/_kv.rdb" ;;
          *LASTSAVE*) n=$(cat "$FAKE_ROOT/lastsave.n" 2>/dev/null || echo 0); echo $((1700000000 + n)); echo $((n + 1)) > "$FAKE_ROOT/lastsave.n" ;;
          *BGSAVE*) echo "Background saving started"; mkdir -p "$FAKE_ROOT/fs/qk_redis/data"; printf 'VALKEY080fake-bgsave' > "$FAKE_ROOT/fs/qk_redis/data/dump.rdb" ;;
          *"INFO persistence"*) printf 'rdb_last_bgsave_status:ok\r\n' ;;
          *"CONFIG GET dir"*) printf 'dir\n/data\n' ;;
          *"CONFIG GET dbfilename"*) printf 'dbfilename\ndump.rdb\n' ;;
          *"SET ops:backup:status"*) printf '%s' "$4" > "$FAKE_ROOT/status.json"; echo OK ;;
          *DBSIZE*) echo 42 ;;
          *ping*) echo PONG ;;
          *"du -sk"*) printf '200\t/data\n' ;;
          *) exit 0 ;;
        esac ;;
      qk_main)
        # 磁盘守护的只读统计：把容器路径换成本机假目录后真跑
        script="$(_last "$@")"
        script="${script//\/var\/spool\/qk\/content/$FAKE_CONTENT}"
        script="${script//\/models/$FAKE_MODELS}"
        sh -c "$script" ;;
      *) exit 0 ;;
    esac ;;
  cp)
    src="$1"; dst="$2"
    case "$src" in
      *:*) c="${src%%:*}"; p="${src#*:}"; cp "$FAKE_ROOT/fs/$c$p" "$dst" ;;
      *) c="${dst%%:*}"; p="${dst#*:}"; mkdir -p "$(dirname "$FAKE_ROOT/fs/$c$p")"; cp "$src" "$FAKE_ROOT/fs/$c$p" ;;
    esac ;;
  run)
    # run -d（演练用一次性数据库）：登记成在跑的容器
    if [ "${1:-}" = -d ]; then
      while [ $# -gt 0 ]; do [ "$1" = --name ] && echo "true" > "$FAKE_ROOT/containers/$2"; shift; done
      echo deadbeef; exit 0
    fi
    # 解析 -e K=V / -v 本机:/dst / -c 脚本；其它带参选项跳过；容器里的脚本在本机用 bash 真跑（SRC/DST 指到假目录）
    dst=""; script=""; envs=(); vf=""
    while [ $# -gt 0 ]; do
      case "$1" in
        -e) envs+=("$2"); shift ;;
        -v) case "$2" in *:/dst) dst="${2%:/dst}" ;; esac; shift ;;
        -c) script="$2"; shift ;;
        --volumes-from) vf="$2"; shift ;;
        --entrypoint|--user|--network|--name) shift ;;
        *) ;;
      esac
      shift
    done
    [ "${FAKE_RUN_FAIL:-0}" = 1 ] && exit 125
    case "$vf" in qk_redis*) mkdir -p "$FAKE_ROOT/fs/qk_redis/data"; script="${script//\/data/$FAKE_ROOT/fs/qk_redis/data}" ;; esac
    env ${envs[@]+"${envs[@]}"} SRC="$FAKE_CONTENT" DST="$dst" bash -c "$script" ;;
  *) exit 0 ;;
esac
'''


# ═══════════════ 真 bash 3.2（Mac 自带的那一代）═══════════════
def _have_bash32_image() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "image", "inspect", "bash:3.2"],
                                                           capture_output=True).returncode == 0


@pytest.fixture(scope="module")
def bash32(tmp_path_factory: pytest.TempPathFactory) -> list[str]:
    if not _have_bash32_image():
        pytest.skip("本机没有 bash:3.2 镜像（docker pull bash:3.2 后这组才跑）")
    d = tmp_path_factory.mktemp("bash32")
    ld = {"x86_64": "ld-musl-x86_64.so.1", "aarch64": "ld-musl-aarch64.so.1", "arm64": "ld-musl-aarch64.so.1"}.get(
        platform.machine())
    if not ld:
        pytest.skip(f"不认识的架构 {platform.machine()}")
    name = "bkt_b32_" + os.urandom(4).hex()
    subprocess.run(["docker", "create", "--name", name, "bash:3.2"], capture_output=True, check=True, timeout=60)
    try:
        for src in ("/usr/local/bin/bash", f"/lib/{ld}", "/usr/lib/libncursesw.so.6"):
            subprocess.run(["docker", "cp", "-L", f"{name}:{src}", str(d / Path(src).name)], capture_output=True,
                           check=True, timeout=60)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
    sh = [str(d / ld), "--library-path", str(d), str(d / "bash")]
    ver = subprocess.run(sh + ["-c", "echo $BASH_VERSION"], capture_output=True, text=True, timeout=30).stdout
    if not ver.startswith("3.2"):
        pytest.skip(f"拷出来的 bash 跑不起来或不是 3.2：{ver!r}")
    return sh


# ═══════════════ 备份状态 → 老板面板 ═══════════════
def test_备份状态解析与提醒() -> None:
    raw = json.dumps({"ts": 1761350000, "ok": 1, "db": "pharma_prod_x.dump.enc", "kv": "kv_x.rdb.enc", "secrets": 0,
                      "encrypted": 0, "media": "no_room", "media_kb": 0, "hints": "no_pass,media_no_room,kv_skipped,junk",
                      "dir": "/x"})
    st = backup_status.parse(raw)
    assert st and st["db"] and st["kv"] and not st["secrets"] and not st["encrypted"] and st["media"] == "no_room"
    assert st["hints"] == ["no_pass", "media_no_room"], "不认识的码与只是跳过的码不提醒"
    now = 1761350000 + 3600
    assert backup_status.codes(st, now) == ["no_pass", "media_no_room"]
    assert backup_status.codes(st, now + 3 * 86400) == ["no_pass", "media_no_room", "stale"]
    assert backup_status.codes({**st, "ok": False}, now)[0] == "db_failed"
    assert backup_status.codes(None) == [] and backup_status.notes(None) == []
    for bad in ("", "nope", "[]", json.dumps({"x": 1}), json.dumps({"ts": "abc"})):
        assert backup_status.parse(bad) is None, bad
    assert "CONVO_ENC_KEY" in backup_status.notes(st, now)[0]


@pytest.mark.asyncio
async def test_备份状态_只给老板_读不到当没有() -> None:
    class R:
        async def get(self, k: str) -> str:
            assert k == backup_status.KEY
            return json.dumps({"ts": int(time.time()), "ok": 1, "db": "a", "kv": "b", "secrets": 1, "encrypted": 1,
                               "media": "done", "hints": ""})

    class Broken:
        async def get(self, k: str) -> str:
            raise RuntimeError("down")

    out = await backup_status.for_panel("boss", R())
    assert out and out["codes"] == [] and out["secrets"] is True
    assert await backup_status.for_panel("manager", R()) is None
    assert await backup_status.for_panel("boss", Broken()) is None
    assert await backup_status.read(Broken()) is None


def test_面板与系统页接了备份状态() -> None:
    pa = (ROOT / "poc_pharma/profile_api.py").read_text(encoding="utf-8")
    assert '"backup": await backup_status.for_panel(' in pa
    gl = (ROOT / "poc_pharma/shared/go_live.py").read_text(encoding="utf-8")
    assert "backup_status.notes(await backup_status.read())" in gl
    pp = (ROOT / "frontend/src/ProfilePage.tsx").read_text(encoding="utf-8")
    assert "sec.backup" in pp and 'case "no_pass"' in pp and "CONVO_ENC_KEY" in pp
    for code in backup_status.HINTS:
        assert f'case "{code}"' in pp, f"界面缺提示码 {code}"


# ═══════════════ S-1 Electron ═══════════════
def test_Electron同大版升到仍在维护的版本_锁同步() -> None:
    pkg = json.loads((ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    lock = json.loads((ROOT / "frontend/package-lock.json").read_text(encoding="utf-8"))
    # Electron 42 线已停止维护（EOL），升到 44 线（支持到 2027-03）；锁同步见 test_v1028_electron44_fuses
    want = {"electron": "44.10.0", "electron-builder": "26.18.0", "electron-updater": "6.8.11"}
    for name, ver in want.items():
        spec = (pkg.get("devDependencies") or {}).get(name) or (pkg.get("dependencies") or {}).get(name)
        assert spec == f"^{ver}", f"{name}: {spec}"
        assert lock["packages"][f"node_modules/{name}"]["version"] == ver, name
    assert lock["packages"]["node_modules/electron"]["version"].startswith("44."), "44 线=当前维护中的次新大版本（45 刚发·另排）"


def test_根Dockerfile运行时阶段先apt_upgrade() -> None:
    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    stage = df.split("FROM ${PY_BASE} AS rtdeps", 1)[1].split("\nFROM ", 1)[0]
    joined = re.sub(r"\\\n", " ", stage)
    run = re.search(r"RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade\s+&& apt-get install -y --no-install-recommends[^\n]*tesseract-ocr[^\n]*rm -rf /var/lib/apt/lists/\*", joined)   # ffmpeg 不再在这里装（自编 FFmpeg 见 app_code）
    assert run, "rtdeps 阶段必须先 upgrade 再 install（两个最终镜像都从它起）"
    render = (ROOT / "deploy/render/Dockerfile").read_text(encoding="utf-8")
    assert "apt-get -y --no-install-recommends upgrade" in render, "渲染镜像原有的 upgrade 不能丢"
