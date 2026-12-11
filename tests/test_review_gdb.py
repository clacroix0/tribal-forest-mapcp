import subprocess

import review_gdb as g

RUN = "rawpatch_184e75b5_v2_20261203T155450_25857b"


def make_run(tmp_path):
    run = tmp_path / RUN
    run.mkdir()
    (run / "raw_cover_type_patches.gpkg").write_bytes(b"x")
    (run / "raw_patch_qc.json").write_text("{}")
    return run


def fake_propy(tmp_path, monkeypatch):
    fake = tmp_path / "propy.bat"
    fake.write_text("")
    monkeypatch.setenv("MAPCP_PROPY", str(fake))


def test_bad_name_rejected(tmp_path):
    assert g.build_review_gdb(tmp_path, "../x")["status"] == "failed"


def test_existing_gdb_not_overwritten(tmp_path):
    run = make_run(tmp_path)
    (run / (RUN + "_review.gdb")).mkdir()
    result = g.build_review_gdb(tmp_path, RUN)
    assert result["status"] == "failed" and "already exists" in result["errors"][0]


def test_missing_propy_fails(tmp_path, monkeypatch):
    make_run(tmp_path)
    monkeypatch.setenv("MAPCP_PROPY", str(tmp_path / "nope.bat"))
    result = g.build_review_gdb(tmp_path, RUN)
    assert result["status"] == "failed" and "not found" in result["errors"][0]


def test_failed_build_reported(tmp_path, monkeypatch):
    make_run(tmp_path)
    fake_propy(tmp_path, monkeypatch)
    monkeypatch.setattr(g.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom"))
    result = g.build_review_gdb(tmp_path, RUN)
    assert result["status"] == "failed" and not result["geodatabase_produced"]


def test_success_with_mocked_build(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    fake_propy(tmp_path, monkeypatch)

    def fake_run(cmd, **kw):
        assert kw["shell"] is False
        (run / (RUN + "_review.gdb")).mkdir()
        return subprocess.CompletedProcess(cmd, 0, stdout="x.gdb 16026\n", stderr="")

    monkeypatch.setattr(g.subprocess, "run", fake_run)
    result = g.build_review_gdb(tmp_path, RUN)
    assert result["status"] == "complete" and result["polygon_count"] == 16026

def test_polygon_mcp_builds_gdb_and_preserves_raw_on_failure(monkeypatch, tmp_path):
    import server

    folder = "Miccosukee_Raw_Polygons_2026-12-03_2046Z"
    request = server.RawPatchRequest(
        methods_filename="cmap_184e75b5_v2_methods.json",
        project_name="Miccosukee",
    )
    monkeypatch.setattr(server, "OUTPUT_FOLDER", tmp_path)

    def fake_raw(root, received_request):
        assert root == tmp_path
        assert received_request == request
        return server.RawPatchResult(
            status="complete_review_required",
            stage="complete",
            candidate_polygons_produced=True,
            raw_run_id=RUN,
            output_directory=folder,
            patch_count=2,
        )

    calls = []

    def fake_gdb(root, run_id):
        calls.append((root, run_id))
        if len(calls) == 1:
            return {
                "geodatabase_produced": True,
                "geodatabase": f"{folder}_review.gdb",
                "polygon_count": 2,
                "errors": [],
            }
        return {
            "geodatabase_produced": False,
            "errors": ["Simulated ArcPy failure"],
        }

    monkeypatch.setattr(server, "create_raw_cover_type_patches", fake_raw)
    monkeypatch.setattr(server, "build_review_gdb", fake_gdb)

    success = server.create_candidate_cover_type_patches(request)
    assert calls == [(tmp_path, RUN)]
    assert success.review_gdb_status == "complete"
    assert success.review_geodatabase == f"{folder}/{folder}_review.gdb"

    failure = server.create_candidate_cover_type_patches(request)
    assert calls == [(tmp_path, RUN), (tmp_path, RUN)]
    assert failure.status == "complete_review_required"
    assert failure.candidate_polygons_produced is True
    assert failure.raw_run_id == RUN
    assert failure.review_gdb_status == "failed"
    assert failure.review_geodatabase is None
    assert failure.review_gdb_errors == ["Simulated ArcPy failure"]