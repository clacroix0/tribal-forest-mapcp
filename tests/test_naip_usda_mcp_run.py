import json

import naip_usda_mcp_run as run


def test_pause_between_requests():
    now = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    fetch = run.make_paced_fetch(
        lambda request: b"x", pause=1.0, clock=lambda: now[0], sleep=sleep
    )
    fetch({})
    fetch({})
    assert sleeps == [1.0]


def test_failure_recorded_and_lock_released(tmp_path):
    status = tmp_path / "run.status.json"
    assert run._ACTIVE.acquire(blocking=False)

    def job():
        raise RuntimeError("tile r0_c0 failed")

    run.run_and_record(status, job)
    saved = json.loads(status.read_text())
    assert saved["status"] == "stopped" and "r0_c0" in saved["detail"]
    assert run._ACTIVE.acquire(blocking=False)
    run._ACTIVE.release()


def test_success_recorded(tmp_path):
    status = tmp_path / "run.status.json"
    assert run._ACTIVE.acquire(blocking=False)
    run.run_and_record(status, lambda: None)
    assert json.loads(status.read_text())["status"].startswith("completed")


def test_read_status_missing_and_present(tmp_path):
    assert run.read_run_status(tmp_path, "dest") is None
    (tmp_path / "dest_full_run1.status.json").write_text('{"status": "running"}')
    assert run.read_run_status(tmp_path, "dest")["status"] == "running"