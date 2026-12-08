"""Offline capacity model, NOT a live health check or provider/load benchmark.

Reads only four scheduler settings; no store, database, provider or push imports.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.alert_worker_config import AlertWorkerConfig, evaluation_operation_reservation

PROFILES = {"forecast": (True, False, 14400), "tide": (False, True, 3600), "combined": (True, True, 3600)}


def capacity_report(alert_count: int, profile: str, config: AlertWorkerConfig) -> dict:
    if alert_count < 1 or profile not in PROFILES:
        raise ValueError("Use a positive count and known profile")
    forecast, tide, recheck_seconds = PROFILES[profile]
    reservation = evaluation_operation_reservation(forecast=forecast, tide=tide)
    per_run = min(config.batch_size, config.provider_operations // reservation)
    # The worker sleeps AFTER each run. Zero execution time is an optimistic
    # upper bound; failures, provider latency and mixed queues only reduce it.
    maximum = per_run * 3600 / config.interval_seconds
    required = alert_count * 3600 / recheck_seconds
    runs = math.ceil(alert_count / per_run) if per_run else None
    return {
        "profile": profile, "active_alerts": alert_count,
        "operation_reservation_per_alert": reservation,
        "maximum_evaluations_per_run": per_run,
        "optimistic_maximum_evaluations_per_hour": maximum,
        "required_evaluations_per_hour": required,
        "minimum_first_sweep_seconds": (runs - 1) * config.interval_seconds if runs else None,
        "sustainable_even_with_zero_execution_time": required <= maximum,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alerts", type=int, default=1000)
    args = parser.parse_args(argv)
    if not 1 <= args.alerts <= 1_000_000:
        parser.error("--alerts must be between 1 and 1000000")
    config = AlertWorkerConfig.from_env()
    print(json.dumps({
        "kind": "offline_single_worker_upper_bound_not_live_measurement",
        "settings": asdict(config),
        "assumptions": [
            "One enabled worker; all modeled alerts are eligible and due",
            "Homogeneous profiles; mixed queues can be slower",
            "Zero execution time; no failures, lease conflicts or deadline deferrals",
            "Cache hits retain the existing conservative reservation",
            "Evaluation only; push budgets and provider billing are not modeled",
        ],
        "scenarios": [capacity_report(args.alerts, profile, config) for profile in PROFILES],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
