import pytest

import naip_full_job_launcher as launcher
from naip_full_job import _fingerprint
from naip_tile_probe import NaipProbeError


def test_preflight_and_rejected_execution_have_no_effects(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    destination = root / "synthetic_job"
    job = {
        "destination": str(destination),
        "request_groups": [
            {
                "segment_number": 1,
                "requests": [{"tile_id": "r0_c0"}, {"tile_id": "r0_c1"}],
            },
        ],
    }
    expected = _fingerprint(job)

    def unexpected_effect(*args, **kwargs):
        pytest.fail("Preflight or rejected execution reached the transport path.")

    monkeypatch.setattr(
        launcher, "_run_arizona_full_job_transport", unexpected_effect
    )
    kwargs = {
        "outputs_root": root,
        "expected_job_sha256": expected,
        "fetch": unexpected_effect,
    }

    status = launcher.launch_arizona_naip_job(job, **kwargs)
    assert (status["verified"], status["pending"], status["blocked"]) == (0, 2, 0)
    assert list(root.iterdir()) == []

    execution = {
        "execute": True,
        "first_segment": 1,
        "last_segment": 1,
        "max_attempts": 2,
        "min_start_interval_seconds": 2.0,
    }
    bad_identity = {**kwargs, "expected_job_sha256": "0" * 64}
    with pytest.raises(NaipProbeError, match="expected fingerprint"):
        launcher.launch_arizona_naip_job(job, **bad_identity, **execution)

    over_budget = {**execution, "max_attempts": 1}
    with pytest.raises(NaipProbeError, match="exceeds the HTTP attempt budget"):
        launcher.launch_arizona_naip_job(job, **kwargs, **over_budget)

    assert list(root.iterdir()) == []