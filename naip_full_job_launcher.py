"""Local preflight and supervised execution for a reviewed NAIP job."""

from math import isfinite
from pathlib import Path
from time import monotonic, sleep

from naip_batch_transport_adapter import _run_arizona_full_job_transport
from naip_full_job import _fingerprint, inspect_arizona_naip_job
from naip_tile_probe import NaipProbeError
from naip_tile_probe_http import fetch_naip_probe_tile


def launch_arizona_naip_job(
    job,
    *,
    expected_job_sha256,
    outputs_root,
    execute=False,
    first_segment=None,
    last_segment=None,
    max_attempts=None,
    min_start_interval_seconds=None,
    fetch=fetch_naip_probe_tile,
    clock=monotonic,
    wait=sleep,
):
    """Default to read-only inspection. Execute only after separate approval."""
    if _fingerprint(job) != expected_job_sha256:
        raise NaipProbeError("Job differs from the expected fingerprint.")

    root = Path(outputs_root)
    if root.is_symlink() or not root.is_dir():
        raise NaipProbeError("Expected an existing, non-symlink outputs root.")
    root = root.resolve(strict=True)
    destination = Path(job["destination"])
    if destination.parent != root or destination.is_symlink():
        raise NaipProbeError("Expected a job directory directly under outputs.")

    if not execute:
        return inspect_arizona_naip_job(
            job, expected_job_sha256=expected_job_sha256
        )

    groups = job["request_groups"]
    if (
        type(first_segment) is not int
        or type(last_segment) is not int
        or not 1 <= first_segment <= last_segment <= len(groups)
    ):
        raise NaipProbeError("Expected an explicit, valid segment range.")
    if type(max_attempts) is not int or max_attempts < 1:
        raise NaipProbeError("Expected a positive HTTP attempt budget.")
    if (
        type(min_start_interval_seconds) not in (int, float)
        or not isfinite(min_start_interval_seconds)
        or min_start_interval_seconds <= 0
    ):
        raise NaipProbeError("Expected a positive, finite request interval.")

    planned = sum(
        len(group["requests"]) for group in groups[first_segment - 1:last_segment]
    )
    if planned > max_attempts:
        raise NaipProbeError("Segment range exceeds the HTTP attempt budget.")

    attempts = 0

    def bounded_fetch(url, query, max_body_bytes):
        nonlocal attempts
        if attempts >= max_attempts:
            raise NaipProbeError("HTTP attempt budget exhausted.")
        attempts += 1
        return fetch(url, query, max_body_bytes)

    return _run_arizona_full_job_transport(
        job,
        expected_job_sha256=expected_job_sha256,
        segment_numbers=tuple(range(first_segment, last_segment + 1)),
        boundary_root=root,
        min_start_interval_seconds=min_start_interval_seconds,
        fetch=bounded_fetch,
        clock=clock,
        wait=wait,
    )