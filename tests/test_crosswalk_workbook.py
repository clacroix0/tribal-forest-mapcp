"""Small checks for crosswalk_workbook (throwaway fake data, not real forestry decisions)."""
import zipfile
import pytest
import crosswalk_workbook as cw

SHA = "a" * 64


def _rows():
    return [{"source_evt_code": c, "official_name": f"Fake {c}", "evt_group": "g", "evt_lifeform": "l",
             "evt_class": "k", "approx_acres": 2.22} for c in (1, 2, 3)]


def _make(tmp_path):
    p = tmp_path / "w.xlsx"
    cw.write_workbook(p, _rows(), {"acquisition_directory": "bacq_test", "source_configuration_sha256": SHA})
    return p


def _fill(sheets, names, values):
    sheets[cw.SHEET_COVER][1:] = [[n] for n in names]
    xi = {h: i for i, h in enumerate(sheets[cw.SHEET_XWALK][0])}
    for row, (ct, fl) in zip(sheets[cw.SHEET_XWALK][1:], values):
        row[xi["selected_covertype"]], row[xi["forest_land"]] = ct, fl
    return sheets


def test_layout(tmp_path):
    p = _make(tmp_path)
    with zipfile.ZipFile(p) as z:
        wb = z.read("xl/workbook.xml").decode()
    assert wb.index("Instructions") < wb.index("Covertypes") < wb.index("CrossWalk")
    s = cw.read_workbook(p)
    assert s[cw.SHEET_XWALK][0] == cw.HEADERS and "cell_count" not in s[cw.SHEET_XWALK][0]
    assert s[cw.SHEET_COVER][0] == [cw.OPTIONS_HEADER]
    assert all(not any(r) for r in s[cw.SHEET_COVER][1:])


def test_empty_covertypes_rejected(tmp_path):
    with pytest.raises(cw.WorkbookError, match="Covertypes sheet is empty"):
        cw.build_proposal(cw.read_workbook(_make(tmp_path)))


def test_many_to_one(tmp_path):
    s = _fill(cw.read_workbook(_make(tmp_path)), ["Alpha", "Beta"],
              [("Alpha", "Yes"), ("Alpha", "Yes"), ("Beta", "No")])
    acq, sha, prop, summary = cw.build_proposal(s)
    assert acq == "bacq_test" and sha == SHA
    assert [c["label"] for c in prop["classes"]] == ["Alpha", "Beta"]
    assert prop["decisions"][0]["output_code"] == prop["decisions"][1]["output_code"]
    assert prop["decisions"][2]["proposed_forest_land"] is False
    assert {x["covertype"]: x["acres"] for x in summary}["Alpha"] == 4.44


def test_blank_and_unknown_rejected(tmp_path):
    s = _fill(cw.read_workbook(_make(tmp_path)), ["Alpha"], [("Alpha", "Yes"), ("", "Yes"), ("Nope", "Maybe")])
    with pytest.raises(cw.WorkbookError) as e:
        cw.build_proposal(s)
    assert "blank" in str(e.value) and "not in the Covertypes" in str(e.value) and "Yes or No" in str(e.value)


def test_mixed_forest_land_and_duplicates_rejected(tmp_path):
    s = _fill(cw.read_workbook(_make(tmp_path)), ["Alpha", "Beta"],
              [("Alpha", "Yes"), ("Alpha", "No"), ("Beta", "No")])
    with pytest.raises(cw.WorkbookError, match="mixes forest_land"):
        cw.build_proposal(s)
    s = _fill(cw.read_workbook(_make(tmp_path / "x") if False else tmp_path / "w.xlsx"), ["Alpha", "Alpha"],
              [("Alpha", "Yes")] * 3)
    with pytest.raises(cw.WorkbookError, match="duplicate"):
        cw.build_proposal(s)


def test_deleted_row_and_no_overwrite(tmp_path):
    p = _make(tmp_path)
    s = _fill(cw.read_workbook(p), ["Alpha"], [("Alpha", "Yes")] * 3)
    del s[cw.SHEET_XWALK][3]
    with pytest.raises(cw.WorkbookError, match="row was added or deleted"):
        cw.build_proposal(s)
    with pytest.raises(cw.WorkbookError, match="overwrite"):
        cw.write_workbook(p, _rows(), {})


def test_find_key():
    assert cw.find_key({"a": [{"b": {"review_sha256": "x"}}]}, "review_sha256") == "x"
    assert cw.find_key({"a": 1}, "review_sha256") is None
