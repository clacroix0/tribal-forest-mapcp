"""Internal guarded Arizona NAIP batch adapter for fake-transport tests."""

from pathlib import Path
from time import monotonic, sleep

from rasterio.crs import CRS
from naip_tile_probe_http import fetch_naip_probe_tile
from naip_batch_dry_executor import (
    _preflight_arizona_batch,
    _run_guarded_arizona_batch,
)
from naip_export import _load_boundary
from naip_tile_probe import (
    NaipProbeError,
    _clip_delivery_window,
    _grid_transform,
    _read_tile,
    _window_slices,
)
from naip_tile_probe_executor import MAX_BODY_BYTES_PER_TILE


def check_arizona_batch_transport(
    run_dir: Path,
    *,
    test_root: Path,
    boundary_root: Path,
    reviewed_draft: dict,
    expected_draft_sha256: str,
    fake_fetch,
    clock=monotonic,
    wait=sleep,
) -> dict:
    """Decode synthetic responses and publish only to the reviewed test directory."""
    return _run_arizona_batch_transport(
        run_dir,
        root_dir=test_root,
        boundary_root=boundary_root,
        reviewed_draft=reviewed_draft,
        expected_draft_sha256=expected_draft_sha256,
        fetch=fake_fetch,
        execution_mode="synthetic_transport",
        clock=clock,
        wait=wait,
    )

def _run_arizona_batch_transport(
    run_dir: Path,
    *,
    root_dir: Path,
    boundary_root: Path,
    reviewed_draft: dict,
    expected_draft_sha256: str,
    fetch,
    execution_mode: str,
    clock,
    wait,
    live_min_start_interval: float | None = None,
) -> dict:

    from copy import deepcopy

    draft = deepcopy(reviewed_draft)
    live = execution_mode == "live_arizona_pilot_v1"
    root, destination, requests, by_id = _preflight_arizona_batch(
        run_dir,
        test_root=root_dir,
        reviewed_draft=draft,
        expected_draft_sha256=expected_draft_sha256,
        require_fresh_destination=live,
    )

    filename = draft.get("boundary_filename")
    if (
        not isinstance(filename, str)
        or filename in ("", ".", "..")
        or Path(filename).name != filename
        or "/" in filename
        or "\\" in filename
    ):
        raise NaipProbeError("Expected a boundary filename, not a path.")

    boundary, actual_sha256 = _load_boundary(Path(boundary_root), filename)
    if actual_sha256 != draft.get("boundary_sha256"):
        raise NaipProbeError("Boundary fingerprint differs from the reviewed draft.")

    grid = draft["grid"]
    crs = CRS.from_epsg(3857)
    if CRS.from_user_input(grid["output_crs"]) != crs:
        raise NaipProbeError("Expected the reviewed Arizona EPSG:3857 grid.")

    base = _grid_transform(grid)
    projected_boundary = boundary.to_crs(crs).iloc[0]

    def prepare_response(request):
        return _prepare_arizona_naip_response(
            request,
            fetch=fetch,
            base=base,
            crs=crs,
            projected_boundary=projected_boundary,
        )

    return _run_guarded_arizona_batch(
        root,
        destination,
        requests,
        by_id,
        expected_draft_sha256=expected_draft_sha256,
        execution_mode=execution_mode,
        prepare_response=prepare_response,
        clock=clock,
        wait=wait,
        live_min_start_interval=live_min_start_interval,
        live_response_limit=MAX_BODY_BYTES_PER_TILE if live else None,
    )

def _run_live_arizona_naip_pilot(
    run_dir: Path,
    *,
    scratch_root: Path,
    boundary_root: Path,
    reviewed_draft: dict,
    expected_draft_sha256: str,
    min_start_interval_seconds: float,
    clock=monotonic,
    wait=sleep,
) -> dict:
    """One supervised invocation. Caller must independently authorize all effects."""
    return _run_arizona_batch_transport(
        run_dir,
        root_dir=scratch_root,
        boundary_root=boundary_root,
        reviewed_draft=reviewed_draft,
        expected_draft_sha256=expected_draft_sha256,
        fetch=fetch_naip_probe_tile,
        execution_mode="live_arizona_pilot_v1",
        clock=clock,
        wait=wait,
        live_min_start_interval=min_start_interval_seconds,
    )

def _prepare_arizona_naip_response(
    request, *, fetch, base, crs, projected_boundary
):
    tile_id = request["tile_id"]
    window = request["request_window"]
    delivery = request["delivery_window"]
    rows, cols = _window_slices(delivery, window)

    body = fetch(
        request["url"], dict(request["query"]), MAX_BODY_BYTES_PER_TILE
    )
    if not isinstance(body, bytes) or not 0 < len(body) <= MAX_BODY_BYTES_PER_TILE:
        raise NaipProbeError(f"{tile_id}: invalid NAIP response body.")

    pixels, source_valid = _read_tile(
        body,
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
        rows=rows,
        cols=cols,
        window=delivery,
        base=base,
        crs=crs,
        projected_boundary=projected_boundary,
    )

def _run_arizona_full_job_transport(
    job,
    *,
    expected_job_sha256,
    segment_numbers,
    boundary_root,
    min_start_interval_seconds,
    fetch,
    clock,
    wait,
):
    """Prepare full-job tiles with one pacing clock across segments.

    Transport is injected. This internal adapter does not authorize network
    requests or production writes.
    """
    from copy import deepcopy
    import math

    from naip_full_job import _fingerprint, _write_arizona_naip_segments

    job = deepcopy(job)
    if _fingerprint(job) != expected_job_sha256:
        raise NaipProbeError("Job differs from the expected fingerprint.")
    if (
        job.get("document_type") != "mapcp_arizona_naip_full_job_v1"
        or job.get("source_id") != "az_naip_2023"
    ):
        raise NaipProbeError("Expected an Arizona NAIP full job.")
    if (
        type(min_start_interval_seconds) not in (int, float)
        or not math.isfinite(min_start_interval_seconds)
        or min_start_interval_seconds <= 0
    ):
        raise NaipProbeError("Expected a positive, finite request interval.")

    filename = job.get("boundary_filename")
    if (
        not isinstance(filename, str)
        or not filename.endswith(".geojson")
        or any(c in filename for c in "/\\:")
    ):
        raise NaipProbeError("Expected a boundary filename, not a path.")

    boundary, actual_sha = _load_boundary(Path(boundary_root), filename)
    if actual_sha != job["boundary_sha256"]:
        raise NaipProbeError("Boundary fingerprint differs from the reviewed job.")

    grid = job["grid"]
    crs = CRS.from_epsg(3857)
    if CRS.from_user_input(grid["output_crs"]) != crs:
        raise NaipProbeError("Expected the reviewed Arizona EPSG:3857 grid.")
    
    base = _grid_transform(grid)
    projected_boundary = boundary.to_crs(crs).iloc[0]

    last_started = None

    def paced_fetch(url, query, max_body_bytes):
        nonlocal last_started
        if last_started is not None:
            earliest = last_started + min_start_interval_seconds
            remaining = earliest - clock()
            if remaining > 0:
                wait(remaining)
            if clock() < earliest:
                raise NaipProbeError(
                    "Pacing wait ended before the next request was allowed."
                )
        last_started = clock()
        return fetch(url, query, max_body_bytes)

    def prepare(request):
        return _prepare_arizona_naip_response(
            request,
            fetch=paced_fetch,
            base=base,
            crs=crs,
            projected_boundary=projected_boundary,
        )

    return _write_arizona_naip_segments(
        job,
        expected_job_sha256=expected_job_sha256,
        segment_numbers=segment_numbers,
        prepare_tile=prepare,
    )