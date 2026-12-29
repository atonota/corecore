# SPDX-License-Identifier: MIT
"""CC-P193: the company's response time, 5xx count and queue backlog in Prometheus text format.

Prometheus scrapes each company site on its own, so the scrape target already names the company.
The output therefore carries no company, site, user, record or address label. The only label is
the queue name, which comes from the bench queue configuration (`default`, `short`, `long`).

All sites of a bench share one Redis queue. A job names its site in the arguments that
`frappe.enqueue` stores (frappe/utils/background_jobs.py, `queue_args["site"]`). Only the jobs
of the active site are counted, so one company never sees another company's backlog.

Format: Prometheus text exposition format 0.0.4.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

from platform_core.observability import response_time

if TYPE_CHECKING:
	from platform_core.shell.api import ZeroResultSearchTracker

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
FETCH_BATCH_SIZE = 500
# At most this many jobs are read from the head of one queue in one scan.
MAX_SCANNED_JOBS = 10_000
# One scan serves the scrapes of every company site of the bench for this many seconds.
SNAPSHOT_CACHE_KEY = "plt_queue_backlog_snapshot"
SNAPSHOT_TTL_SECONDS = 15


def wall_clock() -> float:
	"""Seconds since the epoch. A module function, so tests can move time forward."""
	return time.time()


@dataclass(frozen=True, slots=True)
class QueueBacklog:
	"""Waiting jobs of the active site in one queue."""

	queue: str
	jobs: int
	oldest_age_seconds: float
	truncated: bool = False


class QueueReader(Protocol):
	"""Port that reads the waiting jobs of one site from every bench queue."""

	def backlog(self, site: str) -> tuple[QueueBacklog, ...]:
		"""Return one entry for every configured queue, also for an empty queue."""


def _timestamp(moment: object) -> float | None:
	if not isinstance(moment, datetime):
		return None
	if moment.tzinfo is None:
		moment = moment.replace(tzinfo=UTC)
	return moment.timestamp()


def _batches(items: list[str], size: int) -> Iterable[list[str]]:
	for start in range(0, len(items), size):
		yield items[start : start + size]


def _positive_int(candidate: object, name: str) -> int:
	if not isinstance(candidate, int) or isinstance(candidate, bool) or candidate < 1:
		raise ValueError(f"{name} must be a positive integer.")
	return candidate


class RQQueueReader:
	"""Reads waiting jobs from the Frappe RQ queues. Running and scheduled jobs are not waiting.

	One scan counts the jobs of every site of the bench and stays in the shared bench cache for
	`snapshot_ttl_seconds`. The scrapes of the other company sites in that window reuse it, so a
	backlog does not multiply the Redis work by the number of sites. A scan reads at most
	`max_scanned_jobs` jobs from the head of each queue. RQ queues are first in, first out, so the
	head holds the oldest jobs; a longer queue is reported as truncated and its count is a minimum.
	"""

	def __init__(
		self,
		*,
		clock: Callable[[], float] | None = None,
		batch_size: int = FETCH_BATCH_SIZE,
		max_scanned_jobs: int = MAX_SCANNED_JOBS,
		snapshot_ttl_seconds: int = SNAPSHOT_TTL_SECONDS,
	) -> None:
		self._clock = clock
		self._batch_size = _positive_int(batch_size, "batch_size")
		self._max_scanned_jobs = _positive_int(max_scanned_jobs, "max_scanned_jobs")
		self._snapshot_ttl_seconds = _positive_int(snapshot_ttl_seconds, "snapshot_ttl_seconds")

	def _now(self) -> float:
		return self._clock() if self._clock is not None else wall_clock()

	def backlog(self, site: str) -> tuple[QueueBacklog, ...]:
		snapshot = self._snapshot()
		now = self._now()
		site_entries = snapshot["sites"].get(site, {})
		backlog_entries = []
		for queue_type in snapshot["queues"]:
			job_count, oldest = site_entries.get(queue_type, (0, None))
			age = max(0.0, now - oldest) if oldest is not None else 0.0
			backlog_entries.append(
				QueueBacklog(
					queue=queue_type,
					jobs=job_count,
					oldest_age_seconds=age,
					truncated=queue_type in snapshot["truncated"],
				)
			)
		return tuple(backlog_entries)

	def _snapshot(self) -> dict:
		import frappe

		cache_client = getattr(frappe, "cache", None)
		try:
			cached = cache_client.get_value(SNAPSHOT_CACHE_KEY, shared=True, use_local_cache=False)
		except Exception:
			cached = None
		if isinstance(cached, dict) and {"queues", "sites", "truncated"} <= set(cached):
			return cached
		snapshot = self._scan()
		try:
			cache_client.set_value(
				SNAPSHOT_CACHE_KEY, snapshot, expires_in_sec=self._snapshot_ttl_seconds, shared=True
			)
		except Exception:
			# Without the shared cache every scrape scans again; the answer stays correct.
			return snapshot
		return snapshot

	def _scan(self) -> dict:
		from frappe.utils.background_jobs import get_queue, get_queue_args, get_queue_list
		from rq.job import Job

		queues = list(get_queue_list())
		sites: dict[str, dict[str, tuple[int, float | None]]] = {}
		truncated = []
		for queue_type in queues:
			queue = get_queue(queue_type)
			job_ids = queue.get_job_ids(0, self._max_scanned_jobs)
			if queue.count > len(job_ids):
				truncated.append(queue_type)
			for chunk in _batches(job_ids, self._batch_size):
				for job in Job.fetch_many(chunk, connection=queue.connection, serializer=queue.serializer):
					job_site = get_queue_args(job).get("site") if job is not None else None
					if not isinstance(job_site, str) or not job_site:
						continue
					job_count, oldest = sites.setdefault(job_site, {}).get(queue_type, (0, None))
					enqueued = _timestamp(job.enqueued_at)
					if enqueued is not None and (oldest is None or enqueued < oldest):
						oldest = enqueued
					sites[job_site][queue_type] = (job_count + 1, oldest)
		return {"queues": queues, "sites": sites, "truncated": truncated}


def _number(sample: float | int | None) -> str:
	if sample is None or (isinstance(sample, float) and math.isnan(sample)):
		return "NaN"
	if isinstance(sample, int):
		return str(sample)
	if math.isinf(sample):
		return "+Inf" if sample > 0 else "-Inf"
	return repr(round(float(sample), 6))


def _label_value(text: str) -> str:
	return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class PrometheusExporter:
	"""Writes the active company's metrics. Collaborators come through the constructor."""

	def __init__(
		self,
		*,
		tracker: response_time.ResponseTimeTracker,
		queue_reader: QueueReader,
		site_reader: Callable[[], str],
		search_tracker: ZeroResultSearchTracker | None = None,
	) -> None:
		self._tracker = tracker
		self._queue_reader = queue_reader
		self._site_reader = site_reader
		self._search_tracker = search_tracker

	def render(self) -> str:
		company = self._tracker.current_company()
		if not company:
			raise PermissionError("No company site is active for this request.")
		summary = self._tracker.summarize_company(company)
		counts = self._tracker.status_counts(company)
		p95_seconds = summary.p95_ms / 1000 if summary.p95_ms is not None else None
		lines: list[str] = []

		def metric(name: str, kind: str, help_text: str, samples: list[tuple[str, object]]) -> None:
			lines.append(f"# HELP {name} {help_text}")
			lines.append(f"# TYPE {name} {kind}")
			for labels, sample in samples:
				lines.append(f"{name}{labels} {_number(sample)}")

		metric(
			"platform_response_time_p95_seconds",
			"gauge",
			"Nearest-rank 95th percentile of the company's recent signed-in request durations.",
			[("", p95_seconds)],
		)
		metric(
			"platform_response_time_measured_requests_total",
			"counter",
			"Signed-in requests measured for the company response time.",
			[("", summary.request_count)],
		)
		metric(
			"platform_http_responses_total",
			"counter",
			"Finished responses of the company site.",
			[("", counts.responses)],
		)
		metric(
			"platform_http_server_errors_total",
			"counter",
			"Finished responses of the company site with a 5xx status.",
			[("", counts.server_errors)],
		)
		backlog = self._queue_reader.backlog(self._site_reader())
		metric(
			"platform_queue_jobs",
			"gauge",
			"Jobs of the company site waiting in the queue.",
			[(f'{{queue="{_label_value(entry.queue)}"}}', entry.jobs) for entry in backlog],
		)
		metric(
			"platform_queue_oldest_job_age_seconds",
			"gauge",
			"Seconds the oldest waiting job of the company site has been in the queue, 0 when empty.",
			[(f'{{queue="{_label_value(entry.queue)}"}}', entry.oldest_age_seconds) for entry in backlog],
		)
		metric(
			"platform_queue_scan_truncated",
			"gauge",
			"1 when the queue was longer than the scan limit, so its job count is a minimum.",
			[(f'{{queue="{_label_value(entry.queue)}"}}', int(entry.truncated)) for entry in backlog],
		)
		active_search_tracker = self._search_tracker
		if active_search_tracker is None:
			from platform_core.shell.api import default_list_search_tracker

			active_search_tracker = default_list_search_tracker()
		zero_results = active_search_tracker.counts(company)
		metric(
			"platform_list_search_zero_results_total",
			"counter",
			"List searches of the company site that returned zero results, by open language.",
			[
				(f'{{locale="{_label_value(locale_code)}"}}', zero_count)
				for locale_code, zero_count in zero_results.items()
			],
		)
		return "\n".join(lines) + "\n"


def _active_site() -> str:
	import frappe

	return getattr(frappe.local, "site", "") or ""


_DEFAULT_EXPORTER = PrometheusExporter(
	tracker=response_time.default_tracker(),
	queue_reader=RQQueueReader(),
	site_reader=_active_site,
)


def default_exporter() -> PrometheusExporter:
	"""Return the production exporter wired to the response-time tracker and the RQ queues."""
	return _DEFAULT_EXPORTER
