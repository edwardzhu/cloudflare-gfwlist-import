"""Load rule lists from URLs or local files."""

import base64
import binascii
from pathlib import Path

import httpx

FETCH_TIMEOUT_SECONDS = 30.0
_LEADING_NOISE = b"\xef\xbb\xbf \t\r\n"  # UTF-8 BOM and whitespace


class SourceError(Exception):
    """A list could not be fetched, read, or decoded."""


def decode_list(body: bytes) -> str:
    """Return list text, transparently decoding base64 (as GFWList is published)."""
    if body.lstrip(_LEADING_NOISE).startswith(b"<"):
        raise SourceError("got an HTML page instead of a rule list")
    compact = b"".join(body.split())
    if compact:
        try:
            return base64.b64decode(compact, validate=True).decode("utf-8")
        except binascii.Error, UnicodeDecodeError:
            pass  # not base64: treat the body as plain text
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceError("list is neither base64 nor UTF-8 text") from exc


def load_source(location: str, client: httpx.Client) -> str:
    """Fetch an http(s) URL or read a local file, returning decoded list text."""
    try:
        return decode_list(_read_bytes(location, client))
    except SourceError as exc:
        raise SourceError(f"{location}: {exc}") from exc


def _read_bytes(location: str, client: httpx.Client) -> bytes:
    if location.startswith(("http://", "https://")):
        try:
            response = client.get(location, timeout=FETCH_TIMEOUT_SECONDS, follow_redirects=True)
            response.raise_for_status()
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise SourceError(f"download failed: {exc}") from exc
        if "text/html" in response.headers.get("content-type", "").lower():
            raise SourceError("got an HTML page instead of a rule list")
        return response.content
    try:
        return Path(location).read_bytes()
    except OSError as exc:
        raise SourceError(f"cannot read file: {exc.strerror or exc}") from exc
