"""Local runner for the single reviewed Havasupai NAIP two-tile probe."""

import argparse
import base64
import binascii
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from pyproj import CRS

from naip_tile_probe_executor import run_naip_tile_probe
from naip_tile_probe_http import fetch_naip_probe_tile
from naip_tile_probe_review import build_naip_probe_run_review


REVIEWED_SHA256 = (
    "202ec89af0f437bfdc7e7d99fc9d890d99fee6e6ae9b6f8305421fd66e53d04d"
)
BOUNDARY_FILENAME = "havasupai_lar_20261130T162701181073Z.geojson"
SOURCE_ID = "az_naip_2023"
OUTPUTS_ROOT = Path(__file__).resolve().parent / "outputs"
RUN_FOLDER_NAME = "naip_probe_2d4cb50ec1e2c4ef"
MAX_BASE64_CHARS = 256 * 1024


def read_reviewed_draft():
    encoded = sys.stdin.buffer.read(MAX_BASE64_CHARS + 1)
    if not encoded or len(encoded) > MAX_BASE64_CHARS:
        raise ValueError("Missing or oversized planner result on standard input.")

    result = json.loads(
        base64.b64decode(encoded.strip(), validate=True).decode("utf-8-sig")
    )
    draft_result = result["tile_pair_download_draft"]
    review = build_naip_probe_run_review(draft_result)

    if review["draft_sha256"] != REVIEWED_SHA256:
        raise ValueError("This runner is pinned to a different reviewed draft.")

    document = draft_result["draft"]
    if (
        document["boundary_filename"] != BOUNDARY_FILENAME
        or document["source_id"] != SOURCE_ID
    ):
        raise ValueError("The draft is not for the pinned boundary and source.")

    folder = OUTPUTS_ROOT.resolve() / RUN_FOLDER_NAME
    if Path(document["proposed_local_writes"]["directory"]) != folder:
        raise ValueError("The reviewed destination does not match this checkout.")

    return document, review, folder


def execute_reviewed_draft(document):
    grid = document["grid"]
    west, north = grid["origin_west_north"]
    plan = SimpleNamespace(
        west=west,
        north=north,
        pixel_size=grid["pixel_size_map_m"],
        width=grid["width_px"],
        height=grid["height_px"],
    )

    # Reconstruct only the inputs the existing draft builder needs.
    # The executor reloads the boundary and checks the rebuilt fingerprint.
    pair = {
        "status": "preview_only",
        "overlap": document["overlap"],
        "requests": [
            {
                "request_window": item["request_window"],
                "delivery_window": item["delivery_window"],
                "uncompressed_pixel_bytes": (
                    item["expected_uncompressed_pixel_bytes"]
                ),
            }
            for item in document["requests"]
        ],
    }

    return run_naip_tile_probe(
        OUTPUTS_ROOT,
        reviewed_sha256=REVIEWED_SHA256,
        boundary_filename=BOUNDARY_FILENAME,
        source_id=SOURCE_ID,
        output_crs=CRS.from_user_input(grid["output_crs"]),
        plan=plan,
        pair=pair,
        band_count=document["expected_band_count"],
        pixel_type=document["expected_pixel_type"],
        fetch_tile=fetch_naip_probe_tile,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Request interactive approval after displaying the pinned draft.",
    )
    args = parser.parse_args()

    try:
        document, review, folder = read_reviewed_draft()
        print(json.dumps(review, indent=2), flush=True)

        if not args.execute:
            print("Review only: no imagery requested and no outputs written.")
            return 0

        if folder.exists() or folder.is_symlink():
            raise ValueError("The probe output directory already exists.")

        # stdin is the PowerShell pipeline. Read approval from the Windows
        # console directly so piped JSON cannot also supply approval.
        print(
            "\nLive action: send the two displayed Arizona NAIP GETs and, "
            "if validation succeeds, write the displayed files under OneDrive.\n"
            "A write/read-back failure may leave partial files that sync. "
            "Without validation.json the run is incomplete.\n"
            f"To approve this exact action, type: APPROVE {REVIEWED_SHA256}",
            flush=True,
        )
        with open("CONIN$", "r", encoding="utf-8") as console:
            reply = console.readline().strip()
        if reply != f"APPROVE {REVIEWED_SHA256}":
            print("Cancelled: no imagery requested and no outputs written.")
            return 1

        report = execute_reviewed_draft(document)
        print(json.dumps(report, indent=2))
        return 0

    except (OSError, ValueError, TypeError, KeyError, binascii.Error) as exc:
        print(f"Probe stopped: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nProbe interrupted. Check for a completion report.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())