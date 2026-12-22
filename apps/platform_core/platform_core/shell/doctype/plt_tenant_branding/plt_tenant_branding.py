"""The “Tenant Branding” record: the logo and primary color of this tenant site (G-63, G-67)."""

import frappe
from frappe.model.document import Document

from platform_core.shell.branding import safe_color, safe_logo
from platform_core.shell.cache import invalidate_permissions


class PLTTenantBranding(Document):
	"""One record per site. The shell bootstrap returns it to every signed-in user of the site."""

	def validate(self):
		if self.logo and safe_logo(self.logo) is None:
			frappe.throw(
				frappe._("Use a public image file of this site as the logo.", context="shell.branding"),
				frappe.ValidationError,
			)
		if self.primary_color:
			color = safe_color(self.primary_color)
			if color is None:
				frappe.throw(
					frappe._(
						"Enter the primary color as six hexadecimal digits, for example #0a7d5a.",
						context="shell.branding",
					),
					frappe.ValidationError,
				)
			self.primary_color = color

	def on_update(self):
		# Cached bootstrap responses carry the old brand. A committed change retires them.
		invalidate_permissions()
