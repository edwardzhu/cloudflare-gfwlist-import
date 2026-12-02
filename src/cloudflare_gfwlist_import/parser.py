"""Parse AutoProxy (GFWList) rules into hostnames."""

from dataclasses import dataclass

from cloudflare_gfwlist_import.hostnames import normalize_host

_EXCEPTION_PREFIX = "@@"


@dataclass(frozen=True)
class ParseResult:
    """Hosts found in one list, its exception hosts, and how many rules were unusable."""

    hosts: frozenset[str]
    exceptions: frozenset[str]
    skipped: int


def parse_rules(text: str) -> ParseResult:
    """Parse AutoProxy rule text (already base64-decoded) into hostnames."""
    hosts: set[str] = set()
    exceptions: set[str] = set()
    skipped = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("!", "[")):
            continue
        is_exception = line.startswith(_EXCEPTION_PREFIX)
        if is_exception:
            line = line[len(_EXCEPTION_PREFIX) :]
        host = _host_from_rule(line)
        if host is None:
            skipped += 1
        elif is_exception:
            exceptions.add(host)
        else:
            hosts.add(host)
    return ParseResult(hosts=frozenset(hosts), exceptions=frozenset(exceptions), skipped=skipped)


def _host_from_rule(rule: str) -> str | None:
    if len(rule) > 1 and rule.startswith("/") and rule.endswith("/"):
        return None  # regex rule: cannot be expressed as a hostname route
    return normalize_host(rule.lstrip("|"))
