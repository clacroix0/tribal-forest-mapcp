import httpx
import pytest

from naip_export import SOURCES
from naip_tile_probe import NaipProbeError
from naip_tile_probe_http import fetch_naip_probe_tile


def endpoint(source_id):
    return SOURCES[source_id][0].rstrip("/") + "/exportImage"


class TrackedStream(httpx.SyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.chunks_read = 0
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            self.chunks_read += 1
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def close(self):
        self.closed = True


def mock_response(status, stream, *, headers=None):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, headers=headers, stream=stream)

    return httpx.MockTransport(handler), calls


@pytest.mark.parametrize("source_id", ["az_naip_2023", "usda_naip_conus"])
def test_fetches_exact_get_and_accepts_body_at_limit(source_id):
    url = endpoint(source_id)
    query = {
        "f": "image",
        "bbox": "0.0,0.0,40.0,16.0",
        "bboxSR": "3857",
        "imageSR": "3857",
        "size": "40,16",
        "format": "tiff",
        "pixelType": "U8",
        "interpolation": "RSP_BilinearInterpolation",
        "mosaicRule": '{"mosaicMethod":"esriMosaicNorthwest"}',
    }
    stream = TrackedStream(b"abc", b"def")
    transport, calls = mock_response(200, stream, headers={"Content-Length": "6"})

    assert fetch_naip_probe_tile(url, query, 6, transport=transport) == b"abcdef"

    assert len(calls) == 1
    request = calls[0]
    assert request.method == "GET"
    assert request.url == httpx.URL(url, params=query)
    assert request.headers["Accept-Encoding"] == "identity"
    assert stream.chunks_read == 2
    assert stream.closed


@pytest.mark.parametrize(
    "change",
    [
        lambda url: url.replace("https://", "http://", 1),
        lambda url: url + "?f=image",
        lambda url: url.removesuffix("/exportImage") + "/identify",
        lambda url: "https://example.invalid/exportImage",
    ],
)
def test_refuses_unallowlisted_url_before_transport(change):
    stream = TrackedStream(b"bytes")
    transport, calls = mock_response(200, stream)

    with pytest.raises(NaipProbeError, match="not allowlisted"):
        fetch_naip_probe_tile(
            change(endpoint("az_naip_2023")), {}, 10, transport=transport,
        )

    assert calls == []


@pytest.mark.parametrize(
    ("status", "headers", "message"),
    [
        (302, {"Location": "https://example.invalid/exportImage"}, "redirect refused"),
        (307, {"Location": endpoint("az_naip_2023")}, "redirect refused"),
        (206, {}, "HTTP 206"),
        (403, {}, "HTTP 403"),
        (503, {}, "HTTP 503"),
        (200, {"Content-Length": "11"}, "exceeds the byte limit"),
        (200, {"Content-Length": "not-a-number"}, "Invalid NAIP Content-Length"),
        (200, {"Content-Encoding": "gzip"}, "Unexpected NAIP HTTP content encoding"),
    ],
)
def test_rejects_response_before_reading_body(status, headers, message):
    stream = TrackedStream(b"should not be read")
    transport, calls = mock_response(status, stream, headers=headers)

    with pytest.raises(NaipProbeError, match=message):
        fetch_naip_probe_tile(
            endpoint("az_naip_2023"), {}, 10, transport=transport,
        )

    assert len(calls) == 1
    assert stream.chunks_read == 0
    assert stream.closed


@pytest.mark.parametrize("headers", [{}, {"Content-Length": "5"}])
def test_stream_limit_does_not_depend_on_content_length(headers):
    stream = TrackedStream(b"abc", b"def", b"should not be read")
    transport, calls = mock_response(200, stream, headers=headers)

    with pytest.raises(NaipProbeError, match="exceeds the byte limit"):
        fetch_naip_probe_tile(
            endpoint("az_naip_2023"), {}, 5, transport=transport,
        )

    assert len(calls) == 1
    assert stream.chunks_read == 2
    assert stream.closed


def test_rejects_empty_response():
    stream = TrackedStream()
    transport, _ = mock_response(200, stream)

    with pytest.raises(NaipProbeError, match="empty body"):
        fetch_naip_probe_tile(
            endpoint("az_naip_2023"), {}, 10, transport=transport,
        )

    assert stream.closed


def test_read_timeout_closes_stream_without_retrying():
    stream = TrackedStream(b"abc", httpx.ReadTimeout("synthetic read timeout"))
    transport, calls = mock_response(200, stream)

    with pytest.raises(NaipProbeError, match="timed out") as caught:
        fetch_naip_probe_tile(
            endpoint("az_naip_2023"), {}, 10, transport=transport,
        )

    assert isinstance(caught.value.__cause__, httpx.ReadTimeout)
    assert len(calls) == 1
    assert stream.closed