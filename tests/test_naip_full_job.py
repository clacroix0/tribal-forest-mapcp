from hashlib import sha256

from naip_batch_runner import _json_bytes
from naip_full_job import (
    _fingerprint,
    build_arizona_naip_job,
    inspect_arizona_naip_job,
)


def test_full_job_reconciles_verified_blocked_and_pending(tmp_path):
    def request(tile_id, west):
        return {
            "tile_id": tile_id,
            "delivery_window": {"bounds_wsen": [west, 0, west + 1, 1]},
        }

    complete = request("r0_c0", 0)
    interrupted = request("r0_c1", 1)
    untouched = request("r0_c2", 2)
    groups = [
        {"segment_number": 1, "requests": [complete, interrupted]},
        {"segment_number": 2, "requests": [untouched]},
    ]
    grid = {"output_crs": "EPSG:3857"}
    job, job_sha = build_arizona_naip_job(
        boundary_filename="synthetic.geojson",
        boundary_sha256="a" * 64,
        reviewed_boundary_sha256="a" * 64,
        grid=grid,
        reviewed_grid=grid,
        outputs_root=tmp_path,
        job_name="synthetic_job",
        request_groups=groups,
        reviewed_request_groups_sha256=_fingerprint(groups),
    )

    root = tmp_path / "synthetic_job"
    segment = root / "segment_0001"
    segment.mkdir(parents=True)
    spec = {
        "execution_mode": "full_boundary_arizona_naip_v1",
        "job_sha256": job_sha,
        "segment_number": 1,
        "tile_ids": ["r0_c0", "r0_c1"],
        "requests": [complete, interrupted],
        "destination": str(segment.resolve()),
    }
    plan_bytes = _json_bytes({"version": 1, "run_spec": spec})
    (segment / "plan.json").write_bytes(plan_bytes)

    tile_bytes = b"synthetic TIFF bytes"
    (segment / "r0_c0.tif").write_bytes(tile_bytes)
    (segment / "r0_c0.complete.json").write_bytes(_json_bytes({
        "tile_id": "r0_c0",
        "plan_sha256": sha256(plan_bytes).hexdigest(),
        "tiff_sha256": sha256(tile_bytes).hexdigest(),
        "exterior_pixels": 0,
        "interior_nodata_pixels": 0,
    }))
    (root / ".segment_0001.r0_c1.attempt").write_text(
        "synthetic interrupted attempt\n", encoding="utf-8"
    )

    status = inspect_arizona_naip_job(job, expected_job_sha256=job_sha)
    assert (status["verified"], status["blocked"], status["pending"]) == (1, 1, 1)
    assert status["blocked_windows"] == [{
        "segment_number": 1,
        "tile_id": "r0_c1",
        "bounds_wsen": [1, 0, 2, 1],
        "reason": "Attempt recorded without verified completion.",
    }]
    assert not (root / "segment_0002").exists()

def test_writer_reuses_completed_tile_and_stops_on_block(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pytest
    import naip_batch_runner as runner
    import naip_full_job as full_job
    from naip_full_job import _write_arizona_naip_segment
    from naip_tile_probe import NaipProbeError

    def request(col):
        window = {
            "row_off": 0, "col_off": col,
            "width_px": 1, "height_px": 1,
            "bounds_wsen": [col, 0, col + 1, 1],
        }
        return {
            "tile_id": f"r0_c{col}",
            "request_window": window,
            "delivery_window": dict(window),
            "expected_uncompressed_pixel_bytes": 4,
        }

    groups = [
        {"segment_number": number, "request_count": 1,
         "requested_pixel_bytes": 4, "requests": [request(number - 1)]}
        for number in (1, 2, 3)
    ]
    grid = {"output_crs": "EPSG:3857"}
    job, job_sha = build_arizona_naip_job(
        boundary_filename="synthetic.geojson",
        boundary_sha256="a" * 64,
        reviewed_boundary_sha256="a" * 64,
        grid=grid,
        reviewed_grid=grid,
        outputs_root=tmp_path,
        job_name="synthetic_writer",
        request_groups=groups,
        reviewed_request_groups_sha256=_fingerprint(groups),
    )

    monkeypatch.setattr(
        runner, "write_masked_probe_tile",
        lambda path, tile: path.write_bytes(b"synthetic TIFF"),
    )
    monkeypatch.setattr(runner, "_verify_written_tile", lambda path, tile: None)
    calls = []

    def prepare(req):
        calls.append(req["tile_id"])
        return SimpleNamespace(exterior_pixels=0, interior_nodata_pixels=0)

    def write(number, callback=prepare):
        return _write_arizona_naip_segment(
            job, expected_job_sha256=job_sha,
            segment_number=number, prepare_tile=callback,
        )

    assert write(1)["written_tile_ids"] == ["r0_c0"]
    assert write(1)["reused_tile_ids"] == ["r0_c0"]
    assert calls == ["r0_c0"]

    reconciliations = []
    attempts = []
    original_inspect = full_job.inspect_arizona_naip_job
    lock_path = tmp_path / ".synthetic_writer.writer.lock"

    def count_inspect(*args, **kwargs):
        assert lock_path.is_file()
        reconciliations.append(1)
        return original_inspect(*args, **kwargs)

    def fail(req):
        assert lock_path.is_file()
        attempts.append(req["tile_id"])
        raise NaipProbeError("synthetic transport failure")

    with monkeypatch.context() as patch:
        patch.setattr(full_job, "inspect_arizona_naip_job", count_inspect)
        with pytest.raises(NaipProbeError, match="synthetic transport failure"):
            full_job._write_arizona_naip_segments(
                job,
                expected_job_sha256=job_sha,
                segment_numbers=(1, 2, 3),
                prepare_tile=fail,
            )

    assert reconciliations == [1]
    assert attempts == ["r0_c1"]

def test_full_job_transport_paces_across_segments_and_rejects_changed_boundary(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    import pytest
    import naip_batch_transport_adapter as adapter
    import naip_full_job as full_job
    from naip_tile_probe import NaipProbeError

    destination = tmp_path / "synthetic_transport_job"
    job = {
        "document_type": "mapcp_arizona_naip_full_job_v1",
        "source_id": "az_naip_2023",
        "boundary_filename": "synthetic.geojson",
        "boundary_sha256": "a" * 64,
        "grid": {"output_crs": "EPSG:3857"},
        "destination": str(destination),
        "request_groups": [
            {"segment_number": 1, "requests": [{"tile_id": "r0_c0"}]},
            {"segment_number": 2, "requests": [{"tile_id": "r0_c1"}]},
        ],
    }
    boundary = SimpleNamespace(
        to_crs=lambda crs: SimpleNamespace(iloc=["synthetic geometry"])
    )
    monkeypatch.setattr(adapter, "_grid_transform", lambda grid: None)
    monkeypatch.setattr(
        adapter,
        "_prepare_arizona_naip_response",
        lambda request, *, fetch, **kwargs: fetch(
            "synthetic", {"tile_id": request["tile_id"]},
            adapter.MAX_BODY_BYTES_PER_TILE,
        ),
    )

    now = [0.0]
    starts = []
    writes = []

    def wait(seconds):
        now[0] += seconds

    def fetch(url, query, cap):
        assert cap == 24 * 1024**2
        starts.append((query["tile_id"], now[0]))
        return b"synthetic"

    def writer(job, *, expected_job_sha256, segment_numbers, prepare_tile):
        writes.append(tuple(segment_numbers))
        for number in segment_numbers:
            prepare_tile(job["request_groups"][number - 1]["requests"][0])

    monkeypatch.setattr(full_job, "_write_arizona_naip_segments", writer)

    def run(boundary_sha):
        monkeypatch.setattr(
            adapter, "_load_boundary", lambda root, filename: (boundary, boundary_sha)
        )
        return adapter._run_arizona_full_job_transport(
            job,
            expected_job_sha256=full_job._fingerprint(job),
            segment_numbers=(1, 2),
            boundary_root=tmp_path,
            min_start_interval_seconds=2.0,
            fetch=fetch,
            clock=lambda: now[0],
            wait=wait,
        )

    with pytest.raises(NaipProbeError, match="Boundary fingerprint differs"):
        run("b" * 64)
    assert writes == []
    assert starts == []
    assert not destination.exists()

    run("a" * 64)
    assert writes == [(1, 2)]
    assert starts == [("r0_c0", 0.0), ("r0_c1", 2.0)]