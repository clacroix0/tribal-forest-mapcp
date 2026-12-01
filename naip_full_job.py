"""In-memory NAIP job identity and read-only coverage reconciliation."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from naip_batch_runner import inspect_local_naip_tiles, run_local_naip_tiles
from naip_tile_probe import NaipProbeError


def _fingerprint(value):
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


def build_arizona_naip_job(
    *,
    boundary_filename,
    boundary_sha256,
    reviewed_boundary_sha256,
    grid,
    reviewed_grid,
    outputs_root,
    job_name,
    request_groups,
    reviewed_request_groups_sha256,
):
    """Bind already reviewed inputs to one destination, without writing."""
    if boundary_sha256 != reviewed_boundary_sha256:
        raise ValueError("Boundary checksum differs from the reviewed checksum.")
    if grid != reviewed_grid:
        raise ValueError("Grid differs from the reviewed grid.")

    groups = deepcopy(request_groups)
    group_sha = _fingerprint(groups)
    if group_sha != reviewed_request_groups_sha256:
        raise ValueError("Request groups differ from the reviewed fingerprint.")

    root = Path(outputs_root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected an existing, non-symlink outputs root.")
    root = root.resolve(strict=True)
    if not job_name or job_name in {".", ".."} or any(
        c in job_name for c in "/\\:"
    ):
        raise ValueError("Expected a single job directory name.")

    job = {
        "document_type": "mapcp_arizona_naip_full_job_v1",
        "source_id": "az_naip_2023",
        "boundary_filename": boundary_filename,
        "boundary_sha256": boundary_sha256,
        "grid": deepcopy(grid),
        "destination": str(root / job_name),
        "request_groups_sha256": group_sha,
        "request_groups": groups,
    }
    return job, _fingerprint(job)

def _segment_run_spec(destination: Path, group: dict, job_sha256: str) -> dict:
    number = group["segment_number"]
    requests = group["requests"]
    return {
        "execution_mode": "full_boundary_arizona_naip_v1",
        "job_sha256": job_sha256,
        "segment_number": number,
        "tile_ids": [request["tile_id"] for request in requests],
        "requests": requests,
        "destination": str(destination / f"segment_{number:04d}"),
    }

def inspect_arizona_naip_job(job, *, expected_job_sha256):
    """Reconcile every expected request without creating or changing files."""
    if _fingerprint(job) != expected_job_sha256:
        raise ValueError("Job differs from the expected fingerprint.")

    destination = Path(job["destination"])
    if destination.is_symlink() or (
        destination.exists() and not destination.is_dir()
    ):
        raise ValueError("Invalid job destination.")
    if destination.parent.is_symlink() or not destination.parent.is_dir():
        raise ValueError("Job destination parent is no longer available.")

    fresh = not destination.exists()
    counts = {"verified": 0, "pending": 0, "blocked": 0}
    blocked_windows = []

    for group in job["request_groups"]:
        run_spec = _segment_run_spec(destination, group, expected_job_sha256)
        number = run_spec["segment_number"]
        segment_dir = Path(run_spec["destination"])
        requests = run_spec["requests"]
        tile_ids = run_spec["tile_ids"]

        if fresh:
            counts["pending"] += len(tile_ids)
            continue

        status = inspect_local_naip_tiles(segment_dir, run_spec=run_spec)
        for key in counts:
            counts[key] += len(status[key])
        for request in requests:
            tile_id = request["tile_id"]
            if tile_id in status["blocked"]:
                blocked_windows.append({
                    "segment_number": number,
                    "tile_id": tile_id,
                    "bounds_wsen": request["delivery_window"]["bounds_wsen"],
                    "reason": status["blocked"][tile_id],
                })

    return {
        "job_sha256": expected_job_sha256,
        "segment_count": len(job["request_groups"]),
        **counts,
        "blocked_windows": blocked_windows,
    }

def _write_arizona_naip_segments(
    job, *, expected_job_sha256, segment_numbers, prepare_tile
):
    """Publish an explicit consecutive segment range under one job lock."""
    job = deepcopy(job)
    if _fingerprint(job) != expected_job_sha256:
        raise NaipProbeError("Job differs from the expected fingerprint.")

    groups = job["request_groups"]
    if (
        not isinstance(segment_numbers, (list, tuple))
        or not segment_numbers
        or any(
            type(n) is not int or not 1 <= n <= len(groups)
            for n in segment_numbers
        )
    ):
        raise NaipProbeError("Expected an explicit, nonempty segment range.")

    numbers = tuple(segment_numbers)
    if numbers != tuple(range(numbers[0], numbers[-1] + 1)):
        raise NaipProbeError("Segment range must be consecutive and ascending.")

    destination = Path(job["destination"])
    parent = destination.parent
    if not destination.is_absolute() or parent.is_symlink() or not parent.is_dir():
        raise NaipProbeError("Expected an absolute job path under an existing root.")

    specs = []
    for number in numbers:
        group = groups[number - 1]
        if group["segment_number"] != number:
            raise NaipProbeError("Unknown segment number.")

        spec = _segment_run_spec(destination, group, expected_job_sha256)
        requests = spec["requests"]
        tile_ids = spec["tile_ids"]
        if (
            not 1 <= len(requests) <= 4
            or group["request_count"] != len(requests)
            or len(set(tile_ids)) != len(tile_ids)
        ):
            raise NaipProbeError("Invalid segment request count or duplicate tile ID.")

        total_bytes = 0
        for request in requests:
            window = request["request_window"]
            row, col = window["row_off"], window["col_off"]
            width, height = window["width_px"], window["height_px"]
            if (
                any(type(n) is not int for n in (row, col, width, height))
                or row < 0
                or col < 0
                or not 1 <= width <= 2048
                or not 1 <= height <= 1024
                or request["tile_id"] != f"r{row}_c{col}"
                or type(request["expected_uncompressed_pixel_bytes"]) is not int
                or request["expected_uncompressed_pixel_bytes"] != width * height * 4
            ):
                raise NaipProbeError("Invalid segment window or pixel byte count.")
            total_bytes += width * height * 4

        if (
            total_bytes != group["requested_pixel_bytes"]
            or total_bytes > 32 * 1024**2
        ):
            raise NaipProbeError("Segment exceeds its reviewed pixel byte limit.")

        specs.append(spec)
    
    # Lock beside the job so a fresh job can be locked before it is created.
    lock = parent / f".{destination.name}.writer.lock"
    try:
        lock_stream = lock.open("x", encoding="utf-8")
    except FileExistsError as exc:
        raise NaipProbeError("Job writer lock exists; stop for review.") from exc

    try:
        with lock_stream:
            lock_stream.write(f"{expected_job_sha256}\n")

        status = inspect_arizona_naip_job(
            job, expected_job_sha256=expected_job_sha256
        )
        if status["blocked"]:
            first = status["blocked_windows"][0]
            raise NaipProbeError(
                f"Job has {status['blocked']} blocked windows; "
                f"first is {first['tile_id']}: {first['reason']}"
            )

        destination.mkdir(exist_ok=True)
        results = []

        for spec in specs:
            segment_dir = Path(spec["destination"])
            segment_dir.mkdir(exist_ok=True)
            by_id = dict(zip(spec["tile_ids"], spec["requests"], strict=True))

            def prepare_unfinished(tile_id):
                marker = destination / f".{segment_dir.name}.{tile_id}.attempt"
                try:
                    with marker.open("x", encoding="utf-8") as stream:
                        stream.write(f"{expected_job_sha256} {tile_id}\n")
                except FileExistsError as exc:
                    raise NaipProbeError(
                        f"Attempt already recorded for {tile_id}; stop for review."
                    ) from exc

                tile = prepare_tile(deepcopy(by_id[tile_id]))
                missing = tile.interior_nodata_pixels
                if type(missing) is not int or missing != 0:
                    raise NaipProbeError(
                        f"{tile_id}: expected zero interior NoData pixels."
                    )
                return tile

            result = run_local_naip_tiles(
                segment_dir, run_spec=spec, prepare_tile=prepare_unfinished
            )
            results.append({"segment_number": spec["segment_number"], **result})

        return results
    finally:
        lock.unlink()


def _write_arizona_naip_segment(
    job, *, expected_job_sha256, segment_number, prepare_tile
):
    """Publish one segment using the same controller and receipt contract."""
    result = _write_arizona_naip_segments(
        job,
        expected_job_sha256=expected_job_sha256,
        segment_numbers=(segment_number,),
        prepare_tile=prepare_tile,
    )[0]
    return {key: value for key, value in result.items() if key != "segment_number"}