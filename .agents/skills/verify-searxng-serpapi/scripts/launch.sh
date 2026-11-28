#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
IMAGE="searxng/searxng:latest"

PULL_IMAGE=true
BACKEND="auto"
LANGUAGE=""
COUNTRY=""
SAFE_SEARCH="true"
RUN_ID=""

usage() {
  cat <<'EOF'
Usage: launch.sh [options]

Starts an isolated searxng/searxng:latest container wired to the live SerpAPI
service using SERPAPI_API_KEY or SERPAPI_API_KEYS from the environment or
repository-root .env file.

Options:
  --no-pull             Skip `docker pull searxng/searxng:latest`
  --backend <mode>      auto | google | google_images (default: auto)
  --language <lang>     Fallback serpapi.language (default: empty)
  --country <cc>        Fallback serpapi.country (default: empty)
  --no-safe-search      Set serpapi.safe_search: false
  --run-id <id>         Explicit run identifier (default: timestamp + random hex)
  -h, --help            Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-pull)
      PULL_IMAGE=false
      shift
      ;;
    --backend)
      BACKEND="$2"
      shift 2
      ;;
    --language)
      LANGUAGE="$2"
      shift 2
      ;;
    --country)
      COUNTRY="$2"
      shift 2
      ;;
    --no-safe-search)
      SAFE_SEARCH="false"
      shift
      ;;
    --run-id)
      RUN_ID="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "${BACKEND}" in
  auto|google|google_images) ;;
  *)
    echo "Invalid --backend '${BACKEND}'; expected auto, google, or google_images" >&2
    exit 2
    ;;
esac

if [[ -z "${RUN_ID}" ]]; then
  RUN_ID="$(date +%Y%m%d-%H%M%S)-$(python3 -c 'import secrets; print(secrets.token_hex(2))')"
fi

SCRATCH_DIR="/tmp/verify-searxng-serpapi-${RUN_ID}"
ARTIFACTS_DIR="${REPO_ROOT}/.artifacts/verify-searxng-serpapi/${RUN_ID}"
APP_CONTAINER="verify-sxng-app-${RUN_ID}"

if [[ -e "${SCRATCH_DIR}" ]]; then
  echo "Scratch directory already exists: ${SCRATCH_DIR}" >&2
  exit 1
fi

# Resolve SERPAPI_API_KEY / SERPAPI_API_KEYS from env or ${REPO_ROOT}/.env
# before pulling or creating containers so missing credentials fail fast.
ENV_LINES="$(python3 - "${REPO_ROOT}/.env" <<'PYEOF'
import os
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
found = {}
for key in ("SERPAPI_API_KEY", "SERPAPI_API_KEYS"):
    val = os.environ.get(key, "").strip()
    if val:
        found[key] = val

if not found and env_path.is_file():
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k not in {"SERPAPI_API_KEY", "SERPAPI_API_KEYS"}:
            continue
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in {"'", '"'}:
            v = v[1:-1]
        if v.strip():
            found[k] = v.strip()

if not found:
    sys.exit(2)

for k, v in found.items():
    print(f"{k}={v}")
PYEOF
)" || {
  echo "Missing SerpAPI credentials: set SERPAPI_API_KEY or SERPAPI_API_KEYS in the environment or in ${REPO_ROOT}/.env" >&2
  exit 2
}

if [[ "${PULL_IMAGE}" == true ]]; then
  echo "Pulling ${IMAGE}..."
  docker pull "${IMAGE}" >/dev/null
fi

IMAGE_DIGEST="$(docker image inspect "${IMAGE}" --format '{{join .RepoDigests ","}}')"
PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"

mkdir -p "${SCRATCH_DIR}/etc" "${SCRATCH_DIR}/cache" "${ARTIFACTS_DIR}"
chmod 755 "${SCRATCH_DIR}"
chmod 777 "${SCRATCH_DIR}/etc" "${SCRATCH_DIR}/cache"

umask 077
printf '%s\n' "${ENV_LINES}" > "${SCRATCH_DIR}/serpapi.env"
umask 022

SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

cat > "${SCRATCH_DIR}/etc/settings.yml" <<EOF
use_default_settings:
  engines:
    keep_only: []

server:
  secret_key: "${SECRET_KEY}"
  limiter: false
  public_instance: false
  image_proxy: false

search:
  formats:
    - html
    - json

engines:
  - name: dummy-general
    engine: dummy
    categories: general
    shortcut: dg
    disabled: false
    paging: true
    safesearch: true
    time_range_support: true
    language_support: true
  - name: dummy-images
    engine: dummy
    categories: images
    shortcut: di
    disabled: false
    paging: true
    safesearch: true
    time_range_support: true
    language_support: true

plugins:
  searxng_serpapi.plugin.SXNGPlugin:
    active: true

serpapi:
  backend: ${BACKEND}
  timeout: 10.0
  safe_search: ${SAFE_SEARCH}
EOF

if [[ -n "${LANGUAGE}" ]]; then
  printf '  language: "%s"\n' "${LANGUAGE}" >> "${SCRATCH_DIR}/etc/settings.yml"
fi
if [[ -n "${COUNTRY}" ]]; then
  printf '  country: "%s"\n' "${COUNTRY}" >> "${SCRATCH_DIR}/etc/settings.yml"
fi
chmod 644 "${SCRATCH_DIR}/etc/settings.yml"

docker run -d \
  --name "${APP_CONTAINER}" \
  -p "127.0.0.1:${PORT}:8080" \
  -e "PYTHONPATH=/opt/searxng-serpapi" \
  -e "FORCE_OWNERSHIP=false" \
  --env-file "${SCRATCH_DIR}/serpapi.env" \
  -v "${REPO_ROOT}/src:/opt/searxng-serpapi:ro" \
  -v "${SCRATCH_DIR}/etc:/etc/searxng:rw" \
  -v "${SCRATCH_DIR}/cache:/var/cache/searxng:rw" \
  "${IMAGE}" >/dev/null

BASE_URL="http://127.0.0.1:${PORT}"

cat > "${SCRATCH_DIR}/run.env" <<EOF
RUN_ID=${RUN_ID}
PORT=${PORT}
BASE_URL=${BASE_URL}
APP_CONTAINER=${APP_CONTAINER}
SCRATCH_DIR=${SCRATCH_DIR}
ARTIFACTS_DIR=${ARTIFACTS_DIR}
IMAGE=${IMAGE}
IMAGE_DIGEST=${IMAGE_DIGEST}
EOF

cat > "${ARTIFACTS_DIR}/run-info.txt" <<EOF
RUN_ID=${RUN_ID}
BASE_URL=${BASE_URL}
APP_CONTAINER=${APP_CONTAINER}
IMAGE=${IMAGE}
IMAGE_DIGEST=${IMAGE_DIGEST}
BACKEND=${BACKEND}
SAFE_SEARCH=${SAFE_SEARCH}
LANGUAGE=${LANGUAGE}
COUNTRY=${COUNTRY}
EOF

READY=false
for _ in $(seq 1 90); do
  if curl -fsS "${BASE_URL}/healthz" >/dev/null 2>&1; then
    if curl -fsS "${BASE_URL}/config" | python3 -c '
import json, sys
data = json.load(sys.stdin)
plugins = {p.get("name"): p.get("enabled") for p in data.get("plugins", [])}
sys.exit(0 if plugins.get("serpapi") is True else 1)
' >/dev/null 2>&1; then
      READY=true
      break
    fi
  fi
  sleep 0.5
done

if [[ "${READY}" != true ]]; then
  echo "SearXNG failed readiness check for RUN_ID=${RUN_ID}." >&2
  echo "--- App logs ---" >&2
  docker logs "${APP_CONTAINER}" >&2 || true
  echo "Run cleanup: ${SCRIPT_DIR}/cleanup.sh ${RUN_ID}" >&2
  exit 1
fi

echo "RUN_ID=${RUN_ID}"
echo "BASE_URL=${BASE_URL}"
echo "ARTIFACTS_DIR=${ARTIFACTS_DIR}"
