"""Import one user-supplied boundary for local GFE use. No network access."""

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd

from naip_export import NaipExportPlanRequest, _load_boundary
from shapely.geometry import mapping

LABEL = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*")
ALLOWED_SUFFIXES = {".geojson", ".json", ".shp"}
MAX_SOURCE_BYTES = 50 * 1024 * 1024
ACRES_PER_SQ_M = 1 / 4046.8564224


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def import_boundary(source_path, label, outputs_root):
    source = Path(source_path)
    if source.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError("Use a .geojson, .json, or .shp file.")
    if source.is_symlink() or not source.is_file():
        raise ValueError("Source must be an existing regular file.")
    if source.stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError("Source file exceeds the 50 MB limit.")
    if not LABEL.fullmatch(label) or len(label) > 60:
        raise ValueError("Label: lowercase letters, digits, underscores, max 60.")
    if Path(outputs_root).is_symlink() or not Path(outputs_root).is_dir():
        raise ValueError("Outputs folder must exist and not be a symlink.")
    root = Path(outputs_root).resolve(strict=True)

    frame = gpd.read_file(source)
    if len(frame) != 1:
        raise ValueError(
            f"Expected exactly one feature; found {len(frame)}. "
            "Select or dissolve to one feature in ArcGIS Pro first."
        )
    if frame.crs is None:
        raise ValueError("Source has no CRS. Do not guess it; add the .prj or CRS.")
    geometry = frame.geometry.iloc[0]
    if geometry is None or geometry.is_empty:
        raise ValueError("Boundary geometry is missing or empty.")
    if geometry.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError("Boundary must be a polygon or multipolygon.")
    if not geometry.is_valid:
        raise ValueError("Boundary geometry is invalid. Repair it first.")

    lonlat = frame.to_crs(4326)
    west, south, east, north = (float(v) for v in lonlat.total_bounds)
    if not (-125 < west < east < -66 and 24 < south < north < 50):
        raise ValueError("Boundary is outside the CONUS scope of this workflow.")
    acres = float(frame.to_crs(5070).geometry.area.iloc[0]) * ACRES_PER_SQ_M

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    name = f"{label}_{stamp}.geojson"
    NaipExportPlanRequest(
        boundary_filename=name,
        source_id="usda_naip_conus",
        resolution_mode="service_spacing",
    )
    target = root / name
    sidecar = root / f"{Path(name).stem}_source.json"
    if target.exists() or sidecar.exists():
        raise ValueError("Output name already exists. Run again.")

    target_created = False
    sidecar_created = False

    try:
        collection = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {},
                    "geometry": mapping(lonlat.geometry.iloc[0]),
                }
            ],
        }
        with target.open("x", encoding="utf-8") as stream:
            target_created = True
            json.dump(collection, stream)
        _, digest = _load_boundary(root, name)
        record = {
            "document_type": "mapcp_user_supplied_boundary_v1",
            "boundary_filename": name,
            "boundary_sha256": digest,
            "boundary_source": "user_supplied",
            "original_filename": source.name,
            "original_file_sha256": _sha256(source),
            "original_crs": frame.crs.to_string(),
            "feature_count": 1,
            "attributes_retained": False,
            "area_acres_epsg5070": round(acres, 2),
            "imported_at_utc": datetime.now(timezone.utc).isoformat(),
            "provenance_label": (
                "User-supplied boundary. Not verified by Realty. Not a Tribal "
                "approval, ownership or trust determination, or legal boundary."
            ),
            "handling": "Local GFE use only. Keep out of Git and logs.",
        }
        with sidecar.open("x", encoding="utf-8") as stream:
            sidecar_created = True
            json.dump(record, stream, indent=2)
            stream.write("\n")
    except Exception:
        if target_created:
            target.unlink(missing_ok=True)
        if sidecar_created:
            sidecar.unlink(missing_ok=True)
        raise
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Import one user-supplied boundary (GFE only, no network)."
    )
    parser.add_argument("source_path")
    parser.add_argument("--label", required=True)
    parser.add_argument("--outputs", default="outputs")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(import_boundary(args.source_path, args.label, args.outputs), indent=2))
    except (ValueError, OSError) as error:
        print(json.dumps({"status": "not_imported", "message": str(error)}, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()