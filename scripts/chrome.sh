#!/usr/bin/env bash
# Start the automation Chrome on macOS without a window, so it never takes the
# focus. Run `scripts/chrome.sh window` to see it, for example to sign in.
# Both modes share one profile, so sign-ins and extensions are kept.
set -euo pipefail
PORT="${CHROME_PORT:-9223}"
PROFILE="${CHROME_PROFILE:-$HOME/.agentic-job-applier/chrome-profile}"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

if pkill -TERM -f -- "--user-data-dir=$PROFILE"; then
  for _ in {1..40}; do pgrep -f -- "--user-data-dir=$PROFILE" >/dev/null || break; sleep 0.5; done
fi
ARGS=(--remote-debugging-port="$PORT" --user-data-dir="$PROFILE" --no-first-run --no-default-browser-check)
[ "${1:-}" = window ] || ARGS+=(--headless=new --window-size=1920,1080)
nohup "$CHROME" "${ARGS[@]}" >/dev/null 2>&1 &
for _ in {1..40}; do curl -sf "http://localhost:$PORT/json/version" >/dev/null && { echo "Chrome is ready on port $PORT"; exit 0; }; sleep 0.5; done
echo "Chrome did not start on port $PORT" >&2
exit 1
