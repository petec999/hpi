#!/usr/bin/env bash
# Experimental integrated preview for an existing 1.4.5 Stable installation.
# Usage: bash install-adaptive-preview.sh <immutable commit SHA> [--apply|--apply-when-idle|--queue-when-idle|--apply-confirmed-idle]
set -Eeuo pipefail
umask 077
REF="${1:-}"
MODE="${2:---dry-run}"
[[ "$REF" =~ ^[0-9a-f]{40}$ ]] || { echo "Pass a pinned 40-character Git commit." >&2; exit 2; }
[[ "$MODE" == "--dry-run" || "$MODE" == "--apply" || "$MODE" == "--apply-when-idle" || "$MODE" == "--queue-when-idle" || "$MODE" == "--apply-confirmed-idle" ]] || { echo "Unknown option" >&2; exit 2; }
[[ $# -le 2 ]] || exit 2
if [[ "$MODE" != "--dry-run" && $EUID != 0 ]]; then
  echo "Run as root." >&2
  exit 1
fi
STAGE="$(mktemp -d /tmp/haier-adaptive-preview.XXXXXXXX)"
trap 'rm -rf -- "$STAGE"' EXIT
BASE="https://raw.githubusercontent.com/petec999/hpi/$REF"
FILES=(
  adaptive/regulator.py adaptive/live_runtime.py adaptive/diagnostic_advisors.py adaptive/energy.py adaptive/curve_advisor.py adaptive/curve_comparison.py adaptive/curve_archive.py
  patches/stable-gpio.py patches/stable-mqtt.py
  tools/install-mqtt-watchdog.py tools/install-1454-core.py
  tools/install-web-ui-v2.py tools/patch-adaptive-preview.py
  tools/patch-core-resources.py tools/patch-serial-charts.py tools/patch-local-auth.py tools/patch-energy.py tools/patch-backup.py tools/haierpi-backup.py tools/install-adaptive-preview.py
)
if [[ "$MODE" == "--queue-when-idle" ]]; then
  FILES+=(tools/queue-adaptive-preview.sh)
fi
for path in "${FILES[@]}"; do
  mkdir -p "$STAGE/$(dirname "$path")"
  curl -fLSs --retry 3 "$BASE/$path" -o "$STAGE/$path"
done
if [[ "$MODE" == "--queue-when-idle" ]]; then
  log="/run/haierpi-adaptive-request-$REF.log"
  exec /bin/bash "$STAGE/tools/queue-adaptive-preview.sh" submit "$REF" "$log"
elif [[ "$MODE" != "--dry-run" ]]; then
  python3 "$STAGE/tools/install-adaptive-preview.py" "$MODE"
  /opt/haier/env/bin/python "$STAGE/tools/haierpi-backup.py" --setup
else
  python3 "$STAGE/tools/install-adaptive-preview.py"
fi
