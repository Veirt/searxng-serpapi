# Plugin Loading & Configuration

Verifies that `searxng/searxng:latest` imports `searxng_serpapi.plugin.SXNGPlugin` via `PYTHONPATH`, validates `settings.yml` + environment variables (`SERPAPI_API_KEY` / `SERPAPI_API_KEYS`), and exposes the active plugin in SearXNG's configuration and preferences surfaces.

## Sub-features

- `SXNGPlugin` registration in `searx.plugins.STORAGE` via `plugins.searxng_serpapi.plugin.SXNGPlugin.active: true`
- Reading `serpapi:` block from `/etc/searxng/settings.yml` and credentials from `SERPAPI_API_KEY` / `SERPAPI_API_KEYS`
- Plugin visibility on `GET /config` and `GET /preferences`
- Safe disablement without crashing SearXNG when configuration is invalid or keys are missing

## How to get to it (user POV)

An operator installs or mounts `searxng_serpapi` (`PYTHONPATH=/opt/searxng-serpapi`), enables `searxng_serpapi.plugin.SXNGPlugin` in `settings.yml`, supplies `SERPAPI_API_KEY`, starts SearXNG, and visits `/preferences` (Plugins section) or `/config` to confirm the plugin is active.

## Driving it with curl + Docker harness

```bash
RUN_OUT="$(.agents/skills/verify-searxng-serpapi/scripts/launch.sh --no-pull)"
RUN_ID="$(printf '%s\n' "${RUN_OUT}" | awk -F= '/^RUN_ID=/{print $2}')"
source "/tmp/verify-searxng-serpapi-${RUN_ID}/run.env"

.agents/skills/verify-searxng-serpapi/scripts/doctor.sh "${RUN_ID}" | tee "${ARTIFACTS_DIR}/doctor.txt"
curl -fsS "${BASE_URL}/config" > "${ARTIFACTS_DIR}/config.json"
curl -fsS "${BASE_URL}/preferences" > "${ARTIFACTS_DIR}/preferences.html"

python3 -c '
import json, re, sys
cfg = json.load(open(sys.argv[1]))
plugins = {p["name"]: p["enabled"] for p in cfg["plugins"]}
assert plugins.get("serpapi") is True, plugins
html = open(sys.argv[2]).read()
assert "SerpAPI Google results" in html
assert re.search(r"name=\"plugin_serpapi\"|id=\"checkbox_plugin_serpapi\"|value=\"serpapi\"", html)
print("Verified plugin registration in /config and /preferences")
' "${ARTIFACTS_DIR}/config.json" "${ARTIFACTS_DIR}/preferences.html"

.agents/skills/verify-searxng-serpapi/scripts/cleanup.sh "${RUN_ID}"
```

## Gotchas

- `searxng/searxng:latest` sets `plugins` in `settings.yml` by **replacing** (not merging) default plugins when `plugins:` is specified in user settings.
- In `searxng/searxng:latest`, `settings.yml` must have `search.formats` include `json` (default is `['html']` only) for `format=json` probes to return 200 instead of 403.
- If `SERPAPI_API_KEY` / `SERPAPI_API_KEYS` are missing from both the host environment and `.env`, `launch.sh` exits immediately with status 2.
