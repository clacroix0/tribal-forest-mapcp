"""Offline integration harness for a bounded Arizona NAIP batch draft."""

from hashlib import sha256
import json
import math
from pathlib import Path

from naip_batch_runner import run_local_naip_tiles
from naip_export import SOURCES
from naip_tile_probe import NaipProbeError
from time import monotonic, sleep

_MAX_TEST_REQUESTS = 4
_MAX_TEST_PIXEL_BYTES = 32 * 1024**2


def _preflight_arizona_batch(
    run_dir: Path,
    *,
    test_root: Path,
    reviewed_draft: dict,
    expected_draft_sha256: str,
    require_fresh_destination: bool = False,
) -> tuple[Path, Path, list[dict], dict[str, dict]]:
    """Validate the reviewed draft and destination without writing files."""
    try:
        encoded = json.dumps(
            reviewed_draft, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise NaipProbeError("Draft is not valid canonical JSON.") from exc

    if sha256(encoded).hexdigest() != expected_draft_sha256:
        raise NaipProbeError("Draft fingerprint differs from the review reference.")
    draft = json.loads(encoded)

    if (
        not isinstance(draft, dict)
        or draft.get("document_type") != "mapcp_arizona_naip_batch_draft_v1"
        or draft.get("source_id") != "az_naip_2023"
        or draft.get("expected_band_count") != 4
        or draft.get("expected_pixel_type") != "U8"
    ):
        raise NaipProbeError("Expected an Arizona four-band U8 batch draft.")

    root, destination = Path(test_root), Path(run_dir)
    if root.is_symlink() or destination.is_symlink():
        raise NaipProbeError("Batch root and run directory cannot be symlinks.")
    if not root.is_dir():
        raise NaipProbeError("Batch root must already exist.")

    root = root.resolve(strict=True)
    if require_fresh_destination:
        if destination.exists():
            raise NaipProbeError("Live pilot requires a fresh run directory.")
        # Resolve the existing parent, not the uncreated destination.
        parent = destination.parent.resolve(strict=True)
        if parent != root or destination.name in {"", ".", ".."}:
            raise NaipProbeError("Live destination must be a direct child of the batch root.")
        destination = parent / destination.name
    else:
        if not destination.is_dir():
            raise NaipProbeError("Test run directory must already exist.")
        destination = destination.resolve(strict=True)

    if destination.parent != root or str(destination) != draft.get("proposed_run_dir"):
        raise NaipProbeError("Batch destination differs from the reviewed destination.")

    requests = draft.get("requests")
    limits = draft.get("limits")
    if (
        not isinstance(requests, list)
        or not isinstance(limits, dict)
        or type(limits.get("max_requests")) is not int
        or not 1 <= limits["max_requests"] <= _MAX_TEST_REQUESTS
        or type(limits.get("max_requested_bytes")) is not int
        or not 1 <= limits["max_requested_bytes"] <= _MAX_TEST_PIXEL_BYTES
        or not 1 <= len(requests) <= limits["max_requests"]
        or draft.get("request_count") != len(requests)
    ):
        raise NaipProbeError("Draft exceeds the offline request limits.")

    endpoint = SOURCES["az_naip_2023"][0].rstrip("/") + "/exportImage"
    by_id = {}
    total = 0
    for request in requests:
        if not isinstance(request, dict):
            raise NaipProbeError("Expected a request object.")
        window = request.get("request_window")
        query = request.get("query")
        if (
            not isinstance(window, dict)
            or not isinstance(query, dict)
            or request.get("delivery_window") != window
            or request.get("method") != "GET"
            or request.get("url") != endpoint
        ):
            raise NaipProbeError("Unsupported offline request.")

        row, col = window.get("row_off"), window.get("col_off")
        width, height = window.get("width_px"), window.get("height_px")
        if (
            any(type(n) is not int for n in (row, col, width, height))
            or row < 0
            or col < 0
            or not 1 <= width <= 2048
            or not 1 <= height <= 1024
        ):
            raise NaipProbeError("Invalid offline request window.")

        tile_id = f"r{row}_c{col}"
        pixel_bytes = width * height * 4
        if (
            request.get("tile_id") != tile_id
            or tile_id in by_id
            or request.get("expected_uncompressed_pixel_bytes") != pixel_bytes
            or query.get("size") != f"{width},{height}"
        ):
            raise NaipProbeError("Offline tile identity or byte count is inconsistent.")
        by_id[tile_id] = request
        total += pixel_bytes

    if total != draft.get("requested_pixel_bytes") or total > limits["max_requested_bytes"]:
        raise NaipProbeError("Draft byte total is inconsistent or over the offline limit.")

    return root, destination, requests, by_id


def run_arizona_batch_dry(
    run_dir: Path,
    *,
    test_root: Path,
    reviewed_draft: dict,
    expected_draft_sha256: str,
    simulate_tile,
    clock=monotonic,
    wait=sleep,
) -> dict:
    """Exercise local publication and reuse with simulated tiles, never live HTTP.

    The caller supplies a test-only callback that returns a decoded, clipped
    MaskedProbeTile for the request. This harness grants no live authorization.
    """
    root, destination, requests, by_id = _preflight_arizona_batch(
        run_dir,
        test_root=test_root,
        reviewed_draft=reviewed_draft,
        expected_draft_sha256=expected_draft_sha256,
    )


    return _run_guarded_arizona_batch(
        root,
        destination,
        requests,
        by_id,
        expected_draft_sha256=expected_draft_sha256,
        execution_mode="offline_simulation",
        prepare_response=simulate_tile,
        clock=clock,
        wait=wait,
    )


def _run_guarded_arizona_batch(
    root: Path,
    destination: Path,
    requests: list[dict],
    by_id: dict[str, dict],
    *,
    expected_draft_sha256: str,
    execution_mode: str,
    prepare_response,
    clock,
    wait,
    live_min_start_interval: float | None = None,
    live_response_limit: int | None = None,
) -> dict:
    """Run an already validated batch with guarded local publication."""

    live = execution_mode == "live_arizona_pilot_v1"
    if live:
        if (
            type(live_min_start_interval) not in (int, float)
            or not math.isfinite(live_min_start_interval)
            or live_min_start_interval <= 0
            or type(live_response_limit) is not int
            or live_response_limit != 24 * 1024**2
            or len(requests) != 4
        ):
            raise NaipProbeError("Invalid live pilot pacing, response cap, or request count.")
        min_start_interval = float(live_min_start_interval)
    else:
        if live_min_start_interval is not None or live_response_limit is not None:
            raise NaipProbeError("Live pilot controls cannot be used in an offline run.")
        min_start_interval = 2.0

    # Keep test markers beside the run directory: the runner rejects
    # unexpected files inside it.
    markers = {
        tile_id: root / f".{destination.name}.{tile_id}.attempt"
        for tile_id in by_id
    }

    for tile_id, marker in markers.items():
        if marker.is_symlink() or (marker.exists() and not marker.is_file()):
            raise NaipProbeError(f"Invalid offline attempt marker for {tile_id}.")
        if marker.exists():
            if live:
                raise NaipProbeError(
                    f"Existing live pilot attempt for {tile_id}; stop for review."
                )
            receipt = destination / f"{tile_id}.complete.json"
            if not receipt.is_file():
                raise NaipProbeError(
                    f"Unresolved offline attempt for {tile_id}; stop for review."
                )
            # The runner verifies the receipt, plan identity, and TIFF hash
            # before calling prepare_tile for any unfinished tile.

    run_spec = {
        # Preserve the historical identity for both offline callers.
        "execution_mode": execution_mode if live else "offline_simulation",
        "draft_sha256": expected_draft_sha256,
        "tile_ids": list(by_id),
        "requests": requests,
        "destination": str(destination),
    }
    if live:
        run_spec.update(
            min_start_interval_seconds=min_start_interval,
            max_response_bytes_per_request=live_response_limit,
        )
        try:
            destination.mkdir(exist_ok=False)
        except FileExistsError as exc:
            raise NaipProbeError(
                "Live pilot requires a fresh run directory."
            ) from exc

    last_started = None

    def prepare_tile(tile_id):
        nonlocal last_started
        request = json.loads(json.dumps(by_id[tile_id], allow_nan=False))

        if last_started is not None:
            remaining = last_started + min_start_interval - clock()
            if remaining > 0:
                wait(remaining)
            if clock() < last_started + min_start_interval:
                raise NaipProbeError("Offline pacing wait ended too early.")

        try:
            with markers[tile_id].open("x", encoding="utf-8") as stream:
                stream.write(f"{expected_draft_sha256} {tile_id}\n")
        except FileExistsError as exc:
            raise NaipProbeError(
                f"Offline attempt already recorded for {tile_id}; stop for review."
            ) from exc

        last_started = clock()
        tile = prepare_response(request)
        missing = tile.interior_nodata_pixels
        if type(missing) is not int or missing < 0:
            raise NaipProbeError(f"Invalid interior NoData count for {tile_id}.")
        if missing:
            raise NaipProbeError(
                f"{tile_id}: {missing} interior NoData pixels; stop for review."
            )
        return tile

    return run_local_naip_tiles(
        destination, run_spec=run_spec, prepare_tile=prepare_tile
    )