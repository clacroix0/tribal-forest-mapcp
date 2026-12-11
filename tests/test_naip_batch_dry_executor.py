from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest
from shapely.geometry import box

import naip_batch_runner
from naip_batch_dry_executor import run_arizona_batch_dry
from naip_export import draft_arizona_naip_batch, plan_grid
from naip_tile_probe import NaipProbeError


@pytest.fixture
def offline_case(tmp_path, monkeypatch):
    destination = tmp_path.resolve() / "offline-run"
    destination.mkdir()

    plan = plan_grid(
        box(0, 0, 4, 1),
        pixel_size=1,
        service_max_width=1,
        service_max_height=1,
        bands=4,
        bytes_per_sample=1,
        max_requested_bytes=16,
    )
    tile_ids = [f"r0_c{col}" for col in range(4)]
    review = draft_arizona_naip_batch(
        plan,
        boundary_filename="synthetic.geojson",
        boundary_sha256="a" * 64,
        reviewed_boundary_sha256="a" * 64,
        reviewed_grid={
            "output_crs": "EPSG:3857",
            "pixel_size_map_m": 1,
            "origin_west_north": [0, 1],
            "width_px": 4,
            "height_px": 1,
        },
        tile_ids=tile_ids,
        max_requests=4,
        max_requested_bytes=16,
        proposed_run_dir=destination,
    )

    def simulate(request):
        return SimpleNamespace(
            payload=request["tile_id"].encode("ascii"),
            exterior_pixels=0,
            interior_nodata_pixels=0,
        )

    def write_fake(path, tile):
        with path.open("xb") as stream:
            stream.write(tile.payload)

    def verify_fake(path, tile):
        assert path.read_bytes() == tile.payload

    monkeypatch.setattr(naip_batch_runner, "write_masked_probe_tile", write_fake)
    monkeypatch.setattr(naip_batch_runner, "_verify_written_tile", verify_fake)

    now = 0.0

    def clock():
        return now

    def wait(seconds):
        nonlocal now
        now += seconds

    args = {
        "run_dir": destination,
        "test_root": tmp_path,
        "reviewed_draft": review["draft"],
        "expected_draft_sha256": review["draft_sha256"],
        "simulate_tile": simulate,
        "clock": clock,
        "wait": wait,
    }
    return args, tile_ids


def test_offline_batch_passes_only_exact_requests_in_order(offline_case):
    args, tile_ids = offline_case
    seen = []

    def record(request):
        seen.append(deepcopy(request))
        return args["simulate_tile"](request)

    result = run_arizona_batch_dry(**{**args, "simulate_tile": record})

    assert seen == args["reviewed_draft"]["requests"]
    assert result["reused_tile_ids"] == []
    assert result["written_tile_ids"] == tile_ids
    assert [r["tile_id"] for r in result["tiles"]] == tile_ids


def test_offline_batch_rejects_changed_query_before_writes(offline_case):
    args, _ = offline_case
    draft = deepcopy(args["reviewed_draft"])
    draft["requests"][0]["query"]["bbox"] = "0,0,9,9"

    def unexpected(_):
        pytest.fail("Changed draft reached the simulator.")

    with pytest.raises(NaipProbeError, match="fingerprint"):
        run_arizona_batch_dry(
            **{**args, "reviewed_draft": draft, "simulate_tile": unexpected}
        )
    assert not list(args["run_dir"].iterdir())


def test_offline_batch_rejects_different_destination_before_writes(offline_case):
    args, _ = offline_case
    other = args["test_root"] / "other-run"
    other.mkdir()

    def unexpected(_):
        pytest.fail("Changed destination reached the simulator.")

    with pytest.raises(NaipProbeError, match="destination"):
        run_arizona_batch_dry(**{**args, "run_dir": other, "simulate_tile": unexpected})
    assert not list(other.iterdir())
    assert not list(args["run_dir"].iterdir())


def test_offline_batch_blocks_restart_after_ambiguous_attempt(offline_case):
    args, tile_ids = offline_case
    root = args["test_root"]
    run_dir = args["run_dir"]
    attempted = []

    def fail_on_second(request):
        tile_id = request["tile_id"]
        marker = root / f".{run_dir.name}.{tile_id}.attempt"
        assert marker.read_text(encoding="utf-8") == (
            f"{args['expected_draft_sha256']} {tile_id}\n"
        )
        attempted.append(tile_id)
        if tile_id == tile_ids[1]:
            raise NaipProbeError("Simulated transport failure.")
        return args["simulate_tile"](request)

    with pytest.raises(NaipProbeError, match="Simulated transport failure"):
        run_arizona_batch_dry(**{**args, "simulate_tile": fail_on_second})

    assert attempted == tile_ids[:2]
    assert (run_dir / f"{tile_ids[0]}.complete.json").is_file()
    assert not (run_dir / f"{tile_ids[1]}.complete.json").exists()
    assert not (root / f".{run_dir.name}.{tile_ids[2]}.attempt").exists()

    def snapshot():
        return {
            path.relative_to(root): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }

    before = snapshot()

    def must_not_simulate(_):
        pytest.fail("An unresolved attempt must block every later request.")

    with pytest.raises(NaipProbeError, match="Unresolved offline attempt for r0_c1"):
        run_arizona_batch_dry(**{**args, "simulate_tile": must_not_simulate})

    assert snapshot() == before


def test_offline_batch_reuses_verified_completions_without_new_attempts(offline_case):
    args, tile_ids = offline_case
    result = run_arizona_batch_dry(**args)
    assert result["written_tile_ids"] == tile_ids

    def must_not_simulate(_):
        pytest.fail("Verified completed tiles must not be requested again.")

    resumed = run_arizona_batch_dry(
        **{**args, "simulate_tile": must_not_simulate}
    )
    assert resumed["reused_tile_ids"] == tile_ids
    assert resumed["written_tile_ids"] == []
    assert resumed["tiles"] == result["tiles"]

def test_offline_batch_spaces_request_starts(offline_case):
    args, tile_ids = offline_case
    starts = []
    waits = []

    def record_wait(seconds):
        waits.append(seconds)
        args["wait"](seconds)

    def simulate(request):
        starts.append((request["tile_id"], args["clock"]()))
        args["wait"](0.5)  # Simulate work without sleeping.
        return args["simulate_tile"](request)

    result = run_arizona_batch_dry(
        **{**args, "wait": record_wait, "simulate_tile": simulate}
    )

    assert result["written_tile_ids"] == tile_ids
    assert starts == list(zip(tile_ids, [0.0, 2.0, 4.0, 6.0]))
    assert waits == [1.5, 1.5, 1.5]


def test_offline_batch_stops_on_interior_nodata_but_not_exterior(offline_case):
    args, tile_ids = offline_case
    seen = []

    def simulate(request):
        tile_id = request["tile_id"]
        seen.append(tile_id)
        tile = args["simulate_tile"](request)
        if tile_id == tile_ids[0]:
            tile.exterior_pixels = 1
        if tile_id == tile_ids[1]:
            tile.interior_nodata_pixels = 1
        return tile

    with pytest.raises(NaipProbeError, match="r0_c1: 1 interior NoData pixels"):
        run_arizona_batch_dry(**{**args, "simulate_tile": simulate})

    assert seen == tile_ids[:2]
    run_dir = args["run_dir"]
    root = args["test_root"]
    first = json.loads((run_dir / f"{tile_ids[0]}.complete.json").read_bytes())
    assert first["exterior_pixels"] == 1
    assert first["interior_nodata_pixels"] == 0
    assert (root / f".{run_dir.name}.{tile_ids[1]}.attempt").is_file()
    assert not (root / f".{run_dir.name}.{tile_ids[2]}.attempt").exists()
    assert {path.name for path in run_dir.iterdir()} == {
        "plan.json",
        f"{tile_ids[0]}.tif",
        f"{tile_ids[0]}.complete.json",
    }

    def must_not_simulate(_):
        pytest.fail("The NoData stop must also block a restart.")

    with pytest.raises(NaipProbeError, match="Unresolved offline attempt for r0_c1"):
        run_arizona_batch_dry(**{**args, "simulate_tile": must_not_simulate})

def test_offline_batch_decodes_masks_and_stops_on_real_raster_nodata(tmp_path):
    import numpy as np
    import rasterio
    from affine import Affine
    from rasterio.crs import CRS
    from rasterio.io import MemoryFile

    from naip_tile_probe import _clip_delivery_window, _grid_transform, _read_tile

    root = tmp_path.resolve()
    run_dir = root / "raster-integration"
    run_dir.mkdir()

    # Three 2 × 2 windows. The boundary excludes the first column
    # of tile one. Tile two is fully inside; tile three must not be requested.
    plan = plan_grid(
        box(100, 198, 106, 200),
        pixel_size=1,
        service_max_width=2,
        service_max_height=2,
        bands=4,
        bytes_per_sample=1,
        max_requested_bytes=48,
    )
    boundary = box(101, 198, 106, 200)
    tile_ids = ["r0_c0", "r0_c2", "r0_c4"]
    grid = {
        "output_crs": "EPSG:3857",
        "pixel_size_map_m": 1,
        "origin_west_north": [100, 200],
        "width_px": 6,
        "height_px": 2,
    }
    review = draft_arizona_naip_batch(
        plan,
        boundary_filename="synthetic.geojson",
        boundary_sha256="a" * 64,
        reviewed_boundary_sha256="a" * 64,
        reviewed_grid=grid,
        tile_ids=tile_ids,
        max_requests=3,
        max_requested_bytes=48,
        proposed_run_dir=run_dir,
    )

    base = _grid_transform(grid)
    crs = CRS.from_epsg(3857)
    calls = []

    def fake_fetch(request):
        tile_id = request["tile_id"]
        calls.append(tile_id)
        assert tile_id in tile_ids[:2], "No request may follow interior NoData."
        window = request["request_window"]
        transform = base @ Affine.translation(window["col_off"], window["row_off"])
        pixels = np.full((4, 2, 2), 17, dtype=np.uint8)
        mask = np.full((2, 2), 255, dtype=np.uint8)
        if tile_id == tile_ids[1]:
            mask[0, 0] = 0

        # Embed the mask so it travels in the response bytes, not a sidecar.
        with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True), MemoryFile() as memory:
            with memory.open(
                driver="GTiff",
                width=2,
                height=2,
                count=4,
                dtype="uint8",
                crs=crs,
                transform=transform,
                photometric="MINISBLACK",
            ) as dst:
                dst.write(pixels)
                dst.write_mask(mask)
            return memory.read()

    def prepare_from_response(request):
        tile_id = request["tile_id"]
        window = request["request_window"]
        pixels, source_valid = _read_tile(
            fake_fetch(request),
            side=tile_id,
            window=window,
            base=base,
            crs=crs,
            bands=4,
            dtype="uint8",
        )
        return _clip_delivery_window(
            side=tile_id,
            pixels=pixels,
            source_valid=source_valid,
            rows=slice(0, window["height_px"]),
            cols=slice(0, window["width_px"]),
            window=request["delivery_window"],
            base=base,
            crs=crs,
            projected_boundary=boundary,
        )

    now = 0.0

    def clock():
        return now

    def wait(seconds):
        nonlocal now
        now += seconds

    with pytest.raises(NaipProbeError, match="r0_c2: 1 interior NoData pixels"):
        run_arizona_batch_dry(
            run_dir,
            test_root=root,
            reviewed_draft=review["draft"],
            expected_draft_sha256=review["draft_sha256"],
            simulate_tile=prepare_from_response,
            clock=clock,
            wait=wait,
        )

    assert calls == tile_ids[:2]
    first_tif = run_dir / "r0_c0.tif"
    receipt = json.loads((run_dir / "r0_c0.complete.json").read_bytes())
    assert receipt["exterior_pixels"] == 2
    assert receipt["interior_nodata_pixels"] == 0

    with rasterio.open(first_tif) as src:
        assert src.crs == crs
        assert src.transform == base
        assert src.dataset_mask().tolist() == [[0, 255], [0, 255]]
        assert (src.read()[:, :, 1] == 17).all()

    assert {path.name for path in run_dir.iterdir()} == {
        "plan.json", "r0_c0.tif", "r0_c0.complete.json",
    }
    assert (root / f".{run_dir.name}.r0_c2.attempt").is_file()
    assert not (root / f".{run_dir.name}.r0_c4.attempt").exists()

@pytest.mark.parametrize(
    ("limit_name", "limit_value", "message"),
    [
        ("max_requests", 5, "Draft exceeds the offline request limits"),
        (
            "max_requested_bytes",
            15,
            "Draft byte total is inconsistent or over the offline limit",
        ),
    ],
)
def test_offline_batch_rejects_over_limit_draft_before_writes(
    offline_case, limit_name, limit_value, message
):
    args, _ = offline_case
    draft = deepcopy(args["reviewed_draft"])
    draft["limits"][limit_name] = limit_value

    # Match the synthetic draft so the test reaches the limit check.
    test_fingerprint = sha256(
        json.dumps(
            draft, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    ).hexdigest()

    def unexpected(_):
        pytest.fail("An over-limit draft reached the simulator.")

    with pytest.raises(NaipProbeError, match=message):
        run_arizona_batch_dry(
            **{
                **args,
                "reviewed_draft": draft,
                "expected_draft_sha256": test_fingerprint,
                "simulate_tile": unexpected,
            }
        )

    assert list(args["run_dir"].iterdir()) == []
    assert set(args["test_root"].iterdir()) == {args["run_dir"]}