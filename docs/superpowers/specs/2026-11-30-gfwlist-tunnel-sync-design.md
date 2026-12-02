# GFWList → Cloudflare Tunnel Hostname Routes Sync — Design

Date: 2026-11-30
Status: Draft, awaiting approval

## 1. Intent

Keep a Cloudflare Tunnel's **private hostname routes** in sync with GFWList
(https://github.com/gfwlist/gfwlist) plus the owner's own extra lists, so that
devices connected through the Cloudflare One (WARP) client send traffic for
those domains through the tunnel, and out of the `cloudflared` host.

The tool runs unattended in a Docker container on an Oracle VM. The VM can
reach GitHub and the Cloudflare API directly with no network restrictions.
Each run downloads the lists, works out the desired set of hostnames, and
creates or deletes routes on one tunnel until it matches.

## 2. Goals, non-goals, anti-goals

**Goals**
- Sync GFWList plus zero or more owner-supplied extra lists into the hostname
  routes of a single tunnel.
- Run on a configurable interval (e.g. `1h`, `6h`, `12h`, `24h`, `7d`) inside
  one long-running container, plus a `--once` mode.
- Idempotent: a run with no upstream change makes zero write calls, apart
  from retrying hostnames that failed transiently last time (see 5.3).
- Remove routes this tool created once their domain leaves every source list.
- Never modify or delete routes the tool did not create.
- Dry-run mode that reports the plan without writing.
- Clear per-run logs on stdout (`docker logs`).

**Non-goals**
- Managing CIDR (IP) routes, public hostnames, virtual networks, Gateway
  policies, split-tunnel settings, or WARP client settings.
- Supporting multiple tunnels or multiple accounts in one container (run
  another container instead).
- Exclusion lists or a mass-deletion safety brake (explicitly declined by the
  owner).
- A web UI, metrics endpoint, or notifications.

**Anti-goals (failure even if it "works")**
- Touching routes the owner created by hand or another tool created.
- Deleting routes because a download failed, returned garbage, or parsed to
  nothing. (This is error handling, not a safety brake: a run that can't
  build a trustworthy desired set must not write anything.)
- Leaking the API token (CLI args, logs, image layers).

## 3. Constraints and facts (verified 2026-11-30)

**Cloudflare API: hostname routes** (official API docs)
- `GET    /accounts/{account_id}/zerotrust/routes/hostname`: list. Query
  params: `tunnel_id`, `comment`, `hostname` (case-insensitive substring),
  `is_deleted`, `page` (min 1), `per_page` (max 1000). Envelope:
  `result[]`, `result_info{count,page,per_page,total_count}`.
- `POST   /accounts/{account_id}/zerotrust/routes/hostname`: create one
  route. Body: `hostname`, `tunnel_id`, `comment`. **No bulk endpoint.**
- `PATCH  .../hostname/{hostname_route_id}`: partial update.
- `DELETE .../hostname/{hostname_route_id}`: delete.
- Route object: `id`, `hostname`, `tunnel_id`, `tunnel_name`, `comment`,
  `tun_type`, `created_at`, `deleted_at`.
- Token permission: `Cloudflare Tunnel Write` (or `Cloudflare One Networks
  Write`). Auth header: `Authorization: Bearer <token>`.
- Official Python SDK `cloudflare` (v5.10.0, released 2026-11-05) exposes
  this as `client.zero_trust.networks.hostname_routes` (`list`, `create`, `delete`, `get`, and an update method)
  with auto-pagination.

**Hostname rules** (Cloudflare One docs)
- Hostname < 255 characters.
- At most one `*`, and it must be the whole leftmost label (`*.example.com`).
- A wildcard matches exactly **one** level: `*.example.com` covers
  `a.example.com`, not `a.b.example.com`. Coverage of the apex by the
  wildcard isn't documented.

**Limits**
- 50,000 routes per account (CIDR + hostname routes combined, shared with
  Cloudflare Mesh).
- Cloudflare's general API rate limit is roughly 1,200 requests per 5 minutes
  per user. Treat it as approximate and rely on 429 handling, not on the number.

**GFWList shape** (snapshot 2026-11-30, jsDelivr mirror of `master`)
- Base64-encoded AutoProxy text, wrapped lines; ~4,460 decoded lines; header
  `[AutoProxy 0.2.9]`, comment lines start with `!`.
- ~4,356 rules: ~4,075 `||domain`, ~275 `|http(s)://…` URL rules,
  3 `@@` whitelist rules, a couple of bare-host rules, no regex rules today.
- ~4,330 unique hosts after normalisation (3,733 two-label, 564 three-label,
  33 deeper). That is **~8,700 routes** with apex + wildcard per host, well
  under the 50,000 cap.

**Runtime**
- Python ≥ 3.14, packaged with `uv` (`uv_build` backend), existing
  `src/cloudflare_gfwlist_import/` layout and `cloudflare-gfwlist-import`
  console script.

## 4. Approaches considered

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Long-running container with a built-in interval loop (`SYNC_INTERVAL=6h`), runs immediately at start, plus `--once`. | One `docker run -d --restart unless-stopped`; intervals like `7d` map directly. Schedule counts from container start, not wall clock; a restart triggers an immediate sync. |
| B | One-shot container, scheduled by host cron / systemd timer. | Simplest image, exact wall-clock times; scheduling lives outside the image, and cron can't express "every 7 days" cleanly. |
| C | Cron runner (e.g. supercronic) inside the container with `CRON_SCHEDULE`. | Self-contained, wall-clock; extra binary, cron syntax for what the owner thinks of as plain intervals. |

The owner picked **A**. `--once` keeps B-style use available.

API client: the official `cloudflare` SDK rather than hand-rolled HTTP,
because it handles auth, pagination, and retry on 429/5xx.

## 5. Design

### 5.1 Configuration (environment variables)

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `CLOUDFLARE_API_TOKEN` | yes | none | Bearer token with Cloudflare Tunnel Write. |
| `CLOUDFLARE_ACCOUNT_ID` | yes | none | Account that owns the tunnel. |
| `CLOUDFLARE_TUNNEL_ID` | yes | none | Target tunnel UUID. |
| `GFWLIST_URL` | no | `https://raw.githubusercontent.com/gfwlist/gfwlist/master/gfwlist.txt` | GFWList source. |
| `EXTRA_LISTS` | no | empty | Comma-separated local paths and/or `http(s)` URLs. |
| `SYNC_INTERVAL` | no | `6h` | Duration: integer + `m`/`h`/`d` (e.g. `30m`, `12h`, `7d`). Matches GFWList's own `! Expires: 6h`. |
| `ROUTE_COMMENT` | no | `managed-by:cloudflare-gfwlist-import` | Ownership tag written to every created route. |
| `DRY_RUN` | no | `false` | Plan and log only, no writes. |
| `LOG_LEVEL` | no | `INFO` | Standard logging level. |

CLI flags `--once` and `--dry-run` override the env for a single invocation.
Validation happens at startup: missing or invalid values (non-UUID tunnel ID,
bad duration, unreadable extra-list path) exit non-zero with a clear message
before any network call. The token is never logged or echoed.

The README's current `python main.py <domain> <tunnel-id> <api-key>` usage is
replaced: `<domain>` doesn't correspond to anything the API needs, and a token
on the command line leaks into shell history and `ps`.

### 5.2 Sources and parsing

**Fetch**
- GFWList URL and URL entries in `EXTRA_LISTS` are fetched over HTTPS with a
  timeout. Local paths are read from disk (mounted into the container).
- Base64 detection: if the whole body (whitespace stripped) decodes as base64
  to UTF-8 text, use the decoded text; otherwise treat it as plain text. This
  lets extra lists be plain text while GFWList stays base64.

**Parse (one parser for every source, AutoProxy-compatible)**

| Line | Result |
|---|---|
| empty, `!…`, `[AutoProxy…]` | ignored |
| `\|\|example.com` (optionally trailing `/`, `^`, path) | host `example.com` |
| `\|http://example.com/path`, `\|https://…` | host `example.com` |
| `http://…` / `https://…` without leading `\|` | host from URL |
| bare `example.com` or `example.com/path` | host `example.com` |
| `@@…` (whitelist) | host collected into the **exception set** |
| `/regex/` | skipped, counted |
| anything containing `*` in the host part, IP literals, hosts without a dot, invalid names | skipped, counted |

Normalisation for each host: strip port, trailing dot and leading `.`/`*.`;
lowercase; convert IDN to ASCII (IDNA/punycode); validate labels
(1–63 chars, LDH, total < 255 including the `*.` prefix).

**Desired set**
- `hosts = (union of hosts from all sources) − exception hosts`. Exceptions
  remove exact host matches only. A wildcard route can't exclude a deeper
  subdomain, so an `@@` for a subdomain of a listed domain has no effect,
  and the run logs it at DEBUG.
- Each host `h` yields two route hostnames: `h` and `*.h`. Duplicates
  collapse. A host like `a.example.com` listed alongside `example.com` is
  already covered by `*.example.com`, but keeping its own pair is harmless,
  and `*.a.example.com` extends coverage one level deeper.

**Known coverage gap (documented, not fixable by the API):** subdomains two or
more levels below a listed domain (e.g. `a.b.example.com`) are not routed
unless they appear in a list themselves.

### 5.3 Sync algorithm (one run)

1. Build the desired route set (5.2). **If any source fails to fetch or
   decode, or the GFWList source yields zero hosts, abort the run, log an
   error, and write nothing.** An extra list that fetches fine but is empty is
   allowed.
2. List existing routes with `tunnel_id = CLOUDFLARE_TUNNEL_ID`,
   `is_deleted = false`, `per_page = 1000`, all pages. Filter client-side to
   routes whose `comment` equals `ROUTE_COMMENT` exactly: these are *managed*.
   Routes on the tunnel with any other comment are *foreign*.
3. Compare case-insensitively on hostname:
   - `to_create = desired − managed − foreign` (a foreign route already
     covering a hostname is left alone and not duplicated).
   - `to_delete = managed − desired`.
   - Managed routes in desired are kept. Duplicate managed routes for the same
     hostname, which a crashed earlier run could leave behind: keep one,
     delete the rest.
4. If dry-run: log counts plus the first N hostnames of each bucket and stop.
5. Apply creates, then deletes, sequentially. A single failed call is logged
   with hostname and Cloudflare error code/message, and the run continues.
   Failures fall into two kinds:
   - **Rejected:** a 4xx other than 401/403/429, e.g. the API calls the
     hostname invalid or conflicting, or it's already routed to another
     tunnel. Logged as a warning, then added to an in-memory *rejected set*
     that later runs skip (logged as one count per run, not one line per
     host). The set lives only in memory: restarting the container retries
     everything once. There's no persistent state and no volume.
   - **Transient:** 5xx, network errors, or retries exhausted on 429.
     Logged as an error and retried on the next run.
   - 401/403 aborts the whole run: the token is wrong and every call would
     fail the same way.
6. Log a summary: desired, kept, created, deleted, failed, skipped-by-parser,
   and duration.

No PATCH is needed: the only mutable field is `comment`, which is the ownership
tag itself, and `hostname`/`tunnel_id` changes are expressed as
delete + create.

### 5.4 Rate limiting and retries

- Writes are sequential (no concurrency). The SDK retries 429/5xx. Configure
  `max_retries` higher than its default (e.g. 5) so long first runs survive
  throttling.
- Additionally pace writes client-side to stay under ~1,200 per 5 min
  (e.g. ~3.5 writes/s). Expected first run: ~8,700 creates ≈ 40 minutes;
  steady-state runs: a handful of calls.
- If a run is still going when the next interval fires, the next run waits;
  runs never overlap.

### 5.5 Scheduler and process behaviour

- `cloudflare-gfwlist-import` (default): run once immediately, then sleep
  `SYNC_INTERVAL` measured from the **end** of the previous run, forever.
- `--once`: one run. Exit code 0 on success, including runs where only
  *rejected* items failed (they're warnings). Exit code 1 if the run aborted
  or any *transient* failure remained.
- Loop mode never exits on a failed run; it logs and waits for the next tick.
  It exits non-zero only on invalid configuration.
- Handles SIGTERM/SIGINT: stop sleeping immediately. If mid-run, finish the
  current API call, then exit (no new calls). `docker stop` therefore works
  promptly.

### 5.6 Code structure

```
src/cloudflare_gfwlist_import/
  __init__.py        # main(): CLI entry (argparse), wires everything
  config.py          # frozen dataclass Settings, env parsing + validation
  sources.py         # fetch URL/path, base64 detection
  parser.py          # AutoProxy lines → ParseResult(hosts, exceptions, skipped)
  hostnames.py       # normalise/validate host, expand to {h, *.h}
  plan.py            # pure diff: desired × existing → SyncPlan(create, delete, keep)
  cloudflare_api.py  # thin wrapper over the SDK: list_routes, create_route, delete_route
  sync.py            # one run: build desired, list, plan, apply, summary
  scheduler.py       # interval loop, signal handling
```

`parser`, `hostnames` and `plan` are pure functions over immutable data
(frozensets, frozen dataclasses). They carry most of the logic and are unit
tested without network access. `cloudflare_api` sits behind a small protocol
so `sync` can be tested with an in-memory fake.

### 5.7 Packaging

- Dependencies: `cloudflare` (SDK; brings `httpx`). Dev: `pytest`,
  `pytest-cov`, `respx` (HTTP mocking for `sources`).
- Dockerfile: multi-stage, `uv` to build and install into a
  `python:3.14-slim` runtime, run as a non-root user, entrypoint
  `cloudflare-gfwlist-import`. No secrets baked in; `.dockerignore` excludes
  `.git`, `.env`, tests.
- README rewritten: required token permission, env table, `docker run`
  example with `--restart unless-stopped`, mounting an extra list
  (`-v ./extra.txt:/config/extra.txt:ro -e EXTRA_LISTS=/config/extra.txt`),
  WARP client prerequisites (below), and the coverage gap.

### 5.7a Distribution (CI and registry)

The owner publishes the image to **both Docker Hub and GitHub Container
Registry** and pulls it on the Oracle VM from either one. The VM's CPU
architecture isn't fixed (Oracle free tier is usually ARM), so images are
multi-arch.

- **GHCR:** `ghcr.io/edwardzhu/cloudflare-gfwlist-import`, pushed with the
  workflow's `GITHUB_TOKEN` (`packages: write`).
- **Docker Hub:** `<DOCKERHUB_USERNAME>/cloudflare-gfwlist-import`. The
  workflow logs in with repository secrets `DOCKERHUB_USERNAME` and
  `DOCKERHUB_TOKEN` (a Docker Hub access token with Read & Write scope, not
  the account password). The image name is derived from the username secret,
  so no username is hard-coded.
- One build pushes the same multi-arch manifest to both registries with
  identical tags (`docker/metadata-action` with two `images:` entries).
- If the Docker Hub secrets are missing (e.g. on a fork), the workflow
  skips the Docker Hub login and push and still publishes to GHCR.
- GitHub Actions workflow (`.github/workflows/ci.yml`):
  - On pull requests and pushes to `main`: `uv sync`, then lint and
    `pytest` with coverage (fail below 80%).
  - On push to `main` (after tests pass): build `linux/amd64` +
    `linux/arm64` with Buildx/QEMU and push tags `edge` and `sha-<short>`.
  - On tag `v*.*.*`: same build, push `X.Y.Z`, `X.Y`, and `latest`.
  - Pull requests build the image without pushing, to catch Dockerfile
    breakage.
- The README shows `docker run -d --restart unless-stopped …` with both
  image names, and lists one-time setup:
  - add the `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` repository secrets;
  - make the GHCR package public in GitHub's package settings, or
    `docker login ghcr.io` on the VM with a read-only PAT;
  - a Docker Hub repository that is public, or private with `docker login`
    on the VM (Docker Hub creates the repository on first push).
- Updating on the VM is `docker pull` plus re-creating the container.
  Auto-update (e.g. Watchtower) is out of scope.

### 5.8 Prerequisites outside this tool (documented in README)

For hostname routes to take effect, the owner's Zero Trust setup needs:
`cloudflared` ≥ 2025.7.0; Gateway proxy with TCP and UDP enabled; the WARP
client ≥ 2025.4.929.0 in Traffic and DNS mode; split tunnels routing
`172.64.128.0/20` and `2606:4700:0cf1:4000::/64` through WARP; and no Local
Domain Fallback entries for the listed TLDs.

### 5.9 Testing

- Unit: parser (every line type in 5.2 using real GFWList samples), host
  normalisation (IDN, ports, invalid labels, length limit), base64 detection,
  plan diff (create/delete/keep/duplicates/foreign routes, case-insensitivity),
  config validation, duration parsing.
- Integration: `sync` against an in-memory fake API (first run, steady state,
  removal, per-item failure, aborted fetch writes nothing); `sources` with
  `respx`.
- Target ≥ 80% coverage. A small checked-in GFWList fixture (subset) keeps
  tests offline.

## 6. Risks and first step

- **Public domains as hostname routes are undocumented.** Cloudflare documents
  hostname routes for private apps. Public domains should work, since
  `cloudflared` resolves the name on its host and connects out from there,
  but this is unproven. **First implementation step:** with the owner's
  token, create one route (e.g. `ifconfig.me` + `*.ifconfig.me`) on the
  tunnel by API, confirm from a WARP client that traffic exits via the VM,
  and record whether `*.h` also covers the apex `h`. If it does, the
  expansion in 5.2 drops to the wildcard only and halves the route count.
  **This probe is a go/no-go gate.** The builder creates the route. The owner
  checks from a WARP-connected device (e.g. `curl ifconfig.me` returns the
  Oracle VM's IP). If traffic does not exit via the VM, stop before any
  other work and return to design: the fallback (e.g. CIDR routes from DNS
  resolution) is a different project.
- API rejects some GFWList hostnames (e.g. hosts on Cloudflare-proxied zones
  or reserved names): classified as *rejected* (5.3), skipped for the rest of
  the container's life, not counted as run failures.

## 7. Calls made by the designer (owner to check)

- Default `SYNC_INTERVAL=6h`, matching GFWList's `Expires: 6h`.
- Default ownership tag `managed-by:cloudflare-gfwlist-import`, exact-match.
- Each host maps to two routes (`h` and `*.h`) pending the apex test in §6.
- `@@` whitelist lines remove exact hosts only.
- Failed/empty GFWList fetch aborts the run with no writes.
- Foreign routes for a hostname suppress creating a managed duplicate.
- Interval measured from end of the previous run; runs never overlap.
- Permanently rejected hostnames are remembered in memory only, no state
  file. `--once` treats them as warnings (exit 0).
- The §6 probe gates everything else; the owner does the WARP-side check.
- Docker Hub + GHCR with identical tags; multi-arch (amd64 + arm64);
  `latest` only from version tags, `edge` from `main`. Docker Hub push is
  skipped when its secrets are absent.

## 8. Left to the builder

- Exact pacing implementation and SDK retry settings.
- Log format (plain text vs JSON lines) and how many sample hostnames dry-run
  prints.
- How `--dry-run` output is ordered.
- Dockerfile details (base image digest pinning, uv version, cache mounts).
