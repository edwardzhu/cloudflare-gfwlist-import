"""One sync run: build the desired hostnames, diff against the tunnel, apply."""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from cloudflare_gfwlist_import.cloudflare_api import RoutesApi, classify_error
from cloudflare_gfwlist_import.config import Settings
from cloudflare_gfwlist_import.parser import ParseResult, parse_rules
from cloudflare_gfwlist_import.plan import SyncPlan, build_desired, make_plan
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
        log.error(
            "cannot read tunnel %s or its routes (check CLOUDFLARE_TUNNEL_ID and the token): %s; no changes made",
            settings.tunnel_id,
            exc,
        )
        return _aborted(rejected)

    desired = build_desired(results)
    plan = make_plan(desired, existing, settings.route_comment, rejected)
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
        log.error("loading lists failed: %s; no changes made", exc)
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
    created = deleted = transient = 0
    newly_rejected: set[str] = set()
    writes = [("create", h, h) for h in plan.to_create] + [("delete", r.id, r.hostname) for r in plan.to_delete]
    for action, target, hostname in writes:
        if stop.is_set():
            log.warning("stop requested; skipping remaining writes")
            return _WriteOutcome(created, deleted, frozenset(newly_rejected), transient, aborted=True)
        pace()
        try:
            if action == "create":
                api.create_route(target)
                created += 1
            else:
                api.delete_route(target)
                deleted += 1
        except Exception as exc:
            kind = classify_error(exc)
            if kind == "fatal":
                log.error("%s %s failed with an authentication error, aborting run: %s", action, hostname, exc)
                return _WriteOutcome(created, deleted, frozenset(newly_rejected), transient, aborted=True)
            if kind == "rejected":
                log.warning("%s %s rejected by Cloudflare: %s", action, hostname, exc)
                if action == "create":
                    newly_rejected.add(hostname)
            else:
                log.error("%s %s failed, will retry next run: %s", action, hostname, exc)
                transient += 1
    return _WriteOutcome(created, deleted, frozenset(newly_rejected), transient, aborted=False)


def _log_plan(plan: SyncPlan, desired_count: int, *, dry_run: bool) -> None:
    prefix = "dry run plan" if dry_run else "plan"
    log.info(
        "%s: desired=%d keep=%d create=%d delete=%d skipped_previously_rejected=%d",
        prefix,
        desired_count,
        plan.kept,
        len(plan.to_create),
        len(plan.to_delete),
        plan.skipped_rejected,
    )
    if plan.to_create:
        log.info("%s: create e.g. %s", prefix, ", ".join(plan.to_create[:SAMPLE_SIZE]))
    if plan.to_delete:
        log.info("%s: delete e.g. %s", prefix, ", ".join(r.hostname for r in plan.to_delete[:SAMPLE_SIZE]))


def _aborted(rejected: frozenset[str]) -> RunResult:
    return RunResult(
        aborted=True, created=0, deleted=0, kept=0, rejected=0, transient_failures=0, rejected_hostnames=rejected
    )
