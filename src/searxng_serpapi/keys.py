"""Thread-safe round-robin API key ring with failure cooldown tracking."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Sequence
from enum import Enum

DEFAULT_COOLDOWN_S = 60.0
DEFAULT_AUTH_COOLDOWN_S = 3600.0


class KeyFailureKind(str, Enum):
    """Classification of API key rejection causes for cooldown policy."""

    RATE_LIMIT = "rate_limit"
    AUTH = "auth"


def _validate_non_negative_duration(value: float, name: str) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a non-negative finite number")
    return float(value)


class KeyRing:
    """Selects API keys round-robin while deprioritizing keys in cooldown."""

    def __init__(
        self,
        keys: Sequence[str],
        *,
        cooldown_s: float = DEFAULT_COOLDOWN_S,
        auth_cooldown_s: float = DEFAULT_AUTH_COOLDOWN_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        deduped: list[str] = []
        seen: set[str] = set()
        for raw_key in keys:
            key = raw_key.strip()
            if key and key not in seen:
                deduped.append(key)
                seen.add(key)

        if not deduped:
            raise ValueError("KeyRing requires at least one key")

        self._cooldown_s = _validate_non_negative_duration(cooldown_s, "cooldown_s")
        self._auth_cooldown_s = _validate_non_negative_duration(auth_cooldown_s, "auth_cooldown_s")
        self._keys: tuple[str, ...] = tuple(deduped)
        self._key_set: frozenset[str] = frozenset(self._keys)
        self._clock = clock
        self._lock = threading.Lock()
        self._cursor = 0
        self._cooldown_until: dict[str, float] = {}

    @property
    def keys(self) -> tuple[str, ...]:
        """Configured keys in ring order."""
        return self._keys

    def __len__(self) -> int:
        return len(self._keys)

    def __repr__(self) -> str:
        return (
            f"KeyRing(count={len(self._keys)}, "
            f"cooldown_s={self._cooldown_s}, auth_cooldown_s={self._auth_cooldown_s})"
        )

    def order(self) -> tuple[str, ...]:
        """Return candidate keys for one request: healthy round-robin, then cooling."""
        with self._lock:
            now = self._clock()
            count = len(self._keys)
            start = self._cursor % count

            healthy: list[str] = []
            cooling: list[tuple[float, int, str]] = []
            first_healthy_idx: int | None = None

            for offset in range(count):
                idx = (start + offset) % count
                key = self._keys[idx]
                until = self._cooldown_until.get(key)
                if until is not None and until > now:
                    cooling.append((until, offset, key))
                else:
                    self._cooldown_until.pop(key, None)
                    if first_healthy_idx is None:
                        first_healthy_idx = idx
                    healthy.append(key)

            self._cursor = ((start if first_healthy_idx is None else first_healthy_idx) + 1) % count
            cooling.sort(key=lambda item: (item[0], item[1]))
            return tuple(healthy) + tuple(key for _, _, key in cooling)

    def mark_failed(
        self,
        key: str,
        *,
        kind: KeyFailureKind = KeyFailureKind.RATE_LIMIT,
        retry_after_s: float | None = None,
    ) -> float:
        """Put ``key`` in cooldown so healthy keys are tried first; return applied seconds."""
        if key not in self._key_set:
            return 0.0

        duration = self._resolve_cooldown(kind=kind, retry_after_s=retry_after_s)
        if duration <= 0:
            return 0.0

        with self._lock:
            until = self._clock() + duration
            existing = self._cooldown_until.get(key)
            if existing is not None and existing >= until:
                return 0.0
            self._cooldown_until[key] = until
            return duration

    def mark_succeeded(self, key: str) -> None:
        """Clear any cooldown state for ``key`` after a successful response."""
        if key not in self._key_set:
            return
        with self._lock:
            self._cooldown_until.pop(key, None)

    def _resolve_cooldown(
        self,
        *,
        kind: KeyFailureKind,
        retry_after_s: float | None,
    ) -> float:
        if (
            retry_after_s is not None
            and not isinstance(retry_after_s, bool)
            and math.isfinite(retry_after_s)
            and retry_after_s >= 0
        ):
            return float(retry_after_s)
        if kind is KeyFailureKind.AUTH:
            return max(self._cooldown_s, self._auth_cooldown_s)
        return self._cooldown_s
