import json

import httpx
import numpy as np
import pytest
from affine import Affine
from pyproj import CRS, Transformer
from rasterio.io import MemoryFile
from shapely.geometry import box, mapping

import naip_export
import naip_tile_probe_executor as executor
from naip_tile_probe import NaipProbeError
from naip_tile_probe_http import fetch_naip_probe_tile


BOUNDARY_FILENAME = "synthetic_20261130T204700000000Z.geojson"
SOURCE_ID = "az_naip_2023"


@pytest.fixture
def probe(tmp_path):
    root = tmp_path / "outputs"
    root.mkdir()

    crs = CRS.from_epsg(3857)
    west, north = -12_000_000, 4_000_000
    spacing = 10
    to_wgs84 = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    lon_min, lat_min = to_wgs84.transform(west - 10, north - 50)
    lon_max, lat_max = to_wgs84.transform(west + 90, north + 10)

    boundary_path = root / BOUNDARY_FILENAME
    boundary_path.write_text(
        json.dumps({
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {},
                "geometry": mapping(box(lon_min, lat_min, lon_max, lat_max)),
            }],
        }),
        encoding="utf-8",
    )
    _, boundary_sha256 = naip_export._load_boundary(root, BOUNDARY_FILENAME)

    def window(col, width):
        return {
            "col_off": col,
            "row_off": 0,
            "width_px": width,
            "height_px": 4,
            "bounds_wsen": [
                west + col * spacing,
                north - 4 * spacing,
                west + (col + width) * spacing,
                north,
            ],
        }

    # The draft builder only reads these five attributes from the plan.
    from types import SimpleNamespace

    plan = SimpleNamespace(
        west=west, north=north, pixel_size=spacing, width=8, height=4,
    )
    pair = {
        "status": "preview_only",
        "overlap": window(3, 2),
        "requests": [
            {
                "request_window": window(0, 5),
                "delivery_window": window(0, 4),
                "uncompressed_pixel_bytes": 5 * 4 * 4,
            },
            {
                "request_window": window(3, 5),
                "delivery_window": window(4, 4),
                "uncompressed_pixel_bytes": 5 * 4 * 4,
            },
        ],
    }
    kwargs = {
        "boundary_filename": BOUNDARY_FILENAME,
        "source_id": SOURCE_ID,
        "output_crs": crs,
        "plan": plan,
        "pair": pair,
        "band_count": 4,
        "pixel_type": "U8",
    }
    reviewed = naip_export.draft_naip_tile_pair_download(
        root, boundary_sha256=boundary_sha256, **kwargs,
    )
    draft = reviewed["draft"]
    folder = root / draft["proposed_local_writes"]["directory"].split("/")[-1]
    # Use Path rather than a separator assumption on Windows.
    from pathlib import Path

    folder = Path(draft["proposed_local_writes"]["directory"])

    return SimpleNamespace(
        root=root,
        boundary_path=boundary_path,
        folder=folder,
        kwargs=kwargs,
        reviewed_sha256=reviewed["draft_sha256"],
        draft=draft,
    )


def make_tiff(probe, side, *, shift_px=0, change=False, mask_overlap=False):
    request = next(r for r in probe.draft["requests"] if r["side"] == side)
    window = request["request_window"]
    col = window["col_off"]
    width = window["width_px"]
    height = window["height_px"]
    plan = probe.kwargs["plan"]

    values = np.arange(col, col + width, dtype="uint8")
    pixels = np.broadcast_to(values, (4, height, width)).copy()
    mask = np.full((height, width), 255, dtype="uint8")
    overlap = probe.draft["overlap"]
    overlap_start = overlap["col_off"] - col
    overlap_end = overlap_start + overlap["width_px"]

    if change:
        pixels[2, 0, overlap_start] += 1
    if mask_overlap:
        mask[:, overlap_start:overlap_end] = 0

    transform = Affine(
        plan.pixel_size, 0, plan.west + (col + shift_px) * plan.pixel_size,
        0, -plan.pixel_size, plan.north,
    )
    with MemoryFile() as memory:
        with memory.open(
            driver="GTiff",
            width=width,
            height=height,
            count=4,
            dtype="uint8",
            crs=probe.kwargs["output_crs"].to_string(),
            transform=transform,
            photometric="MINISBLACK",
        ) as dst:
            dst.write(pixels)
            dst.write_mask(mask)
        return memory.read()


class FakeTransport:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def __call__(self, url, query, max_bytes):
        self.calls.append((url, dict(query), max_bytes))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


def run_probe(probe, fetch_tile, **overrides):
    options = {
        "outputs_root": probe.root,
        "reviewed_sha256": probe.reviewed_sha256,
        "fetch_tile": fetch_tile,
        **probe.kwargs,
    }
    return executor.run_naip_tile_probe(**(options | overrides))


def test_writes_verified_pair_for_exact_reviewed_requests(probe):
    transport = FakeTransport(make_tiff(probe, "left"), make_tiff(probe, "right"))

    report = run_probe(probe, transport)

    assert transport.calls == [
        (r["url"], r["query"], executor.MAX_BODY_BYTES_PER_TILE)
        for r in probe.draft["requests"]
    ]
    assert {p.name for p in probe.folder.iterdir()} == {
        "left_masked.tif", "right_masked.tif", "validation.json",
    }
    assert json.loads((probe.folder / "validation.json").read_text(
        encoding="utf-8",
    )) == report
    assert report["draft_sha256"] == probe.reviewed_sha256
    assert report["boundary_sha256"] == probe.draft["boundary_sha256"]
    assert report["artifacts_verified_with_rasterio"] is True
    assert report["overlap"]["status"] == "shared_valid_pixels_match"
    assert report["overlap"]["valid_in_both_pixels"] == 8
    assert [(t["side"], t["filename"]) for t in report["tiles"]] == [
        ("left", "left_masked.tif"),
        ("right", "right_masked.tif"),
    ]
    assert all(t["interior_nodata_pixels"] == 0 for t in report["tiles"])


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("stale", "fingerprint changed"),
        ("boundary_changed", "fingerprint changed"),
        ("destination_changed", "fingerprint changed"),
        ("unallowlisted", "not allowlisted"),
        ("existing_output", "directory already exists"),
    ],
)
def test_preflight_refuses_before_transport_or_new_outputs(
    probe, tmp_path, case, message,
):
    transport = FakeTransport()
    overrides = {}
    sentinel = None

    if case == "stale":
        overrides["reviewed_sha256"] = "0" * 64
    elif case == "boundary_changed":
        probe.boundary_path.write_bytes(probe.boundary_path.read_bytes() + b"\n")
    elif case == "destination_changed":
        other_root = tmp_path / "other_outputs"
        other_root.mkdir()
        (other_root / BOUNDARY_FILENAME).write_bytes(probe.boundary_path.read_bytes())
        overrides["outputs_root"] = other_root
    elif case == "unallowlisted":
        overrides["source_id"] = "not_a_naip_source"
    elif case == "existing_output":
        probe.folder.mkdir()
        sentinel = probe.folder / "left_masked.tif"
        sentinel.write_bytes(b"previous run")

    with pytest.raises(NaipProbeError, match=message):
        run_probe(probe, transport, **overrides)

    assert transport.calls == []
    if sentinel is None:
        assert set(probe.root.iterdir()) == {probe.boundary_path}
    else:
        assert set(probe.root.iterdir()) == {probe.boundary_path, probe.folder}
        assert set(probe.folder.iterdir()) == {sentinel}
        assert sentinel.read_bytes() == b"previous run"
    if case == "destination_changed":
        assert {p.name for p in other_root.iterdir()} == {BOUNDARY_FILENAME}


def test_decoded_budget_refuses_before_transport(probe, monkeypatch):
    monkeypatch.setattr(executor, "MAX_DECODED_BYTES_PER_TILE", 79)
    transport = FakeTransport()

    with pytest.raises(NaipProbeError, match="byte limits"):
        run_probe(probe, transport)

    assert transport.calls == []
    assert not probe.folder.exists()


@pytest.mark.parametrize("case", ["transport_error", "oversize", "malformed", "wrong_grid"])
def test_failed_second_response_creates_no_run_directory(probe, monkeypatch, case):
    left = make_tiff(probe, "left")
    if case == "transport_error":
        right = OSError("synthetic transport failure")
        error, message = OSError, "synthetic transport failure"
    elif case == "oversize":
        monkeypatch.setattr(executor, "MAX_BODY_BYTES_PER_TILE", len(left))
        right = b"x" * (len(left) + 1)
        error, message = NaipProbeError, "right: invalid response body size"
    elif case == "malformed":
        right = b"not a TIFF"
        error, message = NaipProbeError, "could not read the returned GeoTIFF"
    else:
        right = make_tiff(probe, "right", shift_px=1)
        error, message = NaipProbeError, "grid alignment"

    transport = FakeTransport(left, right)
    with pytest.raises(error, match=message):
        run_probe(probe, transport)

    assert len(transport.calls) == 2
    assert set(probe.root.iterdir()) == {probe.boundary_path}


@pytest.mark.parametrize("hook", ["write_masked_probe_tile", "_verify_written_tile"])
def test_second_tile_output_failure_does_not_publish_report(probe, monkeypatch, hook):
    real_operation = getattr(executor, hook)

    def fail_on_right(path, tile):
        if path.name == "right_masked.tif":
            raise OSError("synthetic second-tile output failure")
        return real_operation(path, tile)

    monkeypatch.setattr(executor, hook, fail_on_right)
    transport = FakeTransport(make_tiff(probe, "left"), make_tiff(probe, "right"))

    with pytest.raises(OSError, match="synthetic second-tile output failure"):
        run_probe(probe, transport)

    assert (probe.folder / "left_masked.tif").is_file()
    assert not (probe.folder / "validation.json").exists()


@pytest.mark.parametrize(
    ("empty_overlap", "status", "shared", "differences"),
    [
        (False, "differences_detected", 8, 1),
        (True, "inconclusive_no_shared_valid_pixels", 0, 0),
    ],
)
def test_verified_artifacts_do_not_imply_a_seam_match(
    probe, empty_overlap, status, shared, differences,
):
    transport = FakeTransport(
        make_tiff(probe, "left", mask_overlap=empty_overlap),
        make_tiff(
            probe, "right", change=not empty_overlap, mask_overlap=empty_overlap,
        ),
    )

    report = run_probe(probe, transport)

    assert report["artifacts_verified_with_rasterio"] is True
    assert report["overlap"]["status"] == status
    assert report["overlap"]["valid_in_both_pixels"] == shared
    assert report["overlap"]["pixel_value_difference_pixels"] == differences
    assert (probe.folder / "validation.json").is_file()

@pytest.mark.parametrize(
    "redirect_second",
    [False, True],
    ids=["verified_pair", "second_request_redirect"],
)
def test_executor_with_mocked_http_transport(probe, redirect_second):
    requests_seen = []
    left_tiff = make_tiff(probe, "left")
    right_tiff = make_tiff(probe, "right")

    def handle_request(request):
        requests_seen.append(request)
        if len(requests_seen) == 1:
            return httpx.Response(200, stream=httpx.ByteStream(left_tiff))
        if len(requests_seen) == 2:
            if redirect_second:
                return httpx.Response(
                    307,
                    headers={"Location": str(request.url)},
                )
            return httpx.Response(200, stream=httpx.ByteStream(right_tiff))
        pytest.fail("The probe made an unexpected third HTTP request.")

    def fetch_tile(url, query, max_bytes):
        return fetch_naip_probe_tile(
            url,
            query,
            max_bytes,
            transport=httpx.MockTransport(handle_request),
        )

    if redirect_second:
        with pytest.raises(NaipProbeError, match="redirect refused"):
            run_probe(probe, fetch_tile)

        assert not probe.folder.exists()
        assert set(probe.root.iterdir()) == {probe.boundary_path}
    else:
        report = run_probe(probe, fetch_tile)

        assert report["draft_sha256"] == probe.reviewed_sha256
        assert report["artifacts_verified_with_rasterio"] is True
        assert report["overlap"]["status"] == "shared_valid_pixels_match"
        assert report["overlap"]["valid_in_both_pixels"] == 8
        assert {path.name for path in probe.folder.iterdir()} == {
            "left_masked.tif",
            "right_masked.tif",
            "validation.json",
        }
        report_path = probe.folder / "validation.json"
        assert json.loads(report_path.read_text(encoding="utf-8")) == report

    assert [request.method for request in requests_seen] == ["GET", "GET"]
    assert [request.url for request in requests_seen] == [
        httpx.URL(item["url"], params=item["query"])
        for item in probe.draft["requests"]
    ]