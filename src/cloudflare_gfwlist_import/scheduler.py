"""Write pacing and the interval loop."""

import logging
import threading
import time
from collections.abc import Callable
from datetime import timedelta

from cloudflare_gfwlist_import.sync import RunResult

log = logging.getLogger(__name__)

# Cloudflare's general API limit is ~1,200 requests / 5 minutes; stay comfortably below 4/s.
MIN_WRITE_INTERVAL_SECONDS = 0.3


class Pacer:
    """Callable that blocks so consecutive calls are at least ``min_interval`` seconds apart."""

    def __init__(
        self,
        min_interval: float = MIN_WRITE_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def __call__(self) -> None:
        if self._last is not None:
            wait = self._last + self._min_interval - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()


def run_loop(
    run_once: Callable[[frozenset[str]], RunResult],
    interval: timedelta,
    stop: threading.Event,
) -> None:
    """Run immediately, then every ``interval`` after each run ends, until ``stop`` is set."""
    rejected: frozenset[str] = frozenset()
    while not stop.is_set():
        try:
            rejected = run_once(rejected).rejected_hostnames
        except Exception:
            log.exception("sync run crashed; will retry at the next interval")
        if stop.is_set():
            break
        log.info("next sync in %s", interval)
        if stop.wait(interval.total_seconds()):
            break
    log.info("stopped")
