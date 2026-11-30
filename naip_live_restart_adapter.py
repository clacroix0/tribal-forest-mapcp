"""Internal adapter for a supervised two-tile Arizona NAIP restart check."""

from pathlib import Path

from rasterio.crs import CRS

from naip_batch_runner import run_local_naip_tiles
from naip_export import SOURCES, _load_boundary
from naip_tile_probe import (
    NaipProbeError,
    _clip_delivery_window,
    _grid_transform,
    _read_tile,
    _window_slices,
)
from naip_tile_probe_executor import (
    MAX_BODY_BYTES_PER_TILE,
    MAX_DECODED_BYTES_PER_TILE,
)
from naip_tile_probe_http import fetch_naip_probe_tile


class _PhaseOneComplete(Exception):
    """Stop before preparing the second tile."""


def run_arizona_restart_check(
    *,
    boundary_root: Path,
    scratch_root: Path,
    run_dir: Path,
    reviewed_draft: dict,
    phase: int,
    fetch_tile=fetch_naip_probe_tile,
) -> dict:
    """Run one supervised phase. The draft and paths must be reviewed first.

    This module does not grant authorization or create the run directory.
    Only a trusted, internally generated draft may be passed here.
    """
    if type(phase) is not int or phase not in (1, 2):
        raise NaipProbeError("Expected phase 1 or 2.")

    if (
        reviewed_draft.get("document_type")
        != "mapcp_naip_tile_pair_download_draft_v1"
        or reviewed_draft.get("source_id") != "az_naip_2023"
        or reviewed_draft.get("expected_band_count") != 4
        or reviewed_draft.get("expected_pixel_type") != "U8"
    ):
        raise NaipProbeError("Expected a reviewed Arizona four-band U8 draft.")

    scratch_root = Path(scratch_root)
    run_dir = Path(run_dir)
    if scratch_root.is_symlink() or run_dir.is_symlink():
        raise NaipProbeError("Scratch and run directories cannot be symlinks.")
    scratch_root = scratch_root.resolve(strict=True)
    run_dir = run_dir.resolve(strict=True)
    if not run_dir.is_dir() or run_dir.parent != scratch_root:
        raise NaipProbeError("Expected a run directory directly under scratch.")

    filename = reviewed_draft["boundary_filename"]
    if Path(filename).name != filename:
        raise NaipProbeError("Expected a boundary filename, not a path.")
    boundary, boundary_sha = _load_boundary(Path(boundary_root), filename)
    if boundary_sha != reviewed_draft["boundary_sha256"]:
        raise NaipProbeError("Boundary fingerprint differs from the reviewed draft.")

    grid = reviewed_draft["grid"]
    crs = CRS.from_user_input(grid["output_crs"])
    if crs != CRS.from_epsg(3857):
        raise NaipProbeError("Expected the reviewed Arizona EPSG:3857 grid.")
    base = _grid_transform(grid)
    projected_boundary = boundary.to_crs(crs).iloc[0]

    endpoint = SOURCES["az_naip_2023"][0].rstrip("/") + "/exportImage"
    requests = reviewed_draft["requests"]
    if [item["side"] for item in requests] != ["left", "right"]:
        raise NaipProbeError("Expected one left and one right request.")

    prepared = {}
    for item in requests:
        request = item["request_window"]
        delivery = item["delivery_window"]
        if request != delivery:
            raise NaipProbeError(
                "Restart check requires identical request and delivery windows."
            )
        width, height = request["width_px"], request["height_px"]
        if (
            type(width) is not int
            or type(height) is not int
            or not 1 <= width <= 15000
            or not 1 <= height <= 4100
            or width * height * 4 > MAX_DECODED_BYTES_PER_TILE
            or item["expected_uncompressed_pixel_bytes"] != width * height * 4
            or item["method"] != "GET"
            or item["url"] != endpoint
            or item["query"].get("size") != f"{width},{height}"
        ):
            raise NaipProbeError("Request differs from the supported Arizona limits.")

        rows, cols = _window_slices(delivery, request)
        tile_id = f"r{delivery['row_off']}_c{delivery['col_off']}"
        if tile_id in prepared:
            raise NaipProbeError("Duplicate delivery tile.")
        prepared[tile_id] = (item, rows, cols)

    first, second = prepared
    run_spec = {
        "source_id": "az_naip_2023",
        "boundary_filename": filename,
        "boundary_sha256": boundary_sha,
        "grid": grid,
        "band_count": 4,
        "pixel_type": "U8",
        "tile_ids": [first, second],
        "requests": requests,
        "destination": str(run_dir),
    }

    def prepare_tile(tile_id):
        if phase == 1 and tile_id == second:
            raise _PhaseOneComplete
        if phase == 2 and tile_id != second:
            raise NaipProbeError("Phase 2 requires a verified first tile.")

        # Reserve the one permitted attempt for this phase before the GET.
        # Keep the marker outside run_dir; the runner rejects unexpected files there.
        marker = scratch_root / f".{run_dir.name}.phase{phase}.attempt"
        try:
            with marker.open("x", encoding="utf-8") as stream:
                stream.write(f"{tile_id}\n")
        except FileExistsError as exc:
            raise NaipProbeError(
                f"Phase {phase} already attempted; do not retry without review."
            ) from exc

        item, rows, cols = prepared[tile_id]
        body = fetch_tile(endpoint, dict(item["query"]), MAX_BODY_BYTES_PER_TILE)
        if not isinstance(body, bytes) or not 0 < len(body) <= MAX_BODY_BYTES_PER_TILE:
            raise NaipProbeError("Invalid NAIP response body.")

        pixels, source_valid = _read_tile(
            body,
            side=tile_id,
            window=item["request_window"],
            base=base,
            crs=crs,
            bands=4,
            dtype="uint8",
        )
        return _clip_delivery_window(
            side=tile_id,
            pixels=pixels,
            source_valid=source_valid,
            rows=rows,
            cols=cols,
            window=item["delivery_window"],
            base=base,
            crs=crs,
            projected_boundary=projected_boundary,
        )

    try:
        return run_local_naip_tiles(
            run_dir, run_spec=run_spec, prepare_tile=prepare_tile
        )
    except _PhaseOneComplete:
        return {
            "status": "paused_after_first_verified_tile",
            "completed_tile_id": first,
            "next_tile_id": second,
        }