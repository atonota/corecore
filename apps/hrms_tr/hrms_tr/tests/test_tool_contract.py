"""AI contract of HRMS TR: every tool has a golden test and an unauthorized-use test (G-105).

Written before the code (AJA-7177). Three checks hold the contract in place:

- `ToolDeclarationTest` reads what the `ai_tools` hook declares. Every tool must state its
  description, the roles that may use it, whether it costs money (`billable`), whether it is
  destructive, and its preview. Every tool must also have a golden file in `golden/`.
- `ToolGoldenTest` registers each tool with the AI layer of platform_core and compares the
  published definition, the preview and the result with the golden file.
- `ToolAccessTest` signs in as each person of the permission table (`test_permission_matrix`)
  and uses the tool on each leave application. The table decides who may approve what.

A golden file holds fixed sample output. `<name>` and `<version>` stand for the values of the
record on the test site, which change with every run.
"""

import csv
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from hrms_tr.tests.test_permission_matrix import (
	PROFILES,
	MatrixSite,
	expected_actions,
	profile_roles,
	relation,
)

APP_DIR = Path(__file__).resolve().parents[1]
GOLDEN_DIR = Path(__file__).with_name("golden")
HOOK = "hrms_tr.ai_tools.declarations"
# The AI layer puts this short app name before every HRMS TR tool name.
PREFIX = "hrt"
REQUIRED_KEYS = ("name", "description", "arguments", "kind", "roles", "destructive", "billable", "handler")
GENERIC_ERROR = "could not be approved"

try:
	import frappe
except ImportError:  # Outside a bench only the file checks run.
	frappe = None


def golden_files():
	return {
		path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted(GOLDEN_DIR.glob("*.json"))
	}


def fill(sample, name, version):
	"""Put the values of one record into the placeholders of a golden sample."""
	text = json.dumps(sample).replace("<name>", name).replace("<version>", version)
	return json.loads(text)


def turkish_rows():
	with (APP_DIR / "translations" / "tr.csv").open(encoding="utf-8", newline="") as source:
		return {row[0] for row in csv.reader(source) if len(row) > 1 and row[1].strip()}


class GoldenFileTest(unittest.TestCase):
	def test_every_golden_file_has_every_part(self):
		files = golden_files()
		self.assertTrue(files)
		for name, golden in files.items():
			with self.subTest(tool=name):
				self.assertEqual(golden["declaration"]["name"], name)
				self.assertEqual(golden["registered_name"], f"{PREFIX}_{name}")
				for part in ("input_schema", "annotations"):
					self.assertTrue(golden[part], part)
				if golden["declaration"]["kind"] == "write":
					self.assertTrue(golden["preview"])


@unittest.skipIf(frappe is None, "Needs a Frappe bench with HRMS TR installed.")
class ToolDeclarationTest(unittest.TestCase):
	def declarations(self):
		return {tool["name"]: tool for tool in frappe.get_attr(HOOK)()}

	def test_every_tool_has_a_golden_file_and_the_reverse(self):
		self.assertEqual(set(self.declarations()), set(golden_files()))

	def test_every_tool_states_description_permission_cost_and_preview(self):
		for name, tool in self.declarations().items():
			with self.subTest(tool=name):
				for key in REQUIRED_KEYS:
					self.assertIn(key, tool)
				self.assertTrue(tool["description"].strip())
				self.assertTrue(tool["description"].isascii())
				# Permission: a tool without roles would be open to every signed-in user.
				self.assertTrue(tool["roles"])
				for role in tool["roles"]:
					self.assertIsInstance(role, str)
				# Cost and destructiveness are stated, not left to a default.
				self.assertIsInstance(tool["billable"], bool)
				self.assertIsInstance(tool["destructive"], bool)
				self.assertIn(tool["kind"], ("read", "write"))
				self.assertTrue(callable(frappe.get_attr(tool["handler"])))
				if tool["kind"] == "write":
					self.assertTrue(callable(frappe.get_attr(tool["preview"])))
					self.assertNotEqual(tool["preview"], tool["handler"])

	def test_every_argument_has_a_description(self):
		for name, tool in self.declarations().items():
			model = frappe.get_attr(tool["arguments"])
			for field_name, field in model.model_fields.items():
				with self.subTest(tool=name, argument=field_name):
					self.assertTrue((field.description or "").strip())

	def test_tool_texts_have_a_turkish_row(self):
		rows = turkish_rows()
		for name, tool in self.declarations().items():
			model = frappe.get_attr(tool["arguments"])
			texts = [tool["description"], *(field.description for field in model.model_fields.values())]
			for text in texts:
				with self.subTest(tool=name, text=text):
					self.assertIn(text, rows)

	def test_declaration_matches_the_golden_file(self):
		for name, tool in self.declarations().items():
			with self.subTest(tool=name):
				self.assertEqual(tool, golden_files()[name]["declaration"])


@unittest.skipIf(frappe is None, "Needs a Frappe test site with HRMS TR installed.")
class ToolSite(MatrixSite):
	"""The people and records of the permission table, plus the tools as the AI layer loads them."""

	def setUp(self):
		super().setUp()
		self.golden = golden_files()

	def sign_in(self, person):
		super().sign_in(person)
		# The AI layer builds its tool list once per request.
		frappe.local.yz_tools = None

	def registered(self, name):
		tool = frappe.get_attr("platform_core.ai.registry.find")(self.golden[name]["registered_name"])
		self.assertIsNotNone(tool, f"{name} is not registered with the AI layer")
		return tool

	def assert_untouched(self, leave):
		self.assertEqual(
			frappe.db.get_value("Leave Application", leave, ["status", "docstatus"]), ("Open", 0), leave
		)


class ToolGoldenTest(ToolSite):
	def test_published_definition_matches_the_golden_file(self):
		self.sign_in("manager")
		for name, golden in self.golden.items():
			with self.subTest(tool=name):
				tool = self.registered(name)
				definition = tool.definition()
				self.assertEqual(definition["name"], golden["registered_name"])
				self.assertEqual(definition["description"], golden["declaration"]["description"])
				self.assertEqual(definition["inputSchema"], golden["input_schema"])
				self.assertEqual(definition["annotations"], golden["annotations"])
				self.assertEqual(tool.app, "hrms_tr")
				self.assertEqual(list(tool.roles), golden["declaration"]["roles"])
				self.assertIs(tool.billable, golden["declaration"]["billable"])
				self.assertIs(tool.destructive, golden["declaration"]["destructive"])

	def test_approve_leave_preview_and_result_match_the_golden_file(self):
		golden = self.golden["approve_leave"]
		leave = self.leaves["employee"]
		self.sign_in("manager")
		tool = self.registered("approve_leave")
		arguments = tool.arguments.model_validate({"name": leave}).model_dump()
		version = str(frappe.db.get_value("Leave Application", leave, "modified"))

		# The golden text is the source text. The made-up people have no language of their own.
		frappe.local.lang = "en"
		self.assertEqual(tool.preview(**arguments), fill(golden["preview"], leave, version))

		# The record of the table is written directly and has no leave type. The submit checks of
		# HRMS are not the subject here, so the test stops at the call of `submit`.
		with patch.object(frappe.model.document.Document, "submit", autospec=True) as submit:
			result = tool.handler(**arguments)
		self.assertEqual(result, fill(golden["result"], leave, version))
		(call,) = submit.call_args_list
		(doc,) = call.args
		self.assertEqual((doc.doctype, doc.name, doc.status), ("Leave Application", leave, "Approved"))
		self.assert_untouched(leave)


class ToolAccessTest(ToolSite):
	"""Unauthorized use: the permission table decides, for every person and every record."""

	def may_approve(self, person, owner):
		return relation(person, owner) != "own" and bool(expected_actions(person, owner).get("submit"))

	def test_only_the_declared_roles_see_the_tool(self):
		for name, golden in self.golden.items():
			roles = set(golden["declaration"]["roles"])
			for person, profile in PROFILES.items():
				held = profile_roles(profile) if profile else set()
				with self.subTest(tool=name, person=person):
					self.sign_in(person)
					# The AI layer refuses a call with "role_required" when the tool is not visible.
					self.assertEqual(self.registered(name).visible(), bool(roles & held))

	def test_some_person_is_refused_and_some_person_is_allowed(self):
		# Without this the two tests below could pass on an empty table.
		pairs = [(person, owner) for person in PROFILES for owner in self.leaves]
		self.assertTrue(any(self.may_approve(*pair) for pair in pairs))
		self.assertTrue(any(not self.may_approve(*pair) for pair in pairs))

	def test_preview_follows_the_permission_table(self):
		for person in PROFILES:
			for owner, leave in self.leaves.items():
				with self.subTest(person=person, owner=owner):
					self.sign_in(person)
					tool = self.registered("approve_leave")
					arguments = tool.arguments.model_validate({"name": leave}).model_dump()
					if self.may_approve(person, owner):
						self.assertEqual(tool.preview(**arguments)["target_name"], leave)
					else:
						with self.assertRaises(frappe.PermissionError):
							tool.preview(**arguments)
						frappe.clear_messages()

	def test_handler_refuses_unauthorized_use_and_changes_nothing(self):
		for person in PROFILES:
			for owner, leave in self.leaves.items():
				if self.may_approve(person, owner):
					continue
				with self.subTest(person=person, owner=owner):
					self.sign_in(person)
					tool = self.registered("approve_leave")
					arguments = tool.arguments.model_validate({"name": leave}).model_dump()
					with self.assertRaisesRegex(frappe.ValidationError, GENERIC_ERROR) as refused:
						tool.handler(**arguments)
					# The stored error names neither the record's owner nor the reason.
					self.assertNotIn("Synthetic", str(refused.exception))
					self.assertEqual(list(frappe.local.message_log), [])
					frappe.set_user("Administrator")
					self.assert_untouched(leave)
