# Image Search & Metadata

Verifies that SearXNG queries in the `images` category (or with `serpapi.backend: google_images`) query live SerpAPI `engine=google_images` and return full image result fields (`img_src`, `thumbnail_src`, `source`, `url`, `title`).

## Sub-features

- `backend: auto` resolving `"images" in categories` -> `engine=google_images`
- `backend: google_images` forcing `engine=google_images` regardless of category
- Converting `ImageResult` into `searx.result_types.Image` (`template: images.html`, `img_src`, `thumbnail_src`, `source`, optional `resolution`)
- Image pagination (`pageno=1` vs `pageno=2` via `ijn`)

## How to get to it (user POV)

A user switches to the **Images** category tab in SearXNG, searches for `"mountain lake"`, sees image thumbnails/sources/resolutions rendered with the image template, and navigates to page 2 (`pageno=2`).

## Driving it with curl + Docker harness

```bash
RUN_OUT="$(.agents/skills/verify-searxng-serpapi/scripts/launch.sh --no-pull)"
RUN_ID="$(printf '%s\n' "${RUN_OUT}" | awk -F= '/^RUN_ID=/{print $2}')"
source "/tmp/verify-searxng-serpapi-${RUN_ID}/run.env"

curl -fsS "${BASE_URL}/search?q=mountain+lake&categories=images&pageno=1&format=json" \
  -o "${ARTIFACTS_DIR}/image-search-p1.json"
curl -fsS "${BASE_URL}/search?q=mountain+lake&categories=images&pageno=2&format=json" \
  -o "${ARTIFACTS_DIR}/image-search-p2.json"
curl -fsS "${BASE_URL}/search?q=mountain+lake&categories=images" \
  -o "${ARTIFACTS_DIR}/image-search.html"
docker logs "${APP_CONTAINER}" > "${ARTIFACTS_DIR}/searxng-app.log" 2>&1

python3 -c '
import json, sys
p1 = json.load(open(sys.argv[1]))["results"]
p2 = json.load(open(sys.argv[2]))["results"]
assert len(p1) > 0 and len(p2) > 0, (len(p1), len(p2))
assert all(r.get("engine") == "plugin: serpapi" and r.get("template") == "images.html" for r in p1 + p2)
assert all(r.get("img_src", "").startswith(("http://", "https://")) for r in p1 + p2)
assert all(r.get("url", "").startswith(("http://", "https://")) for r in p1 + p2)
assert {r["img_src"] for r in p1} != {r["img_src"] for r in p2}, "Expected page 2 image results to differ from page 1"
html = open(sys.argv[3]).read()
assert any(r["img_src"] in html or r["url"] in html for r in p1)
print(f"Verified live image search pagination (p1={len(p1)}, p2={len(p2)})")
' "${ARTIFACTS_DIR}/image-search-p1.json" "${ARTIFACTS_DIR}/image-search-p2.json" "${ARTIFACTS_DIR}/image-search.html"

.agents/skills/verify-searxng-serpapi/scripts/cleanup.sh "${RUN_ID}"
```

## Gotchas

- Requires `dummy-images` (`engine: dummy`, `categories: images`) in `settings.yml` when built-in engines are stripped; otherwise SearXNG drops `images` from `search_query.categories` and `backend: auto` falls back to `google`.
- `image_proxy: false` is set in the harness `settings.yml` so `img_src` and `thumbnail_src` preserve their upstream URLs directly in the JSON/HTML output for clear assertion.
- Not all live SerpAPI image entries include `original_width` / `original_height`, so `resolution` may be empty on some results.
