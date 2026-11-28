# Key Rotation, Failover & Error Handling

Verifies live multi-key rotation/failover, empty-result handling against real SerpAPI responses, and secret redaction in SearXNG container logs.

## Sub-features

- Round-robin key ordering across consecutive requests when `SERPAPI_API_KEYS` contains multiple keys
- Automatic fallback to a healthy key when a leading key is invalid (`401`) or exhausted (`429`)
- SerpAPI HTTP 200 empty-results response (`search_metadata.status == "Success"` with `error`) returns `results: []` cleanly without treating it as a key failure
- Redaction of API keys in SearXNG warning/error logs

## How to get to it (user POV)

An operator configures `SERPAPI_API_KEYS` with multiple keys. If one key is invalid or exhausted, searches still return results using the healthy key, obscure queries with zero matches return an empty result list without erroring, and no API key secret ever appears in container logs.

## Driving it with curl + Docker harness

```bash
# Test 1: failover from an invalid leading key to the real key in .env
REAL_KEY="$(python3 -c '
import os
from pathlib import Path
val = os.environ.get("SERPAPI_API_KEY", "").strip()
if not val and Path(".env").is_file():
    for line in Path(".env").read_text().splitlines():
        if line.strip().startswith("SERPAPI_API_KEY="):
            val = line.split("=", 1)[1].strip().strip("\x27\"")
print(val)
')"
RUN_OUT="$(SERPAPI_API_KEYS="[\x27invalid-probe-key\x27, \x27${REAL_KEY}\x27]" .agents/skills/verify-searxng-serpapi/scripts/launch.sh --no-pull)"
RUN_ID="$(printf '%s\n' "${RUN_OUT}" | awk -F= '/^RUN_ID=/{print $2}')"
source "/tmp/verify-searxng-serpapi-${RUN_ID}/run.env"

curl -fsS "${BASE_URL}/search?q=searxng&categories=general&format=json" \
  -o "${ARTIFACTS_DIR}/failover.json"
curl -fsS "${BASE_URL}/search?q=zqxv987654321nonexistentprobe987654&categories=general&format=json" \
  -o "${ARTIFACTS_DIR}/empty.json"
docker logs "${APP_CONTAINER}" > "${ARTIFACTS_DIR}/searxng-app.log" 2>&1

python3 -c '
import json, sys
failover = json.load(open(sys.argv[1]))["results"]
assert len(failover) > 0, "Expected failover to succeed with second key"
empty = json.load(open(sys.argv[2]))["results"]
assert empty == [], empty
logs = open(sys.argv[3]).read()
assert "SerpAPI key rejected" in logs
assert "invalid-probe-key" not in logs
assert sys.argv[4] not in logs
print("Verified live 401 failover, empty results, and log secret redaction")
' "${ARTIFACTS_DIR}/failover.json" "${ARTIFACTS_DIR}/empty.json" "${ARTIFACTS_DIR}/searxng-app.log" "${REAL_KEY}"

.agents/skills/verify-searxng-serpapi/scripts/cleanup.sh "${RUN_ID}"
```

## Gotchas

- `SERPAPI_API_KEYS` must be a valid JSON array of strings (e.g. `["key1", "key2"]`). Note double quotes inside JSON.
- Do not pass `REAL_KEY` or `SERPAPI_API_KEYS` into saved artifact files or stdout; only assert absence in logs.
- Running the invalid-key failover test logs one `401` rejection warning from the invalid probe key and consumes 1 live SerpAPI credit on the fallback request.
