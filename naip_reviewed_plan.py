"""Build a versioned NAIP plan record without I/O or authorization."""

import json
import re
from hashlib import sha256
from uuid import uuid4
from pathlib import Path


def _canonical_json(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def fingerprint_naip_plan(record):
    """Fingerprint the entire record, including the destination ID."""
    return sha256(_canonical_json(record)).hexdigest()


def build_naip_plan_record(
    *,
    boundary_filename,
    boundary_sha256,
    confirmed_boundary_sha256,
    source_id,
    grid,
    request_groups,
):
    """Snapshot trusted planner output; never pass raw MCP inputs here."""
    if not isinstance(boundary_filename, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]*\.geojson", boundary_filename
    ):
        raise ValueError("Expected a saved boundary filename, not a path.")
    if not isinstance(boundary_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", boundary_sha256
    ):
        raise ValueError("Expected a lowercase SHA-256 boundary checksum.")
    if boundary_sha256 != confirmed_boundary_sha256:
        raise ValueError("Boundary differs from the confirmed boundary.")
    if source_id not in ("az_naip_2023", "usda_naip_conus"):
        raise ValueError("Unsupported NAIP source.")
    if not isinstance(grid, dict) or not grid:
        raise ValueError("Expected the planner's output grid.")
    if not isinstance(request_groups, list) or not request_groups:
        raise ValueError("Expected the planner's exact request groups.")

    plan_id = uuid4().hex
    record = {
        "document_type": "mapcp_naip_plan_v1",
        "plan_id": plan_id,
        "boundary_filename": boundary_filename,
        "boundary_sha256": boundary_sha256,
        "source_id": source_id,
        "grid": grid,
        "request_groups": request_groups,
        "destination_id": f"naip_{plan_id}",
        "status": "draft_not_ready",
        "readiness_blockers": [
            "coverage_not_verified",
            "source_execution_limits_not_verified",
        ],
    }
    # Detach nested data so later edits to planner output cannot alter this record.
    record = json.loads(_canonical_json(record))
    return record, fingerprint_naip_plan(record)

MAX_SAVED_PLAN_BYTES = 32 * 1024**2
_PLAN_ID = re.compile(r"[0-9a-f]{32}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _saved_plan_path(plan_root, plan_id):
    if not isinstance(plan_id, str) or not _PLAN_ID.fullmatch(plan_id):
        raise ValueError("Invalid NAIP plan ID.")
    root = Path(plan_root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected an existing, non-symlink NAIP plan directory.")
    return root.resolve(strict=True) / f"naip_plan_{plan_id}.json"


def _validate_draft_identity(record, plan_id):
    if (
        not isinstance(record, dict)
        or record.get("document_type") != "mapcp_naip_plan_v1"
        or record.get("plan_id") != plan_id
        or record.get("destination_id") != f"naip_{plan_id}"
        or record.get("status") != "draft_not_ready"
    ):
        raise ValueError("Saved record is not the expected NAIP draft.")


def save_naip_plan_draft(plan_root, record, *, expected_sha256):
    """Save an exact planner draft without overwriting an existing record."""
    if not isinstance(record, dict):
        raise ValueError("Expected a NAIP draft record.")

    data = _canonical_json(record)
    if len(data) > MAX_SAVED_PLAN_BYTES:
        raise ValueError("NAIP draft exceeds the saved-plan size limit.")
    if sha256(data).hexdigest() != expected_sha256:
        raise ValueError("NAIP draft fingerprint differs from the expected fingerprint.")

    snapshot = json.loads(data)
    plan_id = snapshot.get("plan_id")
    path = _saved_plan_path(plan_root, plan_id)
    _validate_draft_identity(snapshot, plan_id)

    with path.open("xb") as stream:
        stream.write(data)
    return path.name


def load_naip_plan_draft(plan_root, plan_id, *, expected_sha256):
    """Load a saved draft using a fingerprint retained separately from the file."""
    if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
        raise ValueError("Expected a lowercase SHA-256 draft fingerprint.")

    path = _saved_plan_path(plan_root, plan_id)
    if path.is_symlink() or not path.is_file() or path.resolve().parent != path.parent:
        raise ValueError("Saved NAIP draft is unavailable.")

    with path.open("rb") as stream:
        data = stream.read(MAX_SAVED_PLAN_BYTES + 1)
    if len(data) > MAX_SAVED_PLAN_BYTES:
        raise ValueError("NAIP draft exceeds the saved-plan size limit.")
    if sha256(data).hexdigest() != expected_sha256:
        raise ValueError("Saved NAIP draft fingerprint differs from the expected fingerprint.")

    record = json.loads(data)
    _validate_draft_identity(record, plan_id)
    return record