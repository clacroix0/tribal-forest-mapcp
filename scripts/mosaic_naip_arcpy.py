"""Build an optional NAIP visual-review GeoTIFF using ArcGIS Pro Python."""

import argparse
import math
from pathlib import Path
import shutil
import sys
import re


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_directory", type=Path)
    parser.add_argument("--scope", choices=("trial", "full"), required=True)
    parser.add_argument("--segment", action="append", default=[])
    parser.add_argument("--expected-total", type=int, required=True)
    parser.add_argument("--expected-selected", type=int)
    parser.add_argument("--write", action="store_true", help="Write the previewed output; default is preview only.")
    parser.add_argument("--mosaic-name", help="Optional TIFF name without .tif.")
    args = parser.parse_args()

    if args.mosaic_name is not None:
        if args.scope != "full":
            parser.error("--mosaic-name is only supported for full mosaics.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}", args.mosaic_name):
            parser.error(
                "Use 1–60 letters, digits, underscores, or hyphens, "
                "starting with a letter or digit. Do not include .tif."
            )
        if re.fullmatch(
            r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", args.mosaic_name, re.IGNORECASE
        ):
            parser.error("That mosaic name is reserved by Windows.")
    if args.scope == "trial" and (not args.segment or not args.expected_selected):
        parser.error("Trial requires --segment and a positive --expected-selected.")
    if args.scope == "full" and (args.segment or args.expected_selected is not None):
        parser.error("Full scope does not accept a trial selection.")
    if args.expected_total < 1 or (args.expected_selected is not None and args.expected_selected < 1):
        parser.error("Expected counts must be positive.")

    job = args.job_directory.resolve(strict=True)
    if not job.is_dir():
        raise ValueError(f"Not a run directory: {job}")
    all_tiles = sorted(job.glob("segment_*/r*_c*.tif"))
    if len(all_tiles) != args.expected_total:
        raise ValueError(f"Expected {args.expected_total:,} TIFFs; found {len(all_tiles):,}.")
    segments = set(args.segment)
    if segments - {p.parent.name for p in all_tiles}:
        raise ValueError("A selected segment does not contain matching tiles.")
    tiles = all_tiles if args.scope == "full" else [p for p in all_tiles if p.parent.name in segments]
    if args.scope == "trial" and len(tiles) != args.expected_selected:
        raise ValueError(f"Expected {args.expected_selected:,} trial TIFFs; found {len(tiles):,}.")
    for tile in tiles:
        if tile.is_symlink() or tile.parent.is_symlink() or not tile.is_file():
            raise ValueError(f"Not a regular run tile: {tile}")

    try:
        import arcpy
        from osgeo import gdal
    except (ImportError, RuntimeError) as exc:
        raise RuntimeError(f"Run with authorized ArcGIS Pro Python and GDAL bindings: {exc}") from exc

    out = job.parent / (
        f"{args.mosaic_name}.tif" if args.mosaic_name is not None
        else f"{job.name}_mosaic_{args.scope}.tif"
    )
    if out.exists() or out.is_symlink() or arcpy.Exists(str(out)):
        raise FileExistsError(f"Output already exists: {out}")

    paths = [str(p) for p in tiles]
    def close(a, b):
        return math.isclose(a, b, rel_tol=0, abs_tol=1e-6)

    with gdal.ExceptionMgr():
        reference = None
        for path in paths:
            with gdal.Open(path) as tile:
                gt = tile.GetGeoTransform()
                sr = tile.GetSpatialRef()
                bands = tile.RasterCount
                if not sr or not sr.IsProjected() or bands not in (3, 4) or any(
                    tile.GetRasterBand(i).DataType != gdal.GDT_Byte for i in range(1, bands + 1)
                ):
                    raise ValueError(f"Expected projected 3/4-band unsigned-byte imagery: {path}")
                if gt[1] <= 0 or gt[5] >= 0 or gt[2] != 0 or gt[4] != 0 or not close(gt[1], -gt[5]):
                    raise ValueError(f"Expected north-up square pixels: {path}")
                if reference is None:
                    reference = (sr.Clone(), gt, bands)
                ref_sr, ref_gt, ref_bands = reference
                dx = (gt[0] - ref_gt[0]) / ref_gt[1]
                dy = (gt[3] - ref_gt[3]) / ref_gt[5]
                if not sr.IsSame(ref_sr) or not close(gt[1], ref_gt[1]) or bands != ref_bands or not (
                    close(dx, round(dx)) and close(dy, round(dy))
                ):
                    raise ValueError(f"Tile does not match the run grid: {path}")
        with gdal.BuildVRT("", paths, options=gdal.BuildVRTOptions(strict=True)) as grid:
            width, height, bands = grid.RasterXSize, grid.RasterYSize, grid.RasterCount
            gt = grid.GetGeoTransform()

    raw_bytes = width * height * bands
    free = shutil.disk_usage(out.parent).free
    print(f"Scope: {args.scope}; selected {len(tiles):,} of {len(all_tiles):,} TIFFs.")
    print(f"Grid: {width:,} x {height:,}; {bands} bands; cell size {gt[1]}")
    print(f"Bounds: {gt[0]}, {gt[3] + height * gt[5]}, {gt[0] + width * gt[1]}, {gt[3]}")
    print(f"Raw pixel estimate: {raw_bytes / 2**30:.2f} GiB; free: {free / 2**30:.2f} GiB")
    print(f"Output: {out}")
    print("Tile counts and grid checks do not verify boundary coverage.")
    if free < 2 * raw_bytes:
        raise RuntimeError("Stopped before writing: free space is below the 2x raw-pixel safety estimate.")
    if not args.write:
        print("Preview only. Review these inputs before repeating with --write.")
        return

    sr = arcpy.Describe(paths[0]).spatialReference
    try:
        with arcpy.EnvManager(overwriteOutput=False, extent=None, compression="LZW",
                              resamplingMethod="NEAREST", snapRaster=paths[0]):
            result = arcpy.management.MosaicToNewRaster(
                input_rasters=paths, output_location=str(out.parent),
                raster_dataset_name_with_extension=out.name,
                coordinate_system_for_the_raster=sr, pixel_type="8_BIT_UNSIGNED",
                cellsize=gt[1], number_of_bands=bands, mosaic_method="FIRST",
            )
        print(result.getMessages())
        with gdal.ExceptionMgr(), gdal.Open(str(out)) as raster:
            got = (raster.RasterXSize, raster.RasterYSize, raster.RasterCount)
            out_sr = raster.GetSpatialRef()
            if got != (width, height, bands) or not out_sr or not out_sr.IsSame(ref_sr) or not all(
                close(a, b) for a, b in zip(raster.GetGeoTransform(), gt)
            ):
                raise RuntimeError("Output dimensions, bands, CRS, or grid differ from preview.")
    except Exception:
        print(f"Mosaic did not pass verification. Do not use any partial output at {out}.", file=sys.stderr)
        raise
    print(f"Created and checked raster metadata: {out}")
    print("Open in ArcGIS Pro for visual review. Not a boundary-coverage certification.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
