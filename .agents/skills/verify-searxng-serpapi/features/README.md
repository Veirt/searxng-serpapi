# Feature Map: `searxng-serpapi`

Verification journeys for user-facing behaviors of `searxng-serpapi` inside `searxng/searxng:latest` against the live SerpAPI service. Each journey drives SearXNG's real HTTP surface and inspects the returned JSON/HTML responses and container logs.

| Feature | Summary | Doc |
| --- | --- | --- |
| Plugin loading & configuration | `SXNGPlugin` mounts via `PYTHONPATH`, reads `SERPAPI_API_KEY` / `SERPAPI_API_KEYS`, registers in `/config` and `/preferences` | [plugin-loading.md](plugin-loading.md) |
| Web search & pagination | `general` queries fetch live Google results, paginate (`pageno=1` vs `pageno=2`), and render in JSON & HTML | [web-search.md](web-search.md) |
| Image search & metadata | `images` queries (or `backend: google_images`) fetch live Google Images results with `img_src`, `thumbnail_src`, `source`, and `resolution` | [image-search.md](image-search.md) |
| Filters & locale forwarding | `safesearch`, `time_range`, `language`, and fallback `serpapi.language`/`country` execute cleanly against live SerpAPI | [filters-and-locale.md](filters-and-locale.md) |
| Key rotation, failover & empty results | Live multi-key rotation/failover, empty-result handling (`search_metadata.status == "Success"`), and log secret redaction | [key-rotation-and-errors.md](key-rotation-and-errors.md) |
