import threading
from datetime import timedelta

from cloudflare_gfwlist_import.scheduler import Pacer, run_loop
from cloudflare_gfwlist_import.sync import RunResult


def _result(rejected: frozenset[str]) -> RunResult:
    return RunResult(
        aborted=False, created=0, deleted=0, kept=0, rejected=0, transient_failures=0, rejected_hostnames=rejected
    )


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 6))
        self.now += seconds


def test_pacer_spaces_calls() -> None:
    fake = FakeClock()
    pace = Pacer(min_interval=0.3, clock=fake.clock, sleep=fake.sleep)
    pace()
    pace()
    fake.now += 0.1
    pace()
    fake.now += 1.0
    pace()
    assert fake.sleeps == [0.3, 0.2]


def test_loop_runs_until_stopped_and_threads_rejected() -> None:
    stop = threading.Event()
    seen: list[frozenset[str]] = []

    def run_once(rejected: frozenset[str]) -> RunResult:
        seen.append(rejected)
        if len(seen) == 3:
            stop.set()
        return _result(rejected | {f"h{len(seen)}"})

    run_loop(run_once, timedelta(milliseconds=1), stop)
    assert seen == [frozenset(), frozenset({"h1"}), frozenset({"h1", "h2"})]


def test_loop_survives_exception() -> None:
    stop = threading.Event()
    calls: list[int] = []

    def run_once(rejected: frozenset[str]) -> RunResult:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("unexpected")
        stop.set()
        return _result(rejected)

    run_loop(run_once, timedelta(milliseconds=1), stop)
    assert len(calls) == 2


def test_loop_does_not_run_when_already_stopped() -> None:
    stop = threading.Event()
    stop.set()
    calls: list[int] = []
    run_loop(lambda rejected: calls.append(1) or _result(rejected), timedelta(hours=1), stop)
    assert calls == []
