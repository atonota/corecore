# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.purchasing` (CC-P383).

The trial site keeps two companies. A guest and a buyer of the other company open or change nothing.
"""

from __future__ import annotations

import copy
import sys
from unittest.mock import patch

from platform_core.tests.test_cc_p383 import (
	COMPANY_ALPHA,
	OTHER_COMPANY_BUYER,
	QUOTED_RATES,
	RFQ_ITEMS,
	SUPPLIER_EMAIL,
	SUPPLIER_NAME,
	FakePermissionError,
	PurchasingTrialCase,
	PurchasingTrialSite,
	fresh_key,
)

from erpnext_bridge import purchasing


class TestPurchasingEndpointAccess(PurchasingTrialCase):
	"""Verify guest denial and foreign company denial of every purchasing endpoint."""

	def assert_refused(self, site: PurchasingTrialSite, user: str, action: str, **params) -> None:
		"""Call the endpoint as `user`. It must raise a permission error and leave every record as it was."""
		site.user = user
		before = copy.deepcopy(site.tables)
		sent_before = len(site.sent_emails)
		with self.assertRaises(FakePermissionError):
			self.call_bridge(site, action, **params)
		self.assertEqual(site.tables, before)
		self.assertEqual(len(site.sent_emails), sent_before)

	def new_request(self) -> dict[str, object]:
		return {
			"company": COMPANY_ALPHA,
			"supplier": SUPPLIER_NAME,
			"supplier_email": SUPPLIER_EMAIL,
			"schedule_date": "2027-01-20",
			"items": RFQ_ITEMS,
			"operation_key": fresh_key(),
		}

	def seed_request(self, site: PurchasingTrialSite, *, approved: bool = False) -> str:
		request_name = self.call_bridge(site, "create_request_for_quotation", **self.new_request())["name"]
		if approved:
			self.call_bridge(
				site, "decide_request_for_quotation", request_for_quotation=request_name, approved=True
			)
		return request_name

	def seed_draft_quotation(self, site: PurchasingTrialSite) -> str:
		return self.call_bridge(
			site,
			"create_supplier_quotation_from_rfq",
			request_for_quotation=self.seed_request(site, approved=True),
			supplier=SUPPLIER_NAME,
			rates=QUOTED_RATES,
			operation_key=fresh_key(),
		)["name"]

	def seed_order(self, site: PurchasingTrialSite) -> str:
		order_name = self.call_bridge(
			site,
			"create_purchase_order_from_quotation",
			supplier_quotation=self.seed_submitted_quotation(site),
			schedule_date="2027-01-25",
			operation_key=fresh_key(),
		)["name"]
		self.call_bridge(site, "submit_purchasing_document", doctype="Purchase Order", name=order_name)
		return order_name

	def refuse_new_request(self, user: str) -> None:
		self.assert_refused(PurchasingTrialSite(), user, "create_request_for_quotation", **self.new_request())

	def refuse_decision(self, user: str) -> None:
		site = PurchasingTrialSite()
		request_name = self.seed_request(site)
		for approved in (True, False):
			self.assert_refused(
				site,
				user,
				"decide_request_for_quotation",
				request_for_quotation=request_name,
				approved=approved,
			)

	def refuse_supplier_quotation(self, user: str) -> None:
		site = PurchasingTrialSite()
		request_name = self.seed_request(site, approved=True)
		self.assert_refused(
			site,
			user,
			"create_supplier_quotation_from_rfq",
			request_for_quotation=request_name,
			supplier=SUPPLIER_NAME,
			rates=QUOTED_RATES,
			operation_key=fresh_key(),
		)

	def refuse_purchase_order(self, user: str) -> None:
		site = PurchasingTrialSite()
		quotation_name = self.seed_submitted_quotation(site)
		self.assert_refused(
			site,
			user,
			"create_purchase_order_from_quotation",
			supplier_quotation=quotation_name,
			operation_key=fresh_key(),
		)

	def refuse_purchase_invoice(self, user: str) -> None:
		site = PurchasingTrialSite()
		order_name = self.seed_order(site)
		self.assert_refused(
			site,
			user,
			"create_purchase_invoice_from_order",
			purchase_order=order_name,
			operation_key=fresh_key(),
		)

	def refuse_submission(self, user: str) -> None:
		site = PurchasingTrialSite()
		quotation_name = self.seed_draft_quotation(site)
		self.assert_refused(
			site, user, "submit_purchasing_document", doctype="Supplier Quotation", name=quotation_name
		)

	def test_only_a_human_session_submits(self):
		"""A token, an AI session and a session without a CSRF token cannot submit a draft."""
		site = PurchasingTrialSite()
		quotation_name = self.seed_draft_quotation(site)
		draft = {"doctype": "Supplier Quotation", "name": quotation_name}
		site.request_headers["Authorization"] = "token trial"
		self.assert_refused(site, site.user, "submit_purchasing_document", **draft)
		del site.request_headers["Authorization"]
		site.yz_agent = True
		self.assert_refused(site, site.user, "submit_purchasing_document", **draft)
		site.yz_agent, site.csrf_token = False, None
		self.assert_refused(site, site.user, "submit_purchasing_document", **draft)

	def test_background_job_is_not_a_human_session(self):
		"""Without an HTTP request nobody sits in front of the call, so the approval check refuses it."""
		site = PurchasingTrialSite()
		runtime = site.frappe_module()
		runtime.local.request = None
		with patch.dict(sys.modules, {"frappe": runtime}):
			service = purchasing.ErpnextPurchasingService(frappe_module=runtime, gateway=object())
			with self.assertRaises(FakePermissionError):
				service.require_human_session()

	def test_guest_is_refused_before_doctype_permission_lookup(self):
		"""Even if Guest received a role grant, the endpoint refuses Guest before consulting DocPerm."""
		site = PurchasingTrialSite()
		site.grants["Guest"] = {("Request for Quotation", "create"), ("Company", "read"), ("Supplier", "read")}
		self.assert_refused(site, "Guest", "create_request_for_quotation", **self.new_request())

	def test_create_request_for_quotation_guest_denied(self):
		self.refuse_new_request("Guest")

	def test_create_request_for_quotation_foreign_data_denied(self):
		self.refuse_new_request(OTHER_COMPANY_BUYER)

	def test_decide_request_for_quotation_guest_denied(self):
		self.refuse_decision("Guest")

	def test_decide_request_for_quotation_foreign_data_denied(self):
		self.refuse_decision(OTHER_COMPANY_BUYER)

	def test_create_supplier_quotation_from_rfq_guest_denied(self):
		self.refuse_supplier_quotation("Guest")

	def test_create_supplier_quotation_from_rfq_foreign_data_denied(self):
		self.refuse_supplier_quotation(OTHER_COMPANY_BUYER)

	def test_create_purchase_order_from_quotation_guest_denied(self):
		self.refuse_purchase_order("Guest")

	def test_create_purchase_order_from_quotation_foreign_data_denied(self):
		self.refuse_purchase_order(OTHER_COMPANY_BUYER)

	def test_create_purchase_invoice_from_order_guest_denied(self):
		self.refuse_purchase_invoice("Guest")

	def test_create_purchase_invoice_from_order_foreign_data_denied(self):
		self.refuse_purchase_invoice(OTHER_COMPANY_BUYER)

	def test_submit_purchasing_document_guest_denied(self):
		self.refuse_submission("Guest")

	def test_submit_purchasing_document_foreign_data_denied(self):
		self.refuse_submission(OTHER_COMPANY_BUYER)


# The shared base class holds no test. Hide it, so a test loader does not list it here.
del PurchasingTrialCase


if __name__ == "__main__":
	import unittest

	unittest.main()
