#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: cleanup.sh <run-id>" >&2
  exit 2
fi

RUN_ID="$1"
SCRATCH_DIR="/tmp/verify-searxng-serpapi-${RUN_ID}"
ENV_FILE="${SCRATCH_DIR}/run.env"

APP_CONTAINER="verify-sxng-app-${RUN_ID}"
ARTIFACTS_DIR=""

if [[ -f "${ENV_FILE}" ]]; then
  # shellcheck source=/dev/null
  source "${ENV_FILE}"
fi

docker rm -f "${APP_CONTAINER}" >/dev/null 2>&1 || true
rm -rf "${SCRATCH_DIR}"

echo "Cleaned up run ${RUN_ID} (container ${APP_CONTAINER}, ${SCRATCH_DIR})."
if [[ -n "${ARTIFACTS_DIR}" ]]; then
  echo "Preserved artifacts at ${ARTIFACTS_DIR}"
fi
