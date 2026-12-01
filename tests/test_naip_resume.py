import os
import time

import naip_usda_mcp_run as run


def test_recently_written_detects_fresh_and_old_files(tmp_path):
    (tmp_path / "a.tif").write_text("x")
    assert run._recently_written(tmp_path) is True
    old = time.time() - 600
    os.utime(tmp_path / "a.tif", (old, old))
    assert run._recently_written(tmp_path) is False


def test_resume_visits_every_segment_in_existing_folder(tmp_path, monkeypatch):
    (tmp_path / "segment_0001").mkdir()
    draft = {"request_groups": [
        {"segment_number": 1, "requests": [{"tile_id": "r0_c0"}]},
        {"segment_number": 2, "requests": [{"tile_id": "r0_c4"}]},
    ]}
    seen = []

    def fake_run(folder, *, run_spec, prepare_tile):
        seen.append((folder.name, run_spec["tile_ids"]))
        return {"reused_tile_ids": [], "written_tile_ids": run_spec["tile_ids"]}

    monkeypatch.setattr(run, "run_local_naip_tiles", fake_run)
    monkeypatch.setattr(
        run, "inspect_local_naip_tiles",
        lambda folder, *, run_spec: {
            "verified": run_spec["tile_ids"], "pending": [], "blocked": {}
        },
    )
    result = run.resume_verified_segments(
        tmp_path, draft=draft, draft_sha256="a" * 64,
        prepare_request=lambda request: None,
    )
    assert seen == [("segment_0001", ["r0_c0"]), ("segment_0002", ["r0_c4"])]
    assert result == {"reused": 0, "written": 2}