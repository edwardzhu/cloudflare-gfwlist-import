"""Hostname normalisation and validation for Cloudflare hostname routes."""

import ipaddress
import re

import idna

# Route hostnames must be < 255 characters, and every route is sent as "*." + host.
MAX_HOST_LENGTH = 252
WILDCARD_PREFIX = "*."

# Cloudflare's own domains. The hostname routes API refuses them with error 1110
# "Hostname Route is invalid: hostname is reserved". Each entry covers its subdomains.
RESERVED_DOMAINS = frozenset(
    {
        "cloudflare.com",
        "cloudflare-dns.com",
        "cloudflare-ipfs.com",
        "cloudflarestatus.com",
        "one.one.one.one",
    }
)

_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_HOST_TERMINATORS = re.compile(r"[/?#^|]")
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)


def normalize_host(raw: str) -> str | None:
    """Extract and normalise a hostname from a rule fragment, URL, or bare host.

    Returns the lowercase ASCII (IDNA) hostname, or None when the input is not
    a routable DNS name (IP literal, single label, wildcard in the middle,
    invalid labels, or too long).
    """
    host = raw.strip()
    host = _SCHEME_RE.sub("", host, count=1)
    host = _HOST_TERMINATORS.split(host, maxsplit=1)[0]
    if host.startswith("["):
        return None  # bracketed IPv6 literal
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    elif ":" in host:
        return None  # bare IPv6 literal
    host = host.rstrip(".")
    if host.startswith(WILDCARD_PREFIX):
        host = host[len(WILDCARD_PREFIX) :]
    host = host.lstrip(".")
    if not host or "*" in host or "." not in host:
        return None
    if _is_ip_literal(host):
        return None
    try:
        # UTS #46 (IDNA 2008) mapping: unlike the stdlib "idna" codec, keeps ß as ß.
        host = idna.encode(host, uts46=True).decode("ascii")
    except UnicodeError:
        return None
    if len(host) > MAX_HOST_LENGTH:
        return None
    if not all(_LABEL_RE.match(label) for label in host.split(".")):
        return None
    return host


def route_hostname(host: str) -> str:
    """The one route hostname for a host: ``*.host``.

    Cloudflare saves ``*.host`` as ``host`` and rejects adding ``host`` again
    (error 1108), so a host and its wildcard cannot be two separate routes.
    """
    return WILDCARD_PREFIX + host


def is_reserved(host: str) -> bool:
    """True when the host is, or is under, a domain Cloudflare won't accept as a route."""
    return any(host == domain or host.endswith("." + domain) for domain in RESERVED_DOMAINS)


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
