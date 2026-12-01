"""Streaming HTTPS transport for the reviewed USDA NAIP endpoint."""

import math
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from naip_export import SOURCES

_ENDPOINT = SOURCES["usda_naip_conus"][0].rstrip("/") + "/exportImage"
_CHUNK_BYTES = 64 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_usda_chunks(saved_request, *, timeout_seconds):
    """Yield response chunks; no redirects or retries inside this transport."""
    if (
        urlsplit(_ENDPOINT).scheme != "https"
        or saved_request.get("method") != "GET"
        or saved_request.get("url") != _ENDPOINT
    ):
        raise ValueError("Request does not match the allowlisted USDA HTTPS endpoint.")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("Expected a finite, positive timeout.")
    if not isinstance(saved_request.get("query"), dict):
        raise ValueError("Expected the saved USDA request query.")

    request = Request(
        f"{_ENDPOINT}?{urlencode(saved_request['query'])}",
        headers={"Accept-Encoding": "identity"},
        method="GET",
    )
    opener = build_opener(_NoRedirect())
    deadline = time.monotonic() + timeout_seconds

    try:
        with opener.open(request, timeout=timeout_seconds) as response:
            if response.status != 200:
                raise ValueError(f"Unexpected USDA HTTP status: {response.status}")

            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError("USDA attempt exceeded its time budget.")
                chunk = response.read1(_CHUNK_BYTES)
                if time.monotonic() >= deadline:
                    raise TimeoutError("USDA attempt exceeded its time budget.")
                if not chunk:
                    return
                yield chunk
    except HTTPError as exc:
        # urllib can attach an open response to HTTP errors, including redirects.
        exc.close()
        if 300 <= exc.code < 400:
            raise ValueError("USDA redirect refused.") from None
        raise ValueError(f"USDA returned HTTP {exc.code}.") from None
    except URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise TimeoutError("USDA connection timed out.") from None
        raise ValueError("USDA HTTPS connection failed.") from None