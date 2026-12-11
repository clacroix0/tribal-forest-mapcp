"""Offline integration harness for one saved USDA NAIP segment."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from naip_batch_runner import inspect_local_naip_tiles, run_local_naip_tiles
from naip_export import _load_boundary
from naip_reviewed_plan import load_naip_plan_draft
from naip_tile_probe import _grid_transform, _window_slices
from naip_usda_preflight import _validate_workload
from naip_usda_tile_adapter import _check_window_offsets, prepare_usda_naip_tile
from contextlib import nullcontext


def exercise_saved_usda_segment(
    outputs_root, plan_id, expected_sha256, *,
    segment_number, fake_fetch, claimed_run_dir=None,
):
    """Run one saved segment in temporary storage using test response bytes only."""
    root = Path(outputs_root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected an existing, non-symlink outputs directory.")

    draft = load_naip_plan_draft(
        root / "naip_review_drafts", plan_id, expected_sha256=expected_sha256
    )
    boundary, actual_sha = _load_boundary(root, draft["boundary_filename"])
    if actual_sha != draft["boundary_sha256"]:
        raise ValueError("Boundary fingerprint differs from the saved draft.")

    _validate_workload(draft)
    grid = draft["grid"]
    groups = draft["request_groups"]
    if type(segment_number) is not int or not 1 <= segment_number <= len(groups):
        raise ValueError("Segment number is outside the saved draft.")

    # Validate all saved offsets before invoking the fake downloader even once.
    base = _grid_transform(grid)
    for group in groups:
        for request in group["requests"]:
            window = request["request_window"]
            delivery = request["delivery_window"]
            _check_window_offsets(window, grid, base)
            _check_window_offsets(delivery, grid, base)
            _window_slices(delivery, window)

    projected_boundary = boundary.to_crs("EPSG:5070").iloc[0]
    requests = groups[segment_number - 1]["requests"]
    by_id = {request["tile_id"]: request for request in requests}
    spec = {
        "execution_mode": "offline_usda_segment_smoke",
        "draft_sha256": expected_sha256,
        "segment_number": segment_number,
        "tile_ids": list(by_id),
        "requests": requests,
    }

    def prepare_tile(tile_id):
        request = by_id[tile_id]
        body = fake_fetch(deepcopy(request))
        return prepare_usda_naip_tile(
            request,
            grid=grid,
            projected_boundary=projected_boundary,
            body=body,
            max_body_bytes=64 * 1024**2,  # Test-body cap, not a USDA limit.
        )

    if claimed_run_dir is None:
        run_context = TemporaryDirectory()
    else:
        claimed = Path(claimed_run_dir)
        if (
            claimed != root / draft["destination_id"]
            or claimed.is_symlink()
            or claimed.is_junction()
            or not claimed.is_dir()
            or any(claimed.iterdir())
        ):
            raise ValueError("Expected the empty, claimed destination for this draft.")
        run_context = nullcontext(claimed)

    with run_context as temp:
        run_dir = Path(temp)
        result = run_local_naip_tiles(run_dir, run_spec=spec, prepare_tile=prepare_tile)
        inspection = inspect_local_naip_tiles(run_dir, run_spec=spec)
        if (
            inspection["verified"] != spec["tile_ids"]
            or inspection["pending"]
            or inspection["blocked"]
        ):
            raise RuntimeError(f"Offline segment did not verify: {inspection}")
        return {"result": result, "inspection": inspection}