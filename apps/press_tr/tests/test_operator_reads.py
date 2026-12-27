# SPDX-License-Identifier: AGPL-3.0
"""CW-P37, CW-P38, CW-P39: a billing operator reads customers, one customer and waiting transfers.

The tests call ``press_tr.api.ops`` on the in-memory operator site of CC-P202. Only synthetic
sample data is used.
"""

import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

import yaml

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
	sys.path.insert(0, str(TESTS_DIR))

from panel_read_stubs import PanelSite, load_endpoint
from test_cc_p202 import (
	BALANCE_TRANSACTION_DOCTYPE,
	CUSTOMER_USER,
	SERVICE_ACCOUNT,
	SUPPORT_OPERATOR,
	FakePermissionError,
	FakeValidationError,
)

CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "press_tr.openapi.yaml"
READS = {
	"search_customers": {"query": "alpha"},
	"customer_overview": {"team": "team-alpha"},
	"customer_billing": {"team": "team-alpha"},
	"list_pending_transfers": {},
}
WRITES = (
	"allocate_credit",
	"extend_payment_due",
	"suspend_team",
	"unsuspend_team",
	"mark_as_uncollectible",
	"refund_invoice",
	"refund_credit",
)


class OperatorReadCase(unittest.TestCase):
	def setUp(self):
		self.site = PanelSite()
		self.site.records["Team"]["team-alpha"].update(
			team_title="Alpha", company_name="Alpha Tekstil", enabled=1, country="Türkiye"
		)
		self.site.records["Team"]["team-beta"].update(team_title="Beta 100%", enabled=0)
		self.framework, self.ops = load_endpoint(self, self.site, "press_tr.api.ops")

	def add_invoice(self, name, *, team="team-alpha", due_date="2027-01-10", amount=1000, **fields):
		self.site.add(
			"Invoice",
			name,
			**{
				"team": team,
				"status": "Unpaid",
				"docstatus": 0,
				"currency": "TRY",
				"amount_due_with_tax": amount,
				"due_date": due_date,
				"period_start": "2026-12-01",
				"period_end": "2026-12-31",
				**fields,
			},
		)

	def transfer(self, reference, amount="800.00", team="team-alpha"):
		recorded = self.ops.record_bank_transfer(
			team=team,
			amount=amount,
			bank_account="TR330006100519786457841326",
			bank_reference=reference,
			reason="Sample wire receipt",
		)
		self.site.records["PTR Bank Transfer"][recorded["name"]]["creation"] = "2026-12-26 15:00:00"
		return recorded

	def credit_of(self, transfer):
		return self.site.records[BALANCE_TRANSACTION_DOCTYPE][transfer["balance_transaction"]]


class OperatorReadAccessTest(OperatorReadCase):
	def test_everyone_except_the_billing_operator_is_refused_before_any_read(self):
		for user in ("Guest", CUSTOMER_USER, SUPPORT_OPERATOR, SERVICE_ACCOUNT, "Administrator"):
			self.site.user = user
			self.framework.session.user = user
			for name, arguments in READS.items():
				with self.subTest(user=user, endpoint=name), self.assertRaises(FakePermissionError):
					getattr(self.ops, name)(**arguments)
		self.assertEqual(self.site.queries, [])

	def test_a_missing_document_permission_refuses_the_read(self):
		self.site.doctype_permissions["Team"] = {}
		self.site.doctype_permissions["Invoice"] = {}
		for name, arguments in READS.items():
			with self.subTest(endpoint=name), self.assertRaises(FakePermissionError):
				getattr(self.ops, name)(**arguments)
		self.assertEqual(self.site.queries, [])


class CustomerSearchTest(OperatorReadCase):
	def test_search_finds_the_company_name_and_counts_live_sites(self):
		self.site.add("Site", "a.example.test", team="team-alpha", status="Active")
		self.site.add("Site", "b.example.test", team="team-alpha", status="Suspended")
		self.site.add("Site", "old.example.test", team="team-alpha", status="Archived")
		self.site.add("Site", "c.example.test", team="team-beta", status="Active")
		self.assertEqual(
			self.ops.search_customers(query="tekstil"),
			{
				"customers": [
					{"team": "team-alpha", "title": "Alpha Tekstil", "enabled": True, "site_count": 2}
				],
				"has_next_page": False,
			},
		)

	def test_a_wildcard_alone_does_not_list_every_customer(self):
		for query in (None, "", " ", "a", "%%", "%a", "____", 12, "x" * 141):
			with self.subTest(query=query), self.assertRaises(FakeValidationError):
				self.ops.search_customers(query=query)

	def test_the_page_is_bounded_and_stable(self):
		first = self.ops.search_customers(query="team", limit=2)
		second = self.ops.search_customers(query="team", limit=2, start=2)
		self.assertEqual([row["team"] for row in first["customers"]], ["team-alpha", "team-beta"])
		self.assertTrue(first["has_next_page"])
		self.assertEqual([row["team"] for row in second["customers"]], ["team-usd"])
		self.assertFalse(second["has_next_page"])
		for page in ({"limit": 0}, {"limit": 51}, {"limit": True}, {"start": -1}, {"start": "1"}):
			with self.subTest(page=page), self.assertRaises(FakeValidationError):
				self.ops.search_customers(query="team", **page)


class CustomerOverviewTest(OperatorReadCase):
	def test_overview_shows_only_the_chosen_customer_and_only_the_named_fields(self):
		for team, site in (("team-alpha", "a.example.test"), ("team-beta", "b.example.test")):
			self.site.add(
				"Site", site, team=team, status="Active", plan="Starter", trial_end_date="2027-01-05"
			)
			self.site.add("Site App", f"app-{site}", parenttype="Site", parent=site, app="hrms_tr", idx=1)
			self.site.add(
				"Subscription",
				f"sub-{site}",
				team=team,
				enabled=1,
				document_type="Site",
				document_name=site,
				site=site,
				plan="Starter",
				interval="Monthly",
				secret_key="sample-secret",
			)
			self.site.add(
				"Support Access",
				f"sup-{site}",
				target_team=team,
				status="Accepted",
				login_as_administrator=1,
				creation="2026-12-26 10:00:00",
				custom_ptr_approved_at="2026-12-26 10:05:00",
				access_allowed_till="2026-12-26 13:05:00",
				requested_by=SUPPORT_OPERATOR,
				reason="Private text",
			)
		self.site.add(
			"PTR Subscription Period",
			"per-1",
			team="team-alpha",
			plan="press-tr-starter",
			period_start="2026-12-01",
			period_end="2026-12-31",
		)

		overview = self.ops.customer_overview(team="team-alpha")

		self.assertEqual(
			overview["team"],
			{
				"name": "team-alpha",
				"title": "Alpha Tekstil",
				"enabled": True,
				"country": "Türkiye",
				"currency": "TRY",
			},
		)
		self.assertEqual(
			overview["sites"],
			[
				{
					"name": "a.example.test",
					"status": "Active",
					"plan": "Starter",
					"trial_end_date": "2027-01-05",
					"modules": ["hrms_tr"],
				}
			],
		)
		self.assertEqual(overview["paid_plan"], {"plan": "press-tr-starter", "period_end": "2026-12-31"})
		self.assertEqual([row["name"] for row in overview["subscriptions"]], ["sub-a.example.test"])
		self.assertEqual([row["name"] for row in overview["support_records"]], ["sup-a.example.test"])
		self.assertTrue(overview["support_records"][0]["administrator"])
		self.assertEqual(overview["collection_stage"], "clear")
		text = json.dumps(overview)
		for hidden in ("team-beta", "sample-secret", "Private text", "@"):
			self.assertNotIn(hidden, text)

	def test_the_overview_says_when_subscriptions_are_cut(self):
		for index in range(200):
			self.site.add("Subscription", f"extra-{index:03}", team="team-alpha", enabled=1)
		overview = self.ops.customer_overview(team="team-alpha")
		self.assertEqual((len(overview["subscriptions"]), overview["has_more_subscriptions"]), (200, False))
		self.site.add("Subscription", "extra-200", team="team-alpha", enabled=1)
		overview = self.ops.customer_overview(team="team-alpha")
		self.assertEqual((len(overview["subscriptions"]), overview["has_more_subscriptions"]), (200, True))

	def test_collection_stage_follows_the_stored_invoices_and_sites(self):
		stage = lambda: self.ops.customer_billing(team="team-alpha")["collection_stage"]  # noqa: E731
		self.site.add("Site", "a.example.test", team="team-alpha", status="Suspended")
		self.add_invoice("INV-other", team="team-beta", due_date="2026-01-01")
		self.assertEqual(stage(), "clear")
		self.add_invoice("INV-1", status="Uncollectible")
		self.assertEqual(stage(), "uncollectible")
		# The last day of payment is still on time.
		self.add_invoice("INV-2", due_date="2026-12-27")
		self.assertEqual(stage(), "open")
		self.add_invoice("INV-3", due_date="2026-12-26")
		self.assertEqual(stage(), "suspended")
		self.site.records["Site"]["a.example.test"]["status"] = "Active"
		self.assertEqual(stage(), "overdue")


class CustomerBillingTest(OperatorReadCase):
	def test_billing_shows_the_balance_and_the_oldest_open_invoice_first(self):
		self.transfer("TRF-1", amount="250.00")
		self.add_invoice("INV-late", due_date="2026-12-01", amount=1200.5)
		self.add_invoice("INV-next")
		self.add_invoice("INV-paid", status="Paid", docstatus=1)
		self.add_invoice("INV-other", team="team-beta")
		self.assertEqual(
			self.ops.customer_billing(team="team-alpha"),
			{
				"team": "team-alpha",
				"currency": "TRY",
				"balance": "250.00",
				"open_invoices": [
					{
						"name": "INV-late",
						"currency": "TRY",
						"amount_due": "1200.50",
						"due_date": "2026-12-01",
						"period_start": "2026-12-01",
						"period_end": "2026-12-31",
						"overdue": True,
					},
					{
						"name": "INV-next",
						"currency": "TRY",
						"amount_due": "1000.00",
						"due_date": "2027-01-10",
						"period_start": "2026-12-01",
						"period_end": "2026-12-31",
						"overdue": False,
					},
				],
				"has_more_invoices": False,
				"collection_stage": "overdue",
			},
		)


class PendingTransferTest(OperatorReadCase):
	def test_a_waiting_transfer_shows_its_difference_and_a_settled_one_leaves_the_list(self):
		waiting = self.transfer("TRF-1")
		settled = self.transfer("TRF-2", amount="50.00")
		self.credit_of(settled)["unallocated_amount"] = Decimal("0")
		self.add_invoice("INV-1", amount=1000)
		self.add_invoice("INV-usd", amount=70, currency="USD")
		self.add_invoice("INV-other", team="team-beta", amount=5)

		listed = self.ops.list_pending_transfers()

		self.assertEqual([row["name"] for row in listed["transfers"]], [waiting["name"]])
		row = listed["transfers"][0]
		self.assertEqual(row["team"], "team-alpha")
		self.assertEqual(row["team_title"], "Alpha Tekstil")
		self.assertEqual(row["bank_reference"], "TRF-1")
		self.assertEqual(row["recorded_at"], "2026-12-26T12:00:00Z")
		self.assertEqual(row["amount"], "800.00")
		self.assertEqual(row["unallocated_amount"], "800.00")
		self.assertEqual(row["open_invoice_count"], 1)
		self.assertEqual(row["open_invoice_total"], "1000.00")
		self.assertEqual(row["difference"], "-200.00")
		self.assertEqual(row["bank_account_ending"], "1326")
		self.assertNotIn("TR3300061005", json.dumps(listed))

	def test_other_credits_are_not_transfers(self):
		self.ops.allocate_credit(team="team-alpha", amount="40.00", source="Free Credits", reason="Sample")
		self.assertEqual(self.ops.list_pending_transfers()["transfers"], [])

	def test_the_cursor_returns_every_transfer_once_while_one_is_settled(self):
		names = [self.transfer(f"TRF-{number}")["name"] for number in range(5)]
		first = self.ops.list_pending_transfers(limit=2)
		self.assertEqual([row["name"] for row in first["transfers"]], names[:2])
		next(iter(self.site.records[BALANCE_TRANSACTION_DOCTYPE].values()))["unallocated_amount"] = 0
		second = self.ops.list_pending_transfers(limit=2, after=first["next_cursor"])
		third = self.ops.list_pending_transfers(limit=2, after=second["next_cursor"])
		self.assertEqual([row["name"] for row in second["transfers"]], names[2:4])
		self.assertEqual([row["name"] for row in third["transfers"]], names[4:])
		self.assertIsNone(third["next_cursor"])

	def test_an_invalid_page_is_refused(self):
		for page in ({"limit": 0}, {"limit": 51}, {"after": ""}, {"after": 5}, {"after": "x" * 141}):
			with self.subTest(page=page), self.assertRaises(FakeValidationError):
				self.ops.list_pending_transfers(**page)

	def test_the_receipt_limit_comes_from_the_site_setting(self):
		self.assertIsNone(self.ops.list_pending_transfers()["receipt_max_file_size_mb"])
		self.site.system_settings["max_file_size"] = 25
		self.assertEqual(self.ops.list_pending_transfers()["receipt_max_file_size_mb"], 25)


class OperatorContractTest(OperatorReadCase):
	def test_reads_use_the_operator_session_of_the_writes(self):
		paths = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["paths"]
		for name in (*READS, *WRITES):
			with self.subTest(endpoint=name):
				operation = paths[f"/api/method/press_tr.api.ops.{name}"]["post"]
				self.assertEqual(operation["security"], [{"billingOperatorSession": []}])

	def test_no_second_approval_exists_and_the_contract_says_so(self):
		contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
		scheme = contract["components"]["securitySchemes"]["billingOperatorSession"]
		self.assertIs(scheme["x-second-approval"]["required"], False)
		for name in WRITES:
			with self.subTest(endpoint=name):
				responses = contract["paths"][f"/api/method/press_tr.api.ops.{name}"]["post"]["responses"]
				self.assertNotIn("202", responses)
		# One operator alone finishes a money write.
		reply = self.ops.allocate_credit(
			team="team-alpha", amount="40.00", source="Free Credits", reason="Sample"
		)
		self.assertEqual(self.site.records[BALANCE_TRANSACTION_DOCTYPE][reply["name"]]["docstatus"], 1)


if __name__ == "__main__":
	unittest.main()
