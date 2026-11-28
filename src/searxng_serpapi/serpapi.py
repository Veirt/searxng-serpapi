"""SerpAPI domain types, wire protocol, and client execution."""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, cast
from urllib.parse import quote, urlsplit

from .config import Backend, SafeSearch, TimeRange
from .keys import KeyFailureKind, KeyRing

BASE_URL = "https://serpapi.com/search.json"
# Google web results are always 10 per page; ``start`` is the result offset.
GOOGLE_PAGE_SIZE = 10

_DEFAULT_LOGGER = logging.getLogger(__name__)
_API_KEY_PARAM_RE = re.compile(r"(api_key=)[^&\s\"']+", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class SearchRequest:
    """Normalized query intent sent to SerpAPI."""

    query: str
    backend: Backend = Backend.GOOGLE
    pageno: int = 1
    safesearch: SafeSearch | None = None
    time_range: TimeRange | None = None
    hl: str = ""
    gl: str = ""

    def __post_init__(self) -> None:
        if not self.query.strip():
            raise ValueError("query must not be empty")
        if isinstance(self.pageno, bool) or self.pageno < 1:
            raise ValueError("pageno must be a positive integer")


@dataclass(frozen=True, slots=True)
class WebResult:
    """Normalized web result parsed from SerpAPI ``organic_results``."""

    url: str
    title: str
    content: str = ""


@dataclass(frozen=True, slots=True)
class ImageResult:
    """Normalized image result parsed from SerpAPI ``images_results``."""

    url: str
    img_src: str
    title: str = ""
    thumbnail_src: str = ""
    source: str = ""
    resolution: str = ""


SearchResult = WebResult | ImageResult


@dataclass(frozen=True, slots=True)
class Success:
    """Successful SerpAPI response containing parsed results."""

    results: tuple[SearchResult, ...]


@dataclass(frozen=True, slots=True)
class EmptyResults:
    """Valid SerpAPI response indicating zero matching results."""


@dataclass(frozen=True, slots=True)
class RetryNextKey:
    """Credential or quota failure where another API key may succeed."""

    reason: str
    kind: KeyFailureKind


@dataclass(frozen=True, slots=True)
class UpstreamError:
    """Non-retryable upstream HTTP or payload error."""

    status_code: int
    message: str


ResponseOutcome = Success | EmptyResults | RetryNextKey | UpstreamError


class HttpResponse(Protocol):
    """Minimal HTTP response surface consumed by ``SerpApiClient``."""

    status_code: int

    def json(self) -> object: ...


class HttpGet(Protocol):
    """Callable transport seam for executing SerpAPI HTTP GET requests."""

    def __call__(
        self,
        url: str,
        *,
        params: Mapping[str, str | int],
        timeout: float,
    ) -> HttpResponse: ...


class SerpApiClient:
    """Executes SerpAPI searches across a ``KeyRing`` with structured fallback."""

    def __init__(
        self,
        key_ring: KeyRing,
        http_get: HttpGet,
        *,
        timeout_s: float = 10.0,
        logger: logging.Logger | None = None,
    ) -> None:
        if isinstance(timeout_s, bool) or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a positive finite number")
        self._key_ring = key_ring
        self._http_get = http_get
        self._timeout_s = float(timeout_s)
        self._logger = _DEFAULT_LOGGER if logger is None else logger

    def search(self, request: SearchRequest) -> tuple[SearchResult, ...]:
        """Query SerpAPI using round-robin keys and fallback on key/quota errors."""
        secrets = self._key_ring.keys

        for api_key in self._key_ring.order():
            params = build_query_params(request, api_key)
            try:
                response = self._http_get(
                    BASE_URL,
                    params=params,
                    timeout=self._timeout_s,
                )
            except Exception as exc:
                self._logger.warning(
                    "SerpAPI request failed for backend=%s: %s",
                    request.backend.value,
                    redact_secrets(str(exc) or exc.__class__.__name__, secrets),
                )
                return ()

            payload, json_error = _decode_json(response)
            outcome = classify_response(
                response.status_code,
                payload,
                backend=request.backend,
                json_error=json_error,
            )

            match outcome:
                case Success(results=results):
                    self._key_ring.mark_succeeded(api_key)
                    return results
                case EmptyResults():
                    self._key_ring.mark_succeeded(api_key)
                    return ()
                case RetryNextKey(reason=reason, kind=kind):
                    self._key_ring.mark_failed(api_key, kind=kind)
                    self._logger.warning(
                        "SerpAPI key rejected (%s); trying next key if available",
                        redact_secrets(reason, secrets),
                    )
                    continue
                case UpstreamError(status_code=err_status, message=message):
                    self._logger.warning(
                        "SerpAPI upstream error (status=%d, backend=%s): %s",
                        err_status,
                        request.backend.value,
                        redact_secrets(message, secrets),
                    )
                    return ()

        self._logger.error(
            "All %d SerpAPI key(s) rejected for backend=%s",
            len(self._key_ring),
            request.backend.value,
        )
        return ()


def build_query_params(request: SearchRequest, api_key: str) -> dict[str, str | int]:
    """Encode a ``SearchRequest`` into SerpAPI query parameters."""
    params: dict[str, str | int] = {
        "engine": request.backend.value,
        "q": request.query,
        "api_key": api_key,
    }

    if request.backend is Backend.GOOGLE_IMAGES:
        params["ijn"] = request.pageno - 1
    else:
        params["start"] = (request.pageno - 1) * GOOGLE_PAGE_SIZE

    if request.safesearch is not None:
        params["safe"] = request.safesearch.to_serpapi()
    if request.time_range is not None:
        params["tbs"] = request.time_range.to_tbs()
    if request.hl:
        params["hl"] = request.hl
    if request.gl:
        params["gl"] = request.gl

    return params


def parse_results(payload: Mapping[object, object], backend: Backend) -> tuple[SearchResult, ...]:
    """Parse a SerpAPI JSON payload into normalized domain results."""
    match backend:
        case Backend.GOOGLE:
            return parse_web_results(payload)
        case Backend.GOOGLE_IMAGES:
            return parse_image_results(payload)


def parse_web_results(payload: Mapping[object, object]) -> tuple[SearchResult, ...]:
    """Parse ``organic_results`` from SerpAPI's ``google`` backend."""
    raw_items = _as_object_list(payload.get("organic_results"))
    if raw_items is None:
        return ()

    results: list[SearchResult] = []
    for item in raw_items:
        item_map = _as_mapping(item)
        if item_map is None:
            continue
        url = _http_url(item_map.get("link"))
        title = _clean_str(item_map.get("title"))
        if not url or not title:
            continue
        content = _clean_str(item_map.get("snippet"))
        results.append(WebResult(url=url, title=title, content=content))
    return tuple(results)


def parse_image_results(payload: Mapping[object, object]) -> tuple[SearchResult, ...]:
    """Parse ``images_results`` from SerpAPI's ``google_images`` backend."""
    raw_items = _as_object_list(payload.get("images_results"))
    if raw_items is None:
        return ()

    results: list[SearchResult] = []
    for item in raw_items:
        item_map = _as_mapping(item)
        if item_map is None:
            continue
        url = _http_url(item_map.get("link"))
        img_src = _http_url(item_map.get("original"))
        if not url or not img_src:
            continue

        results.append(
            ImageResult(
                url=url,
                img_src=img_src,
                title=_clean_str(item_map.get("title")),
                thumbnail_src=_http_url(item_map.get("thumbnail")),
                source=_clean_str(item_map.get("source")),
                resolution=_format_resolution(
                    item_map.get("original_width"),
                    item_map.get("original_height"),
                ),
            )
        )
    return tuple(results)


def classify_response(
    status_code: int,
    payload: object,
    *,
    backend: Backend,
    json_error: str | None = None,
) -> ResponseOutcome:
    """Classify an HTTP status and decoded JSON payload into an explicit outcome.

    SerpAPI signals key problems with HTTP status: 401 and 403 for a bad or
    disabled key, 429 for an exhausted hourly rate or monthly quota.
    """
    payload_map = _as_mapping(payload) if json_error is None else None

    if status_code in {401, 403}:
        message = _extract_error(payload_map) or f"HTTP {status_code}"
        return RetryNextKey(reason=redact_secrets(message), kind=KeyFailureKind.AUTH)

    if status_code == 429:
        message = _extract_error(payload_map) or "HTTP 429"
        return RetryNextKey(reason=redact_secrets(message), kind=KeyFailureKind.RATE_LIMIT)

    if json_error is not None:
        if status_code >= 400:
            return UpstreamError(status_code=status_code, message=f"HTTP {status_code}")
        return UpstreamError(
            status_code=status_code,
            message=f"invalid JSON response: {redact_secrets(json_error)}",
        )

    if payload_map is None:
        return UpstreamError(status_code=status_code, message="expected JSON object from SerpAPI")

    error_text = _extract_error(payload_map)
    if error_text:
        if status_code == 200 and _is_empty_success(payload_map):
            return EmptyResults()
        return UpstreamError(status_code=status_code, message=redact_secrets(error_text))

    if status_code >= 400:
        return UpstreamError(status_code=status_code, message=f"HTTP {status_code}")

    return Success(results=parse_results(payload_map, backend))


def redact_secrets(text: str, secrets: Sequence[str] = ()) -> str:
    """Scrub SerpAPI credentials (raw and URL-encoded) from text and log messages."""
    scrubbed = _API_KEY_PARAM_RE.sub(r"\1[REDACTED]", text)
    candidates: set[str] = set()
    for secret in secrets:
        if secret:
            candidates.add(secret)
            candidates.add(quote(secret, safe=""))

    for secret in sorted(candidates, key=len, reverse=True):
        scrubbed = scrubbed.replace(secret, "[REDACTED]")
    return scrubbed


def _is_empty_success(payload_map: Mapping[object, object]) -> bool:
    """Whether SerpAPI reports a finished search that matched nothing.

    SerpAPI returns 200 with an ``error`` string for an empty result set, and
    marks the search as ``Success`` in ``search_metadata``.
    """
    metadata = _as_mapping(payload_map.get("search_metadata"))
    return metadata is not None and metadata.get("status") == "Success"


def _decode_json(response: HttpResponse) -> tuple[object, str | None]:
    try:
        return response.json(), None
    except (ValueError, TypeError) as exc:
        return None, str(exc) or exc.__class__.__name__


def _as_mapping(value: object) -> Mapping[object, object] | None:
    if not isinstance(value, Mapping):
        return None
    return cast(Mapping[object, object], value)


def _as_object_list(value: object) -> list[object] | None:
    if not isinstance(value, list):
        return None
    return cast(list[object], value)


def _clean_str(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    return ""


def _http_url(value: object) -> str:
    if not isinstance(value, str):
        return ""
    candidate = value.strip()
    if not candidate:
        return ""
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return ""
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return candidate
    return ""


def _format_resolution(width: object, height: object) -> str:
    if (
        isinstance(width, int)
        and not isinstance(width, bool)
        and isinstance(height, int)
        and not isinstance(height, bool)
        and width > 0
        and height > 0
    ):
        return f"{width} x {height}"
    return ""


def _extract_error(payload_map: Mapping[object, object] | None) -> str:
    if payload_map is None:
        return ""
    error = payload_map.get("error")
    if isinstance(error, str):
        return error.strip()
    return ""
