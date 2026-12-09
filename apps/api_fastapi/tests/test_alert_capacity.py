import importlib.util
from pathlib import Path

import pytest

from app.core.alert_worker_config import AlertWorkerConfig, evaluation_operation_reservation

spec = importlib.util.spec_from_file_location("assess_alert_capacity", Path(__file__).parents[1] / "tool/assess_alert_capacity.py")
capacity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capacity)


@pytest.fixture
def config(monkeypatch):
    monkeypatch.delenv("ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED", raising=False)
    monkeypatch.delenv("ALERT_EVALUATION_MAX_JOBS_PER_RUN", raising=False)
    for key in ["BATCH_SIZE", "MAX_PROVIDER_OPERATIONS", "RUN_SECONDS", "INTERVAL_SECONDS"]:
        monkeypatch.delenv(f"ALERT_EVALUATION_{key}", raising=False)
    return AlertWorkerConfig.from_env()


def test_shared_defaults_and_1000_alert_capacity(config):
    assert config == AlertWorkerConfig(3, 8, 30, 60)
    forecast = capacity.capacity_report(1000, "forecast", config)
    tide = capacity.capacity_report(1000, "tide", config)
    combined = capacity.capacity_report(1000, "combined", config)
    assert forecast["maximum_evaluations_per_run"] == tide["maximum_evaluations_per_run"] == 2
    assert combined["maximum_evaluations_per_run"] == 1
    assert forecast["optimistic_maximum_evaluations_per_hour"] == 120
    assert forecast["required_evaluations_per_hour"] == 250
    assert combined["optimistic_maximum_evaluations_per_hour"] == 60
    assert combined["required_evaluations_per_hour"] == 1000
    assert forecast["minimum_first_sweep_seconds"] == 499 * 60
    assert combined["minimum_first_sweep_seconds"] == 999 * 60
    assert not any(capacity.capacity_report(1000, p, config)["sustainable_even_with_zero_execution_time"] for p in capacity.PROFILES)


def test_zero_capacity_is_explicit():
    report = capacity.capacity_report(10, "combined", AlertWorkerConfig(5, 4, 30, 60))
    assert report["maximum_evaluations_per_run"] == 0
    assert report["minimum_first_sweep_seconds"] is None
    assert report["sustainable_even_with_zero_execution_time"] is False


def test_shared_mode_model_labels_spot_distribution_not_unlimited_scale():
    config = AlertWorkerConfig(3, 8, 30, 60, shared_snapshots=True)
    popular = capacity.capacity_report(1000, "combined", config, 1)
    dispersed = capacity.capacity_report(1000, "combined", config, 1000)
    assert popular["maximum_evaluations_per_run"] == 200
    assert dispersed["maximum_evaluations_per_run"] == 1
    assert not dispersed["sustainable_even_with_zero_execution_time"]


def test_low_volume_boundary(config):
    assert capacity.capacity_report(1, "combined", config)["minimum_first_sweep_seconds"] == 0
    assert capacity.capacity_report(60, "combined", config)["sustainable_even_with_zero_execution_time"]
    assert not capacity.capacity_report(61, "combined", config)["sustainable_even_with_zero_execution_time"]


@pytest.mark.parametrize("forecast,tide,expected", [(True, True, 8), (True, False, 4), (False, True, 4), (False, False, 0)])
def test_reservations_preserve_guard(forecast, tide, expected):
    assert evaluation_operation_reservation(forecast=forecast, tide=tide) == expected


def test_configuration_bounds(config, monkeypatch):
    monkeypatch.setenv("ALERT_EVALUATION_BATCH_SIZE", "99999")
    monkeypatch.setenv("ALERT_EVALUATION_MAX_PROVIDER_OPERATIONS", "-1")
    monkeypatch.setenv("ALERT_EVALUATION_RUN_SECONDS", "broken")
    monkeypatch.setenv("ALERT_EVALUATION_INTERVAL_SECONDS", "0")
    assert AlertWorkerConfig.from_env() == AlertWorkerConfig(5, 1, 30, 60)


def test_cli_labels_model_without_database_values(config, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "not-used")
    assert capacity.main(["--alerts", "1000"]) == 0
    output = capsys.readouterr().out
    assert "offline_single_worker_upper_bound_not_live_measurement" in output
    assert "not-used" not in output


@pytest.mark.parametrize("count", ["0", "-1", "1000001"])
def test_cli_rejects_invalid_population(count):
    with pytest.raises(SystemExit):
        capacity.main(["--alerts", count])
