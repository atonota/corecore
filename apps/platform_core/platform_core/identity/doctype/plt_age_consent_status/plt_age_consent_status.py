# SPDX-License-Identifier: MIT
"""Age Consent Status: stores only the evaluated age class and parental consent status (CC-P325)."""

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _
from frappe.model.document import Document

_pending_status_write = ContextVar("age_consent_status_write", default=None)
_FORBIDDEN_BIRTH_ATTRIBUTES = ("age", "birth_date", "date_of_birth", "dob", "birthdate", "birth_year")


@contextmanager
def authorized_age_consent_status_write(document):
	"""Authorize a single `PLT Age Consent Status` document write from `ParentalConsentService`."""
	token = _pending_status_write.set(document)
	try:
		yield document
	finally:
		_pending_status_write.reset(token)


def allow_age_consent_status_write(document) -> bool:
	return _pending_status_write.get() is document


def validate_age_consent_status(document) -> None:
	if not allow_age_consent_status_write(document):
		frappe.throw(
			_("Age consent status changes only through the parental consent service.", context="platform_core.identity"),
			frappe.PermissionError,
		)
	for forbidden_name in _FORBIDDEN_BIRTH_ATTRIBUTES:
		if getattr(document, forbidden_name, None) not in (None, ""):
			frappe.throw(
				_("Date of birth and numeric age cannot be stored.", context="platform_core.identity"),
				frappe.ValidationError,
			)
	if getattr(document, "age_class", None) not in ("minor", "adult"):
		frappe.throw(
			_("Only a valid age class can be stored.", context="platform_core.identity"),
			frappe.ValidationError,
		)


def refuse_age_consent_status_trash() -> None:
	frappe.throw(
		_("Age consent status records cannot be deleted.", context="platform_core.identity"),
		frappe.PermissionError,
	)


class PLTAgeConsentStatus(Document):
	def has_permission(self, permtype="read", *, debug=False, user=None):
		if permtype in ("create", "write") and allow_age_consent_status_write(self):
			return True
		return super().has_permission(permtype, debug=debug, user=user)

	def validate(self) -> None:
		validate_age_consent_status(self)

	def before_rename(self, *args, **kwargs) -> None:
		frappe.throw(
			_("Age consent status records cannot be renamed.", context="platform_core.identity"),
			frappe.PermissionError,
		)

	def on_trash(self) -> None:
		refuse_age_consent_status_trash()
