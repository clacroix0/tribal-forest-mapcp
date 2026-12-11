import os, re, subprocess
from pathlib import Path

from raw_run_paths import resolve_raw_run

RUN_PATTERN = re.compile(r"^rawpatch_[0-9a-fA-F]{8}_v[1-9][0-9]{0,3}_[0-9]{8}T[0-9]{6}_[0-9a-f]{6}$")
DEFAULT_PROPY = r"C:\Program Files\ArcGIS\Pro\bin\Python\Scripts\propy.bat"
SCRIPT = Path(__file__).resolve().parent / "build_review_gdb.py"


def _fail(message):
    return {"status": "failed", "geodatabase_produced": False, "errors": [message]}


def build_review_gdb(outputs_root, raw_run_directory, timeout_s=900):
    if not RUN_PATTERN.fullmatch(raw_run_directory):
        return _fail("raw_run_directory must be a rawpatch run folder name.")
    root = Path(outputs_root).resolve()
    try:
        run = resolve_raw_run(root, raw_run_directory)
    except (OSError, ValueError) as exc:
        return _fail(str(exc))
    if (run / "FAILED_DO_NOT_USE.json").exists():
        return _fail("Cannot build a review geodatabase from a failed raw run.")
    gpkg, qc = run / "raw_cover_type_patches.gpkg", run / "raw_patch_qc.json"
    if not gpkg.is_file() or not qc.is_file():
        return _fail("Run folder is missing the GeoPackage or QC file.")
    target = run / (run.name + "_review.gdb")
    if target.exists():
        return _fail("A review geodatabase already exists; it will not be overwritten.")
    propy = Path(os.environ.get("MAPCP_PROPY", DEFAULT_PROPY))
    if not propy.is_file() or not SCRIPT.is_file():
        return _fail("ArcGIS Pro Python or build_review_gdb.py was not found.")
    try:
        proc = subprocess.run([str(propy), str(SCRIPT), str(gpkg), str(run)],
                              capture_output=True, text=True, timeout=timeout_s, shell=False)
    except subprocess.TimeoutExpired:
        return _fail("Geodatabase build timed out.")
    if proc.returncode != 0 or not target.is_dir():
        return _fail("Geodatabase build failed: " + proc.stderr.strip()[-500:])
    count = proc.stdout.strip().splitlines()[-1].split()[-1]
    return {"status": "complete", "geodatabase_produced": True,
            "geodatabase": target.name, "polygon_count": int(count), "errors": []}