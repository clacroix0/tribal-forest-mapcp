"""Offline-only guard for testing approval binding and exclusive launch claims."""

from dataclasses import dataclass
from pathlib import Path

from naip_usda_preflight import preflight_usda_naip
from naip_usda_segment_smoke import exercise_saved_usda_segment


@dataclass(frozen=True)
class OfflineLaunchApproval:
    """Test fixture only. Never accept this object as production authorization."""

    plan_id: str
    sha256: str
    destination_id: str


def exercise_guarded_usda_start(
    outputs_root, plan_id, expected_sha256, *, approval, fake_fetch
):
    """Claim a destination in an offline fixture and exercise its first segment."""
    root = Path(outputs_root)
    report = preflight_usda_naip(root, plan_id, expected_sha256)
    destination_id = report["proposed_destination_id"]

    expected_approval = OfflineLaunchApproval(
        plan_id=plan_id,
        sha256=expected_sha256,
        destination_id=destination_id,
    )
    if type(approval) is not OfflineLaunchApproval or approval != expected_approval:
        raise ValueError("Offline approval does not match the plan and destination.")

    # Ignore only these two blockers in this offline harness. Neither is
    # satisfied by the test approval, and neither may be ignored in live code.
    offline_only_blockers = {
        "source_execution_limits_not_verified",
        "execution_not_authorized",
    }
    blockers = [b for b in report["blockers"] if b not in offline_only_blockers]
    if blockers:
        raise ValueError(f"Offline start blocked: {', '.join(blockers)}")

    destination = root / destination_id
    try:
        # Atomic claim: even if two processes pass preflight together,
        # only one can create this directory.
        destination.mkdir(exist_ok=False)
    except FileExistsError as exc:
        raise ValueError("Offline start blocked: destination_already_present") from exc

    # Keep the claim if anything fails after this point. Do not retry
    # automatically or remove another process's claim.
    result = exercise_saved_usda_segment(
        root,
        plan_id,
        expected_sha256,
        segment_number=1,
        fake_fetch=fake_fetch,
    )
    return {
        "status": "offline_segment_verified",
        "destination_id": destination_id,
        "execution_authorized": False,
        "coverage_verified": False,
        "inspection": result["inspection"],
    }