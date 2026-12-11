"""Local two-tile probe orchestration. No live transport or CLI is provided."""

import json
from hmac import compare_digest
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import numpy as np
import rasterio

from naip_export import (
    SOURCES,
    _load_boundary,
    draft_naip_tile_pair_download,
)
from naip_tile_probe import (
    NaipProbeError,
    validate_naip_tile_pair,
    write_masked_probe_tile,
)


# Local probe ceilings, not ImageServer limits or full-export settings.
MAX_DECODED_BYTES_PER_TILE = 16 * 1024**2
MAX_BODY_BYTES_PER_TILE = 24 * 1024**2

FetchTile = Callable[[str, dict[str, str], int], bytes]


def _verify_written_tile(path, tile):
    with rasterio.open(path) as src:
        expected_mask = tile.valid.astype("uint8") * 255
        if (
            src.driver != "GTiff"
            or src.crs != tile.crs
            or src.transform != tile.transform
            or (src.count, src.height, src.width) != tile.pixels.shape
            or src.dtypes != (tile.pixels.dtype.name,) * src.count
            or src.nodata is not None
            or not np.array_equal(src.read(), tile.pixels)
            or not np.all(src.read_masks() == expected_mask[None, :, :])
            or {Path(name).resolve() for name in src.files} != {path.resolve()}
        ):
            raise NaipProbeError(f"Read-back verification failed: {path.name}")


def run_naip_tile_probe(
    outputs_root: Path,
    *,
    reviewed_sha256: str,
    boundary_filename: str,
    source_id: str,
    output_crs,
    plan,
    pair: dict,
    band_count: int,
    pixel_type: str,
    fetch_tile: FetchTile,
) -> dict:
    """Run a probe using a supplied transport. A digest is not authorization."""
    root = outputs_root.resolve(strict=True)
    if not root.is_dir():
        raise NaipProbeError("Outputs root must be an existing directory.")
    if source_id not in SOURCES:
        raise NaipProbeError("NAIP source is not allowlisted.")
    if Path(boundary_filename).name != boundary_filename:
        raise NaipProbeError("Expected a boundary filename, not a path.")

    boundary, boundary_sha256 = _load_boundary(root, boundary_filename)
    rebuilt = draft_naip_tile_pair_download(
        root,
        boundary_filename=boundary_filename,
        boundary_sha256=boundary_sha256,
        source_id=source_id,
        output_crs=output_crs,
        plan=plan,
        pair=pair,
        band_count=band_count,
        pixel_type=pixel_type,
    )
    if not compare_digest(
        rebuilt["draft_sha256"].encode("ascii"),
        reviewed_sha256.encode("utf-8"),
    ):
        raise NaipProbeError("Draft fingerprint changed; review a new draft.")

    draft = rebuilt["draft"]
    writes = draft["proposed_local_writes"]
    folder = Path(writes["directory"])
    left_path = folder / "left_masked.tif"
    right_path = folder / "right_masked.tif"
    report_path = folder / "validation.json"

    if folder.parent != root or (
        left_path, right_path, report_path
    ) != tuple(
        Path(writes[key])
        for key in ("left_geotiff", "right_geotiff", "validation_report")
    ):
        raise NaipProbeError("Probe paths do not match the controlled destination.")
    if folder.exists() or folder.is_symlink():
        raise NaipProbeError("Probe output directory already exists.")

    endpoint = SOURCES[source_id][0].rstrip("/") + "/exportImage"
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise NaipProbeError("Invalid allowlisted HTTPS endpoint.")

    requests = draft["requests"]
    if [request["side"] for request in requests] != ["left", "right"]:
        raise NaipProbeError("Expected one left request and one right request.")

    bytes_per_sample = {"U8": 1, "U16": 2}.get(pixel_type)
    if bytes_per_sample is None or type(band_count) is not int or band_count < 1:
        raise NaipProbeError("Unsupported probe pixel layout.")

    for request in requests:
        width = request["request_window"]["width_px"]
        height = request["request_window"]["height_px"]
        if (
            type(width) is not int or type(height) is not int
            or width < 1 or height < 1
        ):
            raise NaipProbeError("Invalid probe request dimensions.")
        decoded_bytes = width * height * band_count * bytes_per_sample
        if (
            request["method"] != "GET"
            or request["url"] != endpoint
            or request["query"]["size"] != f"{width},{height}"
            or decoded_bytes != request["expected_uncompressed_pixel_bytes"]
            or decoded_bytes > MAX_DECODED_BYTES_PER_TILE
        ):
            raise NaipProbeError("Probe request does not match endpoint or byte limits.")

    projected_boundary = boundary.to_crs(output_crs).iloc[0]
    bodies = []
    for request in requests:
        body = fetch_tile(endpoint, dict(request["query"]), MAX_BODY_BYTES_PER_TILE)
        if not isinstance(body, bytes) or not 0 < len(body) <= MAX_BODY_BYTES_PER_TILE:
            raise NaipProbeError(f"{request['side']}: invalid response body size or type.")
        bodies.append(body)

    result = validate_naip_tile_pair(draft, projected_boundary, *bodies)

    # Exclusive creation also guards against a directory appearing after preflight.
    try:
        folder.mkdir(exist_ok=False)
    except FileExistsError as exc:
        raise NaipProbeError("Probe output directory already exists.") from exc

    tiles = []
    for path, tile in zip((left_path, right_path), result.tiles, strict=True):
        write_masked_probe_tile(path, tile)
        _verify_written_tile(path, tile)
        tiles.append({
            "side": tile.side,
            "filename": path.name,
            "exterior_pixels": tile.exterior_pixels,
            "interior_nodata_pixels": tile.interior_nodata_pixels,
        })

    report = {
        "document_type": "mapcp_naip_tile_probe_validation_v1",
        "draft_sha256": rebuilt["draft_sha256"],
        "source_id": source_id,
        "requests": requests,
        "boundary_filename": boundary_filename,
        "boundary_sha256": boundary_sha256,
        "artifacts_verified_with_rasterio": True,
        "overlap": result.overlap,
        "tiles": tiles,
    }
    staged_report = folder / ".validation.json.tmp"
    with staged_report.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")
    staged_report.replace(report_path)
    return report