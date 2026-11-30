"""Offline validation and masking for a MapCP NAIP two-tile probe."""

from dataclasses import dataclass
from pathlib import Path

import rasterio
import numpy as np
from affine import Affine
from rasterio.crs import CRS
from rasterio.errors import RasterioError
from rasterio.features import geometry_mask
from rasterio.io import MemoryFile


class NaipProbeError(ValueError):
    """The probe input or returned raster does not match the reviewed draft."""


@dataclass(frozen=True)
class MaskedProbeTile:
    side: str
    pixels: np.ndarray       # (bands, rows, columns)
    valid: np.ndarray        # True where inside the boundary and source-valid
    transform: Affine
    crs: CRS
    exterior_pixels: int
    interior_nodata_pixels: int


@dataclass(frozen=True)
class ProbeResult:
    overlap: dict
    tiles: tuple[MaskedProbeTile, MaskedProbeTile]


def _grid_transform(grid: dict) -> Affine:
    west, north = grid["origin_west_north"]
    size = grid["pixel_size_map_m"]
    if not np.isfinite([west, north, size]).all() or size <= 0:
        raise NaipProbeError("Draft grid has an invalid origin or spacing.")
    return Affine(size, 0, west, 0, -size, north)


def _window_slices(inner: dict, outer: dict) -> tuple[slice, slice]:
    row = inner["row_off"] - outer["row_off"]
    col = inner["col_off"] - outer["col_off"]
    height, width = inner["height_px"], inner["width_px"]
    if (
        row < 0 or col < 0 or height < 1 or width < 1
        or row + height > outer["height_px"]
        or col + width > outer["width_px"]
    ):
        raise NaipProbeError("Overlap or delivery window is outside its request.")
    return slice(row, row + height), slice(col, col + width)


def _read_tile(
    data: bytes,
    *,
    side: str,
    window: dict,
    base: Affine,
    crs: CRS,
    bands: int,
    dtype: str,
) -> tuple[np.ndarray, np.ndarray]:
    expected = base @ Affine.translation(window["col_off"], window["row_off"])
    try:
        with MemoryFile(data) as memory, memory.open() as src:
            if src.driver != "GTiff":
                raise NaipProbeError(f"{side}: expected a GeoTIFF.")
            if (src.width, src.height) != (window["width_px"], window["height_px"]):
                raise NaipProbeError(f"{side}: dimensions do not match the request.")
            if src.crs != crs:
                raise NaipProbeError(f"{side}: CRS does not match the request.")
            if src.count != bands or any(value != dtype for value in src.dtypes):
                raise NaipProbeError(f"{side}: band count or pixel type differs.")

            # Compare the affine in expected pixel coordinates, not map meters.
            delta = ~expected @ src.transform
            if not np.allclose(
                tuple(delta)[:6], tuple(Affine.identity())[:6],
                rtol=0.0, atol=1e-6,
            ):
                raise NaipProbeError(f"{side}: grid alignment differs from the request.")

            pixels = src.read()
            valid = np.all(src.read_masks() != 0, axis=0)
            return pixels, valid
    except RasterioError as exc:
        raise NaipProbeError(f"{side}: could not read the returned GeoTIFF.") from exc

def _clip_delivery_window(
    *,
    side: str,
    pixels: np.ndarray,
    source_valid: np.ndarray,
    rows: slice,
    cols: slice,
    window: dict,
    base: Affine,
    crs: CRS,
    projected_boundary,
) -> MaskedProbeTile:
    """Clip a decoded request to its delivery window and boundary."""
    transform = base @ Affine.translation(window["col_off"], window["row_off"])
    inside = geometry_mask(
        [projected_boundary],
        out_shape=(window["height_px"], window["width_px"]),
        transform=transform,
        invert=True,
        all_touched=False,
    )
    source_valid = source_valid[rows, cols]
    valid = inside & source_valid
    clipped = pixels[:, rows, cols].copy()
    clipped[:, ~valid] = 0  # Filler only; the separate mask defines validity.

    return MaskedProbeTile(
        side=side,
        pixels=clipped,
        valid=valid,
        transform=transform,
        crs=crs,
        exterior_pixels=int(np.count_nonzero(~inside)),
        interior_nodata_pixels=int(np.count_nonzero(inside & ~source_valid)),
    )

def validate_naip_tile_pair(
    draft: dict,
    projected_boundary,
    left_tiff: bytes,
    right_tiff: bytes,
) -> ProbeResult:
    """Validate TIFF bytes against a trusted server-generated draft; do no file I/O.

    The caller supplies the boundary in the draft CRS. This function does not
    verify approval, recompute the boundary hash, or accept an execution request.
    """
    if draft.get("document_type") != "mapcp_naip_tile_pair_download_draft_v1":
        raise NaipProbeError("Expected a MapCP two-tile download draft.")
    if (
        projected_boundary is None
        or projected_boundary.geom_type not in ("Polygon", "MultiPolygon")
        or projected_boundary.is_empty
        or not projected_boundary.is_valid
    ):
        raise NaipProbeError("Expected a valid projected boundary polygon.")

    requests = draft["requests"]
    if [item["side"] for item in requests] != ["left", "right"]:
        raise NaipProbeError("Expected exactly one left request and one right request.")

    base = _grid_transform(draft["grid"])
    crs = CRS.from_user_input(draft["grid"]["output_crs"])
    dtype = {"U8": "uint8", "U16": "uint16"}.get(draft["expected_pixel_type"])
    if dtype is None:
        raise NaipProbeError("Unsupported probe pixel type.")
    bands = draft["expected_band_count"]
    overlap_window = draft["overlap"]

    decoded = []
    overlap_data = []
    for item, blob in zip(requests, (left_tiff, right_tiff), strict=True):
        window = item["request_window"]
        overlap_rows, overlap_cols = _window_slices(overlap_window, window)
        delivery_slices = _window_slices(item["delivery_window"], window)
        pixels, valid = _read_tile(
            blob, side=item["side"], window=window, base=base,
            crs=crs, bands=bands, dtype=dtype,
        )
        overlap_data.append((
            pixels[:, overlap_rows, overlap_cols],
            valid[overlap_rows, overlap_cols],
        ))
        decoded.append((item, pixels, valid, delivery_slices))

    (left, left_valid), (right, right_valid) = overlap_data
    shared = left_valid & right_valid
    shared_count = int(np.count_nonzero(shared))
    value_differences = int(np.count_nonzero(shared & np.any(left != right, axis=0)))
    mask_differences = int(np.count_nonzero(left_valid ^ right_valid))
    if mask_differences or value_differences:
        status = "differences_detected"
    elif shared_count == 0:
        status = "inconclusive_no_shared_valid_pixels"
    else:
        status = "shared_valid_pixels_match"

    overlap = {
        "status": status,
        "total_pixels": int(shared.size),
        "valid_in_both_pixels": shared_count,
        "invalid_in_both_pixels": int(np.count_nonzero(~(left_valid | right_valid))),
        "validity_mask_difference_pixels": mask_differences,
        "pixel_value_difference_pixels": value_differences,
    }

    tiles = []
    for item, pixels, source_valid, (rows, cols) in decoded:
        tiles.append(
            _clip_delivery_window(
                side=item["side"],
                pixels=pixels,
                source_valid=source_valid,
                rows=rows,
                cols=cols,
                window=item["delivery_window"],
                base=base,
                crs=crs,
                projected_boundary=projected_boundary,
            )
        )

    return ProbeResult(overlap=overlap, tiles=(tiles[0], tiles[1]))

def write_masked_probe_tile(path: Path, tile: MaskedProbeTile) -> None:
    """Write one lossless GeoTIFF with an internal validity mask."""
    path = Path(path)
    if path.suffix.lower() != ".tif":
        raise NaipProbeError("Probe output must have a .tif extension.")

    bands, height, width = tile.pixels.shape
    if tile.valid.shape != (height, width) or tile.valid.dtype != np.bool_:
        raise NaipProbeError("Probe validity mask does not match the pixel array.")

    # Reserve the filename exclusively so an existing output is never opened
    # in Rasterio's write mode.
    try:
        with path.open("xb"):
            pass
    except FileExistsError as exc:
        raise NaipProbeError("Probe output already exists; refusing to overwrite.") from exc

    try:
        with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                width=width,
                height=height,
                count=bands,
                dtype=tile.pixels.dtype.name,
                crs=tile.crs,
                transform=tile.transform,
                compress="deflate",
                photometric="MINISBLACK",  # Do not infer alpha from a fourth band.
            ) as dst:
                dst.write(tile.pixels)
                dst.write_mask(tile.valid.astype("uint8") * 255)
    except Exception:
        path.unlink(missing_ok=True)
        raise