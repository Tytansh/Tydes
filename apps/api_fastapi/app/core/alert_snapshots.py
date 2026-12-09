"""One worker run's provider-only snapshots, never accounts or alert results."""
from copy import deepcopy
from datetime import date


class AlertProviderBudgetExhausted(Exception):
    pass


class AlertSnapshotUnavailable(Exception):
    pass


class AlertForecastSnapshots:
    def __init__(self, operations: int):
        self.remaining = operations
        self.reserved = 0
        self.reused = 0
        self._values = {}
        self._failures = set()

    @property
    def spot_ids(self) -> set[str]:
        return {key[1] for key in self._values.keys() | self._failures}

    def _get(self, key, load):
        if key in self._failures:
            self.reused += 1
            raise AlertSnapshotUnavailable()
        if key in self._values:
            self.reused += 1
            return deepcopy(self._values[key])
        if self.remaining < 4:
            raise AlertProviderBudgetExhausted()
        # Reserve before loader I/O, including errors and provider-cache hits.
        self.remaining -= 4
        self.reserved += 4
        try:
            value = load()
            if value.spot_id != key[1]:
                raise AlertSnapshotUnavailable()
            self._values[key] = deepcopy(value)
            return deepcopy(value)
        except Exception:
            self._failures.add(key)
            raise

    def forecast(self, spot_id: str, load):
        return self._get(("forecast", spot_id), load)

    def tides(self, spot_id: str, day: date, load):
        return self._get(("tides", spot_id, day), load)
