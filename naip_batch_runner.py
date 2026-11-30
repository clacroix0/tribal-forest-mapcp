"""Local single-writer restart logic for validated NAIP tiles."""

from hashlib import sha256
import json
from pathlib import Path
import re

from naip_tile_probe import NaipProbeError, write_masked_probe_tile
from naip_tile_probe_executor import _verify_written_tile


def _json_bytes(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha256_file(path):
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _publish_json(path, value):
    pending = path.with_name(path.name + ".pending")
    with pending.open("xb") as stream:
        stream.write(_json_bytes(value))
    pending.rename(path)


def run_local_naip_tiles(run_dir: Path, *, run_spec: dict, prepare_tile) -> dict:
    """Write or resume an exact tile list in an existing controlled directory.

    prepare_tile(tile_id) returns a decoded, validated, clipped MaskedProbeTile.
    The caller owns authorization, input validation, and destination selection.
    This function does not implement transport or concurrent writers.
    """
    tile_ids = run_spec["tile_ids"]
    if (
        not isinstance(tile_ids, list)
        or not tile_ids
        or any(
            not isinstance(tile_id, str)
            or re.fullmatch(r"r[0-9]{1,12}_c[0-9]{1,12}", tile_id) is None
            for tile_id in tile_ids
        )
        or len(set(tile_ids)) != len(tile_ids)
    ):
        raise NaipProbeError("Expected distinct grid-relative tile IDs.")

    identity = {"version": 1, "run_spec": run_spec}
    plan_bytes = _json_bytes(identity)
    plan_sha = sha256(plan_bytes).hexdigest()

    run_dir = Path(run_dir)
    if run_dir.is_symlink() or not run_dir.is_dir():
        raise NaipProbeError("Expected an existing, non-symlink run directory.")

    names = {"plan.json"}
    for tile_id in tile_ids:
        names.update((f"{tile_id}.tif", f"{tile_id}.complete.json"))

    entries = {}
    for entry in run_dir.iterdir():
        if entry.name not in names or entry.is_symlink() or not entry.is_file():
            raise NaipProbeError(f"Unexpected run entry: {entry.name}")
        entries[entry.name] = entry

    plan_path = run_dir / "plan.json"
    if "plan.json" in entries:
        if plan_path.read_bytes() != plan_bytes:
            raise NaipProbeError("Saved run plan differs from the requested plan.")
    elif entries:
        raise NaipProbeError("Run artifacts exist without a saved plan.")
    else:
        _publish_json(plan_path, identity)

    # Check all existing artifacts before fetching any unfinished tile.
    completed = {}
    for tile_id in tile_ids:
        tif = entries.get(f"{tile_id}.tif")
        receipt = entries.get(f"{tile_id}.complete.json")
        if tif is None and receipt is None:
            continue
        if tif is None or receipt is None:
            raise NaipProbeError(f"Incomplete artifact pair for {tile_id}.")
        try:
            record = json.loads(receipt.read_bytes())
        except (ValueError, UnicodeError) as exc:
            raise NaipProbeError(f"Invalid completion record for {tile_id}.") from exc
        if (
            not isinstance(record, dict)
            or record.get("tile_id") != tile_id
            or record.get("plan_sha256") != plan_sha
            or record.get("tiff_sha256") != _sha256_file(tif)
            or any(
                type(record.get(key)) is not int or record[key] < 0
                for key in ("exterior_pixels", "interior_nodata_pixels")
            )
        ):
            raise NaipProbeError(f"Completion verification failed for {tile_id}.")
        completed[tile_id] = record

    reused = list(completed)
    written = []
    for tile_id in tile_ids:
        if tile_id in completed:
            continue

        tile = prepare_tile(tile_id)
        tif = run_dir / f"{tile_id}.tif"
        pending_tif = run_dir / f"{tile_id}.pending.tif"
        receipt = run_dir / f"{tile_id}.complete.json"

        write_masked_probe_tile(pending_tif, tile)
        _verify_written_tile(pending_tif, tile)
        record = {
            "tile_id": tile_id,
            "plan_sha256": plan_sha,
            "tiff_sha256": _sha256_file(pending_tif),
            "exterior_pixels": tile.exterior_pixels,
            "interior_nodata_pixels": tile.interior_nodata_pixels,
        }
        pending_tif.rename(tif)
        _publish_json(receipt, record)
        completed[tile_id] = record
        written.append(tile_id)

    return {
        "reused_tile_ids": reused,
        "written_tile_ids": written,
        "tiles": [completed[tile_id] for tile_id in tile_ids],
    }