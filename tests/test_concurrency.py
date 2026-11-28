from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from searxng_serpapi import SXNGPlugin
from searxng_serpapi.config import Backend
from searxng_serpapi.keys import KeyFailureKind, KeyRing
from searxng_serpapi.plugin import SearxHost
from searxng_serpapi.serpapi import (
    HttpResponse,
    SearchRequest,
    SearchResult,
    SerpApiClient,
    WebResult,
)


class FakeResponse:
    def __init__(self, payload: object, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers: dict[str, str] = {}

    def json(self) -> object:
        return self._payload


class ThreadSafeFakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self._lock = threading.Lock()
        self._now = initial

    def __call__(self) -> float:
        with self._lock:
            return self._now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._now += seconds


class ConcurrencyRecorder:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active = 0
        self.peak = 0

    def enter(self) -> None:
        with self._lock:
            self.active += 1
            if self.active > self.peak:
                self.peak = self.active

    def exit(self) -> None:
        with self._lock:
            self.active -= 1


def test_keyring_is_thread_safe_under_concurrent_rotation_and_cooldowns() -> None:
    clock = ThreadSafeFakeClock()
    ring = KeyRing(["k1", "k2", "k3", "k4"], cooldown_s=30.0, clock=clock)
    ring.mark_failed("k1", kind=KeyFailureKind.RATE_LIMIT)

    barrier = threading.Barrier(4)
    recorder = ConcurrencyRecorder()

    def inspect_while_cooling(_: int) -> list[tuple[str, ...]]:
        recorder.enter()
        try:
            barrier.wait(timeout=5.0)
            orders: list[tuple[str, ...]] = []
            for _ in range(25):
                order = ring.order()
                assert len(order) == 4
                assert set(order) == {"k1", "k2", "k3", "k4"}
                assert order[-1] == "k1"
                orders.append(order)
            return orders
        finally:
            recorder.exit()

    with ThreadPoolExecutor(max_workers=4) as pool:
        cooling_orders = list(pool.map(inspect_while_cooling, range(4)))

    assert recorder.peak >= 2
    assert all(len(batch) == 25 for batch in cooling_orders)

    clock.advance(31.0)
    recovered_barrier = threading.Barrier(4)

    def inspect_after_recovery(_: int) -> list[str]:
        recovered_barrier.wait(timeout=5.0)
        return [ring.order()[0] for _ in range(12)]

    with ThreadPoolExecutor(max_workers=4) as pool:
        first_keys = [key for batch in pool.map(inspect_after_recovery, range(4)) for key in batch]

    assert set(first_keys) == {"k1", "k2", "k3", "k4"}


def test_concurrent_client_search_handles_one_of_n_key_failure_in_flight(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = ThreadSafeFakeClock()
    ring = KeyRing(["k1", "k2", "k3", "k4"], cooldown_s=60.0, clock=clock)
    first_wave_barrier = threading.Barrier(4)
    recorder = ConcurrencyRecorder()
    call_lock = threading.Lock()
    entered_first_wave = 0
    failed_once = False

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        nonlocal entered_first_wave, failed_once
        api_key = str(params["api_key"])
        with call_lock:
            is_first_wave = entered_first_wave < 4
            if is_first_wave:
                entered_first_wave += 1

        recorder.enter()
        try:
            if is_first_wave:
                first_wave_barrier.wait(timeout=5.0)
                with call_lock:
                    if api_key == "k1" and not failed_once:
                        failed_once = True
                        return FakeResponse({"error": "rate limit"}, status_code=429)
            return FakeResponse(
                {"organic_results": [{"title": f"Hit {api_key}", "link": "https://example.test"}]}
            )
        finally:
            recorder.exit()

    client = SerpApiClient(ring, fake_get)
    req = SearchRequest(query="parallel", backend=Backend.GOOGLE)

    def run_search(_: int) -> tuple[SearchResult, ...]:
        return client.search(req)

    with caplog.at_level(logging.WARNING), ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run_search, range(4)))

    assert recorder.peak >= 2
    assert all(len(items) == 1 and isinstance(items[0], WebResult) for items in results)
    assert ring.order()[-1] == "k1"
    assert "k1" not in caplog.text


def test_concurrent_post_search_configures_score_metric_once_without_reset() -> None:
    counters: dict[tuple[str, ...], int] = {}
    configure_calls = 0
    storage_lock = threading.Lock()

    class CounterStorage:
        def configure(self, *labels: str) -> None:
            nonlocal configure_calls
            with storage_lock:
                configure_calls += 1
                counters[labels] = 0

    class Metrics:
        counter_storage = CounterStorage()

        def counter(self, *labels: str) -> int:
            with storage_lock:
                return counters[labels]

    wave1_barrier = threading.Barrier(4)
    recorder = ConcurrencyRecorder()
    wave_lock = threading.Lock()
    wave1_count = 0

    def fake_get(url: str, *, params: Mapping[str, str | int], timeout: float) -> HttpResponse:
        nonlocal wave1_count
        with wave_lock:
            in_wave1 = wave1_count < 4
            if in_wave1:
                wave1_count += 1
        recorder.enter()
        try:
            if in_wave1:
                wave1_barrier.wait(timeout=5.0)
            return FakeResponse(
                {"organic_results": [{"title": "Hit", "link": "https://example.test"}]}
            )
        finally:
            recorder.exit()

    host = SearxHost(http_get=fake_get, metrics=Metrics())
    plugin = SXNGPlugin(SimpleNamespace(active=True), host=host)
    assert plugin.configure({"api_keys": ["k1", "k2"]}, environ={}) is True

    def run_search(_: int) -> list[object]:
        search = SimpleNamespace(
            search_query=SimpleNamespace(query="concurrent", pageno=1, categories=["general"]),
            result_container=SimpleNamespace(redirect_url=None, paging=False),
        )
        return plugin.post_search(None, search)

    with ThreadPoolExecutor(max_workers=4) as pool:
        outputs = list(pool.map(run_search, range(4)))

    assert recorder.peak >= 2
    assert all(len(items) == 1 for items in outputs)
    assert configure_calls == 1

    counters[("engine", "plugin: serpapi", "score")] = 7
    with ThreadPoolExecutor(max_workers=4) as pool:
        outputs2 = list(pool.map(run_search, range(4)))

    assert all(len(items) == 1 for items in outputs2)
    assert configure_calls == 1
    assert counters[("engine", "plugin: serpapi", "score")] == 7
