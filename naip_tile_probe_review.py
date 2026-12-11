"""Build a display-only run plan for a reviewed NAIP two-tile draft."""

import json
from hashlib import sha256
from hmac import compare_digest

from naip_tile_probe import NaipProbeError
from naip_tile_probe_executor import (
    MAX_BODY_BYTES_PER_TILE,
    MAX_DECODED_BYTES_PER_TILE,
)
from naip_tile_probe_http import _TIMEOUT


def build_naip_probe_run_review(draft_result: dict) -> dict:
    """Summarize an existing draft without network or filesystem I/O."""
    if draft_result.get("status") != "review_only":
        raise NaipProbeError("Expected the existing review-only draft result.")

    document = draft_result.get("draft")
    if (
        not isinstance(document, dict)
        or document.get("document_type")
        != "mapcp_naip_tile_pair_download_draft_v1"
    ):
        raise NaipProbeError("Expected a MapCP two-tile download draft.")

    # Match the canonical serialization in naip_export.py exactly.
    encoded = json.dumps(
        document, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    actual_sha256 = sha256(encoded).hexdigest()
    claimed_sha256 = draft_result.get("draft_sha256")
    if not isinstance(claimed_sha256, str) or not compare_digest(
        actual_sha256.encode("ascii"), claimed_sha256.encode("utf-8"),
    ):
        raise NaipProbeError("Draft fingerprint does not match the document.")

    requests = document["requests"]
    if [item["side"] for item in requests] != ["left", "right"] or any(
        item["method"] != "GET" for item in requests
    ):
        raise NaipProbeError("Expected exactly two proposed GETs: left, then right.")

    return {
        "document_type": "mapcp_naip_tile_probe_run_review_v1",
        "status": "review_only",
        "approval_required_before_execution": True,
        "execution_authorized": False,
        "imagery_requested_by_this_review": False,
        "files_written_by_this_review": False,
        "draft_sha256": actual_sha256,
        "source_id": document["source_id"],
        "boundary": {
            "filename": document["boundary_filename"],
            "sha256_in_draft": document["boundary_sha256"],
            "rechecked_on_disk": False,
        },
        "expected_raster": {
            "grid": dict(document["grid"]),
            "band_count": document["expected_band_count"],
            "pixel_type": document["expected_pixel_type"],
            "overlap": dict(document["overlap"]),
        },
        "proposed_requests": [
            {
                "side": item["side"],
                "method": item["method"],
                "url": item["url"],
                "query": dict(item["query"]),
                "expected_uncompressed_pixel_bytes": (
                    item["expected_uncompressed_pixel_bytes"]
                ),
            }
            for item in requests
        ],
        "proposed_local_writes": dict(document["proposed_local_writes"]),
        "configured_limits": {
            "max_response_body_bytes_per_tile": MAX_BODY_BYTES_PER_TILE,
            "max_decoded_pixel_bytes_per_tile": MAX_DECODED_BYTES_PER_TILE,
            "timeout_seconds": {
                "connect": _TIMEOUT.connect,
                "read": _TIMEOUT.read,
                "write": _TIMEOUT.write,
                "pool": _TIMEOUT.pool,
            },
            "total_wall_clock_deadline_seconds": None,
            "follow_redirects": False,
            "automatic_retries": False,
        },
        "review_notes": [
            "The draft fingerprint binds the draft contents, not approval.",
            "The boundary file and destination were not rechecked by this review.",
            "Confirm whether the displayed destination is OneDrive-synced.",
            "If the destination changes, regenerate and review the draft.",
            "The read timeout is not a total run deadline.",
        ],
    }