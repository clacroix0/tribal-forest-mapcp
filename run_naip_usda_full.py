"""Read-only USDA NAIP full-run review and offline-tested segment execution core."""

import argparse
import json
from pathlib import Path
import sys

from naip_batch_runner import inspect_local_naip_tiles, run_local_naip_tiles
from naip_export import _load_boundary
from naip_reviewed_plan import load_naip_plan_draft
from naip_tile_probe import NaipProbeError
from naip_usda_preflight import preflight_usda_naip


def run_verified_segments(run_dir, *, draft, draft_sha256, prepare_request):
    """Run validated segments in order in a newly claimed empty directory.

    prepare_request(request) must reject unusable imagery before returning
    the prepared tile. This function does not authorize or start a live run
    on its own.
    """
    if (
        run_dir.is_symlink()
        or run_dir.is_junction()
        or not run_dir.is_dir()
        or any(run_dir.iterdir())
    ):
        raise ValueError("Expected a newly claimed, empty run directory.")

    verified_count = 0

    for group in draft["request_groups"]:
        number = group["segment_number"]
        requests = group["requests"]
        by_id = {request["tile_id"]: request for request in requests}
        run_spec = {
            "execution_mode": "attended_usda_full_run",
            "draft_sha256": draft_sha256,
            "segment_number": number,
            "tile_ids": list(by_id),
            "requests": requests,
        }
        segment_dir = run_dir / f"segment_{number:04d}"
        segment_dir.mkdir(exist_ok=False)

        # If the batch writer catches a preparation error and tries to
        # continue, refuse every subsequent fetch in this segment.
        failed_tile = None

        def prepare_tile(tile_id):
            nonlocal failed_tile
            if failed_tile is not None:
                raise RuntimeError(f"Stopped after tile {failed_tile} failed.")

            try:
                return prepare_request(by_id[tile_id])
            except NaipProbeError:
                failed_tile = tile_id
                raise
            except Exception:
                failed_tile = tile_id
                raise RuntimeError(
                    f"Segment {number}: tile {tile_id} failed preparation or imagery QC."
                ) from None

        run_local_naip_tiles(
            segment_dir, run_spec=run_spec, prepare_tile=prepare_tile
        )
        if failed_tile is not None:
            raise RuntimeError(f"Segment {number}: stopped at tile {failed_tile}.")

        inspection = inspect_local_naip_tiles(segment_dir, run_spec=run_spec)
        if (
            inspection["verified"] != run_spec["tile_ids"]
            or inspection["pending"]
            or inspection["blocked"]
        ):
            raise RuntimeError(f"Segment {number}: not all planned tiles verified.")

        verified_count += len(inspection["verified"])

    return {
        "status": "all_planned_tiles_verified",
        "verified_tile_count": verified_count,
        "full_boundary_coverage_verified": False,
    }

def review_full_run(root, plan_id, draft_sha256):
    """Describe a proposed full run without authorizing or starting it."""
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise ValueError("Expected an existing outputs directory, not a link or junction.")

    report = preflight_usda_naip(root, plan_id, draft_sha256)
    if report["workload"] is None:
        raise ValueError(f"Preflight could not build a workload: {report['blockers']}")

    draft = load_naip_plan_draft(
        root / "naip_review_drafts", plan_id, expected_sha256=draft_sha256
    )
    destination_id = report["proposed_destination_id"]
    if destination_id != draft["destination_id"]:
        raise ValueError("Proposed destination does not match the saved draft.")

    destination = root / f"{destination_id}_full_run1"
    if destination.parent != root:
        raise ValueError("Proposed full-run destination is not directly under outputs.")
    if destination.exists() or destination.is_symlink() or destination.is_junction():
        raise ValueError("Proposed full-run destination already exists; nothing was changed.")

    _, boundary_sha256 = _load_boundary(root, draft["boundary_filename"])
    if boundary_sha256 != draft["boundary_sha256"]:
        raise ValueError("Current boundary does not match the saved draft.")

    groups = draft["request_groups"]
    return {
        "status": "review_only",
        "plan_id": plan_id,
        "draft_sha256": draft_sha256,
        "boundary_sha256": boundary_sha256,
        "segment_count": len(groups),
        "tile_count": sum(len(group["requests"]) for group in groups),
        "proposed_full_run_destination": str(destination),
        "preflight_workload": report["workload"],
        "preflight_blockers": report["blockers"],
        "execution_authorized": False,
        "full_boundary_coverage_verified": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-only", action="store_true", required=True)
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent / "outputs"

    try:
        review = review_full_run(root, args.plan_id, args.sha256)
    except (ValueError, OSError, NaipProbeError) as exc:
        print(f"Review blocked: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(review, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())