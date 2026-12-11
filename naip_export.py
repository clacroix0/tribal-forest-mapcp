"""Offline grid planning for boundary-clipped NAIP exports."""

from hashlib import sha256
import json
from pathlib import Path
from typing import Literal

import geopandas as gpd
import httpx
from pyproj import CRS
from pydantic import BaseModel, ConfigDict, Field
from shapely.geometry import shape

from dataclasses import dataclass
import math

from shapely.geometry import box


class NaipPlanError(ValueError):
    """The input or configured budget does not allow a complete plan."""

class NaipScanLimitError(NaipPlanError):
    """The candidate-window scan would exceed the planning limit."""

    def __init__(self, message: str, diagnostics: dict):
        super().__init__(message)
        self.diagnostics = diagnostics

@dataclass(frozen=True)
class TileWindow:
    col_off: int
    row_off: int
    width: int
    height: int
    bounds: tuple[float, float, float, float]  # west, south, east, north


@dataclass(frozen=True)
class GridPlan:
    west: float
    north: float
    pixel_size: float
    width: int
    height: int
    tiles: tuple[TileWindow, ...]
    requested_pixel_bytes: int
    rectangular_pixel_bytes: int
    single_run_pixel_byte_budget: int
    requires_batched_export: bool


def plan_grid(
    geometry,
    *,
    pixel_size: float,
    service_max_width: int,
    service_max_height: int,
    bands: int,
    bytes_per_sample: int,
    max_tile_width: int = 2048,
    max_tile_height: int = 1024,
    max_tile_bytes: int = 8 * 1024**2,
    max_candidate_windows: int = 20_000,
    max_requested_bytes: int = 8 * 1024**3,
) -> GridPlan:
    """Plan a north-up grid in the geometry's projected coordinate units."""
    limits = (
        service_max_width,
        service_max_height,
        bands,
        bytes_per_sample,
        max_tile_width,
        max_tile_height,
        max_tile_bytes,
        max_candidate_windows,
        max_requested_bytes,
    )
    if any(type(value) is not int or value <= 0 for value in limits):
        raise NaipPlanError("Service dimensions and planning limits must be positive integers.")
    if (
        type(pixel_size) not in (int, float)
        or not math.isfinite(pixel_size)
        or pixel_size <= 0
    ):
        raise NaipPlanError("Pixel size must be positive and finite.")
    if (
        geometry is None
        or geometry.geom_type not in ("Polygon", "MultiPolygon")
        or geometry.is_empty
        or not geometry.is_valid
        or not math.isfinite(geometry.area)
        or geometry.area <= 0
    ):
        raise NaipPlanError("Expected a valid Polygon or MultiPolygon with positive area.")

    scaled = tuple(value / pixel_size for value in geometry.bounds)
    if any(not math.isfinite(value) or abs(value) >= 2**50 for value in scaled):
        raise NaipPlanError("Bounds cannot be represented reliably at this pixel size.")
    xmin, ymin, xmax, ymax = scaled
    left, bottom = math.floor(xmin), math.floor(ymin)
    right, top = math.ceil(xmax), math.ceil(ymax)
    width, height = right - left, top - bottom
    bytes_per_pixel = bands * bytes_per_sample
    max_tile_pixels = max_tile_bytes // bytes_per_pixel
    if max_tile_pixels < 1:
        raise NaipPlanError("Per-window byte budget cannot fit one pixel.")

    tile_width = min(width, service_max_width, max_tile_width, max_tile_pixels)
    tile_height = min(
        height,
        service_max_height,
        max_tile_height,
        max_tile_pixels // tile_width,
    )
    cols = (width + tile_width - 1) // tile_width
    rows = (height + tile_height - 1) // tile_height
    candidate_count = rows * cols
    if candidate_count > max_candidate_windows:
        raise NaipScanLimitError(
            f"Plan requires scanning {candidate_count:,} windows; "
            f"limit is {max_candidate_windows:,}. Boundary and resolution were not changed.",
            {
                "projected_boundary_bounds_wsen": list(geometry.bounds),
                "output_pixel_size_map_units": pixel_size,
                "grid_width_px": width,
                "grid_height_px": height,
                "candidate_window_width_px": tile_width,
                "candidate_window_height_px": tile_height,
                "candidate_columns": cols,
                "candidate_rows": rows,
                "candidate_window_count": candidate_count,
                "candidate_window_limit": max_candidate_windows,
            },
        )

    tiles = []
    requested_bytes = 0
    for row in range(0, height, tile_height):
        h = min(tile_height, height - row)
        for col in range(0, width, tile_width):
            w = min(tile_width, width - col)
            bounds = (
                (left + col) * pixel_size,
                (top - row - h) * pixel_size,
                (left + col + w) * pixel_size,
                (top - row) * pixel_size,
            )
            if geometry.intersection(box(*bounds)).area <= 0:
                continue
            requested_bytes += w * h * bytes_per_pixel

            tiles.append(TileWindow(col, row, w, h, bounds))

    if not tiles:
        raise NaipPlanError("No planned windows intersect the boundary with positive area.")

    return GridPlan(
        west=left * pixel_size,
        north=top * pixel_size,
        pixel_size=pixel_size,
        width=width,
        height=height,
        tiles=tuple(tiles),
        requested_pixel_bytes=requested_bytes,
        rectangular_pixel_bytes=width * height * bytes_per_pixel,
        single_run_pixel_byte_budget=max_requested_bytes,
        requires_batched_export=requested_bytes > max_requested_bytes,
    )

def build_naip_batch_manifest(
    plan: GridPlan, *, bytes_per_pixel: int
) -> dict:
    """Assign existing grid windows to byte-bounded batches in memory.

    Tile IDs are relative to this grid, not global. In this version the
    request and delivery windows match; no overlap pixels are requested.
    """
    if type(bytes_per_pixel) is not int or bytes_per_pixel <= 0:
        raise NaipPlanError("Bytes per pixel must be a positive integer.")

    budget = plan.single_run_pixel_byte_budget
    batches = []
    batch = None
    seen = set()
    total_bytes = 0

    for tile in plan.tiles:
        tile_id = f"r{tile.row_off}_c{tile.col_off}"
        if tile_id in seen:
            raise NaipPlanError(f"Duplicate planned tile ID: {tile_id}.")
        seen.add(tile_id)

        tile_bytes = tile.width * tile.height * bytes_per_pixel
        if tile_bytes > budget:
            raise NaipPlanError(
                f"Tile {tile_id} requires {tile_bytes:,} pixel bytes and "
                f"cannot fit in the {budget:,}-byte batch budget."
            )

        if batch is None or batch["requested_pixel_bytes"] + tile_bytes > budget:
            batch = {
                "batch_number": len(batches) + 1,
                "requested_pixel_bytes": 0,
                "tiles": [],
            }
            batches.append(batch)

        window = {
            "row_off": tile.row_off,
            "col_off": tile.col_off,
            "width_px": tile.width,
            "height_px": tile.height,
            "bounds_wsen": list(tile.bounds),
        }
        batch["tiles"].append({
            "tile_id": tile_id,
            "requested_pixel_bytes": tile_bytes,
            "request_window": window,
            "delivery_window": {**window, "bounds_wsen": list(tile.bounds)},
        })
        batch["requested_pixel_bytes"] += tile_bytes
        total_bytes += tile_bytes

    if total_bytes != plan.requested_pixel_bytes:
        raise NaipPlanError(
            "Batch byte total does not match the grid estimate; "
            "check bytes_per_pixel."
        )

    return {
        "batch_pixel_byte_budget": budget,
        "batch_count": len(batches),
        "tile_count": len(seen),
        "requested_pixel_bytes": total_bytes,
        "batches": batches,
    }

def build_arizona_naip_segments(manifest: dict) -> list[dict]:
    """Partition a four-band U8 manifest without changing any tile window."""
    from copy import deepcopy

    max_requests = 4
    max_pixel_bytes = 32 * 1024**2
    segments = []
    seen = set()
    total_bytes = 0

    batches = manifest["batches"]
    if len(batches) != manifest["batch_count"]:
        raise NaipPlanError("Manifest batch count differs from its contents.")

    for batch_number, batch in enumerate(batches, start=1):
        if batch["batch_number"] != batch_number or not batch["tiles"]:
            raise NaipPlanError("Invalid manifest batch order or empty batch.")

        segment = None
        batch_bytes = 0
        for tile in batch["tiles"]:
            tile_id = tile["tile_id"]
            window = tile["request_window"]
            row, col = window["row_off"], window["col_off"]
            width, height = window["width_px"], window["height_px"]
            tile_bytes = tile["requested_pixel_bytes"]
            if (
                any(type(n) is not int for n in (row, col, width, height))
                or row < 0
                or col < 0
                or not 1 <= width <= 2048
                or not 1 <= height <= 1024
                or tile_id != f"r{row}_c{col}"
                or tile_id in seen
                or tile["delivery_window"] != window
                or type(tile_bytes) is not int
                or tile_bytes != width * height * 4
                or tile_bytes > max_pixel_bytes
            ):
                raise NaipPlanError(f"Invalid or duplicate manifest tile: {tile_id}.")

            if (
                segment is None
                or len(segment["tiles"]) == max_requests
                or segment["requested_pixel_bytes"] + tile_bytes > max_pixel_bytes
            ):
                segment = {
                    "segment_number": len(segments) + 1,
                    "manifest_batch_number": batch_number,
                    "requested_pixel_bytes": 0,
                    "tiles": [],
                }
                segments.append(segment)

            segment["tiles"].append(deepcopy(tile))
            segment["requested_pixel_bytes"] += tile_bytes
            batch_bytes += tile_bytes
            seen.add(tile_id)

        if (
            batch_bytes != batch["requested_pixel_bytes"]
            or batch_bytes > manifest["batch_pixel_byte_budget"]
        ):
            raise NaipPlanError("Manifest batch byte total is inconsistent.")
        total_bytes += batch_bytes

    if (
        not segments
        or len(seen) != manifest["tile_count"]
        or total_bytes != manifest["requested_pixel_bytes"]
    ):
        raise NaipPlanError("Segment totals differ from the full manifest.")

    return segments

def build_arizona_naip_segment_requests(plan: GridPlan) -> list[dict]:
    """Build ordered, bounded Arizona request groups in memory only."""
    manifest = build_naip_batch_manifest(plan, bytes_per_pixel=4)
    result = []

    for segment in build_arizona_naip_segments(manifest):
        batch_number = segment["manifest_batch_number"]
        requests = _build_arizona_naip_requests(
            plan, [(batch_number, tile) for tile in segment["tiles"]]
        )
        result.append({
            "segment_number": segment["segment_number"],
            "manifest_batch_number": batch_number,
            "request_count": len(requests),
            "requested_pixel_bytes": segment["requested_pixel_bytes"],
            "requests": requests,
        })

    return result

def draft_arizona_naip_batch(
    plan: GridPlan,
    *,
    boundary_filename: str,
    boundary_sha256: str,
    reviewed_boundary_sha256: str,
    reviewed_grid: dict,
    tile_ids: list[str],
    max_requests: int,
    max_requested_bytes: int,
    proposed_run_dir: Path,
) -> dict:
    """Build an in-memory Arizona NAIP review draft; do not authorize or execute it."""
    if (
        not isinstance(boundary_filename, str)
        or not boundary_filename.endswith(".geojson")
        or any(c in boundary_filename for c in "/\\:")
    ):
        raise NaipPlanError("Expected a GeoJSON filename, not a path.")
    if (
        not isinstance(boundary_sha256, str)
        or len(boundary_sha256) != 64
        or any(c not in "0123456789abcdef" for c in boundary_sha256)
        or boundary_sha256 != reviewed_boundary_sha256
    ):
        raise NaipPlanError("Boundary fingerprint differs from the reviewed boundary.")

    grid = {
        "output_crs": "EPSG:3857",
        "pixel_size_map_m": plan.pixel_size,
        "origin_west_north": [plan.west, plan.north],
        "width_px": plan.width,
        "height_px": plan.height,
    }
    if grid != reviewed_grid:
        raise NaipPlanError("Grid differs from the reviewed Arizona grid.")

    if type(max_requests) is not int or max_requests < 1:
        raise NaipPlanError("Request limit must be a positive integer.")
    if (
        type(max_requested_bytes) is not int
        or not 1 <= max_requested_bytes <= plan.single_run_pixel_byte_budget
    ):
        raise NaipPlanError("Draft byte limit must be within the plan's batch budget.")
    if (
        not isinstance(tile_ids, list)
        or not tile_ids
        or any(not isinstance(tile_id, str) or not tile_id for tile_id in tile_ids)
        or len(set(tile_ids)) != len(tile_ids)
    ):
        raise NaipPlanError("Expected distinct selected tile IDs.")
    if len(tile_ids) > max_requests:
        raise NaipPlanError("Selection exceeds the draft request limit.")

    # This is a label for review, not a filesystem check or a write permission.
    destination = Path(proposed_run_dir)
    if not destination.is_absolute() or not destination.name or ".." in destination.parts:
        raise NaipPlanError("Expected an absolute proposed run directory.")

    manifest = build_naip_batch_manifest(plan, bytes_per_pixel=4)
    selected = set(tile_ids)
    windows = [
        (batch["batch_number"], tile)
        for batch in manifest["batches"]
        for tile in batch["tiles"]
        if tile["tile_id"] in selected
    ]
    if len(windows) != len(selected):
        raise NaipPlanError("Selection contains an unknown manifest tile ID.")

    total_bytes = sum(tile["requested_pixel_bytes"] for _, tile in windows)
    if total_bytes > max_requested_bytes:
        raise NaipPlanError("Selection exceeds the draft byte limit.")

    requests = _build_arizona_naip_requests(plan, windows)

    draft = {
        "document_type": "mapcp_arizona_naip_batch_draft_v1",
        "source_id": "az_naip_2023",
        "boundary_filename": boundary_filename,
        "boundary_sha256": boundary_sha256,
        "grid": grid,
        "expected_band_count": 4,
        "expected_pixel_type": "U8",
        "request_count": len(requests),
        "requested_pixel_bytes": total_bytes,
        "limits": {
            "max_requests": max_requests,
            "max_requested_bytes": max_requested_bytes,
        },
        "proposed_run_dir": str(destination),
        "requests": requests,
    }
    encoded = json.dumps(
        draft, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return {
        "status": "review_only",
        "approval_required_before_execution": True,
        "draft_sha256": sha256(encoded).hexdigest(),
        "draft": draft,
    }

MAX_BOUNDARY_BYTES = 5_000_000
MAX_METADATA_BYTES = 1_000_000

SOURCES = {
    "usda_naip_conus": (
        "https://apps.geo.fpac.usda.gov/geo-imagery/rest/services"
        "/naip/conus_naip/ImageServer",
        "CONUS mosaic; acquisition year is not pinned.",
    ),
    "az_naip_2023": (
        "https://azgeo.az.gov/arcgis/rest/services/imagery/NAIP2023/ImageServer",
        "Arizona 2023 service; individual pixel dates are not verified.",
    ),
}

def _build_arizona_naip_requests(
    plan: GridPlan, windows: list[tuple[int, dict]]
) -> list[dict]:
    """Build exact Arizona exportImage requests from selected manifest windows."""

    endpoint = SOURCES["az_naip_2023"][0].rstrip("/") + "/exportImage"

    mosaic_rule = json.dumps(

        {"mosaicMethod": "esriMosaicNorthwest"}, separators=(",", ":")

    )

    requests = []

    for batch_number, tile in windows:

        window = tile["request_window"]

        row, col = window["row_off"], window["col_off"]

        width, height = window["width_px"], window["height_px"]

        if (

            row < 0

            or col < 0

            or not 1 <= width <= 2048

            or not 1 <= height <= 1024

            or col + width > plan.width

            or row + height > plan.height

            or tile["delivery_window"] != window

        ):

            raise NaipPlanError("Selected manifest window is inconsistent or out of grid.")



        size = plan.pixel_size

        expected_bounds = (

            plan.west + col * size,

            plan.north - (row + height) * size,

            plan.west + (col + width) * size,

            plan.north - row * size,

        )

        # plan_grid computes from integer offsets before multiplying. Allow

        # floating-point roundoff, but never substitute a different bbox.

        if any(

            not math.isclose(actual, expected, rel_tol=0.0, abs_tol=size * 1e-6)

            for actual, expected in zip(window["bounds_wsen"], expected_bounds, strict=True)

        ):

            raise NaipPlanError("Selected manifest bounds differ from the grid.")



        requests.append({

            "tile_id": tile["tile_id"],

            "manifest_batch_number": batch_number,

            "method": "GET",

            "url": endpoint,

            "query": {

                "f": "image",

                "bbox": ",".join(repr(float(v)) for v in window["bounds_wsen"]),

                "bboxSR": "3857",

                "imageSR": "3857",

                "size": f"{width},{height}",

                "format": "tiff",

                "pixelType": "U8",

                "interpolation": "RSP_BilinearInterpolation",

                "mosaicRule": mosaic_rule,

            },

            "expected_uncompressed_pixel_bytes": tile["requested_pixel_bytes"],

            "request_window": window,
            "delivery_window": tile["delivery_window"],
        })
    return requests


def preview_naip_tile_pair(
    geometry,
    plan: GridPlan,
    *,
    service_max_width: int,
    service_max_height: int,
    bytes_per_pixel: int,
    max_probe_request_bytes: int = 9 * 1024**2,
) -> dict:
    """Describe two adjacent requests on the plan grid; do no I/O."""
    halo = 8
    by_offset = {(t.row_off, t.col_off): t for t in plan.tiles}

    def describe(col: int, row: int, width: int, height: int) -> dict:
            size = plan.pixel_size
            return {
                "col_off": col,
                "row_off": row,
                "width_px": width,
                "height_px": height,
                "bounds_wsen": [
                    plan.west + col * size,
                    plan.north - (row + height) * size,
                    plan.west + (col + width) * size,
                    plan.north - row * size,
                ],
            }

    for left in plan.tiles:
            seam = left.col_off + left.width
            right = by_offset.get((left.row_off, seam))
            if right is None or right.height != left.height:
                continue
            if min(left.width, right.width) < halo:
                continue

            overlap = describe(seam - halo, left.row_off, 2 * halo, left.height)
            if geometry.intersection(box(*overlap["bounds_wsen"])).area <= 0:
                continue

            requests = []
            for tile, request_col in ((left, left.col_off), (right, seam - halo)):
                request = describe(
                    request_col, tile.row_off, tile.width + halo, tile.height
                )
                payload = request["width_px"] * request["height_px"] * bytes_per_pixel
                if (
                    request["width_px"] > service_max_width
                    or request["height_px"] > service_max_height
                    or payload > max_probe_request_bytes
                ):
                    break
                requests.append({
                    "request_window": request,
                    "delivery_window": describe(
                        tile.col_off, tile.row_off, tile.width, tile.height
                    ),
                    "uncompressed_pixel_bytes": payload,
                })

            if len(requests) == 2:
                return {
                    "status": "preview_only",
                    "overlap": overlap,
                    "requests": requests,
                    "per_request_pixel_byte_limit": max_probe_request_bytes,
                }

    return {
            "status": "no_suitable_pair",
            "reason": (
                "No retained left-right pair has useful overlap within the "
                "service dimensions and probe byte limit."
            ),
        }


def draft_naip_tile_pair_download(
    outputs_root: Path,
    *,
    boundary_filename: str,
    boundary_sha256: str,
    source_id: str,
    output_crs: CRS,
    plan: GridPlan,
    pair: dict,
    band_count: int,
    pixel_type: str,
) -> dict:
    """Describe exact proposed requests and writes; perform neither."""
    if pair["status"] != "preview_only":
        raise NaipPlanError("A suitable two-tile preview is required.")
    wkid = output_crs.to_epsg()
    if wkid is None:
        raise NaipPlanError("The probe requires an output CRS with an EPSG code.")

    endpoint = SOURCES[source_id][0].rstrip("/") + "/exportImage"
    mosaic_rule = json.dumps(
        {"mosaicMethod": "esriMosaicNorthwest"},
        separators=(",", ":"),
    )
    requests = []
    for side, item in zip(("left", "right"), pair["requests"], strict=True):
        window = item["request_window"]
        requests.append({
            "side": side,
            "method": "GET",
            "url": endpoint,
            "query": {
                "f": "image",
                "bbox": ",".join(repr(float(v)) for v in window["bounds_wsen"]),
                "bboxSR": str(wkid),
                "imageSR": str(wkid),
                "size": f'{window["width_px"]},{window["height_px"]}',
                "format": "tiff",
                "pixelType": pixel_type,
                "interpolation": "RSP_BilinearInterpolation",
                "mosaicRule": mosaic_rule,
            },
            "expected_uncompressed_pixel_bytes": item["uncompressed_pixel_bytes"],
            "request_window": window,
            "delivery_window": item["delivery_window"],
        })

    document = {
        "document_type": "mapcp_naip_tile_pair_download_draft_v1",
        "boundary_filename": boundary_filename,
        "boundary_sha256": boundary_sha256,
        "source_id": source_id,
        "grid": {
            "output_crs": output_crs.to_string(),
            "pixel_size_map_m": plan.pixel_size,
            "origin_west_north": [plan.west, plan.north],
            "width_px": plan.width,
            "height_px": plan.height,
        },
        "expected_band_count": band_count,
        "expected_pixel_type": pixel_type,
        "overlap": pair["overlap"],
        "requests": requests,
        "output_policy": {
            "format": "lossless GeoTIFF",
            "compare_overlap_before_trimming_and_masking": True,
            "mask_exterior_and_polygon_holes": True,
            "overwrite": False,
        },
    }

    def fingerprint(value: dict) -> str:
        encoded = json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        return sha256(encoded).hexdigest()

    # Seed the folder name without hashing the name into itself.
    folder = outputs_root.resolve() / f"naip_probe_{fingerprint(document)[:16]}"
    document["proposed_local_writes"] = {
        "directory": str(folder),
        "left_geotiff": str(folder / "left_masked.tif"),
        "right_geotiff": str(folder / "right_masked.tif"),
        "validation_report": str(folder / "validation.json"),
    }

    return {
        "status": "review_only",
        "draft_sha256": fingerprint(document),
        "approval_required_before_execution": True,
        "imagery_downloaded": False,
        "files_written": False,
        "draft": document,
    }


class NaipExportPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    boundary_filename: str = Field(
        max_length=160,
        pattern=r"^[a-z0-9_]+_\d{8}T\d{12}Z\.geojson$",
        description="Exact generated GeoJSON filename in outputs, not a path.",
    )
    source_id: Literal["usda_naip_conus"] = Field(
        default="usda_naip_conus",
        description="USDA CONUS NAIP is the only source for new plans. Omit to use it.",
    )
    resolution_mode: Literal["service_spacing", "explicit"] = Field(
        description=(
            "Choose explicit to set Pixel Size M for the output grid. "
            "Choose service_spacing to use the service-reported grid spacing "
            "where supported, and leave Pixel Size M blank."
        ),
    )
    pixel_size_m: float | None = Field(
        default=None,
        gt=0,
        description=(
            "Required only in explicit mode. Pixel size is the width and "
            "height of one square in the output image. Start with 0.6 "
            "(60 cm per side) for general imagery review. Use 0.3 when 30 cm "
            "source imagery is available and the service can deliver it. "
            "Use 1 or larger for an overview with less fine detail: larger "
            "pixels generally mean fewer tiles and a faster export. "
            "Smaller pixels cannot add detail missing from the source."
        ),
    )
    preview_tile_pair: bool = Field(
        default=False,
        description="Preview two adjacent tile requests; download and write nothing.",
    )
    confirmation_id: str | None = Field(
        default=None,
        pattern=r"^naipbc_[0-9a-f]{32}\.json$",
        description="Optional local boundary confirmation ID; not download approval.",
    )

class NaipSavePlanRequest(NaipExportPlanRequest):
    confirmation_id: str = Field(
        pattern=r"^naipbc_[0-9a-f]{32}\.json$",
        description=(
            "Required. Enter the confirmation_id recorded for this exact boundary "
            "by naip_boundary_confirmation.py, including .json. "
            "This confirms boundary selection only; it does not approve a download."
        ),
    )

def _read_metadata(url: str) -> dict:
    body = bytearray()
    with httpx.Client(timeout=15.0, follow_redirects=False) as client:
        with client.stream("GET", url, params={"f": "json"}) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(chunk_size=65_536):
                if len(body) + len(chunk) > MAX_METADATA_BYTES:
                    raise NaipPlanError("Service metadata exceeds the byte limit.")
                body.extend(chunk)
    metadata = json.loads(body)
    if not isinstance(metadata, dict) or "error" in metadata:
        raise NaipPlanError("The service did not return usable ImageServer metadata.")
    return metadata


def _load_boundary(outputs_root: Path, filename: str):
    root = outputs_root.resolve()
    path = (root / filename).resolve()
    if path.parent != root or not path.is_file():
        raise NaipPlanError("Boundary must be an existing direct file in outputs.")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BOUNDARY_BYTES + 1)
    if len(raw) > MAX_BOUNDARY_BYTES:
        raise NaipPlanError("Boundary exceeds the 5 MB input limit.")

    document = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(document, dict) or document.get("type") != "FeatureCollection":
        raise NaipPlanError("Expected a GeoJSON FeatureCollection.")
    if "crs" in document:
        raise NaipPlanError("Expected generated WGS84 GeoJSON without a legacy CRS override.")
    features = document.get("features")
    if not isinstance(features, list) or len(features) != 1:
        raise NaipPlanError("Expected exactly one boundary feature.")
    feature = features[0]
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        raise NaipPlanError("Expected one GeoJSON Feature.")
    geometry = feature.get("geometry")
    if not isinstance(geometry, dict) or geometry.get("type") not in (
        "Polygon", "MultiPolygon"
    ):
        raise NaipPlanError("Expected a Polygon or MultiPolygon.")
    boundary = shape(geometry)
    if boundary.is_empty or not boundary.is_valid or boundary.area <= 0:
        raise NaipPlanError("Boundary is empty or invalid; it was not repaired.")
    west, south, east, north = boundary.bounds
    if not (-125 <= west < east <= -66 and 24 <= south < north <= 50):
        raise NaipPlanError("Boundary is outside the initial lower-48 planning extent.")
    return gpd.GeoSeries([boundary], crs="EPSG:4326"), sha256(raw).hexdigest()


def _service_grid(metadata: dict) -> tuple[CRS, float]:
    extent = metadata.get("extent") or {}
    sr = metadata.get("spatialReference") or extent.get("spatialReference") or {}
    wkid = sr.get("latestWkid") or sr.get("wkid")
    if wkid in (102100, 102113):
        wkid = 3857
    if type(wkid) is not int:
        raise NaipPlanError("Service grid has no supported WKID; use explicit mode.")

    crs = CRS.from_epsg(wkid)
    if not crs.is_projected or len(crs.axis_info) < 2 or any(
        axis.unit_conversion_factor != 1.0 for axis in crs.axis_info[:2]
    ):
        raise NaipPlanError("Service grid is not projected in meters; use explicit mode.")

    x, y = metadata.get("pixelSizeX"), metadata.get("pixelSizeY")
    if any(
        type(value) not in (int, float) or not math.isfinite(value) or value <= 0
        for value in (x, y)
    ) or not math.isclose(x, y, rel_tol=1e-6, abs_tol=0.0):
        raise NaipPlanError("Service did not report square pixel spacing; use explicit mode.")
    return crs, float(x)

def _build_usda_naip_request_groups(
    plan: GridPlan, *, bands: int, bytes_per_sample: int, pixel_type: str
) -> list[dict]:
    manifest = build_naip_batch_manifest(
        plan, bytes_per_pixel=bands * bytes_per_sample
    )
    endpoint = SOURCES["usda_naip_conus"][0].rstrip("/") + "/exportImage"
    mosaic_rule = json.dumps(
        {"mosaicMethod": "esriMosaicNorthwest"}, separators=(",", ":")
    )
    groups = []
    segment = None
    max_segment_bytes = 32 * 1024**2

    for batch in manifest["batches"]:
        for tile in batch["tiles"]:
            window = tile["request_window"]
            tile_bytes = tile["requested_pixel_bytes"]
            if tile_bytes > max_segment_bytes:
                raise NaipPlanError("A tile exceeds the segment byte ceiling.")

            if (
                segment is None
                or segment["request_count"] == 4
                or segment["requested_pixel_bytes"] + tile_bytes > max_segment_bytes
            ):
                segment = {
                    "segment_number": len(groups) + 1,
                    "request_count": 0,
                    "requested_pixel_bytes": 0,
                    "requests": [],
                }
                groups.append(segment)

            width = window["width_px"]
            height = window["height_px"]
            segment["requests"].append({
                "tile_id": tile["tile_id"],
                "method": "GET",
                "url": endpoint,
                "query": {
                    "f": "image",
                    "bbox": ",".join(repr(float(v)) for v in window["bounds_wsen"]),
                    "bboxSR": "5070",
                    "imageSR": "5070",
                    "size": f"{width},{height}",
                    "format": "tiff",
                    "pixelType": pixel_type,
                    "interpolation": "RSP_BilinearInterpolation",
                    "mosaicRule": mosaic_rule,
                },
                "expected_uncompressed_pixel_bytes": tile_bytes,
                "request_window": window,
                "delivery_window": tile["delivery_window"],
            })
            segment["request_count"] += 1
            segment["requested_pixel_bytes"] += tile_bytes

    return groups

def build_naip_export_plan(
    outputs_root: Path,
    request: NaipExportPlanRequest,
    *,
    include_full_grid_draft: bool = False,
) -> dict:
    stage = "validate_inputs"
    try:
        if (request.pixel_size_m is not None) != (request.resolution_mode == "explicit"):
            raise NaipPlanError("Provide pixel_size_m in explicit mode only.")
        boundary, fingerprint = _load_boundary(outputs_root, request.boundary_filename)
        boundary_confirmation = {"status": "not_supplied"}

        if request.confirmation_id is not None:
            # Local import: the confirmation module uses this module's boundary loader.
            from naip_boundary_confirmation import require_confirmed_boundary

            try:
                confirmed_boundary_sha256 = require_confirmed_boundary(
                    outputs_root,
                    request.confirmation_id,
                    request.boundary_filename,
                    fingerprint,
                )
            except (OSError, ValueError):
                boundary_confirmation = {
                    "status": "not_matched",
                    "message": (
                        "The confirmation is unavailable, invalid, or does not match "
                        "the saved boundary. This result is an unconfirmed preview."
                    ),
                }
            else:
                boundary_confirmation = {
                    "status": "matched",
                    "confirmation_id": request.confirmation_id,
                }

        url, year_note = SOURCES[request.source_id]

        stage = "read_service_metadata"
        metadata = _read_metadata(url)
        max_width = metadata.get("maxImageWidth")
        max_height = metadata.get("maxImageHeight")
        bands = metadata.get("bandCount")
        if any(type(n) is not int or n <= 0 for n in (max_width, max_height, bands)):
            raise NaipPlanError("Service must report positive width, height, and band limits.")
        pixel_type = metadata.get("pixelType")
        bytes_per_sample = {"U8": 1, "U16": 2}.get(pixel_type) if isinstance(
            pixel_type, str
        ) else None
        if bytes_per_sample is None:
            raise NaipPlanError("Service pixel type is missing or unsupported for sizing.")

        stage = "plan_grid"
        if request.resolution_mode == "service_spacing":
            crs, size = _service_grid(metadata)
        else:
            crs, size = CRS.from_epsg(5070), request.pixel_size_m
        projected = boundary.to_crs(crs).iloc[0]
        plan = plan_grid(
            projected,
            pixel_size=size,
            service_max_width=max_width,
            service_max_height=max_height,
            bands=bands,
            bytes_per_sample=bytes_per_sample,
        )

        pair = None
        download_draft = None
        if request.preview_tile_pair:
            stage = "preview_tile_pair"
            pair = preview_naip_tile_pair(
                projected,
                plan,
                service_max_width=max_width,
                service_max_height=max_height,
                bytes_per_pixel=bands * bytes_per_sample,
            )
            if pair["status"] == "preview_only":
                stage = "draft_tile_pair_download"
                download_draft = draft_naip_tile_pair_download(
                    outputs_root,
                    boundary_filename=request.boundary_filename,
                    boundary_sha256=fingerprint,
                    source_id=request.source_id,
                    output_crs=crs,
                    plan=plan,
                    pair=pair,
                    band_count=bands,
                    pixel_type=pixel_type,
                )

        draft_fields = {}
        if include_full_grid_draft:
            if boundary_confirmation["status"] != "matched":
                draft_fields["full_grid_draft_status"] = "confirmation_required"
            elif (
                request.source_id != "usda_naip_conus"
                or request.resolution_mode != "explicit"
            ):
                draft_fields["full_grid_draft_status"] = "unsupported_source_or_grid"
            else:
                from naip_reviewed_plan import build_naip_plan_record

                stage = "build_full_grid_draft"
                record, digest = build_naip_plan_record(
                    boundary_filename=request.boundary_filename,
                    boundary_sha256=fingerprint,
                    confirmed_boundary_sha256=confirmed_boundary_sha256,
                    source_id=request.source_id,
                    grid={
                        "output_crs": crs.to_string(),
                        "origin_west_north": [plan.west, plan.north],
                        "pixel_size_map_m": plan.pixel_size,
                        "width_px": plan.width,
                        "height_px": plan.height,
                        "band_count": bands,
                        "pixel_type": pixel_type,
                    },
                    request_groups=_build_usda_naip_request_groups(
                        plan,
                        bands=bands,
                        bytes_per_sample=bytes_per_sample,
                        pixel_type=pixel_type,
                    ),
                )
                draft_fields = {
                    "full_grid_draft_status": record["status"],
                    "full_grid_draft": record,
                    "full_grid_draft_sha256": digest,
                }

        return {
            "status": (
                "requires_batched_export" if plan.requires_batched_export else "plan_only"
            ),
            "boundary_filename": request.boundary_filename,
            "boundary_sha256": fingerprint,
            "boundary_confirmation": boundary_confirmation,
            **draft_fields,
            "source_id": request.source_id,
            "source_service": url,
            "year_note": year_note,
            "resolution_mode": request.resolution_mode,
            "output_crs": crs.to_string(),
            "pixel_size_map_m": plan.pixel_size,
            "grid_origin_west_north": [plan.west, plan.north],
            "grid_width_px": plan.width,
            "grid_height_px": plan.height,
            "service_max_width_px": max_width,
            "service_max_height_px": max_height,
            "band_count": bands,
            "service_pixel_type": pixel_type,
            "tile_count": len(plan.tiles),
            "tile_pair_preview": pair,
            "tile_pair_download_draft": download_draft,
            "largest_planned_window_width_px": max(t.width for t in plan.tiles),
            "largest_planned_window_height_px": max(t.height for t in plan.tiles),
            "largest_planned_window_pixel_bytes": max(
                t.width * t.height * bands * bytes_per_sample for t in plan.tiles
            ),
            "requested_uncompressed_pixel_bytes": plan.requested_pixel_bytes,
            "single_run_pixel_byte_budget": plan.single_run_pixel_byte_budget,
            "requires_batched_export": plan.requires_batched_export,
            "rectangular_uncompressed_pixel_bytes": plan.rectangular_pixel_bytes,
            "imagery_downloaded": False,
            "coverage_verified": False,
            "warnings": [
                "Service spacing is not native ground resolution or source pixel alignment.",
                "Byte estimates exclude compression, masks, and temporary storage.",
                "The plan does not verify footprint coverage or authorize export.",
            ],
        }

    except NaipScanLimitError as exc:
        return {
            "status": "failed",
            "stage": stage,
            "error": str(exc),
            "boundary_filename": request.boundary_filename,
            "boundary_sha256": fingerprint,
            "source_id": request.source_id,
            "resolution_mode": request.resolution_mode,
            "output_crs": crs.to_string(),
            "diagnostics": exc.diagnostics,
            "imagery_downloaded": False,
            "coverage_verified": False,
        }

    except (httpx.HTTPError, TimeoutError):
        message = "ImageServer metadata request failed; no alternate source was used."
    except (OSError, ValueError, TypeError, KeyError) as exc:
        message = str(exc) if isinstance(exc, NaipPlanError) else (
            f"Unable to complete {stage}: {type(exc).__name__}."
        )
    return {
        "status": "failed",
        "stage": stage,
        "error": message,
        "imagery_downloaded": False,
        "coverage_verified": False,
    }