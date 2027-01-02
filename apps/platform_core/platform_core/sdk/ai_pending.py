# SPDX-License-Identifier: MIT
"""One visible pending AI job per record while the model cannot be reached (CC-P487, AI-12).

The record is saved and edited as usual during an outage. Only its AI step waits. The held job
sits in the site's cache under the record key, so a repeated timeout finds the same job and
creates no second one. A model answer releases it. Retrying the job belongs to CC-P488.

An entry holds the DocType, the record name, the suggested field names and the failure reason.
It holds no record values, so nothing private is kept or sent.
"""

import importlib

CACHE_NAME = "plt_ai_pending_job"
WAITING = "waiting_for_model"


def _frappe():
	# Looked up on each call, so `platform_core.sdk.genui` loads without a Frappe bench.
	return importlib.import_module("frappe")


def _key(doc) -> str:
	return f"{doc.doctype}\x1f{doc.name}"


def hold(doc, fieldnames, reason: str) -> dict:
	"""Hold the AI job of `doc`. An already held job is kept as it is and returned."""
	cache = _frappe().cache
	job = cache.hget(CACHE_NAME, _key(doc))
	if job:
		return job
	job = {"status": WAITING, "doctype": doc.doctype, "name": doc.name, "fields": list(fieldnames), "reason": reason}
	cache.hset(CACHE_NAME, _key(doc), job)
	return job


def release(doc) -> None:
	"""Drop the held AI job of `doc` after the model answered."""
	_frappe().cache.hdel(CACHE_NAME, _key(doc))


def pending_job(doc) -> dict | None:
	"""The held AI job of `doc`, or None. The caller must be able to read the record."""
	frappe = _frappe()
	if not frappe.has_permission(doc.doctype, "read", doc=doc):
		raise frappe.PermissionError
	return frappe.cache.hget(CACHE_NAME, _key(doc))
