"""Configuration schema, enums, and boundary parsing for ``searxng_serpapi``."""

from __future__ import annotations

import json
import logging
import math
import os
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import cast

DEFAULT_WEB_RESULTS_PER_PAGE = 10
DEFAULT_IMAGE_RESULTS_PER_PAGE = 50

_DEFAULT_LOGGER = logging.getLogger(__name__)
_KNOWN_CONFIG_KEYS = frozenset(
    {
        "api_keys",
        "api_key",
        "backend",
        "results_per_page",
        "timeout",
        "key_cooldown",
        "language",
        "country",
        "safe_search",
    }
)


class ConfigError(ValueError):
    """Raised when SerpAPI plugin configuration violates an invariant."""


class Backend(str, Enum):
    """Supported SerpAPI search backends."""

    GOOGLE = "google"
    GOOGLE_IMAGES = "google_images"

    @property
    def default_results_per_page(self) -> int:
        """Default page size for this SerpAPI backend."""
        match self:
            case Backend.GOOGLE:
                return DEFAULT_WEB_RESULTS_PER_PAGE
            case Backend.GOOGLE_IMAGES:
                return DEFAULT_IMAGE_RESULTS_PER_PAGE


class BackendSelection(str, Enum):
    """Configured backend routing policy for SearXNG queries."""

    AUTO = "auto"
    GOOGLE = "google"
    GOOGLE_IMAGES = "google_images"

    def resolve(self, categories: Collection[str]) -> Backend:
        """Resolve the SerpAPI backend for a query's SearXNG categories."""
        match self:
            case BackendSelection.AUTO:
                return Backend.GOOGLE_IMAGES if "images" in categories else Backend.GOOGLE
            case BackendSelection.GOOGLE:
                return Backend.GOOGLE
            case BackendSelection.GOOGLE_IMAGES:
                return Backend.GOOGLE_IMAGES


class TimeRange(str, Enum):
    """SearXNG time-range filters supported by SerpAPI Google backends."""

    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"

    def to_tbs(self) -> str:
        """Map a SearXNG time range to Google's ``tbs`` parameter."""
        match self:
            case TimeRange.DAY:
                return "qdr:d"
            case TimeRange.WEEK:
                return "qdr:w"
            case TimeRange.MONTH:
                return "qdr:m"
            case TimeRange.YEAR:
                return "qdr:y"


class SafeSearch(IntEnum):
    """SearXNG safe-search levels (0 = off, 1 = moderate, 2 = strict)."""

    OFF = 0
    MODERATE = 1
    STRICT = 2

    def to_serpapi(self) -> str:
        """Map a SearXNG safe-search level to SerpAPI's ``safe`` parameter."""
        return "off" if self is SafeSearch.OFF else "active"


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_finite_number(value: object, *, minimum: float, inclusive: bool) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if not math.isfinite(value):
        return False
    return value >= minimum if inclusive else value > minimum


def _is_valid_country(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if not value:
        return True
    return len(value) == 2 and value.isascii() and value.isalpha() and value.islower()


@dataclass(frozen=True, slots=True)
class SerpApiConfig:
    """Validated immutable configuration for ``SXNGPlugin``."""

    api_keys: tuple[str, ...] = field(repr=False)
    backend: BackendSelection = BackendSelection.AUTO
    results_per_page: int | None = None
    timeout_s: float = 10.0
    key_cooldown_s: float = 60.0
    language: str = ""
    country: str = ""
    safe_search: bool = True

    def __post_init__(self) -> None:
        if not self.api_keys or any(not key.strip() for key in self.api_keys):
            raise ConfigError("at least one non-empty SerpAPI key is required")
        if len(set(self.api_keys)) != len(self.api_keys):
            raise ConfigError("api_keys must not contain duplicate keys")
        if self.results_per_page is not None and not _is_positive_int(self.results_per_page):
            raise ConfigError("results_per_page must be a positive integer")
        if not _is_finite_number(self.timeout_s, minimum=0.0, inclusive=False):
            raise ConfigError("timeout must be a positive finite number")
        if not _is_finite_number(self.key_cooldown_s, minimum=0.0, inclusive=True):
            raise ConfigError("key_cooldown must be a non-negative finite number")
        if not _is_valid_country(self.country):
            raise ConfigError("country must be a two-letter lowercase ISO country code")


def parse_config(
    settings_block: Mapping[str, object],
    environ: Mapping[str, str] | None = None,
) -> SerpApiConfig:
    """Validate and construct a ``SerpApiConfig`` from SearXNG settings and env."""
    env = os.environ if environ is None else environ

    return SerpApiConfig(
        api_keys=_resolve_api_keys(settings_block, env),
        backend=_parse_backend(settings_block.get("backend")),
        results_per_page=_parse_results_per_page(settings_block.get("results_per_page")),
        timeout_s=_parse_positive_float(settings_block.get("timeout", 10.0), "timeout"),
        key_cooldown_s=_parse_non_negative_float(
            settings_block.get("key_cooldown", 60.0), "key_cooldown"
        ),
        language=_parse_language(settings_block.get("language")),
        country=_parse_country(settings_block.get("country")),
        safe_search=_parse_bool(settings_block.get("safe_search", True), "safe_search"),
    )


def load_config(
    settings_block: Mapping[str, object],
    environ: Mapping[str, str] | None = None,
    *,
    logger: logging.Logger | None = None,
) -> SerpApiConfig | None:
    """Return a validated ``SerpApiConfig`` or log a warning and return ``None``."""
    log = _DEFAULT_LOGGER if logger is None else logger
    unknown_keys = sorted(key for key in settings_block if key not in _KNOWN_CONFIG_KEYS)
    if unknown_keys:
        log.warning("Ignoring unknown SerpAPI config key(s): %s", ", ".join(unknown_keys))

    try:
        return parse_config(settings_block, environ=environ)
    except ConfigError as exc:
        log.warning("SerpAPI plugin disabled: %s", exc)
        return None


def _resolve_api_keys(
    settings_block: Mapping[str, object],
    environ: Mapping[str, str],
) -> tuple[str, ...]:
    api_keys = _parse_api_keys_field(settings_block.get("api_keys"), field_name="api_keys")
    if api_keys:
        return api_keys

    api_keys = _parse_scalar_or_json_keys(settings_block.get("api_key"), field_name="api_key")
    if api_keys:
        return api_keys

    api_keys = _parse_scalar_or_json_keys(
        environ.get("SERPAPI_API_KEY"), field_name="SERPAPI_API_KEY"
    )
    if api_keys:
        return api_keys

    raise ConfigError(
        "missing SerpAPI API key; set serpapi.api_keys, serpapi.api_key, or SERPAPI_API_KEY"
    )


def _as_object_list(value: object) -> list[object] | None:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        return None
    return list(cast(Sequence[object], value))


def _parse_api_keys_field(value: object, *, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()

    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return ()
        return _parse_json_key_array(stripped, field_name=field_name)

    items = _as_object_list(value)
    if items is None:
        raise ConfigError(f"{field_name} must be a list of strings")
    return _normalize_key_items(items, field_name=field_name)


def _parse_scalar_or_json_keys(value: object, *, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()

    if isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            return ()
        if normalized.startswith("["):
            return _parse_json_key_array(normalized, field_name=field_name)
        return (normalized,)

    items = _as_object_list(value)
    if items is None:
        raise ConfigError(f"{field_name} must be a string or list of strings")
    return _normalize_key_items(items, field_name=field_name)


def _parse_json_key_array(raw_json: str, *, field_name: str) -> tuple[str, ...]:
    try:
        decoded: object = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{field_name} must be a valid JSON array of strings") from exc

    items = _as_object_list(decoded)
    if items is None:
        raise ConfigError(f"{field_name} must be a JSON array of strings")
    return _normalize_key_items(items, field_name=field_name)


def _normalize_key_items(items: Sequence[object], *, field_name: str) -> tuple[str, ...]:
    keys: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            raise ConfigError(f"{field_name} entries must be strings")
        key = item.strip()
        if key and key not in seen:
            keys.append(key)
            seen.add(key)
    return tuple(keys)


def _parse_backend(raw: object) -> BackendSelection:
    if raw is None:
        return BackendSelection.AUTO
    if not isinstance(raw, str):
        raise ConfigError(f"unsupported SerpAPI backend: {raw!r}")
    normalized = raw.strip()
    if not normalized:
        return BackendSelection.AUTO
    try:
        return BackendSelection(normalized)
    except ValueError as exc:
        raise ConfigError(f"unsupported SerpAPI backend: {raw!r}") from exc


def _parse_results_per_page(raw: object) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            number = int(stripped)
        except ValueError as exc:
            raise ConfigError("results_per_page must be a positive integer") from exc
    elif isinstance(raw, int) and not isinstance(raw, bool):
        number = raw
    else:
        raise ConfigError("results_per_page must be a positive integer")

    if number < 1:
        raise ConfigError("results_per_page must be a positive integer")
    return number


def _parse_positive_float(raw: object, name: str) -> float:
    value = _parse_float(raw, name)
    if value <= 0:
        raise ConfigError(f"{name} must be > 0")
    return value


def _parse_non_negative_float(raw: object, name: str) -> float:
    value = _parse_float(raw, name)
    if value < 0:
        raise ConfigError(f"{name} must be >= 0")
    return value


def _parse_float(raw: object, name: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ConfigError(f"{name} must be a finite number")
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a finite number") from exc
    if not math.isfinite(value):
        raise ConfigError(f"{name} must be a finite number")
    return value


def _parse_language(raw: object) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ConfigError("language must be a string")
    return raw.strip().lower().replace("_", "-")


def _parse_country(raw: object) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ConfigError("country must be a two-letter ISO country code")
    country = raw.strip().lower()
    if country and (len(country) != 2 or not country.isascii() or not country.isalpha()):
        raise ConfigError("country must be a two-letter ISO country code")
    return country


def _parse_bool(raw: object, name: str) -> bool:
    if not isinstance(raw, bool):
        raise ConfigError(f"{name} must be a boolean")
    return raw
