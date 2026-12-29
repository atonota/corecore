# SPDX-License-Identifier: MIT
"""Parental Consent: append-only record of guardian e-mail confirmation (CC-P325)."""

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _
from frappe.model.document import Document

_pending_consent_create = ContextVar("parental_consent_create", default=None)
_FORBIDDEN_BIRTH_ATTRIBUTES = ("age", "birth_date", "date_of_birth", "dob", "birthdate", "birth_year")


@contextmanager
def authorized_parental_consent_create(document):
	"""Authorize inserting one verified `PLT Parental Consent` document from `ParentalConsentService`."""
	token = _pending_consent_create.set(document)
	try:
		yield document
	finally:
		_pending_consent_create.reset(token)


def allow_parental_consent_create(document) -> bool:
	return _pending_consent_create.get() is document and document.is_new()


def validate_parental_consent(document) -> None:
	if not document.is_new():
		frappe.throw(
			_("A parental consent record cannot be changed.", context="platform_core.identity"),
			frappe.PermissionError,
		)
	if not allow_parental_consent_create(document):
		frappe.throw(
			_("A parental consent record is written only after guardian e-mail confirmation.", context="platform_core.identity"),
			frappe.PermissionError,
		)
	for forbidden_name in _FORBIDDEN_BIRTH_ATTRIBUTES:
		if getattr(document, forbidden_name, None) not in (None, ""):
			frappe.throw(
				_("Date of birth and numeric age cannot be stored.", context="platform_core.identity"),
				frappe.ValidationError,
			)


def refuse_parental_consent_trash() -> None:
	frappe.throw(
		_("A parental consent record cannot be deleted.", context="platform_core.identity"),
		frappe.PermissionError,
	)


class PLTParentalConsent(Document):
	def has_permission(self, permtype="read", *, debug=False, user=None):
		if permtype == "create" and allow_parental_consent_create(self):
			return True
		return super().has_permission(permtype, debug=debug, user=user)

	def validate(self) -> None:
		validate_parental_consent(self)

	def before_rename(self, *args, **kwargs) -> None:
		frappe.throw(
			_("A parental consent record cannot be changed.", context="platform_core.identity"),
			frappe.PermissionError,
		)

	def on_trash(self) -> None:
		refuse_parental_consent_trash()
