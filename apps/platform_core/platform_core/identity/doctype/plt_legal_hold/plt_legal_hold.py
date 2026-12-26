# SPDX-License-Identifier: MIT
"""Legal hold record of the company site (CC-P323). The rules are in `platform_core.privacy.legal_hold`."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from platform_core.audit_history import AuditEvent, append_audit_event
from platform_core.privacy import legal_hold

CONTEXT = legal_hold.TRANSLATION_CONTEXT
# Fields that a release may set. Every other field stays as it was placed.
RELEASE_FIELDS = ("status", "released_at", "released_by", "release_reason")
PLACED_FIELDS = ("scope", "user", "reference_doctype", "reference_name", "reason", "started_at", "started_by")


class PLTLegalHold(Document):
	def validate(self) -> None:
		legal_hold.require_manager()
		if self.is_new():
			self._place()
		else:
			self._release()

	def _place(self) -> None:
		if self.scope not in legal_hold.SCOPES:
			self._invalid(_("Choose the scope of the legal hold.", context=CONTEXT))
		if not (self.reason or "").strip():
			self._invalid(_("Write the reason of the legal hold.", context=CONTEXT))
		if self.scope == legal_hold.PERSON:
			if not self.user or not frappe.db.exists("User", self.user):
				self._invalid(_("Choose the person under legal hold.", context=CONTEXT))
			self.reference_doctype = self.reference_name = None
		else:
			self.user = None
			if not self.reference_doctype or not frappe.db.exists("DocType", self.reference_doctype):
				self._invalid(_("Choose the document type under legal hold.", context=CONTEXT))
			if self.scope == legal_hold.DOCUMENT_TYPE:
				self.reference_name = None
			elif not self.reference_name or not frappe.db.exists(self.reference_doctype, self.reference_name):
				self._invalid(_("Choose the record under legal hold.", context=CONTEXT))
		self.status = legal_hold.ACTIVE
		self.started_at = now_datetime()
		self.started_by = frappe.session.user
		self.released_at = self.released_by = self.release_reason = None
		self.flags.legal_hold_event = "Legal hold placed"

	def _release(self) -> None:
		before = self.get_doc_before_save()
		if before is None:
			return
		if any(self.get(field) != before.get(field) for field in PLACED_FIELDS):
			self._refuse()
		if before.status == legal_hold.RELEASED:
			# A released hold is final. Nothing changes.
			if any(self.get(field) != before.get(field) for field in RELEASE_FIELDS):
				self._refuse()
			return
		if self.status != legal_hold.RELEASED:
			if any(self.get(field) != before.get(field) for field in RELEASE_FIELDS):
				self._refuse()
			return
		if not (self.release_reason or "").strip():
			self._invalid(_("Write why the legal hold is released.", context=CONTEXT))
		self.released_at = now_datetime()
		self.released_by = frappe.session.user
		self.flags.legal_hold_event = "Legal hold released"

	def on_update(self) -> None:
		event = self.flags.pop("legal_hold_event", None)
		if not event:
			return
		target = self.user if self.scope == legal_hold.PERSON else self.reference_doctype
		if self.scope == legal_hold.RECORD:
			target = f"{self.reference_doctype}/{self.reference_name}"
		append_audit_event(
			AuditEvent(
				subject=event,
				reference_doctype=legal_hold.LEGAL_HOLD,
				reference_name=self.name,
				content=f"{self.scope}: {target}",
			)
		)

	def before_rename(self, *args, **kwargs) -> None:
		self._refuse()

	def on_trash(self) -> None:
		frappe.throw(_("A legal hold is released, never deleted.", context=CONTEXT), frappe.PermissionError)

	@staticmethod
	def _invalid(message: str) -> None:
		frappe.throw(message, frappe.ValidationError)

	@staticmethod
	def _refuse() -> None:
		frappe.throw(
			_("Only the release of an active legal hold can change it.", context=CONTEXT),
			frappe.PermissionError,
		)
