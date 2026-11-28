from __future__ import annotations

import pytest

from searxng_serpapi.keys import KeyFailureKind, KeyRing


class FakeClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_keyring_deduplicates_and_rotates_round_robin() -> None:
    ring = KeyRing(["k1", "k2", "k1", "k3"], clock=FakeClock())

    assert ring.keys == ("k1", "k2", "k3")
    assert ring.order() == ("k1", "k2", "k3")
    assert ring.order() == ("k2", "k3", "k1")
    assert ring.order() == ("k3", "k1", "k2")
    assert "k1" not in repr(ring)


def test_keyring_deprioritizes_cooling_keys_and_recovers_after_cooldown() -> None:
    clock = FakeClock()
    ring = KeyRing(["k1", "k2", "k3"], cooldown_s=30.0, clock=clock)

    applied = ring.mark_failed("k1")
    assert applied == 30.0
    assert ring.order() == ("k2", "k3", "k1")
    assert ring.order() == ("k3", "k2", "k1")

    clock.advance(31.0)
    orders = [ring.order()[0] for _ in range(3)]
    assert set(orders) == {"k1", "k2", "k3"}


def test_keyring_orders_all_cooling_keys_by_soonest_expiry() -> None:
    clock = FakeClock()
    ring = KeyRing(["k1", "k2"], cooldown_s=30.0, clock=clock)

    ring.mark_failed("k1", kind=KeyFailureKind.AUTH)
    ring.mark_failed("k2", kind=KeyFailureKind.RATE_LIMIT)

    assert ring.order() == ("k2", "k1")

    ring.mark_succeeded("k1")
    assert ring.order()[0] == "k1"


def test_keyring_distinguishes_auth_and_rate_limit_cooldowns_with_negative_clock() -> None:
    clock = FakeClock(initial=-1000.0)
    ring = KeyRing(["k1", "k2"], cooldown_s=30.0, auth_cooldown_s=3600.0, clock=clock)

    assert ring.mark_failed("k1", kind=KeyFailureKind.AUTH) == 3600.0
    assert ring.mark_failed("k2", kind=KeyFailureKind.RATE_LIMIT) == 30.0
    assert ring.order() == ("k2", "k1")

    clock.advance(35.0)
    assert ring.order() == ("k2", "k1")


def test_keyring_preserves_longer_existing_cooldown() -> None:
    clock = FakeClock()
    ring = KeyRing(["k1", "k2"], cooldown_s=30.0, auth_cooldown_s=3600.0, clock=clock)

    assert ring.mark_failed("k1", kind=KeyFailureKind.AUTH) == 3600.0
    assert ring.mark_failed("k1", kind=KeyFailureKind.RATE_LIMIT) == 0.0

    clock.advance(100.0)
    assert ring.order() == ("k2", "k1")


def test_keyring_validates_inputs() -> None:
    with pytest.raises(ValueError, match="at least one key"):
        KeyRing(["", "   "])

    with pytest.raises(ValueError, match="cooldown_s"):
        KeyRing(["k1"], cooldown_s=-1.0)

    with pytest.raises(ValueError, match="auth_cooldown_s"):
        KeyRing(["k1"], auth_cooldown_s=float("nan"))
