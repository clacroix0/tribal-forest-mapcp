"""Start one approved full USDA NAIP run in the background for the MCP server."""

import json
import os
import threading
import time
from pathlib import Path

from approve_naip_start import approval_status
from naip_export import _load_boundary
from naip_reviewed_plan import load_naip_plan_draft
from naip_tile_probe import NaipProbeError
from naip_usda_preflight import preflight_usda_naip
from naip_usda_tile_adapter import prepare_usda_naip_tile
from run_naip_usda_full import review_full_run, run_verified_segments
from run_naip_usda_tile1 import ONE_TILE_MAX_BODY_BYTES, fetch_one_tile_body
from naip_batch_runner import inspect_local_naip_tiles, run_local_naip_tiles

PAUSE_SECONDS = 1.0
_ACTIVE = threading.Lock()


def make_paced_fetch(fetch_body, *, pause=PAUSE_SECONDS,
                     clock=time.monotonic, sleep=time.sleep):
    """Wait `pause` seconds after the previous request finished, across segments."""
    last_end = None

    def fetch(request):
        nonlocal last_end
        if last_end is not None:
            wait = pause - (clock() - last_end)
            if wait > 0:
                sleep(wait)
        try:
            return fetch_body(request)
        finally:
            last_end = clock()

    return fetch


def _status_path(root, destination_id):
    return Path(root) / f"{destination_id}_full_run1.status.json"


def _write_status(path, payload):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(temp, path)


def read_run_status(root, destination_id):
    path = _status_path(root, destination_id)
    try:
        with path.open(encoding="utf-8") as stream:
            text = stream.read(4097)
        if len(text) > 4096:
            return {"status": "unreadable"}
        saved = json.loads(text)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"status": "unreadable"}
    return {key: saved.get(key) for key in ("status", "error_type", "detail")}


def run_and_record(status_path, job):
    """Run `job`, record the outcome, and always release the one-run lock."""
    try:
        job()
        _write_status(status_path, {"status": "completed_all_tiles_verified_locally"})
    except Exception as exc:
        detail = (
            str(exc)[:300]
            if isinstance(exc, (NaipProbeError, ValueError, RuntimeError))
            else None
        )
        _write_status(status_path, {
            "status": "stopped",
            "error_type": type(exc).__name__,
            "detail": detail,
        })
    finally:
        _ACTIVE.release()


def start_full_run(outputs_root, plan_id, sha256, *, fetch_body=fetch_one_tile_body):
    root = Path(outputs_root).resolve()
    review = review_full_run(root, plan_id, sha256)
    report = preflight_usda_naip(root, plan_id, sha256)
    if approval_status(root, report) != "matched":
        raise ValueError("No matching recorded approval for this plan. Nothing started.")

    draft = load_naip_plan_draft(
        root / "naip_review_drafts", plan_id, expected_sha256=sha256
    )
    boundary, _ = _load_boundary(root, draft["boundary_filename"])
    projected = boundary.to_crs("EPSG:5070").iloc[0]
    run_dir = root / f"{draft['destination_id']}_full_run1"
    status_path = _status_path(root, draft["destination_id"])

    if not _ACTIVE.acquire(blocking=False):
        raise RuntimeError("Another NAIP run is already active. Nothing started.")
    try:
        run_dir.mkdir(exist_ok=False)
        _write_status(status_path, {"status": "running"})
        paced = make_paced_fetch(fetch_body)

        def prepare_request(request):
            return prepare_usda_naip_tile(
                request,
                grid=draft["grid"],
                projected_boundary=projected,
                body=paced(request),
                max_body_bytes=ONE_TILE_MAX_BODY_BYTES,
                reject_blank_visible=True,
            )

        def job():
            run_verified_segments(
                run_dir, draft=draft, draft_sha256=sha256,
                prepare_request=prepare_request,
            )

        threading.Thread(
            target=run_and_record, args=(status_path, job), daemon=True
        ).start()
    except BaseException:
        _ACTIVE.release()
        raise

    return {
        "status": "started",
        "plan_id": plan_id,
        "run_folder": run_dir.name,
        "expected_segments": review["segment_count"],
        "expected_tiles": review["tile_count"],
        "policy": "1 attempt per tile, no retry, 15 s timeout, 9 MiB cap, 1 s pause, stop at first failure",
        "plan_blockers_still_shown": review["preflight_blockers"],
        "coverage_verified": False,
        "note": "Track with check_naip_export_progress. Closing the MCP client stops the run.",
    }

def _recently_written(run_dir, seconds=120.0, now=time.time):
    newest = max(
        (p.stat().st_mtime for p in Path(run_dir).rglob("*") if p.is_file()),
        default=0.0,
    )
    return now() - newest < seconds

class NaipTileStageError(RuntimeError):
    pass

def resume_verified_segments(run_dir, *, draft, draft_sha256, prepare_request):
    """Resume in an existing run folder: reuse verified tiles, fetch only the rest."""
    if run_dir.is_symlink() or run_dir.is_junction() or not run_dir.is_dir():
        raise ValueError("Expected an existing run directory.")

    reused = 0
    written = 0
    for group in draft["request_groups"]:
        number = group["segment_number"]
        requests = group["requests"]
        by_id = {request["tile_id"]: request for request in requests}
        run_spec = {
            "execution_mode": "attended_usda_full_run",
            "draft_sha256": draft_sha256,
            "segment_number": number,
            "tile_ids": list(by_id),
            "requests": requests,
        }
        segment_dir = run_dir / f"segment_{number:04d}"
        if segment_dir.is_symlink() or segment_dir.is_junction():
            raise ValueError("Segment directory must not be a link or junction.")
        segment_dir.mkdir(exist_ok=True)

        failed_tile = None

        def prepare_tile(tile_id):
            nonlocal failed_tile
            if failed_tile is not None:
                raise RuntimeError(f"Stopped after tile {failed_tile} failed.")
            try:
                return prepare_request(by_id[tile_id])
            except NaipProbeError:
                failed_tile = tile_id
                raise

            except NaipTileStageError as error:
                failed_tile = tile_id
                raise RuntimeError(
                    f"Segment {number}: tile {tile_id}: {error}"
                ) from None

            except Exception as error:
                failed_tile = tile_id
                raise RuntimeError(
                    f"Segment {number}: tile {tile_id} failed: "
                    f"{type(error).__name__}."
                ) from None

        outcome = run_local_naip_tiles(
            segment_dir, run_spec=run_spec, prepare_tile=prepare_tile
        )
        if failed_tile is not None:
            raise RuntimeError(f"Segment {number}: stopped at tile {failed_tile}.")

        inspection = inspect_local_naip_tiles(segment_dir, run_spec=run_spec)
        if (
            inspection["verified"] != run_spec["tile_ids"]
            or inspection["pending"]
            or inspection["blocked"]
        ):
            raise RuntimeError(f"Segment {number}: not all planned tiles verified.")
        reused += len(outcome["reused_tile_ids"])
        written += len(outcome["written_tile_ids"])

    return {"reused": reused, "written": written}


def resume_full_run(outputs_root, plan_id, sha256, *, fetch_body=fetch_one_tile_body):
    root = Path(outputs_root).resolve()
    report = preflight_usda_naip(root, plan_id, sha256)
    if report["workload"] is None:
        raise ValueError(f"Preflight could not build a workload: {report['blockers']}")
    if approval_status(root, report) != "matched":
        raise ValueError("No matching recorded approval for this plan. Nothing started.")

    draft = load_naip_plan_draft(
        root / "naip_review_drafts", plan_id, expected_sha256=sha256
    )
    if report["proposed_destination_id"] != draft["destination_id"]:
        raise ValueError("Proposed destination does not match the saved draft.")
    boundary, boundary_sha256 = _load_boundary(root, draft["boundary_filename"])
    if boundary_sha256 != draft["boundary_sha256"]:
        raise ValueError("Current boundary does not match the saved draft.")

    run_dir = root / f"{draft['destination_id']}_full_run1"
    if run_dir.is_symlink() or run_dir.is_junction() or not run_dir.is_dir():
        raise ValueError("No existing run folder to resume. Nothing started.")
    if _recently_written(run_dir):
        raise ValueError(
            "Files were written in the last 2 minutes; a run may still be active. "
            "Nothing started."
        )

    projected = boundary.to_crs("EPSG:5070").iloc[0]
    status_path = _status_path(root, draft["destination_id"])
    if not _ACTIVE.acquire(blocking=False):
        raise RuntimeError("Another NAIP run is already active. Nothing started.")
    try:
        _write_status(status_path, {"status": "running"})
        paced = make_paced_fetch(fetch_body)

        def prepare_request(request):
            try:
                body = paced(request)
            except NaipProbeError:
                raise
            except Exception as error:
                raise NaipTileStageError(
                    f"USDA tile fetch failed ({type(error).__name__})."
                ) from None

            try:
                return prepare_usda_naip_tile(
                    request,
                    grid=draft["grid"],
                    projected_boundary=projected,
                    body=body,
                    max_body_bytes=ONE_TILE_MAX_BODY_BYTES,
                    reject_blank_visible=True,
                )
            except NaipProbeError:
                raise
            except Exception as error:
                raise NaipTileStageError(
                    f"Tile preparation or imagery QC failed ({type(error).__name__})."
                ) from None

        def job():
            resume_verified_segments(
                run_dir, draft=draft, draft_sha256=sha256,
                prepare_request=prepare_request,
            )

        threading.Thread(
            target=run_and_record, args=(status_path, job), daemon=True
        ).start()
    except BaseException:
        _ACTIVE.release()
        raise

    return {
        "status": "resumed",
        "plan_id": plan_id,
        "run_folder": run_dir.name,
        "note": (
            "Verified tiles are reused with no new request; only unfinished tiles "
            "are fetched. Track with check_naip_export_progress."
        ),
        "coverage_verified": False,
    }