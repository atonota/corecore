# SPDX-License-Identifier: MIT
"""CC-P713: one versioned measure gives the same total in the report, the dashboard and the detail (HYB-BI01).

Two tenant sites each hold invoices of two companies. The stand-in `frappe.get_list` applies the
company rule of `access.hooks` for the user, as Frappe 16.68.0 does. The stand-in Insights query runs
the builder steps of Insights v3.52.2 (`ibis_utils.apply_source`, `apply_filter_group`, `apply_summary`,
`apply_select`) on the rows `apply_user_permissions` returns, which is the same `get_list` filter.
"""

import copy
import json
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

from platform_core.sdk import measures

INVOICE = "Sales Invoice"
HOOKS = {"net_sales": {
	"1.0.0": {"doctype": [INVOICE], "value_field": ["grand_total"], "date_field": ["posting_date"],
		"currency_field": ["currency"], "filters": [["docstatus", "=", 1]]},
	"1.1.0": {"doctype": [INVOICE], "value_field": ["net_total"], "date_field": ["posting_date"],
		"currency_field": ["currency"], "filters": [["docstatus", "=", 1]]},
}}


def invoice(name, company, day, total, currency="TRY", docstatus=1):
	return {"name": name, "company": company, "posting_date": f"2026-12-{day:02d}", "currency": currency,
		"docstatus": docstatus, "grand_total": total * 1.2, "net_total": total}


SITES = {
	"tenant-a": [invoice("A-1", "Alpha", 3, 100), invoice("A-2", "Alpha", 20, 50.5), invoice("A-3", "Beta", 5, 900),
		invoice("A-4", "Alpha", 6, 70, currency="EUR"), invoice("A-5", "Alpha", 7, 30, docstatus=0),
		invoice("A-6", "Alpha", 31, 40)],
	"tenant-b": [invoice("B-1", "Gamma", 4, 10), invoice("B-2", "Delta", 9, 500)],
}
USERS = {"alpha@example.test": ["Alpha"], "beta@example.test": ["Beta"], "gamma@example.test": ["Gamma"],
	"clerk@example.test": []}


class PermissionError(Exception):
	pass


def matches(row, field, operator, operand):
	if operator == "between":
		return operand[0] <= row[field] <= operand[1]
	if operator == "in":
		return row[field] in operand
	return {"=": row[field] == operand, "!=": row[field] != operand}[operator]


class Frappe:
	"""The parts of `frappe` that `measures.read` calls, on one tenant site."""

	PermissionError = PermissionError

	def __init__(self, site, user, hooks=HOOKS, apps=("frappe", "insights"), drift=0):
		self.rows, self.session, self.hooks, self.apps, self.drift = SITES[site], Obj(user=user), hooks, apps, drift
		self.calls = []
		vars(self)["_"] = lambda text: text

	def get_hooks(self, name):
		return copy.deepcopy(self.hooks) if name == measures.HOOK else []

	def get_installed_apps(self):
		return list(self.apps)

	def throw(self, message, exc=Exception, **kwargs):
		raise exc(message)

	def readable(self, user, filters):
		# `access.hooks.query_conditions`: a user without a company reads nothing.
		if not USERS[user]:
			raise PermissionError(INVOICE)
		return [row for row in self.rows if row["company"] in USERS[user]
			and all(matches(row, *condition) for condition in filters)]

	def get_list(self, doctype, filters=None, fields=None, user=None, **kwargs):
		self.calls.append(("get_list", doctype, user, kwargs))
		rows = self.readable(user or self.session.user, filters or [])
		(aggregate,) = fields
		return [{aggregate["as"]: sum(row[aggregate["SUM"]] for row in rows)}]

	def get_doc(self, values):
		self.calls.append(("insights", values["doctype"], self.session.user, values))
		return Obj(execute=lambda page_size, include_sql: {"rows": self.run_insights(values, page_size)})

	def run_insights(self, values, page_size):
		source, group, last = json.loads(values["operations"])
		if source["table"] != {"type": "table", "data_source": "Site DB", "table_name": "tab" + INVOICE}:
			raise PermissionError(source["table"])
		filters = [(f["column"]["column_name"], f["operator"], f["value"]) for f in group["filters"]]
		rows = self.readable(self.session.user, filters)
		if last["type"] == "summarize":
			(measure,) = last["measures"]
			return [{measure["measure_name"]: sum(row[measure["column_name"]] for row in rows) + self.drift}]
		return [{key: row[key] for key in last["column_names"]} for row in rows][:page_size]


class MeasureViewsTest(unittest.TestCase):
	def read(self, site, user, *args, **kwargs):
		frappe = kwargs.pop("frappe", None) or Frappe(site, user)
		with patch.dict("sys.modules", {"frappe": frappe}):
			return measures.read("net_sales", "2026-12-01", "2026-12-31", *args, **kwargs), frappe

	def test_one_version_gives_the_same_total_in_report_dashboard_and_detail(self):
		latest, frappe = self.read("tenant-a", "alpha@example.test", "TRY")
		self.assertEqual(latest["version"], "1.1.0")
		self.assertEqual(latest["totals"], {"report": 190.5, "dashboard": 190.5, "detail": 190.5})
		self.assertEqual([row["name"] for row in latest["rows"]], ["A-1", "A-2", "A-6"])
		older = self.read("tenant-a", "alpha@example.test", "TRY", version="1.0.0")[0]
		self.assertEqual(older["totals"], {"report": 228.6, "dashboard": 228.6, "detail": 228.6})
		self.assertNotEqual(older["fingerprint"], latest["fingerprint"])
		euro = self.read("tenant-a", "alpha@example.test", "EUR")[0]
		self.assertEqual((euro["total"], euro["fingerprint"]), (70, latest["fingerprint"]))
		ops = latest["insights_operations"]
		self.assertEqual(ops["dashboard"][:-1], ops["detail"][:-1])
		self.assertTrue({step["type"] for step in ops["dashboard"] + ops["detail"]} <= {
			"source", "filter_group", "summarize", "select"})
		self.assertEqual([call[0] for call in frappe.calls], ["insights", "insights", "get_list"])
		self.assertEqual(frappe.calls[-1][3], {"limit": 1})

	def test_both_views_pass_the_insights_guard(self):
		import importlib
		import sys

		from platform_core.tests.test_cc_p434 import ADAPTER, Harness

		latest = self.read("tenant-a", "alpha@example.test", "TRY")[0]
		with patch.dict(sys.modules, Harness().modules()):
			sys.modules.pop(ADAPTER, None)
			guard = importlib.import_module(ADAPTER)
			for operations in latest["insights_operations"].values():
				self.assertFalse(guard.carries_sql({"operations": json.dumps(operations)}))

	def test_other_company_rows_stay_out_of_total_and_detail(self):
		beta, frappe = self.read("tenant-a", "beta@example.test", "TRY")
		self.assertEqual((beta["total"], [row["name"] for row in beta["rows"]]), (900, ["A-3"]))
		gamma = self.read("tenant-b", "gamma@example.test", "TRY")[0]
		self.assertEqual((gamma["total"], [row["name"] for row in gamma["rows"]]), (10, ["B-1"]))
		for call in frappe.calls:
			self.assertEqual(call[2], "beta@example.test")
			self.assertNotIn("ignore_permissions", call[3])
		with self.assertRaises(PermissionError):
			self.read("tenant-a", "clerk@example.test", "TRY")

	def test_views_that_disagree_are_refused(self):
		with self.assertRaises(measures.MeasureMismatchError):
			self.read("tenant-a", "alpha@example.test", "TRY", frappe=Frappe("tenant-a", "alpha@example.test", drift=1))

	def test_definition_and_installation_errors_are_refused(self):
		conflict = copy.deepcopy(HOOKS)
		conflict["net_sales"]["1.1.0"]["value_field"].append("grand_total")
		bad_operator = copy.deepcopy(HOOKS)
		bad_operator["net_sales"]["1.1.0"]["filters"] = [["docstatus", "like", "%"]]
		bad_version = {"net_sales": {"1.1": HOOKS["net_sales"]["1.1.0"]}}
		for hooks in (conflict, bad_operator, bad_version, {}):
			with self.subTest(hooks=hooks), self.assertRaises(measures.MeasureDefinitionError):
				self.read("tenant-a", "alpha@example.test", "TRY", frappe=Frappe("tenant-a", "alpha@example.test", hooks))
		with self.assertRaises(measures.MeasureDefinitionError):
			self.read("tenant-a", "alpha@example.test", "TRY", version="2.0.0")
		with self.assertRaises(measures.MeasureDefinitionError):
			self.read("tenant-a", "alpha@example.test", "TRY", frappe=Frappe("tenant-a", "alpha@example.test", apps=("frappe",)))


if __name__ == "__main__":
	unittest.main()
