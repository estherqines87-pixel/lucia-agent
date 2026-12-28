# syntax=docker/dockerfile:1
# 渲染容器镜像：只装自编 FFmpeg（ffmpeg / ffprobe·9.0.2）+ 一个只用 Python 标准库的作业代理（render_agent.py）。
# 构建（在仓库根目录·上下文只放进白名单文件，见 Dockerfile.dockerignore）：
#   docker build -f deploy/render/Dockerfile --build-arg FFMPEG_LICENSE=gpl -t lucia-render:local .
#   可选 --build-context render_seed=<目录>：预先下好的源码包（免重下·无论来源一律 sha256 校验）
# 两档许可（构建参数 FFMPEG_LICENSE）：
#   gpl（默认）= 与现在 agents 镜像里的 Debian ffmpeg 同一许可立场（GPL v2+·带 libx264 / libx265）；
#   lgpl       = 不带任何 GPL 组件（LGPL v2.1+）·H.264/HEVC 只剩硬件编码——等法务结论再切。
# 基础镜像与 agents 镜像相同（python:3.12-slim）：客户机上底层共用、不额外下载；作业代理只用标准库，不装任何 pip 包。
# 最终镜像只有：/opt/lucia-ffmpeg（程序 + 动态库 + 许可证 + 完整对应源码 + 构建信息）与 /opt/lucia-render/render_agent.py。
# 主镜像（根 Dockerfile 的 app_code 阶段）从本镜像原样 COPY /opt/lucia-ffmpeg 取代 Debian 的 ffmpeg 包——标签由
# scripts/render_tag.sh 按配方指纹算（改这里任一配方文件 = 新标签 = 两个镜像下次构建都拿新的那份）。
# 基础镜像按 digest 钉死、与主 Dockerfile 的 PY_BASE 同一个（供应链钉死）。
ARG BASE_IMAGE=python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

# ===== 源码种子（可选·默认空）=====
FROM scratch AS render_seed

# ===== 源码：按 sources.lock 固定版本下载，逐个 sha256 校验 =====
FROM ${BASE_IMAGE} AS fetch
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY deploy/render/sources.lock /build/sources.lock
RUN --mount=type=bind,from=render_seed,target=/seed set -eu; mkdir -p /src; \
    sed -e 's/#.*$//' -e '/^[[:space:]]*$/d' /build/sources.lock | while read -r name ver sha file url; do \
      if [ -f "/seed/$file" ]; then cp "/seed/$file" "/src/$file"; \
      else curl -fsSL --retry 3 --proto '=https' --tlsv1.2 -o "/src/$file" "$url"; fi; \
      echo "$sha  /src/$file" | sha256sum -c - || { echo "sha256 不符：$file（$name $ver）"; exit 1; }; \
    done

# ===== 编译（这一阶段的层不进最终镜像）=====
FROM ${BASE_IMAGE} AS ffbuild
ARG FFMPEG_LICENSE=gpl
ARG TARGETARCH
COPY deploy/render/build-deps.common deploy/render/build-deps.gpl deploy/render/build-deps.lgpl \
     deploy/render/build-deps.amd64 deploy/render/build-deps.arm64 /build/
RUN set -eu; arch="${TARGETARCH:-amd64}"; \
    case "$FFMPEG_LICENSE" in gpl|lgpl) ;; *) echo "FFMPEG_LICENSE 只能是 gpl 或 lgpl：$FFMPEG_LICENSE"; exit 2;; esac; \
    pkgs="$(cat /build/build-deps.common "/build/build-deps.$FFMPEG_LICENSE" "/build/build-deps.$arch" \
            | sed -e 's/#.*$//' -e '/^[[:space:]]*$/d' | tr '\n' ' ')"; \
    apt-get update && apt-get install -y --no-install-recommends $pkgs && rm -rf /var/lib/apt/lists/*
COPY --from=fetch /src /src
COPY deploy/render/sources.lock deploy/render/build_ffmpeg.sh deploy/render/SOURCE.md \
     deploy/render/configure.common deploy/render/configure.gpl deploy/render/configure.lgpl \
     deploy/render/configure.amd64 deploy/render/configure.arm64 /build/
RUN bash /build/build_ffmpeg.sh "$FFMPEG_LICENSE" "${TARGETARCH:-amd64}"

# ===== 最终镜像：精简运行时 =====
FROM ${BASE_IMAGE} AS render
ARG FFMPEG_LICENSE=gpl
ARG TARGETARCH
# 显卡视频库：容器要拿到 NVENC/NVDEC 必须带 video（NVIDIA 容器工具默认只给 compute,utility）；没卡时这个变量无害
ENV PATH=/opt/lucia-ffmpeg/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    NVIDIA_DRIVER_CAPABILITIES=video,compute,utility \
    RENDER_AGENT_SOCK=/var/spool/qk/content/_render/agent.sock \
    RENDER_AGENT_ROOTS=/var/spool/qk/content
COPY --from=ffbuild /opt/lucia-ffmpeg /opt/lucia-ffmpeg
# 运行时库按构建时 ldd 现算的清单装（gpl 档才会出现 libx264/libx265）。VA-API 驱动按 VA_DRIVERS 选：
#   intel（默认·x86）= Intel iHD 驱动（Gen8 起的 Intel 核显 / Arc·约 +18MB·不装 vainfo：它连带 X11 库，只是排障工具）；
#   all = 再加 Mesa（AMD Radeon 与旧 Intel）——它连带 LLVM 19 / gallium / z3，约 +195MB，只给 AMD 客户单独出包；
#   none = 不装（只用 NVIDIA 或纯 CPU 的机器）。arm64 一律不装（Intel 驱动只有 x86）。
ARG VA_DRIVERS=intel
# 先 apt-get upgrade：基础镜像按 digest 钉死，不 upgrade 的话重建出来的底层包（libc6 / util-linux 等）还是钉死那天的版
# 本；upgrade 只升已装的包、来自 Debian 签名源。同一份配方重建时这一层会被构建缓存命中、upgrade 根本不重跑（「超 90 天
# 重建」实际没带上新补丁）→ 加构建参数 APT_REFRESH：值一变本层必重跑（编译阶段 ffbuild 不受影响·FFmpeg 不重编）；它不进
# 配方指纹（标签照旧按配方算）。复用缓存前 render_package.sh 先按 deploy/apt_security_floor.txt 核对，低于下限就不复用、
# 带新日期重建。
ARG APT_REFRESH=none
RUN set -eu; echo "安全更新批次：${APT_REFRESH}"; arch="${TARGETARCH:-amd64}"; \
    pkgs="$(tr '\n' ' ' < /opt/lucia-ffmpeg/share/lucia-render/runtime-packages.txt)"; \
    va=""; if [ "$arch" = "amd64" ]; then case "$VA_DRIVERS" in \
      intel) va="intel-media-va-driver";; all) va="intel-media-va-driver mesa-va-drivers";; \
      none) va="";; *) echo "VA_DRIVERS 只能是 intel / all / none：$VA_DRIVERS"; exit 2;; esac; fi; \
    apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade \
    && apt-get install -y --no-install-recommends $pkgs $va \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb \
    && dpkg-query -W -f='${Package}=${Version}\n' $pkgs $va | sort > /opt/lucia-ffmpeg/share/lucia-render/runtime-packages.versions.txt \
    && /opt/lucia-ffmpeg/bin/ffmpeg -hide_banner -version | head -1 \
    && /opt/lucia-ffmpeg/bin/ffprobe -hide_banner -version | head -1
COPY poc_pharma/shared/render_agent.py /opt/lucia-render/render_agent.py
# 素材目录挂载点（编排把 media_spool 卷的 content/ 挂到这里·与 main 同一路径·套接字在 content/_render/）
RUN useradd -u 10001 -M -s /usr/sbin/nologin app \
    && mkdir -p /var/spool/qk/content \
    && chown 10001:10001 /var/spool/qk/content \
    && chmod 0755 /opt/lucia-render && chmod 0644 /opt/lucia-render/render_agent.py \
    && python3 -I -B /opt/lucia-render/render_agent.py --selftest
LABEL org.opencontainers.image.title="lucia-render" \
      org.opencontainers.image.description="FFmpeg render runtime (ffmpeg/ffprobe + job agent)" \
      org.opencontainers.image.licenses="see /opt/lucia-ffmpeg/share/lucia-render/SOURCE.md" \
      com.lucia.render.ffmpeg-license="${FFMPEG_LICENSE}"
USER app
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD ["python3", "-I", "-B", "/opt/lucia-render/render_agent.py", "--health"]
CMD ["python3", "-I", "-B", "/opt/lucia-render/render_agent.py"]
