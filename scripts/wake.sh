#!/usr/bin/env bash
# 叫醒那台电脑（Linux / macOS / 路由器上跑都行）
#
#   ESP=192.168.1.60 TOKEN=change-me ./scripts/wake.sh
#   ESP=192.168.1.60 TOKEN=change-me AFTER=60 ./scripts/wake.sh    # 60 秒后再按
set -u
ESP="${ESP:?用法: ESP=192.168.1.60 TOKEN=xxx $0}"
TOKEN="${TOKEN:?还缺 TOKEN}"
AFTER="${AFTER:-0}"

if [ "$AFTER" -gt 0 ]; then
  URL="http://$ESP/wakeafter?sec=$AFTER&token=$TOKEN"
else
  URL="http://$ESP/wake?token=$TOKEN"
fi

if command -v curl >/dev/null 2>&1; then
  curl -sS --max-time 10 "$URL" || {
    echo "连不上 $ESP，先试 curl http://$ESP/status （这个不要 token）" >&2; exit 1; }
else
  wget -q -T 10 -O - "$URL" || exit 1
fi
