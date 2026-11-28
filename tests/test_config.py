from __future__ import annotations

import logging

import pytest

from searxng_serpapi.config import (
    BackendSelection,
    ConfigError,
    SerpApiConfig,
    load_config,
    parse_config,
)


def test_parse_config_key_precedence() -> None:
    env = {
        "SERPAPI_API_KEYS": '["env-one", "env-two", "env-one"]',
        "SERPAPI_API_KEY": "env-single",
    }

    cfg_list = parse_config(
        {"api_keys": [" cfg-one ", "", "cfg-two", "cfg-one"], "api_key": "single"},
        environ=env,
    )
    assert cfg_list.api_keys == ("cfg-one", "cfg-two")

    cfg_single = parse_config({"api_key": "  single  "}, environ=env)
    assert cfg_single.api_keys == ("single",)

    cfg_env_list = parse_config({}, environ=env)
    assert cfg_env_list.api_keys == ("env-one", "env-two")

    cfg_env_single = parse_config({}, environ={"SERPAPI_API_KEY": "env-single"})
    assert cfg_env_single.api_keys == ("env-single",)


def test_parse_config_validates_all_fields_and_redacts_repr() -> None:
    cfg = parse_config(
        {
            "api_key": "secret-key",
            "backend": "google_images",
            "results_per_page": 25,
            "timeout": 3.5,
            "key_cooldown": 15,
            "language": "zh_TW",
            "country": "US",
            "safe_search": False,
        },
        environ={},
    )

    assert cfg.backend is BackendSelection.GOOGLE_IMAGES
    assert cfg.results_per_page == 25
    assert cfg.timeout_s == 3.5
    assert cfg.key_cooldown_s == 15.0
    assert cfg.language == "zh-tw"
    assert cfg.country == "us"
    assert cfg.safe_search is False
    assert "secret-key" not in repr(cfg)


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"api_key": "   "},
        {"api_keys": "[broken-json"},
        {"api_keys": '"scalar-json-string"'},
        {"api_keys": ["valid", 123]},
        {"api_keys": 123},
        {"api_key": 123},
        {"api_key": "k", "backend": "bing"},
        {"api_key": "k", "backend": 123},
        {"api_key": "k", "results_per_page": 0},
        {"api_key": "k", "results_per_page": "0"},
        {"api_key": "k", "results_per_page": True},
        {"api_key": "k", "results_per_page": 2.5},
        {"api_key": "k", "results_per_page": -1},
        {"api_key": "k", "results_per_page": "abc"},
        {"api_key": "k", "timeout": True},
        {"api_key": "k", "timeout": 0},
        {"api_key": "k", "timeout": -5},
        {"api_key": "k", "timeout": float("nan")},
        {"api_key": "k", "timeout": float("inf")},
        {"api_key": "k", "key_cooldown": -1},
        {"api_key": "k", "key_cooldown": float("nan")},
        {"api_key": "k", "country": "United States"},
        {"api_key": "k", "language": 42},
        {"api_key": "k", "safe_search": "yes"},
    ],
)
def test_parse_config_rejects_invalid_settings(settings: dict[str, object]) -> None:
    with pytest.raises(ConfigError):
        parse_config(settings, environ={})


def test_parse_config_rejects_malformed_env_key_array() -> None:
    with pytest.raises(ConfigError):
        parse_config({}, environ={"SERPAPI_API_KEYS": "[broken-json"})
    with pytest.raises(ConfigError):
        parse_config({}, environ={"SERPAPI_API_KEYS": '"not-a-list"'})


def test_serpapi_config_enforces_direct_construction_invariants() -> None:
    with pytest.raises(ConfigError):
        SerpApiConfig(api_keys=("k1", "k1"))

    with pytest.raises(ConfigError):
        SerpApiConfig(api_keys=("k1",), country="US")

    with pytest.raises(ConfigError):
        SerpApiConfig(api_keys=("k1",), country="usa")


def test_load_config_logs_warning_without_leaking_key_and_returns_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        cfg = load_config({"api_key": "super-secret-value", "timeout": -1}, environ={})

    assert cfg is None
    assert any(record.levelno == logging.WARNING for record in caplog.records)
    assert "super-secret-value" not in caplog.text


def test_load_config_warns_on_unknown_keys_without_logging_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        cfg = load_config(
            {"api_key": "k1", "secret_extra": "do-not-log-this-value", "typo_opt": 123},
            environ={},
        )

    assert cfg is not None
    assert "secret_extra" in caplog.text
    assert "typo_opt" in caplog.text
    assert "do-not-log-this-value" not in caplog.text
