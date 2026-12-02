from datetime import timedelta
from pathlib import Path

import pytest

from cloudflare_gfwlist_import.config import (
    DEFAULT_GFWLIST_URL,
    DEFAULT_ROUTE_COMMENT,
    ConfigError,
    load_settings,
    parse_duration,
)

TUNNEL_ID = "f70ff985-a4ef-4643-bbbc-4a0ed4fc8415"
REQUIRED = {
    "CLOUDFLARE_API_TOKEN": "secret-token-value",
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "CLOUDFLARE_TUNNEL_ID": TUNNEL_ID,
}


@pytest.mark.parametrize(
    ("value", "expected"),
    [("30m", timedelta(minutes=30)), ("1h", timedelta(hours=1)), ("6h", timedelta(hours=6)), ("7d", timedelta(days=7))],
)
def test_parse_duration(value: str, expected: timedelta) -> None:
    assert parse_duration(value) == expected


@pytest.mark.parametrize("value", ["0h", "6", "1w", "", "h", "-1h", "1.5h"])
def test_parse_duration_invalid(value: str) -> None:
    with pytest.raises(ConfigError):
        parse_duration(value)


def test_load_settings_defaults() -> None:
    settings = load_settings(REQUIRED)
    assert settings.api_token == "secret-token-value"
    assert settings.account_id == REQUIRED["CLOUDFLARE_ACCOUNT_ID"]
    assert settings.tunnel_id == TUNNEL_ID
    assert settings.gfwlist_url == DEFAULT_GFWLIST_URL
    assert DEFAULT_GFWLIST_URL == "https://raw.githubusercontent.com/gfwlist/gfwlist/master/gfwlist.txt"
    assert settings.extra_lists == ()
    assert settings.ip_lists == ()
    assert settings.sync_interval == timedelta(hours=6)
    assert settings.route_comment == DEFAULT_ROUTE_COMMENT == "managed-by:cloudflare-gfwlist-import"
    assert settings.dry_run is False
    assert settings.log_level == "INFO"


def test_load_settings_overrides(tmp_path: Path) -> None:
    extra = tmp_path / "extra.txt"
    extra.write_text("example.com\n", encoding="utf-8")
    env = {
        **REQUIRED,
        "GFWLIST_URL": "https://mirror.test/gfwlist.txt",
        "EXTRA_LISTS": f" {extra} , https://lists.test/more.txt ,",
        "SYNC_INTERVAL": "12h",
        "ROUTE_COMMENT": "mine",
        "DRY_RUN": "Yes",
        "LOG_LEVEL": "debug",
        "IP_LISTS": f"{extra},https://lists.test/ips.txt",
    }
    settings = load_settings(env)
    assert settings.extra_lists == (str(extra), "https://lists.test/more.txt")
    assert settings.ip_lists == (str(extra), "https://lists.test/ips.txt")
    assert settings.sync_interval == timedelta(hours=12)
    assert settings.route_comment == "mine"
    assert settings.dry_run is True
    assert settings.log_level == "DEBUG"


def test_missing_required_lists_all_names() -> None:
    with pytest.raises(ConfigError) as excinfo:
        load_settings({"CLOUDFLARE_ACCOUNT_ID": "  "})
    message = str(excinfo.value)
    for name in REQUIRED:
        assert name in message


def test_bad_tunnel_uuid() -> None:
    with pytest.raises(ConfigError, match="CLOUDFLARE_TUNNEL_ID"):
        load_settings({**REQUIRED, "CLOUDFLARE_TUNNEL_ID": "not-a-uuid"})


def test_unreadable_extra_list(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="EXTRA_LISTS"):
        load_settings({**REQUIRED, "EXTRA_LISTS": str(tmp_path / "missing.txt")})


def test_unreadable_ip_list(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="IP_LISTS"):
        load_settings({**REQUIRED, "IP_LISTS": str(tmp_path / "missing.txt")})


def test_bad_dry_run_and_log_level() -> None:
    with pytest.raises(ConfigError, match="DRY_RUN"):
        load_settings({**REQUIRED, "DRY_RUN": "maybe"})
    with pytest.raises(ConfigError, match="LOG_LEVEL"):
        load_settings({**REQUIRED, "LOG_LEVEL": "LOUD"})


def test_token_not_in_repr() -> None:
    settings = load_settings(REQUIRED)
    assert "secret-token-value" not in repr(settings)
    assert "secret-token-value" not in str(settings)


def test_gfwlist_url_must_be_http() -> None:
    with pytest.raises(ConfigError, match="GFWLIST_URL"):
        load_settings({**REQUIRED, "GFWLIST_URL": "/data/gfwlist.txt"})
