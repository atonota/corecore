# SPDX-License-Identifier: MIT
"""Bulk job queue with a running limit per company (CC-23, CC-P201).

The workers have a fixed number of slots. Each company may hold only `per_company` of them, so
one company never fills every slot. Jobs wait in arrival order. When a slot is free, the queue
starts the oldest waiting job whose company is under its limit. A newer job of another company
may therefore start before an older job of a company at its limit.

The queue does not run jobs itself. It receives its `start` service and optional `JobSlotStore`
through the constructor. In production `platform_core.idempotency.bulk` supplies a store backed by
`PLT Bulk Job` records so every worker process sees the same running counts and waiting jobs.
The module does not import Frappe, so its rule is tested alone.
"""

from __future__ import annotations

from collections.abc import Callable
from threading import Lock
from typing import Protocol

RUNNING = "running"
WAITING = "waiting"

__all__ = ["RUNNING", "WAITING", "CompanyJobQueue", "InMemoryJobSlotStore", "JobSlotStore"]


class JobSlotStore(Protocol):
	"""Storage service for running and waiting bulk job slots."""

	def has_job(self, job_id: str) -> bool: ...

	def count_running(self, company: str | None = None) -> int: ...

	def add_running(self, company: str, job_id: str) -> None: ...

	def remove_running(self, job_id: str) -> bool: ...

	def add_waiting(self, company: str, job_id: str) -> None: ...

	def remove_waiting(self, job_id: str) -> None: ...

	def running_jobs(self) -> dict[str, str]: ...

	def waiting_jobs(self) -> list[tuple[str, str]]: ...


class InMemoryJobSlotStore:
	"""Process-local slot store for unit tests without a database."""

	def __init__(self) -> None:
		self._running: dict[str, str] = {}
		self._waiting: list[tuple[str, str]] = []

	def has_job(self, job_id: str) -> bool:
		return job_id in self._running or any(entry[0] == job_id for entry in self._waiting)

	def count_running(self, company: str | None = None) -> int:
		if company is None:
			return len(self._running)
		return sum(1 for owner in self._running.values() if owner == company)

	def add_running(self, company: str, job_id: str) -> None:
		self._running[job_id] = company

	def remove_running(self, job_id: str) -> bool:
		if job_id not in self._running:
			return False
		del self._running[job_id]
		return True

	def add_waiting(self, company: str, job_id: str) -> None:
		self._waiting.append((job_id, company))

	def remove_waiting(self, job_id: str) -> None:
		self._waiting = [entry for entry in self._waiting if entry[0] != job_id]

	def running_jobs(self) -> dict[str, str]:
		return dict(self._running)

	def waiting_jobs(self) -> list[tuple[str, str]]:
		return list(self._waiting)


class CompanyJobQueue:
	"""Starts each job when a slot is free and its company is under the company limit."""

	def __init__(
		self,
		*,
		slots: int,
		per_company: int,
		start: Callable[[str, str], None],
		store: JobSlotStore | None = None,
	):
		for setting, limit in (("slots", slots), ("per_company", per_company)):
			if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
				raise ValueError(f"{setting} must be a positive whole number.")
		self._slots = slots
		self._per_company = per_company
		self._start = start
		self._store: JobSlotStore = InMemoryJobSlotStore() if store is None else store
		self._lock = Lock()

	def can_start(self, company: str) -> bool:
		"""True when a worker slot is free and `company` is below its running limit."""
		if not isinstance(company, str) or not company:
			raise ValueError("company is required.")
		if self._store.count_running() >= self._slots:
			return False
		return self._store.count_running(company) < self._per_company

	def submit(self, company: str, job_id: str) -> str:
		"""Add a job of a company. Returns `running` when it started, `waiting` when it waits."""
		if not isinstance(company, str) or not company:
			raise ValueError("company is required.")
		if not isinstance(job_id, str) or not job_id:
			raise ValueError("job_id is required.")
		with self._lock:
			if self._store.has_job(job_id):
				raise ValueError("job_id is already in the queue.")
			if not self.can_start(company):
				self._store.add_waiting(company, job_id)
				return WAITING
			self._launch(company, job_id)
			return RUNNING

	def finish(self, job_id: str) -> list[tuple[str, str]]:
		"""Free the slot of a finished job. Returns the waiting jobs that started, as (company, job)."""
		with self._lock:
			if not self._store.remove_running(job_id):
				raise KeyError(job_id)
			started = []
			for waiting_id, company in list(self._store.waiting_jobs()):
				if self._store.count_running() >= self._slots:
					break
				if not self.can_start(company):
					continue
				self._store.remove_waiting(waiting_id)
				self._launch(company, waiting_id)
				started.append((company, waiting_id))
			return started

	def running(self) -> dict[str, str]:
		"""Running jobs in start order, as job to company."""
		with self._lock:
			return self._store.running_jobs()

	def waiting(self) -> list[tuple[str, str]]:
		"""Waiting jobs in arrival order, as (job, company)."""
		with self._lock:
			return self._store.waiting_jobs()

	def _launch(self, company: str, job_id: str) -> None:
		# The slot is taken before the start call. A failed start gives the slot back.
		self._store.add_running(company, job_id)
		try:
			self._start(company, job_id)
		except Exception:
			self._store.remove_running(job_id)
			raise
