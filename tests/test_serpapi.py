from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timezone

import pytest

from searxng_serpapi.config import Backend, SafeSearch, TimeRange
from searxng_serpapi.keys import KeyFailureKind, KeyRing
from searxng_serpapi.serpapi import (
    EmptyResults,
    HttpResponse,
    ImageResult,
    RetryNextKey,
    SearchRequest,
    SerpApiClient,
    Success,
    UpstreamError,
    WebResult,
    build_query_params,
    classify_response,
    parse_results,
    parse_retry_after,
    redact_secrets,
)


class FakeResponse:
    def __init__(
        self,
        payload: object,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers = headers or {}

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_search_request_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="query"):
        SearchRequest(query="   ")
    with pytest.raises(ValueError, match="pageno"):
        SearchRequest(query="hello", pageno=0)
    with pytest.raises(ValueError, match="pageno"):
        SearchRequest(query="hello", pageno=True)
    with pytest.raises(ValueError, match="results_per_page"):
        SearchRequest(query="hello", results_per_page=0)
    with pytest.raises(ValueError, match="results_per_page"):
        SearchRequest(query="hello", results_per_page=True)


def test_build_query_params_web_with_filters_and_pagination() -> None:
    req = SearchRequest(
        query="python typing",
        backend=Backend.GOOGLE,
        pageno=3,
        results_per_page=7,
        safesearch=SafeSearch.STRICT,
        time_range=TimeRange.WEEK,
        hl="en",
        gl="us",
    )

    assert build_query_params(req, api_key="secret-key") == {
        "engine": "google",
        "q": "python typing",
        "api_key": "secret-key",
        "start": 14,
        "num": 7,
        "safe": "active",
        "tbs": "qdr:w",
        "hl": "en",
        "gl": "us",
    }


def test_build_query_params_omits_default_num_and_uses_ijn_for_images() -> None:
    web_req = SearchRequest(query="python", backend=Backend.GOOGLE, pageno=2)
    assert build_query_params(web_req, api_key="secret-key") == {
        "engine": "google",
        "q": "python",
        "api_key": "secret-key",
        "start": 10,
    }

    img_req = SearchRequest(
        query="kittens",
        backend=Backend.GOOGLE_IMAGES,
        pageno=4,
        safesearch=SafeSearch.OFF,
    )
    assert build_query_params(img_req, api_key="secret-key") == {
        "engine": "google_images",
        "q": "kittens",
        "api_key": "secret-key",
        "ijn": 3,
        "safe": "off",
    }


def test_parse_web_results_filters_incomplete_non_http_and_caps_max_results() -> None:
    results = parse_results(
        {
            "organic_results": [
                {
                    "title": "Python",
                    "link": "https://www.python.org/",
                    "snippet": "Official site.",
                    "api_key": "should-never-leak",
                },
                {
                    "title": "Second",
                    "link": "https://example.test/second",
                    "snippet": "Skipped by cap.",
                },
                {"title": "XSS", "link": "javascript:alert(1)", "snippet": "bad"},
                {"title": "Missing link", "snippet": "skip"},
                {"link": "https://example.test/no-title", "snippet": "skip"},
                "not-a-dict",
            ]
        },
        Backend.GOOGLE,
        max_results=1,
    )

    assert results == (
        WebResult(
            url="https://www.python.org/",
            title="Python",
            content="Official site.",
        ),
    )


def test_parse_image_results_extracts_metadata_rejects_unsafe_urls_and_caps() -> None:
    results = parse_results(
        {
            "images_results": [
                {
                    "title": "Cat",
                    "link": "https://example.test/cat",
                    "original": "https://cdn.example.test/cat.jpg",
                    "thumbnail": "https://cdn.example.test/cat-thumb.jpg",
                    "source": "Example",
                    "original_width": 1200,
                    "original_height": 800,
                },
                {
                    "title": "Bad thumb",
                    "link": "https://example.test/cat2",
                    "original": "https://cdn.example.test/cat2.jpg",
                    "thumbnail": "data:image/png;base64,abc",
                    "original_width": True,
                    "original_height": 800,
                },
                {
                    "title": "Capped",
                    "link": "https://example.test/cat3",
                    "original": "https://cdn.example.test/cat3.jpg",
                },
                {"title": "Missing original", "link": "https://example.test/no-img"},
            ]
        },
        Backend.GOOGLE_IMAGES,
        max_results=2,
    )

    assert results == (
        ImageResult(
            url="https://example.test/cat",
            img_src="https://cdn.example.test/cat.jpg",
            title="Cat",
            thumbnail_src="https://cdn.example.test/cat-thumb.jpg",
            source="Example",
            resolution="1200 x 800",
        ),
        ImageResult(
            url="https://example.test/cat2",
            img_src="https://cdn.example.test/cat2.jpg",
            title="Bad thumb",
            thumbnail_src="",
            source="",
            resolution="",
        ),
    )


def test_classify_response_distinguishes_empty_retryable_and_upstream_errors() -> None:
    empty_via_metadata = classify_response(
        200,
        {
            "search_metadata": {"status": "Success"},
            "search_information": {"organic_results_state": "Fully empty"},
            "error": "Google hasn't returned any results for this query.",
        },
        backend=Backend.GOOGLE,
    )
    assert isinstance(empty_via_metadata, EmptyResults)

    empty_via_state = classify_response(
        200,
        {
            "search_information": {"organic_results_state": "Fully empty"},
            "error": "No results.",
        },
        backend=Backend.GOOGLE,
    )
    assert isinstance(empty_via_state, EmptyResults)

    rate_limited = classify_response(
        429,
        {"error": "You have run out of searches."},
        headers={"Retry-After": "120"},
        backend=Backend.GOOGLE,
    )
    assert isinstance(rate_limited, RetryNextKey)
    assert rate_limited.kind is KeyFailureKind.RATE_LIMIT
    assert rate_limited.retry_after_s == 120.0

    invalid_key = classify_response(
        401,
        {"error": "Invalid API key."},
        backend=Backend.GOOGLE,
    )
    assert isinstance(invalid_key, RetryNextKey)
    assert invalid_key.kind is KeyFailureKind.AUTH

    forbidden_key = classify_response(
        403,
        {"error": "Account disabled."},
        backend=Backend.GOOGLE,
    )
    assert isinstance(forbidden_key, RetryNextKey)
    assert forbidden_key.kind is KeyFailureKind.AUTH

    error_in_200 = classify_response(
        200,
        {"error": "Search failed."},
        backend=Backend.GOOGLE,
    )
    assert isinstance(error_in_200, UpstreamError)
    assert error_in_200.status_code == 200

    upstream = classify_response(502, "bad gateway", backend=Backend.GOOGLE)
    assert isinstance(upstream, UpstreamError)
    assert upstream.status_code == 502

    ok = classify_response(
        200,
        {"organic_results": [{"title": "One", "link": "https://example.test"}]},
        backend=Backend.GOOGLE,
    )
    assert ok == Success(results=(WebResult(url="https://example.test", title="One", content=""),))


def test_classify_response_handles_non_json_bodies() -> None:
    non_json_429 = classify_response(
        429,
        None,
        headers={"Retry-After": "45"},
        backend=Backend.GOOGLE,
        json_error="Expecting value",
    )
    assert isinstance(non_json_429, RetryNextKey)
    assert non_json_429.kind is KeyFailureKind.RATE_LIMIT
    assert non_json_429.retry_after_s == 45.0

    non_json_401 = classify_response(
        401,
        None,
        backend=Backend.GOOGLE,
        json_error="Expecting value",
    )
    assert isinstance(non_json_401, RetryNextKey)
    assert non_json_401.kind is KeyFailureKind.AUTH

    non_json_503 = classify_response(
        503,
        None,
        backend=Backend.GOOGLE,
        json_error="Expecting value",
    )
    assert isinstance(non_json_503, UpstreamError)
    assert non_json_503.status_code == 503

    non_json_200 = classify_response(
        200,
        None,
        backend=Backend.GOOGLE,
        json_error="Expecting value",
    )
    assert isinstance(non_json_200, UpstreamError)
    assert non_json_200.status_code == 200


def test_parse_retry_after_supports_seconds_http_date_and_rejects_non_finite() -> None:
    assert parse_retry_after({"retry-after": "120"}) == 120.0
    assert parse_retry_after({"Retry-After": "99999"}) == 3600.0
    assert parse_retry_after({"Retry-After": "nan"}) is None
    assert parse_retry_after({"Retry-After": "inf"}) is None
    assert parse_retry_after({"Retry-After": "-5"}) is None

    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    assert (
        parse_retry_after(
            {"Retry-After": "Thu, 01 Jan 2026 12:02:30 GMT"},
            now=now,
        )
        == 150.0
    )
    assert (
        parse_retry_after(
            {"Retry-After": "Thu, 01 Jan 2026 11:59:00 GMT"},
            now=now,
        )
        == 0.0
    )


def test_redact_secrets_scrubs_query_params_encoded_and_overlapping_keys() -> None:
    msg = (
        "GET https://serpapi.com/search.json?q=hi&api_key=my-secret-123 "
        "failed for key-1 and key-12 and key%2Bplus"
    )
    scrubbed = redact_secrets(msg, secrets=("key-1", "key-12", "key+plus"))
    assert "my-secret-123" not in scrubbed
    assert "key-12" not in scrubbed
    assert "key-1" not in scrubbed
    assert "key%2Bplus" not in scrubbed
    assert "api_key=[REDACTED]" in scrubbed
    assert scrubbed.count("[REDACTED]") == 4


def test_client_rotates_keys_across_queries() -> None:
    ring = KeyRing(("key-one", "key-two"), clock=FakeClock())
    used_keys: list[str] = []

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        used_keys.append(str(params["api_key"]))
        return FakeResponse({"organic_results": [{"title": "Ok", "link": "https://example.test"}]})

    client = SerpApiClient(ring, fake_get)
    req = SearchRequest(query="hello", backend=Backend.GOOGLE)

    assert len(client.search(req)) == 1
    assert len(client.search(req)) == 1
    assert used_keys == ["key-one", "key-two"]


def test_client_falls_back_on_quota_error_and_skips_cooling_key_next_query(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ring = KeyRing(("exhausted-key", "healthy-key"), cooldown_s=60.0, clock=FakeClock())
    used_keys: list[str] = []
    responses = [
        FakeResponse({"error": "You have run out of searches."}, status_code=429),
        FakeResponse({"organic_results": [{"title": "R1", "link": "https://example.test/1"}]}),
        FakeResponse({"organic_results": [{"title": "R2", "link": "https://example.test/2"}]}),
    ]

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        used_keys.append(str(params["api_key"]))
        return responses.pop(0)

    client = SerpApiClient(ring, fake_get)
    req = SearchRequest(query="hello", backend=Backend.GOOGLE)

    with caplog.at_level(logging.WARNING):
        first = client.search(req)
        second = client.search(req)

    assert first == (WebResult(url="https://example.test/1", title="R1", content=""),)
    assert second == (WebResult(url="https://example.test/2", title="R2", content=""),)
    assert used_keys == ["exhausted-key", "healthy-key", "healthy-key"]
    assert "exhausted-key" not in caplog.text


def test_client_falls_back_on_non_json_429_and_401() -> None:
    clock = FakeClock()
    ring = KeyRing(("key-one", "key-two", "key-three"), cooldown_s=60.0, clock=clock)
    responses = [
        FakeResponse(
            ValueError("<html>429</html>"), status_code=429, headers={"Retry-After": "90"}
        ),
        FakeResponse(ValueError("Unauthorized"), status_code=401),
        FakeResponse({"organic_results": [{"title": "Ok", "link": "https://example.test"}]}),
    ]

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        return responses.pop(0)

    client = SerpApiClient(ring, fake_get)
    req = SearchRequest(query="hello", backend=Backend.GOOGLE)

    assert client.search(req) == (WebResult(url="https://example.test", title="Ok", content=""),)
    assert ring.order() == ("key-three", "key-one", "key-two")


def test_client_enforces_results_per_page_for_google_images() -> None:
    ring = KeyRing(("key-one",), clock=FakeClock())
    images_payload = {
        "images_results": [
            {
                "title": f"Img {idx}",
                "link": f"https://example.test/p/{idx}",
                "original": f"https://cdn.example.test/{idx}.jpg",
            }
            for idx in range(60)
        ]
    }

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        return FakeResponse(images_payload)

    client = SerpApiClient(ring, fake_get)

    default_capped = client.search(SearchRequest(query="cats", backend=Backend.GOOGLE_IMAGES))
    assert len(default_capped) == 50
    assert isinstance(default_capped[0], ImageResult)

    explicit_capped = client.search(
        SearchRequest(query="cats", backend=Backend.GOOGLE_IMAGES, results_per_page=3)
    )
    assert len(explicit_capped) == 3


def test_client_empty_results_clears_cooldown_without_retrying_other_keys() -> None:
    ring = KeyRing(("k1", "k2"), cooldown_s=60.0, clock=FakeClock())
    ring.mark_failed("k1")
    calls = 0

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        return FakeResponse(
            {
                "search_metadata": {"status": "Success"},
                "search_information": {"organic_results_state": "Fully empty"},
                "error": "Google hasn't returned any results for this query.",
            }
        )

    client = SerpApiClient(ring, fake_get)
    assert client.search(SearchRequest(query="obscure", backend=Backend.GOOGLE)) == ()
    assert calls == 1


def test_client_logs_error_when_all_keys_rejected_without_leaking_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ring = KeyRing(("secret-k1", "secret-k2"), clock=FakeClock())

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        return FakeResponse({"error": f"Invalid key {params['api_key']}"}, status_code=401)

    client = SerpApiClient(ring, fake_get)
    with caplog.at_level(logging.WARNING):
        assert client.search(SearchRequest(query="hello", backend=Backend.GOOGLE)) == ()

    assert any(record.levelno == logging.ERROR for record in caplog.records)
    assert "secret-k1" not in caplog.text
    assert "secret-k2" not in caplog.text


def test_client_logs_and_returns_empty_on_transport_error_without_leaking_any_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ring = KeyRing(("secret-key-xyz", "backup+key"))

    def failing_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        raise TimeoutError(f"timed out requesting ?api_key={params['api_key']} backup%2Bkey")

    client = SerpApiClient(ring, failing_get)
    req = SearchRequest(query="hello", backend=Backend.GOOGLE)

    with caplog.at_level(logging.WARNING):
        results = client.search(req)

    assert results == ()
    assert "secret-key-xyz" not in caplog.text
    assert "backup%2Bkey" not in caplog.text
    assert "api_key=[REDACTED]" in caplog.text


def test_client_handles_non_retryable_upstream_error_without_burning_other_keys(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ring = KeyRing(("key-one", "key-two"), clock=FakeClock())
    calls = 0

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        return FakeResponse({"error": "Missing query `q` parameter."}, status_code=400)

    client = SerpApiClient(ring, fake_get)
    req = SearchRequest(query="hello", backend=Backend.GOOGLE)

    with caplog.at_level(logging.WARNING):
        assert client.search(req) == ()

    assert calls == 1
    assert any(record.levelno == logging.WARNING for record in caplog.records)
