from naip_run_progress import count_naip_run_progress


def test_counts_complete_pairs_per_segment(tmp_path):
    one = tmp_path / "segment_0001"
    one.mkdir()
    for name in ("r0_c0.tif", "r0_c0.complete.json",
                 "r0_c4.tif", "r0_c4.complete.json", "r4_c0.tif"):
        (one / name).write_text("x")
    segments = {1: ["r0_c0", "r0_c4"], 2: ["r4_c0"], 3: ["r4_c4"]}
    result = count_naip_run_progress(tmp_path, segments)
    assert result["tiles_with_tiff_and_receipt"] == 2
    assert result["segments_complete"] == 1
    assert result["tiles_remaining"] == 2


def test_missing_folder_reports_zero(tmp_path):
    result = count_naip_run_progress(tmp_path / "none", {1: ["r0_c0"]})
    assert result["run_directory_present"] is False
    assert result["tiles_with_tiff_and_receipt"] == 0