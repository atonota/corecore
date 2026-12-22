"""G-123: the shared condition golden list and the Leave Application behavior matrix.

The panel keeps a byte-identical copy of contracts/condition-golden.json. Its test evaluates the
projections below against the expected truth values. The digest test proves only that this file is
consistent with itself. The byte comparison needs a panel checkout: set CORECORE_WEB_DIR.
This test checks the backend half: every
source projects to the listed structure, and Leave Application metadata projects to the listed fields.
Expected values come from the G-123 text and the Frappe Desk semantics, not from the code under test.
These tests need no Frappe bench.
"""

import hashlib
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
GOLDEN = ROOT / "contracts" / "condition-golden.json"
MATRIX_DOC = ROOT / "docs" / "behavior-matrix" / "leave-application.md"
PANEL_DIR = os.environ.get("CORECORE_WEB_DIR")
PANEL_COPY = ("src", "views", "record", "__tests__", "condition-golden.json")
DEPENDENCY_PROPERTIES = ("depends_on", "mandatory_depends_on", "read_only_depends_on", "collapsible_depends_on")
PROJECTED_KEYS = ("fieldname", "fieldtype", "reqd", "read_only", "set_only_once", "collapsible")

if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))


def load_golden() -> dict:
	return json.loads(GOLDEN.read_text(encoding="utf-8"))


def canonical_digest(golden: dict) -> str:
	body = {key: golden[key] for key in golden if key != "sha256"}
	encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
	return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class TestConditionGolden(unittest.TestCase):
	def setUp(self):
		from platform_core.shell.conditions import project_condition

		self.project_condition = project_condition
		self.golden = load_golden()

	def test_digest_matches_the_content(self):
		self.assertEqual(self.golden["sha256"], canonical_digest(self.golden))

	@unittest.skipUnless(PANEL_DIR, "set CORECORE_WEB_DIR to a corecore-web checkout")
	def test_panel_copy_is_byte_identical(self):
		# The digest is stored in the file it describes.
		# It cannot show that two repositories agree.
		panel_copy = Path(PANEL_DIR).joinpath(*PANEL_COPY)
		self.assertEqual(panel_copy.read_bytes(), GOLDEN.read_bytes())

	def test_every_source_projects_to_the_golden_structure(self):
		for case in self.golden["cases"]:
			with self.subTest(case=case["name"]):
				parent = case.get("parent_readable")
				actual = self.project_condition(
					case["source"], set(case["readable"]), set(parent) if parent is not None else None
				)
				self.assertEqual(actual, case["projection"])

	def test_supported_cases_carry_truth_checks_and_unsupported_cases_carry_none(self):
		for case in self.golden["cases"]:
			with self.subTest(case=case["name"]):
				if case["projection"] is None:
					self.assertNotIn("checks", case)
				else:
					self.assertGreaterEqual(len(case["checks"]), 2)
					results = {check["expected"] for check in case["checks"]}
					self.assertEqual(results, {True, False}, "each supported case needs a true and a false check")

	def test_every_operator_is_covered(self):
		ops = {case["projection"]["op"] for case in self.golden["cases"] if case["projection"]}
		self.assertEqual(ops, {"truthy", "falsy", "eq", "ne", "gt", "gte", "lt", "lte"})
		scopes = {case["projection"]["scope"] for case in self.golden["cases"] if case["projection"]}
		self.assertEqual(scopes, {"doc", "parent"})


class TestLeaveApplicationMatrix(unittest.TestCase):
	def setUp(self):
		from platform_core.shell.serialization import project_meta

		self.project_meta = project_meta
		self.matrix = load_golden()["leave_application"]

	def test_leave_application_conditions_are_in_the_golden_list(self):
		sources = {case["source"] for case in load_golden()["cases"]}
		conditions = [
			field[key] for field in self.matrix["fields"] for key in DEPENDENCY_PROPERTIES if field.get(key)
		]
		self.assertTrue(conditions, "hrms Leave Application has a half day date rule")
		for condition in conditions:
			self.assertIn(condition, sources)

	def test_each_role_receives_the_matrix_fields(self):
		schema = {"name": "Leave Application", "module": "HR", "fields": self.matrix["fields"]}
		for role, spec in self.matrix["roles"].items():
			with self.subTest(role=role):
				projected = self.project_meta(schema, set(spec["readable"]), set(spec["writable"]))
				actual = [
					{
						**{key: field.get(key, False) for key in PROJECTED_KEYS},
						**(
							{"unsupported_conditions": field["unsupported_conditions"]}
							if "unsupported_conditions" in field
							else {}
						),
						**{key: field[key] for key in DEPENDENCY_PROPERTIES if key in field},
					}
					for field in projected["fields"]
				]
				self.assertEqual(actual, spec["projected"])

	def test_status_is_writable_only_for_the_leave_approver(self):
		# hrms grants permission level 1 write only to Leave Approver, HR User and HR Manager.
		roles = self.matrix["roles"]
		self.assertNotIn("status", roles["employee"]["writable"])
		self.assertIn("status", roles["leave_approver"]["writable"])

	def test_scenarios_name_every_field_and_a_known_role(self):
		names = {field["fieldname"] for field in self.matrix["fields"]}
		for scenario in self.matrix["scenarios"]:
			with self.subTest(scenario=scenario["name"]):
				self.assertIn(scenario["role"], self.matrix["roles"])
				self.assertEqual(set(scenario["expected"]), names)

	def test_matrix_document_lists_every_field(self):
		text = MATRIX_DOC.read_text(encoding="utf-8")
		self.assertIn("contracts/condition-golden.json", text)
		for field in self.matrix["fields"]:
			with self.subTest(field=field["fieldname"]):
				self.assertIn(f"`{field['fieldname']}`", text)


if __name__ == "__main__":
	unittest.main()
