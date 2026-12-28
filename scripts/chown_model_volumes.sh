#!/usr/bin/env bash
# 非 root 加固配套：把已存在的模型缓存卷(默认 root 属主)迁移给非 root 用户 uid 10001。
#
# 何时用：在【已经跑过 root 版本、卷里已有模型】的机器上，首次切到非 root 镜像前跑一次。
# 全新部署不需要——Dockerfile 预建的 app 属主目录会让空卷自动继承(见 Dockerfile 注释)。
#
# 幂等：可重复跑。卷名按 compose 项目前缀(默认 lucia)。
set -euo pipefail
PREFIX="${VOL_PREFIX:-lucia}"
UID_GID="${APP_UID:-10001}:${APP_GID:-10001}"
for v in embed_cache whisper_cache; do
  vol="${PREFIX}_${v}"
  if docker volume inspect "$vol" >/dev/null 2>&1; then
    echo "chown $vol -> $UID_GID …"
    docker run --rm -v "${vol}:/c" alpine chown -R "$UID_GID" /c
    echo "  ✅ $vol 已迁移"
  else
    echo "  (跳过 $vol：卷不存在)"
  fi
done
echo "完成。可重建非 root 镜像并重启（bash rebuild_agents.sh）。"

# 大文件上传暂存卷：容器以 uid 10001 跑，卷若是 root 属主则写不进去，表现为「每次传音视频都失败」。已存在的旧卷需要跑一
# 次这个。
#
# ⚠ 这里原来写成 `… 2>/dev/null || … || true` 后面无条件 `echo "已迁"`——**和害我给出假证据的
# 那条命令是同一个毛病**：吞掉错误 + 兜底 true + 照样报成功。验证类命令一律不吞 stderr，
# 做没做成必须体现在退出码上。
# 卷名前缀随客户机的目录名走（compose 项目名），写死我们开发机的名字 = 上门时永远"卷不存在"。
# 所以按后缀真查一遍 docker 里实际存在的卷。
_SPOOLS="$(docker volume ls --format '{{.Name}}' | grep -E '(^|_)media_spool$' || true)"
_spool_done=0
for vol in $_SPOOLS "${PREFIX}_media_spool" media_spool; do
  if docker volume inspect "$vol" >/dev/null 2>&1; then
    echo "chown $vol -> $UID_GID …"
    docker run --rm -v "${vol}:/v" alpine chown -R "$UID_GID" /v   # 出错就让它抛出来
    echo "  ✅ $vol 已迁移"
    _spool_done=1
  fi
done
if [ "$_spool_done" = 0 ]; then
  echo "  (跳过 media_spool：卷不存在——全新部署会自动继承镜像里的 app 属主，无需迁移)"
fi
