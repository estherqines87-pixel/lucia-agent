#!/usr/bin/env bash
# 计算镜像（计算沙箱）的内容地址标签——配方指纹算法只在这一处（照 scripts/render_tag.sh）。同一份配方 = 同一个标签 = 复
#   用上一版同一份字节；配方（deploy/compute/* 白名单里的任一文件 + 主 Dockerfile 里钉的LibreDWG 版本与 sha256 + 基础镜
#   像 digest）一改，标签跟着变。用法：
#   bash scripts/compute_tag.sh tag [arch] 只打印标签（arch 默认本机：amd64 / arm64）bash scripts/compute_tag.sh ensure
#   [arch] 打印标签；本机没有就先构建（先按主 Dockerfile 的 libredwg 阶段出 LibreDWG 来源镜像——与识别镜像同一阶段同一份
#   缓存，不重新编译——再构建计算镜像），并打上 lucia-compute:local与 lucia-compute:local-sep（身份分离版·中央编排默认用
#   它）（开发机 / 中央编排默认用它·不过出厂闸·不打包·出厂打包随交付链）. scripts/compute_tag.sh 作为库：
#   compute_tag_fingerprint / compute_tag_name / compute_tag_ensure标签形状：lucia-compute:<作业代理版本>-<配方指纹 12
#   位>-<架构>；LibreDWG 来源镜像：lucia-libredwg:<版本>-<sha 前 12 位>-<架构>

_CT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

compute_tag_recipe_files() {
  printf '%s\n' deploy/compute/Dockerfile.dockerignore
  sed -n 's/^!//p' "$_CT_ROOT/deploy/compute/Dockerfile.dockerignore"
}

# 主 Dockerfile 里钉的 LibreDWG 版本 / sha256 与基础镜像（复用它的 libredwg 阶段·版本只在那一处定）
compute_tag_libredwg() {
  local v s
  v="$(sed -n 's/^ARG LIBREDWG_VERSION=//p' "$_CT_ROOT/Dockerfile" | head -1)"
  s="$(sed -n 's/^ARG LIBREDWG_SHA256=//p' "$_CT_ROOT/Dockerfile" | head -1)"
  printf '%s %s\n' "$v" "$s"
}

compute_tag_fingerprint() {
  local arch="$1"
  (
    cd "$_CT_ROOT" || exit 1
    {
      printf 'arch=%s libredwg=%s\n' "$arch" "$(compute_tag_libredwg)"
      sed -n 's/^ARG PY_BASE=//p' Dockerfile | head -1
      compute_tag_recipe_files | LC_ALL=C sort -u | while read -r f; do
        [ -f "$f" ] || { echo "MISSING $f"; continue; }
        printf '%s %s\n' "$(sha256sum "$f" | cut -d' ' -f1)" "$f"
      done
    } | sha256sum | cut -c1-12
  )
}

compute_tag_agent_version() {
  sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$_CT_ROOT/poc_pharma/shared/compute_agent.py" | head -1
}

compute_tag_native_arch() {
  case "$(uname -m)" in x86_64|amd64) echo amd64 ;; arm64|aarch64) echo arm64 ;; *) echo "❌ 不支持的本机架构：$(uname -m)" >&2; return 2 ;; esac
}

compute_tag_name() {
  printf 'lucia-compute:%s-%s-%s\n' "$(compute_tag_agent_version)" "$(compute_tag_fingerprint "$1")" "$1"
}

compute_tag_libredwg_image() {
  local arch="$1" v s
  read -r v s <<<"$(compute_tag_libredwg)"
  printf 'lucia-libredwg:%s-%s-%s\n' "$v" "${s:0:12}" "$arch"
}

compute_tag_ensure() {
  local arch="${1:-$(compute_tag_native_arch)}" tag dwg
  case "$arch" in amd64|arm64) ;; *) echo "❌ 架构只能是 amd64 / arm64：$arch" >&2; return 2 ;; esac
  tag="$(compute_tag_name "$arch")"
  # 本机已有这一版，但系统包低于 deploy/apt_security_floor.txt 的安全修复下限 → 当作没有、带当天的APT_REFRESH 重建（同一
  # 份配方·只重跑末尾的 apt-get upgrade 层）。核对起一个不联网的一次性容器，约 1 秒。
  local need=0
  if ! docker image inspect "$tag" >/dev/null 2>&1; then
    need=1
  elif ! bash "$_CT_ROOT/scripts/apt_floor_check.sh" "$tag" >&2; then
    echo "     计算镜像 ${tag} 的系统包低于安全修复下限 → 带上当天的安全更新重建" >&2
    need=1
  fi
  if [ "$need" = 1 ]; then
    dwg="$(compute_tag_libredwg_image "$arch")"
    if ! docker image inspect "$dwg" >/dev/null 2>&1; then
      # 种子目录与 docker-compose.client.yml 的 kbv_seed 同一个（KBV_SEED_DIR·没设 = 空目录）：构建缓存的键才对得上，
      # 识别镜像编过的 LibreDWG 直接复用；种子里有同名源码包就不再下载（照样 sha256 校验）
      local seed
      seed="${KBV_SEED_DIR:-$(sed -n 's/^KBV_SEED_DIR=//p' "$_CT_ROOT/.env" 2>/dev/null | tail -1)}"
      seed="${seed:-./deploy/kbv_seed_empty}"
      echo "     LibreDWG 来源镜像 ${dwg} 本机没有 → 按主 Dockerfile 的 libredwg 阶段构建（与识别镜像同一份缓存）…" >&2
      ( cd "$_CT_ROOT" && docker buildx build --platform "linux/${arch}" --target libredwg \
          --build-context "kbv_seed=${seed}" -t "$dwg" --load . >&2 ) \
        || { echo "❌ LibreDWG 来源镜像构建失败：$dwg" >&2; return 1; }
    fi
    echo "     计算镜像 ${tag} 本机没有 → 按配方构建（platform=linux/${arch}）…" >&2
    ( cd "$_CT_ROOT" && docker buildx build --platform "linux/${arch}" -f deploy/compute/Dockerfile \
        --build-arg "LIBREDWG_IMAGE=${dwg}" --build-arg "APT_REFRESH=${APT_REFRESH:-$(date -u +%Y%m%d)}" \
        -t "$tag" --load . >&2 ) \
      || { echo "❌ 计算镜像构建失败：$tag" >&2; return 1; }
  fi
  if [ "$arch" = "$(compute_tag_native_arch)" ]; then
    docker tag "$tag" lucia-compute:local >/dev/null 2>&1 || true
    # 身份分离版（作业代理 ≥1.1）另打 local-sep：中央编排默认用它。新编排以 root 起计算容器、靠代理自己降权——万一先 up 了编
    # 排、镜像还是旧代理（不会降权），旧代理就会以 root 跑用户程序；默认名换成只有新配方才打的local-sep，旧镜像根本不会被选
    # 上（本机没有它 = up 直接报镜像不存在，什么都不跑）。
    docker tag "$tag" lucia-compute:local-sep >/dev/null 2>&1 || true
  fi
  printf '%s\n' "$tag"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  set -euo pipefail
  case "${1:-}" in
    tag) compute_tag_name "${2:-$(compute_tag_native_arch)}" ;;
    ensure) compute_tag_ensure "${2:-}" ;;
    *) echo "用法：compute_tag.sh tag|ensure [amd64|arm64]" >&2; exit 2 ;;
  esac
fi
