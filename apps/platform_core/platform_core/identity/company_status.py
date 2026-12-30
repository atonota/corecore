# SPDX-License-Identifier: MIT
"""Company status of a site: active, suspended or closed (CC-75).

Each company has its own Frappe site, so the status belongs to the site. A suspension is a pause: the
company can be opened again. Closing is a permanent decision: a closed company is never opened again,
and it does not go back to suspended either.

- Only an active company lets its members in. `session_policy.before_request` ends a member's cookie
  session on a suspended or closed site.
- `CompanyStatus.change` is the only way to change the status. identity-sync calls it through
  `platform_core.api.identity.set_company_status`.
- A site without a stored status is active. An unknown stored value counts as closed (fail closed).
- CC-P762: closing keeps the site suspended with its closing time for `platform_closure_withdrawal_days`
  (default 32). Reopening in that period removes the time. After it, the company is closed permanently.

The status is kept in the site's own `site_config.json` under `platform_company_status`. Another
company's site is never read or changed. The store comes in through the constructor, so tests use a
temporary site provider instead of a live site.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timedelta
from typing import Protocol

import frappe
from frappe.utils import now_datetime

STATUS_KEY = "platform_company_status"
ACTIVE = "active"
SUSPENDED = "suspended"
CLOSED = "closed"
STATUSES = (ACTIVE, SUSPENDED, CLOSED)
CLOSED_AT_KEY = "platform_company_closed_at"
WITHDRAWAL_DAYS_KEY = "platform_closure_withdrawal_days"
DEFAULT_WITHDRAWAL_DAYS = 32


class SiteStatusStore(Protocol):
	"""Reads and writes the company status of one site."""

	def read(self, site: str, fresh: bool = False) -> str | None: ...

	def write(self, site: str, status: str) -> None: ...

	def lock(self, site: str) -> AbstractContextManager: ...

	def read_closed_at(self, site: str, fresh: bool = False) -> str | None: ...

	def write_closed_at(self, site: str, closed_at: str | None) -> None: ...


class SiteConfigStore:
	"""Keeps the status in the current site's `site_config.json`. It refuses any other site."""

	def read(self, site: str, fresh: bool = False) -> str | None:
		self._require_current(site)
		config = frappe.get_site_config(cached=False) if fresh else frappe.conf
		return config.get(STATUS_KEY)

	def write(self, site: str, status: str) -> None:
		from frappe.installer import update_site_config

		self._require_current(site)
		update_site_config(STATUS_KEY, status, validate=False)
		frappe.local.conf[STATUS_KEY] = status

	def read_closed_at(self, site: str, fresh: bool = False) -> str | None:
		self._require_current(site)
		return (frappe.get_site_config(cached=False) if fresh else frappe.conf).get(CLOSED_AT_KEY)

	def write_closed_at(self, site: str, closed_at: str | None) -> None:
		from frappe.installer import update_site_config

		self._require_current(site)
		# update_site_config removes the key when the value is None.
		update_site_config(CLOSED_AT_KEY, closed_at, validate=False)
		frappe.local.conf[CLOSED_AT_KEY] = closed_at

	def lock(self, site: str) -> AbstractContextManager:
		from frappe.utils.synchronization import filelock

		self._require_current(site)
		return filelock(STATUS_KEY)

	@staticmethod
	def _require_current(site: str) -> None:
		if site != getattr(frappe.local, "site", None):
			raise ValueError("The company status of another site is not read here.")


class CompanyStatus:
	"""The status rules of a company site. Suspension can be undone. Closing cannot."""

	def __init__(self, store: SiteStatusStore):
		self._store = store

	def status(self, site: str, fresh: bool = False) -> str:
		stored = self._store.read(site, fresh=fresh)
		if stored is None or stored == "":
			return ACTIVE
		if stored == SUSPENDED and self._withdrawal_ended(site, fresh):
			return CLOSED
		return stored if stored in STATUSES else CLOSED

	def withdraw_until(self, site: str, fresh: bool = False) -> datetime | None:
		"""The end of the withdrawal period of a pending closure, or None."""
		closed_at = self._store.read_closed_at(site, fresh=fresh)
		if not closed_at:
			return None
		days = int(frappe.conf.get(WITHDRAWAL_DAYS_KEY) or DEFAULT_WITHDRAWAL_DAYS)
		if days <= 0:
			raise ValueError("The withdrawal period must be positive.")
		return datetime.fromisoformat(closed_at) + timedelta(days=days)

	def _withdrawal_ended(self, site: str, fresh: bool) -> bool:
		until = self.withdraw_until(site, fresh)
		return until is not None and now_datetime() >= until

	def access_open(self, site: str) -> bool:
		"""True only for an active company. Members of a suspended or closed company stay out."""
		return self.status(site) == ACTIVE

	def change(self, site: str, wanted: object) -> dict:
		"""Moves the site to `wanted`. The same request gives the same result twice.

		A closed company refuses every status except closed with 409 `CompanyClosed`.
		"""
		# Imported here: `session_policy` loads this module on every request and needs only `access_open`.
		from frappe import _

		from platform_core.identity.exceptions import CompanyClosed, InvalidInput

		if wanted not in STATUSES:
			frappe.throw(
				_("Field {0} must be one of: {1}.", context="platform_core.identity").format(
					"status", ", ".join(STATUSES)
				),
				InvalidInput,
			)
		lock = getattr(self._store, "lock", None)
		with lock(site) if lock else nullcontext():
			current = self.status(site, fresh=True)
			if current == CLOSED and wanted != CLOSED:
				frappe.throw(
					_(
						"The company is closed permanently and cannot be opened again.",
						context="platform_core.identity",
					),
					CompanyClosed,
				)
			# A repeated closing request keeps the first closing time.
			pending = self._store.read_closed_at(site, fresh=True) if current != CLOSED else None
			if wanted == CLOSED and current != CLOSED:
				if not pending:
					pending = now_datetime().isoformat()
					self._store.write_closed_at(site, pending)
				if current != SUSPENDED:
					self._store.write(site, SUSPENDED)
			elif current != wanted:
				self._store.write(site, wanted)
			if wanted == ACTIVE and pending:
				self._store.write_closed_at(site, None)
		return {"site": site, "status": wanted, "members_can_request_access": wanted == ACTIVE}


def service() -> CompanyStatus:
	"""The status service of the current site."""
	return CompanyStatus(SiteConfigStore())
