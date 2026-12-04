#!/usr/bin/env bash
# Refreshes PhishCatch's local warning lists inside the running backend container, run by cron:
#
#   update-feeds.sh certpl   every 5 minutes (# ALLSAFE_FEED_CERTPL)
#   update-feeds.sh sgb      every hour      (# ALLSAFE_FEED_SGB)
#
# certpl: CERT Polska domain list  -> /app/data/phishing-feed.json (PHISHING_FEED_PATH default)
# sgb:    T.C. Siber Guvenlik Baskanligi (formerly USOM) list -> /app/data/sgb-feed.json
#         (read only when providers.env sets SGB_FEED_PATH=/app/data/sgb-feed.json)
#
# The updater keeps only SHA-256 hashes and replaces the snapshot atomically; a failed run leaves
# the previous snapshot in place. A stale snapshot makes PhishCatch report the list as unavailable
# (never "clean"), so a provider that keeps failing sends one notification, and one more when it
# recovers.
set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
STACKS=${ALLSAFE_STACKS_DIR:-$HOME/stacks}
TIMEOUT=${FEED_UPDATE_TIMEOUT:-90}
NOTIFY_AFTER=${FEED_NOTIFY_AFTER:-3}
mkdir -p "$STACKS/.cache"

provider=${1:-}
case $provider in
  certpl) output=/app/data/phishing-feed.json; label="CERT Polska" ;;
  sgb) output=/app/data/sgb-feed.json; label="SGB (USOM)" ;;
  *)
    echo "usage: $0 certpl|sgb" >&2
    exit 2
    ;;
esac

STATE="$STACKS/.cache/feed-$provider.state"
LOG="$STACKS/.cache/feed-$provider.log"

container=$(docker ps -q \
  --filter label=com.docker.compose.project=phishcatch \
  --filter label=com.docker.compose.service=backend 2>/dev/null | head -n 1)

status=0
if [[ -z $container ]]; then
  message="PhishCatch backend container is not running"
  status=1
else
  # The updater prints counts only, never URLs or keys.
  output_text=$(timeout "$TIMEOUT" docker exec "$container" \
    python -m app.services.feed_update --download --provider "$provider" --output "$output" 2>&1)
  status=$?
  message=$(printf '%s\n' "$output_text" | tail -n 1)
  ((status == 124)) && message="timed out after ${TIMEOUT}s"
fi

printf '%s %s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$([[ $status == 0 ]] && echo ok || echo fail)" \
  "$message" >>"$LOG"
# Keep the log short: it is a troubleshooting aid, not an archive.
tail -n 500 "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"

failures=$(cat "$STATE" 2>/dev/null || echo 0)
[[ $failures =~ ^[0-9]+$ ]] || failures=0
if ((status == 0)); then
  if ((failures >= NOTIFY_AFTER)); then
    bash "$HERE/notify.sh" "$label listesi yeniden güncel" "$message" default
  fi
  echo 0 >"$STATE"
else
  failures=$((failures + 1))
  echo "$failures" >"$STATE"
  if ((failures == NOTIFY_AFTER)); then
    bash "$HERE/notify.sh" "$label listesi güncellenemiyor" \
      "$failures denemedir başarısız: $message. PhishCatch bu listeyi süresi dolunca kullanılamaz sayar." high
  fi
fi
exit "$status"
