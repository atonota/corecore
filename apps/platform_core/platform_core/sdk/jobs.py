# SPDX-License-Identifier: MIT
"""Background jobs that carry the site of the request that queued them (CC-185).

`enqueue` reads the site from the open Frappe context, never from caller arguments. The worker
calls `run_site_job`. It opens that site, runs the job and closes the site again, so the next job
in the same worker process starts without a site. A job without a site is refused. It never runs
on the site of an earlier job.
"""

import re

RUNNER = "platform_core.sdk.jobs.run_site_job"
_RESERVED = frozenset({"site", "job_site", "job_method", "job_kwargs"})
_METHOD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+")


class MissingSiteError(RuntimeError):
	"""The job has no site. It does not run."""


class SiteMismatchError(RuntimeError):
	"""The worker has another site open. The job does not run there."""


def _frappe():
	import frappe

	return frappe


def _clean_site(raw_site) -> str:
	return raw_site.strip() if isinstance(raw_site, str) else ""


class SiteJobs:
	"""Queues and runs jobs bound to one site. Frappe is passed in or imported when first used."""

	def __init__(self, frappe=None):
		self._frappe_module = frappe

	@property
	def _frappe(self):
		return self._frappe_module or _frappe()

	def current_site(self) -> str:
		return _clean_site(getattr(self._frappe.local, "site", None))

	def enqueue(
		self,
		method: str,
		*,
		queue: str = "default",
		timeout: int | None = None,
		enqueue_after_commit: bool = False,
		**kwargs,
	):
		"""Queues `method` with `kwargs` for the site of the open request."""
		if not isinstance(method, str) or not _METHOD.fullmatch(method):
			raise ValueError("The job method must be a dotted Python path")
		reserved = sorted(_RESERVED & set(kwargs))
		if reserved:
			raise ValueError(f"The site comes from the request, not from the field: {', '.join(reserved)}")
		site = self.current_site()
		if not site:
			raise MissingSiteError("No site is open. The job is not queued.")
		return self._frappe.enqueue(
			RUNNER,
			queue=queue,
			timeout=timeout,
			enqueue_after_commit=enqueue_after_commit,
			job_site=site,
			job_method=method,
			job_kwargs=dict(kwargs),
		)

	def run(self, job_site, job_method: str, job_kwargs: dict | None = None):
		"""Runs one queued job on its own site and closes the site context it opened."""
		site = _clean_site(job_site)
		if not site:
			raise MissingSiteError("The job has no site. It does not run.")
		frappe = self._frappe
		open_site = self.current_site()
		if open_site and open_site != site:
			raise SiteMismatchError("The worker has another site open. The job does not run.")
		opened = not open_site
		if opened:
			frappe.init(site=site)
		try:
			if opened:
				frappe.connect()
			return frappe.get_attr(job_method)(**(job_kwargs or {}))
		finally:
			# The worker that opened the site before this job also closes it.
			if opened:
				frappe.destroy()


def enqueue(method: str, **kwargs):
	"""Queues a job for the site of the open request. See `SiteJobs.enqueue`."""
	return SiteJobs().enqueue(method, **kwargs)


def run_site_job(job_site=None, job_method: str = "", job_kwargs: dict | None = None):
	"""The queued method. The worker calls it with the fields that `enqueue` stored."""
	return SiteJobs().run(job_site, job_method, job_kwargs)
