# SPDX-License-Identifier: MIT
# Copyright (c) 2026, Platform and contributors
# For license information, please see license.txt

from frappe.model.document import Document

from platform_core.identity import enterprise_membership

WRITE_PERMISSIONS = frozenset({"create", "write", "delete", "cancel", "submit", "amend"})


class PLTOrganizationMembership(Document):
	"""Membership of one user in one organisation, derived from idpass by identity-sync (CC-P346)."""

	def before_insert(self):
		enterprise_membership.membership_before_insert(self)

	def validate(self):
		enterprise_membership.membership_validate(self)

	def before_rename(self, *args, **kwargs):
		enterprise_membership.membership_before_rename(self)

	def on_update(self):
		enterprise_membership.membership_on_update(self)

	def on_trash(self):
		enterprise_membership.membership_on_trash(self)

	def has_permission(self, permtype="read", *, debug=False, user=None):
		if permtype in WRITE_PERMISSIONS:
			return enterprise_membership.may_write_membership()
		return super().has_permission(permtype, debug=debug, user=user)


def on_doctype_update():
	from platform_core.identity.membership_uniqueness import ensure

	ensure()
