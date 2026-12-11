"""Read-only validation of a saved USDA NAIP draft before execution."""

import math
import re
import shutil
from pathlib import Path

from naip_export import SOURCES
from naip_reviewed_plan import load_naip_plan_draft
from review_naip_draft import _check_current_boundary


MAX_SEGMENT_BYTES = 32 * 1024**2
# Local MapCP policy for USDA CONUS NAIP, not a verified service limit.
MAX_REQUEST_WIDTH_PX = 2048
MAX_REQUEST_HEIGHT_PX = 1024
TILE_ID = re.compile(r"r[0-9]{1,12}_c[0-9]{1,12}")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _positive_int(value):
    return type(value) is int and value > 0


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _close(left, right, pixel_size):
    return math.isclose(left, right, rel_tol=0, abs_tol=pixel_size * 1e-6)


def _window(window, pixel_size, grid_bounds):
    width, height = window["width_px"], window["height_px"]
    bounds = window["bounds_wsen"]
    _require(_positive_int(width) and _positive_int(height),
             "Window dimensions must be positive integers.")
    _require(isinstance(bounds, list) and len(bounds) == 4
             and all(_finite(value) for value in bounds),
             "Window must have four finite bounds.")
    west, south, east, north = bounds
    _require(west < east and south < north
             and _close(east - west, width * pixel_size, pixel_size)
             and _close(north - south, height * pixel_size, pixel_size),
             "Window bounds disagree with its dimensions and pixel spacing.")

    gw, gs, ge, gn = grid_bounds
    tol = pixel_size * 1e-6
    _require(west >= gw - tol and south >= gs - tol
             and east <= ge + tol and north <= gn + tol,
             "Window lies outside the saved grid.")
    for offset in (west - gw, east - gw, gn - north, gn - south):
        _require(_close(offset, round(offset / pixel_size) * pixel_size, pixel_size),
                 "Window is not aligned to the saved grid.")
    return width, height, bounds


def _validate_workload(record):
    _require(record["source_id"] == "usda_naip_conus",
             "Expected a USDA CONUS draft.")
    grid = record["grid"]
    _require(grid["output_crs"] == "EPSG:5070", "Expected an EPSG:5070 grid.")
    _require(type(grid["band_count"]) is int and grid["band_count"] == 4,
             "Preflight currently supports four-band USDA drafts only.")
    pixel_size = grid["pixel_size_map_m"]
    width, height = grid["width_px"], grid["height_px"]
    origin = grid["origin_west_north"]
    _require(_finite(pixel_size) and pixel_size > 0
             and _positive_int(width) and _positive_int(height)
             and isinstance(origin, list) and len(origin) == 2
             and all(_finite(value) for value in origin),
             "Invalid saved grid dimensions, origin, or pixel spacing.")
    west, north = origin
    grid_bounds = (west, north - height * pixel_size,
                   west + width * pixel_size, north)
    _require(all(_finite(value) for value in grid_bounds), "Invalid grid extent.")

    endpoint = SOURCES["usda_naip_conus"][0].rstrip("/") + "/exportImage"
    groups = record["request_groups"]
    _require(isinstance(groups, list) and groups, "No request groups.")
    seen = set()
    total_bytes = 0

    for number, group in enumerate(groups, 1):
        requests = group["requests"]
        _require(type(group["segment_number"]) is int
                 and group["segment_number"] == number
                 and isinstance(requests, list) and 1 <= len(requests) <= 4
                 and type(group["request_count"]) is int
                 and group["request_count"] == len(requests),
                 f"Segment {number}: invalid number or request count.")
        segment_bytes = 0

        for request in requests:
            tile_id = request["tile_id"]
            _require(isinstance(tile_id, str) and TILE_ID.fullmatch(tile_id)
                     and tile_id not in seen,
                     f"Segment {number}: invalid or duplicate tile ID.")
            seen.add(tile_id)
            rw, rh, bounds = _window(request["request_window"], pixel_size, grid_bounds)
            _, _, delivery = _window(request["delivery_window"], pixel_size, grid_bounds)
            w, s, e, n = bounds
            dw, ds, de, dn = delivery
            tol = pixel_size * 1e-6
            _require(dw >= w - tol and ds >= s - tol
                     and de <= e + tol and dn <= n + tol,
                     f"{tile_id}: delivery window is outside the request window.")

            expected_query = {
                "f": "image",
                "bbox": ",".join(repr(float(value)) for value in bounds),
                "bboxSR": "5070",
                "imageSR": "5070",
                "size": f"{rw},{rh}",
                "format": "tiff",
                "pixelType": "U8",
                "interpolation": "RSP_BilinearInterpolation",
                "mosaicRule": '{"mosaicMethod":"esriMosaicNorthwest"}',
            }
            _require(request["method"] == "GET" and request["url"] == endpoint
                     and request["query"] == expected_query,
                     f"{tile_id}: unsupported endpoint or query for the saved window.")
            tile_bytes = rw * rh * grid["band_count"]
            _require(type(request["expected_uncompressed_pixel_bytes"]) is int
                     and request["expected_uncompressed_pixel_bytes"] == tile_bytes,
                     f"{tile_id}: request byte count does not match the window.")
            segment_bytes += tile_bytes

        _require(type(group["requested_pixel_bytes"]) is int
                 and group["requested_pixel_bytes"] == segment_bytes
                 and segment_bytes <= MAX_SEGMENT_BYTES,
                 f"Segment {number}: byte total disagrees or exceeds 32 MiB.")
        total_bytes += segment_bytes

    return len(seen), len(groups), total_bytes


def preflight_usda_naip(outputs_root, plan_id, expected_sha256):
    """Report local readiness without writing files or contacting USDA."""
    root = Path(outputs_root)
    _require(not root.is_symlink() and root.is_dir(),
             "Expected an existing, non-symlink outputs directory.")
    record = load_naip_plan_draft(
        root / "naip_review_drafts", plan_id, expected_sha256=expected_sha256
    )
    boundary = _check_current_boundary(
        root, record["boundary_filename"], record["boundary_sha256"]
    )

    blockers = ["source_execution_limits_not_verified", "execution_not_authorized"]
    if boundary["status"] != "matched":
        blockers.append(f"current_boundary_{boundary['status']}")

    destination = root / record["destination_id"]
    if destination.is_symlink() or destination.exists():
        blockers.append("destination_already_present")

    workload = None
    workload_error = None
    try:
        count, segments, total_bytes = _validate_workload(record)
    except ValueError as exc:
        blockers.append("invalid_workload")
        workload_error = str(exc)
    except (KeyError, TypeError, OverflowError):
        blockers.append("invalid_workload")
        workload_error = "Draft lacks valid grid, window, or request fields."
    else:
        workload = {
            "planned_request_count": count,
            "planned_segment_count": segments,
            "requested_uncompressed_pixel_bytes": total_bytes,
            "mapcp_request_dimension_cap_px": {
                "width": MAX_REQUEST_WIDTH_PX,
                "height": MAX_REQUEST_HEIGHT_PX,
            },
        }

    try:
        disk_free = shutil.disk_usage(root).free
    except OSError:
        disk_free = None
        blockers.append("disk_space_unavailable")

    return {
        "status": "preflight_blocked",
        "plan_id": plan_id,
        "sha256": expected_sha256,
        "current_boundary": boundary,
        "proposed_destination_id": destination.name,
        "workload": workload,
        "workload_error": workload_error,
        "available_disk_bytes": disk_free,
        "blockers": blockers,
        "execution_authorized": False,
        "coverage_verified": False,
    }