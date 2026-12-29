# SPDX-License-Identifier: MIT
"""CC-P299: a translation job record split by risk tier.

Expected behaviour comes from task CC-P299:

- CC-P299-A: machine translation is asked for a tier 1 job. The request is refused.
- CC-P299-B: the same person approves a tier 1 job twice. The job does not reach `Published`.
- CC-P299-C: the quality score of a tier 3 job is above the threshold. The job is published
  without a human approval.
- Tier 2 needs a machine draft and a human correction. Only the local reviewer of the target
  market moves a job to `Approved`. Every field has a description.

The tests call the product entry points of `PLT Translation Job`: its step methods, which apps
call, and the plain save that the desk and the REST API use. Both run the rule in `validate`. Each case builds its own cc-p299 sandbox: its own stand-in site with its
own users, languages and threshold. The stand-in supplies only the Frappe boundary (document save,
session user and the User table). The translation engine is out of scope and is never called.
"""

import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))

from platform_core.sdk import translation_jobs as rules

DOCTYPE_DIR = PACKAGE / "sdk" / "doctype" / "plt_translation_job"
CONTROLLER = DOCTYPE_DIR / "plt_translation_job.py"
SCHEMA = DOCTYPE_DIR / "plt_translation_job.json"

LEGAL_TEXT = "Prices include VAT. You can cancel within 14 days."
LEGAL_TR = "Fiyatlara KDV dahildir. 14 gün içinde iptal edebilirsiniz."


class StandInValidationError(Exception):
	pass


class StandInPermissionError(Exception):
	pass


class StandInDocument:
	"""Smallest save cycle of a Frappe document: validate, then keep the saved values."""

	def __init__(self, values):
		self.__dict__["_values"] = dict(values)
		self.__dict__["_saved"] = None

	def __getattr__(self, name):
		try:
			return self.__dict__["_values"][name]
		except KeyError as error:
			raise AttributeError(name) from error

	def __setattr__(self, name, field_value):
		self.__dict__["_values"][name] = field_value

	def get(self, name, default=None):
		return self.__dict__["_values"].get(name, default)

	def update(self, values):
		self.__dict__["_values"].update(values)

	def get_doc_before_save(self):
		saved = self.__dict__["_saved"]
		return None if saved is None else StandInDocument(saved)

	def save(self):
		try:
			self.validate()
		except Exception:
			# A failed save keeps nothing, like the rolled back request in Frappe.
			if self.__dict__["_saved"] is not None:
				self.__dict__["_values"] = dict(self.__dict__["_saved"])
			raise
		self.__dict__["_saved"] = dict(self.__dict__["_values"])
		return self

	insert = save


class Sandbox:
	"""One cc-p299 trial site: its users, their languages and the quality threshold."""

	def __init__(self, languages, threshold=None):
		self.languages = dict(languages)
		self.conf = {} if threshold is None else {"translation_quality_threshold": threshold}
		self.frappe = self._frappe()
		self.module = self._load()

	def _frappe(self):
		stand_in = types.ModuleType("frappe")
		stand_in._ = lambda text, *args, **kwargs: text
		stand_in.ValidationError = StandInValidationError
		stand_in.PermissionError = StandInPermissionError

		def throw(message, exc=StandInValidationError):
			raise exc(message)

		stand_in.throw = throw
		stand_in.session = types.SimpleNamespace(user="Guest")
		stand_in.conf = self.conf
		stand_in.db = types.SimpleNamespace(
			get_value=lambda doctype, name, field: self.languages.get(name) if doctype == "User" else None
		)
		model = types.ModuleType("frappe.model")
		document = types.ModuleType("frappe.model.document")
		document.Document = StandInDocument
		date_utils = types.ModuleType("frappe.utils")
		date_utils.now_datetime = lambda: "2026-12-27 10:00:00"
		stand_in.model, stand_in.utils = model, date_utils
		return {
			"frappe": stand_in,
			"frappe.model": model,
			"frappe.model.document": document,
			"frappe.utils": date_utils,
		}

	def _load(self):
		spec = importlib.util.spec_from_file_location("cc_p299_plt_translation_job", CONTROLLER)
		module = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, self.frappe):
			spec.loader.exec_module(module)
		return module

	def as_user(self, user):
		self.frappe["frappe"].session.user = user
		return self

	def job(self, **values):
		values = {
			"doctype": "PLT Translation Job",
			"name": "cc-p299-job",
			"source_text": LEGAL_TEXT,
			"target_language": "tr",
			"status": rules.DRAFT,
			"origin": rules.HUMAN,
			**values,
		}
		return self.module.PLTTranslationJob(values).insert()


class TestCcP299(unittest.TestCase):
	def test_cc_p299_a_machine_translation_refused_for_tier_1(self):
		site = Sandbox({"writer@example.test": "en"}).as_user("writer@example.test")
		job = site.job(tier=rules.TIER_STRICT, content_type="Legal")
		with self.assertRaises(StandInValidationError) as refused:
			job.request_machine_draft()
		self.assertIn("Machine translation is closed", str(refused.exception))
		self.assertEqual(job.origin, rules.HUMAN)
		# A direct save that marks the text as machine made is refused on the same rule.
		with self.assertRaises(StandInValidationError):
			site.job(name="cc-p299-direct", tier=rules.TIER_STRICT, origin=rules.MACHINE)
		# Legal text cannot hide in a lower tier to reach machine translation.
		with self.assertRaises(StandInValidationError):
			site.job(name="cc-p299-hidden", tier=rules.TIER_ASSISTED, content_type="Legal")

	def test_cc_p299_b_same_person_approving_twice_does_not_publish(self):
		site = Sandbox({"writer@example.test": "en", "reviewer@example.test": "tr-TR"})
		job = site.as_user("writer@example.test").job(
			tier=rules.TIER_STRICT, content_type="Price", translated_text=LEGAL_TR
		)
		job.mark_reviewed()
		site.as_user("reviewer@example.test")
		self.assertEqual(job.approve(), rules.APPROVED)
		self.assertEqual(job.first_approver, "reviewer@example.test")
		with self.assertRaises(StandInPermissionError):
			job.publish()
		self.assertEqual(job.status, rules.APPROVED)
		self.assertFalse(job.get("second_approver"))
		# The plain save of the desk and the REST API is refused on the same rule.
		job.status = rules.PUBLISHED
		with self.assertRaises(StandInPermissionError):
			job.save()
		self.assertEqual(job.status, rules.APPROVED)
		# Approving again does not count as the second approval either.
		with self.assertRaises(StandInValidationError):
			job.approve()
		self.assertEqual(job.status, rules.APPROVED)
		# A different person gives the second approval and publishes the job.
		site.as_user("writer@example.test")
		self.assertEqual(job.publish(), rules.PUBLISHED)
		self.assertEqual(job.second_approver, "writer@example.test")

	def test_cc_p299_c_tier_3_above_threshold_published_without_human(self):
		site = Sandbox({"bot@example.test": None}, threshold=0.8).as_user("bot@example.test")
		job = site.job(
			tier=rules.TIER_AUTOMATIC, origin=rules.MACHINE, translated_text="Kaydet", quality_score=0.93
		)
		self.assertEqual(job.publish(), rules.PUBLISHED)
		self.assertFalse(job.get("reviewed_by") or job.get("first_approver") or job.get("second_approver"))
		self.assertEqual(job.published_at, "2026-12-27 10:00:00")

	def test_tier_3_below_threshold_needs_human_approval(self):
		site = Sandbox({"bot@example.test": None}, threshold=0.8).as_user("bot@example.test")
		job = site.job(
			tier=rules.TIER_AUTOMATIC, origin=rules.MACHINE, translated_text="Kaydet", quality_score=0.5
		)
		with self.assertRaises(StandInValidationError):
			job.publish()
		self.assertEqual(job.status, rules.DRAFT)

	def test_tier_2_needs_machine_draft_and_local_reviewer(self):
		site = Sandbox(
			{"editor@example.test": "en", "reviewer@example.test": "tr", "other@example.test": "de"}
		)
		job = site.as_user("editor@example.test").job(tier=rules.TIER_ASSISTED, translated_text="Sepete ekle")
		with self.assertRaises(StandInValidationError):
			job.mark_reviewed()
		job.request_machine_draft()
		self.assertEqual(job.mark_reviewed(), rules.REVIEWED)
		self.assertEqual(job.reviewed_by, "editor@example.test")
		for user in ("editor@example.test", "other@example.test"):
			site.as_user(user)
			with self.assertRaises(StandInPermissionError):
				job.approve()
		site.as_user("reviewer@example.test")
		self.assertEqual(job.approve(), rules.APPROVED)
		self.assertEqual(job.publish(), rules.PUBLISHED)
		with self.assertRaises(StandInValidationError):
			job.translated_text = "Changed"
			job.save()

	def test_every_field_has_a_description(self):
		schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
		self.assertEqual(schema["name"], "PLT Translation Job")
		names = {field["fieldname"] for field in schema["fields"]}
		self.assertTrue({"source_text", "target_language", "tier", "status"} <= names)
		self.assertEqual(
			[o for f in schema["fields"] if f["fieldname"] == "status" for o in f["options"].split("\n")],
			list(rules.STATES),
		)
		self.assertEqual([f["fieldname"] for f in schema["fields"] if not f.get("description")], [])


if __name__ == "__main__":
	unittest.main()
