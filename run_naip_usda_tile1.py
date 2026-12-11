"""Attended one-tile USDA NAIP test. Live execution needs typed approval."""

import argparse
import json
from pathlib import Path
import sys

from naip_batch_runner import inspect_local_naip_tiles, run_local_naip_tiles
from naip_export import _load_boundary
from naip_reviewed_plan import load_naip_plan_draft
from naip_tile_probe import NaipProbeError
from naip_usda_https import fetch_usda_chunks
from naip_usda_pilot_policy import ATTEMPT_TIMEOUT_SECONDS
from naip_usda_tile_adapter import prepare_usda_naip_tile
from run_naip_usda_full import review_full_run

APPROVAL_PHRASE = "DOWNLOAD ONE TILE"
ONE_TILE_MAX_BODY_BYTES = 9 * 1024 * 1024
LIVE_POLICY_REFERENCE = (
    "Local attended one-tile test: one request, one attempt, no retry, "
    "9 MiB response cap. USDA service limits have not been independently verified."
)


def fetch_one_tile_body(request, fetch_chunks=fetch_usda_chunks):
    chunks = []
    total = 0
    try:
        for chunk in fetch_chunks(request, timeout_seconds=ATTEMPT_TIMEOUT_SECONDS):
            total += len(chunk)
            if total > ONE_TILE_MAX_BODY_BYTES:
                raise ValueError("Response exceeds the 9 MiB one-tile cap.")
            chunks.append(chunk)
    except TimeoutError:
        raise RuntimeError("USDA attempt timed out; no retry.") from None
    if not chunks:
        raise ValueError("USDA response was empty.")
    return b"".join(chunks)


def run_one_tile(destination, *, request, grid, projected_boundary,
                 draft_sha256, fetch_body):
    """Fetch, QC, and write exactly one tile into a new destination."""
    tile_id = request["tile_id"]
    run_spec = {
        "execution_mode": "attended_usda_single_tile_test",
        "draft_sha256": draft_sha256,
        "tile_ids": [tile_id],
        "max_response_bytes": ONE_TILE_MAX_BODY_BYTES,
        "requests": [request],
    }

    def prepare_tile(requested_id):
        if requested_id != tile_id:
            raise RuntimeError("Unexpected tile requested.")
        return prepare_usda_naip_tile(
            request,
            grid=grid,
            projected_boundary=projected_boundary,
            body=fetch_body(request),
            max_body_bytes=ONE_TILE_MAX_BODY_BYTES,
            reject_blank_visible=True,
        )

    destination.mkdir(exist_ok=False)
    run_local_naip_tiles(destination, run_spec=run_spec, prepare_tile=prepare_tile)
    inspection = inspect_local_naip_tiles(destination, run_spec=run_spec)
    if inspection["verified"] != [tile_id] or inspection["pending"] or inspection["blocked"]:
        raise RuntimeError("The test tile did not verify.")
    return {
        "status": "tile_written_and_verified_locally",
        "tile_id": tile_id,
        "destination": str(destination),
        "full_boundary_coverage_verified": False,
    }


def _prepare(root, plan_id, sha256, tile_id):
    review = review_full_run(root, plan_id, sha256)
    draft = load_naip_plan_draft(
        root / "naip_review_drafts", plan_id, expected_sha256=sha256
    )
    requests = [r for g in draft["request_groups"] for r in g["requests"]]
    request = next(
        (r for r in requests if r["tile_id"] == (tile_id or requests[0]["tile_id"])),
        None,
    )
    if request is None:
        raise ValueError("Tile ID is not in the saved plan.")
    destination = root / f"{draft['destination_id']}_tile1_{request['tile_id']}"
    if destination.exists() or destination.is_symlink() or destination.is_junction():
        raise ValueError("Test destination already exists.")
    boundary, boundary_sha256 = _load_boundary(root, draft["boundary_filename"])
    if boundary_sha256 != draft["boundary_sha256"]:
        raise ValueError("Current boundary does not match the saved draft.")
    window = request["request_window"]
    binding = {
        "plan_id": plan_id,
        "sha256": sha256,
        "boundary_sha256": boundary_sha256,
        "tile_id": request["tile_id"],
        "request_window_px": [window["width_px"], window["height_px"]],
        "destination": str(destination),
        "max_requests": 1,
        "max_attempts": 1,
        "retry_on": "none",
        "attempt_timeout_seconds": ATTEMPT_TIMEOUT_SECONDS,
        "max_response_bytes": ONE_TILE_MAX_BODY_BYTES,
        "live_policy_reference": LIVE_POLICY_REFERENCE,
        "plan_blockers_still_shown": review["preflight_blockers"],
    }
    return binding, draft, request, boundary, destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--tile-id")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent / "outputs"
    claimed = None
    try:
        binding, *_ = _prepare(root, args.plan_id, args.sha256, args.tile_id)
        print(json.dumps(binding, indent=2))
        if not sys.stdin.isatty():
            raise ValueError("Live approval requires an interactive console.")
        try:
            answer = input(f"Type {APPROVAL_PHRASE} to send one request, or Enter to cancel: ")
        except EOFError:
            answer = ""
        if answer != APPROVAL_PHRASE:
            print("Cancelled. No destination created and no USDA request sent.")
            return 0

        current, draft, request, boundary, destination = _prepare(
            root, args.plan_id, args.sha256, args.tile_id
        )
        if current != binding:
            raise ValueError("Reviewed inputs changed; start a new review.")

        claimed = destination
        result = run_one_tile(
            destination,
            request=request,
            grid=draft["grid"],
            projected_boundary=boundary.to_crs("EPSG:5070").iloc[0],
            draft_sha256=args.sha256,
            fetch_body=fetch_one_tile_body,
        )
    except (Exception, KeyboardInterrupt) as exc:
        detail = str(exc) if isinstance(exc, (NaipProbeError, ValueError)) else None
        print(json.dumps({
            "status": "incomplete" if claimed else "not_started",
            "error_type": type(exc).__name__,
            "detail": detail,
            "destination": str(claimed) if claimed else None,
        }), file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())