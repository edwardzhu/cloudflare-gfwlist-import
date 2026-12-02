from cloudflare_gfwlist_import.networks import canonical_network
from cloudflare_gfwlist_import.parser import ParseResult
from cloudflare_gfwlist_import.plan import ExistingRoute, SyncPlan, build_desired, canonical, make_plan

TAG = "managed-by:cloudflare-gfwlist-import"
TUNNEL = "f70ff985-a4ef-4643-bbbc-4a0ed4fc8415"
OTHER_TUNNEL = "0b0b0b0b-0000-4000-8000-000000000000"


def _managed(route_id: str, hostname: str) -> ExistingRoute:
    return ExistingRoute(id=route_id, hostname=hostname, comment=TAG, tunnel_id=TUNNEL)


def test_canonical() -> None:
    assert canonical("Example.COM.") == "example.com"
    # Cloudflare saves "*.example.com" as "example.com": both are one route.
    assert canonical("*.Example.com") == "example.com"
    assert canonical(".example.com") == "example.com"


def test_build_desired_expands_and_excepts() -> None:
    gfw = ParseResult(hosts=frozenset({"a.com", "b.com"}), exceptions=frozenset({"b.com"}), skipped=0)
    extra = ParseResult(hosts=frozenset({"c.com"}), exceptions=frozenset(), skipped=0)
    assert build_desired([gfw, extra]) == frozenset({"*.a.com", "*.c.com"})


def test_build_desired_exception_from_any_list_applies() -> None:
    gfw = ParseResult(hosts=frozenset({"a.com"}), exceptions=frozenset(), skipped=0)
    extra = ParseResult(hosts=frozenset(), exceptions=frozenset({"a.com"}), skipped=0)
    assert build_desired([gfw, extra]) == frozenset()


def test_first_run_creates_all() -> None:
    plan = make_plan(frozenset({"b.com", "a.com"}), [], TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan == SyncPlan(to_create=("a.com", "b.com"), to_delete=(), kept=0, skipped_rejected=0, routed_elsewhere=())


def test_steady_state_noop() -> None:
    existing = [_managed("1", "a.com")]  # how Cloudflare lists a route created as "*.a.com"
    plan = make_plan(frozenset({"*.a.com"}), existing, TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan == SyncPlan(to_create=(), to_delete=(), kept=1, skipped_rejected=0, routed_elsewhere=())


def test_removed_host_deleted() -> None:
    gone = _managed("2", "old.com")
    plan = make_plan(frozenset({"a.com"}), [_managed("1", "a.com"), gone], TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan.to_delete == (gone,)
    assert plan.to_create == ()
    assert plan.kept == 1


def test_foreign_route_untouched_and_not_duplicated() -> None:
    foreign = ExistingRoute(id="9", hostname="a.com", comment="hand-made", tunnel_id=TUNNEL)
    untagged = ExistingRoute(id="8", hostname="zzz.com", comment=None, tunnel_id=TUNNEL)
    similar = ExistingRoute(id="7", hostname="yyy.com", comment=TAG + " extra", tunnel_id=TUNNEL)
    plan = make_plan(frozenset({"a.com", "b.com"}), [foreign, untagged, similar], TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan.to_create == ("b.com",)
    assert plan.to_delete == ()


def test_duplicate_managed_routes_deleted() -> None:
    first, dup = _managed("1", "a.com"), _managed("2", "A.com")
    plan = make_plan(frozenset({"a.com"}), [first, dup], TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan.to_delete == (dup,)
    assert plan.kept == 1


def test_case_and_trailing_dot_do_not_churn() -> None:
    existing = [_managed("1", "Example.COM.")]
    plan = make_plan(frozenset({"*.example.com"}), existing, TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan == SyncPlan(to_create=(), to_delete=(), kept=1, skipped_rejected=0, routed_elsewhere=())


def test_rejected_skipped_and_counted() -> None:
    plan = make_plan(
        frozenset({"a.com", "bad.com"}), [], TAG, frozenset({"bad.com", "unrelated.com"}), tunnel_id=TUNNEL
    )
    assert plan.to_create == ("a.com",)
    assert plan.skipped_rejected == 1


def test_same_route_listed_twice_is_kept_not_deleted() -> None:
    route = _managed("1", "a.com")
    plan = make_plan(frozenset({"a.com"}), [route, route], TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan == SyncPlan(to_create=(), to_delete=(), kept=1, skipped_rejected=0, routed_elsewhere=())


def test_build_desired_drops_cloudflare_reserved_hosts() -> None:
    gfw = ParseResult(
        hosts=frozenset({"a.com", "cloudflarestatus.com", "dns.cloudflare.com"}), exceptions=frozenset(), skipped=0
    )
    assert build_desired([gfw]) == frozenset({"*.a.com"})


def test_route_on_other_tunnel_blocks_create_and_is_never_deleted() -> None:
    elsewhere = ExistingRoute(id="5", hostname="a.com", comment=TAG, tunnel_id=OTHER_TUNNEL)
    obsolete_elsewhere = ExistingRoute(id="6", hostname="old.com", comment=TAG, tunnel_id=OTHER_TUNNEL)
    plan = make_plan(
        frozenset({"*.a.com", "*.b.com"}), [elsewhere, obsolete_elsewhere], TAG, frozenset(), tunnel_id=TUNNEL
    )
    assert plan == SyncPlan(
        to_create=("*.b.com",), to_delete=(), kept=0, skipped_rejected=0, routed_elsewhere=("*.a.com",)
    )


def test_route_with_unknown_tunnel_is_treated_as_other_tunnel() -> None:
    unknown = ExistingRoute(id="5", hostname="old.com", comment=TAG, tunnel_id=None)
    plan = make_plan(frozenset(), [unknown], TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan.to_delete == ()


def test_tunnel_id_compared_case_insensitively() -> None:
    route = ExistingRoute(id="1", hostname="old.com", comment=TAG, tunnel_id=TUNNEL.upper())
    plan = make_plan(frozenset(), [route], TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan.to_delete == (route,)


def test_wildcard_and_bare_domain_are_one_route() -> None:
    literal = _managed("1", "*.a.com")
    plan = make_plan(frozenset({"*.a.com"}), [literal], TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan == SyncPlan(to_create=(), to_delete=(), kept=1, skipped_rejected=0, routed_elsewhere=())


def test_wildcard_and_bare_domain_listed_together_are_duplicates() -> None:
    first, dup = _managed("1", "a.com"), _managed("2", "*.a.com")
    plan = make_plan(frozenset({"*.a.com"}), [first, dup], TAG, frozenset(), tunnel_id=TUNNEL)
    assert plan.to_delete == (dup,)
    assert plan.kept == 1


def test_rejected_matches_wildcard_insensitively() -> None:
    plan = make_plan(frozenset({"*.bad.com"}), [], TAG, frozenset({"bad.com"}), tunnel_id=TUNNEL)
    assert plan.to_create == ()
    assert plan.skipped_rejected == 1


def test_network_key_matches_canonical_cidr_and_keeps_networks_distinct() -> None:
    existing = [_managed("1", "2001:DB8::/32"), _managed("2", "10.0.0.0/8"), _managed("3", "10.0.0.0/16")]
    plan = make_plan(
        frozenset({"2001:db8::/32", "10.0.0.0/8", "1.2.3.4/32"}),
        existing,
        TAG,
        frozenset(),
        tunnel_id=TUNNEL,
        key=canonical_network,
    )
    assert plan.to_create == ("1.2.3.4/32",)
    assert [route.id for route in plan.to_delete] == ["3"]
    assert plan.kept == 2
