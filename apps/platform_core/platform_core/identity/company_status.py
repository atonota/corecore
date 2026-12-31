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
- CC-P762: closing keeps the site suspended until the end of the withdrawal period. Press sends that
  end (`withdraw_until`), so both servers use one period. Only an explicit withdrawal reopens the
  company in the period and removes the end. After it, the company is closed permanently. A separate
  closing mark keeps a closing without a valid end, so an ordinary `active` cannot open it. A
  suspension from before the closing, or one that comes in the period, is kept apart. After a
  withdrawal that company stays suspended.

The status is kept in the site's own `site_config.json` under `platform_company_status`. Another
company's site is never read or changed. The store comes in through the constructor, so tests use a
temporary site provider instead of a live site.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from typing import Protocol

import frappe

STATUS_KEY = "platform_company_status"
ACTIVE = "active"
SUSPENDED = "suspended"
CLOSED = "closed"
STATUSES = (ACTIVE, SUSPENDED, CLOSED)
WITHDRAW_UNTIL_KEY = "platform_company_withdraw_until"
CLOSING_KEY = "platform_company_closing"
KEEP_SUSPENDED_KEY = "platform_company_keep_suspended"


class SiteStatusStore(Protocol):
	"""Reads and writes the company status of one site."""

	def read(self, site: str, fresh: bool = False) -> str | None: ...

	def write(self, site: str, status: str) -> None: ...

	def lock(self, site: str) -> AbstractContextManager: ...

	def read_withdraw_until(self, site: str, fresh: bool = False) -> str | None: ...

	def write_withdraw_until(self, site: str, until: str | None) -> None: ...

	def read_closing(self, site: str, fresh: bool = False) -> bool: ...

	def write_closing(self, site: str, closing: bool) -> None: ...

	def read_keep_suspended(self, site: str, fresh: bool = False) -> bool: ...

	def write_keep_suspended(self, site: str, keep: bool) -> None: ...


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

	def read_withdraw_until(self, site: str, fresh: bool = False) -> str | None:
		self._require_current(site)
		return (frappe.get_site_config(cached=False) if fresh else frappe.conf).get(WITHDRAW_UNTIL_KEY)

	def write_withdraw_until(self, site: str, until: str | None) -> None:
		from frappe.installer import update_site_config

		self._require_current(site)
		# Python None stores JSON null. Readers treat it as an unset value.
		update_site_config(WITHDRAW_UNTIL_KEY, until, validate=False)
		frappe.local.conf[WITHDRAW_UNTIL_KEY] = until

	def read_closing(self, site: str, fresh: bool = False) -> bool:
		self._require_current(site)
		return bool((frappe.get_site_config(cached=False) if fresh else frappe.conf).get(CLOSING_KEY))

	def write_closing(self, site: str, closing: bool) -> None:
		from frappe.installer import update_site_config

		self._require_current(site)
		# Python None stores JSON null. Readers treat it as an unset value.
		mark = 1 if closing else None
		update_site_config(CLOSING_KEY, mark, validate=False)
		frappe.local.conf[CLOSING_KEY] = mark

	def read_keep_suspended(self, site: str, fresh: bool = False) -> bool:
		self._require_current(site)
		return bool((frappe.get_site_config(cached=False) if fresh else frappe.conf).get(KEEP_SUSPENDED_KEY))

	def write_keep_suspended(self, site: str, keep: bool) -> None:
		from frappe.installer import update_site_config

		self._require_current(site)
		mark = 1 if keep else None
		update_site_config(KEEP_SUSPENDED_KEY, mark, validate=False)
		frappe.local.conf[KEEP_SUSPENDED_KEY] = mark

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
		if stored in (None, "", ACTIVE):
			# A withdrawal writes the resulting status first. Until the last closing key is
			# cleared it can still fail, so a staged activation must not grant access.
			if not self._store.read_closing(site, fresh=fresh) and not self._store.read_withdraw_until(
				site, fresh=fresh
			):
				return ACTIVE
			stored = SUSPENDED
		if stored == SUSPENDED and self._withdrawal_ended(site, fresh):
			return CLOSED
		return stored if stored in STATUSES else CLOSED

	def _withdrawal_ended(self, site: str, fresh: bool) -> bool:
		stored = self._store.read_withdraw_until(site, fresh=fresh)
		if not stored:
			return False
		# A broken stored end fails closed: the company counts as closed.
		until = parse_withdraw_until(stored)
		return until is None or utc_now() >= until

	def access_open(self, site: str) -> bool:
		"""True only for an active company. Members of a suspended or closed company stay out."""
		return self.status(site) == ACTIVE

	def change(
		self, site: str, wanted: object, *, withdraw: object = None, withdraw_until: object = None
	) -> dict:
		"""Moves the site to `wanted`. The same request gives the same result twice.

		A closed company refuses every status except closed with 409 `CompanyClosed`. A closing
		company opens only with `withdraw=True`. Another `active`, for example after a payment, is
		refused with 409 and the closing goes on. A company that was suspended before the closing,
		or in it, stays suspended after the withdrawal.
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
		if withdraw is not None and not isinstance(withdraw, bool):
			frappe.throw(
				_("Field {0} must be true or false.", context="platform_core.identity").format("withdraw"),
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
			pending = self._store.read_withdraw_until(site, fresh=True) if current != CLOSED else None
			# The mark stays when Press sent no valid end, so the closing is not lost.
			closing = current != CLOSED and (bool(pending) or self._store.read_closing(site, fresh=True))
			if wanted == ACTIVE and closing and withdraw is not True:
				frappe.throw(
					_(
						"The company is closing. Only a withdrawal of the closure opens it again.",
						context="platform_core.identity",
					),
					CompanyClosed,
				)
			if wanted == CLOSED and current != CLOSED:
				if not closing:
					# Capture the original status before the closing mark blocks access.
					# A retry after that mark must not mistake our own suspension for an old one.
					keep = current == SUSPENDED
					if self._store.read_keep_suspended(site, fresh=True) != keep:
						self._store.write_keep_suspended(site, keep)
					self._store.write_closing(site, True)
				if self._store.read(site, fresh=True) != SUSPENDED:
					self._store.write(site, SUSPENDED)
				# A repeated closing request keeps the first end. A marked closing also takes an end
				# that has passed, for example after a period setting was repaired, and is then closed.
				if not pending:
					end = self._valid_end(withdraw_until, past=closing)
					self._store.write_withdraw_until(site, end.isoformat())
			elif wanted == SUSPENDED and closing:
				# A suspension in the period stays after a withdrawal.
				self._store.write_keep_suspended(site, True)
			elif wanted == ACTIVE and withdraw is True and not closing:
				# A withdrawal can cancel a pending closure only. A retry is not a reactivation.
				wanted = current
			elif current != wanted:
				# Keep the end until the status is durable. A retry still has the original deadline.
				keep = closing and self._store.read_keep_suspended(site, fresh=True)
				if keep:
					wanted = SUSPENDED
				self._store.write(site, wanted)
				if closing:
					self._store.write_closing(site, False)
				if pending:
					self._store.write_withdraw_until(site, None)
				if keep:
					self._store.write_keep_suspended(site, False)
		return {"site": site, "status": wanted, "members_can_request_access": wanted == ACTIVE}

	@staticmethod
	def _valid_end(withdraw_until: object, *, past: bool = False) -> datetime:
		from frappe import _

		from platform_core.identity.exceptions import InvalidInput

		until = parse_withdraw_until(withdraw_until)
		if until is None or (until <= utc_now() and not past):
			frappe.throw(
				_("Field {0} must be a later date and time.", context="platform_core.identity").format(
					"withdraw_until"
				),
				InvalidInput,
			)
		return until


def utc_now() -> datetime:
	return datetime.now(UTC)


def parse_withdraw_until(text: object) -> datetime | None:
	"""An ISO date and time with its zone, in UTC, or None.

	Press and the company site may keep different system times, so a time without a zone is refused.
	"""
	if not isinstance(text, str) or len(text) > 32:
		return None
	try:
		until = datetime.fromisoformat(text)
	except ValueError:
		return None
	return until.astimezone(UTC) if until.tzinfo is not None else None


def service() -> CompanyStatus:
	"""The status service of the current site."""
	return CompanyStatus(SiteConfigStore())
