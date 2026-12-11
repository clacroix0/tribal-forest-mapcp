"""Read-only verification of downloaded tiles for NAIP mosaic review."""

from naip_batch_runner import inspect_local_naip_tiles


def verify_mosaic_tiles(run_dir, *, draft, draft_sha256):
    """Verify every planned segment without fetching or writing tiles."""
    if run_dir.is_symlink() or run_dir.is_junction() or not run_dir.is_dir():
        raise ValueError("Expected a regular local NAIP run directory.")

    verified_count = 0
    for group in draft["request_groups"]:
        number = group["segment_number"]
        requests = group["requests"]
        tile_ids = [request["tile_id"] for request in requests]
        segment_dir = run_dir / f"segment_{number:04d}"

        if (
            segment_dir.is_symlink()
            or segment_dir.is_junction()
            or not segment_dir.is_dir()
        ):
            raise ValueError(f"Segment {number}: missing or redirected directory.")

        run_spec = {
            "execution_mode": "attended_usda_full_run",
            "draft_sha256": draft_sha256,
            "segment_number": number,
            "tile_ids": tile_ids,
            "requests": requests,
        }
        inspection = inspect_local_naip_tiles(segment_dir, run_spec=run_spec)
        if (
            inspection["verified"] != tile_ids
            or inspection["pending"]
            or inspection["blocked"]
        ):
            raise ValueError(f"Segment {number}: not all planned tiles verified.")

        verified_count += len(tile_ids)

    if not verified_count:
        raise ValueError("The saved plan contains no tiles to verify.")

    return verified_count