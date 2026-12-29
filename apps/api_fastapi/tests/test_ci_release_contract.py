"""Keep release verification least-privileged and complete as action pins evolve."""
from pathlib import Path
import re

import yaml


WORKFLOW = Path(__file__).resolve().parents[3] / ".github/workflows/verify.yml"


def test_release_workflow_actions_remain_immutable_and_read_only():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"]["cancel-in-progress"] is True
    for job in workflow["jobs"].values():
        assert job["runs-on"] == "ubuntu-24.04"
        assert job["timeout-minutes"] <= 15
        assert "permissions" not in job  # No job-level privilege expansion.
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40}", step["uses"])
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False


def test_release_workflow_keeps_safety_and_performance_checks():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    api = "\n".join(step.get("run", "") for step in jobs["api"]["steps"])
    for check in ("pip check", "pip_audit", "tool/recovery_drill.py",
                  "python -m pytest -q", "test_alert_shared_load_postgres.py"):
        assert check in api
    flutter = "\n".join(step.get("run", "") for step in jobs["flutter"]["steps"])
    for check in ("--enforce-lockfile", "flutter analyze", "test_verify_ios_release.py",
                  "flutter test", "tydes_push_web_test.cjs", "test_startup_asset_hints.mjs",
                  "flutter build web --release", "verify_mobile_performance.mjs"):
        assert check in flutter
    for commands in (api, flutter):
        assert "continue-on-error" not in commands
        assert "|| true" not in commands
    for job in jobs.values():
        assert not job.get("continue-on-error", False)
        assert all(not step.get("continue-on-error", False) for step in job["steps"])
