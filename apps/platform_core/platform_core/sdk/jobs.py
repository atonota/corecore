# SPDX-License-Identifier: MIT
"""Background jobs that carry the site, user and language of the request that queued them.

CC-185, CC-P305 and TEN-05. `enqueue` reads the site, session user and active session language
from the open Frappe context, never from caller arguments. A worker that opens the site itself
signs in the queued user, or Guest, never the Administrator of `frappe.connect`. The worker calls `run_site_job`. It opens that site, applies the queued language
while the job runs, restores the previous language afterwards and closes any site context it
opened, so the next job in the same worker process starts clean. A job without a site is refused.
It never runs on the site of an earlier job.
"""

import re
from collections.abc import Mapping
from contextlib import contextmanager

from platform_core.locale_chain import is_open_language

RUNNER = "platform_core.sdk.jobs.run_site_job"
_RESERVED = frozenset({"site", "job_site", "job_method", "job_kwargs", "job_language", "job_user"})
_METHOD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+")
_LANGUAGE_TAG = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


class MissingSiteError(RuntimeError):
	"""The job has no site. It does not run."""


class SiteMismatchError(RuntimeError):
	"""The worker has another site open. The job does not run there."""


def _frappe():
	import frappe

	return frappe


def _clean_site(raw_site) -> str:
	return raw_site.strip() if isinstance(raw_site, str) else ""


def _clean_language(raw_language) -> str:
	if not isinstance(raw_language, str):
		return ""
	candidate = raw_language.strip().replace("_", "-")
	if not candidate or not _LANGUAGE_TAG.fullmatch(candidate):
		return ""
	parts = candidate.split("-")
	normalized = [parts[0].lower()]
	for subtag in parts[1:]:
		if len(subtag) == 2 and subtag.isalpha():
			normalized.append(subtag.upper())
		elif len(subtag) == 4 and subtag.isalpha():
			normalized.append(subtag.title())
		else:
			normalized.append(subtag.lower())
	return "-".join(normalized)


@contextmanager
def _preserve_language_context(local, language: str):
	"""Apply `language` on `frappe.local` for one job and restore the prior worker state on exit."""
	had_lang = hasattr(local, "lang")
	previous_lang = getattr(local, "lang", None)
	active_job = getattr(local, "job", None)
	job_is_dict = isinstance(active_job, dict)
	if active_job is None:
		had_resolved = False
		previous_resolved = None
	elif job_is_dict:
		had_resolved = "lang_resolved" in active_job
		previous_resolved = active_job.get("lang_resolved")
	else:
		had_resolved = hasattr(active_job, "lang_resolved")
		previous_resolved = getattr(active_job, "lang_resolved", None)
	try:
		if language:
			local.lang = language
			if active_job is not None:
				if job_is_dict:
					active_job["lang_resolved"] = True
				else:
					active_job.lang_resolved = True
		yield
	finally:
		if active_job is not None:
			if job_is_dict:
				if had_resolved:
					active_job["lang_resolved"] = previous_resolved
				else:
					active_job.pop("lang_resolved", None)
			elif had_resolved:
				active_job.lang_resolved = previous_resolved
			elif hasattr(active_job, "lang_resolved"):
				delattr(active_job, "lang_resolved")
		if had_lang:
			local.lang = previous_lang
		elif hasattr(local, "lang"):
			delattr(local, "lang")


class SiteJobs:
	"""Queues and runs jobs bound to one site. Frappe is passed in or imported when first used."""

	def __init__(self, frappe=None):
		self._frappe_module = frappe

	@property
	def _frappe(self):
		return self._frappe_module or _frappe()

	def current_site(self) -> str:
		return _clean_site(getattr(self._frappe.local, "site", None))

	def current_user(self) -> str:
		session = getattr(self._frappe.local, "session", None)
		return _clean_site(getattr(session, "user", None))

	def current_language(self) -> str:
		local = getattr(self._frappe, "local", None)
		language = _clean_language(getattr(local, "lang", None))
		if language:
			return language
		form = getattr(local, "form_dict", None)
		if isinstance(form, Mapping):
			return _clean_language(form.get("_lang"))
		return ""

	def enqueue(
		self,
		method: str,
		*,
		queue: str = "default",
		timeout: int | None = None,
		enqueue_after_commit: bool = False,
		**kwargs,
	):
		"""Queues `method` with `kwargs` for the site, user and language of the open request."""
		if not isinstance(method, str) or not _METHOD.fullmatch(method):
			raise ValueError("The job method must be a dotted Python path")
		reserved = sorted(_RESERVED & set(kwargs))
		if reserved:
			raise ValueError(f"The site comes from the request, not from the field: {', '.join(reserved)}")
		site = self.current_site()
		if not site:
			raise MissingSiteError("No site is open. The job is not queued.")
		language = self.current_language()
		return self._frappe.enqueue(
			RUNNER,
			queue=queue,
			timeout=timeout,
			enqueue_after_commit=enqueue_after_commit,
			job_site=site,
			job_method=method,
			job_kwargs=dict(kwargs),
			job_language=language or None,
			job_user=self.current_user() or None,
		)

	def run(
		self,
		job_site,
		job_method: str,
		job_kwargs: dict | None = None,
		job_language: str | None = None,
		job_user: str | None = None,
	):
		"""Runs one queued job on its own site as the queued user and closes any opened site."""
		site = _clean_site(job_site)
		if not site:
			raise MissingSiteError("The job has no site. It does not run.")
		frappe = self._frappe
		open_site = self.current_site()
		if open_site and open_site != site:
			raise SiteMismatchError("The worker has another site open. The job does not run.")
		language = _clean_language(job_language)
		if language and not is_open_language(language):
			# A job queued before the language closed (D-19). The before_job hook picks an open one.
			language = ""
		opened = not open_site
		if opened:
			frappe.init(site=site)
		try:
			if opened:
				frappe.connect()
				# `connect` signs in Administrator. The job keeps the permissions of its own user.
				frappe.set_user(_clean_site(job_user) or "Guest")
			with _preserve_language_context(frappe.local, language):
				return frappe.get_attr(job_method)(**(job_kwargs or {}))
		finally:
			# The worker that opened the site before this job also closes it.
			if opened:
				frappe.destroy()


def enqueue(method: str, **kwargs):
	"""Queues a job for the site and language of the open request. See `SiteJobs.enqueue`."""
	return SiteJobs().enqueue(method, **kwargs)


def run_site_job(
	job_site=None,
	job_method: str = "",
	job_kwargs: dict | None = None,
	job_language: str | None = None,
	job_user: str | None = None,
):
	"""The queued method. The worker calls it with the fields that `enqueue` stored."""
	return SiteJobs().run(job_site, job_method, job_kwargs, job_language=job_language, job_user=job_user)
