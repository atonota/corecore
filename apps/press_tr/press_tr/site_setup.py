# SPDX-License-Identifier: AGPL-3.0
"""One company site per setup request (CC-04, contracts/idempotency.md sections 4 to 6).

The client sends a request number in the `Idempotency-Key` header. The number is valid together
with the team. The server writes the number and the company name as a "PTR Site Setup Request"
and commits it before the site exists. Then it asks the setup service for the site.

- The same number and the same company name return the first site again. No second site opens.
- A request that comes while the first one still runs waits for the first site.
- The same number with another company name is refused with 422.
- The setup has two steps (CC-71). First Press opens the site. Then the initial site settings
  are written. The server commits the site on the request as soon as the first step ends.
- When the site step fails, the server deletes the request, so a retry starts again.
- When the settings step fails, the request keeps its site and frees its lock. A retry with the
  same number runs only the settings step. It opens no second site.

CC-70: the request keeps its last successful step. The team owner or admin asks for the progress
with the request number and sees the current step. A number of another team gets the same "not
found" answer as a number that never existed, so no setup detail leaves the team.

CC-P189: Press opens the site and writes its settings with Agent jobs. Both jobs run later. So the
request does not end when the settings job is queued. It waits in the "Settings Queued" step. Two
`doc_events` hooks end it, no loop polls Press:

- The request becomes Done when the Press `Site` is "Active" and the settings job succeeded.
- The request becomes Failed when the settings job failed. An "Error Log" row records why.

Press sets the job and the site status with `frappe.db.set_value`, which runs no hook. The hooks
still run: Press saves every new Active site while it checks its setup wizard, and Press saves an
Agent Job when the Agent refuses it.

The setup service gets the request number too. `PressSiteService` derives the site name from it,
so even a retry after a lost request cannot open a second site.
"""

import hashlib
import re
import time
import unicodedata
import uuid
from typing import Protocol

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime
from werkzeug.exceptions import ServiceUnavailable

REQUEST_DOCTYPE = "PTR Site Setup Request"
HEADER = "Idempotency-Key"
PROCESSING, DONE, FAILED = "Processing", "Done", "Failed"
# CC-70: the setup steps in order. The request saves the last one that succeeded.
REQUEST_SAVED, SITE_ORDERED, SETUP_FINISHED = "Request Saved", "Site Ordered", "Setup Finished"
# CC-P189: the settings job is queued. The request waits for the job and for the Active site.
SETTINGS_QUEUED = "Settings Queued"
STEPS = (REQUEST_SAVED, SITE_ORDERED, SETTINGS_QUEUED, SETUP_FINISHED)
# Press writes site settings with this Agent job type.
SETTINGS_JOB_TYPE = "Update Site Configuration"
JOB_SUCCESS = "Success"
JOB_FAILURES = frozenset({"Failure", "Delivery Failure"})
SITE_ACTIVE = "Active"
FAILURE_TITLE = "press_tr company site setup failed"
UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
MAX_COMPANY_NAME = 140
# The first request holds the number this long. After it the request counts as stopped midway.
LOCK_SECONDS = 120
# A second request waits this long for the first site, then it gets 409 and asks again.
WAIT_SECONDS = 30
POLL_SECONDS = 0.5
RETRY_AFTER_SECONDS = 2
SUBDOMAIN_PREFIX = 20
TURKISH_LETTERS = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


class SiteSetupKeyMissingError(frappe.ValidationError):
	"""The request has no request number, or the number is not a lowercase UUID 4."""

	http_status_code = 400


class SiteSetupKeyReusedError(frappe.ValidationError):
	"""The same request number came with another company name."""

	http_status_code = 422


class SiteSetupInProgressError(frappe.ValidationError):
	"""The first request with this number still runs. The client asks again after 2 seconds."""

	http_status_code = 409


class SiteSetupNotFoundError(frappe.DoesNotExistError):
	"""The team has no setup request with this number. A number of another team counts as unknown."""

	http_status_code = 404


class SiteService(Protocol):
	def create_site(self, *, team: str, request_id: str, company_name: str) -> str:
		"""Open the company site and return its name."""

	def configure_site(self, *, site: str, team: str, request_id: str, company_name: str) -> str | None:
		"""Queue the initial settings of the opened site. Running it twice does no harm.

		Return the name of the queued Agent Job, or None when there is nothing to write.
		"""


class SetupRequests:
	"""The "PTR Site Setup Request" table. Each write is its own short committed transaction."""

	def reserve(self, *, name: str, team: str, request_id: str, company_name: str, attempt: str) -> bool:
		"""Write the request as Processing and commit it. Return False when the row exists."""
		try:
			# ignore-permissions: the endpoint checked the team admin. Customers get no DocType permission.
			frappe.get_doc(
				{
					"doctype": REQUEST_DOCTYPE,
					"team": team,
					"request_id": request_id,
					"company_name": company_name,
					"status": PROCESSING,
					"last_step": REQUEST_SAVED,
					"attempt_id": attempt,
					"lock_expires_at": add_to_date(now_datetime(), seconds=LOCK_SECONDS),
				}
			).insert(ignore_permissions=True, set_name=name)
		except frappe.DuplicateEntryError:
			frappe.db.rollback()
			return False
		frappe.db.commit()
		return True

	def read(self, name: str) -> dict | None:
		"""Read the latest committed row. A new transaction does not see an old snapshot."""
		frappe.db.rollback()
		return frappe.db.get_value(
			REQUEST_DOCTYPE,
			name,
			["team", "company_name", "status", "last_step", "attempt_id", "lock_expires_at", "site"],
			as_dict=True,
		)

	def take_over(self, name: str, attempt: str) -> dict | None:
		"""Take a request whose lock ran out. The row lock lets only one request take it.

		Return the taken row. Its `site` is set when the site step finished earlier.
		"""
		frappe.db.rollback()
		row = frappe.db.get_value(
			REQUEST_DOCTYPE,
			name,
			["status", "last_step", "lock_expires_at", "site"],
			as_dict=True,
			for_update=True,
		)
		if not row or row.status != PROCESSING or get_datetime(row.lock_expires_at) > now_datetime():
			frappe.db.rollback()
			return None
		if row.last_step == SETTINGS_QUEUED:
			# CC-P189: the settings job runs. Only the hooks end this request now.
			frappe.db.rollback()
			return None
		lock = add_to_date(now_datetime(), seconds=LOCK_SECONDS)
		frappe.db.set_value(
			REQUEST_DOCTYPE, name, {"attempt_id": attempt, "lock_expires_at": lock}, update_modified=False
		)
		frappe.db.commit()
		return row

	def mark_site(self, name: str, attempt: str, site: str) -> bool:
		"""Commit the opened site, so the site step never runs again for this request."""
		row = frappe.db.get_value(REQUEST_DOCTYPE, name, ["attempt_id"], as_dict=True, for_update=True)
		if not row or row.attempt_id != attempt:
			frappe.db.rollback()
			return False
		frappe.db.set_value(REQUEST_DOCTYPE, name, {"site": site}, update_modified=False)
		frappe.db.commit()
		return True

	def save_step(self, name: str, attempt: str, step: str) -> bool:
		"""Commit a successful step, only while this attempt still holds the request (CC-70).

		No rollback runs here: the setup service may have written the site in this transaction.
		"""
		row = frappe.db.get_value(
			REQUEST_DOCTYPE, name, ["attempt_id", "status"], as_dict=True, for_update=True
		)
		if not row or row.attempt_id != attempt or row.status != PROCESSING:
			return False
		frappe.db.set_value(REQUEST_DOCTYPE, name, {"last_step": step}, update_modified=False)
		frappe.db.commit()
		return True

	def pause(self, name: str, attempt: str) -> None:
		"""Free the lock after a failed settings step. The next request resumes at once."""
		frappe.db.rollback()
		row = frappe.db.get_value(
			REQUEST_DOCTYPE, name, ["status", "attempt_id"], as_dict=True, for_update=True
		)
		if not row or row.attempt_id != attempt or row.status != PROCESSING:
			frappe.db.rollback()
			return
		frappe.db.set_value(REQUEST_DOCTYPE, name, {"lock_expires_at": now_datetime()}, update_modified=False)
		frappe.db.commit()

	def queue_settings(self, name: str, attempt: str, job: str | None) -> bool:
		"""Save the queued settings job, only while this attempt still holds the request (CC-P189).

		The request stays Processing. The job row of Press is in this transaction too, so both are
		committed together. A hook can never see the job before it sees this step.
		"""
		row = frappe.db.get_value(
			REQUEST_DOCTYPE, name, ["attempt_id", "status"], as_dict=True, for_update=True
		)
		if not row or row.attempt_id != attempt or row.status != PROCESSING:
			frappe.db.rollback()
			return False
		frappe.db.set_value(
			REQUEST_DOCTYPE, name, {"last_step": SETTINGS_QUEUED, "settings_job": job}, update_modified=False
		)
		frappe.db.commit()
		return True

	def waiting_on(self, site: str) -> list:
		"""The requests of `site` that wait for their settings job. Usually one or none."""
		# list-limit: the site name comes from one request number, so one site has one request.
		return frappe.get_all(
			REQUEST_DOCTYPE,
			filters={"site": site, "status": PROCESSING, "last_step": SETTINGS_QUEUED},
			fields=["name", "settings_job"],
		)

	def settle(self, name: str, status: str) -> bool:
		"""End a waiting request as Done or Failed. The hook's own transaction commits it.

		The row lock lets only one hook end the request.
		"""
		row = frappe.db.get_value(
			REQUEST_DOCTYPE, name, ["status", "last_step"], as_dict=True, for_update=True
		)
		if not row or row.status != PROCESSING or row.last_step != SETTINGS_QUEUED:
			return False
		values = {"status": status}
		if status == DONE:
			values["last_step"] = SETUP_FINISHED
		frappe.db.set_value(REQUEST_DOCTYPE, name, values)
		return True

	def release(self, name: str, attempt: str) -> None:
		"""Delete the failed request of this attempt, so a retry starts again."""
		frappe.db.rollback()
		frappe.db.delete(REQUEST_DOCTYPE, {"name": name, "attempt_id": attempt, "status": PROCESSING})
		frappe.db.commit()


class CompanySiteSetup:
	"""Open at most one site for one request number of one team."""

	def __init__(self, requests: SetupRequests, sites: SiteService, *, wait_seconds: float = WAIT_SECONDS):
		self.requests = requests
		self.sites = sites
		self.wait_seconds = wait_seconds

	def request_site(self, *, team: str, request_id, company_name) -> dict:
		if not isinstance(request_id, str) or not UUID4.fullmatch(request_id):
			frappe.throw(_("Something went wrong. Reload the page.", context="press_tr"), SiteSetupKeyMissingError)
		company_name = clean_company_name(company_name)
		name = request_name(team, request_id)
		deadline = time.monotonic() + self.wait_seconds
		while True:
			attempt = uuid.uuid4().hex
			if self.requests.reserve(
				name=name, team=team, request_id=request_id, company_name=company_name, attempt=attempt
			):
				return self._open(name, attempt, request_id, company_name, team)
			row = self.requests.read(name)
			if row is None:
				# The first request failed and deleted its row in the meantime. Reserve again.
				continue
			if row.company_name != company_name:
				frappe.throw(
					_(
						"This action was sent with different details. Reload the page and try again.",
						context="press_tr",
					),
					SiteSetupKeyReusedError,
				)
			if row.status in (DONE, FAILED) or row.last_step == SETTINGS_QUEUED:
				# CC-P189: the answer shows the saved status. Only a Done request is finished.
				return {"request_id": request_id, "site": row.site, "status": row.status, "replayed": True}
			if get_datetime(row.lock_expires_at) <= now_datetime():
				taken = self.requests.take_over(name, attempt)
				if taken:
					return self._open(name, attempt, request_id, company_name, team, site=taken.site)
			if time.monotonic() >= deadline:
				frappe.throw(_("Processing", context="press_tr"), SiteSetupInProgressError)
			time.sleep(POLL_SECONDS)

	def _open(
		self, name: str, attempt: str, request_id: str, company_name: str, team: str, site: str | None = None
	) -> dict:
		"""Run the steps that are not done yet. A `site` from an earlier attempt skips the site step."""
		if not site:
			try:
				site = self.sites.create_site(team=team, request_id=request_id, company_name=company_name)
			except BaseException:
				self.requests.release(name, attempt)
				raise
			if not self.requests.mark_site(name, attempt, site):
				# Another request took the number over after the lock ran out. Its site is the result.
				frappe.throw(_("Processing", context="press_tr"), SiteSetupInProgressError)
		# The setup service accepted the site. If the worker stops now, the request shows this step.
		self.requests.save_step(name, attempt, SITE_ORDERED)
		try:
			job = self.sites.configure_site(
				site=site, team=team, request_id=request_id, company_name=company_name
			)
		except BaseException:
			self.requests.pause(name, attempt)
			raise
		# CC-P189: the settings job is only queued. The `doc_events` hooks end the request later.
		if not self.requests.queue_settings(name, attempt, job):
			# Another request took the number over after the lock ran out. Its site is the result.
			frappe.throw(_("Processing", context="press_tr"), SiteSetupInProgressError)
		return {"request_id": request_id, "site": site, "status": PROCESSING, "replayed": False}

	def progress(self, *, team: str, request_id) -> dict:
		"""Return the steps of one setup request of `team` (CC-70).

		The row name is the digest of the team and the number, so the number of another team finds
		no row. The team on the row is checked again. Both cases end with the same answer.
		"""
		row = None
		if isinstance(request_id, str) and UUID4.fullmatch(request_id):
			row = self.requests.read(request_name(team, request_id))
		if not row or row.team != team:
			frappe.throw(
				_("This setup request was not found.", context="press_tr"), SiteSetupNotFoundError
			)
		done = row.status == DONE
		last_step = SETUP_FINISHED if done else (row.last_step if row.last_step in STEPS else REQUEST_SAVED)
		if not done and last_step == SETUP_FINISHED:
			last_step = SETTINGS_QUEUED
		last_index = STEPS.index(last_step)
		current_index = last_index if done else min(last_index + 1, len(STEPS) - 1)
		progress = {
			"request_id": request_id,
			"status": row.status,
			"last_step": last_step,
			"current_step": STEPS[current_index],
			"step": current_index + 1,
			"step_count": len(STEPS),
			"steps": [
				{"name": step, "label": _(step, context="press_tr"), "done": index <= last_index}
				for index, step in enumerate(STEPS)
			],
		}
		if done:
			progress["site"] = row.site
		elif row.status == FAILED:
			progress["error"] = _(
				"The site settings could not be written. Contact support.", context="press_tr"
			)
		return progress


class PressSetupRecords:
	"""Read the Press records that end a setup request. It changes no Press record."""

	def site_status(self, site: str) -> str | None:
		return frappe.db.get_value("Site", site, "status")

	def job_status(self, job: str) -> str | None:
		return frappe.db.get_value("Agent Job", job, "status")


class SetupCompletion:
	"""End the requests that wait for their settings job (CC-P189). Only hooks call it."""

	def __init__(self, requests: SetupRequests, press: PressSetupRecords):
		self.requests = requests
		self.press = press

	def settle(self, site: str) -> None:
		for row in self.requests.waiting_on(site):
			job_status = self.press.job_status(row.settings_job) if row.settings_job else JOB_SUCCESS
			if job_status in JOB_FAILURES:
				if self.requests.settle(row.name, FAILED):
					frappe.log_error(
						title=FAILURE_TITLE,
						message=f"Agent Job {row.settings_job} of site {site} ended with {job_status}.",
						reference_doctype=REQUEST_DOCTYPE,
						reference_name=row.name,
					)
			elif job_status == JOB_SUCCESS and self.press.site_status(site) == SITE_ACTIVE:
				self.requests.settle(row.name, DONE)


def settle_site_setup(doc, method=None):
	"""`doc_events` hook of Site `on_update`. A saved Active site may end its setup request."""
	if doc.name:
		SetupCompletion(SetupRequests(), PressSetupRecords()).settle(doc.name)


def settle_settings_job(doc, method=None):
	"""`doc_events` hook of Agent Job `on_update`. A failed or finished settings job ends it."""
	if doc.job_type == SETTINGS_JOB_TYPE and doc.site:
		SetupCompletion(SetupRequests(), PressSetupRecords()).settle(doc.site)


class PressSiteService:
	"""Open the site through Press. `press_tr_company_site` in the site config holds the setup.

	Example: {"group": "bench-0001", "plan": "tr-start", "cluster": "Default", "apps": ["frappe"],
	"site_config": {"identity_brand_name": "Atonota"}}

	`site_config` holds the initial settings of every new company site. The operator writes it.
	"""

	def create_site(self, *, team: str, request_id: str, company_name: str) -> str:
		setup = frappe.conf.get("press_tr_company_site")
		if not isinstance(setup, dict) or not setup.get("group") or not setup.get("plan"):
			raise ServiceUnavailable(_("Company site setup is not configured.", context="press_tr"))
		from press.api.site import new

		created = new(
			{
				"name": subdomain(company_name, team, request_id),
				"group": setup["group"],
				"plan": setup["plan"],
				"cluster": setup.get("cluster"),
				"apps": list(setup.get("apps") or ["frappe"]),
			}
		)
		return created["site"]

	def configure_site(self, *, site: str, team: str, request_id: str, company_name: str) -> str | None:
		setup = frappe.conf.get("press_tr_company_site")
		config = setup.get("site_config") if isinstance(setup, dict) else None
		if not config:
			return None
		if not isinstance(config, dict):
			raise ServiceUnavailable(_("Company site setup is not configured.", context="press_tr"))
		# The values come from the operator's setup, not from the customer. Press queues an Agent job.
		job = frappe.get_doc("Site", site).update_site_config(dict(config))
		return getattr(job, "name", None)


def clean_company_name(company_name) -> str:
	if isinstance(company_name, str):
		company_name = " ".join(company_name.split())
		if 0 < len(company_name) <= MAX_COMPANY_NAME:
			return company_name
	frappe.throw(_("Enter the company name.", context="press_tr"), frappe.ValidationError)


def request_name(team: str, request_id: str) -> str:
	"""Row name of a request. Team and number together are unique, so the name is their digest."""
	return hashlib.sha256(f"{team}\n{request_id}".encode()).hexdigest()


def subdomain(company_name: str, team: str, request_id: str) -> str:
	"""A readable site name that the request number fixes. The same request gets the same name."""
	ascii_name = unicodedata.normalize("NFKD", company_name.translate(TURKISH_LETTERS))
	ascii_name = ascii_name.encode("ascii", "ignore").decode().lower()
	words = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:SUBDOMAIN_PREFIX].strip("-") or "site"
	return f"{words}-{request_name(team, request_id)[:8]}"
