# SPDX-License-Identifier: MIT
"""Hold every specialist call to the rights and companies of the user who asked (CC-P368).

- A specialist runs as the signed-in user. It never gets a shared administrator account.
- A specialist cannot change the user during its call. A changed user is put back and the
  call is refused.
- Every record and every company named in the arguments or in the output must be readable
  by the user. Otherwise the call is refused.
- A record the user may not read is reported exactly like a record that does not exist.
  The refusal never carries the record's name or any of its values.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from typing import Any

import frappe
from frappe import _

from .errors import CONTEXT, ToolDenied

COMPANY_DOCTYPE = "Company"
COMPANY_KEY = "company"
# Users that no specialist may act as: a shared administrator or nobody at all.
SHARED_ACCOUNTS = frozenset({"Administrator", "Guest"})
HIDDEN_RECORD_CODE = "not_found"
IDENTITY_CHANGED_CODE = "identity_changed"
MAX_WALK_DEPTH = 32

PermissionChecker = Callable[[str, str, str], bool]


def site_permission_checker(doctype: str, name: str, user: str) -> bool:
	"""Ask Frappe whether the user may read the record, with role and user permissions.

	`frappe.has_permission` loads the document. A missing document raises
	`DoesNotExistError`. It is turned into a refusal, so a missing and a forbidden record
	give the same answer.
	"""
	try:
		return bool(frappe.has_permission(doctype, "read", doc=name, user=user))
	except frappe.DoesNotExistError:
		return False


def _current_user() -> str | None:
	return getattr(getattr(frappe, "session", None), "user", None)


def _restore_user(user: str) -> None:
	frappe.set_user(user)


def hidden_record() -> ToolDenied:
	"""The single refusal for a missing or forbidden record. It names nothing."""
	return ToolDenied(HIDDEN_RECORD_CODE, _("The record was not found.", context=CONTEXT))


def is_shared_account(user: Any) -> bool:
	"""Return true when the user cannot stand for one real person."""
	return not isinstance(user, str) or not user.strip() or user in SHARED_ACCOUNTS


class SpecialistAccessGuard:
	"""Run a specialist call as the user who asked and check what goes in and comes out."""

	def __init__(
		self,
		*,
		user_reader: Callable[[], str | None] = _current_user,
		user_restorer: Callable[[str], None] = _restore_user,
		permission_checker: PermissionChecker = site_permission_checker,
	) -> None:
		self._user_reader = user_reader
		self._user_restorer = user_restorer
		self._permission_checker = permission_checker

	def acting_user(self) -> str:
		"""Return the user the call runs as. A shared account is refused."""
		user = self._user_reader()
		if is_shared_account(user):
			raise ToolDenied(
				"identity_not_propagated",
				_("A specialist must run as the signed-in user, not a shared account.", context=CONTEXT),
			)
		return user

	def check_arguments(self, arguments: Any) -> None:
		"""Refuse before the call when the arguments name a record or company the user cannot read."""
		self._require_readable(arguments, self.acting_user())

	def run(self, call: Callable[[], Any]) -> Any:
		"""Run the specialist call as the acting user. Return its output only if the user may read it."""
		user = self.acting_user()
		try:
			output = call()
		except (frappe.PermissionError, frappe.DoesNotExistError):
			self._keep_user(user)
			raise hidden_record() from None
		except BaseException:
			self._keep_user(user)
			raise
		self._keep_user(user)
		self._require_readable(output, user)
		return output

	def _keep_user(self, user: str) -> None:
		if self._user_reader() == user:
			return
		self._user_restorer(user)
		raise ToolDenied(
			IDENTITY_CHANGED_CODE,
			_("The specialist tried to act as another user. The call was stopped.", context=CONTEXT),
		)

	def _require_readable(self, payload: Any, user: str) -> None:
		for doctype, name in self.record_references(payload):
			if not self._permission_checker(doctype, name, user):
				raise hidden_record()

	@classmethod
	def record_references(cls, payload: Any) -> Iterator[tuple[str, str]]:
		"""Yield `(doctype, name)` for every record and company that the payload names.

		A mapping with string `doctype` and `name` names a record. A mapping with a string
		`company` names a company.
		"""
		yield from cls._walk(payload, 0)

	@classmethod
	def _walk(cls, payload: Any, depth: int) -> Iterator[tuple[str, str]]:
		if depth > MAX_WALK_DEPTH:
			# Data this deep cannot be checked, so it is not returned.
			raise hidden_record()
		if isinstance(payload, Mapping):
			doctype = payload.get("doctype")
			name = payload.get("name")
			if isinstance(doctype, str) and doctype and isinstance(name, str) and name:
				yield doctype, name
			company = payload.get(COMPANY_KEY)
			if isinstance(company, str) and company:
				yield COMPANY_DOCTYPE, company
			for nested in payload.values():
				yield from cls._walk(nested, depth + 1)
		elif isinstance(payload, (list, tuple, set, frozenset)):
			for nested in payload:
				yield from cls._walk(nested, depth + 1)


__all__ = [
	"HIDDEN_RECORD_CODE",
	"IDENTITY_CHANGED_CODE",
	"SpecialistAccessGuard",
	"hidden_record",
	"is_shared_account",
	"site_permission_checker",
]
