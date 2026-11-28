# Web Search & Pagination

Verifies end-to-end live Google web search through SearXNG's `GET /search` endpoint in both JSON and HTML formats, including pagination (`pageno=1` vs `pageno=2`).

## Sub-features

- Routing `categories=general` (or default category) with `backend: auto` or `backend: google` to live SerpAPI `engine=google`
- Pagination across pages (`pageno=1` -> `start=0`, `pageno=2` -> `start=10`) returning distinct organic URLs
- Converting `WebResult` items into `searx.result_types.MainResult` (JSON & HTML rendering) attributed to `plugin: serpapi`

## How to get to it (user POV)

A user enters a query on SearXNG's home page under the **General** tab, submits the search, sees live Google web results (title, URL, snippet), and clicks **Next page** (`pageno=2`) to view subsequent results.

## Driving it with curl + Docker harness

```bash
RUN_OUT="$(.agents/skills/verify-searxng-serpapi/scripts/launch.sh --no-pull)"
RUN_ID="$(printf '%s\n' "${RUN_OUT}" | awk -F= '/^RUN_ID=/{print $2}')"
source "/tmp/verify-searxng-serpapi-${RUN_ID}/run.env"

.agents/skills/verify-searxng-serpapi/scripts/doctor.sh "${RUN_ID}" > "${ARTIFACTS_DIR}/doctor.txt"

curl -fsS "${BASE_URL}/search?q=searxng&categories=general&pageno=1&format=json" \
  -o "${ARTIFACTS_DIR}/web-search-p1.json"
curl -fsS "${BASE_URL}/search?q=searxng&categories=general&pageno=2&format=json" \
  -o "${ARTIFACTS_DIR}/web-search-p2.json"
curl -fsS "${BASE_URL}/search?q=searxng&categories=general" \
  -o "${ARTIFACTS_DIR}/web-search.html"
docker logs "${APP_CONTAINER}" > "${ARTIFACTS_DIR}/searxng-app.log" 2>&1

python3 -c '
import json, re, sys
p1 = json.load(open(sys.argv[1]))["results"]
p2 = json.load(open(sys.argv[2]))["results"]
assert len(p1) > 0 and len(p2) > 0, (len(p1), len(p2))
assert all(r.get("engine") == "plugin: serpapi" for r in p1 + p2)
p1_urls = [r["url"] for r in p1]
p2_urls = [r["url"] for r in p2]
assert set(p1_urls) != set(p2_urls), "Expected page 2 results to differ from page 1"
html = open(sys.argv[3]).read()
assert any(url in html for url in p1_urls), "HTML missing live web result URL"
assert re.search(r"name=\"pageno\"[^>]*value=\"2\"|value=\"2\"[^>]*name=\"pageno\"", html), "HTML missing Next Page form"
print("Verified live web search JSON, HTML, and page 2 pagination")
' "${ARTIFACTS_DIR}/web-search-p1.json" "${ARTIFACTS_DIR}/web-search-p2.json" "${ARTIFACTS_DIR}/web-search.html"

.agents/skills/verify-searxng-serpapi/scripts/cleanup.sh "${RUN_ID}"
```

## Gotchas

- SearXNG computes `search_query.categories` from the `EngineRef` list resolved for the request (`SearchQuery.categories`). The harness registers `dummy-general` (`engine: dummy`, `categories: general`) so SearXNG populates `categories` without making external engine requests.
- Each live search consumes 1 SerpAPI search credit per page (2 credits for page 1 + page 2, 3 if also running HTML).
