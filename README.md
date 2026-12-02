# Cloudflare-GFWList-Import

Keeps a Cloudflare Tunnel's **private hostname routes** in sync with
[GFWList](https://github.com/gfwlist/gfwlist) plus your own extra lists. Devices
connected with the Cloudflare One (WARP) client then send traffic for those
domains through the tunnel and out of the machine running `cloudflared`.

It runs as a long-lived Docker container:

1. Downloads GFWList (and any extra lists) and parses them into hostnames.
2. Lists the tunnel's existing hostname routes.
3. Creates the missing routes and deletes routes it created earlier that are no
   longer listed.
4. Repeats on an interval (default every 6 hours).

Routes the tool creates carry the comment `managed-by:cloudflare-gfwlist-import`.
It only deletes routes that are on the configured tunnel and have that exact
comment. Routes you added by hand, and every route on another tunnel, are never
modified or deleted. Cloudflare allows each hostname on one tunnel only, so a
hostname already routed to another tunnel is skipped and named in the logs.

## Quick start

```bash
docker run -d --name gfwlist-import --restart unless-stopped \
  -e CLOUDFLARE_API_TOKEN=... \
  -e CLOUDFLARE_ACCOUNT_ID=... \
  -e CLOUDFLARE_TUNNEL_ID=... \
  ghcr.io/edwardzhu/cloudflare-gfwlist-import:latest
# or: <your-dockerhub-user>/cloudflare-gfwlist-import:latest

docker logs -f gfwlist-import
```

To try it without changing anything, add `-e DRY_RUN=true`, or run once:

```bash
docker run --rm -e CLOUDFLARE_API_TOKEN=... -e CLOUDFLARE_ACCOUNT_ID=... -e CLOUDFLARE_TUNNEL_ID=... \
  ghcr.io/edwardzhu/cloudflare-gfwlist-import:latest --once --dry-run
```

Keep the token out of your shell history by putting the variables in a file
(`--env-file ./gfwlist.env`, with `chmod 600`).

## Configuration

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `CLOUDFLARE_API_TOKEN` | yes | none | Account API token. See [API token](#api-token). |
| `CLOUDFLARE_ACCOUNT_ID` | yes | none | Account that owns the tunnel. |
| `CLOUDFLARE_TUNNEL_ID` | yes | none | Tunnel UUID (Zero Trust → Networks → Tunnels). |
| `GFWLIST_URL` | no | `https://raw.githubusercontent.com/gfwlist/gfwlist/master/gfwlist.txt` | GFWList source. |
| `EXTRA_LISTS` | no | empty | Comma-separated local file paths and/or `http(s)` URLs. |
| `SYNC_INTERVAL` | no | `6h` | Integer plus `m`, `h` or `d`: `30m`, `1h`, `12h`, `24h`, `7d`. |
| `ROUTE_COMMENT` | no | `managed-by:cloudflare-gfwlist-import` | Ownership tag written to and matched on routes. |
| `DRY_RUN` | no | `false` | Log the planned changes without writing. |
| `LOG_LEVEL` | no | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`. |

Command-line flags:

- `--once`: run a single sync and exit. Exit code 0 means it succeeded; 1 means
  the run aborted or some writes failed temporarily.
- `--dry-run`: same as `DRY_RUN=true`.

An invalid configuration exits with code 2 before any network call.

### API token

Create a custom token (My Profile → API Tokens → Create Token → Custom token)
with these **account** permissions:

| Permission | Level | Used for |
|---|---|---|
| Cloudflare One Networks | Edit | List, create and delete hostname routes |
| Cloudflare One Connector: cloudflared | Read | Check that `CLOUDFLARE_TUNNEL_ID` exists |

Under **Account Resources**, include only the account that owns the tunnel.
Optionally restrict **Client IP Address Filtering** to the host running the
container, and set a TTL so the token expires and gets rotated.

A single **Cloudflare Tunnel → Edit** permission also works, but it can manage the
tunnels themselves, not only their routes. Don't use the Global API Key.

### Extra lists

Extra lists use the same syntax as GFWList, and may be plain text or base64.
Each line is a domain and covers its subdomains too:

```text
! my additions
||example.com
another-example.org
@@||allowed.example.com
```

Mount a local file into the container:

```bash
docker run ... \
  -v "$PWD/extra.txt:/config/extra.txt:ro" \
  -e EXTRA_LISTS=/config/extra.txt \
  ghcr.io/edwardzhu/cloudflare-gfwlist-import:latest
```

## How domains become routes

- Each domain `example.com` becomes one route, sent as `*.example.com`.
  Cloudflare saves it as `example.com` and won't accept `example.com` as a second
  route (error 1108), so a domain and its wildcard are always one route.
- Cloudflare wildcards match exactly **one** label, so `a.b.example.com` isn't
  covered unless it's listed itself. This is a limit of hostname routes.
- `@@` exception lines remove that exact domain. They can't carve a subdomain out
  of a parent domain's wildcard.
- Regex rules and IP addresses can't be hostname routes. They're skipped and
  counted in the logs.
- Cloudflare's own domains (`cloudflare.com`, `cloudflare-dns.com`,
  `cloudflare-ipfs.com`, `cloudflarestatus.com`, `one.one.one.one`, and their
  subdomains) are skipped. Cloudflare rejects them with error 1110 "hostname is
  reserved". To skip any other domain, add an `@@||domain` line to an extra list.
- The current GFWList produces about 4,400 domains, so about 4,400 routes. The
  account limit is 50,000 routes (CIDR and hostname routes combined).

## Behaviour and safety

- If any list fails to download, or GFWList yields no hosts, the run changes
  nothing and the next interval tries again.
- Writes run one at a time, about 3 per second, to stay under Cloudflare's API
  rate limit. The **first run takes roughly 25 minutes**; later runs make only a
  handful of calls.
- Hostnames that Cloudflare permanently rejects (for example, one routed to
  another tunnel between listing and creating) are logged and skipped until the
  container restarts.
- A 401/403 response (wrong token or permissions) stops the run immediately.
- `docker stop` stops the container promptly, even in the middle of a run.

## Prerequisites in Cloudflare Zero Trust

Hostname routes only take effect when:

- `cloudflared` is version 2025.7.0 or later.
- The Gateway proxy has **TCP** and **UDP** enabled (Settings → Network).
- The WARP / Cloudflare One client is 2025.4.929.0 or later (iOS 1.11, Android
  2.4.2) and runs in **Traffic and DNS** mode.
- Split Tunnels send `172.64.128.0/20` and `2606:4700:0cf1:4000::/64` through
  WARP. In Exclude mode, remove `100.64.0.0/10`; in Include mode, add both ranges.
- Local Domain Fallback has no entries for the listed domains' TLDs.

### Check it works before the first full run

Hostname routes are documented for private apps. Before syncing the whole list,
add one route by hand and confirm it works for a public site: in the tunnel's
**Routes** tab, add a private hostname route for `*.ifconfig.me` (the form this
tool creates). Then run `curl ifconfig.me` and `curl www.ifconfig.me` from a
WARP-connected device. Both should print your tunnel host's public IP. Remove
the test route afterwards.

## Publishing (maintainers)

GitHub Actions (`.github/workflows/ci.yml`) runs lint and tests with a minimum
80% coverage. It then builds `linux/amd64` + `linux/arm64` images:

| Event | Tags |
|---|---|
| Pull request | builds only, no push |
| Push to `main` | `edge`, `sha-<short>` |
| Tag `vX.Y.Z` | `X.Y.Z`, `X.Y`, `latest`, `sha-<short>` |

Images go to `ghcr.io/<owner>/cloudflare-gfwlist-import` and, if configured,
`docker.io/<DOCKERHUB_USERNAME>/cloudflare-gfwlist-import`.

One-time setup:

1. Repository secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`. The token is a
   Docker Hub access token with Read & Write scope. Without them, Docker Hub is
   skipped.
2. After the first push, make the GHCR package public (Package settings → Change
   visibility), or run `docker login ghcr.io` on the VM with a read-only token.
3. Docker Hub creates the repository on first push. Make it public, or
   `docker login` on the VM.

Updating on the VM:

```bash
docker pull ghcr.io/edwardzhu/cloudflare-gfwlist-import:latest
docker rm -f gfwlist-import && docker run -d --name gfwlist-import ...   # same flags as before
```

## Development

```bash
uv sync
uv run pytest --cov=cloudflare_gfwlist_import
uv run ruff check && uv run ruff format --check
CLOUDFLARE_API_TOKEN=... CLOUDFLARE_ACCOUNT_ID=... CLOUDFLARE_TUNNEL_ID=... \
  uv run cloudflare-gfwlist-import --once --dry-run
```
