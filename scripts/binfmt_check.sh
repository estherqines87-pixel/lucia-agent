#!/usr/bin/env bash
# 跨架构构建前置检查（「binfmt 未注册且脚本不预检」）。bash scripts/binfmt_check.sh <架构> [<架构> …] 架构 = amd64 /
#   arm64与本机架构相同的跳过；不同的（x86 机器上出 arm64 镜像 / arm 机器上出 amd64）要求内核已注册对应的 qemu 解释器（
#   /proc/sys/fs/binfmt_misc/qemu-aarch64 或 qemu-x86_64 存在且 enabled）——WSL 重启会把它清掉，没注册时 docker buildx
#   要到构建中途才报「exec format error」，出厂硬闸里的 docker run 也全起不来。没注册 → 退出码 1，打印注册命令（只打印·
#   本脚本不替人跑：它要 --privileged）。全部就绪 → 0。环境变量：BINFMT_DIR（默认 /proc/sys/fs/binfmt_misc·测试用）、
#   BINFMT_NATIVE（覆盖本机架构·测试用）。
set -u
DIR="${BINFMT_DIR:-/proc/sys/fs/binfmt_misc}"
native="${BINFMT_NATIVE:-}"
if [ -z "$native" ]; then
  case "$(uname -m)" in x86_64|amd64) native=amd64 ;; arm64|aarch64) native=arm64 ;; *) native="$(uname -m)" ;; esac
fi
miss=()
for arch in "$@"; do
  [ "$arch" = "$native" ] && continue
  case "$arch" in
    arm64) f="qemu-aarch64" ;;
    amd64) f="qemu-x86_64" ;;
    *) echo "❌ 不认识的架构：$arch（只认 amd64 / arm64）" >&2; exit 2 ;;
  esac
  if [ -f "$DIR/$f" ] && head -1 "$DIR/$f" 2>/dev/null | grep -q '^enabled'; then
    continue
  fi
  miss+=("$arch")
done
if [ "${#miss[@]}" -gt 0 ]; then
  echo "❌ 本机（${native}）还没注册 ${miss[*]} 的跨架构解释器（binfmt）：构建会在半路报 exec format error、出厂硬闸也跑不起来。" >&2
  echo "   先在本机跑一次（要 --privileged·WSL 重启后要重跑）：" >&2
  echo "     docker run --privileged --rm tonistiigi/binfmt --install ${miss[*]}" >&2
  echo "   跑完再核一下：ls ${DIR} 里应有 $(for a in "${miss[@]}"; do [ "$a" = arm64 ] && printf 'qemu-aarch64 ' || printf 'qemu-x86_64 '; done)" >&2
  exit 1
fi
exit 0
