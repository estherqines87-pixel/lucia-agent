# syntax=docker/dockerfile:1
# 计算镜像：AI 同事写的数据分析程序只在这里跑。
# 只装：Python 3.12 + 数据分析库（deps/compute.lock·按哈希锁·与主镜像共用的包同版本）+ 自编 LibreDWG 0.14 的 dwg2dxf
# （复用主 Dockerfile 的 libredwg 阶段产物·不重新编译）+ 中文 / 拉丁回落字体 + 只用标准库的作业代理与沙箱辅助库 / 受信渲染器。
# 没有任何业务代码、没有密钥、没有 pip / curl / wget / 编译器。运行时：network_mode none · 只读根 · 能力只给 SETUID/SETGID ·
# 以 root 起、作业代理自降 uid 20001、用户程序 uid 20002（身份分离）· 不读 .env · 只挂一个放套接字的小卷
# （编排见 docker-compose.poc-live.yml 的 compute 服务）。拷进来的明文（作业代理 / 沙箱辅助库 / 受信脚本）先在 strip 阶段
# 剥掉注释与 docstring（与主镜像同一个剥离器·那一阶段的层不进最终镜像），最终镜像里只有剥过的那份。
# 构建（仓库根目录·上下文只放白名单文件，见 Dockerfile.dockerignore）——一般用 scripts/compute_tag.sh ensure：
#   1) LibreDWG 来源镜像：docker buildx build --target libredwg -t <标签> .（主 Dockerfile·与识别镜像同一阶段同一份缓存）
#   2) docker buildx build -f deploy/compute/Dockerfile --build-arg LIBREDWG_IMAGE=<标签> -t lucia-compute:<标签> --load .
# 基础镜像按 digest 钉死、与主 Dockerfile 的 PY_BASE 同一个。
ARG BASE_IMAGE=python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
# 默认 scratch = 没传就在下面 COPY 处失败（不会悄悄装一份来历不明的 dwg2dxf）
ARG LIBREDWG_IMAGE=scratch

FROM ${LIBREDWG_IMAGE} AS libredwg_src

# ===== 字体（与主 Dockerfile 的 cjkfont 阶段同一条指令·同一份缓存）=====
FROM ${BASE_IMAGE} AS cjkfont
RUN apt-get update && apt-get install -y --no-install-recommends fonts-droid-fallback fonts-dejavu-core \
    && test -s /usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf \
    && test -s /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf \
    && test -s /usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf \
    && rm -rf /var/lib/apt/lists/*

# ===== Python 依赖：按哈希锁装进独立前缀（这一阶段的 pip 不进最终镜像）=====
FROM ${BASE_IMAGE} AS deps
RUN --mount=type=bind,source=deps/compute.lock,target=/tmp/deps/compute.lock set -e; \
    pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: --prefix=/opt/pyroot -r /tmp/deps/compute.lock; \
    PYTHONPATH=/opt/pyroot/lib/python3.12/site-packages python -m pip check; \
    sp=/opt/pyroot/lib/python3.12/site-packages; \
    find "$sp" -depth -type d \( -name tests -o -name __pycache__ \) -exec rm -rf {} +; \
    rm -rf "$sp"/matplotlib/mpl-data/sample_data /opt/pyroot/bin; \
    PYTHONPATH="$sp" python -c "import pandas, numpy, matplotlib, ezdxf, ezdxf.recover, openpyxl, PIL.Image, pypdf"; \
    PYTHONPATH="$sp" python -c "import scipy.optimize, scipy.stats, statsmodels.api, statsmodels.tsa.api, sklearn.cluster, sklearn.ensemble, duckdb, xlrd, python_calamine, pdfplumber, docx, chinese_calendar, holidays, rjieba, networkx, rapidfuzz, pypinyin, ahocorasick, charset_normalizer"; \
    test -s "$sp/cpca/resources/adcodes.csv"

# ===== 作业代理与沙箱辅助库 =====
FROM ${BASE_IMAGE} AS strip
COPY poc_pharma/shared/compute_agent.py /src/opt/lucia-compute/compute_agent.py
COPY poc_pharma/compute_sandbox/boot.py poc_pharma/compute_sandbox/lucia.py poc_pharma/compute_sandbox/lucia_kit.py /src/opt/lucia-compute/sbx/
COPY poc_pharma/compute_sandbox/trusted/extract.py poc_pharma/compute_sandbox/trusted/render_chart.py \
     poc_pharma/compute_sandbox/trusted/render_plan.py /src/opt/lucia-compute/sbx/trusted/
RUN set -eu; \
    find /src/opt/lucia-compute -name '*.py' -exec python -I -B -c "import sys; compile(open(sys.argv[1], encoding='utf-8').read(), sys.argv[1], 'exec')" {} \; ; \
    true

# ===== 最终镜像 =====
FROM ${BASE_IMAGE} AS compute
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONNOUSERSITE=1 \
    MPLBACKEND=Agg \
    COMPUTE_CONTAINER=1 \
    COMPUTE_AGENT_SOCK=/run/qk/compute/agent.sock \
    COMPUTE_WORK=/work \
    COMPUTE_SBX_DIR=/opt/lucia-compute/sbx \
    COMPUTE_MPL_SEED=/opt/lucia-compute/mplcache
COPY --from=deps /opt/pyroot/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=libredwg_src /opt/libredwg /opt/libredwg
COPY --from=cjkfont /usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf /usr/share/fonts/truetype/droid/
COPY --from=cjkfont /usr/share/doc/fonts-droid-fallback/copyright /usr/share/doc/fonts-droid-fallback/copyright
COPY --from=cjkfont /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf /usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf /usr/share/fonts/truetype/dejavu/
COPY --from=cjkfont /usr/share/doc/fonts-dejavu-core/copyright /usr/share/doc/fonts-dejavu-core/copyright
COPY --from=strip /src/opt/lucia-compute /opt/lucia-compute
# 安全更新补丁层（与主 Dockerfile 同口径）：基础镜像按 digest 钉死、原来这里一次 upgrade 都没有 →先升已装的系统包（
# Debian 签名源·不装新包·清掉包索引）。APT_REFRESH 由 scripts/compute_tag.sh 重建时传当天日期（值一变本层必重跑·不进配
# 方指纹）；本机已有的计算镜像低于 deploy/apt_security_floor.txt 的下限时 compute_tag.sh ensure 会带新日期重建。
ARG APT_REFRESH=none
RUN echo "安全更新批次：${APT_REFRESH}" \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb
# 删 pip / ensurepip（运行时从不装包）；预建 matplotlib 字体缓存与 matplotlibrc；作业代理 uid 20001、用户程序 uid 20002
# （都不与主服务 10001 共用：宿主上 RLIMIT_NPROC 按 uid 计数·也让「沙箱 ≠ 主服务」一眼可见）；套接字目录属主 20001
# （卷第一次挂载时照抄它·用户程序 20002 删不掉也换不了套接字）
RUN set -eu; \
    rm -rf /usr/local/lib/python3.12/site-packages/pip /usr/local/lib/python3.12/site-packages/pip-* \
      /usr/local/lib/python3.12/ensurepip /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12; \
    python -c "import importlib.util as u; assert u.find_spec('pip') is None and u.find_spec('ensurepip') is None"; \
    groupadd -g 20001 compute; useradd -u 20001 -g 20001 -M -s /usr/sbin/nologin compute; \
    groupadd -g 20002 sandbox; useradd -u 20002 -g 20002 -M -s /usr/sbin/nologin sandbox; \
    mkdir -p /run/qk/compute /work; chown 20001:20001 /run/qk/compute /work; chmod 0755 /run/qk/compute; \
    chmod -R a+rX /opt/lucia-compute /opt/libredwg; \
    python -I -B /opt/lucia-compute/compute_agent.py --build-mplcache /opt/lucia-compute/mplcache; \
    /opt/libredwg/bin/dwg2dxf --version | head -1; \
    test -s /opt/libredwg/share/BUILDINFO.json && test -s /opt/libredwg/share/COPYING \
      && ls /opt/libredwg/share/source/libredwg-*.tar.xz >/dev/null
LABEL org.opencontainers.image.title="lucia-compute" \
      org.opencontainers.image.description="Isolated compute sandbox runtime (data-analysis libs + job agent)" \
      org.opencontainers.image.licenses="see /usr/local/lib/python3.12/site-packages/*.dist-info and /opt/libredwg/share/COPYING"
# 自检以 root 跑：除了 seccomp / 库 / dwg2dxf，还真走一遍身份分离（降成 20001 → 起 20002 的子进程去 SIGSTOP 代理必须被拒 →
# sweep 小进程必须杀得掉 20002 的常驻进程）。运行时同样以 root 起、代理自己降权（编排给 SETUID / SETGID 两项能力）。
# 跨架构模拟构建（x86 发版机经 QEMU 出 arm64·BUILDARCH ≠ TARGETARCH）：QEMU 用户态模拟拒绝装 seccomp，这两项探测在这里必失败、
# 与镜像无关 → 加 --emulated：只容忍「装过滤那一步被拒」，其余（库 / dwg2dxf / 沙箱文件）照查；装上了却拦不住套接字照样失败。
# 运行时不受影响：每个作业照样先装 seccomp、装不上直接退出（宁可不跑也不裸跑）。原生构建两个变量相等 → 与原来完全一样。
ARG BUILDARCH
ARG TARGETARCH
RUN if [ -n "${BUILDARCH}" ] && [ -n "${TARGETARCH}" ] && [ "${BUILDARCH}" != "${TARGETARCH}" ]; then \
      python -I -B /opt/lucia-compute/compute_agent.py --selftest --emulated; \
    else \
      python -I -B /opt/lucia-compute/compute_agent.py --selftest; \
    fi
USER 0:0
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD ["python3", "-I", "-B", "/opt/lucia-compute/compute_agent.py", "--health"]
CMD ["python3", "-I", "-B", "/opt/lucia-compute/compute_agent.py"]
