"""Pure diff between the desired route hostnames and the routes that exist."""

from collections.abc import Sequence
from dataclasses import dataclass

from cloudflare_gfwlist_import.hostnames import expand_host, is_reserved
from cloudflare_gfwlist_import.parser import ParseResult


@dataclass(frozen=True)
class ExistingRoute:
    id: str
    hostname: str
    comment: str | None


@dataclass(frozen=True)
class SyncPlan:
    to_create: tuple[str, ...]
    to_delete: tuple[ExistingRoute, ...]
    kept: int
    skipped_rejected: int


def canonical(hostname: str) -> str:
    """Comparison key for route hostnames: lowercase, no trailing dot."""
    return hostname.strip().rstrip(".").lower()


def reserved_hosts(results: Sequence[ParseResult]) -> frozenset[str]:
    """Listed hosts that Cloudflare reserves for itself and won't accept as routes."""
    return frozenset(host for result in results for host in result.hosts if is_reserved(host))


def build_desired(results: Sequence[ParseResult]) -> frozenset[str]:
    """Union hosts from every list, drop exception and reserved hosts, expand to route hostnames."""
    hosts = frozenset().union(*(result.hosts for result in results))
    exceptions = frozenset().union(*(result.exceptions for result in results))
    usable = hosts - exceptions - reserved_hosts(results)
    return frozenset(name for host in usable for name in expand_host(host))


def make_plan(
    desired: frozenset[str],
    existing: Sequence[ExistingRoute],
    comment: str,
    rejected: frozenset[str],
) -> SyncPlan:
    """Decide which managed routes to create and delete.

    Routes whose comment is not exactly ``comment`` are foreign: never deleted,
    and a desired hostname they already cover is not created again.
    """
    wanted = frozenset(canonical(name) for name in desired)
    managed = [route for route in existing if route.comment == comment]
    foreign = frozenset(canonical(route.hostname) for route in existing if route.comment != comment)

    seen: set[str] = set()
    seen_ids: set[str] = set()
    to_delete: list[ExistingRoute] = []
    for route in managed:
        if route.id in seen_ids:
            continue  # the same route returned twice by pagination
        seen_ids.add(route.id)
        key = canonical(route.hostname)
        if key not in wanted or key in seen:
            to_delete.append(route)
        else:
            seen.add(key)

    missing = wanted - seen - foreign
    blocked = missing & rejected
    return SyncPlan(
        to_create=tuple(sorted(missing - blocked)),
        to_delete=tuple(to_delete),
        kept=len(seen),
        skipped_rejected=len(blocked),
    )
