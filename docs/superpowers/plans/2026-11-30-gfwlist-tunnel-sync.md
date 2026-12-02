# GFWList → Tunnel Hostname Routes Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Dockerised Python service that keeps one Cloudflare Tunnel's hostname routes in sync with GFWList plus extra lists, published to Docker Hub and GHCR.

**Architecture:** Pure core (`hostnames`, `parser`, `plan`) over immutable data, with thin I/O edges (`sources` via httpx, `cloudflare_api` via the official SDK). `sync` orchestrates one run. `scheduler` loops on an interval with signal handling.

**Tech Stack:** Python 3.14, uv / uv_build, `cloudflare` SDK 5.10, httpx, pytest + pytest-cov + respx, ruff, Docker Buildx, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-11-30-gfwlist-tunnel-sync-design.md`

## Global Constraints

- `requires-python = ">=3.14"`; runtime dependency is `cloudflare` only (httpx comes with it).
- Env vars and defaults exactly as spec §5.1 (`SYNC_INTERVAL=6h`, `ROUTE_COMMENT=managed-by:cloudflare-gfwlist-import`, `GFWLIST_URL=https://raw.githubusercontent.com/gfwlist/gfwlist/master/gfwlist.txt`).
- The token is never logged or put in `repr`.
- Never modify or delete a route whose `comment` isn't exactly `ROUTE_COMMENT`.
- Any source failure, or zero hosts from GFWList, means no writes.
- Writes are sequential and paced at ≥ 0.3 s apart; SDK `max_retries=5`.
- Immutable data: frozen dataclasses, tuples, frozensets.
- Coverage ≥ 80%: `uv run pytest --cov=cloudflare_gfwlist_import --cov-fail-under=80`.

## Review Focus

1. GFWList URL returns an HTML error page or non-base64 garbage: it parses to zero hosts, so the run aborts with no deletes. (Task 5, `test_gfwlist_zero_hosts_aborts_without_writes`)
2. Existing routes whose hostname differs only in case or a trailing dot: no create/delete churn. (Task 3, `test_case_and_trailing_dot_do_not_churn`)
3. Odd rule shapes (`||.example.com`, `||*.example.com`, `|https://Example.COM:443/x`, `||例子.中国`): normalised, not dropped. (Task 1, `test_odd_rule_shapes_normalise`)
4. 401/403 on the first write: the run aborts immediately with no further calls. (Task 5, `test_auth_error_aborts_run`)
5. SIGTERM during a long first run: stops before the next write. (Task 5, `test_stop_event_halts_writes`)

---

### Task 1: Hostnames and AutoProxy parser

**Files:**
- Create: `src/cloudflare_gfwlist_import/hostnames.py`, `src/cloudflare_gfwlist_import/parser.py`
- Test: `tests/test_hostnames.py`, `tests/test_parser.py`, `tests/fixtures/gfwlist_sample.txt` (≈40 decoded lines covering every rule type in spec §5.2)

**Interfaces:**
- Produces:
  - `normalize_host(raw: str) -> str | None`: strips scheme, path, port, leading `.`/`*.`, trailing dot; lowercases; IDNA-encodes. Returns `None` for IP literals, no-dot names, `*` left anywhere, invalid labels, or total length ≥ 253 (leaving room for `*.`).
  - `expand_host(host: str) -> tuple[str, str]`: returns `(host, "*." + host)`.
  - `@dataclass(frozen=True) ParseResult(hosts: frozenset[str], exceptions: frozenset[str], skipped: int)`
  - `parse_rules(text: str) -> ParseResult`

- [ ] **Step 1: Write failing tests**
  - `test_normalize_basic`: `"Example.COM." → "example.com"`, `"1.2.3.4" → None`, `"localhost" → None`, `"a*b.com" → None`.
  - `test_odd_rule_shapes_normalise`: `parse_rules("||.example.com\n||*.example.org\n|https://Example.NET:443/x\n||例子.中国")` gives hosts `{"example.com","example.org","example.net","xn--fsqu00a.xn--fiqs8s"}`.
  - `test_rule_types`: `||a.com`, `|http://b.com/p`, `http://c.com`, `d.com/path`, `@@||e.com` (lands in exceptions), `/regex/` (skipped), `! comment`, `[AutoProxy 0.2.9]`, blank.
  - `test_fixture_counts`: fixture parses to its known host, exception and skipped counts.
- [ ] **Step 2:** `uv run pytest tests/test_hostnames.py tests/test_parser.py -v`. Expected: FAIL (ImportError).
- [ ] **Step 3:** Implement. Use `ipaddress.ip_address` for IP detection, `str.encode("idna")` for IDN, and the regex `^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$` per label.
- [ ] **Step 4:** Re-run. Expected: PASS.
- [ ] **Step 5:** `git commit -m "feat: parse AutoProxy rules into hostnames"`

### Task 2: Sources and config

**Files:**
- Create: `src/cloudflare_gfwlist_import/sources.py`, `src/cloudflare_gfwlist_import/config.py`
- Test: `tests/test_sources.py`, `tests/test_config.py`

**Interfaces:**
- Produces:
  - `class SourceError(Exception)`
  - `decode_list(body: bytes) -> str`: if the whitespace-stripped body base64-decodes (validate=True) to UTF-8, return the decoded text; otherwise return `body.decode("utf-8")`. Raise `SourceError` if neither works.
  - `load_source(location: str, client: httpx.Client) -> str`: `http(s)://` → GET (timeout 30 s, non-2xx → `SourceError`); anything else is a file path. Wraps every failure in `SourceError` with the location in the message.
  - `class ConfigError(Exception)`
  - `parse_duration(value: str) -> timedelta`: regex `^(\d+)([mhd])$`, value > 0.
  - `@dataclass(frozen=True) Settings(api_token: str (repr=False), account_id: str, tunnel_id: str, gfwlist_url: str, extra_lists: tuple[str, ...], sync_interval: timedelta, route_comment: str, dry_run: bool, log_level: str)`
  - `load_settings(env: Mapping[str, str]) -> Settings`: required vars non-empty; `tunnel_id` must parse as a UUID; `EXTRA_LISTS` split on commas and stripped, with local paths checked readable; `DRY_RUN` accepts `1/true/yes/on` case-insensitive; `LOG_LEVEL` must be a stdlib logging level name.

- [ ] **Step 1: Write failing tests**
  - `test_decode_base64_and_plain`, `test_decode_invalid_utf8_raises`.
  - `test_load_url_ok` / `test_load_url_404_raises` (respx), `test_load_file`, `test_load_missing_file_raises`.
  - `test_parse_duration`: `"30m"→30 min`, `"7d"→7 days`; `"0h"`, `"6"`, `"1w"` → ConfigError.
  - `test_load_settings_defaults`, `test_missing_required_lists_all_names`, `test_bad_tunnel_uuid`, `test_unreadable_extra_list`, `test_token_not_in_repr`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** `git commit -m "feat: load list sources and settings"`

### Task 3: Desired set and sync plan

**Files:**
- Create: `src/cloudflare_gfwlist_import/plan.py`
- Test: `tests/test_plan.py`

**Interfaces:**
- Consumes: `ParseResult`, `expand_host`.
- Produces:
  - `@dataclass(frozen=True) ExistingRoute(id: str, hostname: str, comment: str | None)`
  - `canonical(hostname: str) -> str`: lowercase, strip the trailing dot.
  - `build_desired(results: Sequence[ParseResult]) -> frozenset[str]`: union the hosts, subtract the union of exceptions, then expand each host.
  - `@dataclass(frozen=True) SyncPlan(to_create: tuple[str, ...], to_delete: tuple[ExistingRoute, ...], kept: int, skipped_rejected: int)`
  - `make_plan(desired: frozenset[str], existing: Sequence[ExistingRoute], comment: str, rejected: frozenset[str]) -> SyncPlan`. Managed means `comment == comment` exactly. `to_create` = sorted(desired − managed − foreign − rejected). `to_delete` = managed not in desired, plus extra duplicates of kept hostnames. Compare with `canonical`.

- [ ] **Step 1: Write failing tests**: `test_build_desired_expands_and_excepts`, `test_first_run_creates_all`, `test_steady_state_noop`, `test_removed_host_deleted`, `test_foreign_route_untouched_and_not_duplicated`, `test_duplicate_managed_routes_deleted`, `test_case_and_trailing_dot_do_not_churn`, `test_rejected_skipped_and_counted`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5:** `git commit -m "feat: compute route sync plan"`

### Task 4: Cloudflare API adapter

**Files:**
- Create: `src/cloudflare_gfwlist_import/cloudflare_api.py`
- Test: `tests/test_cloudflare_api.py` (respx against `https://api.cloudflare.com/client/v4`)

**Interfaces:**
- Produces:
  - `class RoutesApi(Protocol)`: `list_routes() -> list[ExistingRoute]`, `create_route(hostname: str) -> None`, `delete_route(route_id: str) -> None`.
  - `class CloudflareRoutesApi(RoutesApi)`, `__init__(api_token, account_id, tunnel_id, comment, max_retries=5)`. Lists with `tunnel_id`, `is_deleted=False`, `per_page=1000`, auto-paginating. Creates with `hostname`, `tunnel_id`, `comment`.
  - `ErrorKind = Literal["rejected", "transient", "fatal"]`
  - `classify_error(exc: Exception) -> ErrorKind`: `AuthenticationError`/`PermissionDeniedError` → fatal; `RateLimitError`, `InternalServerError`, status ≥ 500, `APIConnectionError` → transient; any other `APIStatusError` (4xx) → rejected; anything else → transient.

- [ ] **Step 1: Write failing tests**: `test_list_paginates_and_maps`, `test_create_sends_body`, `test_delete_calls_id_path`, `test_classify_error` (parametrised by status code).
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5:** `git commit -m "feat: add Cloudflare hostname routes adapter"`

### Task 5: One sync run

**Files:**
- Create: `src/cloudflare_gfwlist_import/sync.py`
- Test: `tests/test_sync.py` (an in-memory `FakeRoutesApi` that records calls and can be scripted to raise)

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `@dataclass(frozen=True) RunResult(aborted: bool, created: int, deleted: int, kept: int, rejected: int, transient_failures: int, rejected_hostnames: frozenset[str])`, with property `ok -> bool` (not aborted and `transient_failures == 0`).
  - `run_sync(settings: Settings, api: RoutesApi, fetch: Callable[[str], str], rejected: frozenset[str], pace: Callable[[], None], stop: threading.Event) -> RunResult`. Fetches GFWList then the extras (any `SourceError` aborts the run), aborts if GFWList has 0 hosts, lists routes, plans, and logs the plan. Under dry-run it stops there. Otherwise it creates then deletes, calling `pace()` before each write and checking `stop` before each write. A fatal error aborts the remaining writes. Rejected creates are added to the returned `rejected_hostnames` (always a new frozenset). It ends with one summary log line.

- [ ] **Step 1: Write failing tests**: `test_first_run_creates`, `test_dry_run_no_writes`, `test_source_failure_aborts_without_writes`, `test_gfwlist_zero_hosts_aborts_without_writes`, `test_extra_list_merged`, `test_rejected_create_recorded_and_ok`, `test_transient_failure_not_ok`, `test_auth_error_aborts_run`, `test_stop_event_halts_writes`, `test_token_never_logged` (caplog).
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5:** `git commit -m "feat: run one route sync"`

### Task 6: Scheduler and CLI

**Files:**
- Create: `src/cloudflare_gfwlist_import/scheduler.py`
- Modify: `src/cloudflare_gfwlist_import/__init__.py` (replace the stub)
- Test: `tests/test_scheduler.py`, `tests/test_cli.py`

**Interfaces:**
- Produces:
  - `class Pacer`, `__init__(min_interval: float = 0.3, clock=time.monotonic, sleep=time.sleep)`, `__call__() -> None`.
  - `run_loop(run_once: Callable[[frozenset[str]], RunResult], interval: timedelta, stop: threading.Event) -> None`. Runs immediately, threads `rejected_hostnames` into the next call, waits `stop.wait(interval)` measured from the end of each run, and catches and logs unexpected exceptions without exiting.
  - `main(argv: Sequence[str] | None = None) -> int`: argparse `--once`, `--dry-run`. Returns 2 on `ConfigError` (message to stderr). Configures logging to stdout as `%(asctime)s %(levelname)s %(name)s: %(message)s`. Installs SIGTERM/SIGINT handlers that set `stop`. With `--once` it returns `0 if result.ok else 1`; loop mode returns 0 after stop.

- [ ] **Step 1: Write failing tests**: `test_pacer_spaces_calls` (fake clock), `test_loop_runs_until_stopped_and_threads_rejected`, `test_loop_survives_exception`, `test_main_config_error_returns_2`, `test_main_once_exit_codes` (monkeypatched `run_sync`).
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5:** `git commit -m "feat: add interval scheduler and CLI"`

### Task 7: Docker, CI, README

**Files:**
- Create: `Dockerfile`, `.dockerignore`, `.github/workflows/ci.yml`
- Modify: `README.md` (full rewrite), `pyproject.toml` (ruff + pytest config)

- [ ] **Step 1:** Dockerfile. Builder `ghcr.io/astral-sh/uv:python3.14-trixie-slim` runs `uv sync --locked --no-dev --no-editable`. Runtime `python:3.14-slim-trixie` copies `/app/.venv`, runs as non-root `app` (uid 10001), `ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1`, `ENTRYPOINT ["cloudflare-gfwlist-import"]`. `.dockerignore`: `.git`, `.venv`, `.env*`, `tests`, `docs`, `**/__pycache__`.
- [ ] **Step 2:** `ci.yml`. A `test` job runs `astral-sh/setup-uv`, `uv sync --locked`, `uv run ruff check`, and `uv run pytest --cov=cloudflare_gfwlist_import --cov-fail-under=80`. A `docker` job (needs test) does QEMU + Buildx, logs in to GHCR with `GITHUB_TOKEN`, and logs in to Docker Hub only when `secrets.DOCKERHUB_USERNAME != ''` (exposed through a job env var). `docker/metadata-action` takes images `ghcr.io/${{ github.repository }}` and (conditionally) `docker.io/${{ secrets.DOCKERHUB_USERNAME }}/cloudflare-gfwlist-import`, with tags `edge` (main), `sha` (prefix `sha-`), and semver `{{version}}`, `{{major}}.{{minor}}`, and `latest` on `v*.*.*`. `build-push-action` uses platforms `linux/amd64,linux/arm64` and `push: ${{ github.event_name != 'pull_request' }}`. Permissions are `contents: read`, `packages: write`.
- [ ] **Step 3:** README covering purpose, prerequisites (spec §5.8), token permission, env table, `docker run` with both image names, extra-list mount, one-time registry setup, the first-run duration, the coverage gap, and the §6 probe steps.
- [ ] **Step 4:** Verify: `uv run ruff check && uv run pytest --cov=cloudflare_gfwlist_import --cov-fail-under=80` passes. If Docker is available locally, also check that `docker build .` succeeds and `docker run --rm <img> --once` exits 2 with the missing-env message.
- [ ] **Step 5:** `git commit -m "ci: add Dockerfile, multi-registry publish workflow, and README"`
