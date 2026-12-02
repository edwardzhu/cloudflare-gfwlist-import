from cloudflare_gfwlist_import.networks import (
    NetworkParseResult,
    canonical_network,
    normalize_network,
    parse_networks,
)


def test_parse_networks_ips_cidrs_and_comments() -> None:
    text = "# my IPs\n1.2.3.4\n10.0.0.0/8  # office\n\n! old style comment\n2001:DB8::1\n2001:db8:1::/48\n"
    assert parse_networks(text) == NetworkParseResult(
        networks=frozenset({"1.2.3.4/32", "10.0.0.0/8", "2001:db8::1/128", "2001:db8:1::/48"}),
        invalid=(),
    )


def test_parse_networks_reports_invalid_lines() -> None:
    result = parse_networks("1.2.3.4\nexample.com\n300.1.1.1\n1.2.3.0/33\n")
    assert result.networks == frozenset({"1.2.3.4/32"})
    assert result.invalid == ("example.com", "300.1.1.1", "1.2.3.0/33")


def test_parse_networks_dedupes_and_clears_host_bits() -> None:
    result = parse_networks("10.1.2.3/24\n10.1.2.0/24\n")
    assert result.networks == frozenset({"10.1.2.0/24"})


def test_parse_networks_empty() -> None:
    assert parse_networks("") == NetworkParseResult(networks=frozenset(), invalid=())


def test_normalize_network() -> None:
    assert normalize_network(" 8.8.8.8 ") == "8.8.8.8/32"
    assert normalize_network("2001:0db8::/32") == "2001:db8::/32"
    assert normalize_network("nope") is None


def test_canonical_network() -> None:
    assert canonical_network("2001:DB8::/32") == "2001:db8::/32"
    assert canonical_network("1.2.3.4") == "1.2.3.4/32"
    assert canonical_network(" Weird ") == "weird"
