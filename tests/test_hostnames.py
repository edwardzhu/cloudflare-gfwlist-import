import pytest

from cloudflare_gfwlist_import.hostnames import is_reserved, normalize_host, route_hostname


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Example.COM.", "example.com"),
        ("example.com", "example.com"),
        (".example.com", "example.com"),
        ("*.example.com", "example.com"),
        ("example.com:8443", "example.com"),
        ("https://Sub.Example.com/path?q=1", "sub.example.com"),
        ("例子.中国", "xn--fsqu00a.xn--fiqs8s"),
    ],
)
def test_normalize_valid(raw: str, expected: str) -> None:
    assert normalize_host(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "1.2.3.4",
        "85.17.73.31",
        "[2001:db8::1]",
        "localhost",
        "a*b.com",
        "foo.*.com",
        "-bad.com",
        "bad-.com",
        "under_score.com",
        "",
        "a." * 130 + "com",
        ("a" * 64) + ".com",
    ],
)
def test_normalize_invalid_returns_none(raw: str) -> None:
    assert normalize_host(raw) is None


def _host_of_length(length: int) -> str:
    label = "a" * 63
    tail = "a" * (length - 3 * 63 - 3 - 4) + ".com"
    host = ".".join([label, label, label, tail])
    assert len(host) == length
    return host


def test_normalize_length_leaves_room_for_wildcard_prefix() -> None:
    # Route hostnames must be < 255 chars, and "*." + host must fit too.
    assert normalize_host(_host_of_length(252)) == _host_of_length(252)
    assert normalize_host(_host_of_length(253)) is None


def test_route_hostname_is_wildcard() -> None:
    assert route_hostname("example.com") == "*.example.com"


def test_url_inside_path_does_not_hijack_host() -> None:
    assert normalize_host("example.com/r?u=https://evil.org/x") == "example.com"
    assert normalize_host("google.com/url?q=http://foo.bar") == "google.com"


def test_normalize_uses_uts46_not_idna2003() -> None:
    # IDNA 2003 maps ß to "ss", which is a different domain.
    assert normalize_host("ß.de") == "xn--zca.de"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("cloudflarestatus.com", True),
        ("www.cloudflarestatus.com", True),
        ("dns.cloudflare.com", True),
        ("cloudflare-dns.com", True),
        ("one.one.one.one", True),
        ("notcloudflarestatus.com", False),
        ("cloudflarestatus.com.evil.net", False),
        ("workers.dev", False),
        ("example.com", False),
    ],
)
def test_is_reserved(host: str, expected: bool) -> None:
    assert is_reserved(host) is expected
