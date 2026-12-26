# SPDX-License-Identifier: MIT
"""Immutable audit document controller for `PLT Support Session` (CC-P229)."""

from frappe.model.document import Document

from platform_core.audit_history import AuditHistoryTamperError, enforce_append_only_audit
from platform_core.identity.support_session import may_open_support_session


class PLTSupportSession(Document):
	"""Append-only record of a consented support session opened on this site."""

	def before_insert(self) -> None:
		if not may_open_support_session(self):
			import frappe

			frappe.throw(
				frappe._(
					"Audit history records are append-only and cannot be modified.",
					context="platform_core.audit",
				),
				AuditHistoryTamperError,
			)

	def validate(self) -> None:
		enforce_append_only_audit(self, "validate")
		if self.is_new() and not may_open_support_session(self):
			import frappe

			frappe.throw(
				frappe._(
					"Audit history records are append-only and cannot be modified.",
					context="platform_core.audit",
				),
				AuditHistoryTamperError,
			)

	def before_rename(self, *_args, **_kwargs) -> None:
		enforce_append_only_audit(self, "before_rename")

	def on_trash(self) -> None:
		enforce_append_only_audit(self, "on_trash")

	def has_permission(self, permtype: str = "read", *, debug: bool = False, user: str | None = None):
		if permtype == "create":
			return may_open_support_session(self)
		if permtype in {"write", "delete", "cancel", "submit", "amend"}:
			return False
		return super().has_permission(permtype, debug=debug, user=user)
