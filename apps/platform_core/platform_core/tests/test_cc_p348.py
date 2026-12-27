# SPDX-License-Identifier: MIT
"""CC-P348: an ended membership record is anonymized when its retention period is over.

Expected behaviour comes from task CC-P348:

- CC-P348-A: a membership ended 25 months ago. The hand-started command anonymizes the record.
- CC-P348-B: the member has a legal hold record. The record does not change.

The retention period comes from the site setting `ended_membership_retention_months`. The default is
24 months (2 years). Each test opens its own synthetic site "cc-p348.test" with its own records and
settings. The cleanup runs through the product's bench command `anonymize-ended-memberships` and the
HTTP endpoint `platform_core.api.membership_retention.anonymize_ended_memberships`. Only the Frappe
framework and the click boundary are stood in. No outside service is called.
"""

import copy
import importlib
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
MEMBERSHIP = "PLT Organization Membership"
LEGAL_HOLD = "PLT Legal Hold"
NOW = datetime(2026, 12, 26, 12, 0, 0)
PRODUCT_MODULES = (
	"platform_core.identity.site_membership",
	"platform_core.identity.membership_retention",
	"platform_core.api.membership_retention",
	"platform_core.commands",
)


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _decorator(*_args, **_kwargs):
	return lambda function: function


def _months_back(months: int) -> datetime:
	year, month = divmod(NOW.year * 12 + NOW.month - 1 - months, 12)
	return NOW.replace(year=year, month=month + 1)


def _add_months(moment: datetime, months: int) -> datetime:
	year, month = divmod(moment.year * 12 + moment.month - 1 + months, 12)
	return moment.replace(year=year, month=month + 1)


class StandInValidationError(Exception):
	pass


class StandInPermissionError(Exception):
	pass


def _matches(row: dict, filters: dict) -> bool:
	for field, expected in filters.items():
		stored = row.get(field)
		if isinstance(expected, tuple):
			operator, operand = expected
			if operator == "<=" and not (stored is not None and stored <= operand):
				return False
			if operator == ">" and not (stored is not None and stored > operand):
				return False
			if operator == "is" and (stored is None) != (operand == "not set"):
				return False
		elif stored != expected:
			return False
	return True


class Site:
	"""One synthetic site: its membership rows, legal holds, change history, user and settings."""

	def __init__(self, name: str):
		self.name = name
		self.conf = {"keycloak_organization_id": "org-cc-p348"}
		self.user_roles = {"System Manager"}
		self.tables = {MEMBERSHIP: {}, LEGAL_HOLD: {}, "Version": {}}
		self.commits = 0
		self.echo = []

	def add_membership(self, name, user, ended_on, status="ended"):
		self.tables[MEMBERSHIP][name] = {
			"name": name,
			"organization": "org-cc-p348",
			"user": user,
			"status": status,
			"added_by": "admin@cc-p348.test",
			"owner": "admin@cc-p348.test",
			"modified_by": "admin@cc-p348.test",
			"ended_on": ended_on,
			"anonymized_on": None,
		}
		self.tables["Version"][f"v-{name}"] = {
			"name": f"v-{name}",
			"ref_doctype": MEMBERSHIP,
			"docname": name,
			"data": f'{{"changed": [["status", "active", "ended"], ["user", "", "{user}"]]}}',
		}

	def add_legal_hold(self, user=None, status="Active", scope="Person", doctype=None, record=None):
		name = f"hold-{len(self.tables[LEGAL_HOLD]) + 1}"
		self.tables[LEGAL_HOLD][name] = {
			"name": name,
			"scope": scope,
			"status": status,
			"user": user,
			"reference_doctype": doctype,
			"reference_name": record,
			"reason": "Court case",
		}

	def get_all(
		self, doctype, filters=None, fields=None, pluck=None, order_by=None, limit_page_length=None, **_kw
	):
		rows = [row for row in self.tables[doctype].values() if _matches(row, filters or {})]
		rows.sort(key=lambda row: row["name"])
		if limit_page_length:
			rows = rows[:limit_page_length]
		if pluck:
			return [row[pluck] for row in rows]
		return [types.SimpleNamespace(**{field: row.get(field) for field in fields}) for row in rows]

	def set_value(self, doctype, name, values, update_modified=True):
		self.tables[doctype][name].update(values)

	def delete(self, doctype, filters):
		for key in [key for key, row in self.tables[doctype].items() if _matches(row, filters)]:
			del self.tables[doctype][key]

	def commit(self):
		self.commits += 1

	def frappe(self) -> dict[str, types.ModuleType]:
		def throw(message, exc=StandInValidationError, title=None):
			raise exc(message)

		def only_for(roles, message=False):
			roles = {roles} if isinstance(roles, str) else set(roles)
			if not roles & self.user_roles:
				raise StandInPermissionError("not allowed")

		db = types.SimpleNamespace(set_value=self.set_value, delete=self.delete, commit=self.commit)
		frappe_mod = _module(
			"frappe",
			whitelist=_decorator,
			_=lambda text, context=None: text,
			throw=throw,
			only_for=only_for,
			PermissionError=StandInPermissionError,
			ValidationError=StandInValidationError,
			conf=self.conf,
			db=db,
			get_all=self.get_all,
			# CC-P346: the membership record gives System Manager the read right and no write right.
			has_permission=lambda doctype, ptype="read", **_kw: ptype == "read"
			and "System Manager" in self.user_roles,
			init=lambda site=None: None,
			connect=lambda: None,
			destroy=lambda: None,
			set_user=lambda user: None,
		)
		frame_utils = _module(
			"frappe.utils",
			now_datetime=lambda: NOW,
			add_months=_add_months,
			get_datetime=lambda moment: moment,
		)
		frappe_mod.utils = frame_utils
		click = _module(
			"click",
			command=_decorator,
			option=_decorator,
			echo=self.echo.append,
			ClickException=Exception,
		)
		api_pkg = _module("platform_core.api")
		api_pkg.__path__ = [str(PACKAGE / "api")]
		return {
			"frappe": frappe_mod,
			"frappe.utils": frame_utils,
			"frappe.utils.synchronization": _module("frappe.utils.synchronization", filelock=_decorator),
			"frappe.commands": _module(
				"frappe.commands", get_site=lambda context: self.name, pass_context=lambda f: f
			),
			"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_decorator),
			"click": click,
			"platform_core.api": api_pkg,
		}


class CCP348Sandbox(unittest.TestCase):
	"""Opens the synthetic "cc-p348.test" site and loads the product modules against it."""

	def setUp(self):
		self.site = Site("cc-p348.test")
		self.enterContext(patch.dict(sys.modules, self.site.frappe()))
		for name in PRODUCT_MODULES:
			sys.modules.pop(name, None)
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		self.commands = importlib.import_module("platform_core.commands")
		self.api = importlib.import_module("platform_core.api.membership_retention")

	def run_command(self):
		self.commands.anonymize_ended_memberships(types.SimpleNamespace(sites=[self.site.name]))
		return self.site.echo[-1]

	def membership(self, name):
		return self.site.tables[MEMBERSHIP][name]


class ExpiredMembershipTest(CCP348Sandbox):
	def test_command_anonymizes_membership_ended_25_months_ago(self):
		"""CC-P348-A."""
		self.site.add_membership("m-old", "ayse@cc-p348.test", _months_back(25))
		output = self.run_command()
		record = self.membership("m-old")
		self.assertNotIn("ayse@cc-p348.test", str(record))
		self.assertNotIn("admin@cc-p348.test", str(record))
		self.assertTrue(record["user"].endswith("@deleted.invalid"))
		self.assertIsNone(record["added_by"])
		self.assertEqual(record["anonymized_on"], NOW)
		self.assertEqual((record["status"], record["organization"]), ("ended", "org-cc-p348"))
		self.assertEqual(self.site.tables["Version"], {})
		self.assertEqual(self.site.commits, 1)
		self.assertIn('"anonymized": 1', output)


class LegalHoldTest(CCP348Sandbox):
	def test_member_with_legal_hold_is_not_changed(self):
		"""CC-P348-B."""
		self.site.add_membership("m-held", "mehmet@cc-p348.test", _months_back(25))
		self.site.add_legal_hold("mehmet@cc-p348.test")
		before = copy.deepcopy(self.site.tables)
		output = self.run_command()
		self.assertEqual(self.site.tables, before)
		self.assertIn('"held": 1', output)
		self.assertIn('"anonymized": 0', output)

	def test_hold_on_one_record_or_on_the_document_type(self):
		"""A CC-P323 hold may name one membership record or the whole DocType."""
		self.site.add_membership("m-1", "a@cc-p348.test", _months_back(25))
		self.site.add_membership("m-2", "b@cc-p348.test", _months_back(25))
		self.site.add_legal_hold(scope="Record", doctype=MEMBERSHIP, record="m-1")
		self.site.add_legal_hold(scope="Document Type", doctype="Sales Invoice")
		summary = self.api.anonymize_ended_memberships()
		self.assertEqual((summary["anonymized"], summary["held"]), (1, 1))
		self.assertEqual(self.membership("m-1")["user"], "a@cc-p348.test")
		self.site.add_membership("m-3", "c@cc-p348.test", _months_back(25))
		self.site.add_legal_hold(scope="Document Type", doctype=MEMBERSHIP)
		self.assertEqual(self.api.anonymize_ended_memberships()["anonymized"], 0)


class RetentionRulesTest(CCP348Sandbox):
	def test_default_period_is_two_years(self):
		self.site.add_membership("m-23", "a@cc-p348.test", _months_back(23))
		self.site.add_membership("m-24", "b@cc-p348.test", _months_back(24))
		self.run_command()
		self.assertEqual(self.membership("m-23")["user"], "a@cc-p348.test")
		self.assertTrue(self.membership("m-24")["user"].endswith("@deleted.invalid"))

	def test_period_comes_from_site_setting(self):
		self.site.conf["ended_membership_retention_months"] = 36
		self.site.add_membership("m-old", "ayse@cc-p348.test", _months_back(25))
		self.run_command()
		self.assertEqual(self.membership("m-old")["user"], "ayse@cc-p348.test")

	def test_bad_setting_is_refused(self):
		for setting in (0, -1, "two", True):
			self.site.conf["ended_membership_retention_months"] = setting
			with self.subTest(setting=setting), self.assertRaises(StandInValidationError):
				self.api.anonymize_ended_memberships()

	def test_active_membership_and_released_hold(self):
		self.site.add_membership("m-active", "c@cc-p348.test", None, status="active")
		self.site.add_membership("m-released", "d@cc-p348.test", _months_back(30))
		self.site.add_legal_hold("d@cc-p348.test", status="Released")
		summary = self.api.anonymize_ended_memberships()
		self.assertEqual(summary["anonymized"], 1)
		self.assertEqual(self.membership("m-active")["user"], "c@cc-p348.test")
		self.assertTrue(self.membership("m-released")["user"].endswith("@deleted.invalid"))

	def test_second_run_changes_nothing(self):
		self.site.add_membership("m-old", "ayse@cc-p348.test", _months_back(25))
		self.assertEqual(self.api.anonymize_ended_memberships()["anonymized"], 1)
		after = copy.deepcopy(self.site.tables)
		self.assertEqual(self.api.anonymize_ended_memberships()["anonymized"], 0)
		self.assertEqual(self.site.tables, after)

	def test_endpoint_refuses_user_without_system_manager(self):
		self.site.user_roles = set()
		self.site.add_membership("m-old", "ayse@cc-p348.test", _months_back(25))
		with self.assertRaises(StandInPermissionError):
			self.api.anonymize_ended_memberships()
		self.assertEqual(self.membership("m-old")["user"], "ayse@cc-p348.test")


if __name__ == "__main__":
	unittest.main()
