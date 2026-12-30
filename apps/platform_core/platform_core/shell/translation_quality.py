# SPDX-License-Identifier: MIT
"""Translation reports and MQM scoring (CC-P312).

A signed-in user reports a wrong translation. A reviewer marks its errors with an MQM type
and a severity. The severity gives the weight. The score adds the weights per language and
never names the person who reported.

Contract: `contracts/platform_core-help.openapi.yaml`.
"""

import hashlib
import json
import re

import frappe

DOCTYPE = "PLT Translation Report"
ERROR_DOCTYPE = "PLT Translation Error"
OPEN = "Open"
REVIEWED = "Reviewed"
# MQM error types of the core typology that this product scores.
ERROR_TYPES = ("Accuracy", "Fluency", "Terminology", "Style", "Design")
# MQM severity weights: minor 1, major 5, critical 10.
SEVERITY_WEIGHTS = {"Minor": 1, "Major": 5, "Critical": 10}
MAX_TEXT = 2000
MAX_CONTEXT = 140
MAX_ERRORS = 50
LANGUAGE_CODE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")


def _invalid(message: str) -> None:
	frappe.throw(frappe._(message, context="shell.translation_report"), frappe.ValidationError)


def _text(entered, *, limit: int, required: bool) -> str:
	if entered is None:
		entered = ""
	if not isinstance(entered, str):
		_invalid("Enter the text as plain text.")
	entered = entered.strip()
	if required and not entered:
		_invalid("Enter the source text, the language and your suggestion.")
	if len(entered) > limit:
		_invalid("The text is too long.")
	return entered


def _language(code) -> str:
	if not isinstance(code, str) or len(code) > 20 or not LANGUAGE_CODE.match(code.strip()):
		_invalid("Enter a valid language code. For example: tr.")
	return code.strip()


def report_key(user: str, language: str, context: str, source_text: str) -> str:
	"""One user reports one text in one language and context once."""
	joined = "\x1f".join((user, language, context, source_text))
	return hashlib.sha256(joined.encode()).hexdigest()


def severity_weight(severity: str) -> int:
	return SEVERITY_WEIGHTS[severity]


def _errors(marked) -> list[dict]:
	if isinstance(marked, str):
		try:
			marked = json.loads(marked)
		except ValueError:
			_invalid("Send the errors as a list.")
	if not isinstance(marked, list) or len(marked) > MAX_ERRORS:
		_invalid("Send the errors as a list of at most 50 items.")
	errors = []
	for error_row in marked:
		if not isinstance(error_row, dict):
			_invalid("Send the errors as a list.")
		error_type = error_row.get("error_type")
		severity = error_row.get("severity")
		if error_type not in ERROR_TYPES:
			_invalid("Select a valid MQM error type.")
		if severity not in SEVERITY_WEIGHTS:
			_invalid("Select a valid MQM severity.")
		errors.append({"error_type": error_type, "severity": severity, "weight": severity_weight(severity)})
	return errors


class FrappeTranslationReportStore:
	"""Reads and writes translation reports on the current site's database."""

	def find_by_key(self, key: str) -> dict | None:
		row = frappe.db.get_value(DOCTYPE, {"report_key": key}, ["name", "status"], as_dict=True)
		return {"name": row.name, "status": row.status} if row else None

	def insert(self, values: dict) -> str:
		document = frappe.get_doc({"doctype": DOCTYPE, **values})
		# ignore-permissions: the endpoint has checked the session and writes only the caller's report.
		# Reporters get no create right, so they cannot read other people's reports at the desk.
		document.insert(ignore_permissions=True)  # nosemgrep: frappe-ignore-permissions
		return document.name

	def get(self, name: str) -> dict:
		return frappe.get_doc(DOCTYPE, name).as_dict()

	def save_review(self, name: str, status: str, errors: list[dict]) -> None:
		document = frappe.get_doc(DOCTYPE, name)
		document.status = status
		document.set("errors", [])
		for error in errors:
			document.append("errors", error)
		# The reviewer holds the write right on the DocType. Frappe checks it again here.
		document.save()

	def reviewed_errors(self, language: str | None = None) -> list[dict]:
		filters = {"parenttype": DOCTYPE, "parentfield": "errors"}
		# list-limit: the score needs every report of the language.
		parents = frappe.get_all(
			DOCTYPE,
			filters={"language": language} if language else {},
			fields=["name", "language"],
			limit_page_length=0,
		)
		languages = {row.name: row.language for row in parents}
		if not languages:
			return []
		filters["parent"] = ["in", list(languages)]
		# list-limit: score rows of the reports read above.
		rows = frappe.get_all(
			ERROR_DOCTYPE, filters=filters, fields=["parent", "weight"], limit_page_length=0
		)
		return [
			{"language": languages[row.parent], "report": row.parent, "weight": row.weight} for row in rows
		]

	def report_counts(self, language: str | None = None) -> dict[str, int]:
		# list-limit: one short column of the site's translation reports.
		languages = frappe.get_all(
			DOCTYPE,
			filters={"language": language} if language else {},
			pluck="language",
			limit_page_length=0,
		)
		counts: dict[str, int] = {}
		for code in languages:
			counts[code] = counts.get(code, 0) + 1
		return counts


class TranslationQuality:
	"""Writes reports, records reviews and scores languages. The store is given by the caller."""

	def __init__(self, store):
		self.store = store

	def report(self, user: str, source_text, language, context, suggestion) -> dict:
		source_text = _text(source_text, limit=MAX_TEXT, required=True)
		suggestion = _text(suggestion, limit=MAX_TEXT, required=True)
		context = _text(context, limit=MAX_CONTEXT, required=False)
		language = _language(language)
		key = report_key(user, language, context, source_text)
		existing = self.store.find_by_key(key)
		if existing:
			return {"name": existing["name"], "status": existing["status"], "created": False}
		values = {
			"source_text": source_text,
			"language": language,
			"context": context or None,
			"suggestion": suggestion,
			"status": OPEN,
			"reported_by": user,
			"report_key": key,
		}
		try:
			name = self.store.insert(values)
		except frappe.DuplicateEntryError:
			# Another request of the same user wrote the same report first. The unique key held.
			existing = self.store.find_by_key(key)
			if not existing:
				raise
			return {"name": existing["name"], "status": existing["status"], "created": False}
		return {"name": name, "status": OPEN, "created": True}

	def review(self, name, errors) -> dict:
		if not isinstance(name, str) or not name.strip() or len(name) > MAX_CONTEXT:
			_invalid("Select a translation report.")
		errors = _errors(errors)
		self.store.get(name)
		self.store.save_review(name, REVIEWED, errors)
		return {
			"name": name,
			"status": REVIEWED,
			"errors": len(errors),
			"weighted_errors": sum(error["weight"] for error in errors),
		}

	def scores(self, language=None) -> dict:
		if language:
			language = _language(language)
		totals: dict[str, dict] = {}
		for code, count in self.store.report_counts(language).items():
			totals[code] = {"language": code, "reports": count, "errors": 0, "weighted_errors": 0}
		for row in self.store.reviewed_errors(language):
			entry = totals.setdefault(
				row["language"],
				{"language": row["language"], "reports": 0, "errors": 0, "weighted_errors": 0},
			)
			entry["errors"] += 1
			entry["weighted_errors"] += int(row["weight"])
		return {"languages": [totals[code] for code in sorted(totals)]}
