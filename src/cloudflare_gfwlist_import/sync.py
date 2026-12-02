"""One sync run: build the desired hostnames, diff against the tunnel, apply."""

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from cloudflare_gfwlist_import.cloudflare_api import ErrorKind, RoutesApi, classify_error
from cloudflare_gfwlist_import.config import Settings
from cloudflare_gfwlist_import.parser import ParseResult, parse_rules
from cloudflare_gfwlist_import.plan import (
    ExistingRoute,
    SyncPlan,
    build_desired,
    canonical,
    make_plan,
    reserved_hosts,
    same_tunnel,
)
from cloudflare_gfwlist_import.sources import SourceError

log = logging.getLogger(__name__)

SAMPLE_SIZE = 10
AUTOPROXY_HEADER = "[AutoProxy"
LEADING_NOISE = "\ufeff \t\r\n"  # BOM and whitespace


@dataclass(frozen=True)
class RunResult:
    aborted: bool
    created: int
    deleted: int
    kept: int
    rejected: int
    transient_failures: int
    rejected_hostnames: frozenset[str]

    @property
    def ok(self) -> bool:
        return not self.aborted and self.transient_failures == 0


@dataclass(frozen=True)
class _WriteOutcome:
    created: int
    deleted: int
    newly_rejected: frozenset[str]
    transient_failures: int
    aborted: bool


WriteAction = Literal["create", "delete"]
WriteStatus = Literal["done"] | ErrorKind


@dataclass(frozen=True)
class _Write:
    action: WriteAction
    target: str  # hostname to create, or route id to delete
    hostname: str


_NO_WRITES = _WriteOutcome(created=0, deleted=0, newly_rejected=frozenset(), transient_failures=0, aborted=False)


def run_sync(
    settings: Settings,
    api: RoutesApi,
    fetch: Callable[[str], str],
    rejected: frozenset[str],
    pace: Callable[[], None],
    stop: threading.Event,
) -> RunResult:
    started = time.monotonic()
    results = _load_lists(settings, fetch)
    if results is None:
        return _aborted(rejected)
    try:
        api.check_tunnel()
        existing = api.list_routes()
    except Exception as exc:
        log.exception(
            "cannot read tunnel %s or its routes (check CLOUDFLARE_TUNNEL_ID and the token): %s; no changes made",
            settings.tunnel_id,
            exc,
        )
        return _aborted(rejected)

    _log_existing(existing, settings)
    reserved = reserved_hosts(results)
    if reserved:
        log.info("skipping Cloudflare-reserved hosts: %s", ", ".join(sorted(reserved)))
    desired = build_desired(results)
    plan = make_plan(desired, existing, settings.route_comment, rejected, tunnel_id=settings.tunnel_id)
    _log_plan(plan, len(desired), dry_run=settings.dry_run)
    outcome = _NO_WRITES if settings.dry_run else _apply(plan, api, pace, stop)

    result = RunResult(
        aborted=outcome.aborted,
        created=outcome.created,
        deleted=outcome.deleted,
        kept=plan.kept,
        rejected=plan.skipped_rejected + len(outcome.newly_rejected),
        transient_failures=outcome.transient_failures,
        rejected_hostnames=rejected | outcome.newly_rejected,
    )
    log.info(
        "sync %s: desired=%d kept=%d created=%d deleted=%d rejected=%d failed=%d parser_skipped=%d duration=%.1fs",
        "aborted" if result.aborted else "finished",
        len(desired),
        result.kept,
        result.created,
        result.deleted,
        result.rejected,
        result.transient_failures,
        sum(r.skipped for r in results),
        time.monotonic() - started,
    )
    return result


def _load_lists(settings: Settings, fetch: Callable[[str], str]) -> list[ParseResult] | None:
    try:
        gfwlist_text = fetch(settings.gfwlist_url)
        if not gfwlist_text.lstrip(LEADING_NOISE).startswith(AUTOPROXY_HEADER):
            raise SourceError(f"{settings.gfwlist_url}: not a GFWList file (missing {AUTOPROXY_HEADER} header)")
        gfwlist = parse_rules(gfwlist_text)
        extras = [parse_rules(fetch(location)) for location in settings.extra_lists]
    except SourceError as exc:
        log.exception("loading lists failed: %s; no changes made", exc)
        return None
    if not gfwlist.hosts:
        log.error("GFWList at %s contained no usable hosts; no changes made", settings.gfwlist_url)
        return None
    log.info(
        "loaded lists: gfwlist hosts=%d exceptions=%d, extra lists=%d hosts=%d",
        len(gfwlist.hosts),
        len(gfwlist.exceptions),
        len(extras),
        sum(len(r.hosts) for r in extras),
    )
    return [gfwlist, *extras]


def _apply(plan: SyncPlan, api: RoutesApi, pace: Callable[[], None], stop: threading.Event) -> _WriteOutcome:
    """Run the planned writes in order, stopping early on a stop request or an auth failure."""
    attempts: list[tuple[_Write, WriteStatus]] = []
    for write in _planned_writes(plan):
        if stop.is_set():
            log.warning("stop requested; skipping remaining writes")
            return _tally(attempts, aborted=True)
        pace()
        status = _perform(write, api)
        attempts.append((write, status))
        if status == "fatal":
            return _tally(attempts, aborted=True)
    return _tally(attempts, aborted=False)


def _planned_writes(plan: SyncPlan) -> list[_Write]:
    creates = [_Write("create", target=host, hostname=host) for host in plan.to_create]
    deletes = [_Write("delete", target=route.id, hostname=route.hostname) for route in plan.to_delete]
    return creates + deletes


def _perform(write: _Write, api: RoutesApi) -> WriteStatus:
    try:
        if write.action == "create":
            api.create_route(write.target)
        else:
            api.delete_route(write.target)
    except Exception as exc:
        return _report_failure(write, exc)
    return "done"


def _report_failure(write: _Write, exc: Exception) -> ErrorKind:
    """Log a failed write at the right level; must be called while handling ``exc``."""
    kind = classify_error(exc)
    if kind == "fatal":
        log.exception("%s %s failed with an authentication error, aborting run: %s", write.action, write.hostname, exc)
    elif kind == "rejected":
        log.warning("%s %s rejected by Cloudflare: %s", write.action, write.hostname, exc)
    else:
        log.exception("%s %s failed, will retry next run: %s", write.action, write.hostname, exc)
    return kind


def _tally(attempts: Sequence[tuple[_Write, WriteStatus]], *, aborted: bool) -> _WriteOutcome:
    def count(action: WriteAction, status: WriteStatus) -> int:
        return sum(1 for write, result in attempts if write.action == action and result == status)

    return _WriteOutcome(
        created=count("create", "done"),
        deleted=count("delete", "done"),
        # A rejected delete stays listed, so it is retried next run; only creates are remembered.
        newly_rejected=frozenset(
            write.hostname for write, result in attempts if write.action == "create" and result == "rejected"
        ),
        transient_failures=sum(1 for _, result in attempts if result == "transient"),
        aborted=aborted,
    )


def _log_existing(existing: Sequence[ExistingRoute], settings: Settings) -> None:
    """Summarise the account's routes at INFO; list every route at DEBUG."""
    here = [route for route in existing if same_tunnel(route.tunnel_id, settings.tunnel_id)]
    managed = sum(1 for route in here if route.comment == settings.route_comment)
    elsewhere = Counter(route.tunnel_id for route in existing if not same_tunnel(route.tunnel_id, settings.tunnel_id))
    log.info(
        "existing routes: total=%d this_tunnel=%d (managed=%d other=%d) other_tunnels=%d",
        len(existing),
        len(here),
        managed,
        len(here) - managed,
        len(elsewhere),
    )
    for tunnel_id, count in elsewhere.most_common():
        log.info("existing routes: tunnel=%s count=%d", tunnel_id, count)
    if log.isEnabledFor(logging.DEBUG):
        for route in sorted(existing, key=lambda r: (canonical(r.hostname), r.id)):
            log.debug(
                "existing route: hostname=%s tunnel=%s comment=%r id=%s",
                route.hostname,
                route.tunnel_id,
                route.comment,
                route.id,
            )


def _log_plan(plan: SyncPlan, desired_count: int, *, dry_run: bool) -> None:
    prefix = "dry run plan" if dry_run else "plan"
    log.info(
        "%s: desired=%d keep=%d create=%d delete=%d skipped_previously_rejected=%d skipped_other_tunnel=%d",
        prefix,
        desired_count,
        plan.kept,
        len(plan.to_create),
        len(plan.to_delete),
        plan.skipped_rejected,
        len(plan.routed_elsewhere),
    )
    if plan.routed_elsewhere:
        log.info("%s: already routed to another tunnel e.g. %s", prefix, ", ".join(plan.routed_elsewhere[:SAMPLE_SIZE]))
    if plan.to_create:
        log.info("%s: create e.g. %s", prefix, ", ".join(plan.to_create[:SAMPLE_SIZE]))
    if plan.to_delete:
        log.info("%s: delete e.g. %s", prefix, ", ".join(r.hostname for r in plan.to_delete[:SAMPLE_SIZE]))


def _aborted(rejected: frozenset[str]) -> RunResult:
    return RunResult(
        aborted=True, created=0, deleted=0, kept=0, rejected=0, transient_failures=0, rejected_hostnames=rejected
    )
