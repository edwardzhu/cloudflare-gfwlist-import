"""Thin adapter over the Cloudflare SDK's tunnel hostname routes API."""

from typing import Literal, Protocol

import cloudflare

from cloudflare_gfwlist_import.plan import ExistingRoute

DEFAULT_MAX_RETRIES = 5
LIST_PAGE_SIZE = 1000

ErrorKind = Literal["rejected", "transient", "fatal"]


class RoutesApi(Protocol):
    def list_routes(self) -> list[ExistingRoute]: ...

    def create_route(self, hostname: str) -> None: ...

    def delete_route(self, route_id: str) -> None: ...


class CloudflareRoutesApi:
    """Hostname routes of one tunnel, created with a fixed ownership comment."""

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
        self._account_id = account_id
        self._tunnel_id = tunnel_id
        self._comment = comment

    def list_routes(self) -> list[ExistingRoute]:
        pages = self._routes.list(
            account_id=self._account_id,
            tunnel_id=self._tunnel_id,
            is_deleted=False,
            per_page=LIST_PAGE_SIZE,
        )
        return [
            ExistingRoute(id=route.id, hostname=route.hostname, comment=route.comment)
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


def classify_error(exc: Exception) -> ErrorKind:
    """Sort an API failure: fatal (bad credentials), rejected (won't succeed on retry), or transient."""
    if isinstance(exc, (cloudflare.AuthenticationError, cloudflare.PermissionDeniedError)):
        return "fatal"
    if isinstance(exc, cloudflare.APIStatusError):
        if exc.status_code == 429 or exc.status_code >= 500:
            return "transient"
        return "rejected"
    return "transient"
