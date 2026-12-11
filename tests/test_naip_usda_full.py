import numpy as np
import pytest
from affine import Affine
from rasterio.io import MemoryFile
from shapely.geometry import box
from rasterio.crs import CRS

from naip_tile_probe import _clip_delivery_window
import naip_usda_tile_adapter as adapter
import run_naip_usda_full as full
from naip_tile_probe import NaipProbeError


def test_blank_first_tile_stops_before_another_fetch(tmp_path, monkeypatch):
    grid = {
        "output_crs": "EPSG:5070",
        "origin_west_north": [0, 4],
        "pixel_size_map_m": 1.0,
        "band_count": 4,
    }
    window = {"col_off": 0, "row_off": 0, "width_px": 4, "height_px": 4}

    def request(tile_id):
        return {
            "tile_id": tile_id,
            "query": {"pixelType": "U8"},
            "request_window": window,
            "delivery_window": window,
        }

    draft = {
        "grid": grid,
        "request_groups": [
            {"segment_number": 1, "requests": [request("blank"), request("next")]},
            {"segment_number": 2, "requests": [request("later")]},
        ],
    }

    pixels = np.zeros((4, 4, 4), dtype="uint8")
    pixels[3] = 17
    with MemoryFile() as memory:
        with memory.open(
            driver="GTiff", width=4, height=4, count=4, dtype="uint8",
            crs="EPSG:5070", transform=Affine(1, 0, 0, 0, -1, 4),
        ) as dst:
            dst.write(pixels)
        body = memory.read()

    # Preflight offset validation is outside this regression's scope.
    monkeypatch.setattr(adapter, "_check_window_offsets", lambda *args: None)
    fetches = []

    def prepare_request(item):
        fetches.append(item["tile_id"])
        return adapter.prepare_usda_naip_tile(
            item,
            grid=grid,
            projected_boundary=box(0, 0, 4, 4),
            body=body,
            max_body_bytes=len(body),
            reject_blank_visible=True,
        )

    def runner_that_tries_to_continue(destination, *, run_spec, prepare_tile):
        assert run_spec["segment_number"] == 1
        with pytest.raises(NaipProbeError, match="all zero in bands 1"):
            prepare_tile("blank")
        with pytest.raises(RuntimeError, match="Stopped after tile blank"):
            prepare_tile("next")

    monkeypatch.setattr(full, "run_local_naip_tiles", runner_that_tries_to_continue)

    with pytest.raises(RuntimeError, match="Segment 1: stopped at tile blank"):
        full.run_verified_segments(
            tmp_path,
            draft=draft,
            draft_sha256="0" * 64,
            prepare_request=prepare_request,
        )

    assert fetches == ["blank"]
    assert not (tmp_path / "segment_0002").exists()

def test_two_good_segments_verify_in_order(tmp_path):
    first = "r0_c0"
    second = "r0_c2"
    draft_sha256 = "0" * 64
    calls = []

    def make_request(tile_id, col):
        window = {
            "col_off": col,
            "row_off": 0,
            "width_px": 2,
            "height_px": 2,
        }
        return {
            "tile_id": tile_id,
            "request_window": window,
            "delivery_window": window,
        }

    first_request = make_request(first, 0)
    second_request = make_request(second, 2)
    draft = {
        "request_groups": [
            {"segment_number": 1, "requests": [first_request]},
            {"segment_number": 2, "requests": [second_request]},
        ],
    }

    def assert_segment_verified(number, request):
        tile_id = request["tile_id"]
        segment_dir = tmp_path / f"segment_{number:04d}"
        inspection = full.inspect_local_naip_tiles(
            segment_dir,
            run_spec={
                "execution_mode": "attended_usda_full_run",
                "draft_sha256": draft_sha256,
                "segment_number": number,
                "tile_ids": [tile_id],
                "requests": [request],
            },
        )
        assert inspection["segment_error"] is None
        assert inspection["verified"] == [tile_id]
        assert not inspection["pending"]
        assert not inspection["blocked"]
        assert (segment_dir / f"{tile_id}.tif").is_file()
        assert (segment_dir / f"{tile_id}.complete.json").is_file()

    def prepare_request(request):
        tile_id = request["tile_id"]
        calls.append(tile_id)
        if tile_id == first:
            assert not (tmp_path / "segment_0002").exists()
        else:
            assert_segment_verified(1, first_request)

        return _clip_delivery_window(
            side=tile_id,
            pixels=np.full((4, 2, 2), 17, dtype=np.uint8),
            source_valid=np.ones((2, 2), dtype=bool),
            rows=slice(0, 2),
            cols=slice(0, 2),
            window=request["delivery_window"],
            base=Affine(1, 0, 0, 0, -1, 2),
            crs=CRS.from_epsg(5070),
            projected_boundary=box(0, 0, 4, 2),
        )

    result = full.run_verified_segments(
        tmp_path,
        draft=draft,
        draft_sha256=draft_sha256,
        prepare_request=prepare_request,
    )

    assert calls == [first, second]
    assert_segment_verified(2, second_request)
    assert result["status"] == "all_planned_tiles_verified"
    assert result["verified_tile_count"] == 2
    assert result["full_boundary_coverage_verified"] is False