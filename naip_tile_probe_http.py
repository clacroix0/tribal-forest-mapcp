"""Bounded HTTP transport for the local NAIP two-tile probe."""

from urllib.parse import urlsplit

import httpx

from naip_export import SOURCES
from naip_tile_probe import NaipProbeError


_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=5.0, pool=5.0)


def fetch_naip_probe_tile(
    url: str,
    query: dict[str, str],
    max_bytes: int,
    *,
    transport: httpx.BaseTransport | None = None,
) -> bytes:
    """Fetch one allowlisted exportImage response. Does not grant approval.

    The executor supplies the exact reviewed query. The optional transport is
    for offline tests; no caller-facing CLI or MCP tool exposes this function.
    """
    allowed = {
        source[0].rstrip("/") + "/exportImage"
        for source in SOURCES.values()
    }
    if url not in allowed:
        raise NaipProbeError("NAIP export endpoint is not allowlisted.")

    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise NaipProbeError("Invalid allowlisted HTTPS endpoint.")
    if type(max_bytes) is not int or max_bytes < 1:
        raise NaipProbeError("NAIP response byte limit must be a positive integer.")

    body = bytearray()
    try:
        with httpx.Client(
            timeout=_TIMEOUT,
            follow_redirects=False,
            transport=transport,
        ) as client:
            with client.stream(
                "GET",
                url,
                params=query,
                headers={"Accept-Encoding": "identity"},
            ) as response:
                if 300 <= response.status_code < 400:
                    raise NaipProbeError("NAIP export redirect refused.")
                if response.status_code != 200:
                    raise NaipProbeError(
                        f"NAIP export returned HTTP {response.status_code}; expected 200."
                    )

                encoding = response.headers.get("Content-Encoding", "identity")
                if encoding.strip().lower() != "identity":
                    raise NaipProbeError("Unexpected NAIP HTTP content encoding.")

                length = response.headers.get("Content-Length")
                if length is not None:
                    if not length.isascii() or not length.isdecimal():
                        raise NaipProbeError("Invalid NAIP Content-Length.")
                    # Compare as decimal strings to avoid parsing an arbitrary
                    # number of digits from a response header.
                    digits = length.lstrip("0") or "0"
                    limit = str(max_bytes)
                    if len(digits) > len(limit) or (
                        len(digits) == len(limit) and digits > limit
                    ):
                        raise NaipProbeError("NAIP response exceeds the byte limit.")

                for chunk in response.iter_raw():
                    if len(chunk) > max_bytes - len(body):
                        raise NaipProbeError("NAIP response exceeds the byte limit.")
                    body.extend(chunk)

    except httpx.TimeoutException as exc:
        raise NaipProbeError("NAIP export request timed out.") from exc
    except httpx.RequestError as exc:
        raise NaipProbeError("NAIP export transport failed.") from exc

    if not body:
        raise NaipProbeError("NAIP export returned an empty body.")
    return bytes(body)