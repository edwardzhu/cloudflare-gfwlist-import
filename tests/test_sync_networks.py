import logging
from dataclasses import replace

import pytest
from test_sync import GFW_URL, SETTINGS, TAG, TUNNEL, FakeRoutesApi, _run, _status_error

from cloudflare_gfwlist_import.plan import ExistingRoute

IP_URL = "https://lists.test/ips.txt"
OTHER_TUNNEL = "0b0b0b0b-0000-4000-8000-000000000000"
WITH_IPS = replace(SETTINGS, ip_lists=(IP_URL,))


def test_networks_untouched_without_ip_lists() -> None:
    api = FakeRoutesApi(networks=[ExistingRoute("n1", "1.2.3.4/32", TAG, TUNNEL)])
    result = _run(api, {GFW_URL: "||a.com\n"})
    assert api.calls == [("create", "*.a.com")]
    assert not api.networks_listed
    assert result.ok


def test_networks_created_after_hostnames_and_deleted_last() -> None:
    api = FakeRoutesApi(
        routes=[ExistingRoute("h1", "old.com", TAG, TUNNEL)],
        networks=[ExistingRoute("n1", "9.9.9.9/32", TAG, TUNNEL), ExistingRoute("n2", "10.0.0.0/8", TAG, TUNNEL)],
    )
    result = _run(api, {GFW_URL: "||a.com\n", IP_URL: "10.0.0.0/8\n1.2.3.4\n2001:db8::/32\n"}, settings=WITH_IPS)
    assert api.calls == [
        ("create", "*.a.com"),
        ("create_network", "1.2.3.4/32"),
        ("create_network", "2001:db8::/32"),
        ("delete", "h1"),
        ("delete_network", "n1"),
    ]
    assert (result.created, result.deleted, result.kept) == (3, 2, 1)
    assert result.ok


def test_existing_network_matched_in_canonical_form() -> None:
    api = FakeRoutesApi(networks=[ExistingRoute("n1", "2001:DB8:0::/32", TAG, TUNNEL)])
    result = _run(api, {GFW_URL: "||a.com\n", IP_URL: "2001:db8::/32\n"}, settings=WITH_IPS)
    assert api.calls == [("create", "*.a.com")]
    assert result.kept == 1


def test_empty_ip_list_deletes_managed_networks_only() -> None:
    api = FakeRoutesApi(
        networks=[
            ExistingRoute("n1", "1.2.3.4/32", TAG, TUNNEL),
            ExistingRoute("n2", "5.6.7.8/32", "hand-made", TUNNEL),
            ExistingRoute("n3", "9.9.9.9/32", TAG, OTHER_TUNNEL),
        ]
    )
    _run(api, {GFW_URL: "||a.com\n", IP_URL: "# nothing yet\n"}, settings=WITH_IPS)
    assert api.calls == [("create", "*.a.com"), ("delete_network", "n1")]


def test_network_on_other_tunnel_or_hand_made_not_created(caplog: pytest.LogCaptureFixture) -> None:
    api = FakeRoutesApi(
        networks=[
            ExistingRoute("n1", "1.2.3.4/32", None, OTHER_TUNNEL),
            ExistingRoute("n2", "5.6.7.8/32", "hand-made", TUNNEL),
        ]
    )
    with caplog.at_level(logging.INFO):
        result = _run(api, {GFW_URL: "||a.com\n", IP_URL: "1.2.3.4\n5.6.7.8\n"}, settings=WITH_IPS)
    assert api.calls == [("create", "*.a.com")]
    assert result.ok
    assert "network plan: already routed to another tunnel e.g. 1.2.3.4/32" in caplog.text


def test_ip_list_failure_aborts_without_writes() -> None:
    api = FakeRoutesApi(networks=[ExistingRoute("n1", "1.2.3.4/32", TAG, TUNNEL)])
    result = _run(api, {GFW_URL: "||a.com\n"}, settings=WITH_IPS)
    assert api.calls == []
    assert result.aborted


def test_network_list_failure_aborts_without_writes() -> None:
    api = FakeRoutesApi(network_list_error=_status_error(500))
    result = _run(api, {GFW_URL: "||a.com\n", IP_URL: "1.2.3.4\n"}, settings=WITH_IPS)
    assert api.calls == []
    assert result.aborted


def test_invalid_ip_lines_warned_and_skipped(caplog: pytest.LogCaptureFixture) -> None:
    api = FakeRoutesApi()
    with caplog.at_level(logging.WARNING):
        result = _run(api, {GFW_URL: "||a.com\n", IP_URL: "1.2.3.4\nnot-an-ip\n"}, settings=WITH_IPS)
    assert ("create_network", "1.2.3.4/32") in api.calls
    assert result.ok
    assert f"IP list {IP_URL}: skipping 1 lines that are not an IP or CIDR, e.g. not-an-ip" in caplog.text


def test_rejected_network_remembered_and_not_retried() -> None:
    api = FakeRoutesApi(create_errors={"1.2.3.4/32": _status_error(400)})
    lists = {GFW_URL: "||a.com\n", IP_URL: "1.2.3.4\n"}
    first = _run(api, lists, settings=WITH_IPS)
    assert first.ok
    assert first.rejected_hostnames == frozenset({"1.2.3.4/32"})

    retry = FakeRoutesApi(routes=[ExistingRoute("h1", "a.com", TAG, TUNNEL)])
    second = _run(retry, lists, settings=WITH_IPS, rejected=first.rejected_hostnames)
    assert retry.calls == []
    assert second.rejected == 1


def test_network_auth_error_aborts_run() -> None:
    api = FakeRoutesApi(create_errors={"1.2.3.4/32": _status_error(403)})
    result = _run(api, {GFW_URL: "||a.com\n", IP_URL: "1.2.3.4\n5.6.7.8\n"}, settings=WITH_IPS)
    assert api.calls == [("create", "*.a.com"), ("create_network", "1.2.3.4/32")]
    assert result.aborted


def test_network_dry_run_no_writes(caplog: pytest.LogCaptureFixture) -> None:
    api = FakeRoutesApi(networks=[ExistingRoute("n1", "9.9.9.9/32", TAG, TUNNEL)])
    with caplog.at_level(logging.DEBUG):
        result = _run(api, {GFW_URL: "||a.com\n", IP_URL: "1.2.3.4\n"}, settings=replace(WITH_IPS, dry_run=True))
    assert api.calls == []
    assert result.ok
    assert "dry run network plan: desired=1 keep=0 create=1 delete=1" in caplog.text
    assert "existing network routes: total=1 this_tunnel=1 (managed=1 other=0) other_tunnels=0" in caplog.text
    assert f"existing network route: network=9.9.9.9/32 tunnel={TUNNEL} comment={TAG!r} id=n1" in caplog.text
