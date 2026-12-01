import numpy as np
import pytest
from affine import Affine
from rasterio.io import MemoryFile
from shapely.geometry import box

import naip_usda_tile_adapter as adapter
import run_naip_usda_tile1 as tile1
from naip_tile_probe import NaipProbeError

GRID = {"output_crs": "EPSG:5070", "origin_west_north": [0, 4],
        "pixel_size_map_m": 1.0, "band_count": 4}
WINDOW = {"col_off": 0, "row_off": 0, "width_px": 4, "height_px": 4}
REQUEST = {"tile_id": "r0_c0", "query": {"pixelType": "U8"},
           "request_window": WINDOW, "delivery_window": WINDOW}


def body(bands123):
    pixels = np.full((4, 4, 4), bands123, dtype="uint8")
    pixels[3] = 17
    with MemoryFile() as mem:
        with mem.open(driver="GTiff", width=4, height=4, count=4, dtype="uint8",
                      crs="EPSG:5070", transform=Affine(1, 0, 0, 0, -1, 4)) as dst:
            dst.write(pixels)
        return mem.read()


def run(tmp_path, monkeypatch, blob):
    monkeypatch.setattr(adapter, "_check_window_offsets", lambda *a: None)
    calls = []

    def fetch_body(request):
        calls.append(request["tile_id"])
        return blob

    kwargs = dict(request=REQUEST, grid=GRID, projected_boundary=box(0, 0, 4, 4),
                  draft_sha256="0" * 64, fetch_body=fetch_body)
    return calls, kwargs


def test_blank_tile_is_rejected_with_one_fetch(tmp_path, monkeypatch):
    calls, kwargs = run(tmp_path, monkeypatch, body(0))
    with pytest.raises(NaipProbeError) as excinfo:
        tile1.run_one_tile(tmp_path / "t", **kwargs)
    assert calls == ["r0_c0"]
    assert "tile IDs" not in str(excinfo.value)
    assert not list((tmp_path / "t").rglob("*.tif"))


def test_good_tile_verifies_with_one_fetch(tmp_path, monkeypatch):
    calls, kwargs = run(tmp_path, monkeypatch, body(40))
    result = tile1.run_one_tile(tmp_path / "t", **kwargs)
    assert calls == ["r0_c0"]
    assert result["status"] == "tile_written_and_verified_locally"
    assert list((tmp_path / "t").rglob("*.tif"))
    assert result["full_boundary_coverage_verified"] is False

def test_fetch_body_rejects_over_cap():
    cap = tile1.ONE_TILE_MAX_BODY_BYTES
    chunks = lambda item, *, timeout_seconds: iter([b"x" * cap, b"x"])
    with pytest.raises(ValueError, match="cap"):
        tile1.fetch_one_tile_body(REQUEST, fetch_chunks=chunks)


def test_fetch_body_accepts_exactly_at_cap():
    cap = tile1.ONE_TILE_MAX_BODY_BYTES
    chunks = lambda item, *, timeout_seconds: iter([b"x" * cap])
    assert len(tile1.fetch_one_tile_body(REQUEST, fetch_chunks=chunks)) == cap