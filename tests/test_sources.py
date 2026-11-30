import base64
from pathlib import Path

import httpx
import pytest
import respx

from cloudflare_gfwlist_import.sources import SourceError, decode_list, load_source

PLAIN = "[AutoProxy 0.2.9]\n||google.com\n||youtube.com\n"


def _wrapped_base64(text: str) -> bytes:
    encoded = base64.b64encode(text.encode()).decode()
    return "\n".join(encoded[i : i + 64] for i in range(0, len(encoded), 64)).encode()


def test_decode_base64_wrapped_lines() -> None:
    assert decode_list(_wrapped_base64(PLAIN)) == PLAIN


def test_decode_plain_text_passthrough() -> None:
    assert decode_list(b"google.com\nyoutube.com\n") == "google.com\nyoutube.com\n"


def test_decode_invalid_utf8_raises() -> None:
    with pytest.raises(SourceError):
        decode_list(b"\xff\xfe\x00bad")


@respx.mock
def test_load_url_ok() -> None:
    respx.get("https://lists.test/gfwlist.txt").mock(return_value=httpx.Response(200, content=_wrapped_base64(PLAIN)))
    with httpx.Client() as client:
        assert load_source("https://lists.test/gfwlist.txt", client) == PLAIN


@respx.mock
def test_load_url_404_raises() -> None:
    respx.get("https://lists.test/missing.txt").mock(return_value=httpx.Response(404))
    with httpx.Client() as client, pytest.raises(SourceError, match="missing.txt"):
        load_source("https://lists.test/missing.txt", client)


@respx.mock
def test_load_url_network_error_raises() -> None:
    respx.get("https://lists.test/down.txt").mock(side_effect=httpx.ConnectError("boom"))
    with httpx.Client() as client, pytest.raises(SourceError, match="down.txt"):
        load_source("https://lists.test/down.txt", client)


def test_load_file(tmp_path: Path) -> None:
    path = tmp_path / "extra.txt"
    path.write_bytes(b"||example.com\n")
    with httpx.Client() as client:
        assert load_source(str(path), client) == "||example.com\n"


def test_load_missing_file_raises(tmp_path: Path) -> None:
    with httpx.Client() as client, pytest.raises(SourceError, match="nope.txt"):
        load_source(str(tmp_path / "nope.txt"), client)


HTML_ERROR_PAGE = b"""<!DOCTYPE html>
<html><head><link rel="stylesheet" href="https://github.githubassets.com/assets/site.css">
<title>Page not found</title></head>
<body><a href="https://docs.github.com/">Docs</a></body></html>
"""


def test_decode_html_page_raises() -> None:
    with pytest.raises(SourceError, match="HTML"):
        decode_list(HTML_ERROR_PAGE)
    with pytest.raises(SourceError, match="HTML"):
        decode_list(b"\xef\xbb\xbf  \n<html><body>captive portal</body></html>")


@respx.mock
def test_load_url_html_200_raises() -> None:
    respx.get("https://lists.test/gfwlist.txt").mock(
        return_value=httpx.Response(200, content=HTML_ERROR_PAGE, headers={"content-type": "text/html; charset=utf-8"})
    )
    with httpx.Client() as client, pytest.raises(SourceError, match="gfwlist.txt"):
        load_source("https://lists.test/gfwlist.txt", client)


def test_load_invalid_url_raises_source_error() -> None:
    with httpx.Client() as client, pytest.raises(SourceError):
        load_source("http://\x00/", client)
