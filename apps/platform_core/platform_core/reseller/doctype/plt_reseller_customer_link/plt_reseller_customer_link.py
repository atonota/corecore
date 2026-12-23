# SPDX-License-Identifier: MIT
"""The “PLT Reseller Customer Link” record: one reseller tenant sees one customer tenant."""

import frappe
from frappe.model.document import Document


class PLTResellerCustomerLink(Document):
	def validate(self):
		self.reseller_tenant = (self.reseller_tenant or "").strip()
		self.customer_tenant = (self.customer_tenant or "").strip()


def on_doctype_update():
	"""G-150: `list_customers` filters by `reseller_tenant` and sorts by `customer_tenant`.

	The query plan chose this index. The PR of AJA-6867 holds the EXPLAIN output.
	"""
	frappe.db.add_index("PLT Reseller Customer Link", ["reseller_tenant", "customer_tenant"])
