#!/usr/bin/env bash
# 自编 FFmpeg 镜像（渲染镜像）的内容地址标签——配方指纹算法只在这一处。
#   · 同一份配方 = 同一个标签 = 主镜像里的 ffmpeg / ffprobe 与渲染容器里的逐字节相同；配方（deploy/render/* 任一文件）
#     一改，标签跟着变，两个镜像下一次构建都会拿到新的那份，不会出现「渲染容器升了、主镜像还在用旧的」。用法：
#   bash scripts/render_tag.sh tag [arch]      只打印标签（arch 默认本机：amd64 / arm64）
#   bash scripts/render_tag.sh ensure [arch]   打印标签；本机没有这个镜像就先构建（开发机用·不过出厂闸·不打包——
#                                              出厂一律走 render_package.sh：先过 render_image_gate.sh 再进缓存 / 出厂）
#   . scripts/render_tag.sh                    作为库：render_tag_recipe_files / render_tag_fingerprint / render_tag_name /
#                                              render_tag_resolve / render_tag_ensure
# 环境变量（与 render_package.sh 同名同义）：RENDER_LICENSE（gpl 默认 | lgpl）、RENDER_VA_DRIVERS（intel 默认 | all | none）、
#   RENDER_VARIANT（空 | amd = VA 驱动 all·只有 amd64）、RENDER_SEED（预先下好的源码包目录·照样逐个 sha256 校验）。
# 标签形状：lucia-render:<FFmpeg 版本>-<许可档>-<配方指纹 12 位>-<架构>（tar 里只带这一个标签——复用时字节不变）。

_RT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# 配方文件 = 渲染镜像构建上下文白名单（deploy/render/Dockerfile.dockerignore 里放行的那几样）+ 白名单本身
render_tag_recipe_files() {
  printf '%s\n' deploy/render/Dockerfile.dockerignore
  sed -n 's/^!//p' "$_RT_ROOT/deploy/render/Dockerfile.dockerignore"
}

# render_tag_fingerprint <许可档> <VA 驱动档> <架构> → 12 位指纹（配方文件逐个 sha256sum + 三个参数）
render_tag_fingerprint() {
  local lic="$1" va="$2" arch="$3"
  (
    cd "$_RT_ROOT" || exit 1
    {
      printf 'license=%s va=%s arch=%s\n' "$lic" "$va" "$arch"
      render_tag_recipe_files | LC_ALL=C sort -u | while read -r f; do
        [ -f "$f" ] || { echo "MISSING $f"; continue; }
        printf '%s %s\n' "$(sha256sum "$f" | cut -d' ' -f1)" "$f"
      done
    } | sha256sum | cut -c1-12
  )
}

# sources.lock 里钉的 FFmpeg 版本
render_tag_ffv() {
  awk '$1 == "ffmpeg" {print $2}' "$_RT_ROOT/deploy/render/sources.lock"
}

# render_tag_name <许可档> <VA 驱动档> <架构> → 标签
render_tag_name() {
  printf 'lucia-render:%s-%s-%s-%s\n' "$(render_tag_ffv)" "$1" "$(render_tag_fingerprint "$1" "$2" "$3")" "$3"
}

# 本机架构 → amd64 / arm64
render_tag_native_arch() {
  case "$(uname -m)" in x86_64|amd64) echo amd64 ;; arm64|aarch64) echo arm64 ;; *) echo "❌ 不支持的本机架构：$(uname -m)" >&2; return 2 ;; esac
}

# 按环境变量（RENDER_LICENSE / RENDER_VA_DRIVERS / RENDER_VARIANT）解析出 <许可档> <VA 驱动档>，写进 _RT_LIC / _RT_VA
_render_tag_env() {
  local arch="$1"
  _RT_LIC="${RENDER_LICENSE:-gpl}"
  case "$_RT_LIC" in gpl|lgpl) ;; *) echo "❌ RENDER_LICENSE 只能是 gpl / lgpl：$_RT_LIC" >&2; return 2 ;; esac
  _RT_VA="${RENDER_VA_DRIVERS:-intel}"
  case "${RENDER_VARIANT:-}" in
    "") ;;
    amd) [ "$arch" = amd64 ] || { echo "❌ AMD 变体只有 amd64" >&2; return 2; }; _RT_VA=all ;;
    *) echo "❌ RENDER_VARIANT 只能是空或 amd：${RENDER_VARIANT}" >&2; return 2 ;;
  esac
  case "$_RT_VA" in intel|all|none) ;; *) echo "❌ RENDER_VA_DRIVERS 只能是 intel / all / none：$_RT_VA" >&2; return 2 ;; esac
}

# render_tag_resolve [架构] → 当前配方 + 当前环境变量对应的标签
render_tag_resolve() {
  local arch="${1:-$(render_tag_native_arch)}"
  case "$arch" in amd64|arm64) ;; *) echo "❌ 架构只能是 amd64 / arm64：$arch" >&2; return 2 ;; esac
  _render_tag_env "$arch" || return 2
  render_tag_name "$_RT_LIC" "$_RT_VA" "$arch"
}

# render_tag_ensure [架构] → 打印标签；本机没有就按配方构建（arm64 在 x86 上走 qemu 约 30 分钟）
render_tag_ensure() {
  local arch="${1:-$(render_tag_native_arch)}" tag seed=()
  case "$arch" in amd64|arm64) ;; *) echo "❌ 架构只能是 amd64 / arm64：$arch" >&2; return 2 ;; esac
  _render_tag_env "$arch" || return 2        # 直接在本 shell 里解析（_RT_LIC / _RT_VA 下面构建参数要用·不能放进 $(…) 子壳）
  tag="$(render_tag_name "$_RT_LIC" "$_RT_VA" "$arch")"
  if ! docker image inspect "$tag" >/dev/null 2>&1; then
    if [ -n "${RENDER_SEED:-}" ] && [ -d "${RENDER_SEED}" ]; then seed=(--build-context "render_seed=${RENDER_SEED}"); fi
    echo "     自编 FFmpeg 镜像 ${tag} 本机没有 → 按配方构建（platform=linux/${arch}）…" >&2
    ( cd "$_RT_ROOT" && docker buildx build --platform "linux/${arch}" -f deploy/render/Dockerfile \
        --build-arg "FFMPEG_LICENSE=${_RT_LIC}" --build-arg "VA_DRIVERS=${_RT_VA}" ${seed[@]+"${seed[@]}"} \
        -t "$tag" --load . >&2 ) || { echo "❌ 自编 FFmpeg 镜像构建失败：$tag" >&2; return 1; }
  fi
  printf '%s\n' "$tag"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  set -euo pipefail
  case "${1:-}" in
    tag) render_tag_resolve "${2:-}" ;;
    ensure) render_tag_ensure "${2:-}" ;;
    *) echo "用法：render_tag.sh tag|ensure [amd64|arm64]" >&2; exit 2 ;;
  esac
fi
