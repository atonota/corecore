# SPDX-License-Identifier: MIT
"""CC-129: record the model decision without storing content.

Expected behaviour comes from task CC-129:

- The audit record keeps the field id and the decision type.
- The audit record holds only permitted information. It never holds the proposed value.
- CC-129-A ("rejected sample text suggestion"): the reject reason and the model version show.
- CC-129-B ("input with personal data"): the audit history holds no raw content.
- Out of scope guardrails: raw data is never logged, and a model suggestion alone never
  changes a record.

Each case builds its own cc-129 sandbox: its own site, DocType, record, user and log table. The
tests call the product entry points `platform_core.ai.fields.offer_field_changes` and
`platform_core.ai.fields.decide_field_changes`. The real audit path runs: `access.record` and
`store.insert_log`. When Frappe is not installed, a small stand-in module supplies only the
framework boundary. The agent database of the model gateway is an outside service. It is
represented here by a stand-in that keeps no content.
"""

import importlib
import importlib.util
import json
import logging
import sys
import types
import unittest
from contextlib import ExitStack
from types import SimpleNamespace as Obj
from unittest.mock import patch

NOTE = "CC129 Note"
LOG = "PLT AI Action Log"
MODEL_VERSION = "sample-model-2026-12"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


def _translate(text, *args, **kwargs):
	return text


class _StandInDocument:
	pass


def _stand_in_frappe():
	stand_in = types.ModuleType("frappe")
	stand_in._ = _translate
	stand_in.ValidationError = type("ValidationError", (Exception,), {})
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = _StandInDocument
	model.document = document
	date_utils = types.ModuleType("frappe.utils")
	date_utils.add_days = lambda moment, days: moment
	date_utils.now_datetime = lambda: None
	stand_in.model = model
	stand_in.utils = date_utils
	return {
		"frappe": stand_in,
		"frappe.model": model,
		"frappe.model.document": document,
		"frappe.utils": date_utils,
	}


def _load(name):
	if REAL_FRAPPE:
		return importlib.import_module(name)
	with patch.dict(sys.modules, _stand_in_frappe()):
		return importlib.import_module(name)


fields = _load("platform_core.ai.fields")
access = _load("platform_core.ai.access")
# The access module brings the store and conversation modules it really uses.
store = access.store
conversation = access.conversation

SAMPLE_TEXT = "Örnek açıklama metni: haftalık bakım planı hazırlandı."
PERSONAL_TEXT = "Ayşe Deneme, TC 10000000146, telefon 0555 000 00 00, ayse.deneme@example.test"
PERSONAL_PARTS = ("Ayşe", "Deneme", "10000000146", "0555", "ayse.deneme@example.test")


class _Meta:
	def __init__(self):
		self.name = NOTE
		self.istable = False
		self.module = "CC129 Arena"
		self.custom = True
		self.fields = [
			Obj(fieldname="summary", fieldtype="Small Text", options="", read_only=0, hidden=0, permlevel=0),
			Obj(fieldname="title", fieldtype="Data", options="", read_only=0, hidden=0, permlevel=0),
		]

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read"):
		return [0]

	def get_table_fields(self):
		return []


class _Doc(Obj):
	def get(self, key):
		return getattr(self, key, None)

	def update(self, changes):
		for key, change in changes.items():
			setattr(self, key, change)


class _LogRow:
	"""One row of the sandbox log table. Insert copies the values, as the database would."""

	def __init__(self, table, values):
		self._table = table
		self._values = dict(values)
		self.flags = Obj(ignore_permissions=False)
		self.name = f"cc129-log-{len(table) + 1}"

	def insert(self):
		if self._values.get("doctype") != LOG or not self.flags.ignore_permissions:
			raise AssertionError("The audit row must be a system write of the action log.")
		self._table.append({**self._values, "name": self.name})


class _AgentDatabase:
	"""Stand-in for the model gateway agent database. It keeps only references."""

	def __init__(self):
		self.events = []

	def store_reference(self, digest):
		return digest

	def register_event(self, digest, reference, doctype, name):
		self.events.append((digest, doctype, name))


class _Sandbox:
	"""One cc-129 site with its own record, user, permissions, record store and log table."""

	def __init__(self, user, summary):
		self.user = user
		self.meta = _Meta()
		self.doc = _Doc(
			doctype=NOTE,
			name=f"{user}-note",
			summary=summary,
			title="Not",
			modified="2026-12-25 10:00:00.000000",
		)
		self.saved = []
		self.logs = []
		self.agent_db = _AgentDatabase()
		self.doc.save = lambda *args, **kwargs: self.saved.append(True)
		self.frappe = Obj(
			session=Obj(user=user),
			conf={},
			local=Obj(request_ip="127.0.0.1"),
			request=None,
			get_request_header=lambda name: None,
			get_meta=lambda doctype: self.meta,
			get_doc=self._get_doc,
			get_hooks=lambda hook: [],
			has_permission=lambda doctype, ptype="read", doc=None, **kwargs: doc is self.doc,
			DoesNotExistError=LookupError,
			clear_messages=lambda: None,
		)

	def _get_doc(self, doctype, name=None, for_update=False):
		if isinstance(doctype, dict):
			return _LogRow(self.logs, doctype)
		return self.doc

	def _run(self, call):
		gateway_api = types.ModuleType("platform_core.model_gateway.api")
		gateway_api.store_reference = self.agent_db.store_reference
		gateway_api.register_event = self.agent_db.register_event
		with ExitStack() as stack:
			for module in (fields, access, store, conversation):
				stack.enter_context(patch.object(module, "frappe", self.frappe))
			stack.enter_context(
				patch.dict(
					sys.modules,
					{
						"frappe": self.frappe,
						"platform_core.model_gateway.api": gateway_api,
						**{module.__name__: module for module in (fields, access, store, conversation)},
					},
				)
			)
			stack.enter_context(patch.object(fields, "_", _translate))
			stack.enter_context(unittest.TestCase().assertNoLogs(level=logging.DEBUG))
			return call()

	def offer(self, suggestions):
		return self._run(
			lambda: fields.offer_field_changes(self.doc, dict(suggestions), model_version=MODEL_VERSION)
		)

	def decide(self, offer, accepted=(), rejected=(), reasons=None):
		return self._run(
			lambda: fields.decide_field_changes(
				self.doc, offer, accepted=accepted, rejected=rejected, reasons=reasons
			)
		)


class CC129RejectedSampleTextTest(unittest.TestCase):
	"""CC-129-A runs in its own sandbox."""

	def setUp(self):
		self.sandbox = _Sandbox("cc129a.onayci@example.test", "Eski açıklama")

	def test_cc_129_a_rejected_suggestion_shows_reason_and_model_version(self):
		offer = self.sandbox.offer({"summary": SAMPLE_TEXT})
		self.assertEqual(self.sandbox.logs, [])

		decision = self.sandbox.decide(offer, rejected=["summary"], reasons={"summary": "incorrect"})

		self.assertEqual(len(self.sandbox.logs), 1)
		row = self.sandbox.logs[0]
		self.assertEqual(row["doctype"], LOG)
		self.assertEqual(row["stage"], "reject")
		self.assertEqual(row["decision"], "allowed")
		self.assertEqual(row["target_doctype"], NOTE)
		self.assertEqual(row["target_name"], self.sandbox.doc.name)
		self.assertEqual(row["target_field"], "summary")
		self.assertEqual(row["reject_reason"], "incorrect")
		self.assertEqual(row["model_version"], MODEL_VERSION)
		self.assertEqual(row["user"], self.sandbox.user)
		self.assertIsNone(row["args_hash"])
		self.assertNotIn(SAMPLE_TEXT, json.dumps(row, ensure_ascii=False, default=str))
		self.assertEqual(self.sandbox.agent_db.events, [(None, LOG, row["name"])])
		change = decision["changes"][0]
		self.assertEqual((change["status"], change["reject_reason"]), ("rejected", "incorrect"))
		self.assertEqual(decision["model_version"], MODEL_VERSION)
		self.assertEqual(decision["audit"], [row["name"]])
		self.assertEqual(self.sandbox.saved, [])
		self.assertEqual(self.sandbox.doc.summary, "Eski açıklama")

	def test_cc_129_a_accepted_field_logs_decision_type_and_field_only(self):
		offer = self.sandbox.offer({"summary": SAMPLE_TEXT, "title": "Bakım notu"})

		decision = self.sandbox.decide(offer, accepted=["title"], rejected=["summary"])

		rows = {row["target_field"]: row for row in self.sandbox.logs}
		self.assertEqual(set(rows), {"summary", "title"})
		self.assertEqual((rows["title"]["stage"], rows["title"]["reject_reason"]), ("approve", None))
		self.assertEqual(rows["summary"]["reject_reason"], "unspecified")
		self.assertEqual(self.sandbox.saved, [True])
		self.assertEqual(len(decision["audit"]), 2)
		history = json.dumps(self.sandbox.logs, ensure_ascii=False, default=str)
		self.assertNotIn(SAMPLE_TEXT, history)
		self.assertNotIn("Bakım notu", history)

	def test_cc_129_a_pending_change_writes_no_audit_row(self):
		offer = self.sandbox.offer({"summary": SAMPLE_TEXT, "title": "Bakım notu"})
		decision = self.sandbox.decide(offer, rejected=["title"], reasons={"title": "not_needed"})
		self.assertEqual([row["target_field"] for row in self.sandbox.logs], ["title"])
		self.assertEqual({c["field"]: c["status"] for c in decision["changes"]}["summary"], "pending")

	def test_cc_129_a_free_text_reason_is_refused(self):
		offer = self.sandbox.offer({"summary": SAMPLE_TEXT})
		for reasons in (
			{"summary": "Metin yanlış, Ayşe Deneme yazmalıydı"},
			{"title": "incorrect"},
			{"summary": None},
			"incorrect",
		):
			with self.subTest(reasons=reasons), self.assertRaises(fields.ToolDenied):
				self.sandbox.decide(offer, rejected=["summary"], reasons=reasons)
		self.assertEqual(self.sandbox.logs, [])

	def test_cc_129_a_reason_for_an_accepted_field_is_refused(self):
		offer = self.sandbox.offer({"summary": SAMPLE_TEXT})
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(offer, accepted=["summary"], reasons={"summary": "incorrect"})
		self.assertEqual((self.sandbox.saved, self.sandbox.logs), ([], []))

	def test_cc_129_a_unsafe_model_version_is_refused(self):
		for version in ("", "x" * 141, "ayse deneme@example.test", 5):
			with self.subTest(version=version), self.assertRaises(fields.ToolDenied):
				self.sandbox._run(
					lambda: fields.offer_field_changes(
						self.sandbox.doc, {"summary": SAMPLE_TEXT}, model_version=version
					)
				)
		offer = self.sandbox.offer({"summary": SAMPLE_TEXT})
		offer["model_version"] = "bad version text"
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(offer, rejected=["summary"])
		self.assertEqual(self.sandbox.logs, [])

	def test_cc_129_a_missing_model_version_is_logged_as_unknown(self):
		offer = self.sandbox._run(
			lambda: fields.offer_field_changes(self.sandbox.doc, {"summary": SAMPLE_TEXT})
		)
		self.assertEqual(offer["model_version"], "unknown")
		self.sandbox.decide(offer, rejected=["summary"])
		self.assertEqual(self.sandbox.logs[0]["model_version"], "unknown")


class CC129PersonalDataTest(unittest.TestCase):
	"""CC-129-B runs in its own sandbox, apart from CC-129-A."""

	def setUp(self):
		self.sandbox = _Sandbox("cc129b.onayci@example.test", PERSONAL_TEXT)

	def test_cc_129_b_audit_history_holds_no_raw_content(self):
		offer = self.sandbox.offer({"summary": PERSONAL_TEXT + " (düzeltildi)", "title": PERSONAL_TEXT})

		self.sandbox.decide(
			offer, accepted=["title"], rejected=["summary"], reasons={"summary": "personal_data"}
		)

		self.assertEqual(len(self.sandbox.logs), 2)
		history = json.dumps(self.sandbox.logs, ensure_ascii=False, default=str)
		for part in PERSONAL_PARTS:
			self.assertNotIn(part, history)
		self.assertNotIn("Ayşe", json.dumps(self.sandbox.agent_db.events, ensure_ascii=False, default=str))
		for row in self.sandbox.logs:
			self.assertIsNone(row["args_hash"])
			self.assertEqual(
				{key for key, stored in row.items() if stored not in (None, "")},
				{
					"doctype",
					"name",
					"user",
					"principal",
					"stage",
					"tool",
					"tool_class",
					"target_doctype",
					"target_name",
					"target_field",
					"decision",
					"model_version",
					"ip",
				}
				| ({"reject_reason"} if row["stage"] == "reject" else set()),
			)

	def test_cc_129_b_guest_writes_no_audit_row(self):
		offer = self.sandbox.offer({"summary": "Kısa not"})
		self.sandbox.frappe.session.user = "Guest"
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(offer, rejected=["summary"])
		self.assertEqual(self.sandbox.logs, [])


if __name__ == "__main__":
	unittest.main()
