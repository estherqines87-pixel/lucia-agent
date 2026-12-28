#!/usr/bin/env bash
# 出厂镜像的 Debian 系统包安全修复下限核对。bash scripts/apt_floor_check.sh <镜像> [<镜像> …]
# 每个镜像起一个一次性容器（不联网·只读 dpkg 数据库），把 deploy/apt_security_floor.txt 里每个包的实装版本与下限比
# （dpkg --compare-versions·镜像自带）；任何一个低于下限 → 退出码 1（打印哪个镜像哪个包装的是哪一版）；全部够 → 0。
# 镜像里没装的包跳过（不涉及）。跨架构镜像（x86 机器上的 arm64）要先注册 binfmt（release.sh 开头会查）。
# 环境变量：APT_FLOOR_FILE（换一份下限清单·测试用）。
set -euo pipefail
cd "$(dirname "$0")/.."
FLOOR_FILE="${APT_FLOOR_FILE:-deploy/apt_security_floor.txt}"
[ "$#" -ge 1 ] || { echo "用法：apt_floor_check.sh <镜像> [<镜像> …]" >&2; exit 2; }
[ -s "$FLOOR_FILE" ] || { echo "❌ 下限清单不存在或是空的：$FLOOR_FILE" >&2; exit 2; }
FLOORS="$(sed -e 's/#.*$//' -e '/^[[:space:]]*$/d' "$FLOOR_FILE")"
[ -n "$FLOORS" ] || { echo "❌ 下限清单里一行都没有：$FLOOR_FILE" >&2; exit 2; }

rc=0
for img in "$@"; do
  # 容器里只用 sh + dpkg-query + dpkg（Debian 系镜像都有）；清单从标准输入喂进去，不挂任何目录
  if out="$(printf '%s\n' "$FLOORS" | docker run --rm -i --network none --entrypoint sh "$img" -c '
      bad=0
      while read -r pkg min _rest; do
        [ -n "$pkg" ] || continue
        v="$(dpkg-query -W -f="\${Version}" "$pkg" 2>/dev/null || true)"
        if [ -z "$v" ]; then echo "     · $pkg 没装（不涉及）"; continue; fi
        if dpkg --compare-versions "$v" ge "$min"; then echo "     ✓ $pkg $v（≥ $min）"
        else echo "     ✗ $pkg $v 低于修复版 $min"; bad=1; fi
      done
      exit $bad' 2>&1)"; then
    echo "  ── [apt 下限] ${img}：全部达到修复版"
    printf '%s\n' "$out"
  else
    echo "  ── [apt 下限] ${img}：❌ 有系统包低于安全修复版（或镜像起不来）"
    printf '%s\n' "$out"
    rc=1
  fi
done
exit "$rc"
