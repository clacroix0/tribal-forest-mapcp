import numpy as np
import pytest
import rasterio
from affine import Affine
from rasterio.io import MemoryFile
from shapely.geometry import Polygon, box

from naip_tile_probe import (
    NaipProbeError,
    validate_naip_tile_pair,
    write_masked_probe_tile,
)


def window(col, width):
    return {"col_off": col, "row_off": 0, "width_px": width, "height_px": 4}


@pytest.fixture
def draft():
    return {
        "document_type": "mapcp_naip_tile_pair_download_draft_v1",
        "grid": {
            "output_crs": "EPSG:3857",
            "origin_west_north": [0, 4],
            "pixel_size_map_m": 1.0,
        },
        "expected_band_count": 4,
        "expected_pixel_type": "U8",
        "overlap": window(3, 2),
        "requests": [
            {
                "side": "left",
                "request_window": window(0, 5),
                "delivery_window": window(0, 4),
            },
            {
                "side": "right",
                "request_window": window(3, 5),
                "delivery_window": window(4, 4),
            },
        ],
    }


def make_tiff(col, *, change=None, invalid=(), crs="EPSG:3857",
              bands=4, dtype="uint8", width=5, spacing=1):
    values = np.arange(col, col + width, dtype=dtype)
    pixels = np.broadcast_to(values, (bands, 4, width)).copy()
    valid = np.full((4, width), 255, dtype="uint8")
    if change is not None:
        band, row, column = change
        pixels[band, row, column] += 1
    for row, column in invalid:
        valid[row, column] = 0
    with MemoryFile() as memory:
        with memory.open(
            driver="GTiff", width=width, height=4, count=bands, dtype=dtype,
            crs=crs, transform=Affine(spacing, 0, col, 0, -spacing, 4),
        ) as dst:
            dst.write(pixels)
            dst.write_mask(valid)
        return memory.read()


@pytest.mark.parametrize(
    ("right_options", "message"),
    [
        ({"col": 4}, "alignment"),
        ({"col": 3, "spacing": 2}, "alignment"),
        ({"col": 3, "crs": "EPSG:5070"}, "CRS"),
        ({"col": 3, "width": 4}, "dimensions"),
        ({"col": 3, "bands": 3}, "band count or pixel type"),
        ({"col": 3, "dtype": "uint16"}, "band count or pixel type"),
    ],
)
def test_rejects_mismatched_tiff(draft, right_options, message):
    with pytest.raises(NaipProbeError, match=message):
        validate_naip_tile_pair(
            draft, box(0, 0, 8, 4), make_tiff(0), make_tiff(**right_options),
        )


def test_trims_masks_hole_and_exterior_but_preserves_valid_zero(draft):
    boundary = Polygon(
        [(0, 0), (7, 0), (7, 4), (0, 4)],
        holes=[[(1, 1), (2, 1), (2, 2), (1, 2)]],
    )
    result = validate_naip_tile_pair(
        draft, boundary, make_tiff(0), make_tiff(3, invalid=[(0, 2)]),
    )
    left, right = result.tiles
    assert result.overlap["status"] == "shared_valid_pixels_match"
    assert result.overlap["valid_in_both_pixels"] == 8
    assert left.pixels.shape == right.pixels.shape == (4, 4, 4)
    assert right.transform.c == 4
    assert left.valid[0, 0] and np.all(left.pixels[:, 0, 0] == 0)
    assert not left.valid[2, 1]  # Polygon hole.
    assert left.exterior_pixels == 1
    assert not right.valid[:, 3].any()  # Beyond the polygon's east edge.
    assert right.exterior_pixels == 4
    assert right.interior_nodata_pixels == 1
    assert np.all(right.pixels[:, 1, 0] == 4)


def test_reports_mask_and_value_differences_separately(draft):
    result = validate_naip_tile_pair(
        draft, box(0, 0, 8, 4), make_tiff(0),
        make_tiff(3, change=(2, 0, 0), invalid=[(1, 1)]),
    )
    assert result.overlap["status"] == "differences_detected"
    assert result.overlap["valid_in_both_pixels"] == 7
    assert result.overlap["validity_mask_difference_pixels"] == 1
    assert result.overlap["pixel_value_difference_pixels"] == 1


def test_overlap_with_no_shared_valid_pixels_is_inconclusive(draft):
    left_invalid = [(row, col) for row in range(4) for col in (3, 4)]
    right_invalid = [(row, col) for row in range(4) for col in (0, 1)]
    result = validate_naip_tile_pair(
        draft, box(0, 0, 8, 4),
        make_tiff(0, invalid=left_invalid),
        make_tiff(3, invalid=right_invalid),
    )
    assert result.overlap["status"] == "inconclusive_no_shared_valid_pixels"
    assert result.overlap["valid_in_both_pixels"] == 0
    assert result.overlap["invalid_in_both_pixels"] == 8

def test_masked_geotiffs_round_trip_without_losing_valid_zero(draft, tmp_path):
    boundary = Polygon(
        [(0, 0), (7, 0), (7, 4), (0, 4)],
        holes=[[(1, 1), (2, 1), (2, 2), (1, 2)]],
    )
    result = validate_naip_tile_pair(
        draft, boundary, make_tiff(0), make_tiff(3, invalid=[(0, 2)]),
    )
    left_path = tmp_path / "left_masked.tif"
    right_path = tmp_path / "right_masked.tif"

    for path, tile in zip((left_path, right_path), result.tiles, strict=True):
        write_masked_probe_tile(path, tile)

        with rasterio.open(path) as src:
            assert src.driver == "GTiff"
            assert src.compression.value.lower() == "deflate"
            assert src.crs == tile.crs
            assert src.transform == tile.transform
            assert (src.count, src.height, src.width) == tile.pixels.shape
            assert src.dtypes == ("uint8",) * 4
            assert src.nodata is None
            np.testing.assert_array_equal(src.read(), tile.pixels)
            expected_mask = tile.valid.astype("uint8") * 255
            np.testing.assert_array_equal(src.dataset_mask(), expected_mask)
            np.testing.assert_array_equal(
                src.read_masks(),
                np.broadcast_to(expected_mask, tile.pixels.shape),
            )

    with rasterio.open(left_path) as left, rasterio.open(right_path) as right:
        assert left.bounds.right == pytest.approx(right.bounds.left)
        assert left.bounds.top == pytest.approx(right.bounds.top)
        assert left.bounds.bottom == pytest.approx(right.bounds.bottom)

        assert np.all(left.read()[:, 0, 0] == 0)
        assert left.dataset_mask()[0, 0] == 255  # Valid zero.
        assert left.dataset_mask()[2, 1] == 0    # Polygon hole.
        assert right.dataset_mask()[0, 1] == 0   # Source NoData inside boundary.
        assert not right.dataset_mask()[:, 3].any()  # Outside boundary.

    original = left_path.read_bytes()
    with pytest.raises(NaipProbeError, match="refusing to overwrite"):
        write_masked_probe_tile(left_path, result.tiles[0])
    assert left_path.read_bytes() == original
    assert {path.name for path in tmp_path.iterdir()} == {
        "left_masked.tif", "right_masked.tif",
    }