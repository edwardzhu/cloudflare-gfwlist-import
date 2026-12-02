import json

import httpx
import pytest
import respx

from cloudflare_gfwlist_import.cloudflare_api import CloudflareRoutesApi, TunnelUnavailableError, classify_error
from cloudflare_gfwlist_import.plan import ExistingRoute

ACCOUNT = "0123456789abcdef0123456789abcdef"
TUNNEL = "f70ff985-a4ef-4643-bbbc-4a0ed4fc8415"
OTHER_TUNNEL = "0b0b0b0b-0000-4000-8000-000000000000"
TAG = "managed-by:cloudflare-gfwlist-import"
BASE = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/zerotrust/routes/hostname"


def _api() -> CloudflareRoutesApi:
    return CloudflareRoutesApi(api_token="test-token", account_id=ACCOUNT, tunnel_id=TUNNEL, comment=TAG, max_retries=0)


def _route(route_id: str, hostname: str, comment: str | None = TAG, tunnel_id: str = TUNNEL) -> dict[str, object]:
    return {"id": route_id, "hostname": hostname, "comment": comment, "tunnel_id": tunnel_id, "tun_type": "cfd_tunnel"}


def _page(routes: list[dict[str, object]], page: int) -> httpx.Response:
    body = {
        "success": True,
        "errors": [],
        "messages": [],
        "result": routes,
        "result_info": {"page": page, "per_page": 1000, "count": len(routes), "total_count": 3},
    }
    return httpx.Response(200, json=body)


def _error(status: int) -> httpx.Response:
    body = {
        "success": False,
        "errors": [{"code": 1000 + status, "message": f"err {status}"}],
        "messages": [],
        "result": None,
    }
    return httpx.Response(status, json=body)


@respx.mock
def test_list_paginates_and_maps() -> None:
    route = respx.get(BASE)
    route.side_effect = [
        _page([_route("1", "a.com"), _route("2", "*.a.com")], 1),
        _page([_route("3", "b.com", None, OTHER_TUNNEL)], 2),
        _page([], 3),
    ]
    routes = _api().list_routes()
    assert routes == [
        ExistingRoute(id="1", hostname="a.com", comment=TAG, tunnel_id=TUNNEL),
        ExistingRoute(id="2", hostname="*.a.com", comment=TAG, tunnel_id=TUNNEL),
        ExistingRoute(id="3", hostname="b.com", comment=None, tunnel_id=OTHER_TUNNEL),
    ]
    first = route.calls[0].request.url.params
    assert "tunnel_id" not in first  # every tunnel, so routes elsewhere in the account are seen
    assert first["is_deleted"] == "false"
    assert first["per_page"] == "1000"
    assert route.calls[0].request.headers["authorization"] == "Bearer test-token"


@respx.mock
def test_create_sends_body() -> None:
    route = respx.post(BASE).mock(
        return_value=httpx.Response(
            200, json={"success": True, "errors": [], "messages": [], "result": _route("9", "a.com")}
        )
    )
    _api().create_route("a.com")
    assert json.loads(route.calls[0].request.content) == {"hostname": "a.com", "tunnel_id": TUNNEL, "comment": TAG}


@respx.mock
def test_delete_calls_id_path() -> None:
    route = respx.delete(f"{BASE}/route-1").mock(
        return_value=httpx.Response(
            200, json={"success": True, "errors": [], "messages": [], "result": _route("route-1", "a.com")}
        )
    )
    _api().delete_route("route-1")
    assert route.called


@respx.mock
@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, "rejected"),
        (404, "rejected"),
        (409, "rejected"),
        (422, "rejected"),
        (401, "fatal"),
        (403, "fatal"),
        (429, "transient"),
        (500, "transient"),
        (503, "transient"),
    ],
)
def test_classify_error(status: int, kind: str) -> None:
    respx.post(BASE).mock(return_value=_error(status))
    api = _api()
    with pytest.raises(Exception) as excinfo:
        api.create_route("a.com")
    assert classify_error(excinfo.value) == kind


@respx.mock
def test_classify_connection_error() -> None:
    respx.post(BASE).mock(side_effect=httpx.ConnectError("down"))
    api = _api()
    with pytest.raises(Exception) as excinfo:
        api.create_route("a.com")
    assert classify_error(excinfo.value) == "transient"


def test_classify_unknown_exception_is_transient() -> None:
    assert classify_error(RuntimeError("weird")) == "transient"


TUNNEL_URL = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/cfd_tunnel/{TUNNEL}"


def _tunnel(deleted_at: str | None) -> httpx.Response:
    result = {"id": TUNNEL, "name": "vm", "deleted_at": deleted_at}
    return httpx.Response(200, json={"success": True, "errors": [], "messages": [], "result": result})


@respx.mock
def test_check_tunnel_ok() -> None:
    respx.get(TUNNEL_URL).mock(return_value=_tunnel(None))
    _api().check_tunnel()


@respx.mock
def test_check_tunnel_deleted_raises() -> None:
    respx.get(TUNNEL_URL).mock(return_value=_tunnel("2026-11-01T00:00:00Z"))
    api = _api()
    with pytest.raises(TunnelUnavailableError, match="deleted"):
        api.check_tunnel()


@respx.mock
def test_check_tunnel_not_found_raises() -> None:
    respx.get(TUNNEL_URL).mock(return_value=_error(404))
    api = _api()
    with pytest.raises(Exception) as excinfo:
        api.check_tunnel()
    assert classify_error(excinfo.value) == "rejected"


@respx.mock
def test_classify_408_is_transient() -> None:
    respx.post(BASE).mock(return_value=_error(408))
    api = _api()
    with pytest.raises(Exception) as excinfo:
        api.create_route("a.com")
    assert classify_error(excinfo.value) == "transient"


NETWORKS = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/teamnet/routes"


def _network(route_id: str, network: str, comment: str | None = TAG, tunnel_id: str = TUNNEL) -> dict[str, object]:
    return {"id": route_id, "network": network, "comment": comment, "tunnel_id": tunnel_id, "tun_type": "cfd_tunnel"}


@respx.mock
def test_list_networks_paginates_and_maps() -> None:
    route = respx.get(NETWORKS)
    route.side_effect = [
        _page([_network("1", "1.2.3.4/32"), {"id": "x", "network": None}], 1),
        _page([_network("2", "2001:db8::/32", None, OTHER_TUNNEL)], 2),
        _page([], 3),
    ]
    networks = _api().list_networks()
    assert networks == [
        ExistingRoute(id="1", hostname="1.2.3.4/32", comment=TAG, tunnel_id=TUNNEL),
        ExistingRoute(id="2", hostname="2001:db8::/32", comment=None, tunnel_id=OTHER_TUNNEL),
    ]
    first = route.calls[0].request.url.params
    assert "tunnel_id" not in first
    assert first["is_deleted"] == "false"
    assert first["per_page"] == "1000"


@respx.mock
def test_create_network_sends_body() -> None:
    route = respx.post(NETWORKS).mock(
        return_value=httpx.Response(
            200, json={"success": True, "errors": [], "messages": [], "result": _network("9", "1.2.3.4/32")}
        )
    )
    _api().create_network("1.2.3.4/32")
    assert json.loads(route.calls[0].request.content) == {"network": "1.2.3.4/32", "tunnel_id": TUNNEL, "comment": TAG}


@respx.mock
def test_delete_network_calls_id_path() -> None:
    route = respx.delete(f"{NETWORKS}/route-1").mock(
        return_value=httpx.Response(
            200, json={"success": True, "errors": [], "messages": [], "result": _network("route-1", "1.2.3.4/32")}
        )
    )
    _api().delete_network("route-1")
    assert route.called
