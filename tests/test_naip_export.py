import pytest
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.ops import unary_union

from naip_export import NaipPlanError, plan_grid


def make_plan(geometry, **overrides):
    options = dict(
        pixel_size=1,
        service_max_width=4,
        service_max_height=3,
        bands=4,
        bytes_per_sample=1,
    )
    return plan_grid(geometry, **(options | overrides))


@pytest.mark.parametrize(
    ("max_width", "max_height", "expected_tiles"),
    [(4, 3, 9), (8, 6, 4)],
)
def test_service_limits_change_layout_not_coverage(
    max_width, max_height, expected_tiles
):
    boundary = box(0.25, 0.25, 8.75, 6.75)
    plan = make_plan(
        boundary, service_max_width=max_width, service_max_height=max_height
    )
    assert (plan.width, plan.height) == (9, 7)
    assert len(plan.tiles) == expected_tiles
    assert unary_union([box(*tile.bounds) for tile in plan.tiles]).covers(boundary)
    for tile in plan.tiles:
        assert tile.width <= max_width
        assert tile.height <= max_height
        assert tile.bounds == (
            plan.west + tile.col_off,
            plan.north - tile.row_off - tile.height,
            plan.west + tile.col_off + tile.width,
            plan.north - tile.row_off,
        )
    assert plan.requested_pixel_bytes == plan.rectangular_pixel_bytes == 9 * 7 * 4


def test_skips_windows_inside_holes_and_between_parts():
    ring = Polygon(
        [(0, 0), (12, 0), (12, 12), (0, 12)],
        holes=[[(4, 4), (8, 4), (8, 8), (4, 8)]],
    )
    boundary = MultiPolygon([ring, box(20, 0, 24, 4)])
    plan = make_plan(boundary, service_max_height=4)
    assert len(plan.tiles) == 9
    assert (4, 4, 8, 8) not in {tile.bounds for tile in plan.tiles}
    assert unary_union([box(*tile.bounds) for tile in plan.tiles]).covers(boundary)
    assert plan.requested_pixel_bytes < plan.rectangular_pixel_bytes


@pytest.mark.parametrize("pixel_size", [0, -1, float("nan")])
def test_rejects_bad_resolution(pixel_size):
    with pytest.raises(NaipPlanError, match="Pixel size"):
        make_plan(box(0, 0, 8, 8), pixel_size=pixel_size)


def test_scan_limit_still_refuses_partial_plan():
    boundary = box(0, 0, 8, 8)
    with pytest.raises(NaipPlanError, match="scanning"):
        make_plan(boundary, max_candidate_windows=1)


def test_request_budget_flags_entire_plan_without_changing_windows():
    boundary = box(0, 0, 8, 8)
    baseline = make_plan(boundary)
    exact = make_plan(boundary, max_requested_bytes=baseline.requested_pixel_bytes)
    over = make_plan(boundary, max_requested_bytes=10)

    assert baseline.requested_pixel_bytes == 8 * 8 * 4
    assert exact.requires_batched_export is False
    assert over.requires_batched_export is True
    assert over.single_run_pixel_byte_budget == 10
    assert over.tiles == exact.tiles == baseline.tiles
    assert over.requested_pixel_bytes == exact.requested_pixel_bytes == 256
    assert over.rectangular_pixel_bytes == baseline.rectangular_pixel_bytes

import json

from shapely.geometry import mapping

import naip_export


_BOUNDARY = "test_20261130T162701181073Z.geojson"


@pytest.fixture
def saved_boundary(tmp_path):
    document = {
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {},
            "geometry": mapping(box(-112.1, 36.1, -112.099, 36.101)),
        }],
    }
    (tmp_path / _BOUNDARY).write_text(json.dumps(document), encoding="utf-8")
    return tmp_path


def test_wrapper_uses_selected_service_and_reports_plan(saved_boundary, monkeypatch):
    calls = []

    def metadata(url):
        calls.append(url)
        return {
            "maxImageWidth": 15000,
            "maxImageHeight": 4100,
            "bandCount": 4,
            "pixelType": "U8",
            "spatialReference": {"latestWkid": 3857},
            "pixelSizeX": 0.3,
            "pixelSizeY": 0.3,
        }

    monkeypatch.setattr(naip_export, "_read_metadata", metadata)
    request = naip_export.NaipExportPlanRequest(
        boundary_filename=_BOUNDARY,
        source_id="az_naip_2023",
        resolution_mode="service_spacing",
    )
    result = naip_export.build_naip_export_plan(saved_boundary, request)
    assert result["status"] == "plan_only"
    assert result["output_crs"] == "EPSG:3857"
    assert result["pixel_size_map_m"] == 0.3
    assert result["tile_count"] > 0
    assert result["imagery_downloaded"] is False
    assert result["coverage_verified"] is False
    assert calls == [naip_export.SOURCES["az_naip_2023"][0]]


def test_wrapper_rejects_missing_limits(saved_boundary, monkeypatch):
    monkeypatch.setattr(naip_export, "_read_metadata", lambda url: {"bandCount": 4})
    request = naip_export.NaipExportPlanRequest(
        boundary_filename=_BOUNDARY,
        source_id="usda_naip_conus",
        resolution_mode="explicit",
        pixel_size_m=1.0,
    )
    result = naip_export.build_naip_export_plan(saved_boundary, request)
    assert result["status"] == "failed"
    assert result["stage"] == "read_service_metadata"
    assert "positive width" in result["error"]


def test_wrapper_rejects_missing_boundary_before_network(tmp_path, monkeypatch):
    def unexpected_request(url):
        pytest.fail("Missing boundary must not trigger a service request.")

    monkeypatch.setattr(naip_export, "_read_metadata", unexpected_request)
    request = naip_export.NaipExportPlanRequest(
        boundary_filename=_BOUNDARY,
        source_id="usda_naip_conus",
        resolution_mode="explicit",
        pixel_size_m=1.0,
    )
    result = naip_export.build_naip_export_plan(tmp_path, request)
    assert result["status"] == "failed"
    assert result["stage"] == "validate_inputs"

def test_wrapper_reports_grid_when_scan_limit_is_exceeded(
    saved_boundary, monkeypatch
):
    monkeypatch.setattr(naip_export, "_read_metadata", lambda url: {
        "maxImageWidth": 4,
        "maxImageHeight": 3,
        "bandCount": 4,
        "pixelType": "U8",
    })
    original_plan_grid = naip_export.plan_grid

    def plan_with_small_limit(geometry, **kwargs):
        return original_plan_grid(geometry, max_candidate_windows=1, **kwargs)

    monkeypatch.setattr(naip_export, "plan_grid", plan_with_small_limit)
    request = naip_export.NaipExportPlanRequest(
        boundary_filename=_BOUNDARY,
        source_id="usda_naip_conus",
        resolution_mode="explicit",
        pixel_size_m=1.0,
    )
    result = naip_export.build_naip_export_plan(saved_boundary, request)

    assert result["status"] == "failed"
    assert result["stage"] == "plan_grid"
    assert result["output_crs"] == "EPSG:5070"
    assert result["imagery_downloaded"] is False
    assert result["coverage_verified"] is False
    details = result["diagnostics"]
    west, south, east, north = details["projected_boundary_bounds_wsen"]
    assert west < east and south < north
    assert details["output_pixel_size_map_units"] == 1.0
    assert details["candidate_window_width_px"] == 4
    assert details["candidate_window_height_px"] == 3
    assert details["candidate_columns"] == (details["grid_width_px"] + 3) // 4
    assert details["candidate_rows"] == (details["grid_height_px"] + 2) // 3
    assert details["candidate_window_count"] == (
        details["candidate_columns"] * details["candidate_rows"]
    )
    assert details["candidate_window_count"] > details["candidate_window_limit"] == 1

def test_per_window_byte_limit_changes_windows_not_grid():
    boundary = box(0, 0, 12, 8)
    plan = make_plan(
        boundary,
        service_max_width=12,
        service_max_height=8,
        max_tile_bytes=48,
    )

    assert (plan.width, plan.height) == (12, 8)
    assert all(t.width * t.height * 4 <= 48 for t in plan.tiles)
    assert unary_union([box(*t.bounds) for t in plan.tiles]).covers(boundary)


def test_wider_windows_support_a_larger_sparse_boundary():
    boundary = MultiPolygon([
        box(0, 0, 100, 100),
        box(179_900, 189_900, 180_000, 190_000),
    ])
    old_candidates = ((180_000 + 1023) // 1024) * ((190_000 + 1023) // 1024)
    new_candidates = ((180_000 + 2047) // 2048) * ((190_000 + 1023) // 1024)
    assert old_candidates > 31_464
    assert new_candidates <= 20_000

    plan = make_plan(
        boundary,
        service_max_width=6000,
        service_max_height=3000,
    )

    assert (plan.width, plan.height) == (180_000, 190_000)
    assert len(plan.tiles) == 2
    assert all(t.width <= 2048 and t.height <= 1024 for t in plan.tiles)
    assert all(t.width * t.height * 4 <= 8 * 1024**2 for t in plan.tiles)
    assert unary_union([box(*t.bounds) for t in plan.tiles]).covers(boundary)

def test_wrapper_reports_complete_estimate_for_batched_export(
    saved_boundary, monkeypatch
):
    monkeypatch.setattr(naip_export, "_read_metadata", lambda url: {
        "maxImageWidth": 15000,
        "maxImageHeight": 4100,
        "bandCount": 4,
        "pixelType": "U8",
    })
    request = naip_export.NaipExportPlanRequest(
        boundary_filename=_BOUNDARY,
        source_id="usda_naip_conus",
        resolution_mode="explicit",
        pixel_size_m=1.0,
    )
    baseline = naip_export.build_naip_export_plan(saved_boundary, request)
    assert baseline["status"] == "plan_only"

    original_plan_grid = naip_export.plan_grid

    def plan_with_small_byte_budget(geometry, **kwargs):
        return original_plan_grid(geometry, max_requested_bytes=10, **kwargs)

    monkeypatch.setattr(naip_export, "plan_grid", plan_with_small_byte_budget)
    result = naip_export.build_naip_export_plan(saved_boundary, request)

    assert result["status"] == "requires_batched_export"
    assert result["requires_batched_export"] is True
    assert result["single_run_pixel_byte_budget"] == 10
    for field in (
        "tile_count",
        "requested_uncompressed_pixel_bytes",
        "grid_width_px",
        "grid_height_px",
    ):
        assert result[field] == baseline[field]
    assert result["requested_uncompressed_pixel_bytes"] > 10
    assert result["imagery_downloaded"] is False
    assert result["coverage_verified"] is False

def test_tile_pair_keeps_delivery_windows_and_adds_grid_aligned_overlap():
    boundary = box(0, 0, 64, 16)
    plan = make_plan(
        boundary, service_max_width=64, service_max_height=16,
        max_tile_width=32,
    )
    result = naip_export.preview_naip_tile_pair(
        boundary, plan,
        service_max_width=64, service_max_height=16, bytes_per_pixel=4,
    )

    assert result["status"] == "preview_only"
    left, right = result["requests"]
    assert left["delivery_window"]["bounds_wsen"] == [0, 0, 32, 16]
    assert right["delivery_window"]["bounds_wsen"] == [32, 0, 64, 16]
    assert left["request_window"]["bounds_wsen"] == [0, 0, 40, 16]
    assert right["request_window"]["bounds_wsen"] == [24, 0, 64, 16]
    assert result["overlap"]["bounds_wsen"] == [24, 0, 40, 16]
    assert all(r["uncompressed_pixel_bytes"] == 40 * 16 * 4
               for r in result["requests"])


@pytest.mark.parametrize(
    ("width_limit", "byte_limit"),
    [(32, 9 * 1024**2), (64, 40 * 16 * 4 - 1)],
)
def test_tile_pair_refuses_overlap_that_exceeds_limits(width_limit, byte_limit):
    boundary = box(0, 0, 64, 16)
    plan = make_plan(
        boundary, service_max_width=64, service_max_height=16,
        max_tile_width=32,
    )
    result = naip_export.preview_naip_tile_pair(
        boundary, plan,
        service_max_width=width_limit, service_max_height=16,
        bytes_per_pixel=4, max_probe_request_bytes=byte_limit,
    )
    assert result["status"] == "no_suitable_pair"
    assert "requests" not in result

def test_tile_pair_download_draft_binds_requests_and_paths_without_writes(tmp_path):
    boundary = box(0, 0, 64, 16)
    plan = make_plan(
        boundary, service_max_width=64, service_max_height=16,
        max_tile_width=32,
    )
    pair = naip_export.preview_naip_tile_pair(
        boundary, plan,
        service_max_width=64, service_max_height=16, bytes_per_pixel=4,
    )
    kwargs = dict(
        boundary_filename=_BOUNDARY,
        boundary_sha256="a" * 64,
        source_id="az_naip_2023",
        output_crs=naip_export.CRS.from_epsg(3857),
        plan=plan,
        pair=pair,
        band_count=4,
        pixel_type="U8",
    )
    result = naip_export.draft_naip_tile_pair_download(tmp_path, **kwargs)
    assert result["status"] == "review_only"
    assert result["approval_required_before_execution"] is True
    assert result["imagery_downloaded"] is False
    assert result["files_written"] is False
    document = result["draft"]
    left, right = document["requests"]
    assert left["url"] == naip_export.SOURCES["az_naip_2023"][0] + "/exportImage"
    assert left["query"]["size"] == right["query"]["size"] == "40,16"
    assert left["query"]["bbox"] == "0.0,0.0,40.0,16.0"
    assert right["query"]["bbox"] == "24.0,0.0,64.0,16.0"
    assert left["query"]["bboxSR"] == left["query"]["imageSR"] == "3857"
    assert left["delivery_window"]["width_px"] == 32
    assert document["overlap"]["width_px"] == 16
    assert document["proposed_local_writes"]["left_geotiff"].endswith("left_masked.tif")
    assert list(tmp_path.iterdir()) == []

    repeat = naip_export.draft_naip_tile_pair_download(tmp_path, **kwargs)
    assert repeat["draft_sha256"] == result["draft_sha256"]
    changed = naip_export.draft_naip_tile_pair_download(
        tmp_path, **(kwargs | {"boundary_sha256": "b" * 64})
    )
    assert changed["draft_sha256"] != result["draft_sha256"]

def test_naip_batch_manifest_preserves_sparse_grid_and_byte_totals():
    from shapely.geometry import MultiPolygon, Polygon, box

    area_with_hole = Polygon(
        [(0, 0), (6, 0), (6, 6), (0, 6)],
        holes=[[(2, 2), (4, 2), (4, 4), (2, 4)]],
    )
    geometry = MultiPolygon([area_with_hole, box(10, 0, 12, 2)])
    plan = naip_export.plan_grid(
        geometry,
        pixel_size=1,
        service_max_width=2,
        service_max_height=2,
        bands=4,
        bytes_per_sample=1,
        max_requested_bytes=32,
    )

    manifest = naip_export.build_naip_batch_manifest(plan, bytes_per_pixel=4)
    assert manifest == naip_export.build_naip_batch_manifest(
        plan, bytes_per_pixel=4
    )

    batches = manifest["batches"]
    tiles = [tile for batch in batches for tile in batch["tiles"]]
    expected_offsets = [
        (0, 0), (0, 2), (0, 4),
        (2, 0), (2, 4),
        (4, 0), (4, 2), (4, 4), (4, 10),
    ]
    assert [(tile.row_off, tile.col_off) for tile in plan.tiles] == expected_offsets
    assert [tile["tile_id"] for tile in tiles] == [
        f"r{row}_c{col}" for row, col in expected_offsets
    ]

    for item, planned in zip(tiles, plan.tiles):
        assert item["request_window"] == item["delivery_window"] == {
            "row_off": planned.row_off,
            "col_off": planned.col_off,
            "width_px": planned.width,
            "height_px": planned.height,
            "bounds_wsen": list(planned.bounds),
        }
        assert item["requested_pixel_bytes"] == 16

    assert manifest["tile_count"] == 9
    assert manifest["batch_count"] == 5
    assert manifest["batch_pixel_byte_budget"] == 32
    assert [batch["batch_number"] for batch in batches] == [1, 2, 3, 4, 5]
    assert [batch["requested_pixel_bytes"] for batch in batches] == [
        32, 32, 32, 32, 16,
    ]
    for batch in batches:
        assert batch["requested_pixel_bytes"] == sum(
            tile["requested_pixel_bytes"] for tile in batch["tiles"]
        )
    assert sum(batch["requested_pixel_bytes"] for batch in batches) == (
        manifest["requested_pixel_bytes"]
    ) == plan.requested_pixel_bytes == 144


@pytest.mark.parametrize("budget", [15, 16])
def test_naip_batch_manifest_single_tile_budget_boundary(budget):
    from shapely.geometry import box

    plan = naip_export.plan_grid(
        box(0, 0, 2, 2),
        pixel_size=1,
        service_max_width=2,
        service_max_height=2,
        bands=4,
        bytes_per_sample=1,
        max_requested_bytes=budget,
    )
    assert plan.requested_pixel_bytes == 16

    if budget == 15:
        with pytest.raises(naip_export.NaipPlanError, match="cannot fit"):
            naip_export.build_naip_batch_manifest(plan, bytes_per_pixel=4)
    else:
        manifest = naip_export.build_naip_batch_manifest(plan, bytes_per_pixel=4)
        assert manifest["batch_count"] == 1
        assert manifest["batches"][0]["requested_pixel_bytes"] == budget

@pytest.fixture
def arizona_batch_draft_args(tmp_path):
    from shapely.geometry import box

    plan = naip_export.plan_grid(
        box(0, 0, 5, 2),
        pixel_size=1,
        service_max_width=4,
        service_max_height=2,
        bands=4,
        bytes_per_sample=1,
        max_requested_bytes=64,
    )
    return {
        "plan": plan,
        "boundary_filename": "synthetic.geojson",
        "boundary_sha256": "a" * 64,
        "reviewed_boundary_sha256": "a" * 64,
        "reviewed_grid": {
            "output_crs": "EPSG:3857",
            "pixel_size_map_m": 1,
            "origin_west_north": [0, 2],
            "width_px": 5,
            "height_px": 2,
        },
        "tile_ids": ["r0_c4", "r0_c0"],
        "max_requests": 2,
        "max_requested_bytes": 40,
        "proposed_run_dir": tmp_path / "proposed-run",
    }


def test_arizona_batch_draft_preserves_manifest_order_and_edge_window(
    arizona_batch_draft_args, monkeypatch
):
    def unexpected_http(*args, **kwargs):
        pytest.fail("Offline drafting must not construct an HTTP client.")

    monkeypatch.setattr(naip_export.httpx, "Client", unexpected_http)
    args = arizona_batch_draft_args
    result = naip_export.draft_arizona_naip_batch(**args)
    assert result == naip_export.draft_arizona_naip_batch(
        **{**args, "tile_ids": list(reversed(args["tile_ids"]))}
    )
    assert result["draft_sha256"] != naip_export.draft_arizona_naip_batch(
        **{**args, "proposed_run_dir": args["proposed_run_dir"].with_name("other-run")}
    )["draft_sha256"]
    assert result["status"] == "review_only"
    assert result["approval_required_before_execution"] is True

    draft = result["draft"]
    assert draft["request_count"] == 2
    assert draft["requested_pixel_bytes"] == 40
    assert [r["tile_id"] for r in draft["requests"]] == ["r0_c0", "r0_c4"]
    edge = draft["requests"][1]
    assert edge["method"] == "GET"
    assert edge["url"] == naip_export.SOURCES["az_naip_2023"][0] + "/exportImage"
    assert edge["expected_uncompressed_pixel_bytes"] == 8
    assert edge["request_window"] == edge["delivery_window"]
    assert edge["query"] == {
        "f": "image",
        "bbox": "4.0,0.0,5.0,2.0",
        "bboxSR": "3857",
        "imageSR": "3857",
        "size": "1,2",
        "format": "tiff",
        "pixelType": "U8",
        "interpolation": "RSP_BilinearInterpolation",
        "mosaicRule": '{"mosaicMethod":"esriMosaicNorthwest"}',
    }
    assert not list(args["proposed_run_dir"].parent.iterdir())


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"boundary_sha256": "b" * 64}, "Boundary fingerprint"),
        ({"reviewed_grid": {"output_crs": "EPSG:5070"}}, "Grid differs"),
        ({"tile_ids": ["r0_c0", "r0_c0"]}, "distinct selected"),
        ({"tile_ids": ["r0_c99"]}, "unknown manifest tile"),
        ({"max_requests": 1}, "request limit"),
        ({"max_requested_bytes": 39}, "draft byte limit"),
    ],
)
def test_arizona_batch_draft_rejects_changed_identity_or_limits(
    arizona_batch_draft_args, overrides, message
):
    with pytest.raises(naip_export.NaipPlanError, match=message):
        naip_export.draft_arizona_naip_batch(
            **{**arizona_batch_draft_args, **overrides}
        )


def test_arizona_batch_draft_rejects_inconsistent_window(arizona_batch_draft_args):
    from dataclasses import replace

    args = arizona_batch_draft_args
    plan = args["plan"]
    edge = replace(plan.tiles[1], bounds=(4.25, 0, 5.25, 2))
    bad_plan = replace(plan, tiles=(plan.tiles[0], edge))
    with pytest.raises(naip_export.NaipPlanError, match="bounds differ"):
        naip_export.draft_arizona_naip_batch(**{**args, "plan": bad_plan})