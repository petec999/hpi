#!/usr/bin/env bash
# Internal entry points for the transient request and the single shared update service.
set -euo pipefail
umask 077
mode=${1:-}
ref=${2:-}
[[ "$ref" =~ ^[0-9a-f]{40}$ ]] || exit 2
stage=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
[[ "$stage" == /tmp/haier-adaptive-preview.???????? ]] || exit 2
worker=haierpi-adaptive-update.service
log=${3:?missing request log}

if [[ "$mode" == "submit" ]]; then
  trap 'rm -rf -- "$stage"' EXIT
  request="haierpi-adaptive-request-$ref.service"
  # Record earlier requests while other new submitters wait. Older request units
  # use Type=simple, so systemd After= alone would not wait for their completion.
  exec 9>"$(dirname -- "$log")/haierpi-adaptive-submit.lock"
  flock -x 9
  units=$(LC_ALL=C systemctl list-units --plain --no-legend --no-pager --full \
      --state=activating,active,reloading,deactivating 'haierpi-adaptive-request-*.service')
  earlier=()
  while read -r name _; do
    if [[ "$name" != "$request" && "$name" =~ ^haierpi-adaptive-request-[0-9a-f]{40}\.service$ ]]; then
      earlier+=("$name")
    fi
  done <<< "$units"
  if result=$(LC_ALL=C systemd-run --unit="$request" --collect \
      /bin/bash "$stage/tools/queue-adaptive-preview.sh" wait "$ref" "$log" "${earlier[@]}" 2>&1); then
    trap - EXIT  # The request now owns the staged sources.
    echo "Przyjęto aktualizację. Możesz zamknąć terminal."
  elif [[ "$result" == *"Unit $request already exists"* ]] &&
      systemctl is-active --quiet "$request"; then
    echo "Ta wersja już jest w kolejce lub w trakcie instalacji."
  else
    echo "$result" >&2
    exit 1
  fi
  echo "Dziennik instalacji: $log"
  exit 0
fi

if [[ "$mode" == "apply" ]]; then
  touch "$stage/.worker-started"
  trap 'rm -rf -- "$stage"' EXIT
  exec >> "$log" 2>&1
  python3 -u "$stage/tools/install-adaptive-preview.py" --apply-when-idle
  /opt/haier/env/bin/python "$stage/tools/haierpi-backup.py" --setup
  exit 0
fi
[[ "$mode" == "wait" ]] || exit 2
# The worker takes ownership once it starts. It may outlive the request process.
trap 'if [[ ! -e "$stage/.worker-started" ]]; then rm -rf -- "$stage"; fi' EXIT
: > "$log"
exec >> "$log" 2>&1
echo "Przyjęto wersję $ref."
shift 3
for earlier in "$@"; do
  echo "Oczekuję na wcześniej przyjęte zadanie $earlier."
  while true; do
    state=$(systemctl show -p ActiveState --value "$earlier") || {
      # Some systemd versions return a nonzero status for an already collected unit.
      if [[ "$(systemctl show -p LoadState --value "$earlier" || true)" == "not-found" ]]; then break; fi
      exit 1
    }
    case "$state" in
      inactive|failed) break ;;
      activating|active|reloading|deactivating) sleep 15 ;;
      *) echo "Nieznany stan wcześniejszej aktualizacji: $state" >&2; exit 1 ;;
    esac
  done
done
waiting=false
while true; do
  # Claim the same unit name as older installers. Checking is-active first would race.
  if result=$(LC_ALL=C systemd-run --unit="$worker" --collect --wait \
      /bin/bash "$stage/tools/queue-adaptive-preview.sh" apply "$ref" "$log" 2>&1); then
    echo "Zakończono aktualizację."
    exit 0
  else
    status=$?
  fi
  if [[ "$result" != *"Unit $worker already exists"* || -e "$stage/.worker-started" || ! -d "$stage" ]]; then
    echo "$result" >&2
    exit "$status"
  fi
  if properties=$(systemctl show "$worker" -p LoadState -p Transient -p ActiveState); then
    if grep -qx 'LoadState=loaded' <<< "$properties" && grep -qx 'Transient=no' <<< "$properties"; then
      echo "Nazwa $worker należy do stałej usługi. Sprawdź systemctl status $worker." >&2
      exit 1
    fi
    if grep -qx 'Transient=yes' <<< "$properties" && grep -qx 'ActiveState=failed' <<< "$properties"; then
      # Release a retained failed transient unit. A running update is never stopped.
      systemctl reset-failed "$worker" || true  # May have been collected in the meantime.
    fi
  fi
  if [[ "$waiting" == false ]]; then
    echo "Trwa wcześniejsza aktualizacja. Oczekuję na zwolnienie kolejki."
    waiting=true
  fi
  sleep 15
done
