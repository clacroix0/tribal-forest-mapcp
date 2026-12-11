import numpy as np
import pytest
import rasterio
from rasterio.crs import CRS
from rasterio.transform import Affine
from shapely.geometry import Polygon

from naip_batch_runner import run_local_naip_tiles
from naip_tile_probe import NaipProbeError, _clip_delivery_window


FIRST = "r0_c0"
SECOND = "r0_c2"


@pytest.fixture
def run_spec():
    return {
        "source": "synthetic",
        "grid": {"crs": "EPSG:3857", "width": 4, "height": 2},
        "tile_ids": [FIRST, SECOND],
    }


def _synthetic_tile(tile_id):
    col = 0 if tile_id == FIRST else 2
    # The upper-left pixel is outside; the lower-left pixel is inside.
    boundary = Polygon([(1, 2), (4, 2), (4, 0), (0, 0), (0, 1), (1, 1)])
    pixels = np.array([[[7, 0], [9, 3]]], dtype=np.uint8)
    source_valid = np.ones((2, 2), dtype=bool)
    if tile_id == FIRST:
        source_valid[1, 0] = False

    return _clip_delivery_window(
        side=tile_id,
        pixels=pixels,
        source_valid=source_valid,
        rows=slice(0, 2),
        cols=slice(0, 2),
        window={"col_off": col, "row_off": 0, "width_px": 2, "height_px": 2},
        base=Affine.translation(0, 2) @ Affine.scale(1, -1),
        crs=CRS.from_epsg(3857),
        projected_boundary=boundary,
    )


def _interrupt_on_second(run_dir, run_spec):
    calls = []

    def interrupted_fetch(tile_id):
        calls.append(tile_id)
        if tile_id == SECOND:
            raise RuntimeError("simulated interruption")
        return _synthetic_tile(tile_id)

    with pytest.raises(RuntimeError, match="simulated interruption"):
        run_local_naip_tiles(
            run_dir, run_spec=run_spec, prepare_tile=interrupted_fetch
        )
    assert calls == [FIRST, SECOND]
    assert (run_dir / f"{FIRST}.complete.json").is_file()
    assert not (run_dir / f"{SECOND}.tif").exists()


def test_restart_fetches_only_unfinished_tile(tmp_path, run_spec):
    _interrupt_on_second(tmp_path, run_spec)
    first_tif = tmp_path / f"{FIRST}.tif"
    original_bytes = first_tif.read_bytes()
    calls = []

    def resume_fetch(tile_id):
        calls.append(tile_id)
        return _synthetic_tile(tile_id)

    result = run_local_naip_tiles(
        tmp_path, run_spec=run_spec, prepare_tile=resume_fetch
    )

    assert calls == [SECOND]
    assert result["reused_tile_ids"] == [FIRST]
    assert result["written_tile_ids"] == [SECOND]
    assert first_tif.read_bytes() == original_bytes
    assert result["tiles"][0]["exterior_pixels"] == 1
    assert result["tiles"][0]["interior_nodata_pixels"] == 1
    with rasterio.open(first_tif) as src:
        assert src.read(1)[0, 1] == 0
        assert src.read_masks(1).tolist() == [[0, 255], [0, 255]]


@pytest.mark.parametrize(
    ("problem", "expected_error"),
    [
        ("changed_plan", "Saved run plan differs"),
        ("changed_tiff", "Completion verification failed"),
        ("missing_receipt", "Incomplete artifact pair"),
        ("pending_tiff", "Unexpected run entry"),
        ("pending_receipt", "Unexpected run entry"),
        ("unexpected_file", "Unexpected run entry"),
    ],
)
def test_restart_refuses_inconsistent_state(
    tmp_path, run_spec, problem, expected_error
):
    _interrupt_on_second(tmp_path, run_spec)
    if problem == "changed_plan":
        run_spec = {**run_spec, "tile_ids": [SECOND, FIRST]}
    elif problem == "changed_tiff":
        with (tmp_path / f"{FIRST}.tif").open("ab") as stream:
            stream.write(b"changed")
    elif problem == "missing_receipt":
        (tmp_path / f"{FIRST}.complete.json").unlink()
    elif problem == "pending_tiff":
        (tmp_path / f"{SECOND}.pending.tif").write_bytes(b"partial TIFF fixture")
    elif problem == "pending_receipt":
        (tmp_path / f"{FIRST}.complete.json").rename(
            tmp_path / f"{FIRST}.complete.json.pending"
        )
    else:
        (tmp_path / "unexpected.txt").write_text("fixture", encoding="utf-8")

    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    def must_not_fetch(tile_id):
        pytest.fail(f"Restart tried to fetch {tile_id}")

    with pytest.raises(NaipProbeError, match=expected_error):
        run_local_naip_tiles(
            tmp_path, run_spec=run_spec, prepare_tile=must_not_fetch
        )

    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before

def test_inspect_local_naip_tiles_interruption(tmp_path):
    import naip_batch_runner as runner

    run_dir = tmp_path / "segment"
    complete, interrupted, untouched = "r0_c0", "r0_c2048", "r0_c4096"
    spec = {"tile_ids": [complete, interrupted, untouched]}

    fresh = runner.inspect_local_naip_tiles(run_dir, run_spec=spec)
    assert fresh["pending"] == spec["tile_ids"]
    assert not run_dir.exists()

    run_dir.mkdir()
    plan = runner._json_bytes({"version": 1, "run_spec": spec})
    (run_dir / "plan.json").write_bytes(plan)
    tif = run_dir / f"{complete}.tif"
    tif.write_bytes(b"synthetic TIFF bytes")
    (run_dir / f"{complete}.complete.json").write_bytes(runner._json_bytes({
        "tile_id": complete,
        "plan_sha256": runner.sha256(plan).hexdigest(),
        "tiff_sha256": runner._sha256_file(tif),
        "exterior_pixels": 0,
        "interior_nodata_pixels": 0,
    }))
    for tile_id in (complete, interrupted):
        (tmp_path / f".segment.{tile_id}.attempt").write_text(
            "synthetic attempt\n", encoding="utf-8"
        )

    def snapshot():
        return {p.relative_to(tmp_path): p.read_bytes()
                for p in tmp_path.rglob("*") if p.is_file()}

    before = snapshot()
    result = runner.inspect_local_naip_tiles(run_dir, run_spec=spec)
    assert result["segment_error"] is None
    assert result["verified"] == [complete]
    assert result["pending"] == [untouched]
    assert list(result["blocked"]) == [interrupted]
    assert snapshot() == before

    tif.write_bytes(b"changed")
    result = runner.inspect_local_naip_tiles(run_dir, run_spec=spec)
    assert result["verified"] == []
    assert "checksum" in result["blocked"][complete]