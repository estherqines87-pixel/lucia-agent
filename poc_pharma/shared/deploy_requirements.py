"""本版对**部署编排**的要求（随镜像一起走，供更新器落地）。

更新器只换镜像、从不下发编排文件——`auto_update.sh` 全程是「下镜像 → 校验 → docker load → 改 .env 的 QK_IMAGE → compose
up -d（用客户机上那份**旧的**compose）」。于是**任何"配置/环境变量/卷"类的修复，在 OTA 链路里都是不生效的**：存量客户
拿到新代码，却没有新版需要的卷和 env，一半修复静默落空，而所有人都以为升级成功了。这不是某一次的疏漏，是发布链路的系统
性洞。

做法：镜像自带一份**版本内聚**的 compose 覆盖片段，更新器载入新镜像后从镜像里取出来、
落成 `docker-compose.override.yml` 并 `-f` 叠加。三条纪律：
1. **只增不改**——覆盖片段只添加卷/环境变量/放宽内存，绝不删改客户已有的任何配置；
2. **落地前必须 `docker compose config -q` 验一遍**，验不过就丢弃、照旧升级（宁可少一层
   优化，也绝不因为编排文件把客户的机器搞停机）；
3. 代码侧必须能在**没有**这份覆盖时照常工作（`kb_media._spill_dir()` 会回落到镜像内
   预建的真磁盘目录）——覆盖是锦上添花，不是运行前提。
"""
from __future__ import annotations

# 每加一条都要问自己：没有它，代码能不能自己扛住？不能扛住的，先去把代码改成能扛住。
_OVERRIDE = """# 由自动更新器生成——请勿手改（下次更新会覆盖）。
# 只做「加」：新增卷 / 新增环境变量 / 放宽内存上限，不改动你原有的任何配置。
services:
  main:
    # 音视频转写与飞书 bot、对外客服在同一个进程里；本机识别容器不在时这里回落 whisper turbo（约 2GB）。
    mem_limit: 3500m
    environment:
      # 并发连接 / 慢连接 / 监听队列上限（与分块体闸叠加，防并发整段 body 打爆内存；进程数上限见下方
      # pids_limit）。走 uvicorn 的 UVICORN_* 环境变量而不是改 command——片段「只增不改」，
      # 客户原有启动命令一个字不碰；命令行显式给了同名参数时命令行优先。
      UVICORN_LIMIT_CONCURRENCY: "400"
      UVICORN_TIMEOUT_KEEP_ALIVE: "5"
      UVICORN_BACKLOG: "512"
      KB_MEDIA_SPILL_DIR: /var/spool/qk
      TMPDIR: /var/spool/qk
      # 渲染容器套接字：只有更新器/装机脚本确认本机能开渲染容器后才在 .env 写 QK_RENDER_SOCK；没写 = 空 = 成片照旧
      # 用主服务自带的 ffmpeg（空值时一个文件都不碰）。
      LUCIA_RENDER_SOCK: ${QK_RENDER_SOCK:-}
      # 计算环境套接字（计算沙箱·客户机发布链）：只有更新器 / 装机脚本把计算镜像载入、起来过一次后才在 .env 写 QK_COMPUTE_SOCK；
      # 没写 = 空 = 「写程序算数」这项工具不出现（绝不回落到主服务里执行代码）。
      LUCIA_COMPUTE_SOCK: ${QK_COMPUTE_SOCK:-}
      # 运行时绝不联网取模型（二审复核模型走中央签名清单下载进 /models·HF 缓存未命中也不去 huggingface.co）
      HF_HUB_OFFLINE: "1"
      TRANSFORMERS_OFFLINE: "1"
    volumes:
      - media_spool:/var/spool/qk
      # 对话里上传的原件加密保存 7 天（只挂主服务·不进备份）；旧编排没有这个卷时代码只读一遍不保存
      - upload_vault:/var/lib/qk/upload_vault
      - kbv_models:/models       # 本机识别模型（交付方案 B·首次启动自动下载/U 盘导入）
      # 服务器 / NAS 素材文件夹导入（默认不启用）：.env 写 LUCIA_IMPORT_DIR=宿主素材目录才挂真目录，没写挂空卷
      - ${LUCIA_IMPORT_DIR:-qk_import_off}:/import:ro
      - embed_cache:/root/.cache/embed   # 只读根下 fastembed 要能写缓存目录（六位同事本就挂同一个卷）
      - compute_sock:/run/qk/compute     # 计算容器的套接字（内存盘小卷·只有主服务与计算容器挂）
    networks: [kbnet, mcpnet]  # 调本机识别/渲染隔离容器 + MCP 隔离容器（新增网络，原网络不动）
    # 主服务与六位同事补与内部栈同款的加固（内部栈七个服务一直这么跑）——去全部 capabilities、
    # 进程数封顶、只读根 + 两处 tmpfs（uid 必须显式写 10001，否则 tmpfs 归 root、程序写不进）。只增不改：没有这几项的旧编排叠上去，有的不动。
    cap_drop: [ALL]
    pids_limit: 2048
    read_only: true
    tmpfs:
      - /tmp
      - /app/poc_pharma/generated_outputs:uid=10001,gid=10001,mode=0770
  # MCP 接入（只读）：Atlas 的公司文件只读工具经内部网调 MCP 隔离容器（新增网络，原网络不动）
  cockpit:
    networks: [mcpnet]
# @@AGENT:cockpit@@
  # Nova 进程内持有 Atlas：Atlas 的工具在 orchestrator 进程里跑时也要能到 MCP 隔离容器
  orchestrator:
    networks: [mcpnet]
# @@AGENT:orchestrator@@
  # 各同事 / 对外客服 / 运维组件的 uvicorn 并发上限走下面各服务里的 UVICORN_* 环境变量（只增不改·不写 command）
  sales:
# @@AGENT:sales@@
  client:
# @@AGENT:client@@
  concierge:
# @@AGENT:concierge@@
  secretary:
# @@AGENT:secretary@@
  constant:
# @@AGENT:constant@@
  # 本机多模态识别 + 网页简历渲染隔离容器：模型在本机、资料不出机器；候选人网页
  # 脚本只在这里跑。不读 .env·只读根·去全部权限·非 root·只挂不能出网的内部网。没有它主服务自动回落。
  kbvision:
    image: ${QK_KBV_IMAGE:-${QK_IMAGE:-lucia-agent:local}}   # 识别专用镜像（旧包没有 → 沿用主镜像）
    container_name: qk_kbvision
    command: ["uvicorn", "poc_pharma.shared.kb_vision_server:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
    environment:
      TZ: Asia/Kuala_Lumpur
      LUCIA_RENDER_SANDBOX: "1"
      KB_VISION_CONCURRENCY: "1"
      HF_HUB_OFFLINE: "1"          # 本容器本就不出网·再兜一道
      TRANSFORMERS_OFFLINE: "1"
    # 同一时刻只驻留一个模型：8B 看图约 6.5GB（宿主 ≥20GB 才自动选）/ 4B 约 4.7GB / 中文语音约 5GB
    mem_limit: 8g
    read_only: true
    tmpfs: ["/tmp:size=512m,uid=10001,gid=10001,mode=0700"]
    cap_drop: [ALL]
    ulimits:
      core: 0
    security_opt:
      # 写成「=true」而不是「:true」：新装机的主编排里已有同一项「:true」，compose 合并列表时
      # 两条一模一样会校验失败（更新器就会丢弃整份覆盖并误报）；两种写法 docker 都认、等价。
      - no-new-privileges=true
    volumes:
      - kbv_models:/models:ro    # 模型只读（下载/导入由 main 负责）
    restart: unless-stopped
    networks: [kbnet]
    logging:                     # 经 override 落地的识别容器也封顶日志（与装机包 compose 同款）
      driver: json-file
      options: {max-size: "50m", max-file: "3"}

  # MCP 接入（只读）的两个隔离执行端：只跑服务方登记、钉过指纹的只读服务器；不读 .env·只读根·去全部权限·
  # 非 root·限内存与进程数。公司文件：只读挂共享文件夹、只连不能出网的 mcpnet；云存储：不挂目录、多一个只有它自己的出网网。
  # 起不来不影响主程序（更新器健康检查把它们当可选）。
  mcpfiles:
    image: ${QK_IMAGE:-lucia-agent:local}
    container_name: qk_mcpfiles
    command: ["uvicorn", "poc_pharma.shared.mcp_host:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
    environment:
      TZ: Asia/Kuala_Lumpur
      MCP_HOST_SERVERS: company_files
      MCP_FS_ROOT: /import
    volumes:
      - ${LUCIA_IMPORT_DIR:-qk_import_off}:/import:ro
    read_only: true
    tmpfs: ["/tmp:size=16m,uid=10001,gid=10001,mode=0700"]
    cap_drop: [ALL]
    ulimits:
      core: 0
    security_opt:
      - no-new-privileges=true
    mem_limit: 384m
    pids_limit: 64
    restart: unless-stopped
    networks: [mcpnet]
    logging:
      driver: json-file
      options: {max-size: "50m", max-file: "3"}
  mcpcloud:
    image: ${QK_IMAGE:-lucia-agent:local}
    container_name: qk_mcpcloud
    command: ["uvicorn", "poc_pharma.shared.mcp_host:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
    environment:
      TZ: Asia/Kuala_Lumpur
      MCP_HOST_SERVERS: cloud_storage,nas_webdav,sharepoint,dingtalk_drive
    read_only: true
    tmpfs: ["/tmp:size=16m,uid=10001,gid=10001,mode=0700"]
    cap_drop: [ALL]
    ulimits:
      core: 0
    security_opt:
      - no-new-privileges=true
    mem_limit: 384m
    pids_limit: 64
    restart: unless-stopped
    networks: [mcpnet, mcpegress]
    logging:
      driver: json-file
      options: {max-size: "50m", max-file: "3"}

  # 计算环境（计算沙箱·AI 同事写的数据分析程序只在这里跑）：可选服务（profile「compute」·默认不起）——更新器 / 装机脚本把计算镜像
  # 真载入成功后才在 .env 写 COMPOSE_PROFILES=…,compute 与 QK_COMPUTE_SOCK。隔离：没有网络（连内部网都没有）、只读根、
  # 能力只给 SETUID / SETGID（作业代理以 root 起后立刻降成 20001、用户程序再降成 20002）、不读 .env（零密钥）、
  # 只挂放套接字的小卷。作业代理跑完一个作业就退出 → restart: always 拉起新容器（每次空环境）。不在 / 起不来 → 工具不出现。
  compute:
    image: ${QK_COMPUTE_IMAGE:-lucia-compute:local-sep}   # 更新器载入后写 QK_COMPUTE_IMAGE；默认名只有身份分离版配方才打
    container_name: qk_compute
    profiles: ["compute"]
    network_mode: none
    user: "0:0"
    read_only: true
    tmpfs:
      - /work:size=512m,uid=20001,gid=20001,mode=0700
      - /tmp:size=16m,uid=20001,gid=20001,mode=0700
    shm_size: 1m
    ipc: private
    cap_drop: [ALL]
    cap_add: [SETUID, SETGID]
    security_opt:
      - no-new-privileges=true
    init: true
    ulimits:
      core: 0
      nofile: 1024
    pids_limit: 128
    mem_limit: ${COMPUTE_MEM:-2g}
    memswap_limit: ${COMPUTE_MEM:-2g}
    cpus: ${COMPUTE_CPUS:-2}
    cpu_shares: 512
    environment:
      TZ: Asia/Kuala_Lumpur
      COMPUTE_AGENT_SOCK: /run/qk/compute/agent.sock
      COMPUTE_RECYCLE: ${COMPUTE_RECYCLE:-job}
    volumes:
      - compute_sock:/run/qk/compute
    restart: always
    logging:
      driver: json-file
      options: {max-size: "20m", max-file: "3"}

# @@HOSTSYNC@@
# @@KV@@
# @@RENDER@@
volumes:
  media_spool:
  upload_vault:
  kbv_models:
  qk_import_off:
  embed_cache:
  compute_sock:    # 计算容器的套接字：内存盘、属主 20001（容器换新不残留）；只有主服务与计算容器挂
    driver: local
    driver_opts:
      type: tmpfs
      device: tmpfs
      o: "size=1m,uid=20001,gid=20001,mode=0755"
# @@KV_VOL@@

networks:
  kbnet:
    driver: bridge
    internal: true
    name: qk_kbnet
  mcpnet:
    driver: bridge
    internal: true
    name: qk_mcpnet
  mcpegress:
    driver: bridge
    name: qk_mcpegress
"""


# S-C-02 / S-B-02：六位同事容器补与内部栈同款加固（去全部 capabilities / 进程数封顶 / 只读根 + 两处 tmpfs）、运行时绝不
# 联网取模型、二审复核模型只读挂载 + 嵌入缓存卷（只读根下 fastembed 要能写它）。只增不改：旧编排没有的叠上去，有的不动；
# 片段里的 environment / volumes / tmpfs 与主编排按 compose 规则合并（同键以主编排为准、列表去重）。
AGENTS = ("orchestrator", "sales", "client", "cockpit", "concierge", "secretary", "constant")
_AGENT_HARDEN = """    cap_drop: [ALL]
    pids_limit: 1024
    read_only: true
    tmpfs:
      - /tmp
      - /app/poc_pharma/generated_outputs:uid=10001,gid=10001,mode=0770
    environment:
      HF_HUB_OFFLINE: "1"
      TRANSFORMERS_OFFLINE: "1"
      # uvicorn 并发上限（环境变量=只增不改·与客户主编排 command 里的数值一致）
      UVICORN_LIMIT_CONCURRENCY: "200"
      UVICORN_TIMEOUT_KEEP_ALIVE: "5"
      UVICORN_BACKLOG: "256"
    volumes:
      - embed_cache:/root/.cache/embed
      - kbv_models:/models:ro
"""


# 宿主脚本随版同步：升级后把这一版自带的更新器/哨兵/备份/磁盘守护等脚本写回宿主部署目录（语法先验·原子改名），旧版更新
# 器也能拿到新版更新器——以后更新器换代不用人到现场。一次性容器：只挂本部署目录、无网络、写完即退出（restart: no）。**只
# 给还不会自更新的旧更新器**（及更早·它们调本模块时一个 -e 都不传）；的更新器都带 _sync_host_scripts（升级自检通过后自
# 己写回宿主脚本·host_sync.sh 在这种宿主上本来就什么都不做），对它们片段里不再出现这个服务
# 的全栈核对只放过 kbvision，看到这个一次性容器「exited」就判升级失败回滚、每 30 分钟重下 2GB 再回滚。
_HOSTSYNC = """  hostsync:
    image: ${QK_IMAGE:-lucia-agent:local}
    container_name: qk_hostsync
    user: "0:0"
    entrypoint: ["bash", "/app/deploy_customer/host_sync.sh", "/host"]
    environment:
      TZ: Asia/Kuala_Lumpur      # 与装机包 compose 同一时区（.host_sync.log 时间与宿主对得上）
    volumes:
      - .:/host
    network_mode: none
    mem_limit: 64m
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_OVERRIDE, FOWNER]
    security_opt:
      - no-new-privileges=true
    restart: "no"
    logging:
      driver: json-file
      options: {max-size: "5m", max-file: "2"}
"""


# 有 NVIDIA 显卡的客户机：给识别容器申请显卡。**只在更新器/装机脚本在宿主上探到可用显卡时才加**（QK_HOST_GPU=1）——没卡
# 的机器加了这段会起不来。
_GPU_SNIPPET = """    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
"""


# 渲染隔离容器（专业视频）：自编 FFmpeg + 只用标准库的作业代理，替主服务跑成片里的 ffmpeg / ffprobe。可选服务（profile
# 「render」·默认不起）：更新器/装机脚本把渲染镜像真载入成功后，才在 .env 写 COMPOSE_PROFILES=render与 QK_RENDER_SOCK。
# 不在 / 起不来 / 中途断了 → 主服务自动回落自带 ffmpeg。**所有客户机都启用**（没显卡 = 渲染容器里用 CPU 编码），显卡只
# 决定额外给什么硬件：NVIDIA（QK_HOST_GPU=1·驱动能列出显卡且 docker 真能把显卡交给容器）→ 显卡申请（NVENC / NVDEC）；
# Intel 核显 / Arc、AMD（QK_RENDER_DRI=intel|amd + QK_RENDER_DRI_NODES=renderD 节点 + QK_RENDER_DRI_GIDS=节点属组）→ 只
# 把renderD* 渲染节点交给容器（不交 card* 显示节点）+ 加上节点属组（VA-API / Quick Sync）；都没有（含 Mac 的 Docker
# Desktop、Windows 的 WSL 没有 NVIDIA）→ 纯 CPU，一个设备都不给。能不能真用硬件编码仍由主服务在渲染容器里**试编 +
# ffprobe 回读**通过才算（video_encoders），不通过 = CPU。隔离：没有网络（连内部网都没有）、只读根、去全部权限、非 root、
# 不读 .env（零密钥）、只挂素材目录。显卡 / 设备申请只写在这里（装机包主编排里的 render 只有骨架）——两边都写会叠成两条
# 显卡申请。
_RENDER_HEAD = """  render:
    image: ${QK_RENDER_IMAGE:-lucia-render:none}
    container_name: qk_render
    profiles: ["render"]
    network_mode: none
    user: "10001:10001"
    read_only: true
    tmpfs: ["/tmp:size=256m,uid=10001,gid=10001,mode=0700"]
    cap_drop: [ALL]
    ulimits:
      core: 0
    security_opt:
      - no-new-privileges=true
    environment:
      TZ: Asia/Kuala_Lumpur
      NVIDIA_DRIVER_CAPABILITIES: video,compute,utility    # 要 NVENC/NVDEC 必须带 video（默认只给 compute,utility）
      RENDER_AGENT_SOCK: /var/spool/qk/content/_render/agent.sock
      RENDER_AGENT_ROOTS: /var/spool/qk/content
"""
# Windows（WSL）宿主：NVIDIA 容器工具在 WSL 下只注入 CUDA 库、不注入 NVENC/NVDEC（libnvidia-encode / libnvcuvid 在
# 宿主 /usr/lib/wsl/lib）→ 只读挂进来并加进库路径。原生 Linux 由容器工具按 video 能力注入，不挂。
_RENDER_WSL_ENV = "      LD_LIBRARY_PATH: /usr/lib/wsl/lib\n"
_RENDER_WSL_VOL = "      - /usr/lib/wsl/lib:/usr/lib/wsl/lib:ro\n"
# 素材目录（与主服务同一路径·套接字在 content/_render/ 下）。Docker ≥26 且 compose ≥2.25：只挂 media_spool 卷里的
# content/ 子目录（知识库暂存等其它内容看不到）；更早的版本不认子目录挂载（compose 2.24 及以前见到这个键整份编排
# 都校验不过）→ 退回整卷挂载，作业代理仍只认 content/ 下的路径（隔离差一点：容器能看到暂存目录）。
_RENDER_VOL_SUBPATH = """      - type: volume
        source: media_spool
        target: /var/spool/qk/content
        volume:
          subpath: content
"""
_RENDER_VOL_WHOLE = "      - media_spool:/var/spool/qk\n"
_RENDER_TAIL = """    mem_limit: ${RENDER_MEM:-4g}          # 封顶不是预占：更新器按 Docker 能用的内存写 RENDER_MEM
    restart: unless-stopped
"""
# NVIDIA：显卡申请（只在 QK_HOST_GPU=1 时给——没卡 / 没装容器工具的机器加了这段渲染容器起不来）
_RENDER_NVIDIA = """    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
"""
_RENDER_LOGGING = """    logging:
      driver: json-file
      options: {max-size: "50m", max-file: "3"}
"""
# 子目录挂载要求 content/ 先存在：一次性准备容器（同一渲染镜像·非 root·无网络·只读根）先建好再起渲染容器。
_RENDER_PREP = """    depends_on:
      renderprep: {condition: service_completed_successfully}
  renderprep:
    image: ${QK_RENDER_IMAGE:-lucia-render:none}
    container_name: qk_renderprep
    profiles: ["render"]
    user: "10001:10001"
    entrypoint: ["mkdir", "-p", "/var/spool/qk/content"]
    network_mode: none
    read_only: true
    cap_drop: [ALL]
    security_opt:
      - no-new-privileges=true
    volumes:
      - media_spool:/var/spool/qk
    mem_limit: 64m
    restart: "no"
    logging:
      driver: json-file
      options: {max-size: "5m", max-file: "2"}
"""


# 缓存库换代（Redis → Valkey）。
# 随包的 redis:7-alpine 实际是 7.4（RSALv2 / SSPLv1·不是开源许可）→ 换成 Valkey（BSD-3）。新装机的主编排直接就是 Valkey；
# 存量机器的主编排（装机时那份，更新器不改）还写着 redis:7-alpine + redis_data 卷——由这一段把 redis 服务换成 Valkey +
# 新卷valkey_data（同一个 /data 挂载点，compose 按挂载点合并 = 旧卷被换下、不是两个卷叠在一起）。**只有** 更新器在本机
# 把数据逐键搬到新卷、核对通过、.env 写了 QK_KV=valkey 之后，才会用 docker run -e QK_KV=valkey让片段带上这一段；没传（
# 旧版更新器 / 还没迁移 / 迁移没通过）= 片段里不出现 redis，主编排怎么写就怎么跑——绝不会在数据还没搬的时候把缓存库换成
# 一个空库。回滚：更新器把两对标记之间的行整段删掉（不需要再起容器生成片段）。镜像：多架构索引 digest 钉在这里；编排里
# 写标签——docker load 进来的镜像没有仓库 digest，写 digest 客户机会改去外网拉；载入后由更新器核对层摘要（见
# auto_update.sh 的 _kv_load_from）。
KV_IMAGE_PINNED = "valkey/valkey:9.1.2-alpine@sha256:48332870af354a799964c0012ae1194a0bf2bf894eb508f945810596dc2d8d11"
KV_IMAGE = KV_IMAGE_PINNED.split("@", 1)[0]
# 缓存库启动参数：与客户主编排 docker-compose.customer.yml 的 redis.command 一字不差（锁 test_v1102_doors_u1）。400mb <
# 容器 512m（AOF 重写 / 碎片留头）；volatile-lru 只淘汰带 TTL 的键，功能开关等配置键永不被淘汰。
KV_COMMAND = ["valkey-server", "--appendonly", "yes", "--maxmemory", "400mb", "--maxmemory-policy", "volatile-lru"]
_KV_COMMAND_YAML = "[" + ", ".join(f'"{a}"' for a in KV_COMMAND) + "]"
_KV = """  # >>> kv：缓存库换代（Redis → Valkey）——由更新器按 .env 的 QK_KV 生成；回滚时整段删除
  redis:
    image: ${QK_KV_IMAGE:-""" + KV_IMAGE + """}
    # 必须 valkey-server 打头：镜像入口脚本只在这时降权到 valkey 用户运行（写 redis-server 会以 root 跑）
    command: """ + _KV_COMMAND_YAML + """
    volumes:
      - valkey_data:/data
    healthcheck:
      test: ["CMD", "valkey-cli", "ping"]
  # <<< kv
"""
_KV_VOL = """  # >>> kv-vol
  valkey_data:
  # <<< kv-vol
"""



# Intel 核显 / Arc、AMD：只把宿主的 renderD* 渲染节点交给渲染容器（编码只要它；card* 是显示 / 模式设置节点·不给），并把
# 节点的属组加给容器用户（非 root 要靠属组才打得开 renderD*）。节点名与属组号由更新器在宿主上现读（各发行版不同：
# render / video）；0（root 组）一律不加。写进 YAML 的东西逐个按白名单过滤（节点只认 renderD+数字、属组只认纯数字）。
_DRI_VENDORS = ("intel", "amd")


def _dri_nodes(raw: str) -> list[str]:
    """「renderD128,renderD129」→ ["renderD128", "renderD129"]：只收 renderD + 1–4 位数字、去重、最多 8 个。"""
    import re
    out: list[str] = []
    for n in (raw or "").split(","):
        n = n.strip()
        if re.fullmatch(r"renderD\d{1,4}", n) and n not in out:
            out.append(n)
    return out[:8]


def _dri_gids(raw: str) -> list[str]:
    """「44,109」→ ["44", "109"]：只收 1–6 位纯数字、去 0、去重、最多 4 个（写进 YAML 的东西一个非数字都不放）。"""
    out: list[str] = []
    for g in (raw or "").split(","):
        g = g.strip()
        if g.isdigit() and 1 <= len(g) <= 6 and int(g) > 0 and g not in out:
            out.append(g)
    return out[:4]


def _render_dri(vendor: str, nodes: list[str], gids: list[str]) -> str:
    if vendor not in _DRI_VENDORS or not nodes:
        return ""
    out = "    devices:\n" + "".join(f"      - /dev/dri/{n}:/dev/dri/{n}\n" for n in nodes)
    if gids:
        out += "    group_add: [" + ", ".join(f'"{g}"' for g in gids) + "]\n"
    return out


def render_service(*, wsl: bool = False, subpath: bool = False, gpu: bool = False, dri: str = "",
                   dri_nodes: list[str] | None = None, dri_gids: list[str] | None = None) -> str:
    """渲染容器的编排片段（缩进在 services: 之下）。wsl=宿主是 WSL；subpath=Docker 与 compose 都支持卷子目录挂载；
    gpu=给 NVIDIA 显卡申请；dri=intel|amd 时把这些 renderD 节点交给容器（VA-API / Quick Sync）；都没有 = 纯 CPU。"""
    vols = (_RENDER_VOL_SUBPATH if subpath else _RENDER_VOL_WHOLE) + (_RENDER_WSL_VOL if wsl else "")
    return (_RENDER_HEAD + (_RENDER_WSL_ENV if wsl else "") + "    volumes:\n" + vols + _RENDER_TAIL
            + _render_dri(dri, list(dri_nodes or []), list(dri_gids or [])) + (_RENDER_NVIDIA if gpu else "")
            + _RENDER_LOGGING + (_RENDER_PREP if subpath else ""))


def _flag(name: str) -> bool:
    import os
    return (os.getenv(name, "") or "").strip() == "1"


def _kv_flag() -> bool:
    return _env("QK_KV").lower() == "valkey"


def _env(name: str) -> str:
    import os
    return (os.getenv(name, "") or "").strip()


def _hostsync_default() -> bool:
    """没显式指定时要不要带 hostsync 一次性容器：看调用方是谁。QK_HOSTSYNC=1/0 显式指定最优先；否则看有没有传 QK_HOST_GPU——**
    一个 -e 都不传的只有 及更早的更新器**，它们没有_sync_host_scripts、只能靠 hostsync 拿到新更新器；的更新器（含装机
    脚本）都传 QK_HOST_GPU 且都会自己写回宿主脚本，给它们 hostsync 只有坏处（把它的「exited」当升级失败→回滚循环）。"""
    import os
    hs = (os.getenv("QK_HOSTSYNC") or "").strip()
    if hs in ("0", "1"):
        return hs == "1"
    return os.getenv("QK_HOST_GPU") is None


def compose_override(gpu: bool | None = None, *, wsl: bool | None = None, subpath: bool | None = None,
                     dri: str | None = None, dri_nodes: list[str] | None = None,
                     dri_gids: list[str] | None = None, kv: bool | None = None,
                     hostsync: bool | None = None) -> str:
    """本版建议叠加的 compose 覆盖片段（YAML 文本）。没有要求就返回空串。gpu / wsl / subpath / dri / kv = None → 看环境变量
    QK_HOST_GPU / QK_HOST_WSL / QK_RENDER_SUBPATH / QK_RENDER_DRI（+ QK_RENDER_DRI_NODES / QK_RENDER_DRI_GIDS）/ QK_KV
    ——更新器在宿主上探测 / 读 .env 后用 docker run -e 传进来。**没传 = 最保守的写法**：旧版更新器只会传 QK_HOST_GPU（
    以及 版的 WSL / 子目录两项），这时渲染容器按整卷挂载、不挂 WSL 库、不给 /dev/dri（任何 compose版本都校验得过；没显
    卡时也不带显卡申请），缓存库一段不出现（主编排是什么就跑什么）；下一轮新更新器按本机实际情况重新生成。hostsync =
    None → 见 _hostsync_default：只给连 QK_HOST_GPU 都不传的 旧更新器（QK_HOSTSYNC=1/0 可显式指定）。"""
    if hostsync is None:
        hostsync = _hostsync_default()
    if gpu is None:
        gpu = _flag("QK_HOST_GPU")
    if wsl is None:
        wsl = _flag("QK_HOST_WSL")
    if subpath is None:
        subpath = _flag("QK_RENDER_SUBPATH")
    if dri is None:
        dri = _env("QK_RENDER_DRI").lower()
    dri_nodes = _dri_nodes(_env("QK_RENDER_DRI_NODES") if dri_nodes is None else ",".join(dri_nodes))
    dri_gids = _dri_gids(_env("QK_RENDER_DRI_GIDS") if dri_gids is None else ",".join(dri_gids))
    if kv is None:
        kv = _kv_flag()
    out = _OVERRIDE.replace("# @@RENDER@@\n", render_service(wsl=wsl, subpath=subpath, gpu=gpu, dri=dri,
                                                              dri_nodes=dri_nodes, dri_gids=dri_gids), 1)
    for name in AGENTS:
        out = out.replace(f"# @@AGENT:{name}@@\n", _AGENT_HARDEN, 1)
    out = out.replace("# @@HOSTSYNC@@\n", _HOSTSYNC if hostsync else "", 1)
    out = out.replace("# @@KV@@\n", _KV if kv else "", 1).replace("# @@KV_VOL@@\n", _KV_VOL if kv else "", 1)
    if not gpu:
        return out
    marker = "    restart: unless-stopped\n    networks: [kbnet]\n"
    return out.replace(marker, marker + _GPU_SNIPPET, 1)


if __name__ == "__main__":       # 更新器用：docker run --rm <image> python -m ... 取内容
    print(compose_override(), end="")
