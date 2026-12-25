# SPDX-License-Identifier: AGPL-3.0
"""CC-31: the share links of a closed company show no record.

The test runs the product path without a bench. It reads the ``before_request`` list of
``hooks.py`` and calls each hook in order, as Frappe does for every request. ``frappe`` is a stub
that keeps two fixture companies, their records and the request of the test. A hook that answers
with the record's content stands in for Frappe's print view, which runs after these hooks.
Records and companies are made up for the test.
"""

import ast
import importlib
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
HOOKS = APP / "press_tr" / "hooks.py"
OWN_HOOK_PREFIX = "press_tr.press_identity."
SHARE_KEY = "fixture-share-key-1"


class PermissionDenied(Exception):
	pass


class MissingRecord(Exception):
	pass


def throw(message, exc=None, title=None):
	raise (exc or PermissionDenied)(message)


class FakeMeta:
	def __init__(self, fields):
		self.fields = fields

	def has_field(self, fieldname):
		return fieldname in self.fields


class FakeDatabase:
	def __init__(self, records):
		self.records = records

	def get_value(self, doctype, name, fieldname):
		return self.records.get((doctype, name), {}).get(fieldname)


def fake_frappe(records, metas, request):
	module = ModuleType("frappe")
	module.__path__ = []
	module._ = lambda text, context=None: text
	module.throw = throw
	module.PermissionError = PermissionDenied
	module.DoesNotExistError = MissingRecord
	module.db = FakeDatabase(records)

	def get_meta(doctype):
		if doctype not in metas:
			raise MissingRecord(doctype)
		return FakeMeta(metas[doctype])

	module.get_meta = get_meta
	module.form_dict = request["form"]
	module.request = SimpleNamespace(path=request["path"])
	return {"frappe": module}


def own_request_hooks():
	"""The press_tr ``before_request`` hooks that guard documents, in the order of hooks.py."""
	tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "before_request" for target in node.targets
		):
			hooks = ast.literal_eval(node.value)
			return [hook for hook in hooks if hook.startswith(OWN_HOOK_PREFIX + "share")]
	return []


class ShareLinkTest(unittest.TestCase):
	def setUp(self):
		self.records = {
			("Team", "team-open"): {"enabled": 1},
			("Team", "team-closed"): {"enabled": 0},
			("Invoice", "INV-OPEN-1"): {"team": "team-open", "total": "1200 TRY"},
			("Invoice", "INV-CLOSED-1"): {"team": "team-closed", "total": "900 TRY"},
		}
		self.metas = {"Team": {"enabled"}, "Invoice": {"team", "total"}}

	def open_link(self, path, form):
		"""Runs the request hooks, then answers like Frappe's print view would."""
		request = {"path": path, "form": dict(form)}
		with patch.dict(sys.modules, fake_frappe(self.records, self.metas, request)):
			hooks = own_request_hooks()
			self.assertTrue(hooks, "before_request has no press_tr share link hook")
			for hook in hooks:
				module_name, function = hook.rsplit(".", 1)
				sys.modules.pop(module_name, None)
				try:
					getattr(importlib.import_module(module_name), function)()
				finally:
					sys.modules.pop(module_name, None)
		doctype = form.get("doctype") or form.get("doc")
		if isinstance(doctype, str) and doctype.startswith("{"):
			document = json.loads(doctype)
			doctype, name = document["doctype"], document["name"]
		else:
			name = form["name"]
		return f"{doctype} {name}: {self.records[(doctype, name)]['total']}"

	def sample_links(self, invoice):
		return {
			"page": ("/printview", {"doctype": "Invoice", "name": invoice, "key": SHARE_KEY}),
			"pdf": (
				"/api/method/frappe.utils.print_format.download_pdf",
				{"doctype": "Invoice", "name": invoice, "key": SHARE_KEY},
			),
			"pdf v2": (
				"/api/v2/method/frappe.utils.print_format.download_pdf",
				{"doctype": "Invoice", "name": invoice, "key": SHARE_KEY},
			),
			"html": (
				"/api/method/frappe.www.printview.get_html_and_style",
				{"doc": "Invoice", "name": invoice, "key": SHARE_KEY},
			),
			"html body": (
				"/api/method/frappe.www.printview.get_html_and_style",
				{"doc": json.dumps({"doctype": "Invoice", "name": invoice}), "key": SHARE_KEY},
			),
		}

	def test_cc_31_a_open_company_share_link_works(self):
		"""CC-31-A: the permitted link of an open company shows the record."""
		for label, (path, form) in self.sample_links("INV-OPEN-1").items():
			with self.subTest(link=label):
				self.assertEqual(self.open_link(path, form), "Invoice INV-OPEN-1: 1200 TRY")

	def test_cc_31_b_closed_company_old_share_link_shows_no_record(self):
		"""CC-31-B: the old link of a closed company shows no record content."""
		for label, (path, form) in self.sample_links("INV-CLOSED-1").items():
			with self.subTest(link=label):
				with self.assertRaises(PermissionDenied) as raised:
					self.open_link(path + "/" if label == "page" else path, form)
				self.assertNotIn("900", str(raised.exception))
				self.assertNotIn("INV-CLOSED-1", str(raised.exception))

	def test_cc_31_b_closed_company_link_to_the_company_itself_is_refused(self):
		self.records[("Team", "team-closed")]["total"] = "hidden"
		with self.assertRaises(PermissionDenied):
			self.open_link("/printview", {"doctype": "Team", "name": "team-closed", "key": SHARE_KEY})

	def test_missing_company_counts_as_closed(self):
		self.records[("Invoice", "INV-ORPHAN-1")] = {"team": "team-removed", "total": "50 TRY"}
		with self.assertRaises(PermissionDenied):
			self.open_link("/printview", {"doctype": "Invoice", "name": "INV-ORPHAN-1", "key": SHARE_KEY})

	def test_request_without_key_is_left_to_frappe(self):
		form = {"doctype": "Invoice", "name": "INV-CLOSED-1"}
		self.assertEqual(self.open_link("/printview", form), "Invoice INV-CLOSED-1: 900 TRY")


if __name__ == "__main__":
	unittest.main()
