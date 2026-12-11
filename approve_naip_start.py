"""Local operator approval for a saved USDA NAIP draft. Never starts an export."""

import argparse
import json
import re
from pathlib import Path

from naip_usda_preflight import preflight_usda_naip


def _receipt_path(outputs_root, plan_id, sha256):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", plan_id):
        raise ValueError("Invalid plan ID for an approval receipt.")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("Expected a lowercase SHA-256 digest.")

    folder = Path(outputs_root) / "naip_start_approvals"
    if folder.is_symlink() or folder.is_junction():
        raise ValueError("Approval directory must not be a link or junction.")
    return folder / f"{plan_id}.{sha256}.json"


def _binding(report):
    return {
        "plan_id": report["plan_id"],
        "sha256": report["sha256"],
        "destination_id": report["proposed_destination_id"],
    }


def _reviewable(report):
    # These two blockers are expected while reviewing. They are NOT waived
    # for execution by recording approval.
    expected = {"source_execution_limits_not_verified", "execution_not_authorized"}
    return report["workload"] is not None and not (
        set(report["blockers"]) - expected
    )


def approval_status(outputs_root, report):
    if not _reviewable(report):
        return "preflight_blocked"

    expected = _binding(report)
    try:
        path = _receipt_path(outputs_root, expected["plan_id"], expected["sha256"])
        if path.is_symlink() or path.is_junction():
            return "invalid"
        with path.open(encoding="utf-8") as stream:
            text = stream.read(4097)
        if len(text) > 4096:
            return "invalid"
        receipt = json.loads(text)
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "invalid"

    return "matched" if receipt == expected else "invalid"


def approve_naip_start(outputs_root, plan_id, sha256):
    report = preflight_usda_naip(outputs_root, plan_id, sha256)
    if not _reviewable(report):
        raise ValueError(f"Draft is not eligible for approval: {report['blockers']}")

    binding = _binding(report)
    print(json.dumps({**binding, "workload": report["workload"]}, indent=2))
    print("This records approval only. Live export is disabled.")
    if input("Type APPROVE to record approval, or press Enter to cancel: ") != "APPROVE":
        return "cancelled"

    current = preflight_usda_naip(outputs_root, plan_id, sha256)
    if not _reviewable(current) or _binding(current) != binding:
        raise ValueError("Draft or preflight changed during approval. Review it again.")

    path = _receipt_path(outputs_root, plan_id, sha256)
    path.parent.mkdir(exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(binding, stream, indent=2)
        stream.write("\n")
    return "recorded"

def record_approval(outputs_root, plan_id, sha256):
    """Record approval without a prompt. The caller owns the typed confirmation."""
    report = preflight_usda_naip(outputs_root, plan_id, sha256)
    if not _reviewable(report):
        raise ValueError(f"Draft is not eligible for approval: {report['blockers']}")

    binding = _binding(report)
    path = _receipt_path(outputs_root, plan_id, sha256)
    path.parent.mkdir(exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(binding, stream, indent=2)
            stream.write("\n")
    except FileExistsError:
        if approval_status(outputs_root, report) != "matched":
            raise ValueError("An existing approval receipt does not match this plan.")
        return {**binding, "status": "already_recorded", "workload": report["workload"]}
    return {**binding, "status": "recorded", "workload": report["workload"]}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs-root", required=True, type=Path)
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    print(approve_naip_start(args.outputs_root, args.plan_id, args.sha256))