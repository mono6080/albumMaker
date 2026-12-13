#!/usr/bin/env bash
# 每日名冊同步：在正式主機上由 root 的 cron 執行（安裝方式見 docs/dev/deployment.md）。
#
# 行政系統產生一致性快照 → 串流進相本容器 → 只自動加入新生 → 刪掉兩邊的快照。
# 快照含全校孩子的資料，所以不落地到主機，且不論成敗都要清掉。
set -euo pipefail

UPSTREAM_CONTAINER="${UPSTREAM_CONTAINER:-production_websystem_web}"
ALBUM_CONTAINER="${ALBUM_CONTAINER:-albummakercompose-app-1}"
SNAPSHOT=/tmp/album_roster_sync_snapshot.db

cleanup() {
  for container in "$UPSTREAM_CONTAINER" "$ALBUM_CONTAINER"; do
    docker exec "$container" rm -f "$SNAPSHOT" "$SNAPSHOT-wal" "$SNAPSHOT-shm" || true
  done
}

# 前一次還沒跑完就不要疊上去
exec 9>/var/lock/album_roster_sync.lock
flock -n 9 || { echo "前一次同步仍在執行，略過"; exit 1; }
trap cleanup EXIT

echo "=== $(TZ=Asia/Taipei date '+%F %T') 開始名冊同步"

# 用 backup API 而不是直接複製檔案：上游是 WAL 模式，直接讀原檔會跟正式流量搶鎖
docker exec "$UPSTREAM_CONTAINER" python -c "
import os, sqlite3
os.umask(0o077)
source = sqlite3.connect('file:/webSystem/db.sqlite3?mode=ro', uri=True)
target = sqlite3.connect('$SNAPSHOT')
source.backup(target)
target.close()
source.close()
"
docker exec "$UPSTREAM_CONTAINER" cat "$SNAPSHOT" \
  | docker exec -i "$ALBUM_CONTAINER" sh -c "umask 077 && cat > '$SNAPSHOT'"

# 容器時區是 UTC，凌晨跑的時候「今天」還停在前一天，基準日要用台北時間指定
docker exec "$ALBUM_CONTAINER" python /app/scripts/sync_websystem_roster.py \
  --upstream "$SNAPSHOT" --db /app/db/album_maker.db \
  --as-of "$(TZ=Asia/Taipei date +%F)" \
  --apply --new-children-only --write-report
