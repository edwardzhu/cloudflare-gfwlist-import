import signal
import threading

import pytest

import cloudflare_gfwlist_import as cli
from cloudflare_gfwlist_import.sync import RunResult

ENV = {
    "CLOUDFLARE_API_TOKEN": "token",
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "CLOUDFLARE_TUNNEL_ID": "f70ff985-a4ef-4643-bbbc-4a0ed4fc8415",
}


def _result(*, aborted: bool = False, transient: int = 0) -> RunResult:
    return RunResult(
        aborted=aborted,
        created=0,
        deleted=0,
        kept=0,
        rejected=0,
        transient_failures=transient,
        rejected_hostnames=frozenset(),
    )


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GFWLIST_URL", "EXTRA_LISTS", "SYNC_INTERVAL", "ROUTE_COMMENT", "DRY_RUN", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)


def test_main_config_error_returns_2(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    assert cli.main(["--once"]) == 2
    assert "CLOUDFLARE_API_TOKEN" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("result", "code"),
    [(_result(), 0), (_result(aborted=True), 1), (_result(transient=2), 1)],
)
def test_main_once_exit_codes(env: None, monkeypatch: pytest.MonkeyPatch, result: RunResult, code: int) -> None:
    monkeypatch.setattr(cli, "run_sync", lambda *args, **kwargs: result)
    assert cli.main(["--once"]) == code


def test_main_dry_run_flag_overrides_env(env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    captured = []

    def fake_run_sync(settings, *args, **kwargs):
        captured.append(settings.dry_run)
        return _result()

    monkeypatch.setattr(cli, "run_sync", fake_run_sync)
    assert cli.main(["--once", "--dry-run"]) == 0
    assert captured == [True]


def test_main_loop_stops_on_sigterm_and_restores_handlers(env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    before = signal.getsignal(signal.SIGTERM)
    calls = []

    def fake_run_sync(settings, api, fetch, rejected, pace, stop: threading.Event):
        calls.append(1)
        signal.raise_signal(signal.SIGTERM)
        assert stop.is_set()
        return _result()

    monkeypatch.setattr(cli, "run_sync", fake_run_sync)
    assert cli.main([]) == 0
    assert calls == [1]
    assert signal.getsignal(signal.SIGTERM) == before
