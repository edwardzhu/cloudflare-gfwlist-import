"""Parse hand-maintained IP lists into CIDR networks for tunnel network routes."""

import ipaddress
from dataclasses import dataclass

_COMMENT_PREFIXES = ("#", "!")


@dataclass(frozen=True)
class NetworkParseResult:
    """Networks found in one IP list, and the lines that were not an IP or CIDR."""

    networks: frozenset[str]
    invalid: tuple[str, ...]


def parse_networks(text: str) -> NetworkParseResult:
    """Parse one IP or CIDR per line; ``#`` and ``!`` start a comment.

    A single address becomes a ``/32`` (IPv4) or ``/128`` (IPv6) network, and host
    bits are cleared (``10.1.2.3/24`` becomes ``10.1.2.0/24``).
    """
    networks: set[str] = set()
    invalid: list[str] = []
    for raw_line in text.splitlines():
        line = _strip_comment(raw_line)
        if not line:
            continue
        network = normalize_network(line)
        if network is None:
            invalid.append(line)
        else:
            networks.add(network)
    return NetworkParseResult(networks=frozenset(networks), invalid=tuple(invalid))


def normalize_network(value: str) -> str | None:
    """Canonical CIDR text for an IP or network, or None when it is neither."""
    try:
        return str(ipaddress.ip_network(value.strip(), strict=False))
    except ValueError:
        return None


def canonical_network(network: str) -> str:
    """Comparison key for network routes, so ``2001:DB8::/32`` and ``2001:db8::/32`` match."""
    return normalize_network(network) or network.strip().lower()


def _strip_comment(line: str) -> str:
    cut = min((i for i in (line.find(p) for p in _COMMENT_PREFIXES) if i >= 0), default=len(line))
    return line[:cut].strip()
