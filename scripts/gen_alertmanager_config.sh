#!/usr/bin/env bash
# 从模板 + .env 生成 Alertmanager 真配置。
# 为什么：真 ALERT_BRIDGE_TOKEN 不入库（哪怕私库也不进 git 历史）；Alertmanager 原生不支持 env 替换。
# 用法：bash scripts/gen_alertmanager_config.sh
#       然后 docker compose -f docker-compose.monitoring.yml restart alertmanager
set -euo pipefail
cd "$(dirname "$0")/.."

TMPL=monitoring/alertmanager/alertmanager.yml.tmpl
OUT=monitoring/alertmanager/alertmanager.yml

TOKEN=$(grep -E "^ALERT_BRIDGE_TOKEN=" .env | cut -d= -f2- || true)
if [ -z "${TOKEN}" ]; then
  echo "❌ .env 缺 ALERT_BRIDGE_TOKEN（生成一个：openssl rand -hex 16）" >&2
  exit 1
fi

sed "s/REPLACE_WITH_ALERT_BRIDGE_TOKEN/${TOKEN}/g" "$TMPL" > "$OUT"
# 644：alertmanager 容器内以 nobody 读挂载卷，600 会 permission denied；token 低价值（仅防刷群）可接受
chmod 644 "$OUT"
echo "✅ 已生成 $OUT（token: ${TOKEN:0:4}…，文件已 gitignore 不入库）"
