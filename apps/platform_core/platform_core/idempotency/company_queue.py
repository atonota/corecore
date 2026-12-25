# SPDX-License-Identifier: MIT
"""Bulk job queue with a running limit per company (CC-23).

The workers have a fixed number of slots. Each company may hold only `per_company` of them, so
one company never fills every slot. Jobs wait in arrival order. When a slot is free, the queue
starts the oldest waiting job whose company is under its limit. A newer job of another company
may therefore start before an older job of a company at its limit.

The queue does not run jobs itself. It calls the `start` service given to the constructor.
`platform_core.idempotency.bulk` gives the background queue as this service. The caller reports
the end of a job with `finish`. The module does not import Frappe, so its rule is tested alone.
"""

from collections.abc import Callable
from threading import Lock

RUNNING = "running"
WAITING = "waiting"

__all__ = ["RUNNING", "WAITING", "CompanyJobQueue"]


class CompanyJobQueue:
	"""Starts each job when a slot is free and its company is under the company limit."""

	def __init__(self, *, slots: int, per_company: int, start: Callable[[str, str], None]):
		for name, value in (("slots", slots), ("per_company", per_company)):
			if not isinstance(value, int) or isinstance(value, bool) or value < 1:
				raise ValueError(f"{name} must be a positive whole number.")
		self._slots = slots
		self._per_company = per_company
		self._start = start
		self._running: dict[str, str] = {}
		self._waiting: list[tuple[str, str]] = []
		self._lock = Lock()

	def submit(self, company: str, job_id: str) -> str:
		"""Add a job of a company. Returns `running` when it started, `waiting` when it waits."""
		if not isinstance(company, str) or not company:
			raise ValueError("company is required.")
		if not isinstance(job_id, str) or not job_id:
			raise ValueError("job_id is required.")
		with self._lock:
			if job_id in self._running or any(waiting_id == job_id for waiting_id, _ in self._waiting):
				raise ValueError("job_id is already in the queue.")
			if not self._can_start(company):
				self._waiting.append((job_id, company))
				return WAITING
			self._launch(company, job_id)
			return RUNNING

	def finish(self, job_id: str) -> list[tuple[str, str]]:
		"""Free the slot of a finished job. Returns the waiting jobs that started, as (company, job)."""
		with self._lock:
			if job_id not in self._running:
				raise KeyError(job_id)
			del self._running[job_id]
			started = []
			for waiting_id, company in list(self._waiting):
				if len(self._running) >= self._slots:
					break
				if not self._can_start(company):
					continue
				self._waiting.remove((waiting_id, company))
				self._launch(company, waiting_id)
				started.append((company, waiting_id))
			return started

	def running(self) -> dict[str, str]:
		"""Running jobs in start order, as job to company."""
		with self._lock:
			return dict(self._running)

	def waiting(self) -> list[tuple[str, str]]:
		"""Waiting jobs in arrival order, as (job, company)."""
		with self._lock:
			return list(self._waiting)

	def _can_start(self, company: str) -> bool:
		if len(self._running) >= self._slots:
			return False
		held = sum(1 for owner in self._running.values() if owner == company)
		return held < self._per_company

	def _launch(self, company: str, job_id: str) -> None:
		# The slot is taken before the start call. A failed start gives the slot back.
		self._running[job_id] = company
		try:
			self._start(company, job_id)
		except Exception:
			del self._running[job_id]
			raise
