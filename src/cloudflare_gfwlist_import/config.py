"""Settings loaded and validated from environment variables."""

import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta

DEFAULT_GFWLIST_URL = "https://raw.githubusercontent.com/gfwlist/gfwlist/master/gfwlist.txt"
DEFAULT_ROUTE_COMMENT = "managed-by:cloudflare-gfwlist-import"
DEFAULT_SYNC_INTERVAL = "6h"
DEFAULT_LOG_LEVEL = "INFO"

REQUIRED_VARS = ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_TUNNEL_ID")

_DURATION_RE = re.compile(r"^(\d+)([mhd])$")
_DURATION_UNITS = {"m": "minutes", "h": "hours", "d": "days"}
_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"", "0", "false", "no", "off"})
_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"})


class ConfigError(Exception):
    """Configuration is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    api_token: str = field(repr=False)
    account_id: str
    tunnel_id: str
    gfwlist_url: str
    extra_lists: tuple[str, ...]
    sync_interval: timedelta
    route_comment: str
    dry_run: bool
    log_level: str
    ip_lists: tuple[str, ...] = ()  # IP/CIDR lists; empty means network routes are not managed


def parse_duration(value: str) -> timedelta:
    """Parse '<int><m|h|d>' (e.g. '30m', '6h', '7d') into a positive timedelta."""
    match = _DURATION_RE.match(value.strip())
    if not match or int(match.group(1)) <= 0:
        raise ConfigError(f"invalid duration {value!r}: use a positive integer followed by m, h or d (e.g. 6h, 7d)")
    amount, unit = match.groups()
    return timedelta(**{_DURATION_UNITS[unit]: int(amount)})


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    """Build Settings from environment variables, raising ConfigError on any problem."""
    values = {name: env.get(name, "").strip() for name in REQUIRED_VARS}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError(f"missing required environment variables: {', '.join(missing)}")
    return Settings(
        api_token=values["CLOUDFLARE_API_TOKEN"],
        account_id=values["CLOUDFLARE_ACCOUNT_ID"],
        tunnel_id=_parse_tunnel_id(values["CLOUDFLARE_TUNNEL_ID"]),
        gfwlist_url=_parse_gfwlist_url(env.get("GFWLIST_URL", "").strip() or DEFAULT_GFWLIST_URL),
        extra_lists=_parse_locations("EXTRA_LISTS", env.get("EXTRA_LISTS", "")),
        sync_interval=_parse_named_duration(env.get("SYNC_INTERVAL", "").strip() or DEFAULT_SYNC_INTERVAL),
        route_comment=env.get("ROUTE_COMMENT", "").strip() or DEFAULT_ROUTE_COMMENT,
        dry_run=_parse_bool("DRY_RUN", env.get("DRY_RUN", "")),
        log_level=_parse_log_level(env.get("LOG_LEVEL", "").strip() or DEFAULT_LOG_LEVEL),
        ip_lists=_parse_locations("IP_LISTS", env.get("IP_LISTS", "")),
    )


def _parse_tunnel_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise ConfigError(f"CLOUDFLARE_TUNNEL_ID must be a UUID, got {value!r}") from exc


def _parse_gfwlist_url(value: str) -> str:
    if not value.startswith(("http://", "https://")):
        raise ConfigError(f"GFWLIST_URL must be an http(s) URL, got {value!r}")
    return value


def _parse_locations(name: str, value: str) -> tuple[str, ...]:
    """Comma-separated http(s) URLs and/or readable local file paths."""
    entries = tuple(entry.strip() for entry in value.split(",") if entry.strip())
    for entry in entries:
        if entry.startswith(("http://", "https://")):
            continue
        if not os.access(entry, os.R_OK) or not os.path.isfile(entry):
            raise ConfigError(f"{name} entry is not a readable file: {entry}")
    return entries


def _parse_named_duration(value: str) -> timedelta:
    try:
        return parse_duration(value)
    except ConfigError as exc:
        raise ConfigError(f"SYNC_INTERVAL: {exc}") from exc


def _parse_bool(name: str, value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in _TRUE:
        return True
    if normalized in _FALSE:
        return False
    raise ConfigError(f"{name} must be true/false, got {value!r}")


def _parse_log_level(value: str) -> str:
    level = value.upper()
    if level not in _LOG_LEVELS:
        raise ConfigError(f"LOG_LEVEL must be one of {', '.join(sorted(_LOG_LEVELS))}, got {value!r}")
    return level
