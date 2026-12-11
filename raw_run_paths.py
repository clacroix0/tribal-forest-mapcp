import re
import json
from pathlib import Path

RAW_RUN_ID = re.compile(
    r"rawpatch_[0-9a-fA-F]{8}_v[1-9][0-9]{0,3}_[0-9]{8}T[0-9]{6}_[0-9a-f]{6}"
)
NAMED_FOLDER = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}_Raw_Polygons_"
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{4}Z(?:_[0-9]{2})?"
)


def _refs_directory(root):
    refs = root / ".raw_run_refs"
    if refs.is_symlink() or refs.resolve() != refs:
        raise ValueError("Raw-run lookup directory is not a controlled path.")
    return refs


def create_raw_run_directory(root, run_id, readable_name=None):
    if not RAW_RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid raw-run ID.")
    if readable_name is None:
        folder = Path(root) / run_id
        folder.mkdir(exist_ok=False)
        return folder

    if not NAMED_FOLDER.fullmatch(readable_name):
        raise ValueError(f"Invalid readable raw-run folder name: {readable_name!r}")
    for number in range(1, 100):
        name = readable_name if number == 1 else f"{readable_name}_{number:02d}"
        folder = Path(root) / name
        try:
            folder.mkdir(exist_ok=False)
        except FileExistsError:
            continue
        return folder
    raise FileExistsError("No unused raw-run folder name was available.")


def register_raw_run(root, run_id, folder_name):
    if folder_name == run_id:
        return
    if not RAW_RUN_ID.fullmatch(run_id) or not NAMED_FOLDER.fullmatch(folder_name):
        raise ValueError("Invalid raw-run lookup record.")
    refs = _refs_directory(Path(root).resolve())
    refs.mkdir(exist_ok=True)
    with (refs / f"{run_id}.txt").open("x", encoding="ascii") as stream:
        stream.write(folder_name)


def resolve_raw_run(root, run_id):
    if not isinstance(run_id, str) or not RAW_RUN_ID.fullmatch(run_id):
        raise ValueError("Use the exact returned raw-run ID, never a path.")
    root = Path(root).resolve()
    folder = root / run_id
    if not folder.exists() and not folder.is_symlink():
        ref = _refs_directory(root) / f"{run_id}.txt"
        if ref.is_symlink() or not ref.is_file():
            raise ValueError("No folder was found for this raw-run ID.")
        with ref.open(encoding="ascii") as stream:
            name = stream.read(161)
        if not NAMED_FOLDER.fullmatch(name):
            raise ValueError("Raw-run lookup contains an invalid folder name.")
        folder = root / name
    if folder.is_symlink() or not folder.is_dir() or folder.resolve() != folder:
        raise ValueError("Raw run must be a real directory directly inside outputs.")

    if folder.name != run_id:
        qc_path = folder / "raw_patch_qc.json"
        if qc_path.is_symlink() or not qc_path.is_file():
            raise ValueError("Named raw run is missing its QC file.")
        with qc_path.open("rb") as stream:
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError("Named raw-run QC exceeds the lookup size limit.")
        try:
            qc = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("Named raw-run QC is not valid JSON.") from exc
        if (
            not isinstance(qc, dict)
            or qc.get("raw_run_id") != run_id
            or qc.get("output_directory") != folder.name
        ):
            raise ValueError("Named folder QC does not match the requested raw run.")
    return folder