#!/usr/bin/env bash
# 磁盘守护。
#
# 开发机连续 docker build 多模态镜像（单镜像 ~20GB）+ 构建缓存只增不清 → / 写满 →WSL 崩溃、后台任务全断。原来哨兵/客户
# 机都没有任何磁盘检查。
#
# 分级（按 / 使用率；可用 DISK_GUARD_PCT 覆盖以便测试）：
#   <75%  无动作
#   ≥75%  记日志 + 每天一条提醒
#   ≥80%  一级清理：构建缓存里 72 小时前的、悬空镜像（无标签的中间产物）、哨兵自身超大日志压缩归档（不删内容）
#   ≥88%  二级清理：全部构建缓存 + 旧发版镜像（lucia-agent/lucia-agent 只留最新两个版本·在用的绝不删）+ 告警
#   ≥93%  红色告警 + 写 $STATE_DIR/disk_critical 标记（构建/发版脚本调 `disk_guard.sh --preflight` 会拒绝开工）
# 另查 Windows 宿主盘（/mnt/c·WSL 虚拟盘只涨不缩）≥90% 告警。
#
# 前提=不丢任何数据。只清「随时能重新生成」的东西：构建缓存、无标签中间镜像、已发出且有更新的旧发版镜像（发版产物另存在
#    updates/）；日志只压缩不删。绝不碰：数据卷（数据库/Redis/媒体）、updates/ 发版产物、备份目录、仓库、正在被容器使用
#    的镜像、~/lucia_work 等工作数据（只在告警里列出最大的目录，让人决定）。
#
# 用法：
#   bash scripts/disk_guard.sh              # 巡检一次（哨兵每 10 分钟调一次）
#   bash scripts/disk_guard.sh --dry-run    # 只打印会做什么
#   bash scripts/disk_guard.sh --preflight 60   # 构建前自检：剩余 < 60GB 或处于红色 → 退出码 1
set -u

STATE_DIR="${WATCHDOG_STATE_DIR:-$HOME/.pharma_watchdog}"
mkdir -p "$STATE_DIR"
DRY=0
MODE="check"
NEED_GB=0
case "${1:-}" in
    --dry-run) DRY=1 ;;
    --preflight) MODE="preflight"; NEED_GB="${2:-40}" ;;
esac

_log() { echo "[disk_guard $(date '+%F %T')] $*"; }
_run() { if [ "$DRY" = 1 ]; then _log "DRY: $*"; else _log "RUN: $*"; eval "$@" >/dev/null 2>&1 || true; fi; }
_pct() { df -P "${1:-/}" 2>/dev/null | awk 'NR==2{gsub("%","",$5); print $5+0}'; }
_free_gb() { df -P -BG "${1:-/}" 2>/dev/null | awk 'NR==2{gsub("G","",$4); print $4+0}'; }

# notify / alert_throttled：被 watchdog.sh source 时复用它的飞书通道；单独跑时只写日志
if ! declare -F alert_throttled >/dev/null 2>&1; then
    alert_throttled() { _log "ALERT[$1]: $2"; }
fi

PCT="${DISK_GUARD_PCT:-$(_pct /)}"
FREE="$(_free_gb /)"
CRIT_FLAG="$STATE_DIR/disk_critical"
# Windows 宿主盘（WSL 虚拟磁盘文件放在 C 盘·只涨不缩）： Linux 才用 73% 而 C 盘已 100%——只看 / 会漏
HOST_PCT=""; HOST_FREE=""
if [ -n "${DISK_GUARD_HOST_PCT:-}" ] || [ -d /mnt/c ]; then
    HOST_PCT="${DISK_GUARD_HOST_PCT:-$(_pct /mnt/c)}"
    HOST_FREE="${DISK_GUARD_HOST_FREE_GB:-$(_free_gb /mnt/c)}"
fi
HOST_MIN_GB="${DISK_GUARD_HOST_MIN_GB:-25}"   # 构建一次可能让虚拟盘再涨十几 GB；C 盘剩不到这个数就别开工

if [ "$MODE" = "preflight" ]; then
    if [ -f "$CRIT_FLAG" ] || [ "${FREE:-0}" -lt "$NEED_GB" ]; then
        echo "❌ 磁盘不够：剩余 ${FREE}GB（需要 ≥${NEED_GB}GB）·使用率 ${PCT}%。先清理再构建（bash scripts/disk_guard.sh 会做安全清理）。" >&2
        exit 1
    fi
    if [ -n "$HOST_FREE" ] && [ "${HOST_FREE:-0}" -lt "$HOST_MIN_GB" ]; then
        echo "❌ Windows C 盘只剩 ${HOST_FREE}GB（需要 ≥${HOST_MIN_GB}GB）：WSL 虚拟盘写不进去会整套崩。先把虚拟盘空间还给 Windows（开稀疏+fstrim 或压缩虚拟盘）再构建。" >&2
        exit 1
    fi
    exit 0
fi

_biggest() { # 列出用户目录里最大的几个（只报告，不删）
    du -xsh "$HOME"/* "$HOME"/.cache/* 2>/dev/null | sort -rh | head -5 | awk '{printf "%s %s；", $1, $2}'
}

_in_use_images() { docker ps -a --format '{{.Image}}' 2>/dev/null | sort -u; }

_prune_old_release_images() { # 发版镜像只留最新两个版本；容器在用的跳过
    local inuse; inuse="$(_in_use_images)"
    for repo in lucia-agent lucia-agent lucia-base lucia-base; do
        docker images "$repo" --format '{{.Tag}}' 2>/dev/null | grep -E '^[0-9]+\.[0-9]+\.[0-9]+' \
            | sed -E 's/-(amd64|arm64)$//' | sort -u -V | head -n -2 | while read -r ver; do
            for t in "$ver" "$ver-amd64" "$ver-arm64"; do
                if docker image inspect "$repo:$t" >/dev/null 2>&1 && ! grep -qx "$repo:$t" <<<"$inuse"; then
                    _run "docker rmi $repo:$t"
                fi
            done
        done
    done
}

_prune_old_local_stack_images() { # 本机栈每次重建留一份「提交号」标签的完整镜像（攒到 14 份×21GB 把 C 盘写满）
    # 只留 latest / prev 与最近两份提交号标签；与 latest/prev/在用容器同一镜像的一律不碰（只删标签也不做）
    local inuse_ids; inuse_ids="$(docker ps -a -q 2>/dev/null | xargs -r docker inspect -f '{{.Image}}' 2>/dev/null | sort -u)"
    for repo in lucia-pharma_orchestrator lucia-pharma_kbvision; do
        local keep_ids; keep_ids="$(for t in latest prev; do docker image inspect -f '{{.Id}}' "$repo:$t" 2>/dev/null; done)"
        docker images "$repo" --format '{{.CreatedAt}}|{{.Tag}}' 2>/dev/null \
            | awk -F'|' '$2 != "latest" && $2 != "prev" && $2 != "<none>"' | sort -r | sed -n '3,$p' | cut -d'|' -f2 \
            | while read -r t; do
                local id; id="$(docker image inspect -f '{{.Id}}' "$repo:$t" 2>/dev/null)" || continue
                if grep -qxF "$id" <<<"$inuse_ids"$'\n'"$keep_ids"; then continue; fi
                _run "docker rmi $repo:$t"
            done
    done
}

_level1() {
    _run "docker builder prune -f --filter until=72h"
    _run "docker image prune -f"
    # 哨兵自己的日志超 50MB → 整份压缩归档（.日期.gz·压缩比约 1/10）后清空原文件：一行不丢
    for f in "$STATE_DIR"/*.log "$HOME"/pharma_backups/*.log; do
        [ -f "$f" ] || continue
        if [ "$(stat -c %s "$f" 2>/dev/null || echo 0)" -gt 52428800 ]; then
            _run "gzip -c '$f' > '$f.$(date +%Y%m%d%H%M).gz' && : > '$f'"
        fi
    done
}

_level2() {
    _run "docker builder prune -f"
    _prune_old_release_images
    _prune_old_local_stack_images
}

_log "使用率 ${PCT}% · 剩余 ${FREE}GB"
if [ "$PCT" -ge 93 ]; then
    _level1; _level2
    [ "$DRY" = 1 ] || touch "$CRIT_FLAG"
    alert_throttled disk "🚨 运维哨兵：系统盘已用 ${PCT}%（剩 ${FREE}GB），已做安全清理但仍很满，构建与发版已暂停。最大的目录：$(_biggest)请人工确认可删的数据。" 1800
elif [ "$PCT" -ge 88 ]; then
    _level1; _level2
    alert_throttled disk "⚠ 运维哨兵：系统盘已用 ${PCT}%（剩 ${FREE}GB），已自动清理构建缓存和旧版本镜像。最大的目录：$(_biggest)" 3600
elif [ "$PCT" -ge 80 ]; then
    _level1
    alert_throttled disk "ℹ 运维哨兵：系统盘已用 ${PCT}%，已自动清理过期构建缓存。" 21600
elif [ "$PCT" -ge 75 ]; then
    alert_throttled disk "ℹ 运维哨兵：系统盘已用 ${PCT}%（剩 ${FREE}GB），还在安全范围，注意别再堆大文件。" 86400
fi
# 回到 88% 以下才解除红色标记（留缓冲，避免在线边反复开关）
if [ "$PCT" -lt 88 ] && [ -f "$CRIT_FLAG" ] && [ "$DRY" = 0 ]; then rm -f "$CRIT_FLAG"; fi

# Windows 宿主盘：WSL 虚拟磁盘文件只涨不缩，宿主满了 WSL 也会挂。Linux 才 73% 而 C 盘已 100%（虚拟盘 781G）——原来这里只
# 告警不清理。现在 C 盘吃紧也做同样的安全清理：腾出的块留在虚拟盘里可被后续写入复用（少涨或不涨）；真要还给 Windows 得
# 开稀疏盘+fstrim 或停机压缩（人来做）。
if [ -n "$HOST_PCT" ]; then
    if [ "$HOST_PCT" -ge 95 ]; then
        _level1; _level2
        alert_throttled disk_host "🚨 运维哨兵：Windows C 盘已用 ${HOST_PCT}%（剩 ${HOST_FREE}GB），已做安全清理，构建与发版会被拦。虚拟盘只涨不缩：要把空间还给 Windows，需在 Windows 管理员 PowerShell 执行 wsl --shutdown 与 wsl --manage Ubuntu --set-sparse true，回来后 sudo fstrim -v /。" 3600
    elif [ "$HOST_PCT" -ge 90 ]; then
        _level1
        alert_throttled disk_host "⚠ 运维哨兵：Windows C 盘已用 ${HOST_PCT}%（剩 ${HOST_FREE}GB），已清理过期构建缓存。WSL 虚拟盘只会变大不会自动缩小，C 盘满了整套系统会停。" 21600
    fi
fi
exit 0
