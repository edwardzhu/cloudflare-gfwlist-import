from cloudflare_gfwlist_import.parser import ParseResult
from cloudflare_gfwlist_import.plan import ExistingRoute, SyncPlan, build_desired, canonical, make_plan

TAG = "managed-by:cloudflare-gfwlist-import"


def _managed(route_id: str, hostname: str) -> ExistingRoute:
    return ExistingRoute(id=route_id, hostname=hostname, comment=TAG)


def test_canonical() -> None:
    assert canonical("Example.COM.") == "example.com"
    assert canonical("*.Example.com") == "*.example.com"


def test_build_desired_expands_and_excepts() -> None:
    gfw = ParseResult(hosts=frozenset({"a.com", "b.com"}), exceptions=frozenset({"b.com"}), skipped=0)
    extra = ParseResult(hosts=frozenset({"c.com"}), exceptions=frozenset(), skipped=0)
    assert build_desired([gfw, extra]) == frozenset({"a.com", "*.a.com", "c.com", "*.c.com"})


def test_build_desired_exception_from_any_list_applies() -> None:
    gfw = ParseResult(hosts=frozenset({"a.com"}), exceptions=frozenset(), skipped=0)
    extra = ParseResult(hosts=frozenset(), exceptions=frozenset({"a.com"}), skipped=0)
    assert build_desired([gfw, extra]) == frozenset()


def test_first_run_creates_all() -> None:
    plan = make_plan(frozenset({"b.com", "a.com"}), [], TAG, frozenset())
    assert plan == SyncPlan(to_create=("a.com", "b.com"), to_delete=(), kept=0, skipped_rejected=0)


def test_steady_state_noop() -> None:
    existing = [_managed("1", "a.com"), _managed("2", "*.a.com")]
    plan = make_plan(frozenset({"a.com", "*.a.com"}), existing, TAG, frozenset())
    assert plan == SyncPlan(to_create=(), to_delete=(), kept=2, skipped_rejected=0)


def test_removed_host_deleted() -> None:
    gone = _managed("2", "old.com")
    plan = make_plan(frozenset({"a.com"}), [_managed("1", "a.com"), gone], TAG, frozenset())
    assert plan.to_delete == (gone,)
    assert plan.to_create == ()
    assert plan.kept == 1


def test_foreign_route_untouched_and_not_duplicated() -> None:
    foreign = ExistingRoute(id="9", hostname="a.com", comment="hand-made")
    untagged = ExistingRoute(id="8", hostname="zzz.com", comment=None)
    similar = ExistingRoute(id="7", hostname="yyy.com", comment=TAG + " extra")
    plan = make_plan(frozenset({"a.com", "b.com"}), [foreign, untagged, similar], TAG, frozenset())
    assert plan.to_create == ("b.com",)
    assert plan.to_delete == ()


def test_duplicate_managed_routes_deleted() -> None:
    first, dup = _managed("1", "a.com"), _managed("2", "A.com")
    plan = make_plan(frozenset({"a.com"}), [first, dup], TAG, frozenset())
    assert plan.to_delete == (dup,)
    assert plan.kept == 1


def test_case_and_trailing_dot_do_not_churn() -> None:
    existing = [_managed("1", "Example.COM."), _managed("2", "*.EXAMPLE.com")]
    plan = make_plan(frozenset({"example.com", "*.example.com"}), existing, TAG, frozenset())
    assert plan == SyncPlan(to_create=(), to_delete=(), kept=2, skipped_rejected=0)


def test_rejected_skipped_and_counted() -> None:
    plan = make_plan(frozenset({"a.com", "bad.com"}), [], TAG, frozenset({"bad.com", "unrelated.com"}))
    assert plan.to_create == ("a.com",)
    assert plan.skipped_rejected == 1


def test_same_route_listed_twice_is_kept_not_deleted() -> None:
    route = _managed("1", "a.com")
    plan = make_plan(frozenset({"a.com"}), [route, route], TAG, frozenset())
    assert plan == SyncPlan(to_create=(), to_delete=(), kept=1, skipped_rejected=0)


def test_build_desired_drops_cloudflare_reserved_hosts() -> None:
    gfw = ParseResult(
        hosts=frozenset({"a.com", "cloudflarestatus.com", "dns.cloudflare.com"}), exceptions=frozenset(), skipped=0
    )
    assert build_desired([gfw]) == frozenset({"a.com", "*.a.com"})
