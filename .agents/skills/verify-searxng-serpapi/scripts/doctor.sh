#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: doctor.sh <run-id>" >&2
  exit 2
fi

RUN_ID="$1"
ENV_FILE="/tmp/verify-searxng-serpapi-${RUN_ID}/run.env"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "FAIL: run metadata not found at ${ENV_FILE}" >&2
  exit 1
fi

# shellcheck source=/dev/null
source "${ENV_FILE}"

FAILURES=0

check() {
  local label="$1"
  shift
  if "$@"; then
    echo "PASS: ${label}"
  else
    echo "FAIL: ${label}" >&2
    FAILURES=$((FAILURES + 1))
  fi
}

check_app_running() {
  [[ "$(docker inspect -f '{{.State.Running}}' "${APP_CONTAINER}" 2>/dev/null || echo false)" == "true" ]]
}

check_healthz() {
  local body
  body="$(curl -fsS "${BASE_URL}/healthz" 2>/dev/null || true)"
  [[ "${body}" == "OK" ]]
}

check_plugin_config() {
  curl -fsS "${BASE_URL}/config" 2>/dev/null | python3 -c '
import json, sys
data = json.load(sys.stdin)
plugins = {p.get("name"): p.get("enabled") for p in data.get("plugins", [])}
sys.exit(0 if plugins.get("serpapi") is True else 1)
'
}

check_app_logs_clean() {
  local logs
  logs="$(docker logs "${APP_CONTAINER}" 2>&1 || true)"
  if printf '%s\n' "${logs}" | grep -qE "SerpAPI plugin disabled|ModuleNotFoundError: No module named 'searxng_serpapi'"; then
    return 1
  fi
  return 0
}

echo "Doctor check for RUN_ID=${RUN_ID} (${BASE_URL})"
echo "Image digest: ${IMAGE_DIGEST}"

check "app container running (${APP_CONTAINER})" check_app_running
check "GET ${BASE_URL}/healthz returns OK" check_healthz
check "GET ${BASE_URL}/config reports serpapi enabled=true" check_plugin_config
check "app container logs have no plugin startup errors" check_app_logs_clean

if [[ "${FAILURES}" -gt 0 ]]; then
  exit 1
fi
