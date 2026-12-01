"""Decode and clip an in-memory USDA NAIP tile; no transport or writes."""

from math import isclose

from rasterio.crs import CRS

from naip_tile_probe import (
    NaipProbeError,
    _clip_delivery_window,
    _grid_transform,
    _read_tile,
    _window_slices,
)


def _check_window_offsets(window, grid, base):
    row, col = window["row_off"], window["col_off"]
    width, height = window["width_px"], window["height_px"]
    if (
        any(type(value) is not int for value in (row, col, width, height))
        or row < 0 or col < 0 or width <= 0 or height <= 0
        or row + height > grid["height_px"]
        or col + width > grid["width_px"]
    ):
        raise NaipProbeError("Window offsets or dimensions lie outside the saved grid.")

    west, north = base * (col, row)
    east, south = base * (col + width, row + height)
    bounds = window["bounds_wsen"]
    if len(bounds) != 4 or not all(
        isclose(actual, expected, rel_tol=0, abs_tol=base.a * 1e-6)
        for actual, expected in zip(bounds, (west, south, east, north))
    ):
        raise NaipProbeError("Window offsets disagree with its saved bounds.")


def prepare_usda_naip_tile(
    request, *, grid, projected_boundary, body, max_body_bytes,
    reject_blank_visible=False,
):
    """Prepare a tile from a preflight-validated request and an EPSG:5070 boundary.

    The caller owns draft identity, boundary provenance, and transport authorization.
    """
    if (
        type(max_body_bytes) is not int
        or max_body_bytes <= 0
        or not isinstance(body, bytes)
        or not 0 < len(body) <= max_body_bytes
    ):
        raise NaipProbeError("Invalid or oversized USDA response body.")

    if (
        grid["output_crs"] != "EPSG:5070"
        or grid["band_count"] != 4
        or request["query"]["pixelType"] != "U8"
    ):
        raise NaipProbeError("Expected a four-band U8 USDA request in EPSG:5070.")

    if (
        projected_boundary is None
        or projected_boundary.geom_type not in ("Polygon", "MultiPolygon")
        or projected_boundary.is_empty
        or not projected_boundary.is_valid
    ):
        raise NaipProbeError("Expected a valid projected boundary polygon.")

    tile_id = request["tile_id"]
    window = request["request_window"]
    delivery = request["delivery_window"]
    base = _grid_transform(grid)
    crs = CRS.from_epsg(5070)
    _check_window_offsets(window, grid, base)
    _check_window_offsets(delivery, grid, base)
    rows, cols = _window_slices(delivery, window)

    pixels, source_valid = _read_tile(
        body, side=tile_id, window=window, base=base, crs=crs,
        bands=4, dtype="uint8",
    )
    tile = _clip_delivery_window(
        side=tile_id, pixels=pixels, source_valid=source_valid,
        rows=rows, cols=cols, window=delivery, base=base, crs=crs,
        projected_boundary=projected_boundary,
    )
    if tile.interior_nodata_pixels:
        raise NaipProbeError(f"{tile_id}: USDA tile contains interior NoData.")

    if reject_blank_visible:
        if not tile.valid.any():
            raise NaipProbeError(f"{tile_id}: USDA tile has no valid delivery pixels.")
        if not tile.pixels[:3, tile.valid].any():
            raise NaipProbeError(
                f"{tile_id}: USDA tile is all zero in bands 1–3 "
                "over valid delivery pixels."
            )
    
    return tile