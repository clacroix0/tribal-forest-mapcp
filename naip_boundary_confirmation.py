"""Record an operator's local confirmation of one saved boundary version."""

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from naip_export import _load_boundary

SCHEMA = "mapcp_naip_boundary_confirmation_v1"
RECORD_ID = re.compile(r"naipbc_[0-9a-f]{32}\.json")
BOUNDARY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.geojson")


def _boundary_digest(outputs_root, filename):
    if not BOUNDARY_NAME.fullmatch(filename):
        raise ValueError("Use a saved boundary filename, not a path.")
    root = Path(outputs_root).resolve(strict=True)
    path = root / filename
    if path.is_symlink() or not path.is_file() or path.resolve().parent != root:
        raise ValueError("Expected a regular boundary file directly under outputs.")
    _, digest = _load_boundary(root, filename)
    return digest


def confirm_boundary(outputs_root, filename, expected_sha256):
    """Write a new record only if the saved file matches the reviewed checksum."""
    digest = _boundary_digest(outputs_root, filename)
    if digest != expected_sha256:
        raise ValueError("Boundary checksum changed. Review the current file first.")

    record_id = f"naipbc_{uuid4().hex}.json"
    record = {
        "document_type": SCHEMA,
        "confirmation_id": record_id,
        "boundary_filename": filename,
        "boundary_sha256": digest,
        "confirmed_at_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "boundary_selection_only",
    }
    path = Path(outputs_root).resolve(strict=True) / record_id
    with path.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, indent=2)
        stream.write("\n")
    return record


def require_confirmed_boundary(outputs_root, confirmation_id, filename, loaded_sha256):
    """Match a trusted local record to the boundary bytes the planner loaded."""
    if not RECORD_ID.fullmatch(confirmation_id):
        raise ValueError("Invalid boundary confirmation ID.")
    root = Path(outputs_root).resolve(strict=True)
    path = root / confirmation_id
    if path.is_symlink() or not path.is_file() or path.resolve().parent != root:
        raise ValueError("Boundary confirmation record is unavailable.")
    with path.open(encoding="utf-8") as stream:
        text = stream.read(4097)
    if len(text) > 4096:
        raise ValueError("Boundary confirmation record exceeds the size limit.")
    record = json.loads(text)
    if (
        not isinstance(record, dict)
        or record.get("document_type") != SCHEMA
        or record.get("confirmation_id") != confirmation_id
        or record.get("scope") != "boundary_selection_only"
        or record.get("boundary_filename") != filename
        or record.get("boundary_sha256") != loaded_sha256
    ):
        raise ValueError("Confirmation does not match the loaded boundary.")
    return record["boundary_sha256"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("boundary_filename")
    parser.add_argument("--confirm-sha256", help="Exact checksum reviewed by the operator")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent / "outputs"

    try:
        if args.confirm_sha256 is None:
            result = {
                "boundary_filename": args.boundary_filename,
                "boundary_sha256": _boundary_digest(root, args.boundary_filename),
                "confirmation_written": False,
            }
        else:
            result = confirm_boundary(root, args.boundary_filename, args.confirm_sha256)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()