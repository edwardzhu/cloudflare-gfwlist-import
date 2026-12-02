import logging
import threading
from dataclasses import dataclass, field, replace
from datetime import timedelta

import cloudflare
import httpx
import pytest

from cloudflare_gfwlist_import.config import Settings
from cloudflare_gfwlist_import.plan import ExistingRoute
from cloudflare_gfwlist_import.sources import SourceError
from cloudflare_gfwlist_import.sync import RunResult, run_sync

TAG = "managed-by:cloudflare-gfwlist-import"
TUNNEL = "f70ff985-a4ef-4643-bbbc-4a0ed4fc8415"
GFW_URL = "https://lists.test/gfwlist.txt"
EXTRA_URL = "https://lists.test/extra.txt"
SETTINGS = Settings(
    api_token="super-secret-token",
    account_id="0123456789abcdef0123456789abcdef",
    tunnel_id=TUNNEL,
    gfwlist_url=GFW_URL,
    extra_lists=(),
    sync_interval=timedelta(hours=6),
    route_comment=TAG,
    dry_run=False,
    log_level="INFO",
)


def _status_error(status: int) -> cloudflare.APIStatusError:
    request = httpx.Request("POST", "https://api.cloudflare.com/client/v4/x")
    response = httpx.Response(status, request=request)
    error_cls = {401: cloudflare.AuthenticationError, 403: cloudflare.PermissionDeniedError}.get(
        status, cloudflare.APIStatusError
    )
    return error_cls(f"status {status}", response=response, body=None)


@dataclass
class FakeRoutesApi:
    routes: list[ExistingRoute] = field(default_factory=list)
    create_errors: dict[str, Exception] = field(default_factory=dict)
    list_error: Exception | None = None
    tunnel_error: Exception | None = None
    calls: list[tuple[str, str]] = field(default_factory=list)
    on_write: object = None
    networks: list[ExistingRoute] = field(default_factory=list)
    network_list_error: Exception | None = None
    networks_listed: bool = False

    def check_tunnel(self) -> None:
        if self.tunnel_error:
            raise self.tunnel_error

    def list_routes(self) -> list[ExistingRoute]:
        if self.list_error:
            raise self.list_error
        return list(self.routes)

    def create_route(self, hostname: str) -> None:
        self.calls.append(("create", hostname))
        if callable(self.on_write):
            self.on_write()
        if hostname in self.create_errors:
            raise self.create_errors[hostname]

    def delete_route(self, route_id: str) -> None:
        self.calls.append(("delete", route_id))

    def list_networks(self) -> list[ExistingRoute]:
        self.networks_listed = True
        if self.network_list_error:
            raise self.network_list_error
        return list(self.networks)

    def create_network(self, network: str) -> None:
        self.calls.append(("create_network", network))
        if network in self.create_errors:
            raise self.create_errors[network]

    def delete_network(self, route_id: str) -> None:
        self.calls.append(("delete_network", route_id))


AUTOPROXY_HEADER = "[AutoProxy 0.2.9]\n"


def _fetcher(lists: dict[str, str]):
    def fetch(location: str) -> str:
        if location not in lists:
            raise SourceError(f"{location}: download failed")
        text = lists[location]
        return AUTOPROXY_HEADER + text if location == GFW_URL and not text.startswith("<") else text

    return fetch


def _run(
    api: FakeRoutesApi, lists: dict[str, str], settings: Settings = SETTINGS, rejected=frozenset(), stop=None
) -> RunResult:
    paces: list[None] = []
    result = run_sync(settings, api, _fetcher(lists), rejected, lambda: paces.append(None), stop or threading.Event())
    assert len(paces) == len(api.calls)
    return result


def test_first_run_creates() -> None:
    api = FakeRoutesApi()
    result = _run(api, {GFW_URL: "||b.com\n||a.com\n"})
    assert api.calls == [("create", "*.a.com"), ("create", "*.b.com")]
    assert result == RunResult(
        aborted=False, created=2, deleted=0, kept=0, rejected=0, transient_failures=0, rejected_hostnames=frozenset()
    )
    assert result.ok


def test_removed_routes_deleted_after_creates() -> None:
    api = FakeRoutesApi(routes=[ExistingRoute("1", "old.com", TAG, TUNNEL), ExistingRoute("2", "a.com", TAG, TUNNEL)])
    result = _run(api, {GFW_URL: "||a.com\n"})
    assert api.calls == [("delete", "1")]
    assert (result.created, result.deleted, result.kept) == (0, 1, 1)


def test_dry_run_no_writes() -> None:
    api = FakeRoutesApi(routes=[ExistingRoute("1", "old.com", TAG, TUNNEL)])
    result = _run(api, {GFW_URL: "||a.com\n"}, settings=replace(SETTINGS, dry_run=True))
    assert api.calls == []
    assert result.ok
    assert (result.created, result.deleted) == (0, 0)


def test_source_failure_aborts_without_writes() -> None:
    api = FakeRoutesApi(routes=[ExistingRoute("1", "old.com", TAG, TUNNEL)])
    result = _run(api, {GFW_URL: "||a.com\n"}, settings=replace(SETTINGS, extra_lists=(EXTRA_URL,)))
    assert api.calls == []
    assert result.aborted
    assert not result.ok


def test_gfwlist_zero_hosts_aborts_without_writes() -> None:
    api = FakeRoutesApi(routes=[ExistingRoute("1", "a.com", TAG, TUNNEL)])
    result = _run(api, {GFW_URL: "<html><body>Rate limited</body></html>"})
    assert api.calls == []
    assert result.aborted


def test_empty_extra_list_is_allowed() -> None:
    api = FakeRoutesApi()
    settings = replace(SETTINGS, extra_lists=(EXTRA_URL,))
    result = _run(api, {GFW_URL: "||a.com\n", EXTRA_URL: ""}, settings=settings)
    assert result.ok
    assert result.created == 1


def test_extra_list_merged() -> None:
    api = FakeRoutesApi()
    settings = replace(SETTINGS, extra_lists=(EXTRA_URL,))
    _run(api, {GFW_URL: "||a.com\n", EXTRA_URL: "mine.example.org\n"}, settings=settings)
    assert api.calls == [("create", "*.a.com"), ("create", "*.mine.example.org")]


def test_list_failure_aborts() -> None:
    api = FakeRoutesApi(list_error=_status_error(500))
    result = _run(api, {GFW_URL: "||a.com\n"})
    assert result.aborted
    assert api.calls == []


def test_rejected_create_recorded_and_ok() -> None:
    api = FakeRoutesApi(create_errors={"*.a.com": _status_error(400)})
    result = _run(api, {GFW_URL: "||a.com\n"}, rejected=frozenset({"old.example"}))
    assert result.ok
    assert result.rejected == 1
    assert result.rejected_hostnames == frozenset({"old.example", "*.a.com"})


def test_previously_rejected_not_retried() -> None:
    api = FakeRoutesApi()
    result = _run(api, {GFW_URL: "||a.com\n"}, rejected=frozenset({"*.a.com"}))
    assert api.calls == []
    assert result.rejected == 1


def test_transient_failure_not_ok() -> None:
    api = FakeRoutesApi(create_errors={"*.a.com": _status_error(503)})
    result = _run(api, {GFW_URL: "||a.com\n"})
    assert result.transient_failures == 1
    assert not result.ok
    assert result.rejected_hostnames == frozenset()


def test_auth_error_aborts_run() -> None:
    api = FakeRoutesApi(create_errors={"*.a.com": _status_error(401)})
    result = _run(api, {GFW_URL: "||a.com\n||b.com\n"})
    assert api.calls == [("create", "*.a.com")]
    assert result.aborted


def test_stop_event_halts_writes() -> None:
    stop = threading.Event()
    api = FakeRoutesApi(on_write=stop.set)
    result = _run(api, {GFW_URL: "||a.com\n||b.com\n"}, stop=stop)
    assert api.calls == [("create", "*.a.com")]
    assert result.aborted


def test_token_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    api = FakeRoutesApi(create_errors={"*.a.com": _status_error(400)})
    _run(api, {GFW_URL: "||a.com\n"})
    assert caplog.records
    assert all("super-secret-token" not in record.getMessage() for record in caplog.records)


def test_summary_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    _run(FakeRoutesApi(), {GFW_URL: "||a.com\n"})
    assert any("created=1" in record.getMessage() for record in caplog.records)


def test_gfwlist_html_with_links_aborts_without_writes() -> None:
    html = '<html><head><link href="https://github.githubassets.com/x.css"></head>'
    html += '<body><a href="https://docs.github.com/">Docs</a></body></html>'
    api = FakeRoutesApi(routes=[ExistingRoute("1", "a.com", TAG, TUNNEL)])
    result = _run(api, {GFW_URL: html})
    assert api.calls == []
    assert result.aborted


def test_gfwlist_without_autoproxy_header_aborts() -> None:
    api = FakeRoutesApi(routes=[ExistingRoute("1", "a.com", TAG, TUNNEL)])
    result = run_sync(SETTINGS, api, lambda _: "||a.com\n", frozenset(), lambda: None, threading.Event())
    assert api.calls == []
    assert result.aborted


def test_missing_tunnel_aborts_without_writes() -> None:
    api = FakeRoutesApi(routes=[ExistingRoute("1", "old.com", TAG, TUNNEL)], tunnel_error=_status_error(404))
    result = _run(api, {GFW_URL: "||a.com\n"})
    assert api.calls == []
    assert result.aborted


def test_cloudflare_reserved_hosts_never_sent(caplog: pytest.LogCaptureFixture) -> None:
    api = FakeRoutesApi()
    with caplog.at_level(logging.INFO):
        result = _run(api, {GFW_URL: "||a.com\n||cloudflarestatus.com\n||dns.cloudflare.com\n"})
    assert api.calls == [("create", "*.a.com")]
    assert result.ok
    assert "Cloudflare-reserved hosts: cloudflarestatus.com, dns.cloudflare.com" in caplog.text


def test_hostname_on_other_tunnel_not_created(caplog: pytest.LogCaptureFixture) -> None:
    elsewhere = ExistingRoute("7", "*.a.com", "hand-made", "0b0b0b0b-0000-4000-8000-000000000000")
    api = FakeRoutesApi(routes=[elsewhere])
    with caplog.at_level(logging.INFO):
        result = _run(api, {GFW_URL: "||a.com\n"})
    assert api.calls == []
    assert result.ok
    assert "already routed to another tunnel e.g. *.a.com" in caplog.text


def test_existing_routes_logged(caplog: pytest.LogCaptureFixture) -> None:
    other = "0b0b0b0b-0000-4000-8000-000000000000"
    api = FakeRoutesApi(
        routes=[
            ExistingRoute("1", "a.com", TAG, TUNNEL),
            ExistingRoute("2", "manual.com", "hand-made", TUNNEL),
            ExistingRoute("3", "*.b.com", None, other),
        ]
    )
    with caplog.at_level(logging.DEBUG):
        _run(api, {GFW_URL: "||a.com\n"}, settings=replace(SETTINGS, dry_run=True))
    assert "existing routes: total=3 this_tunnel=2 (managed=1 other=1) other_tunnels=1" in caplog.text
    assert f"existing routes: tunnel={other} count=1" in caplog.text
    assert f"existing route: hostname=*.b.com tunnel={other} comment=None id=3" in caplog.text
    assert f"existing route: hostname=a.com tunnel={TUNNEL} comment={TAG!r} id=1" in caplog.text


def test_wildcard_route_listed_as_bare_domain_is_not_recreated() -> None:
    # Cloudflare saves a route created as "*.12bet.com" as "12bet.com".
    api = FakeRoutesApi(routes=[ExistingRoute("1", "12bet.com", TAG, TUNNEL)])
    result = _run(api, {GFW_URL: "||12bet.com\n"})
    assert api.calls == []
    assert (result.created, result.deleted, result.kept) == (0, 0, 1)
