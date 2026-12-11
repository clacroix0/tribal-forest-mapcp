import argparse
import json
from pathlib import Path

from pydantic import ValidationError

from naip_export import NaipExportPlanRequest, build_naip_export_plan
from naip_reviewed_plan import save_naip_plan_draft


def prepare_naip_review(outputs_root, plan_root, request):
    result = build_naip_export_plan(
        outputs_root, request, include_full_grid_draft=True
    )
    draft_status = result.get("full_grid_draft_status")
    confirmation_status = result.get("boundary_confirmation", {}).get("status")
    if confirmation_status != "matched" or draft_status != "draft_not_ready":
        return {
            "status": "not_saved",
            "planner_status": result.get("status"),
            "boundary_confirmation_status": confirmation_status,
            "full_grid_draft_status": draft_status,
            "message": (
                "Confirm the current boundary file before preparing a draft."
                if draft_status == "confirmation_required"
                else "The planner did not return a saveable full-grid draft."
            ),
        }

    record = result["full_grid_draft"]
    digest = result["full_grid_draft_sha256"]
    summary = {
        "status": "saved_for_review",
        "full_grid_draft_status": draft_status,
        "plan_id": record["plan_id"],
        "sha256": digest,
        "source_id": record["source_id"],
        "tile_count": result["tile_count"],
        "segment_count": len(record["request_groups"]),
        "readiness_blockers": [
            "This draft has not been approved for execution.",
            "This command does not verify live service readiness or imagery coverage.",
        ],
        "imagery_downloaded": False,
        "coverage_verified": False,
    }
    summary["filename"] = save_naip_plan_draft(
        plan_root, record, expected_sha256=digest
    )
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Save a USDA NAIP full-grid draft for local review. No imagery download."
    )
    parser.add_argument("--boundary-filename", required=True)
    parser.add_argument("--confirmation-id", required=True)
    parser.add_argument("--pixel-size-m", required=True, type=float)
    parser.add_argument("--plan-dir", required=True, type=Path,
                        help="Existing local directory for saved drafts.")
    args = parser.parse_args(argv)

    try:
        if args.plan_dir.is_symlink() or not args.plan_dir.is_dir():
            raise ValueError("--plan-dir must be an existing, non-symlink directory.")
        request = NaipExportPlanRequest(
            boundary_filename=args.boundary_filename,
            confirmation_id=args.confirmation_id,
            source_id="usda_naip_conus",
            resolution_mode="explicit",
            pixel_size_m=args.pixel_size_m,
            preview_tile_pair=False,
        )
        result = prepare_naip_review(Path("outputs"), args.plan_dir, request)
    except ValidationError:
        parser.exit(2, "Invalid boundary filename, confirmation ID, or pixel size.\n")
    except FileExistsError:
        parser.exit(2, "The draft file already exists; it was not overwritten.\n")
    except OSError:
        parser.exit(2, "Could not read the inputs or write to the draft directory.\n")
    except ValueError as exc:
        parser.exit(2, f"{exc}\n")

    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "saved_for_review" else 2


if __name__ == "__main__":
    raise SystemExit(main())