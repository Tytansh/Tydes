"""Shared scheduler bounds; importing this module never connects to a service."""
from dataclasses import dataclass
import os


def bounded_env(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        return min(max(int(os.getenv(name, str(default))), minimum), maximum)
    except ValueError:
        return default


@dataclass(frozen=True)
class AlertWorkerConfig:
    batch_size: int
    provider_operations: int
    run_seconds: int
    interval_seconds: int
    shared_snapshots: bool = False
    max_jobs_per_run: int = 200

    @classmethod
    def from_env(cls) -> "AlertWorkerConfig":
        return cls(
            batch_size=bounded_env("ALERT_EVALUATION_BATCH_SIZE", 3, 1, 5),
            provider_operations=bounded_env("ALERT_EVALUATION_MAX_PROVIDER_OPERATIONS", 8, 1, 16),
            run_seconds=bounded_env("ALERT_EVALUATION_RUN_SECONDS", 30, 5, 120),
            interval_seconds=bounded_env("ALERT_EVALUATION_INTERVAL_SECONDS", 60, 60, 3600),
            shared_snapshots=os.getenv("ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED", "false").strip().lower() == "true",
            max_jobs_per_run=bounded_env("ALERT_EVALUATION_MAX_JOBS_PER_RUN", 200, 1, 1000),
        )


def evaluation_operation_reservation(*, forecast: bool, tide: bool) -> int:
    # Marine/weather and station/tides can each need two endpoints plus retries.
    # Preserve the reservation even on a provider-cache hit.
    return 4 * (int(forecast) + int(tide))
