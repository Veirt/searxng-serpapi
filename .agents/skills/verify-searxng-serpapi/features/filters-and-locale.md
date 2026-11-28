# Filters & Locale Forwarding

Verifies that SearXNG query filters (`safesearch`, `time_range`, `language`) and plugin config fallbacks (`serpapi.safe_search`, `serpapi.language`, `serpapi.country`) execute cleanly against live SerpAPI.

## Sub-features

- `safesearch`: `0 -> off`, `1/2 -> active`; omitted when `serpapi.safe_search: false`
- `time_range`: `day -> qdr:d`, `week -> qdr:w`, `month -> qdr:m`, `year -> qdr:y`
- Locale extraction from `search_query.locale` / `search_query.lang` (e.g. `fr-FR` -> `hl=fr-fr`, `gl=fr`)
- Config fallback when `language` is `all` or `auto` (`serpapi.language`, `serpapi.country`)

## How to get to it (user POV)

A user picks a time range (e.g., Past month), safe search level (Strict), and search language (French - France) in SearXNG's search controls, and receives localized/filtered results from live SerpAPI.

## Driving it with curl + Docker harness

```bash
RUN_OUT="$(.agents/skills/verify-searxng-serpapi/scripts/launch.sh --no-pull --language en --country us)"
RUN_ID="$(printf '%s\n' "${RUN_OUT}" | awk -F= '/^RUN_ID=/{print $2}')"
source "/tmp/verify-searxng-serpapi-${RUN_ID}/run.env"

curl -fsS "${BASE_URL}/search?q=actualites+france&categories=general&safesearch=2&time_range=month&language=fr-FR&format=json" \
  -o "${ARTIFACTS_DIR}/filters-fr.json"
curl -fsS "${BASE_URL}/search?q=python+documentation&categories=general&safesearch=0&language=all&format=json" \
  -o "${ARTIFACTS_DIR}/filters-fallback.json"
docker logs "${APP_CONTAINER}" > "${ARTIFACTS_DIR}/searxng-app.log" 2>&1

python3 -c '
import json, sys
fr = json.load(open(sys.argv[1]))["results"]
fb = json.load(open(sys.argv[2]))["results"]
assert len(fr) > 0 and all(r.get("engine") == "plugin: serpapi" for r in fr)
assert len(fb) > 0 and all(r.get("engine") == "plugin: serpapi" for r in fb)
logs = open(sys.argv[3]).read()
assert "SerpAPI upstream error" not in logs
print("Verified filtered and localized live SerpAPI searches")
' "${ARTIFACTS_DIR}/filters-fr.json" "${ARTIFACTS_DIR}/filters-fallback.json" "${ARTIFACTS_DIR}/searxng-app.log"

.agents/skills/verify-searxng-serpapi/scripts/cleanup.sh "${RUN_ID}"
```

## Gotchas

- `dummy-general` and `dummy-images` must declare `safesearch: true`, `time_range_support: true`, and `language_support: true` in the harness `settings.yml` so SearXNG UI/preferences reflect filter capabilities consistently.
- Very narrow queries combined with `time_range=day` may legitimately return few or zero results from Google.
