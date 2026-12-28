# Lucia 镜像（多阶段）：agents（主服务与各位同事共用）+ kbvision（识别专用）

# ===== 供应链钉死=====
# ① 基础镜像按 digest 钉死（多架构索引 digest·amd64 / arm64 都由它确定），不再按 tag 拉「当天最新」。当前 =
#    python:3.12-slim（Debian 13.7 trixie·换新）。rtdeps 阶段还会 apt-get upgrade 把两次换 digest 之间Debian 发的系统包
#    安全修复带进来（实例：libbrotli1 高危修复）。⚠ ：rtdeps 那层 upgrade 会被构建缓存命中、根本不重跑（apt 3.0.3 /
#    zlib 高危差点原样出厂）——两个最终镜像（kbvision / runtime）末尾各加一层「安全更新补丁层」，由构建参数 APT_REFRESH
#    驱动：发版脚本（release.sh 导出同一个值）每次传当天日期 → 这一层每天第一次构建必重跑、拿到当天Debian 安全源里的修
#    复；只重跑这一小层（几十秒·多几 MB），不连带重下模型 / torch。出厂后scripts/apt_floor_check.sh（出厂硬闸 ⑪）按
#    deploy/apt_security_floor.txt 核对下限，不够 = 禁止出厂。定期换新（建议每月一次 + 有 Python / Debian 安全公告时）。
# ② Python 依赖一律按 deps/*.lock 安装：每个包 `==` 确切版本 + 每个文件 sha256（pip --require-hashes --no-deps），装完
#    pip check 兜底依赖闭合。版本改在 requirements.txt / deps/*.txt，再运行 scripts/pin_requirements.py lock。锁文件用
#    bind 挂载读进来（不 COPY 进镜像层）。出厂镜像不装测试 / 开发工具（见 requirements-dev.txt）。**每一步只挂自己要用
#    的那几个 .lock**：原来 5 步挂整个 deps/ 目录 → deps/ 里随便加一个文件（如 cad.lock /eng.lock）这 5 步连同后面的
#    torch 重层全部失效重下；只挂单个文件后，改哪个锁只重建用它的那一层。
ARG PY_BASE=python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
# 自编 FFmpeg 的来源镜像（渲染镜像标签·说明见下面 lucia_ffmpeg 阶段）：FROM 里用的 ARG 必须在第一个 FROM 之前声明。
# 默认 scratch = 没传就在 app_code 阶段的 COPY 处失败（不会悄悄装回 Debian 的 ffmpeg）。
ARG LUCIA_FFMPEG_IMAGE=scratch

# ===== Stage 1: Builder =====
FROM ${PY_BASE} AS builder

WORKDIR /build

# 业务代码
COPY poc_pharma/ ./poc_pharma/


# ===== 模型种子（可选）=====
# 本机已下载过的权重可经 `--build-context kbv_seed=<目录>`（compose: KBV_SEED_DIR）喂进来，免得每次
# 重建再从网上拉十几 GB；不给就是空目录，下面照常按固定版本下载。**无论来源，一律 sha256 校验**。
FROM scratch AS kbv_seed

# ===== 自编 FFmpeg 的来源镜像（审计 S-A-07 后续「攻击入口全部堵死」）=====
# 主镜像里解析外来文件的 ffmpeg / ffprobe 原来是 Debian 的 ffmpeg 包（7.1.5·16 条 HIGH·Debian 标 fix_deferred 不修），
# 现在改用渲染容器那份自编 FFmpeg 9.0.2（deploy/render/·--disable-network·许可档 gpl 与 Debian 版相同）：
# 不重新编译——把渲染镜像里的 /opt/lucia-ffmpeg（程序 + 动态库 + 许可证 + 完整对应源码 + 构建信息）原样拷进来，
# 同一份配方 = 同一个镜像标签 = 逐字节同一份二进制。渲染镜像标签由 scripts/render_tag.sh 按配方指纹算出
# （lucia-render:<FFmpeg 版本>-<许可档>-<指纹>-<架构>），出厂 factory_package.sh / 开发 rebuild_agents.sh 都经它传进来；
# 默认 scratch = 没传就在下面 COPY 处失败（不会悄悄装回 Debian 的 ffmpeg）。手工构建：
#   LUCIA_FFMPEG_IMAGE="$(bash scripts/render_tag.sh ensure amd64)" docker buildx build --build-arg LUCIA_FFMPEG_IMAGE=... .
FROM ${LUCIA_FFMPEG_IMAGE} AS lucia_ffmpeg

# ===== 中文回落字体（PDF 底层换 pypdfium2 配套）=====
# PDFium 不像 PyMuPDF 自带中文字体：PDF 里「没嵌入的中文字体」（本产品报价单的 STSong-Light、很多国产
# 软件导出的宋体/黑体）在只有 DejaVu 的镜像里渲染出来是空白——扫描件/海报类页走「渲染→本机认字」时
# 中文整片丢失（语料 sparse_poster.pdf 实测）。装 Droid Sans Fallback（Apache-2.0·与 MuPDF 内置的中文
# 回落字体同源·约 4MB）。单独一个小阶段只取字体文件+许可声明，只进 agents 镜像（kbvision 有自己的字体·不动）。
FROM ${PY_BASE} AS cjkfont
RUN apt-get update && apt-get install -y --no-install-recommends fonts-droid-fallback fonts-dejavu-core \
    && test -s /usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf \
    && test -s /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf \
    && test -s /usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf \
    && rm -rf /var/lib/apt/lists/*

# CAD 图纸读取（方案 A「开源 LibreDWG 转 DXF + ezdxf 解析·程序精确计数」）：GNU LibreDWG 的 dwg2dxf。Debian 13（本基础
# 镜像）与 sid 都没有 libredwg 包（apt-cache 为空）→ 从 GNU 官方源码包编译：版本 + sha256 钉死（发布签名 RSA
# 38A4167B0DB69E49C5F7216CB8C28866AB27A7A2·Reini Urban·GNU keyring 验过）。静态链接（只依赖 glibc / libm），只把
# dwg2dxf 一个程序 + 许可全文 + 完整对应源码包 + BUILDINFO.json 放进 /opt/libredwg，只进 kbvision 镜像——LibreDWG 历史上
# 被模糊测试挖出过大量内存漏洞，恶意图纸只能在不出网、只读根、零密钥的识别容器里、限时限内存的子进程里炸。独立程序以子
# 进程调用、不与我方代码链接（GPL-3.0-or-later·开源清单 oss_compliance 从 BUILDINFO 取数）。种子目录（kbv_seed）里有同
# 名源码包就用它（照样 sha256 校验）。dxf2dwg 只留在本构建阶段（测试 DWG 路径用·不进最终镜像）。
FROM ${PY_BASE} AS libredwg
ARG LIBREDWG_VERSION=0.14
ARG LIBREDWG_SHA256=62ebb73b984f865960f20ed26619ea5f8789d5e3fd088fa40a2598384da81275
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev make pkgconf xz-utils curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=type=bind,from=kbv_seed,target=/seed set -eu; \
    f="libredwg-${LIBREDWG_VERSION}.tar.xz"; \
    if [ -f "/seed/$f" ]; then cp "/seed/$f" "/tmp/$f"; else \
      curl -fsSL --retry 3 -o "/tmp/$f" "https://ftp.gnu.org/gnu/libredwg/$f"; fi; \
    echo "${LIBREDWG_SHA256}  /tmp/$f" | sha256sum -c -; \
    mkdir -p /build && tar xJf "/tmp/$f" -C /build; cd "/build/libredwg-${LIBREDWG_VERSION}"; \
    cfg="--prefix=/opt/libredwg --disable-shared --enable-static --disable-bindings --disable-python --disable-docs --disable-werror"; \
    ./configure $cfg >/tmp/build.log 2>&1 || { tail -40 /tmp/build.log; exit 1; }; \
    make -j"$(nproc)" -C src >/tmp/build.log 2>&1 || { tail -60 /tmp/build.log; exit 1; }; \
    make -C programs dwg2dxf dxf2dwg >/tmp/build.log 2>&1 || { tail -60 /tmp/build.log; exit 1; }; \
    strip programs/dwg2dxf programs/dxf2dwg; \
    if ldd programs/dwg2dxf 2>&1 | grep -vE 'linux-vdso|libc\.so|libm\.so|ld-linux|not a dynamic'; then \
      echo "dwg2dxf 多出了 glibc 以外的动态依赖（见上）"; exit 1; fi; \
    mkdir -p /opt/libredwg/bin /opt/libredwg/share/source /opt/libredwg-test/bin; \
    cp programs/dwg2dxf /opt/libredwg/bin/; cp programs/dxf2dwg /opt/libredwg-test/bin/; \
    cp COPYING /opt/libredwg/share/COPYING; cp "/tmp/$f" /opt/libredwg/share/source/; \
    v="$(/opt/libredwg/bin/dwg2dxf --version 2>&1 | head -1)"; echo "$v"; \
    case "$v" in *"${LIBREDWG_VERSION}"*) ;; *) echo "dwg2dxf 版本不对：$v"; exit 1;; esac; \
    printf '{"libredwg":"%s","sha256":"%s","source":"https://ftp.gnu.org/gnu/libredwg/%s","license":"GPL-3.0-or-later","configure":"%s","programs":["dwg2dxf"],"linking":"static"}\n' \
      "${LIBREDWG_VERSION}" "${LIBREDWG_SHA256}" "$f" "$cfg" > /opt/libredwg/share/BUILDINFO.json; \
    chmod -R a+rX /opt/libredwg /opt/libredwg-test; \
    rm -f "/tmp/$f" /tmp/build.log

# ===== Stage 2a: 运行时公共依赖（两个镜像共用·不含代码）=====
# 拆镜像（单镜像 34GB×4 份把盘写满）：
#   · agents 镜像（默认目标 `runtime`）= 六个 AI 同事 + main：只有业务依赖 + 检索嵌入模型，
#     不含识别模型 / torch·CUDA / LibreOffice / 浏览器 / llama.cpp；
#   · kbvision 镜像（`--target kbvision`）= 本机识别隔离容器独占上述全部重件。
#   main 要用的识别/转写/渲染/格式转换一律经内网调 kbvision（/v1/read /v1/asr /v1/render /v1/convert）。
FROM ${PY_BASE} AS rtdeps

WORKDIR /app

# 运行时依赖。**这里不再装 Debian 的 ffmpeg 包**（S-A-07 后续）：主服务的 ffmpeg / ffprobe 改用自编 9.0.2（见下面
# app_code 阶段的 lucia_ffmpeg 拷入）；kbvision 根本不跑 ffmpeg（/v1/asr 收的是主服务已转好的 wav·/v1/read 收的是已解码
# 的图片）——两个镜像里都不许再出现 libavcodec61 等 Debian 包（出厂闸 ⑦b 核对）。先 apt-get upgrade（与
# deploy/render/Dockerfile 同口径）：基础镜像按 digest 钉死后，Debian 在两次换 digest 之间发的系统包安全修复只能靠这一
# 步带进来；agents / kbvision 两个最终镜像都从本阶段起，一处生效。体积只多几 MB。
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade \
    && apt-get install -y --no-install-recommends \
    curl \
    tesseract-ocr \
    tesseract-ocr-chi-sim \
    tesseract-ocr-chi-tra \
    tesseract-ocr-msa \
    tesseract-ocr-osd tesseract-ocr-jpn tesseract-ocr-kor tesseract-ocr-tha tesseract-ocr-vie tesseract-ocr-spa tesseract-ocr-deu \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# 安装 Python 运行时依赖（只装运行时：不装 Cython，也不装 pytest / hypothesis / mypy / ruff 等开发工具）。
# 按 deps/runtime.lock（requirements.txt 的同一批版本 + 每个文件 sha256）装；锁文件 bind 挂载读入、不进镜像层
# （原来 COPY 进来的 requirements.txt 会带着注释留在出厂镜像里）。python-multipart 已并进锁里。
RUN --mount=type=bind,source=deps/runtime.lock,target=/tmp/deps/runtime.lock \
    pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r /tmp/deps/runtime.lock \
    && pip check

# GPU 支持（bge 必须支持 GPU）：有 GPU 的企业用 --build-arg INSTALL_GPU=1 构建，装 onnxruntime-gpu 让 fastembed(嵌入+二
# 审复核)走 GPU；默认 0=CPU(安全·无卡企业照常)。运行时还需宿主 NVIDIA Docker runtime + compose 预留 GPU（见
# docker-compose 注释）。代码侧已默认自动用 GPU(有就用、没有回落 CPU)，所以装了 gpu 包+给了卡即生效，无需改代码。
# TARGETARCH 由 BuildKit/buildx 自动注入（amd64 / arm64）；空=旧构建器→按 amd64 处理。苹果 Silicon(arm64·Mac mini) 无
# NVIDIA、也无 onnxruntime-gpu 的 aarch64 轮子 → arm64 恒走 CPU。
ARG INSTALL_GPU=0
ARG TARGETARCH
RUN --mount=type=bind,source=deps/onnxruntime-gpu.lock,target=/tmp/deps/onnxruntime-gpu.lock \
    if [ "$INSTALL_GPU" = "1" ] && [ "${TARGETARCH:-amd64}" = "amd64" ]; then \
      pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r /tmp/deps/onnxruntime-gpu.lock \
      && pip uninstall -y onnxruntime || true ; \
    elif [ "$INSTALL_GPU" = "1" ]; then \
      echo "[build] arm64 无 GPU onnxruntime，忽略 INSTALL_GPU（Apple Silicon 走 CPU·检索照常）" ; \
    fi


# ===== Stage 2b: kbvision 重件（模型/推理引擎/转换器/浏览器·放在代码层之前，改代码不重跑）=====
# ── 嵌入模型（从 runtime 挪出来）：只依赖 rtdeps（fastembed 在 runtime.lock 里），和应用代码无关 →
# 改代码重建时这一段走缓存，不再每次重下模型。下载内容与原来逐字相同。把嵌入模型**烤进镜像**——原先首次检索才去
# HuggingFace 下载，外网受限的客户机会卡死、知识库检索开箱不可用。命名卷首次挂载会从镜像拷贝该目录内容（客户 compose 用
# 命名卷 embed_cache）→ 客户机零下载即可检索。只烤检索必需的嵌入模型(bge-small-zh·~100MB)；reranker(二审·~1GB)下不动会
# 优雅降级回落混合检索，不烤省体积。
FROM rtdeps AS embed_models
RUN python -c "import os; from fastembed import TextEmbedding; TextEmbedding(model_name=os.getenv('EMBED_MODEL','BAAI/bge-small-zh-v1.5'), cache_dir='/root/.cache/embed')"
# 多语种批：再烤 multilingual-e5-large（~2.24GB·fastembed 生态最强多语种·马来/英/中等 100+ 语种）。客户切
# EMBED_MODEL=intfloat/multilingual-e5-large 即点亮多语种检索，零下载（外网受限客户机照样能用），旧向量由
# knowledge_base 启动自检后台自动重嵌。默认烤（镜像 +~2.2G）；出厂包照旧烤；体积敏感的出包可 --build-arg
# BAKE_MULTILINGUAL=0 跳过（跳过后切模型需客户机能连 HF）。中央 / 开发机本地重建（rebuild_agents.sh）在 .env 没启用 e5
# 时传 0（中央不用它）。
ARG BAKE_MULTILINGUAL=0
RUN if [ "$BAKE_MULTILINGUAL" = "1" ]; then \
      python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='intfloat/multilingual-e5-large', cache_dir='/root/.cache/embed')"; \
    fi

FROM rtdeps AS kbvision_deps
ARG TARGETARCH
# 动画/网页简历截图识别：无头浏览器（只装 headless shell·不装完整 Chromium）+ 系统依赖。x86 与 arm64 两架构都有官方构建
# （实测两架构都装得上）。浏览器放 /opt（不在 /app 下：出厂闸只扫 /app，浏览器二进制不该被当业务代码扫）。约 +270~340MB。
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers
RUN python -m playwright install --with-deps --only-shell chromium \
    && chmod -R a+rX /opt/pw-browsers \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb /tmp/*

# 老格式文档转换（全格式补齐）：doc/wps/rtf/ppt/xls/et/Keynote/Pages/Numbers →docx/pptx/xlsx。只装无界面组件；只在
# kbvision 隔离容器里调用（不可信文档的解析不进主服务）。约 +450MB。
ARG INSTALL_LIBREOFFICE=1
RUN if [ "$INSTALL_LIBREOFFICE" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui \
      && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb \
      && soffice --version >/dev/null 2>&1 || { echo "LibreOffice 装不上/跑不起来"; exit 1; }; \
    fi

# 知识库本机多模态识别：推理引擎 = llama.cpp 预编译 CPU 版（按架构取·sha256 校验）；模型见下一层（按固定版本下载并逐个
# sha256 校验）。
# 由独立的 kbvision 容器按需加载（同一时刻一个模型·空闲自动卸载），主服务内存不受影响。
# 权重像 bge/e5 一样烤进镜像（客户机零下载），绝不进 git（.gitignore/.dockerignore 拦 *.gguf）。
# 体积敏感的出包可 --build-arg BAKE_KB_VISION=0 跳过（跳过后知识库精读自动回落本机 OCR）。
ARG BAKE_KB_VISION=1
ARG LLAMA_CPP_TAG=b11538
ARG TARGETARCH
RUN set -e; if [ "$BAKE_KB_VISION" = "1" ]; then \
      case "${TARGETARCH:-amd64}" in \
        amd64) f=ubuntu-x64;   sha=75c2d8da0ed790d7ebd0eeb3740a72eef8bce4a35745cf0306f1a9b72ff8f4d0 ;; \
        arm64) f=ubuntu-arm64; sha=c6f20444e44c8d685c372849497501c9e73f85c1d5579dca20501069cc761c97 ;; \
        *) echo "unsupported arch ${TARGETARCH}"; exit 1 ;; \
      esac; \
      curl -fsSL --retry 3 -o /tmp/llama.tgz \
        "https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_CPP_TAG}/llama-${LLAMA_CPP_TAG}-bin-${f}.tar.gz"; \
      echo "$sha  /tmp/llama.tgz" | sha256sum -c -; \
      mkdir -p /opt/kbvision/llama; tar xzf /tmp/llama.tgz -C /opt/kbvision/llama --strip-components=1; rm -f /tmp/llama.tgz; \
      cd /opt/kbvision/llama; for x in llama-* ggml-rpc-server rpc-server; do \
        [ -f "$x" ] && [ "$x" != "llama-server" ] && rm -f "$x" || true; done; \
      LD_LIBRARY_PATH=/opt/kbvision/llama ./llama-server --version >/dev/null 2>&1 || { echo "llama-server 跑不起来"; exit 1; }; \
      chmod -R a+rX /opt/kbvision; \
    fi
# 换代（评测见 ~/lucia_work/*/REPORT.md）：文档识别 GLM-OCR 0.9B（真实文档评测最准）；看懂图意 Qwen3-VL-8B（宿主≥20GB
#   自动选）/ Qwen3.5-4B（其余）；语音 Qwen3-ASR-1.7B（判语种 + 粤/英/其它）。PaddleOCR-VL / Qwen3-VL-4B 已被全面超过，
#   不再烤。BAKE_VL_8B=0 可省 5.8GB（只留 4B·20GB 以下机器本来就用不上 8B）。交付方案 B：权重默认**不烤**——客户机首次启
#   动由下载器从中央拉到数据卷 kbv_models（断点续传·只下本机档位·签名清单·U 盘可导入）。BAKE_KB_MODELS=1 仅供开发机/特
#   殊出包。
ARG BAKE_KB_MODELS=0
ARG BAKE_VL_8B=1
ARG KBV_GLM_REV=65a42de1148dbed2297e922b5dbc7d9b70c36578
ARG KBV_Q35_REV=e87f176479d0855a907a41277aca2f8ee7a09523
ARG KBV_Q3VL8_REV=f982a07559d4a2f6c8744d840bf6fccab30eea96
ARG KBV_ASR_REV=36a678687ba7d07a74ca70ccb0e36902e005fb80
RUN --mount=type=bind,from=kbv_seed,target=/seed set -e; if [ "$BAKE_KB_VISION" = "1" ] && [ "$BAKE_KB_MODELS" = "1" ]; then \
      mkdir -p /opt/kbvision/models; cd /opt/kbvision/models; \
      dl() { if [ -f "/seed/$1" ]; then cp "/seed/$1" "$1"; else curl -fsSL --retry 3 -o "$1" "$2"; fi; \
             echo "$3  $1" | sha256sum -c -; }; \
      H=https://huggingface.co; \
      dl GLM-OCR-Q8_0.gguf "$H/ggml-org/GLM-OCR-GGUF/resolve/${KBV_GLM_REV}/GLM-OCR-Q8_0.gguf" \
         45bc244a6446aff850521dc41f18bc8d7105ad5f0c2c8c28af04e7cc4f4d50b1; \
      dl mmproj-GLM-OCR-Q8_0.gguf "$H/ggml-org/GLM-OCR-GGUF/resolve/${KBV_GLM_REV}/mmproj-GLM-OCR-Q8_0.gguf" \
         9c4b58e33e316ed142eb5dcb41abec3844d3e6e5dc361ffb782c3fa9d175141f; \
      dl Qwen3.5-4B-Q4_K_M.gguf "$H/unsloth/Qwen3.5-4B-GGUF/resolve/${KBV_Q35_REV}/Qwen3.5-4B-Q4_K_M.gguf" \
         00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4; \
      dl mmproj-Qwen3.5-4B-F16.gguf "$H/unsloth/Qwen3.5-4B-GGUF/resolve/${KBV_Q35_REV}/mmproj-F16.gguf" \
         cd88edcf8d031894960bb0c9c5b9b7e1fea6ebee02b9f7ce925a00d12891f864; \
      dl Qwen3-ASR-1.7B-Q8_0.gguf "$H/ggml-org/Qwen3-ASR-1.7B-GGUF/resolve/${KBV_ASR_REV}/Qwen3-ASR-1.7B-Q8_0.gguf" \
         58e22d0532d4eacaf034cfac17a6fed159f37c41390c710186783be439d1fc57; \
      dl mmproj-Qwen3-ASR-1.7B-bf16.gguf "$H/ggml-org/Qwen3-ASR-1.7B-GGUF/resolve/${KBV_ASR_REV}/mmproj-Qwen3-ASR-1.7B-bf16.gguf" \
         8882e9ddab3186f9aa71b1417c847177913e1466655ac944cf86e9b846735d62; \
      if [ "$BAKE_VL_8B" = "1" ]; then \
        dl Qwen3VL-8B-Instruct-Q4_K_M.gguf "$H/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/${KBV_Q3VL8_REV}/Qwen3VL-8B-Instruct-Q4_K_M.gguf" \
           67d1659bfe71b89d50b45a4ad1a9e5b997e5bb16ce5da66a6a6167abd569e9e2; \
        dl mmproj-Qwen3VL-8B-Instruct-Q8_0.gguf "$H/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/${KBV_Q3VL8_REV}/mmproj-Qwen3VL-8B-Instruct-Q8_0.gguf" \
           c6ba85508d82f42590e6eb77d5340369ab6fecf107a7561d809523d8aa5f3bfd; \
      fi; \
      chmod -R a+rX /opt/kbvision; \
    fi

# llama.cpp 显卡版（x86 + NVIDIA）：有卡时看图/认字/语音模型跑显卡，没卡或起不来自动用上面的 CPU 版。cuBLAS/cudart 用
# pip 装的那份（下面 torch cu128 层带来·版本对齐 12.8），不重复烤 870MB 的 cuBLAS。arm64（Mac mini）没有 NVIDIA → 不装。
# 约 +180MB。
ARG BAKE_LLAMA_CUDA=1
RUN --mount=type=bind,from=kbv_seed,target=/seed set -e; \
    if [ "$BAKE_KB_VISION" = "1" ] && [ "$BAKE_LLAMA_CUDA" = "1" ] && [ "${TARGETARCH:-amd64}" = "amd64" ]; then \
      f=llama-cuda.tgz; if [ -f /seed/$f ]; then cp /seed/$f /tmp/$f; else curl -fsSL --retry 3 -o /tmp/$f \
        "https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_CPP_TAG}/llama-${LLAMA_CPP_TAG}-bin-ubuntu-cuda-12.8-x64.tar.gz"; fi; \
      echo "03b6555a8c615008653fbc8b872acc4be0e5858891e7964e27c07464c5cf90d0  /tmp/$f" | sha256sum -c -; \
      mkdir -p /opt/kbvision/llama-cuda; tar xzf /tmp/$f -C /opt/kbvision/llama-cuda --strip-components=1; rm -f /tmp/$f; \
      cd /opt/kbvision/llama-cuda; for x in llama-* ggml-rpc-server rpc-server; do \
        [ -f "$x" ] && [ "$x" != "llama-server" ] && rm -f "$x" || true; done; \
      chmod -R a+rX /opt/kbvision; \
    fi

# 马来语语音 = Whisper large-v3-turbo（评测马来语最准）：烤进镜像（原来首条语音才去 HF 现下·外网受限机器必挂）。
# 本机识别容器里给马来语段用；容器不在时主服务回落转写也用它（内存够时）。约 +1.6GB。
ARG BAKE_WHISPER=0
ARG WHISPER_TURBO_REV=0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf
RUN --mount=type=bind,from=kbv_seed,target=/seed set -e; if [ "$BAKE_WHISPER" = "1" ]; then \
      mkdir -p /opt/asr/whisper-large-v3-turbo; cd /opt/asr/whisper-large-v3-turbo; \
      dl() { if [ -f "/seed/whisper-large-v3-turbo/$1" ]; then cp "/seed/whisper-large-v3-turbo/$1" "$1"; else \
             curl -fsSL --retry 3 -o "$1" "https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo/resolve/${WHISPER_TURBO_REV}/$1"; fi; \
             echo "$2  $1" | sha256sum -c -; }; \
      dl config.json b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e; \
      dl model.bin e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da; \
      dl preprocessor_config.json 7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711; \
      dl tokenizer.json 297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd; \
      dl vocabulary.json c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1; \
      chmod -R a+rX /opt/asr; \
    fi

# 中文语音 = FireRedASR2-AED（评测普通话全场景最准·Apache-2.0）：torch 运行时（x86=CUDA 12.8 版·有卡跑显卡、没卡照样能
# 跑 CPU；arm64=CPU 版）+ 上游代码（固定提交·sha256）+ 权重。只在 kbvision 里加载。BAKE_FIRERED=0 可省约 7~8GB（中文全
# 部改用 Qwen3-ASR，准确率见报告）。torch 版本与它的全部依赖钉在 deps/torch.txt（按架构取 PyTorch 官方索引·哈希锁
# deps/torch.lock）；语音特征 / 分词 / safetensors 三个小包在 deps/kbvision.txt。cmvn.ark（Kaldi 矩阵）由自写的
# shared/kaldi_mat.py 读——去掉了原来那个只许评估用、禁止向第三方分发的第三方读取包（开源许可清点）。torch 层单独一个
# RUN、只挂 torch.lock：改小包锁（如加 safetensors）不再让几 GB 的 torch 层重下。
ARG BAKE_FIRERED=1
ARG BAKE_FIRERED_WEIGHTS=0
ARG FIRERED_SRC_REV=4e7d9aaf4482a47cec1724807026b9b151926eb5
ARG FIRERED_REV=2304afed56eacfee6256dee5937ed22ffa0b64ec
RUN --mount=type=bind,source=deps/torch.lock,target=/tmp/deps/torch.lock set -e; if [ "$BAKE_FIRERED" = "1" ]; then \
      if [ "${TARGETARCH:-amd64}" = "amd64" ]; then idx=https://download.pytorch.org/whl/cu128; \
      else idx=https://download.pytorch.org/whl/cpu; fi; \
      pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: --index-url "$idx" \
        -r /tmp/deps/torch.lock; \
    fi
RUN --mount=type=bind,source=deps/cuda.lock,target=/tmp/deps/cuda.lock --mount=type=bind,source=deps/kbvision.lock,target=/tmp/deps/kbvision.lock set -e; if [ "$BAKE_FIRERED" = "1" ]; then \
      pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r /tmp/deps/kbvision.lock; \
      pip check; \
      python -c "import torch, kaldi_native_fbank, sentencepiece, safetensors, sherpa_onnx"; \
    elif [ "${TARGETARCH:-amd64}" = "amd64" ]; then \
      pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r /tmp/deps/cuda.lock; \
    fi
RUN --mount=type=bind,from=kbv_seed,target=/seed set -e; if [ "$BAKE_FIRERED" = "1" ]; then \
      f=firered-src.tgz; if [ -f /seed/$f ]; then cp /seed/$f /tmp/$f; else curl -fsSL --retry 3 -o /tmp/$f \
        "https://github.com/FireRedTeam/FireRedASR2S/archive/${FIRERED_SRC_REV}.tar.gz"; fi; \
      echo "bfe474062f659b999b6147652347b472546d63a8fbdcc44888a14b7d71fa6639  /tmp/$f" | sha256sum -c -; \
      mkdir -p /opt/firered/src; tar xzf /tmp/$f -C /opt/firered/src --strip-components=1; rm -f /tmp/$f; \
      chmod -R a+rX /opt/firered; \
    fi
# 权重（只在 BAKE_FIRERED_WEIGHTS=1 时烤进镜像·默认走交付方案 B 从中央下载）：三个小文件按上游固定提交取；权重本体不再
# 是上游的 pickle（model.pth.tar·反序列化即执行），而是我方由它一次性转出的model.safetensors + model_args.json（
# scripts/convert_firered_safetensors.py·sha256 钉死·上游没有→只能来自种子目录）。
RUN --mount=type=bind,from=kbv_seed,target=/seed set -e; if [ "$BAKE_FIRERED" = "1" ] && [ "$BAKE_FIRERED_WEIGHTS" = "1" ]; then \
      mkdir -p /opt/firered/models/FireRedASR2-AED; cd /opt/firered/models/FireRedASR2-AED; \
      dl() { if [ -f "/seed/firered-aed/$1" ]; then cp "/seed/firered-aed/$1" "$1"; \
             elif [ "${3:-}" = "seed-only" ]; then echo "缺 /seed/firered-aed/$1（我方转出的文件·上游没有·先跑 scripts/convert_firered_safetensors.py）" >&2; exit 1; else \
             curl -fsSL --retry 3 -o "$1" "https://huggingface.co/FireRedTeam/FireRedASR2-AED/resolve/${FIRERED_REV}/$1"; fi; \
             echo "$2  $1" | sha256sum -c -; }; \
      dl cmvn.ark 6efba6105429d1630c05d818d956bfe4edfad37a04b3b27bb5a029b9adb37945; \
      dl dict.txt 1bc613de2112d257e61a349c3e72d1b1a9cf19c33d3ca954197ad2171e5ea07b; \
      dl model.safetensors 399a2b31a95d8273bcd699f1cc9ffc185abba9805933d5ab5c0f1c80690ae103 seed-only; \
      dl model_args.json 0d5265710bf8b99865a1f05b2436a37963aef9ea7b8dbfd8ddfa601a79dca2a9 seed-only; \
      dl train_bpe1000.model 473bbc157cb4eade2059b30a3c877a1c29bd50cadbfbed869ae36eeade7fee07; \
      chmod -R a+rX /opt/firered; \
    fi
# 显卡计算库路径（pip 装的 cuDNN/cuBLAS/cudart）：whisper 显卡档与 llama.cpp 显卡版都要；没卡时无影响。
# (kbvision 镜像专用) 显卡计算库路径
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib:/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cuda_runtime/lib

# CAD 图纸读取（方案 A）：LibreDWG 的 dwg2dxf（上面 libredwg 阶段编好·只拷 /opt/libredwg）+ ezdxf（deps/cad.lock·无论是
# 否烤中文语音都装）。放在 kbvision 重件的最后 = 加它不让前面几 GB 的 torch / 模型层重来。只在识别镜像里：主服务经内网
# /v1/eng/summarize 拿统计摘要（eng_reader.py → cad_text.py 渲染），解析只在本容器的一次性子进程里跑（eng_runner.py →
# cad_reader.py）。工程文件读取框架的后续解析器（PCB / 机械）的依赖也照这个位置往后加。
COPY --from=libredwg /opt/libredwg /opt/libredwg
RUN --mount=type=bind,source=deps/cad.lock,target=/tmp/deps/cad.lock set -e; \
    pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r /tmp/deps/cad.lock; \
    pip check; \
    python -c "import ezdxf, ezdxf.recover, ezdxf.dynblkhelper"; \
    /opt/libredwg/bin/dwg2dxf --version; \
    test -s /opt/libredwg/share/BUILDINFO.json && test -s /opt/libredwg/share/COPYING \
      && ls /opt/libredwg/share/source/libredwg-*.tar.xz >/dev/null
# 硬件类工程文件读取（电路板 Gerber / KiCad / Eagle / IPC-2581 / ODB++ / Altium，机械 STEP / IGES / STL·OBJ·3MF，固件）：
# 解析器全是自写的标准库代码 + 已有的 numpy，只有 Altium 的 OLE 容器要 olefile（BSD·纯 Python·deps/eng.lock）。同样只在
# 识别镜像里、放在 CAD 层之后（不让前面的重层重来）；主服务只拿统计摘要（pcb_text / mech_text 渲染）。
RUN --mount=type=bind,source=deps/eng.lock,target=/tmp/deps/eng.lock set -e; \
    pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r /tmp/deps/eng.lock; \
    pip check; \
    python -c "import olefile, numpy"


# ===== Stage 3a: agents 镜像（默认目标）=====
FROM rtdeps AS app_code
# 素材识别读厂商私有块（Sony NRT XML / Nikon NCTG / Canon uuid / Panasonic PANA / GoPro GPMF）：ExifTool。用 Debian 官
# 方包 libimage-exiftool-perl（python:3.12-slim = Debian 13 → 13.25+dfsg-1·连带 perl / libperl5.40 /perl-modules-5.40·
# 不装推荐包）；按 Artistic License 使用、只作独立进程调用（shared/media_exiftool.py）、未修改，许可全文在
# /usr/share/doc/libimage-exiftool-perl/copyright（第三方声明见 gateway/supply_checks.BUNDLED_ACKNOWLEDGEMENTS）。只装
# 进 agents 镜像（main 在这里跑识别）：放在 rtdeps 里 kbvision 也会带上；放在代码层之前 = 改代码不重跑。实测增量（一次
# 性容器量）：下载约 13.4MB、解开约 74MB（ExifTool 27.6MB + Perl 运行库 50MB）。
RUN apt-get update && apt-get install -y --no-install-recommends libimage-exiftool-perl \
    && exiftool -ver \
    && rm -rf /var/lib/apt/lists/*
# 自编 FFmpeg 9.0.2（S-A-07 后续·取代 Debian 的 ffmpeg 7.1.5）：从渲染镜像（lucia_ffmpeg 阶段·见文件头）原样拷入
# /opt/lucia-ffmpeg——ffmpeg / ffprobe + libav* 动态库（rpath 指向 /opt/lucia-ffmpeg/lib·不用 LD_LIBRARY_PATH）+ 许可证
# 全文 +FFmpeg 完整对应源码 + 构建信息（BUILDINFO.json·开源清单 / SBOM / 出厂闸都从这里读）。运行时库按渲染镜像构建时
# ldd 现算的清单装（x264 / x265 / dav1d / vpx / svt-av1 / opus / zimg / jxl…·都是 Debian 官方包·与渲染镜像同一份基础镜
# 像 digest →同样的 soname）；CPU 机器照常跑（NVENC / VA-API 只是运行时 dlopen·没卡不加载）。只给 agents 镜像（main 在
# 这里跑媒体）：放在代码层之前 = 改代码不重跑；kbvision 只拷 /app，不会带上它。构建完当场核对：版本必须是 9.x-lucia-*、
# PATH 里的 ffmpeg就是它、Debian 的 ffmpeg / libavcodec 包一个都没有。
COPY --from=lucia_ffmpeg /opt/lucia-ffmpeg /opt/lucia-ffmpeg
RUN set -eu; \
    test -x /opt/lucia-ffmpeg/bin/ffmpeg && test -x /opt/lucia-ffmpeg/bin/ffprobe \
      && test -s /opt/lucia-ffmpeg/share/lucia-render/BUILDINFO.json \
      && test -s /opt/lucia-ffmpeg/share/lucia-render/runtime-packages.txt \
      || { echo "LUCIA_FFMPEG_IMAGE 不是渲染镜像（缺 /opt/lucia-ffmpeg）：先 bash scripts/render_tag.sh ensure <arch>"; exit 1; }; \
    pkgs="$(tr '\n' ' ' < /opt/lucia-ffmpeg/share/lucia-render/runtime-packages.txt)"; \
    apt-get update && apt-get install -y --no-install-recommends $pkgs && rm -rf /var/lib/apt/lists/*; \
    v="$(/opt/lucia-ffmpeg/bin/ffmpeg -hide_banner -version | head -1)"; echo "$v"; \
    case "$v" in "ffmpeg version 9."*"-lucia-"*) ;; *) echo "自编 FFmpeg 版本不对：$v"; exit 1;; esac; \
    p="$(/opt/lucia-ffmpeg/bin/ffprobe -hide_banner -version | head -1)"; \
    case "$p" in "ffprobe version 9."*"-lucia-"*) ;; *) echo "自编 ffprobe 版本不对：$p"; exit 1;; esac; \
    if [ -e /usr/bin/ffmpeg ] || [ -e /usr/bin/ffprobe ]; then echo "Debian 的 ffmpeg 还在 /usr/bin"; exit 1; fi; \
    if dpkg-query -W -f='${Package}\n' 'ffmpeg' 'libavcodec*' 'libavformat*' 'libavfilter*' 'libavutil*' 'libswscale*' \
         'libswresample*' 'libpostproc*' 'libavdevice*' 2>/dev/null | grep -q .; then \
      echo "Debian 的 ffmpeg / libav* 包还在（dpkg）"; exit 1; fi
ENV PATH=/opt/lucia-ffmpeg/bin:$PATH
# 中文回落字体（见 cjkfont 阶段）：放在代码层之前=改代码不重跑；kbvision 只拷 /app，不会带上它。
COPY --from=cjkfont /usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf /usr/share/fonts/truetype/droid/
COPY --from=cjkfont /usr/share/doc/fonts-droid-fallback/copyright /usr/share/doc/fonts-droid-fallback/copyright
# 拉丁字体（短视频英文/马来文字幕承重·Droid 没有拉丁字母）：显式拷，不靠 fontconfig 的间接依赖
COPY --from=cjkfont /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf /usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf /usr/share/fonts/truetype/dejavu/
COPY --from=cjkfont /usr/share/doc/fonts-dejavu-core/copyright /usr/share/doc/fonts-dejavu-core/copyright
# 从 builder 复制业务代码——**已在 builder 阶段完成加固与剥离**（含 .so·不含敏感 .py·不含人设配置/中央源码/演示数据·注释
# 已剥）。剥离放 builder 是硬要求：只有这样最终镜像的层历史里才不含被删文件，docker save 逐层解包也无从恢复。
COPY --from=builder /build/poc_pharma/ /app/poc_pharma/

# 兜底清 .pyc/__pycache__（**致命防线**）：被删源码的敏感模块 .pyc 字节码若残留，可 pycdc 反编译还原源码 → .so 硬化白做。
# 此处无条件清一遍(不管 .dockerignore/编译脚本漏没漏)，并 PYTHONDONTWRITEBYTECODE=1 禁运行期再生。
RUN find /app -name '*.pyc' -delete 2>/dev/null; \
    find /app -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null; \
    find /app -name '*.bak' -delete 2>/dev/null; true

# 健康检查
HEALTHCHECK --interval=30s --timeout=10s --start-period=180s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

EXPOSE 8000

# 默认启动 sales agent（可通过 AGENT_NAME 环境变量切换）
ENV AGENT_NAME=sales
ENV PYTHONUNBUFFERED=1
# 禁运行期写 .pyc（防敏感模块字节码在容器里再生+落盘泄源码）——注释必须独占一行，ENV 行尾注释会被当成第二个 key=value 解
# 析而报错。
ENV PYTHONDONTWRITEBYTECODE=1
# 只读根配套：把零碎运行时写入导向 /tmp(tmpfs)，避免 read_only 卡住。模型缓存(HF/EMBED)仍走各自持久卷的显式路径(不受这
# 些影响)。
ENV MPLCONFIGDIR=/tmp/.mpl
ENV RBAC_WHITELIST_FILE=/tmp/rbac_whitelist.json
# 远程自动更新价格红线：把本镜像的版本【烤进镜像】——客户机据此知道自己是哪版，更新到目标版后 is_upgrade(自己,目标)=False
# 自然停（否则恒 0.0.0→每 30 分钟无限重装）。factory_package.sh build 时传 --build-arg APP_VERSION=${VERSION}；随镜像走
# =升级后新容器自读新版。
ARG APP_VERSION=0.0.0
ENV CLIENT_VERSION=${APP_VERSION}

# 非 root 降身份：建普通用户跑服务(被攻破也只是普通权限·配合 cap_drop+read_only)。模型缓存卷仍挂在 /root/.cache/*(不改
# compose 挂载路径)→ 放开 /root 可遍历 + 卷属主迁到 uid 10001。HOME 指向 /tmp(tmpfs·杂散 ~/ 写入不会被 read_only 卡)；
# HF/XDG 缓存显式指向卷/tmp。
RUN useradd -u 10001 -M -s /usr/sbin/nologin app \
    && mkdir -p /root/.cache/embed /root/.cache/huggingface /var/spool/qk /models \
       /app/poc_pharma/generated_outputs /var/lib/qk/upload_vault \
    && chmod 755 /root /root/.cache \
    && chown -R 10001:10001 /root/.cache/embed /root/.cache/huggingface /var/spool/qk /models \
       /app/poc_pharma/generated_outputs /var/lib/qk/upload_vault \
    && chmod 700 /var/lib/qk/upload_vault
# ↑ generated_outputs 必须预建为 app 属主：compose 把它挂成 tmpfs，Docker 会继承镜像内该目录的属主/权限——镜像里没预建(
#   或 root 属主)时 tmpfs 是 root:0755，uid 10001 写不进→ 报价单/合同/PPT/产品图/周报**所有文件生成 PermissionError**（
#   AI 只能如实说"出文件的权限没放开"）。↑ 预建+chown 缓存目录：全新空卷首次挂载会继承本目录的 app 属主(Docker 行为)→
#   非 root 也能下模型。/var/spool/qk = 大文件上传暂存卷。漏了这一条时 Docker 按 root:root 建挂载点，uid 10001 写不进去
#   → **每次音视频上传直接 500，同批文档一份都进不了库、台账零行**。已存在的(root 属主)旧卷需一次性迁移：
#   scripts/chown_model_volumes.sh(见 )。/var/lib/qk/upload_vault = 对话上传原件加密留存卷：同理预建为 app 属主 0700——
#   新卷首次挂载继承它；没有这条=挂载点 root 属主，原件存不进（代码 fail-soft：只读一遍不保存，日志记一次）。
ENV HOME=/tmp
# HF_HOME 指到可写持久卷(embed_cache 挂这)：read_only rootfs 下，HF/xet 下载器要往 HF_HOME 写日志/缓存，指到只读路径就
# 会让二审复核模型(bge-reranker)下不下来。注意：xet 负责下大文件(model.onnx)，**不能禁**——只要 HF_HOME 可写它就正常。仅
# 关遥测。
ENV HF_HOME=/root/.cache/embed
ENV HF_HUB_DISABLE_TELEMETRY=1
ENV XDG_CACHE_HOME=/tmp/.cache
ENV EMBED_CACHE_DIR=/root/.cache/embed


# ===== Stage 3b: kbvision 镜像 =====
FROM kbvision_deps AS kbvision
COPY --from=app_code /app /app
RUN useradd -u 10001 -M -s /usr/sbin/nologin app && chmod 755 /root \
    && mkdir -p /models && chown 10001:10001 /models
# S-A-04 / S-B-02：与 agents 镜像同口径——删 pip / ensurepip、关 user site、运行时绝不联网取模型（本容器本就不出网·兜底）
RUN python -m pip uninstall -y pip >/dev/null \
    && rm -rf /usr/local/lib/python3.12/ensurepip /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12 \
    && ! command -v pip >/dev/null 2>&1 \
    && python -c "import importlib.util as u; assert u.find_spec('pip') is None and u.find_spec('ensurepip') is None"
# 安全更新补丁层（见文件头 ⚠）：APT_REFRESH 由发版脚本传当天日期，值一变本层必重跑；只升已装的包（不装新包）·来自
# Debian签名源·清掉包索引。没传（开发机直接 docker build）= 固定值 none，照常走缓存。
ARG APT_REFRESH=none
RUN echo "安全更新批次：${APT_REFRESH}" \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb
ENV KBV_MODELS_ROOT=/models
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp MPLCONFIGDIR=/tmp/.mpl \
    HF_HOME=/root/.cache/embed HF_HUB_DISABLE_TELEMETRY=1 XDG_CACHE_HOME=/tmp/.cache LUCIA_RENDER_SANDBOX=1 \
    PYTHONNOUSERSITE=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1
EXPOSE 8000
USER app
CMD ["uvicorn", "poc_pharma.shared.kb_vision_server:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]

# ===== Stage 3c: agents 镜像（默认目标·必须是最后一个 FROM）=====
FROM app_code AS runtime
# 把嵌入模型**烤进镜像**——原先首次检索才去HuggingFace 下载，外网受限的客户机会卡死、知识库检索开箱不可用。命名卷首次挂
# 载会从镜像拷贝该目录内容（客户 compose 用命名卷 embed_cache）→ 客户机零下载即可检索。只烤检索必需的嵌入模型
# (bge-small-zh·~100MB)；reranker(二审·~1GB)下不动会优雅降级回落混合检索，不烤省体积。必须在 USER app 之前跑（root 身份
# 写 /root/.cache 再 chown 给 uid 10001）。嵌入模型改在独立阶段 embed_models 里下载（见上面 rtdeps 之后），这里只拷进来
# ——原来这两步排在 app_code之后，改一行代码就整段重下（e5 约 2.2GB）；HF 对未登录下载限速到几十 KB/s，上线卡死在这一步。
COPY --from=embed_models --chown=10001:10001 /root/.cache/embed /root/.cache/embed

# 缓存库换代（Redis → Valkey）：Valkey 官方镜像包（docker save·本架构一份·约 19MB）随主镜像走——存量客户机的更新器从这里
# 取出载入（auto_update.sh 的 _kv_load_from），跟主镜像一起过签名清单的 sha256 校验，不另开下载通道、不要求客户机能连
# Docker Hub。开发构建这里只有一个占位文件——更新器见不到 valkey.ref 就不换缓存库（继续用原来的）。
COPY deps/kvimage/ /app/kvimage/

# S-A-04：运行时从不调 pip——删掉 pip / ensurepip 与可执行入口（trivy Python 层 6 条 pip CVE 归零；被攻破的进程也装不了
# 包）；PYTHONNOUSERSITE=1 关掉 user site（往 /tmp/.local 放个包、下一次 import 就被拾起的那条路）。setuptools /
# pkg_resources 留着（锁文件里的运行时依赖）；dist-info 不动——许可清单 / 依赖巡检走 importlib.metadata（security_patrol
# 已改）。必须放在上面两处烤模型（pip 不参与·但要在全部依赖装完之后）与 USER app 之前。
RUN python -m pip uninstall -y pip >/dev/null \
    && rm -rf /usr/local/lib/python3.12/ensurepip /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12 \
    && ! command -v pip >/dev/null 2>&1 \
    && python -c "import importlib.util as u; assert u.find_spec('pip') is None and u.find_spec('ensurepip') is None"
# S-B-02：运行时绝不联网取模型——HF 缓存未命中时 fastembed / huggingface_hub 按「只认本地」处理，不去 huggingface.co（二
# 审复核模型改走中央签名清单下载进 /models·见 model_store.CATALOG）。必须在上面烤嵌入模型的两步之后。
ENV PYTHONNOUSERSITE=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
# 安全更新补丁层（与上面 kbvision 同一条·见文件头 ⚠）：放在最后、USER app 之前（要 root）
ARG APT_REFRESH=none
RUN echo "安全更新批次：${APT_REFRESH}" \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb

USER app

CMD uvicorn poc_pharma.agents.${AGENT_NAME}.service:app --host 0.0.0.0 --port 8000
