import argparse
import json
from pathlib import Path
import re
import stat

from naip_boundary_confirmation import _boundary_digest
from naip_reviewed_plan import load_naip_plan_draft

def _check_current_boundary(outputs_root, filename, expected_sha256):
    if not isinstance(filename, str) or not re.fullmatch(
        r"[a-z0-9_]{8,}T[0-9]{12}Z\.geojson", filename
    ):
        raise ValueError("Invalid generated boundary filename in saved draft.")

    path = outputs_root / filename
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return {"status": "missing", "current_sha256": None}
    except OSError:
        return {"status": "unavailable", "current_sha256": None}

    if not stat.S_ISREG(mode):
        return {"status": "unavailable", "current_sha256": None}

    try:
        current_sha256 = _boundary_digest(outputs_root, filename)
    except FileNotFoundError:
        return {"status": "missing", "current_sha256": None}
    except (OSError, ValueError, RuntimeError):
        return {"status": "unavailable", "current_sha256": None}

    return {
        "status": "matched" if current_sha256 == expected_sha256 else "changed",
        "current_sha256": current_sha256,
    }

def review_naip_draft(
    plan_dir, plan_id, expected_sha256, *, outputs_root=Path("outputs")
):
    record = load_naip_plan_draft(
        plan_dir, plan_id, expected_sha256=expected_sha256
    )
    grid = record["grid"]
    groups = record["request_groups"]
    return {
        "status": "verified_draft_for_review",
        "draft_status": record["status"],
        "plan_id": record["plan_id"],
        "sha256": expected_sha256,
        "boundary_filename": record["boundary_filename"],
        "boundary_sha256": record["boundary_sha256"],
        "source_id": record["source_id"],
        "grid": {
            "output_crs": grid["output_crs"],
            "pixel_size_map_m": grid["pixel_size_map_m"],
            "width_px": grid["width_px"],
            "height_px": grid["height_px"],
        },
        "planned_tile_count": sum(len(group["requests"]) for group in groups),
        "planned_segment_count": len(groups),
        "current_boundary": _check_current_boundary(
            outputs_root, record["boundary_filename"], record["boundary_sha256"]
        ),
        "execution_authorized": False,
        "coverage_verified": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Verify and summarize a saved NAIP draft without modifying it."
    )
    parser.add_argument("--plan-dir", type=Path, required=True)
    parser.add_argument("--plan-id", required=True)
    parser.add_argument(
        "--sha256", required=True, help="SHA-256 from the original prepare receipt."
    )
    args = parser.parse_args(argv)

    try:
        summary = review_naip_draft(args.plan_dir, args.plan_id, args.sha256)
    except ValueError as exc:
        parser.exit(2, f"Draft review refused: {exc}\n")
    except OSError:
        parser.exit(2, "Draft review refused: could not read the saved file.\n")
    except (KeyError, TypeError):
        parser.exit(2, "Draft review refused: the saved draft is missing expected fields.\n")

    print(json.dumps(summary, indent=2))
    return 0 if summary["current_boundary"]["status"] == "matched" else 2


if __name__ == "__main__":
    raise SystemExit(main())