from pathlib import Path

from cloudflare_gfwlist_import.parser import ParseResult, parse_rules

FIXTURE = Path(__file__).parent / "fixtures" / "gfwlist_sample.txt"


def test_odd_rule_shapes_normalise() -> None:
    result = parse_rules("||.example.com\n||*.example.org\n|https://Example.NET:443/x\n||例子.中国\n")
    assert result.hosts == frozenset({"example.com", "example.org", "example.net", "xn--fsqu00a.xn--fiqs8s"})


def test_rule_types() -> None:
    text = "\n".join(
        [
            "[AutoProxy 0.2.9]",
            "! a comment",
            "",
            "||a.com",
            "|http://b.com/p",
            "http://c.com",
            "d.com/path",
            "||f.com^",
            "@@||e.com",
            "/^https?:\\/\\/[^\\/]+blogspot\\.(.*)/",
        ]
    )
    result = parse_rules(text)
    assert result == ParseResult(
        hosts=frozenset({"a.com", "b.com", "c.com", "d.com", "f.com"}),
        exceptions=frozenset({"e.com"}),
        skipped=1,
    )


def test_invalid_hosts_are_skipped_and_counted() -> None:
    result = parse_rules("|http://85.17.73.31/\n||localhost\n||ok.com\n@@/regex/\n")
    assert result.hosts == frozenset({"ok.com"})
    assert result.exceptions == frozenset()
    assert result.skipped == 3


def test_crlf_and_whitespace_tolerated() -> None:
    result = parse_rules("  ||a.com  \r\n||b.com\r\n")
    assert result.hosts == frozenset({"a.com", "b.com"})


def test_fixture_counts() -> None:
    result = parse_rules(FIXTURE.read_text(encoding="utf-8"))
    assert result.hosts == frozenset(
        {
            "img.dlsite.jp",
            "www.dmm.com",
            "secure.hustler.com",
            "google.com",
            "googleapis.com",
            "youtube.com",
            "ytimg.com",
            "twitter.com",
            "x.com",
            "yesasia.com.hk",
            "yes123.com.tw",
            "www.aolnews.com",
            "iipdigital.usembassy.gov",
            "wikipedia.org",
            "github.com",
        }
    )
    assert result.exceptions == frozenset({"www.gov.tw", "tokenplus.app"})
    # IP literal, regex rule, regex exception.
    assert result.skipped == 3


def test_rule_with_url_in_query_keeps_rule_host() -> None:
    assert parse_rules("||google.com/url?q=http://foo.bar\n").hosts == frozenset({"google.com"})
