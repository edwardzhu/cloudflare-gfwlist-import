"""Thin adapter over the Cloudflare SDK's tunnel hostname and network (CIDR) routes APIs."""

from typing import Literal, Protocol

import cloudflare

from cloudflare_gfwlist_import.plan import ExistingRoute

DEFAULT_MAX_RETRIES = 5
LIST_PAGE_SIZE = 1000

ErrorKind = Literal["rejected", "transient", "fatal"]


class TunnelUnavailableError(Exception):
    """The configured tunnel exists but has been deleted."""


class RoutesApi(Protocol):
    def check_tunnel(self) -> None: ...

    def list_routes(self) -> list[ExistingRoute]: ...

    def create_route(self, hostname: str) -> None: ...

    def delete_route(self, route_id: str) -> None: ...

    def list_networks(self) -> list[ExistingRoute]: ...

    def create_network(self, network: str) -> None: ...

    def delete_network(self, route_id: str) -> None: ...


class CloudflareRoutesApi:
    """Hostname and network routes of one tunnel, created with a fixed ownership comment."""

    def __init__(
        self,
        api_token: str,
        account_id: str,
        tunnel_id: str,
        comment: str,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self._client = cloudflare.Cloudflare(api_token=api_token, max_retries=max_retries)
        self._routes = self._client.zero_trust.networks.hostname_routes
        self._networks = self._client.zero_trust.networks.routes
        self._account_id = account_id
        self._tunnel_id = tunnel_id
        self._comment = comment

    def check_tunnel(self) -> None:
        """Raise if the tunnel is missing (API error) or deleted."""
        tunnel = self._client.zero_trust.tunnels.cloudflared.get(self._tunnel_id, account_id=self._account_id)
        if tunnel.deleted_at is not None:
            raise TunnelUnavailableError(f"tunnel {self._tunnel_id} was deleted at {tunnel.deleted_at:%Y-%m-%d}")

    def list_routes(self) -> list[ExistingRoute]:
        """Every live hostname route in the account, on any tunnel.

        A hostname can be routed to one tunnel only, so routes on other tunnels
        must be seen too, or creating them fails with error 1108.
        """
        pages = self._routes.list(
            account_id=self._account_id,
            is_deleted=False,
            per_page=LIST_PAGE_SIZE,
        )
        return [
            ExistingRoute(id=route.id, hostname=route.hostname, comment=route.comment, tunnel_id=route.tunnel_id)
            for route in pages
            if route.id and route.hostname
        ]

    def create_route(self, hostname: str) -> None:
        self._routes.create(
            account_id=self._account_id,
            hostname=hostname,
            tunnel_id=self._tunnel_id,
            comment=self._comment,
        )

    def delete_route(self, route_id: str) -> None:
        self._routes.delete(route_id, account_id=self._account_id)

    def list_networks(self) -> list[ExistingRoute]:
        """Every live network (CIDR) route in the account, on any tunnel and virtual network.

        ``ExistingRoute.hostname`` holds the route's network in CIDR notation.
        """
        pages = self._networks.list(
            account_id=self._account_id,
            is_deleted=False,
            per_page=LIST_PAGE_SIZE,
        )
        return [
            ExistingRoute(id=route.id, hostname=route.network, comment=route.comment, tunnel_id=route.tunnel_id)
            for route in pages
            if route.id and route.network
        ]

    def create_network(self, network: str) -> None:
        """Route ``network`` (CIDR) to the tunnel in the account's default virtual network."""
        self._networks.create(
            account_id=self._account_id,
            network=network,
            tunnel_id=self._tunnel_id,
            comment=self._comment,
        )

    def delete_network(self, route_id: str) -> None:
        self._networks.delete(route_id, account_id=self._account_id)


def classify_error(exc: Exception) -> ErrorKind:
    """Sort an API failure: fatal (bad credentials), rejected (won't succeed on retry), or transient."""
    if isinstance(exc, (cloudflare.AuthenticationError, cloudflare.PermissionDeniedError)):
        return "fatal"
    if isinstance(exc, cloudflare.APIStatusError):
        if exc.status_code in (408, 429) or exc.status_code >= 500:
            return "transient"
        return "rejected"
    return "transient"
