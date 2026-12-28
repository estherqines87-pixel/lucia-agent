#!/usr/bin/env bash
# 渲染容器的自编 FFmpeg（只在镜像的构建阶段跑：这一阶段的层不进最终镜像，最终镜像只拷 /opt/lucia-ffmpeg）。
#   用法：build_ffmpeg.sh <gpl|lgpl> <amd64|arm64>
# 顺序：源码再验 sha256 → minizip-ng（静态·只给 OpenColorIO 用）→ OpenColorIO（动态库）→ nv-codec-headers（头文件）
#       → FFmpeg（按许可档与架构拼 configure 参数）→ 只留运行要用的文件 → 能力自检（缺一样=构建失败）
#       → 许可证 / 完整对应源码 / 构建信息 / 运行时依赖清单。
# 外部依赖一律来自 Debian 软件源或 sources.lock 里钉死 sha256 的源码包；构建过程中不额外联网取任何东西。
set -euo pipefail

TIER="${1:-}"
ARCH="${2:-}"
case "$TIER" in gpl|lgpl) ;; *) echo "许可档只能是 gpl 或 lgpl，收到：'$TIER'" >&2; exit 2 ;; esac
case "$ARCH" in amd64|arm64) ;; *) echo "架构只能是 amd64 或 arm64，收到：'$ARCH'" >&2; exit 2 ;; esac

RECIPE=/build
SRC=/src
WORK=/work
PREFIX=/opt/lucia-ffmpeg
DEPS=/opt/lucia-deps            # 只在构建阶段用（minizip-ng 静态库 + nv-codec-headers），不进最终镜像
SHARE="$PREFIX/share/lucia-render"
JOBS="${JOBS:-$(nproc)}"

lines() { sed -e 's/#.*$//' -e 's/[[:space:]]*$//' -e '/^[[:space:]]*$/d' "$1"; }
col() { lines "$RECIPE/sources.lock" | awk -v n="$1" -v c="$2" '$1 == n {print $c}'; }

# ── 0) 源码再验一遍（下载层已验；这里防种子目录被换）────────────────────────────
lines "$RECIPE/sources.lock" | while read -r _name _ver sha file _url; do
  echo "$sha  $SRC/$file" | sha256sum -c - >/dev/null || { echo "源码 sha256 不符：$file" >&2; exit 1; }
done

rm -rf "$WORK"
mkdir -p "$WORK" "$DEPS" "$PREFIX"
cd "$WORK"

# ── 1) minizip-ng：静态 + PIC，只开 zlib（参数与 OpenColorIO 官方安装脚本一致）─────────
tar xf "$SRC/$(col minizip-ng 4)"
cmake -S "minizip-ng-$(col minizip-ng 2)" -B mz-build -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$DEPS" -DCMAKE_INSTALL_LIBDIR=lib \
  -DBUILD_SHARED_LIBS=OFF -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
  -DMZ_OPENSSL=OFF -DMZ_LIBBSD=OFF -DMZ_BUILD_TESTS=OFF -DMZ_COMPAT=OFF -DMZ_BZIP2=OFF -DMZ_LZMA=OFF \
  -DMZ_LIBCOMP=OFF -DMZ_ZSTD=OFF -DMZ_PPMD=OFF -DMZ_PKCRYPT=OFF -DMZ_WZAES=OFF -DMZ_SIGNING=OFF \
  -DMZ_ZLIB=ON -DMZ_ICONV=OFF -DMZ_FETCH_LIBS=OFF -DMZ_FORCE_FETCH_LIBS=OFF
cmake --build mz-build -j"$JOBS"
cmake --install mz-build

# ── 2) OpenColorIO：动态库；不编命令行工具 / Python / 测试 / 文档；外部依赖一律不自取（EXT_PACKAGES=NONE）──
tar xf "$SRC/$(col opencolorio 4)"
ocio_extra=()
if [ "$ARCH" = arm64 ]; then
  ocio_extra+=(-DOCIO_USE_SSE2NEON=OFF)      # arm64 的 SIMD 要另取 sse2neon 头文件：先关（只影响速度）
fi
cmake -S "OpenColorIO-$(col opencolorio 2)" -B ocio-build -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$PREFIX" -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_PREFIX_PATH="$DEPS" \
  -DBUILD_SHARED_LIBS=ON -DOCIO_INSTALL_EXT_PACKAGES=NONE \
  -DOCIO_BUILD_APPS=OFF -DOCIO_BUILD_TESTS=OFF -DOCIO_BUILD_GPU_TESTS=OFF -DOCIO_BUILD_PYTHON=OFF \
  -DOCIO_BUILD_DOCS=OFF -DOCIO_BUILD_OPENFX=OFF -DOCIO_BUILD_JAVA=OFF "${ocio_extra[@]}"
cmake --build ocio-build -j"$JOBS"
cmake --install ocio-build

# ── 3) nv-codec-headers 13.0.x（只有头文件 + pkg-config 文件）──────────────────────────
tar xf "$SRC/$(col nv-codec-headers 4)"
make -C "nv-codec-headers-$(col nv-codec-headers 2)" PREFIX="$DEPS" install

# ── 4) FFmpeg ───────────────────────────────────────────────────────────────
tar xf "$SRC/$(col ffmpeg 4)"
FFSRC="$WORK/ffmpeg-$(col ffmpeg 2)"
mapfile -t CONF < <(lines "$RECIPE/configure.common"; lines "$RECIPE/configure.$TIER"; lines "$RECIPE/configure.$ARCH")
for f in "${CONF[@]}"; do
  case "$f" in
    --enable-nonfree|--enable-libnpp|--enable-cuda-nvcc|--enable-cuda-sdk|--enable-libfdk-aac|--enable-decklink)
      echo "任何一档都不许的参数：$f" >&2; exit 3 ;;
  esac
  if [ "$TIER" = lgpl ]; then
    case "$f" in --enable-gpl|--enable-libx264|--enable-libx265|--enable-version3)
      echo "lgpl 档不许的参数：$f" >&2; exit 3 ;;
    esac
  fi
done
cd "$FFSRC"
export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig:$DEPS/lib/pkgconfig"
./configure --prefix="$PREFIX" --extra-version="lucia-$TIER" "${CONF[@]}" \
  || { tail -60 ffbuild/config.log >&2; exit 1; }
make -j"$JOBS"
make install
cd "$WORK"

# ── 5) 只留运行要用的：bin/ffmpeg、bin/ffprobe、lib/*.so*；头文件 / pkg-config / cmake / 示例全删；去符号 ──
rm -rf "$PREFIX/include" "$PREFIX/lib/pkgconfig" "$PREFIX/lib/cmake" "$PREFIX/share"
find "$PREFIX/lib" -name '*.a' -delete
find "$PREFIX/lib" -type f -name '*.so*' -exec strip --strip-unneeded {} +
strip "$PREFIX/bin/ffmpeg" "$PREFIX/bin/ffprobe"
mkdir -p "$SHARE/licenses" "$SHARE/source/recipe"

# ── 6) 能力自检：缺一样 = 构建失败（别等到客户机上才发现）────────────────────────────
FF="$PREFIX/bin/ffmpeg"
"$FF" -hide_banner -version > "$WORK/version.txt"
head -1 "$WORK/version.txt"
"$FF" -hide_banner -buildconf > "$WORK/buildconf.txt"
"$FF" -hide_banner -encoders > "$WORK/encoders.txt"
"$FF" -hide_banner -decoders > "$WORK/decoders.txt"
"$FF" -hide_banner -filters > "$WORK/filters.txt"
"$FF" -hide_banner -hwaccels > "$WORK/hwaccels.txt"
need() {   # need <清单文件> <名字...>：清单里第二列必须有这些名字
  local list="$1"; shift
  for n in "$@"; do
    awk -v n="$n" '$2 == n {f = 1} END {exit !f}' "$list" \
      || { echo "构建缺能力：$n（$(basename "$list")）" >&2; exit 4; }
  done
}
need "$WORK/encoders.txt" h264_nvenc hevc_nvenc av1_nvenc h264_vaapi hevc_vaapi av1_vaapi libsvtav1 libvpx-vp9 \
  libopus libmp3lame aac flac prores_ks dnxhd
need "$WORK/decoders.txt" prores_raw apv libdav1d libjxl h264 hevc prores dnxhd vp9 av1
need "$WORK/filters.txt" ocio zscale tonemap lut3d loudnorm scale_cuda hwupload hwdownload scale_vaapi tonemap_vaapi
grep -qx cuda "$WORK/hwaccels.txt" && grep -qx vaapi "$WORK/hwaccels.txt" || { echo "构建缺硬件解码：cuda/vaapi" >&2; exit 4; }
"$FF" -hide_banner -h encoder=hevc_nvenc > "$WORK/hevc_nvenc.txt" 2>&1 || true
"$FF" -hide_banner -h encoder=h264_nvenc > "$WORK/h264_nvenc.txt" 2>&1 || true
grep -Eq '(^|[[:space:]])p210(le)?([[:space:]]|$)' "$WORK/hevc_nvenc.txt" \
  || { echo "hevc_nvenc 没有 4:2:2（p210）：nv-codec-headers 不是 13.x？" >&2; head -40 "$WORK/hevc_nvenc.txt" >&2; exit 4; }
grep -q 'high422' "$WORK/h264_nvenc.txt" \
  || { echo "h264_nvenc 没有 high422 档：nv-codec-headers 不是 13.x？" >&2; exit 4; }
if [ "$ARCH" = amd64 ]; then need "$WORK/encoders.txt" h264_qsv hevc_qsv; fi
if grep -Eq -- '--enable-(nonfree|libnpp|cuda-nvcc|cuda-sdk)' "$WORK/buildconf.txt"; then
  echo "buildconf 出现不可分发的参数" >&2; exit 4
fi
LDD_ALL="$(for f in "$FF" "$PREFIX/bin/ffprobe" "$PREFIX"/lib/*.so*; do [ -f "$f" ] && [ ! -L "$f" ] && ldd "$f"; done)"
if [ "$TIER" = gpl ]; then
  need "$WORK/encoders.txt" libx264 libx265
  grep -q -- '--enable-gpl' "$WORK/buildconf.txt" || { echo "gpl 档却没有 --enable-gpl" >&2; exit 4; }
else
  if grep -Eq -- '--enable-gpl|libx26[45]' "$WORK/buildconf.txt"; then echo "lgpl 档 buildconf 出现 GPL 组件" >&2; exit 4; fi
  if awk '$2 ~ /^libx26[45]$/ {f = 1} END {exit !f}' "$WORK/encoders.txt"; then
    echo "lgpl 档出现 x264/x265 编码器" >&2; exit 4
  fi
  printf '%s\n' "$LDD_ALL" > "$WORK/ldd.txt"
  if grep -Eq 'libx26[45]' "$WORK/ldd.txt"; then echo "lgpl 档链接到了 x264/x265" >&2; exit 4; fi
  # 先落文件再 grep：管道 + grep -q 提前退出会让 ffmpeg 收 SIGPIPE，pipefail 下整条判失败（首次构建实踩）
  "$FF" -hide_banner -L > "$WORK/license.txt"
  grep -q 'Lesser General Public License' "$WORK/license.txt" || { echo "lgpl 档 -L 不是 LGPL" >&2; exit 4; }
fi

# ── 7) 许可证全文 + 完整对应源码（FFmpeg 源码包原样 + 头文件包 + 本构建全部脚本与参数）────────────
cp "$FFSRC/COPYING.LGPLv2.1" "$SHARE/licenses/FFmpeg.COPYING.LGPLv2.1"
cp "$FFSRC/COPYING.GPLv2" "$SHARE/licenses/FFmpeg.COPYING.GPLv2"
cp "$FFSRC/LICENSE.md" "$SHARE/licenses/FFmpeg.LICENSE.md"
cp "$WORK/OpenColorIO-$(col opencolorio 2)/LICENSE" "$SHARE/licenses/OpenColorIO.LICENSE"
cp "$WORK/minizip-ng-$(col minizip-ng 2)/LICENSE" "$SHARE/licenses/minizip-ng.LICENSE"
sed -n '1,/\*\//p' "$WORK/nv-codec-headers-$(col nv-codec-headers 2)/include/ffnvcodec/nvEncodeAPI.h" \
  > "$SHARE/licenses/nv-codec-headers.LICENSE.txt"
cp "$SRC/$(col ffmpeg 4)" "$SRC/$(col nv-codec-headers 4)" "$SHARE/source/"
cp "$RECIPE"/build_ffmpeg.sh "$RECIPE"/sources.lock "$RECIPE"/configure.* "$RECIPE"/build-deps.* "$SHARE/source/recipe/"
sed -e "s/@TIER@/$TIER/g" -e "s/@ARCH@/$ARCH/g" -e "s/@FFMPEG@/$(col ffmpeg 2)/g" \
    -e "s/@NVH@/$(col nv-codec-headers 2)/g" -e "s/@OCIO@/$(col opencolorio 2)/g" -e "s/@MZ@/$(col minizip-ng 2)/g" \
    "$RECIPE/SOURCE.md" > "$SHARE/SOURCE.md"

# ── 8) 运行时依赖：ldd 找出 /opt 以外的库 → dpkg -S 反查 Debian 包名（最终镜像按这份 apt 装）──────
printf '%s\n' "$LDD_ALL" | awk '$2 == "=>" && $3 ~ /^\// {print $3}' | grep -v "^$PREFIX/" | sort -u \
  | while read -r so; do dpkg -S "$(readlink -f "$so")" 2>/dev/null || dpkg -S "$so"; done \
  | cut -d: -f1 | tr ',' '\n' | sed 's/^ *//' | sort -u > "$SHARE/runtime-packages.txt"
if [ "$TIER" = lgpl ] && grep -Eq '^libx26[45]' "$SHARE/runtime-packages.txt"; then
  echo "lgpl 档运行时依赖里出现 x264/x265" >&2; exit 4
fi

# ── 9) 构建信息：版本 / sha256 / configure 参数 / buildconf 指纹 ────────────────────────
BC_SHA="$(sha256sum "$WORK/buildconf.txt" | cut -d' ' -f1)"
python3 - "$RECIPE/sources.lock" "$SHARE/BUILDINFO.json" "$TIER" "$ARCH" "$BC_SHA" "${CONF[@]}" <<'PY'
import json, sys
lock, out, tier, arch, bc_sha, *conf = sys.argv[1:]
src = []
for line in open(lock, encoding="utf-8"):
    line = line.split("#", 1)[0].strip()
    if line:
        name, ver, sha, file, url = line.split()
        src.append({"name": name, "version": ver, "sha256": sha, "file": file, "url": url})
ver = {s["name"]: s["version"] for s in src}
info = {"schema": 1, "tier": tier, "arch": arch, "ffmpeg": ver["ffmpeg"],
        "nv_codec_headers": ver["nv-codec-headers"], "opencolorio": ver["opencolorio"],
        "minizip_ng": ver["minizip-ng"], "buildconf_sha256": bc_sha, "configure": conf,
        "debian": open("/etc/debian_version", encoding="utf-8").read().strip(), "sources": src}
with open(out, "w", encoding="utf-8") as f:
    json.dump(info, f, ensure_ascii=False, indent=1)
PY
cp "$WORK/buildconf.txt" "$SHARE/buildconf.txt"
echo "build_ffmpeg.sh 完成：$TIER / $ARCH"
