from __future__ import annotations

import importlib
from collections.abc import Mapping
from dataclasses import dataclass
from types import SimpleNamespace

from searxng_serpapi import SXNGPlugin
from searxng_serpapi.plugin import SearxHost
from searxng_serpapi.serpapi import HttpResponse


class FakeResponse:
    def __init__(self, payload: object, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers: dict[str, str] = {}

    def json(self) -> object:
        return self._payload


def _plugin_entry(active: bool = True) -> SimpleNamespace:
    return SimpleNamespace(active=active)


def test_plugin_import_and_init_outside_searxng() -> None:
    package = importlib.import_module("searxng_serpapi")
    assert package.SXNGPlugin is SXNGPlugin
    plugin = SXNGPlugin(_plugin_entry(active=True), host=SearxHost(settings=None))
    assert plugin.id == "serpapi"
    assert plugin.configured is False
    assert plugin.config is None
    assert plugin.init(app=None) is False
    assert plugin.post_search(None, SimpleNamespace()) == []


def test_init_rejects_non_mapping_serpapi_settings() -> None:
    plugin = SXNGPlugin(_plugin_entry(active=True), host=SearxHost(settings={"serpapi": "invalid"}))
    assert plugin.init(app=None) is False
    assert plugin.configured is False


def test_configure_is_atomic_on_invalid_reconfiguration() -> None:
    plugin = SXNGPlugin(_plugin_entry(active=True))
    assert plugin.configure({"api_key": "valid-key"}, environ={}) is True
    assert plugin.configured is True

    assert plugin.configure({"backend": "invalid-backend"}, environ={}) is False
    assert plugin.configured is False
    assert plugin.config is None


def test_post_search_skips_external_bang_redirects_and_blank_queries() -> None:
    plugin = SXNGPlugin(_plugin_entry(active=True))
    calls = 0

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        return FakeResponse({"organic_results": []})

    assert plugin.configure({"api_key": "k"}, environ={}, http_get=fake_get) is True

    redirect_search = SimpleNamespace(
        search_query=SimpleNamespace(query="!ddg hello", pageno=1, categories=["general"]),
        result_container=SimpleNamespace(
            redirect_url="https://duckduckgo.com/?q=hello", paging=False
        ),
    )
    blank_search = SimpleNamespace(
        search_query=SimpleNamespace(query="   ", pageno=1, categories=["general"]),
        result_container=SimpleNamespace(redirect_url=None, paging=False),
    )

    assert plugin.post_search(None, redirect_search) == []
    assert plugin.post_search(None, blank_search) == []
    assert calls == 0


def test_post_search_does_not_enable_paging_on_empty_or_error_results() -> None:
    plugin = SXNGPlugin(_plugin_entry(active=True))

    def empty_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        return FakeResponse({"organic_results": []})

    assert plugin.configure({"api_key": "k"}, environ={}, http_get=empty_get) is True

    rc = SimpleNamespace(redirect_url=None, paging=False)
    search = SimpleNamespace(
        search_query=SimpleNamespace(query="nothing", pageno=1, categories=["general"]),
        result_container=rc,
    )
    assert plugin.post_search(None, search) == []
    assert rc.paging is False


def test_post_search_respects_safe_search_disabled() -> None:
    plugin = SXNGPlugin(_plugin_entry(active=True))
    captured: list[dict[str, str | int]] = []

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        captured.append(dict(params))
        return FakeResponse({"organic_results": [{"title": "Hit", "link": "https://example.test"}]})

    assert (
        plugin.configure({"api_key": "k", "safe_search": False}, environ={}, http_get=fake_get)
        is True
    )
    search = SimpleNamespace(
        search_query=SimpleNamespace(query="q", pageno=1, categories=["general"], safesearch=2),
        result_container=SimpleNamespace(redirect_url=None, paging=False),
    )
    assert len(plugin.post_search(None, search)) == 1
    assert "safe" not in captured[0]


def test_post_search_forwards_filters_locale_with_script_and_sets_paging() -> None:
    plugin = SXNGPlugin(_plugin_entry(active=True))
    captured_params: list[dict[str, str | int]] = []

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        captured_params.append(dict(params))
        if params["engine"] == "google_images":
            return FakeResponse(
                {
                    "images_results": [
                        {
                            "title": "Cat",
                            "link": "https://example.test/page",
                            "original": "https://cdn.example.test/cat.jpg",
                            "thumbnail": "https://cdn.example.test/cat-thumb.jpg",
                            "source": "Example",
                            "original_width": 800,
                            "original_height": 600,
                        }
                    ]
                }
            )
        return FakeResponse(
            {
                "organic_results": [
                    {
                        "title": "Result",
                        "link": "https://example.test/doc",
                        "snippet": "Summary",
                    }
                ]
            }
        )

    assert (
        plugin.configure(
            {"api_key": "k", "backend": "auto", "language": "en", "country": "us"},
            environ={},
            http_get=fake_get,
        )
        is True
    )

    web_rc = SimpleNamespace(redirect_url=None, paging=False)
    web_search = SimpleNamespace(
        search_query=SimpleNamespace(
            query="python",
            pageno=2,
            categories=["general"],
            safesearch=2,
            time_range="month",
            lang="zh-Hant-TW",
        ),
        result_container=web_rc,
    )
    web_results = plugin.post_search(None, web_search)

    assert web_rc.paging is True
    assert web_results == [
        {
            "url": "https://example.test/doc",
            "title": "Result",
            "content": "Summary",
        }
    ]
    assert captured_params[0] == {
        "engine": "google",
        "q": "python",
        "api_key": "k",
        "start": 10,
        "safe": "active",
        "tbs": "qdr:m",
        "hl": "zh-tw",
        "gl": "tw",
    }

    sr_search = SimpleNamespace(
        search_query=SimpleNamespace(
            query="belgrade",
            pageno=1,
            categories=["general"],
            lang="sr-Latn-RS",
        ),
        result_container=SimpleNamespace(redirect_url=None, paging=False),
    )
    plugin.post_search(None, sr_search)
    assert captured_params[1]["hl"] == "sr-rs"
    assert captured_params[1]["gl"] == "rs"

    img_rc = SimpleNamespace(redirect_url=None, paging=False)
    img_search = SimpleNamespace(
        search_query=SimpleNamespace(
            query="cats",
            pageno=3,
            categories=["images"],
            safesearch=0,
            time_range=None,
            lang="all",
        ),
        result_container=img_rc,
    )
    img_results = plugin.post_search(None, img_search)

    assert img_rc.paging is True
    assert img_results == [
        {
            "template": "images.html",
            "url": "https://example.test/page",
            "title": "Cat",
            "img_src": "https://cdn.example.test/cat.jpg",
            "thumbnail_src": "https://cdn.example.test/cat-thumb.jpg",
            "source": "Example",
            "resolution": "800 x 600",
        }
    ]
    assert captured_params[2] == {
        "engine": "google_images",
        "q": "cats",
        "api_key": "k",
        "ijn": 2,
        "safe": "off",
        "hl": "en",
        "gl": "us",
    }


def test_post_search_prefers_parsed_searx_locale_over_lang_string() -> None:
    plugin = SXNGPlugin(_plugin_entry(active=True))
    captured: list[dict[str, str | int]] = []

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        captured.append(dict(params))
        return FakeResponse({"organic_results": [{"title": "Hit", "link": "https://example.test"}]})

    assert plugin.configure({"api_key": "k", "country": "us"}, environ={}, http_get=fake_get)

    def search_with(locale: object) -> SimpleNamespace:
        return SimpleNamespace(
            search_query=SimpleNamespace(
                query="q", pageno=1, categories=["general"], lang="ignored", locale=locale
            ),
            result_container=SimpleNamespace(redirect_url=None, paging=False),
        )

    plugin.post_search(None, search_with(SimpleNamespace(language="en", territory="GB")))
    plugin.post_search(None, search_with(SimpleNamespace(language="fr", territory=None)))

    assert (captured[0]["hl"], captured[0]["gl"]) == ("en-gb", "gb")
    assert (captured[1]["hl"], captured[1]["gl"]) == ("fr", "us")


def test_post_search_uses_typed_searx_result_types_and_registers_score_metric() -> None:
    @dataclass
    class FakeMainResult:
        url: str
        title: str
        content: str

    @dataclass
    class FakeImage:
        url: str
        title: str
        img_src: str
        thumbnail_src: str
        source: str
        resolution: str

    counters: dict[tuple[str, ...], int] = {}

    class CounterStorage:
        def configure(self, *labels: str) -> None:
            counters[labels] = 0

    class Metrics:
        counter_storage = CounterStorage()

        def counter(self, *labels: str) -> int:
            return counters[labels]

    class ResultTypes:
        MainResult = FakeMainResult
        Image = FakeImage

    def fake_network_get(
        url: str, *, params: Mapping[str, str | int], timeout: float
    ) -> HttpResponse:
        if params["engine"] == "google_images":
            return FakeResponse(
                {
                    "images_results": [
                        {
                            "title": "Pic",
                            "link": "https://example.test/p",
                            "original": "https://cdn.example.test/p.jpg",
                            "thumbnail": "https://cdn.example.test/t.jpg",
                            "source": "Src",
                            "original_width": 640,
                            "original_height": 480,
                        }
                    ]
                }
            )
        return FakeResponse(
            {"organic_results": [{"title": "Typed", "link": "https://example.test"}]}
        )

    host = SearxHost(
        settings={"serpapi": {"api_key": "settings-key"}},
        http_get=fake_network_get,
        metrics=Metrics(),
        result_types=ResultTypes(),
    )

    plugin = SXNGPlugin(_plugin_entry(active=True), host=host)
    assert plugin.init(app=None) is True

    web_search = SimpleNamespace(
        search_query=SimpleNamespace(query="typed", pageno=1, categories=["general"]),
        result_container=SimpleNamespace(redirect_url=None, paging=False),
    )
    assert plugin.post_search(None, web_search) == [
        FakeMainResult(url="https://example.test", title="Typed", content="")
    ]

    img_search = SimpleNamespace(
        search_query=SimpleNamespace(query="pic", pageno=1, categories=["images"]),
        result_container=SimpleNamespace(redirect_url=None, paging=False),
    )
    assert plugin.post_search(None, img_search) == [
        FakeImage(
            url="https://example.test/p",
            title="Pic",
            img_src="https://cdn.example.test/p.jpg",
            thumbnail_src="https://cdn.example.test/t.jpg",
            source="Src",
            resolution="640 x 480",
        )
    ]

    counters[("engine", "plugin: serpapi", "score")] = 5
    # Calling post_search again must not reset the existing score counter.
    plugin.post_search(None, web_search)
    assert counters[("engine", "plugin: serpapi", "score")] == 5
