# SPDX-License-Identifier: MIT
"""CC-P312: a signed-in user reports a wrong translation, a reviewer scores it with MQM.

Expected behaviour comes from task CC-P312:

- A "PLT Translation Report" record keeps the source text, the language, the context and the
  suggestion. A signed-in user writes it through `platform_core.api.help.report_translation`.
- A reviewer marks errors with an MQM type and severity through
  `platform_core.api.help.review_translation_report`. The types are accuracy, fluency,
  terminology, style and design. The severity gives the weight.
- `platform_core.api.help.get_translation_quality` returns the weighted error total per language.
  The answer never names the person who reported.
- CC-P312-A: a user writes a suggestion for a text. The record opens with status "Open".
- CC-P312-B: the same user reports the same text again. No new record opens.
- CC-P312-C: a reviewer marks two errors. The score endpoint returns the weighted total.

Each test builds its own "cc-p312" trial site: its own report store, users and roles. The tests
call the product entry points in `platform_core.api.help`, which use the real
`platform_core.shell.translation_quality` service. The store stands in for the site database.
When Frappe is not installed, small stand-in modules supply only the framework boundary.
"""

import importlib
import importlib.util
import json
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[2]
REPORTER = "reporter@cc-p312.test"
OTHER_REPORTER = "second@cc-p312.test"
REVIEWER = "reviewer@cc-p312.test"
REVIEWER_ROLE = "System Manager"
SOURCE_TEXT = "Save the invoice"
WRONG_CONTEXT = "panel.invoice.toolbar"


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class StandInPermissionError(PermissionError):
	http_status_code = 403


class StandInValidationError(Exception):
	http_status_code = 417


class StandInDuplicateEntryError(Exception):
	pass


class StandInDoesNotExistError(StandInValidationError):
	http_status_code = 404


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _passthrough_decorator(*_args, **_kwargs):
	return lambda fn: fn


def _throw(message, exc=StandInValidationError, **_kwargs):
	raise exc(message)


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in only the framework boundary when running outside a Frappe bench."""
	frappe_mod = _module(
		"frappe",
		whitelist=_passthrough_decorator,
		_=lambda text, context=None: text,
		throw=_throw,
		has_permission=lambda *_args, **_kwargs: False,
		get_roles=lambda user=None: [],
		PermissionError=StandInPermissionError,
		ValidationError=StandInValidationError,
		DuplicateEntryError=StandInDuplicateEntryError,
		DoesNotExistError=StandInDoesNotExistError,
		session=SimpleNamespace(user="Guest"),
		local=SimpleNamespace(response={}, response_headers={}, lang="en"),
		response={},
		form_dict={},
	)
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_mod,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_passthrough_decorator),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _module("platform_core.shell.http", require_session=None),
		"platform_core.shell.request_policy": _module(
			"platform_core.shell.request_policy",
			BootstrapQuery=type("BootstrapQuery", (), {}),
			validate_query=None,
		),
		"platform_core.shell.help": _module(
			"platform_core.shell.help",
			get_component_help=None,
			get_field_help=None,
			get_help_coverage=None,
			get_release_notes=None,
			get_route_help=None,
		),
	}


def _load_modules():
	target_names = ("platform_core.shell.translation_quality", "platform_core.api.help")
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in target_names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		loaded = [importlib.import_module(name) for name in target_names]
		kept = {
			name: module
			for name, module in sys.modules.items()
			if name.startswith("platform_core.shell.translation")
		}
	sys.modules.update(kept)
	return loaded


translation_quality, help_api = _load_modules()


class TrialSiteStore:
	"""The "cc-p312" trial site's database. It keeps the rows the Frappe store would keep."""

	def __init__(self):
		self.reports: dict[str, dict] = {}

	def find_by_key(self, report_key):
		for report in self.reports.values():
			if report["report_key"] == report_key:
				return dict(report)
		return None

	def insert(self, values):
		# The unique index on report_key decides, not the earlier look-up.
		if any(report["report_key"] == values["report_key"] for report in self.reports.values()):
			raise help_api.frappe.DuplicateEntryError(values["report_key"])
		name = f"PTR-{len(self.reports) + 1:05d}"
		self.reports[name] = {**values, "name": name, "errors": []}
		return name

	def get(self, name):
		report = self.reports.get(name)
		if report is None:
			raise help_api.frappe.DoesNotExistError(name)
		return dict(report)

	def save_review(self, name, status, errors):
		self.reports[name]["status"] = status
		self.reports[name]["errors"] = [dict(error) for error in errors]

	def reviewed_errors(self, language=None):
		rows = []
		for report in self.reports.values():
			if language and report["language"] != language:
				continue
			for error in report["errors"]:
				rows.append({"language": report["language"], "report": report["name"], **error})
		return rows

	def report_counts(self, language=None):
		counts: dict[str, int] = {}
		for report in self.reports.values():
			if language and report["language"] != language:
				continue
			counts[report["language"]] = counts.get(report["language"], 0) + 1
		return counts


class TrialSite:
	"""One isolated "cc-p312" trial site: a store, signed-in users and their roles."""

	def __init__(self, test_case):
		self.store = TrialSiteStore()
		self.user = "Guest"
		self.roles = {REPORTER: ["Website User"], OTHER_REPORTER: ["Website User"], REVIEWER: [REVIEWER_ROLE]}
		frappe = help_api.frappe
		stack = ExitStack()
		test_case.addCleanup(stack.close)
		stack.enter_context(patch.object(help_api, "require_session", self.require_session))
		stack.enter_context(patch.object(help_api, "validate_query", lambda _schema: None))
		stack.enter_context(patch.object(help_api, "FrappeTranslationReportStore", lambda: self.store))
		stack.enter_context(patch.object(frappe, "has_permission", self.has_permission, create=True))
		stack.enter_context(
			patch.object(frappe, "get_roles", lambda user=None: self.roles.get(user or self.user, []))
		)
		stack.enter_context(patch.object(frappe, "session", SimpleNamespace(user="Guest"), create=True))

	def sign_in(self, user):
		self.user = user
		help_api.frappe.session.user = user

	def require_session(self):
		if self.user == "Guest":
			raise help_api.frappe.PermissionError("Log in to access this resource.")
		return self.user

	def has_permission(self, doctype=None, ptype="read", doc=None, user=None, throw=False, **_kwargs):
		allowed = doctype == translation_quality.DOCTYPE and REVIEWER_ROLE in self.roles.get(
			user or self.user, []
		)
		if not allowed and throw:
			raise help_api.frappe.PermissionError(f"No {ptype} permission on {doctype}")
		return allowed


class TranslationReportTest(unittest.TestCase):
	def setUp(self):
		self.site = TrialSite(self)

	def report(self, user, **values):
		self.site.sign_in(user)
		fields = {
			"source_text": SOURCE_TEXT,
			"language": "tr",
			"context": WRONG_CONTEXT,
			"suggestion": "Faturay\u0131 kaydet",
		}
		fields.update(values)
		return help_api.report_translation(**fields)

	def test_cc_p312_a_user_suggestion_opens_an_open_report(self):
		answer = self.report(REPORTER)

		self.assertTrue(answer["created"])
		self.assertEqual(answer["status"], "Open")
		stored = self.site.store.get(answer["name"])
		self.assertEqual(stored["status"], "Open")
		self.assertEqual(
			(stored["source_text"], stored["language"], stored["context"], stored["suggestion"]),
			(SOURCE_TEXT, "tr", WRONG_CONTEXT, "Faturay\u0131 kaydet"),
		)
		self.assertEqual(stored["reported_by"], REPORTER)

	def test_cc_p312_b_same_user_same_text_opens_no_new_report(self):
		first = self.report(REPORTER)
		second = self.report(REPORTER, suggestion="Faturay\u0131 kaydedin")

		self.assertFalse(second["created"])
		self.assertEqual(second["name"], first["name"])
		self.assertEqual(len(self.site.store.reports), 1)
		# Another user may report the same text. That is a second voice, not a duplicate.
		other = self.report(OTHER_REPORTER)
		self.assertTrue(other["created"])
		self.assertEqual(len(self.site.store.reports), 2)

	def test_cc_p312_b_duplicate_found_only_at_insert_returns_the_existing_report(self):
		first = self.report(REPORTER)
		key = self.site.store.get(first["name"])["report_key"]
		real_find = self.site.store.find_by_key
		calls = []

		def late_find(report_key):
			# The first look misses, as when two requests arrive at once. The unique key decides.
			calls.append(report_key)
			return None if len(calls) == 1 else real_find(report_key)

		with patch.object(self.site.store, "find_by_key", late_find):
			again = self.report(REPORTER)
		self.assertEqual(calls, [key, key])
		self.assertEqual((again["created"], again["name"]), (False, first["name"]))
		self.assertEqual(len(self.site.store.reports), 1)

	def test_cc_p312_c_two_marked_errors_give_the_weighted_total(self):
		report = self.report(REPORTER)
		self.report(OTHER_REPORTER, source_text="Cancel", context="panel.invoice.toolbar", language="de")
		self.site.sign_in(REVIEWER)

		reviewed = help_api.review_translation_report(
			report=report["name"],
			errors=json.dumps(
				[
					{"error_type": "Accuracy", "severity": "Major"},
					{"error_type": "Terminology", "severity": "Minor"},
				]
			),
		)
		self.assertEqual(reviewed["status"], "Reviewed")
		self.assertEqual(reviewed["weighted_errors"], 6)
		self.assertEqual([error["weight"] for error in self.site.store.get(report["name"])["errors"]], [5, 1])

		score = help_api.get_translation_quality(language="tr")
		self.assertEqual(
			score["languages"], [{"language": "tr", "reports": 1, "errors": 2, "weighted_errors": 6}]
		)
		everything = help_api.get_translation_quality()
		self.assertEqual(
			everything["languages"],
			[
				{"language": "de", "reports": 1, "errors": 0, "weighted_errors": 0},
				{"language": "tr", "reports": 1, "errors": 2, "weighted_errors": 6},
			],
		)
		body = json.dumps(everything)
		for person in (REPORTER, OTHER_REPORTER, REVIEWER):
			self.assertNotIn(person, body)

	def test_review_replaces_earlier_errors(self):
		report = self.report(REPORTER)
		self.site.sign_in(REVIEWER)
		help_api.review_translation_report(
			report=report["name"], errors=[{"error_type": "Style", "severity": "Critical"}]
		)
		again = help_api.review_translation_report(
			report=report["name"], errors=[{"error_type": "Fluency", "severity": "Minor"}]
		)
		self.assertEqual(again["weighted_errors"], 1)
		self.assertEqual(
			help_api.get_translation_quality(language="tr")["languages"][0]["weighted_errors"], 1
		)

	def test_all_mqm_types_and_severities_are_accepted(self):
		report = self.report(REPORTER)
		self.site.sign_in(REVIEWER)
		errors = [
			{"error_type": error_type, "severity": severity}
			for error_type in ("Accuracy", "Fluency", "Terminology", "Style", "Design")
			for severity in ("Minor", "Major", "Critical")
		]
		answer = help_api.review_translation_report(report=report["name"], errors=errors)
		self.assertEqual(answer["weighted_errors"], 5 * (1 + 5 + 10))

	def test_guest_cannot_report(self):
		with self.assertRaises(help_api.frappe.PermissionError):
			self.report("Guest")
		self.assertEqual(self.site.store.reports, {})

	def test_reporter_cannot_review_or_read_the_score(self):
		report = self.report(REPORTER)
		with self.assertRaises(help_api.frappe.PermissionError):
			help_api.review_translation_report(
				report=report["name"], errors=[{"error_type": "Accuracy", "severity": "Major"}]
			)
		with self.assertRaises(help_api.frappe.PermissionError):
			help_api.get_translation_quality()
		self.assertEqual(self.site.store.get(report["name"])["status"], "Open")

	def test_invalid_report_values_are_refused(self):
		for values in (
			{"source_text": "  "},
			{"suggestion": ""},
			{"language": ""},
			{"language": "tr;drop"},
			{"source_text": "x" * 2001},
			{"context": "c" * 141},
		):
			with self.subTest(values=values), self.assertRaises(help_api.frappe.ValidationError):
				self.report(REPORTER, **values)
		self.assertEqual(self.site.store.reports, {})

	def test_invalid_review_values_are_refused(self):
		report = self.report(REPORTER)
		self.site.sign_in(REVIEWER)
		for errors in (
			[{"error_type": "Grammar", "severity": "Minor"}],
			[{"error_type": "Accuracy", "severity": "Huge"}],
			[{"error_type": "Accuracy"}],
			"not json",
			{"error_type": "Accuracy", "severity": "Minor"},
			[{"error_type": "Accuracy", "severity": "Minor"}] * 51,
		):
			with self.subTest(errors=errors), self.assertRaises(help_api.frappe.ValidationError):
				help_api.review_translation_report(report=report["name"], errors=errors)
		self.assertEqual(self.site.store.get(report["name"])["status"], "Open")


class ContractAndRegistrationTest(unittest.TestCase):
	@unittest.skipUnless(
		importlib.util.find_spec("yaml") and importlib.util.find_spec("jsonschema"),
		"yaml and jsonschema needed",
	)
	def test_answers_match_the_help_contract(self):
		import yaml
		from jsonschema import Draft202012Validator

		contract = yaml.safe_load((ROOT / "contracts/platform_core-help.openapi.yaml").read_text())
		site = TrialSite(self)
		site.sign_in(REPORTER)
		reported = help_api.report_translation(
			source_text=SOURCE_TEXT, language="tr", context=WRONG_CONTEXT, suggestion="Faturay\u0131 kaydet"
		)
		site.sign_in(REVIEWER)
		reviewed = help_api.review_translation_report(
			report=reported["name"], errors=[{"error_type": "Design", "severity": "Critical"}]
		)
		answers = {
			("report_translation", "post"): reported,
			("review_translation_report", "post"): reviewed,
			("get_translation_quality", "get"): help_api.get_translation_quality(),
		}
		for (method, verb), answer in answers.items():
			schema = contract["paths"][f"/platform_core.api.help.{method}"][verb]["responses"]["200"][
				"content"
			]["application/json"]["schema"]
			Draft202012Validator({"components": contract["components"], **schema}).validate(
				{"message": answer}
			)

	def test_endpoints_are_in_the_help_contract(self):
		text = (ROOT / "contracts/platform_core-help.openapi.yaml").read_text()
		for method in ("report_translation", "review_translation_report", "get_translation_quality"):
			self.assertIn(f"/platform_core.api.help.{method}:", text)

	def test_only_the_report_endpoint_is_open_to_panel_accounts(self):
		hooks = (PACKAGE / "hooks.py").read_text()
		self.assertIn('"platform_core.api.help.report_translation"', hooks)
		self.assertNotIn('"platform_core.api.help.review_translation_report"', hooks)
		self.assertNotIn('"platform_core.api.help.get_translation_quality"', hooks)

	def test_doctypes_keep_the_report_fields_and_mqm_options(self):
		folder = PACKAGE / "shell/doctype"
		report = json.loads((folder / "plt_translation_report/plt_translation_report.json").read_text())
		error = json.loads((folder / "plt_translation_error/plt_translation_error.json").read_text())
		report_fields = {field["fieldname"]: field for field in report["fields"]}
		for fieldname in ("source_text", "language", "context", "suggestion", "status", "errors"):
			self.assertIn(fieldname, report_fields)
		self.assertTrue(report_fields["report_key"]["unique"])
		self.assertEqual(report_fields["status"]["default"], "Open")
		error_fields = {field["fieldname"]: field for field in error["fields"]}
		self.assertEqual(
			error_fields["error_type"]["options"].split("\n"),
			["Accuracy", "Fluency", "Terminology", "Style", "Design"],
		)
		self.assertEqual(error_fields["severity"]["options"].split("\n"), ["Minor", "Major", "Critical"])
		for doctype in (report, error):
			for field in doctype["fields"]:
				self.assertTrue(field.get("description"), field["fieldname"])


if __name__ == "__main__":
	unittest.main()
