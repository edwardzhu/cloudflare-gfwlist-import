"""Sync GFWList (plus extra lists) into a Cloudflare Tunnel's hostname routes, and IP lists into its CIDR routes."""

import argparse
import logging
import signal
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace

import httpx

from cloudflare_gfwlist_import.cloudflare_api import CloudflareRoutesApi
from cloudflare_gfwlist_import.config import ConfigError, Settings, load_settings
from cloudflare_gfwlist_import.scheduler import Pacer, run_loop
from cloudflare_gfwlist_import.sources import load_source
from cloudflare_gfwlist_import.sync import RunResult, run_sync

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
EXIT_OK, EXIT_RUN_FAILED, EXIT_CONFIG_ERROR = 0, 1, 2
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)

log = logging.getLogger("cloudflare_gfwlist_import")


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    if args.dry_run:
        settings = replace(settings, dry_run=True)
    _configure_logging(settings.log_level)

    api = CloudflareRoutesApi(
        api_token=settings.api_token,
        account_id=settings.account_id,
        tunnel_id=settings.tunnel_id,
        comment=settings.route_comment,
    )
    stop = threading.Event()
    with httpx.Client() as http, _stop_on_signals(stop):
        run_once = _run_once_factory(settings, api, lambda location: load_source(location, http), stop)
        log.info(
            "starting: tunnel=%s interval=%s dry_run=%s extra_lists=%d ip_lists=%d",
            settings.tunnel_id,
            settings.sync_interval,
            settings.dry_run,
            len(settings.extra_lists),
            len(settings.ip_lists),
        )
        if args.once:
            return EXIT_OK if run_once(frozenset()).ok else EXIT_RUN_FAILED
        run_loop(run_once, settings.sync_interval, stop)
    return EXIT_OK


def _run_once_factory(
    settings: Settings,
    api: CloudflareRoutesApi,
    fetch: Callable[[str], str],
    stop: threading.Event,
) -> Callable[[frozenset[str]], RunResult]:
    def run_once(rejected: frozenset[str]) -> RunResult:
        return run_sync(settings, api, fetch, rejected, Pacer(), stop)

    return run_once


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="cloudflare-gfwlist-import",
        description="Sync GFWList into a Cloudflare Tunnel's hostname routes. Configured by environment variables.",
    )
    parser.add_argument("--once", action="store_true", help="run a single sync and exit (0 ok, 1 failed)")
    parser.add_argument("--dry-run", action="store_true", help="log the planned changes without writing")
    return parser.parse_args(argv)


def _configure_logging(level: str) -> None:
    logging.basicConfig(stream=sys.stdout, level=level, format=LOG_FORMAT, force=True)
    if level != "DEBUG":
        # httpx logs every request at INFO; a first run makes thousands.
        logging.getLogger("httpx").setLevel(logging.WARNING)


@contextmanager
def _stop_on_signals(stop: threading.Event) -> Iterator[None]:
    def handle(signum: int, _frame: object) -> None:
        log.info("received %s, stopping", signal.Signals(signum).name)
        stop.set()

    previous = {sig: signal.signal(sig, handle) for sig in _STOP_SIGNALS}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
