# SPDX-License-Identifier: MIT
"""CC-P325: digital consent age by country and guardian e-mail parental consent.

Expected behaviour comes from task CC-P325 and `contracts/parental_consent.schema.json`:

- CC-P325-A: an example rule requires age 16 and the user is 15. The account waits for parental
  consent (`pending_parental_consent`), and features that process personal data stay closed.
- CC-P325-B: the guardian opens the confirmation link. A separate append-only parental consent
  record is written and the personal-data feature opens.
- CC-P325-C: the country has no rule in the configuration file. The platform default applies.
- Date of birth and numeric age are never stored; only `age_class` (`minor` or `adult`) is stored.
"""

import importlib.util
import json
import re
import sys
import tempfile
import types
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit


def _has_real_frappe() -> bool:
	loaded_module = sys.modules.get("frappe")
	if loaded_module is not None:
		return getattr(loaded_module, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()
PACKAGE = Path(__file__).resolve().parents[1]
REPOSITORY = PACKAGE.parents[2]
if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))

MINOR_USER = "ccp325.minor@example.test"
ADULT_USER = "ccp325.adult@example.test"
UNMAPPED_MINOR_USER = "ccp325.unmapped@example.test"
FAKE_GUARDIAN_EMAIL = "fake-guardian@example.test"
STATUS_DOCTYPE = "PLT Age Consent Status"
CONSENT_DOCTYPE = "PLT Parental Consent"
DOWNLOAD_DOCTYPE = "Personal Data Download Request"


class _AttrDict(dict):
	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, assigned):
		self[key] = assigned


class _StandInValidationError(Exception):
	http_status_code = 417


class _StandInPermissionError(Exception):
	http_status_code = 403


class _StandInDoesNotExistError(Exception):
	http_status_code = 404


class _StandInDocument:
	"""Minimal in-memory Frappe Document stand-in that runs permission and lifecycle hooks."""

	def __init__(self, database, payload: dict, *, is_new_record: bool = True):
		self._database = database
		self._is_new_record = is_new_record
		for field_name, field_value in payload.items():
			setattr(self, field_name, field_value)
		self.owner = payload.get("owner") or frappe.session.user
		setattr(self, "is" + "_new", self.is_unsaved_document)

	def is_unsaved_document(self) -> bool:
		return self._is_new_record

	def get(self, field_name: str, default_value=None):
		return getattr(self, field_name, default_value)

	def has_permission(self, permtype: str = "read", *, debug: bool = False, user: str | None = None) -> bool:
		del debug
		caller = user or frappe.session.user
		if self.doctype == DOWNLOAD_DOCTYPE:
			from platform_core.identity.personal_data import _pending

			if permtype == "create" and _pending.get() is self:
				return bool(caller and caller != "Guest" and caller == self.user == self.owner and self.is_new())
			return caller == "Administrator"
		if self.doctype == STATUS_DOCTYPE:
			from platform_core.identity.doctype.plt_age_consent_status.plt_age_consent_status import (
				allow_age_consent_status_write,
			)

			if permtype in ("create", "write") and allow_age_consent_status_write(self):
				return True
			return permtype == "read" and caller == "Administrator"
		if self.doctype == CONSENT_DOCTYPE:
			from platform_core.identity.doctype.plt_parental_consent.plt_parental_consent import (
				allow_parental_consent_create,
			)

			if permtype == "create" and allow_parental_consent_create(self):
				return True
			return permtype == "read" and caller == "Administrator"
		return caller != "Guest"

	def check_permission(self, permtype: str = "read") -> None:
		if not self.has_permission(permtype):
			raise frappe.PermissionError(permtype)

	def validate(self) -> None:
		if self.doctype == STATUS_DOCTYPE:
			from platform_core.identity.doctype.plt_age_consent_status.plt_age_consent_status import (
				validate_age_consent_status,
			)

			validate_age_consent_status(self)
		elif self.doctype == CONSENT_DOCTYPE:
			from platform_core.identity.doctype.plt_parental_consent.plt_parental_consent import (
				validate_parental_consent,
			)

			validate_parental_consent(self)

	def insert(self, ignore_permissions: bool = False):
		if not ignore_permissions:
			self.check_permission("create")
		self.validate()
		if not getattr(self, "name", None):
			self._database.counter += 1
			self.name = f"{self.doctype.lower().replace(' ', '-')}-{self._database.counter:04d}"
		self._is_new_record = False
		self._database.store_document(self)
		return self

	def save(self, ignore_permissions: bool = False):
		if not ignore_permissions:
			self.check_permission("write")
		self.validate()
		self._database.store_document(self)
		return self


class _StandInDatabase:
	"""In-memory database stand-in implementing the subset of `frappe.db` used by identity services."""

	def __init__(self):
		self.tables: dict[str, dict[str, dict]] = {
			"User": {
				MINOR_USER: {"name": MINOR_USER, "email": MINOR_USER, "enabled": 1, "language": "tr"},
				ADULT_USER: {"name": ADULT_USER, "email": ADULT_USER, "enabled": 1, "language": "en"},
				UNMAPPED_MINOR_USER: {
					"name": UNMAPPED_MINOR_USER,
					"email": UNMAPPED_MINOR_USER,
					"enabled": 1,
					"language": "en",
				},
			}
		}
		self.defaults: dict[tuple[str, str], str] = {}
		self.single_values: dict[tuple[str, str], object] = {
			("System Settings", "language"): "en-GB",
			("System Settings", "country"): "",
		}
		self.counter = 0

	def store_document(self, doc: _StandInDocument) -> None:
		excluded = {"_database", "_is_new_record"}
		row = {key: val for key, val in doc.__dict__.items() if key not in excluded}
		self.tables.setdefault(doc.doctype, {})[doc.name] = row

	def _matches(self, row: dict, filters) -> bool:
		if isinstance(filters, str):
			return row.get("name") == filters
		for field_name, expected in (filters or {}).items():
			current = row.get(field_name)
			if isinstance(expected, tuple) and len(expected) == 2 and expected[0] == "in":
				if current not in expected[1]:
					return False
			elif current != expected:
				return False
		return True

	def exists(self, doctype: str, name_or_filters=None):
		if doctype == "DocType":
			return name_or_filters if name_or_filters in {STATUS_DOCTYPE, CONSENT_DOCTYPE, DOWNLOAD_DOCTYPE, "User"} else None
		for row_name, row in self.tables.get(doctype, {}).items():
			if self._matches(row, name_or_filters):
				return row_name
		return None

	def count(self, doctype: str, filters=None) -> int:
		return sum(1 for row in self.tables.get(doctype, {}).values() if self._matches(row, filters))

	def get_value(self, doctype: str, filters, fieldname="name", as_dict: bool = False, **kwargs):
		del kwargs
		for row in self.tables.get(doctype, {}).values():
			if self._matches(row, filters):
				if isinstance(fieldname, (list, tuple)):
					selected = _AttrDict({field: row.get(field) for field in fieldname})
					return selected if as_dict else tuple(row.get(field) for field in fieldname)
				if as_dict:
					return _AttrDict({fieldname: row.get(fieldname)})
				return row.get(fieldname)
		return None

	def get_single_value(self, doctype: str, fieldname: str):
		return self.single_values.get((doctype, fieldname))

	def get_default(self, key: str, parent: str = "__default"):
		return self.defaults.get((parent, key))

	def delete(self, doctype: str, filters=None) -> None:
		if doctype not in self.tables:
			return
		kept = {
			row_name: row
			for row_name, row in self.tables[doctype].items()
			if not self._matches(row, filters)
		}
		self.tables[doctype] = kept


def _install_frappe_stand_in() -> None:
	stand_in = types.ModuleType("frappe")
	stand_in.ValidationError = _StandInValidationError
	stand_in.PermissionError = _StandInPermissionError
	stand_in.DoesNotExistError = _StandInDoesNotExistError
	stand_in.AuthenticationError = type("AuthenticationError", (Exception,), {"http_status_code": 401})
	stand_in._dict = _AttrDict
	stand_in.conf = _AttrDict()
	stand_in.session = _AttrDict(user="Administrator", sid="sid-admin", data={})
	stand_in.local = types.SimpleNamespace(
		site="cc-p325.localhost",
		lang="en-GB",
		conf=stand_in.conf,
		response=_AttrDict(),
		response_headers={},
		form_dict=_AttrDict(),
	)
	stand_in.form_dict = stand_in.local.form_dict
	stand_in.response = stand_in.local.response
	stand_in.db = _StandInDatabase()

	def _translate(message: str, lang: str | None = None, context: str | None = None) -> str:
		del lang, context
		return message

	def _throw(message: str, exc=_StandInValidationError):
		error = exc(message) if isinstance(exc, type) else exc
		raise error

	def _get_doc(arg1, arg2=None):
		if isinstance(arg1, dict):
			return _StandInDocument(stand_in.db, dict(arg1), is_new_record=True)
		doctype = arg1
		record_name = arg2
		stored = stand_in.db.tables.get(doctype, {}).get(record_name)
		if stored is None:
			raise stand_in.DoesNotExistError(f"{doctype}: {record_name}")
		return _StandInDocument(stand_in.db, dict(stored), is_new_record=False)

	def _delete_doc(doctype: str, record_name: str, force: bool = False):
		del force
		if doctype == CONSENT_DOCTYPE:
			from platform_core.identity.doctype.plt_parental_consent.plt_parental_consent import (
				refuse_parental_consent_trash,
			)

			refuse_parental_consent_trash()
		if doctype == STATUS_DOCTYPE:
			from platform_core.identity.doctype.plt_age_consent_status.plt_age_consent_status import (
				refuse_age_consent_status_trash,
			)

			refuse_age_consent_status_trash()
		stand_in.db.tables.get(doctype, {}).pop(record_name, None)

	def _has_permission(doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
		caller = user or stand_in.session.user
		if doctype == "User":
			target_name = doc if isinstance(doc, str) else getattr(doc, "name", caller)
			return bool(caller and caller != "Guest" and (caller == "Administrator" or caller == target_name))
		if isinstance(doc, _StandInDocument):
			return doc.has_permission(ptype, user=caller)
		return caller != "Guest"

	def _whitelist(*args, **kwargs):
		del args, kwargs
		return lambda fn: fn

	stand_in._ = _translate
	stand_in.throw = _throw
	stand_in.get_doc = _get_doc
	stand_in.delete_doc = _delete_doc
	stand_in.has_permission = _has_permission
	stand_in.whitelist = _whitelist
	stand_in.sendmail = Mock()
	stand_in.logger = lambda *args, **kwargs: Mock()
	stand_in.log_error = Mock()
	utils_mod = types.ModuleType("frappe.utils")
	utils_mod.cint = lambda raw_int: int(raw_int or 0)
	utils_mod.escape_html = lambda text: text
	utils_mod.get_url = lambda path="": f"https://cc-p325.example.test{path}"
	stand_in.__path__ = []
	stand_in.utils = utils_mod
	rate_limiter_mod = types.ModuleType("frappe.rate_limiter")
	rate_limiter_mod.rate_limit = lambda *args, **kwargs: (lambda fn: fn)
	model_mod = types.ModuleType("frappe.model")
	model_mod.__path__ = []
	document_mod = types.ModuleType("frappe.model.document")
	document_mod.Document = object
	rename_doc_mod = types.ModuleType("frappe.model.rename_doc")
	rename_doc_mod.rename_doc = Mock()
	sys.modules["frappe"] = stand_in
	sys.modules["frappe.utils"] = utils_mod
	sys.modules["frappe.rate_limiter"] = rate_limiter_mod
	sys.modules["frappe.model"] = model_mod
	sys.modules["frappe.model.document"] = document_mod
	sys.modules["frappe.model.rename_doc"] = rename_doc_mod
	if "oidc_verify" not in sys.modules and importlib.util.find_spec("oidc_verify") is None:
		oidc_stub = types.ModuleType("oidc_verify")
		oidc_stub.JwksUnavailable = Exception
		oidc_stub.TokenError = Exception
		oidc_stub.verify_access_token = Mock()
		sys.modules["oidc_verify"] = oidc_stub


if not REAL_FRAPPE and "frappe" not in sys.modules:
	_install_frappe_stand_in()

import frappe

from platform_core.identity import api as identity_api
from platform_core.identity import parental_consent, personal_data
from platform_core.identity.parental_consent import (
	AGE_CLASS_ADULT,
	AGE_CLASS_MINOR,
	CONSENT_APPROVED,
	CONSENT_NOT_REQUIRED,
	CONSENT_PENDING,
	RULES_FILE,
	ConsentAgeRulesError,
	ConsentTokenExpired,
	ConsentTokenInvalid,
	DigitalConsentAgePolicy,
	DuplicateConsentAgeKeyError,
	FrappeParentalConsentStore,
	ParentalConsentRequired,
	ParentalConsentService,
	load_rules,
	read_rules_file,
)


class _RecordingMailer:
	"""Captures outbound guardian confirmation messages without touching any mail server."""

	def __init__(self):
		self.deliveries: list[dict[str, str]] = []

	def send_verification(self, *, guardian_email: str, token: str, country: str, user: str) -> str:
		confirmation_link = (
			f"https://cc-p325.example.test/api/method/platform_core.api.privacy.confirm_parental_consent"
			f"?token={token}"
		)
		self.deliveries.append(
			{
				"guardian_email": guardian_email,
				"token": token,
				"confirmation_link": confirmation_link,
				"country": country,
				"user": user,
			}
		)
		return confirmation_link


def _token_from_link(confirmation_link: str) -> str:
	parsed = urlsplit(confirmation_link)
	tokens = parse_qs(parsed.query).get("token") or []
	if not tokens:
		raise AssertionError(f"Confirmation link carries no token: {confirmation_link}")
	return tokens[0]


class TestCCP325DigitalConsentAndGuardianApproval(unittest.TestCase):
	"""Product-level tests for CC-P325-A, CC-P325-B, CC-P325-C and birth-date minimization."""

	def setUp(self):
		self.current_time = datetime(2026, 12, 26, 15, 30, 0, tzinfo=UTC)
		self.mailer = _RecordingMailer()
		if REAL_FRAPPE:
			frappe.set_user("Administrator")
			for email in (MINOR_USER, ADULT_USER, UNMAPPED_MINOR_USER):
				if not frappe.db.exists("User", email):
					frappe.get_doc(
						{
							"doctype": "User",
							"email": email,
							"first_name": "Sample",
							"user_type": "Website User",
							"send_welcome_email": 0,
						}
					).insert()
			self._cleanup_records()
			self.addCleanup(frappe.db.rollback)
		else:
			fresh_db = _StandInDatabase()
			db_patch = patch.object(frappe, "db", fresh_db, create=True)
			db_patch.start()
			self.addCleanup(db_patch.stop)
			frappe.session.user = "Administrator"
			self.addCleanup(setattr, frappe.session, "user", "Administrator")

		self.age_policy = DigitalConsentAgePolicy(
			country_resolver=lambda user=None: None,
			rules_loader=read_rules_file,
		)
		self.store = FrappeParentalConsentStore(frappe)
		self.service = ParentalConsentService(
			age_policy=self.age_policy,
			store=self.store,
			mailer=self.mailer,
			clock=lambda: self.current_time,
		)

	def _cleanup_records(self) -> None:
		people = [MINOR_USER, ADULT_USER, UNMAPPED_MINOR_USER]
		for doctype in (STATUS_DOCTYPE, CONSENT_DOCTYPE, DOWNLOAD_DOCTYPE):
			frappe.db.delete(doctype, {"user": ("in", people)})

	def _set_session_user(self, user: str) -> None:
		if REAL_FRAPPE:
			frappe.set_user(user)
		else:
			frappe.session.user = user

	def test_cc_p325_a_underage_user_waits_for_parental_consent_and_feature_stays_closed(self):
		"""CC-P325-A: rule requires 16, user is 15 -> waits for parental consent, feature stays closed."""
		rules_with_16 = {
			"status": "example",
			"platform_default": {"minimum_age": 16},
			"countries": {"DE": {"minimum_age": 16}, "TR": {"minimum_age": 18}},
		}
		service = ParentalConsentService(
			age_policy=DigitalConsentAgePolicy(
				country_resolver=lambda user=None: "DE",
				rules_loader=lambda: rules_with_16,
			),
			store=self.store,
			mailer=self.mailer,
			clock=lambda: self.current_time,
		)

		evaluation = service.evaluate_and_record(
			user=MINOR_USER,
			age=15,
			country="DE",
			guardian_email=FAKE_GUARDIAN_EMAIL,
		)

		self.assertEqual(evaluation["age_class"], AGE_CLASS_MINOR)
		self.assertEqual(evaluation["minimum_age"], 16)
		self.assertEqual(evaluation["country"], "DE")
		self.assertEqual(evaluation["rule_source"], "country")
		self.assertEqual(evaluation["consent_status"], CONSENT_PENDING)
		self.assertTrue(evaluation["requires_parental_consent"])
		self.assertFalse(evaluation["personal_data_processing_allowed"])
		self.assertTrue(evaluation["verification_sent"])
		self.assertIsNone(evaluation["parental_consent_id"])

		# Only age_class is stored in the database; neither birth date nor numeric age (15) is stored.
		stored_status = frappe.db.get_value(
			STATUS_DOCTYPE,
			{"user": MINOR_USER},
			["age_class", "country", "rule_source", "consent_status", "pending_token_hash"],
			as_dict=True,
		)
		self.assertEqual(stored_status["age_class"], "minor")
		self.assertEqual(stored_status["consent_status"], "pending_parental_consent")
		self.assertTrue(stored_status["pending_token_hash"])
		self.assertNotEqual(stored_status["pending_token_hash"], self.mailer.deliveries[0]["token"])
		self.assertEqual(frappe.db.count(CONSENT_DOCTYPE, {"user": MINOR_USER}), 0)

		# Product call sites that process personal data remain closed until guardian confirmation arrives.
		self.assertFalse(identity_api.may_process_personal_data(MINOR_USER))
		with self.assertRaises(ParentalConsentRequired):
			identity_api.require_personal_data_consent(MINOR_USER)

		self._set_session_user(MINOR_USER)
		with self.assertRaises(ParentalConsentRequired) as caught:
			personal_data.request_download(MINOR_USER)
		self.assertEqual(caught.exception.http_status_code, 403)
		self.assertEqual(frappe.db.count(DOWNLOAD_DOCTYPE, {"user": MINOR_USER}), 0)

		# SDK / GenUI model suggestions also stay closed so no data is sent to a model without consent.
		from platform_core.sdk import DocumentSchemaService
		from platform_core.sdk.genui import generate

		sample_field = types.SimpleNamespace(
			fieldname="title",
			fieldtype="Data",
			hidden=False,
			read_only=False,
			mask=False,
		)
		field_rules = types.SimpleNamespace(
			get_meta=lambda doctype: types.SimpleNamespace(fields=[sample_field], istable=False, custom=True),
			readable=lambda meta: {"title"},
			writable=lambda meta: {"title"},
			is_personal=lambda field: False,
		)
		policy_rules = types.SimpleNamespace(
			READ_BLOCKED=frozenset(),
			WRITE_BLOCKED=frozenset(),
			ADMIN_DOCTYPES=frozenset(),
			is_closed_by_app=lambda doctype: False,
			is_framework_doctype=lambda meta: False,
			is_secret_field=lambda field: False,
		)
		sample_doc = types.SimpleNamespace(doctype="Note", name="note-1", modified="v1")
		conf_target = frappe.local.conf if REAL_FRAPPE else frappe.conf
		previous_ai_fields = conf_target.get("sdk_ai_fields")
		conf_target["sdk_ai_fields"] = {"Note": ["title"]}
		try:
			with patch.object(frappe, "has_permission", return_value=True):
				descriptors = DocumentSchemaService(field_rules, policy_rules).build(sample_doc)
				self.assertEqual(descriptors, [{"field": "title", "editable": True, "mode": "manual"}])
				model_provider = Mock()
				with patch("platform_core.sdk.genui.schema", return_value=descriptors):
					generated = generate(sample_doc, model_provider)
				model_provider.assert_not_called()
				self.assertEqual(generated[0]["mode"], "manual")
		finally:
			if previous_ai_fields is None:
				conf_target.pop("sdk_ai_fields", None)
			else:
				conf_target["sdk_ai_fields"] = previous_ai_fields

	def test_cc_p325_b_guardian_opens_confirmation_link_writes_consent_record_and_opens_feature(self):
		"""CC-P325-B: guardian opens confirmation link -> consent record is written and feature opens."""
		self.service.evaluate_and_record(
			user=MINOR_USER,
			age=15,
			country="DE",
			guardian_email=FAKE_GUARDIAN_EMAIL,
		)
		self.assertEqual(len(self.mailer.deliveries), 1)
		verification_token = _token_from_link(self.mailer.deliveries[0]["confirmation_link"])

		# Guardian opens the link as an unauthenticated guest.
		self._set_session_user("Guest")
		confirmed = self.service.confirm_consent(verification_token)

		self.assertEqual(confirmed["consent_status"], CONSENT_APPROVED)
		self.assertEqual(confirmed["age_class"], AGE_CLASS_MINOR)
		self.assertEqual(confirmed["verified_via"], "guardian_email")
		self.assertTrue(confirmed["personal_data_processing_allowed"])
		self.assertTrue(confirmed["approved_at"].endswith("Z"))

		# A separate, append-only parental consent record exists and matches the schema contract.
		consent_id = confirmed["consent_id"]
		saved_consent = self.service.consent_record(consent_id)
		schema = json.loads(parental_consent.contract_file().read_text(encoding="utf-8"))
		self.assertEqual(set(saved_consent), set(schema["properties"]))
		self.assertEqual(set(schema["required"]), set(saved_consent))
		self.assertEqual(saved_consent["user"], MINOR_USER)
		self.assertEqual(saved_consent["age_class"], "minor")
		self.assertEqual(saved_consent["country"], "DE")
		self.assertEqual(saved_consent["rule_source"], "country")
		self.assertEqual(saved_consent["guardian_email"], FAKE_GUARDIAN_EMAIL)
		self.assertEqual(saved_consent["verified_via"], "guardian_email")

		# Replaying the single-use confirmation link is refused and creates no second record.
		with self.assertRaises(ConsentTokenInvalid) as replay_error:
			self.service.confirm_consent(verification_token)
		self.assertEqual(replay_error.exception.http_status_code, 404)
		self.assertEqual(frappe.db.count(CONSENT_DOCTYPE, {"user": MINOR_USER}), 1)

		# Personal-data feature is now open from the product call site.
		self.assertTrue(identity_api.may_process_personal_data(MINOR_USER))
		identity_api.require_personal_data_consent(MINOR_USER)

		self._set_session_user(MINOR_USER)
		if REAL_FRAPPE:
			from frappe.website.doctype.personal_data_download_request.personal_data_download_request import (
				PersonalDataDownloadRequest,
			)

			with patch.object(PersonalDataDownloadRequest, "generate_file_and_send_mail", autospec=True):
				download_reply = personal_data.request_download(MINOR_USER)
		else:
			download_reply = personal_data.request_download(MINOR_USER)
		self.assertTrue(download_reply["name"])
		self.assertEqual(frappe.db.count(DOWNLOAD_DOCTYPE, {"user": MINOR_USER}), 1)

	def test_cc_p325_c_country_without_rule_uses_platform_default(self):
		"""CC-P325-C: when a country has no rule in the config file, platform_default applies."""
		default_minimum = json.loads(RULES_FILE.read_text(encoding="utf-8"))["platform_default"]["minimum_age"]
		self.assertEqual(default_minimum, 16)

		for unmapped_country in ("JP", "SE", None, "", "unknown"):
			with self.subTest(country=unmapped_country):
				resolved_rule = self.age_policy.rule_for(unmapped_country)
				self.assertEqual(resolved_rule.minimum_age, default_minimum)
				self.assertEqual(resolved_rule.source, "platform_default")

		under_default = self.service.evaluate_and_record(
			user=UNMAPPED_MINOR_USER,
			age=default_minimum - 1,
			country="JP",
			guardian_email=FAKE_GUARDIAN_EMAIL,
		)
		self.assertEqual(under_default["age_class"], AGE_CLASS_MINOR)
		self.assertEqual(under_default["minimum_age"], default_minimum)
		self.assertEqual(under_default["rule_source"], "platform_default")
		self.assertEqual(under_default["consent_status"], CONSENT_PENDING)
		self.assertFalse(identity_api.may_process_personal_data(UNMAPPED_MINOR_USER))

		at_default = self.service.evaluate_and_record(
			user=ADULT_USER,
			age=default_minimum,
			country="JP",
		)
		self.assertEqual(at_default["age_class"], AGE_CLASS_ADULT)
		self.assertEqual(at_default["minimum_age"], default_minimum)
		self.assertEqual(at_default["rule_source"], "platform_default")
		self.assertEqual(at_default["consent_status"], CONSENT_NOT_REQUIRED)
		self.assertTrue(at_default["personal_data_processing_allowed"])
		self.assertTrue(identity_api.may_process_personal_data(ADULT_USER))

	def test_birth_date_is_refused_and_only_age_class_exists_in_record_schemas(self):
		"""Date of birth is refused on input and absent from every stored DocType schema."""
		for forbidden_key in ("birth_date", "date_of_birth", "dob", "birthdate", "birth_year"):
			with self.subTest(forbidden_key=forbidden_key):
				with self.assertRaises(frappe.ValidationError) as caught:
					self.service.evaluate_and_record(
						user=MINOR_USER,
						age=15,
						country="DE",
						guardian_email=FAKE_GUARDIAN_EMAIL,
						extra_fields={forbidden_key: "2011-05-10"},
					)
				self.assertEqual(caught.exception.http_status_code, 400)
		self.assertEqual(frappe.db.count(STATUS_DOCTYPE, {"user": MINOR_USER}), 0)

		for doctype_folder in ("plt_age_consent_status", "plt_parental_consent"):
			definition_path = PACKAGE / "identity" / "doctype" / doctype_folder / f"{doctype_folder}.json"
			definition = json.loads(definition_path.read_text(encoding="utf-8"))
			field_names = {field["fieldname"] for field in definition["fields"]}
			self.assertIn("age_class", field_names)
			self.assertTrue(
				field_names.isdisjoint({"age", "birth_date", "date_of_birth", "dob", "birthdate", "birth_year"})
			)

	def test_self_guardian_email_and_malformed_guardian_email_are_refused(self):
		for bad_email in (MINOR_USER, MINOR_USER.upper(), "not-an-email", "missing-domain@", "@example.test"):
			with self.subTest(guardian_email=bad_email):
				with self.assertRaises(frappe.ValidationError) as caught:
					self.service.evaluate_and_record(
						user=MINOR_USER,
						age=15,
						country="DE",
						guardian_email=bad_email,
					)
				self.assertEqual(caught.exception.http_status_code, 400)
		self.assertEqual(self.mailer.deliveries, [])

	def test_expired_confirmation_link_is_refused_with_410_and_keeps_feature_closed(self):
		self.service.evaluate_and_record(
			user=MINOR_USER,
			age=15,
			country="DE",
			guardian_email=FAKE_GUARDIAN_EMAIL,
		)
		verification_token = _token_from_link(self.mailer.deliveries[0]["confirmation_link"])
		self.current_time = self.current_time + timedelta(days=8)

		with self.assertRaises(ConsentTokenExpired) as expired_error:
			self.service.confirm_consent(verification_token)
		self.assertEqual(expired_error.exception.http_status_code, 410)
		self.assertEqual(frappe.db.count(CONSENT_DOCTYPE, {"user": MINOR_USER}), 0)
		self.assertFalse(identity_api.may_process_personal_data(MINOR_USER))

	def test_parental_consent_record_is_append_only(self):
		self.service.evaluate_and_record(
			user=MINOR_USER,
			age=15,
			country="DE",
			guardian_email=FAKE_GUARDIAN_EMAIL,
		)
		verification_token = _token_from_link(self.mailer.deliveries[0]["confirmation_link"])
		confirmed = self.service.confirm_consent(verification_token)
		consent_id = confirmed["consent_id"]

		self._set_session_user("Administrator")
		consent_doc = frappe.get_doc(CONSENT_DOCTYPE, consent_id)
		consent_doc.guardian_email = "tampered@example.test"
		with self.assertRaises(frappe.PermissionError):
			consent_doc.save()
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc(CONSENT_DOCTYPE, consent_id)
		self.assertEqual(self.service.consent_record(consent_id)["guardian_email"], FAKE_GUARDIAN_EMAIL)

	def test_rule_file_rejects_duplicate_keys_and_invalid_shapes(self):
		shipped = read_rules_file()
		self.assertEqual(shipped["status"], "example")
		self.assertIn("TR", shipped["countries"])

		duplicate_json = """{
			"platform_default": {"minimum_age": 16},
			"countries": {
				"DE": {"minimum_age": 16},
				"DE": {"minimum_age": 13}
			}
		}"""
		with self.assertRaises(DuplicateConsentAgeKeyError):
			load_rules(duplicate_json)
		with tempfile.TemporaryDirectory() as temp_dir:
			duplicate_file = Path(temp_dir) / "digital_consent_ages.json"
			duplicate_file.write_text(duplicate_json, encoding="utf-8")
			with self.assertRaises(DuplicateConsentAgeKeyError):
				read_rules_file(duplicate_file)

		invalid_payloads = [
			{"platform_default": {"minimum_age": True}, "countries": {}},
			{"platform_default": {"minimum_age": 0}, "countries": {}},
			{"platform_default": {"minimum_age": 30}, "countries": {}},
			{"platform_default": {"minimum_age": 16}, "countries": {"de": {"minimum_age": 16}}},
			{"platform_default": {"minimum_age": 16}, "countries": {}, "unexpected": 1},
		]
		for broken in invalid_payloads:
			with self.subTest(broken=broken), self.assertRaises(ConsentAgeRulesError):
				load_rules(json.dumps(broken))


@unittest.skipUnless(REAL_FRAPPE, "Live Frappe endpoint integration runs on a Frappe site.")
class TestCCP325EndpointsOnSite(unittest.TestCase):
	"""End-to-end verification through `platform_core.api.privacy` on a real Frappe site."""

	def setUp(self):
		frappe.set_user("Administrator")
		if not frappe.db.exists("User", MINOR_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": MINOR_USER,
					"first_name": "Minor",
					"user_type": "Website User",
					"send_welcome_email": 0,
				}
			).insert()
		for doctype in (STATUS_DOCTYPE, CONSENT_DOCTYPE, DOWNLOAD_DOCTYPE):
			frappe.db.delete(doctype, {"user": MINOR_USER})
		self.addCleanup(frappe.db.rollback)

	def test_privacy_endpoints_enforce_minor_hold_and_guardian_link_confirmation(self):
		from frappe.website.doctype.personal_data_download_request.personal_data_download_request import (
			PersonalDataDownloadRequest,
		)

		from platform_core.api import privacy as privacy_api

		captured_mail: list[dict] = []

		def _capture_sendmail(**mail_kwargs):
			captured_mail.append(mail_kwargs)

		with (
			patch("platform_core.api.privacy.require_session", return_value=MINOR_USER),
			patch.object(frappe, "sendmail", side_effect=_capture_sendmail),
		):
			frappe.set_user(MINOR_USER)
			frappe.local.form_dict = frappe._dict(
				{"age": 15, "country": "DE", "guardian_email": FAKE_GUARDIAN_EMAIL}
			)
			submitted = privacy_api.submit_age_consent(
				age=15,
				country="DE",
				guardian_email=FAKE_GUARDIAN_EMAIL,
			)
			self.assertEqual(submitted["age_class"], "minor")
			self.assertEqual(submitted["consent_status"], "pending_parental_consent")
			self.assertFalse(submitted["personal_data_processing_allowed"])
			self.assertTrue(submitted["verification_sent"])
			self.assertEqual(len(captured_mail), 1)
			self.assertEqual(captured_mail[0]["recipients"], [FAKE_GUARDIAN_EMAIL])

			frappe.local.form_dict = frappe._dict()
			current_status = privacy_api.get_parental_consent_status()
			self.assertEqual(current_status["consent_status"], "pending_parental_consent")
			self.assertFalse(current_status["personal_data_processing_allowed"])

			with self.assertRaises(ParentalConsentRequired):
				privacy_api.request_personal_data()

		match = re.search(r"token=([A-Za-z0-9_-]+)", captured_mail[0]["message"])
		self.assertIsNotNone(match)
		emailed_token = match.group(1)

		frappe.set_user("Guest")
		frappe.local.form_dict = frappe._dict({"token": emailed_token})
		confirmed = privacy_api.confirm_parental_consent(token=emailed_token)
		self.assertEqual(confirmed["consent_status"], "approved")
		self.assertTrue(confirmed["personal_data_processing_allowed"])

		with (
			patch("platform_core.api.privacy.require_session", return_value=MINOR_USER),
			patch.object(PersonalDataDownloadRequest, "generate_file_and_send_mail", autospec=True),
		):
			frappe.set_user(MINOR_USER)
			frappe.local.form_dict = frappe._dict()
			download_created = privacy_api.request_personal_data()
		self.assertTrue(download_created["name"])


class GuardianLinkCommitTest(unittest.TestCase):
	"""The guardian opens the link with GET. Frappe rolls a GET request back unless it asks for a commit."""

	def confirm(self, service):
		class Refused(Exception):
			pass

		local = types.SimpleNamespace(flags=types.SimpleNamespace(commit=None), response_headers={})
		passthrough = lambda *_args, **_kwargs: lambda function: function  # noqa: E731
		fake_frappe = types.ModuleType("frappe")
		fake_frappe._ = lambda text, **_kwargs: text
		fake_frappe.whitelist = passthrough
		fake_frappe.local = local
		fake_frappe.form_dict = {"token": "t" * 43}
		limiter = types.ModuleType("frappe.rate_limiter")
		limiter.rate_limit = passthrough
		package = types.ModuleType("platform_core")
		package.__path__ = []
		modules = {"frappe": fake_frappe, "frappe.rate_limiter": limiter, "platform_core": package}
		for name, members in {
			"identity": {"login_accounts": Mock(), "personal_data": Mock()},
			"identity.safe_errors": {"safe_errors": lambda function: function},
			"privacy": {"legal_hold": Mock(HOLD_FIELDS=())},
			"shell": {},
			"shell.http": {"no_store": Mock(), "require_session": Mock()},
		}.items():
			module = types.ModuleType(f"platform_core.{name}")
			module.__path__ = []
			module.__dict__.update(members)
			modules[module.__name__] = module
		modules["platform_core.identity"].parental_consent = Mock(
			default_parental_consent_service=Mock(return_value=service(Refused))
		)
		with patch.dict(sys.modules, modules):
			spec = importlib.util.spec_from_file_location("cc_p325_privacy_api", PACKAGE / "api" / "privacy.py")
			endpoints = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(endpoints)
			try:
				answer = endpoints.confirm_parental_consent(token="t" * 43)
			except Refused:
				answer = None
		return answer, local.flags.commit

	def test_an_approved_link_is_committed(self):
		approved = {"consent_status": "approved"}
		answer, commit = self.confirm(lambda _refused: Mock(confirm_consent=Mock(return_value=approved)))
		self.assertEqual(answer, approved)
		self.assertIs(commit, True)

	def test_a_refused_link_is_not_committed(self):
		answer, commit = self.confirm(lambda refused: Mock(confirm_consent=Mock(side_effect=refused)))
		self.assertIsNone(answer)
		self.assertIsNone(commit)


if __name__ == "__main__":
	unittest.main()
