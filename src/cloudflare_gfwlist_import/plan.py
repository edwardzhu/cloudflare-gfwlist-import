"""Pure diff between the desired route hostnames and the routes that exist."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from cloudflare_gfwlist_import.hostnames import WILDCARD_PREFIX, is_reserved, route_hostname
from cloudflare_gfwlist_import.parser import ParseResult


@dataclass(frozen=True)
class ExistingRoute:
    id: str
    hostname: str  # for a network route, its CIDR
    comment: str | None
    tunnel_id: str | None


@dataclass(frozen=True)
class SyncPlan:
    to_create: tuple[str, ...]
    to_delete: tuple[ExistingRoute, ...]
    kept: int
    skipped_rejected: int
    routed_elsewhere: tuple[str, ...]  # desired targets another tunnel already routes


def canonical(hostname: str) -> str:
    """Comparison key for route hostnames, matching how Cloudflare saves them.

    Cloudflare trims a leading wildcard and leading/trailing dots, so
    ``*.example.com`` is saved as ``example.com``: they are one route.
    """
    return hostname.strip().lower().removeprefix(WILDCARD_PREFIX).strip(".")


def reserved_hosts(results: Sequence[ParseResult]) -> frozenset[str]:
    """Listed hosts that Cloudflare reserves for itself and won't accept as routes."""
    return frozenset(host for result in results for host in result.hosts if is_reserved(host))


def build_desired(results: Sequence[ParseResult]) -> frozenset[str]:
    """Union hosts from every list, drop exception and reserved hosts, map each to its route hostname."""
    hosts = frozenset().union(*(result.hosts for result in results))
    exceptions = frozenset().union(*(result.exceptions for result in results))
    usable = hosts - exceptions - reserved_hosts(results)
    return frozenset(route_hostname(host) for host in usable)


def make_plan(
    desired: frozenset[str],
    existing: Sequence[ExistingRoute],
    comment: str,
    rejected: frozenset[str],
    *,
    tunnel_id: str,
    key: Callable[[str], str] = canonical,
) -> SyncPlan:
    """Decide which managed routes to create and delete.

    Works for hostname routes and network (CIDR) routes alike: ``key`` maps a
    route target to the form Cloudflare compares (``canonical`` for hostnames).

    ``existing`` holds every route in the account. Only routes on ``tunnel_id``
    whose comment is exactly ``comment`` are managed. Every other route is
    foreign: it is never deleted, and a desired hostname it already covers is not
    created again (Cloudflare allows each hostname on one tunnel only).
    """
    wanted: dict[str, str] = {}  # comparison key -> hostname to send
    for name in sorted(desired):  # "*.a.com" sorts before "a.com", so the wildcard form wins
        wanted.setdefault(key(name), name)
    rejected_keys = frozenset(key(name) for name in rejected)
    on_tunnel = [route for route in existing if same_tunnel(route.tunnel_id, tunnel_id)]
    managed = [route for route in on_tunnel if route.comment == comment]
    foreign_here = frozenset(key(route.hostname) for route in on_tunnel if route.comment != comment)
    elsewhere = frozenset(key(route.hostname) for route in existing if not same_tunnel(route.tunnel_id, tunnel_id))

    kept, to_delete = _keep_or_delete(managed, frozenset(wanted), key)
    missing = wanted.keys() - kept - foreign_here
    routed_elsewhere = missing & elsewhere
    blocked = (missing - routed_elsewhere) & rejected_keys
    return SyncPlan(
        to_create=tuple(sorted(wanted[k] for k in missing - routed_elsewhere - blocked)),
        to_delete=to_delete,
        kept=len(kept),
        skipped_rejected=len(blocked),
        routed_elsewhere=tuple(sorted(wanted[k] for k in routed_elsewhere)),
    )


def _keep_or_delete(
    managed: Sequence[ExistingRoute], wanted: frozenset[str], key: Callable[[str], str]
) -> tuple[frozenset[str], tuple[ExistingRoute, ...]]:
    """Keep the first managed route per wanted target; delete unwanted ones and duplicates."""
    kept: set[str] = set()
    seen_ids: set[str] = set()
    to_delete: list[ExistingRoute] = []
    for route in managed:
        if route.id in seen_ids:
            continue  # the same route returned twice by pagination
        seen_ids.add(route.id)
        route_key = key(route.hostname)
        if route_key not in wanted or route_key in kept:
            to_delete.append(route)
        else:
            kept.add(route_key)
    return frozenset(kept), tuple(to_delete)


def same_tunnel(route_tunnel_id: str | None, tunnel_id: str) -> bool:
    """A route with no tunnel ID is never treated as ours, so it is never deleted."""
    return route_tunnel_id is not None and route_tunnel_id.lower() == tunnel_id.lower()
