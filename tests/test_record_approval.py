import pytest

import approve_naip_start as approve

REPORT = {
    "plan_id": "abc",
    "sha256": "a" * 64,
    "proposed_destination_id": "dest",
    "workload": {"planned_request_count": 1},
    "blockers": ["source_execution_limits_not_verified", "execution_not_authorized"],
}


def test_records_then_reports_already_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(approve, "preflight_usda_naip", lambda *args: REPORT)
    first = approve.record_approval(tmp_path, "abc", "a" * 64)
    again = approve.record_approval(tmp_path, "abc", "a" * 64)
    assert first["status"] == "recorded"
    assert again["status"] == "already_recorded"
    assert approve.approval_status(tmp_path, REPORT) == "matched"


def test_refuses_blocked_plan_and_writes_nothing(tmp_path, monkeypatch):
    blocked = {**REPORT, "blockers": ["boundary_mismatch"]}
    monkeypatch.setattr(approve, "preflight_usda_naip", lambda *args: blocked)
    with pytest.raises(ValueError):
        approve.record_approval(tmp_path, "abc", "a" * 64)
    assert not (tmp_path / "naip_start_approvals").exists()