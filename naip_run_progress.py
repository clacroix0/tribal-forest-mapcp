"""Read-only progress counts for a local NAIP run folder (segment layout)."""

import re
from pathlib import Path

_TILE_ID = re.compile(r"r[0-9]{1,12}_c[0-9]{1,12}")


def _regular(path):
    return path.is_file() and not path.is_symlink() and not path.is_junction()


def count_naip_run_progress(run_dir, segments):
    """segments maps segment number to the planned tile IDs for that segment."""
    run_dir = Path(run_dir)
    for number, tile_ids in segments.items():
        if type(number) is not int or not 1 <= number <= 9999:
            raise ValueError("Invalid segment number in plan.")
        if any(_TILE_ID.fullmatch(tile_id) is None for tile_id in tile_ids):
            raise ValueError("Invalid tile ID in plan.")
    if run_dir.is_symlink() or run_dir.is_junction():
        raise ValueError("Run directory must not be a link or junction.")

    present = run_dir.is_dir()
    expected = sum(len(tile_ids) for tile_ids in segments.values())
    published = 0
    segments_complete = 0
    if present:
        for number, tile_ids in segments.items():
            folder = run_dir / f"segment_{number:04d}"
            if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
                continue
            done = sum(
                1
                for tile_id in tile_ids
                if _regular(folder / f"{tile_id}.tif")
                and _regular(folder / f"{tile_id}.complete.json")
            )
            published += done
            if done == len(tile_ids):
                segments_complete += 1
    return {
        "run_directory_present": present,
        "expected_segments": len(segments),
        "segments_complete": segments_complete,
        "expected_tiles": expected,
        "tiles_with_tiff_and_receipt": published,
        "tiles_remaining": expected - published,
    }