import pytest

from cloudflare_gfwlist_import.hostnames import expand_host, normalize_host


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


def test_expand_host() -> None:
    assert expand_host("example.com") == ("example.com", "*.example.com")
