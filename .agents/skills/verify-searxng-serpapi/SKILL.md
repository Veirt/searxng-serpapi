---
name: verify-searxng-serpapi
description: "Verify searxng-serpapi inside a fresh searxng/searxng:latest Docker container against the live SerpAPI service over SearXNG HTTP/HTML/JSON endpoints. Reach for this whenever changing plugin loading, query translation, SerpAPI response parsing, key rotation, or SearXNG compatibility."
---

# Verify `searxng-serpapi`

Live end-to-end verification harness for `searxng-serpapi` running inside the latest `searxng/searxng:latest` Docker container, mounting `src/` via `PYTHONPATH=/opt/searxng-serpapi` (the no-rebuild Docker deployment documented in `README.md`) and querying the real `https://serpapi.com/search.json` service.

- **Primary surface:** SearXNG HTTP search API (`GET /search?format=json`, `GET /search` HTML) and metadata/UI endpoints (`GET /config`, `GET /preferences`, `GET /healthz`).
- **Credentials:** Requires `SERPAPI_API_KEY` or `SERPAPI_API_KEYS` in the host environment or in the repository-root `.env` file. Credentials are passed to the container via a `0600` `--env-file` in `/tmp` and never written into `settings.yml`, `run.env`, or `.artifacts/`.
- **Isolation:** Every run gets a unique `<run-id>`, its own `127.0.0.1:<port>`, container `verify-sxng-app-<run-id>`, scratch directory `/tmp/verify-searxng-serpapi-<run-id>`, and evidence directory `.artifacts/verify-searxng-serpapi/<run-id>/`. Built-in SearXNG internet engines are stripped (`use_default_settings.engines.keep_only: []`) and replaced with no-op `dummy-general` / `dummy-images` category anchors so SearXNG routes categories cleanly and every returned result comes solely from `searxng_serpapi`.

## Launch

Start an isolated `searxng/searxng:latest` container (pulls the latest image by default; pass `--no-pull` to reuse the already-pulled `searxng/searxng:latest` image):

```bash
.agents/skills/verify-searxng-serpapi/scripts/launch.sh
```

Optional overrides:

```bash
# Reuse local searxng/searxng:latest image without re-pulling
.agents/skills/verify-searxng-serpapi/scripts/launch.sh --no-pull

# Override plugin backend, fallback locale, or safe_search
.agents/skills/verify-searxng-serpapi/scripts/launch.sh --backend google_images --language en --country us --no-safe-search
```

**Readiness criteria:** `launch.sh` does not stop at an open TCP port. It polls until:
1. `GET ${BASE_URL}/healthz` returns `200 OK` with body `OK`.
2. `GET ${BASE_URL}/config` returns `200 OK` and lists `{"name": "serpapi", "enabled": true}` in `.plugins`.

Record the printed `RUN_ID`, `BASE_URL`, and `ARTIFACTS_DIR`. Load them into your shell with:

```bash
source "/tmp/verify-searxng-serpapi-<run-id>/run.env"
```

## Doctor

Run this read-only check before driving features or whenever a probe behaves unexpectedly:

```bash
.agents/skills/verify-searxng-serpapi/scripts/doctor.sh "<run-id>"
```

It verifies:
1. App container `verify-sxng-app-<run-id>` is running and prints the exact `searxng/searxng:latest` image digest.
2. `GET ${BASE_URL}/healthz` returns `OK`.
3. `GET ${BASE_URL}/config` reports `serpapi` plugin `enabled: true`.
4. `docker logs` has no `"SerpAPI plugin disabled"` warnings or `ModuleNotFoundError` tracebacks for `searxng_serpapi`.

## Drive

All requests hit the real SearXNG Granian/Flask HTTP endpoints inside `searxng/searxng:latest` against live SerpAPI:

1. **Plugin registration & preferences UI:**
   ```bash
   curl -fsS "${BASE_URL}/config" | tee "${ARTIFACTS_DIR}/config.json"
   curl -fsS "${BASE_URL}/preferences" -o "${ARTIFACTS_DIR}/preferences.html"
   ```

2. **Web search (JSON + HTML + pagination):**
   ```bash
   curl -fsS "${BASE_URL}/search?q=searxng&categories=general&pageno=1&format=json" \
     -o "${ARTIFACTS_DIR}/web-search-p1.json"
   curl -fsS "${BASE_URL}/search?q=searxng&categories=general&pageno=2&format=json" \
     -o "${ARTIFACTS_DIR}/web-search-p2.json"
   curl -fsS "${BASE_URL}/search?q=searxng&categories=general" \
     -o "${ARTIFACTS_DIR}/web-search.html"
   ```

3. **Image search:**
   ```bash
   curl -fsS "${BASE_URL}/search?q=mountain+lake&categories=images&pageno=1&format=json" \
     -o "${ARTIFACTS_DIR}/image-search-p1.json"
   ```

4. **Filters and locale forwarding (`safesearch`, `time_range`, `language`):**
   ```bash
   curl -fsS "${BASE_URL}/search?q=python+release&categories=general&safesearch=2&time_range=month&language=fr-FR&format=json" \
     -o "${ARTIFACTS_DIR}/filtered-search.json"
   ```

5. **Capture container logs:**
   ```bash
   docker logs "${APP_CONTAINER}" > "${ARTIFACTS_DIR}/searxng-app.log" 2>&1
   ```

See [features/README.md](features/README.md) for the full feature map and per-feature assertions.

## Evidence

- Store all captured outputs under `.artifacts/verify-searxng-serpapi/<run-id>/` (`${ARTIFACTS_DIR}`).
- **Proof standards:**
  - Capture SearXNG's HTTP response (`*.json` / `*.html`), `doctor.txt`, `run-info.txt`, and `searxng-app.log`.
  - Verify `results` are non-empty, carry `"engine": "plugin: serpapi"`, and have valid `http(s)://` URLs and titles from live SerpAPI.
  - Never record raw `SERPAPI_API_KEY` / `SERPAPI_API_KEYS` values in `.artifacts/` or scratch files; assert that logs and saved artifacts contain no raw secret.

## Cleanup

Always tear down after a run (including failed runs) using:

```bash
.agents/skills/verify-searxng-serpapi/scripts/cleanup.sh "<run-id>"
```

- Removes ONLY `${APP_CONTAINER}` and `/tmp/verify-searxng-serpapi-<run-id>`.
- Never kills processes by name or touches unrelated containers.
- Never deletes `.artifacts/verify-searxng-serpapi/<run-id>/` — proof artifacts survive cleanup.

## Helpers

| Script | Invocation | Purpose |
| --- | --- | --- |
| `scripts/launch.sh` | `.agents/skills/verify-searxng-serpapi/scripts/launch.sh [--no-pull] [--backend MODE] [--language LANG] [--country CC] [--no-safe-search] [--run-id ID]` | Pulls `searxng/searxng:latest`, loads `SERPAPI_API_KEY`/`SERPAPI_API_KEYS` from env or `.env`, starts SearXNG with `src/` mounted, and waits for `/healthz` + active `serpapi` plugin in `/config`. |
| `scripts/doctor.sh` | `.agents/skills/verify-searxng-serpapi/scripts/doctor.sh <run-id>` | Read-only health check on container state, `/healthz`, `/config`, and container logs. |
| `scripts/cleanup.sh` | `.agents/skills/verify-searxng-serpapi/scripts/cleanup.sh <run-id>` | Removes the run's container and `/tmp` scratch dir while preserving `.artifacts/`. |
