# SPDX-License-Identifier: MIT
"""Prometheus text exposition for identity-sync queue backlog and reconciliation freshness."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from identity_sync.store import STATES, Store

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
DEAD_LETTERS_METRIC = "identity_sync_dead_letters"
OLDEST_AGE_METRIC = "identity_sync_dead_letter_oldest_age_seconds"
RECONCILE_LAST_SUCCESS_METRIC = "identity_sync_reconcile_last_success_timestamp_seconds"


def _escape_label(raw_label: str) -> str:
    return raw_label.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_number(metric_number: int | float) -> str:
    if isinstance(metric_number, int):
        return str(metric_number)
    rendered = f"{metric_number:.6f}".rstrip("0").rstrip(".")
    return "0" if rendered in ("", "-0") else rendered


@dataclass(frozen=True)
class MetricsSnapshot:
    """Point-in-time dead-letter backlog counts, oldest open event age and reconcile freshness."""

    dead_letters_by_state: Mapping[str, int]
    oldest_open_age_seconds: float
    last_reconcile_success_timestamp_seconds: float


class MetricsExporter:
    """Collects and renders Prometheus 0.0.4 metrics from the persistent service store."""

    def __init__(self, store: Store, *, clock: Callable[[], float] | None = None) -> None:
        self._store = store
        self._clock = clock if clock is not None else store.clock_time

    def snapshot(self) -> MetricsSnapshot:
        counts_by_state, oldest_failed_at = self._store.dead_letter_summary()
        last_reconcile_at = self._store.last_reconcile_success_at()
        current_time = self._clock()
        oldest_age = 0.0 if oldest_failed_at is None else max(0.0, current_time - oldest_failed_at)
        reconcile_timestamp = 0.0 if last_reconcile_at is None else max(0.0, last_reconcile_at)
        return MetricsSnapshot(
            dead_letters_by_state=counts_by_state,
            oldest_open_age_seconds=oldest_age,
            last_reconcile_success_timestamp_seconds=reconcile_timestamp,
        )

    def render_prometheus(self) -> str:
        collected = self.snapshot()
        ordered_states = [*STATES, *sorted(set(collected.dead_letters_by_state) - set(STATES))]
        lines = [
            f"# HELP {DEAD_LETTERS_METRIC} Number of open undelivered events in the dead-letter queue by state.",
            f"# TYPE {DEAD_LETTERS_METRIC} gauge",
        ]
        for state_name in ordered_states:
            state_count = int(collected.dead_letters_by_state.get(state_name, 0))
            escaped_state = _escape_label(state_name)
            lines.append(f'{DEAD_LETTERS_METRIC}{{state="{escaped_state}"}} {_format_number(state_count)}')
        lines.extend(
            [
                f"# HELP {OLDEST_AGE_METRIC} Age in seconds of the oldest open undelivered event in the dead-letter queue.",
                f"# TYPE {OLDEST_AGE_METRIC} gauge",
                f"{OLDEST_AGE_METRIC} {_format_number(collected.oldest_open_age_seconds)}",
                f"# HELP {RECONCILE_LAST_SUCCESS_METRIC} Unix timestamp in seconds of the last successful reconciliation, or 0 when none has succeeded.",
                f"# TYPE {RECONCILE_LAST_SUCCESS_METRIC} gauge",
                f"{RECONCILE_LAST_SUCCESS_METRIC} {_format_number(collected.last_reconcile_success_timestamp_seconds)}",
            ]
        )
        return "\n".join(lines) + "\n"
