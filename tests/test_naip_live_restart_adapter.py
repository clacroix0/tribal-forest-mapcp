from copy import deepcopy
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pytest
from rasterio.io import MemoryFile
from rasterio.transform import from_origin
from shapely.geometry import box

import naip_live_restart_adapter as adapter
from naip_tile_probe import NaipProbeError


FIRST = "r0_c0"
SECOND = "r0_c2"
CRS = "EPSG:3857"
ENDPOINT = adapter.SOURCES["az_naip_2023"][0].rstrip("/") + "/exportImage"


def _request(side, col):
    west, south, east, north = 100 + col, 198, 102 + col, 200
    window = {
        "row_off": 0,
        "col_off": col,
        "width_px": 2,
        "height_px": 2,
        "bounds_wsen": [west, south, east, north],
    }
    return {
        "side": side,
        "method": "GET",
        "url": ENDPOINT,
        "request_window": window,
        "delivery_window": deepcopy(window),
        "expected_uncompressed_pixel_bytes": 16,
        "query": {
            "f": "image",
            "bbox": f"{west},{south},{east},{north}",
            "bboxSR": "3857",
            "imageSR": "3857",
            "size": "2,2",
            "format": "tiff",
            "pixelType": "U8",
            "interpolation": "RSP_BilinearInterpolation",
            "mosaicRule": '{"mosaicMethod":"esriMosaicNorthwest"}',
        },
    }


def _tiff_bytes(col):
    with MemoryFile() as memory:
        with memory.open(
            driver="GTiff",
            width=2,
            height=2,
            count=4,
            dtype="uint8",
            crs=CRS,
            transform=from_origin(100 + col, 200, 1, 1),
        ) as dst:
            dst.write(np.full((4, 2, 2), 10 + col, dtype=np.uint8))
        return memory.read()


@pytest.fixture
def case(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    run_dir = scratch / "restart_test"
    run_dir.mkdir(parents=True)
    boundary = gpd.GeoSeries([box(100, 198, 104, 200)], crs=CRS)
    boundary_sha = "a" * 64
    monkeypatch.setattr(
        adapter, "_load_boundary", lambda root, filename: (boundary, boundary_sha)
    )

    requests = [_request("left", 0), _request("right", 2)]
    draft = {
        "document_type": "mapcp_naip_tile_pair_download_draft_v1",
        "source_id": "az_naip_2023",
        "boundary_filename": "synthetic.geojson",
        "boundary_sha256": boundary_sha,
        "expected_band_count": 4,
        "expected_pixel_type": "U8",
        "grid": {
            "output_crs": CRS,
            "pixel_size_map_m": 1.0,
            "origin_west_north": [100.0, 200.0],
            "width_px": 4,
            "height_px": 2,
        },
        "requests": requests,
    }
    calls = []
    bodies = {
        requests[0]["query"]["bbox"]: _tiff_bytes(0),
        requests[1]["query"]["bbox"]: _tiff_bytes(2),
    }

    def fake_fetch(url, query, max_bytes):
        calls.append((url, dict(query), max_bytes))
        return bodies[query["bbox"]]

    def run(phase, fetch=fake_fetch):
        return adapter.run_arizona_restart_check(
            boundary_root=tmp_path,
            scratch_root=scratch,
            run_dir=run_dir,
            reviewed_draft=draft,
            phase=phase,
            fetch_tile=fetch,
        )

    expected_calls = [
        (item["url"], dict(item["query"]), adapter.MAX_BODY_BYTES_PER_TILE)
        for item in requests
    ]
    return SimpleNamespace(
        run=run,
        run_dir=run_dir,
        draft=draft,
        calls=calls,
        expected_calls=expected_calls,
    )


def test_phases_fetch_only_their_reviewed_requests(case):
    paused = case.run(1)
    assert paused == {
        "status": "paused_after_first_verified_tile",
        "completed_tile_id": FIRST,
        "next_tile_id": SECOND,
    }
    assert case.calls == case.expected_calls[:1]

    first_tif = case.run_dir / f"{FIRST}.tif"
    first_receipt = case.run_dir / f"{FIRST}.complete.json"
    original_tif = first_tif.read_bytes()
    original_receipt = first_receipt.read_bytes()
    assert not (case.run_dir / f"{SECOND}.tif").exists()

    assert case.run(1) == paused
    assert case.calls == case.expected_calls[:1]

    resumed = case.run(2)
    assert resumed["reused_tile_ids"] == [FIRST]
    assert resumed["written_tile_ids"] == [SECOND]
    assert case.calls == case.expected_calls
    assert first_tif.read_bytes() == original_tif
    assert first_receipt.read_bytes() == original_receipt

    for phase in (1, 2):
        repeated = case.run(phase)
        assert repeated["reused_tile_ids"] == [FIRST, SECOND]
        assert repeated["written_tile_ids"] == []
    assert case.calls == case.expected_calls


def test_phase_two_cannot_fetch_before_first_tile_is_complete(case):
    with pytest.raises(NaipProbeError, match="requires a verified first tile"):
        case.run(2)
    assert case.calls == []
    assert not list(case.run_dir.glob("*.tif"))


@pytest.mark.parametrize("phase", [1, 2])
def test_transport_failure_consumes_phase_attempt(case, phase):
    if phase == 2:
        case.run(1)
    attempts = []

    def fail_transport(url, query, max_bytes):
        attempts.append((url, dict(query), max_bytes))
        raise NaipProbeError("simulated transport failure")

    with pytest.raises(NaipProbeError, match="simulated transport failure"):
        case.run(phase, fetch=fail_transport)
    with pytest.raises(NaipProbeError, match="already attempted"):
        case.run(phase, fetch=fail_transport)

    assert attempts == [case.expected_calls[phase - 1]]


def test_adapter_rejects_overlap_before_fetch(case):
    # Widen the request while keeping the delivery window unchanged.
    item = case.draft["requests"][0]
    item["request_window"]["width_px"] = 3
    item["request_window"]["bounds_wsen"][2] = 103
    item["query"]["size"] = "3,2"
    item["query"]["bbox"] = "100,198,103,200"
    item["expected_uncompressed_pixel_bytes"] = 24

    with pytest.raises(NaipProbeError, match="identical request and delivery"):
        case.run(1)
    assert case.calls == []
    assert list(case.run_dir.iterdir()) == []