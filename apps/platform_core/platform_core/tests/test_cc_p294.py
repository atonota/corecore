# SPDX-License-Identifier: MIT
"""CC-P294: select binding text by company country and language, and store its digest on acceptance.

Expected behaviour comes from task CC-P294 and `contracts/terms_acceptance.schema.json`:

- The country (`jurisdiction`) comes from the country on the company record. A country sent by the
  client is never trusted.
- A published terms version carries `jurisdiction`, `locale`, `document_type` and `text_sha256`.
- CC-P294-A: a user in a Turkish company accepts the Turkish text. The acceptance record keeps the
  version, the country, the shown language and the SHA-256 digest of the text.
- CC-P294-B: there is no Turkish text for `GB` and the user in a British company chooses Turkish.
  The `en-GB` text is shown and the acceptance record keeps `en-GB`.
- CC-P294-C: changing the text of a published version is refused and the old digest stays valid.
  A text tampered with behind the DocType is refused on acceptance too.

Each test opens its own isolated trial site (`cc-p294-*.localhost`) with two synthetic placeholder
texts (`TR` + `tr`, and `GB` + `en-GB`). Real legal content is written by legal counsel.
"""

import ast
import hashlib
import importlib
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
MODULE = "platform_core.identity.terms_acceptance"
VERSION_CONTROLLER = "platform_core.identity.doctype.plt_terms_version.plt_terms_version"
ACCEPTANCE_CONTROLLER = "platform_core.identity.doctype.plt_terms_acceptance.plt_terms_acceptance"
ISSUER = "http://identity.cc-p294.localhost:8660/realms/platform"
VERSION_DOCTYPE = "PLT Terms Version"
ACCEPTANCE_DOCTYPE = "PLT Terms Acceptance"
COMPANY_DOCTYPE = "Company"
COUNTRY_DOCTYPE = "Country"
LINK_DOCTYPE = "PLT Identity Link"
TERMS_ID = "terms-of-use"
TERMS_VERSION = "2026-12-26"
USER = "cc-p294.ayse@example.test"
SUBJECT = "00000000-0000-4000-8000-000000000294"
TR_TEXT = "Deneme kosul metni TR. Bu metin hukuki icerik degildir."
GB_TEXT = "Sample terms text GB. This text is not legal content."
ERROR_LOG_DOCTYPE = "Error Log"
ACCEPTANCE_KEY = ("terms_id", "terms_version", "jurisdiction", "user")
PATCH_FILE = PACKAGE / "patches" / "backfill_terms_jurisdiction.py"
CURRENT_PATH = f"/api/method/{MODULE}.current_terms"
ACCEPT_PATH = f"/api/method/{MODULE}.accept_terms"
PANEL_PATH = "/api/method/platform_core.api.shell.get_boot"


def _real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()


def sha256_hex(text: str) -> str:
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ForbiddenError(Exception):
	http_status_code = 403


class InvalidError(Exception):
	http_status_code = 417


class DuplicateError(Exception):
	http_status_code = 409


class UniqueError(InvalidError):
	"""Stand-in for frappe.UniqueValidationError raised by a composite unique key."""


class DeadlockError(Exception):
	"""Stand-in for frappe.QueryDeadlockError; the database has rolled the transaction back."""


class StandInDocument:
	def __init__(self, fields: dict | None = None):
		if fields:
			self.__dict__.update(fields)

	def get(self, key: str, default=None):
		return getattr(self, key, default)


setattr(StandInDocument, "is_new", lambda self: not bool(getattr(self, "_persisted", False)))


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _site_settings() -> types.ModuleType:
	return _module(
		"platform_core.identity.site_settings", issuer=lambda: ISSUER, brand_name=lambda: "corecore"
	)


def _load_modules():
	if REAL_FRAPPE:
		return (
			importlib.import_module(MODULE),
			importlib.import_module(VERSION_CONTROLLER),
			importlib.import_module(ACCEPTANCE_CONTROLLER),
		)
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))

	def whitelist(*_args, **_kwargs):
		return lambda function: function

	frappe_module = _module(
		"frappe",
		whitelist=whitelist,
		_=lambda text, context=None: text,
		PermissionError=ForbiddenError,
		ValidationError=InvalidError,
		DuplicateEntryError=DuplicateError,
		AuthenticationError=type("AuthenticationError", (Exception,), {"http_status_code": 401}),
		DoesNotExistError=type("DoesNotExistError", (Exception,), {"http_status_code": 404}),
	)
	model_module = _module("frappe.model")
	document_module = _module("frappe.model.document", Document=StandInDocument)
	stand_ins = {
		"frappe": frappe_module,
		"frappe.model": model_module,
		"frappe.model.document": document_module,
		"platform_core.identity.site_settings": _site_settings(),
	}
	with patch.dict(sys.modules, stand_ins):
		for target in (
			MODULE,
			VERSION_CONTROLLER,
			ACCEPTANCE_CONTROLLER,
			"platform_core.identity.exceptions",
		):
			sys.modules.pop(target, None)
		return (
			importlib.import_module(MODULE),
			importlib.import_module(VERSION_CONTROLLER),
			importlib.import_module(ACCEPTANCE_CONTROLLER),
		)


terms_acceptance, version_controller, acceptance_controller = _load_modules()


def _hooks() -> dict:
	tree = ast.parse((PACKAGE / "hooks.py").read_text(encoding="utf-8"))
	values = {}
	for node in tree.body:
		if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
			try:
				values[node.targets[0].id] = ast.literal_eval(node.value)
			except ValueError:
				continue
	return values


HOOKS = _hooks()


class Row(dict):
	__getattr__ = dict.get


class TrialDoc(Row):
	def _validate(self) -> None:
		if self["doctype"] == VERSION_DOCTYPE:
			version_controller.PLTTermsVersion.validate(self)
		elif self["doctype"] == ACCEPTANCE_DOCTYPE:
			acceptance_controller.PLTTermsAcceptance.validate(self)

	def insert(self, ignore_permissions: bool = False):
		self._validate()
		rows = self.site.tables[self["doctype"]]
		if self["doctype"] == ACCEPTANCE_DOCTYPE and any(
			all(row.get(key) == self.get(key) for key in ACCEPTANCE_KEY) for row in rows
		):
			# The database unique key from on_doctype_update.
			raise UniqueError("unique_terms_acceptance")
		self["name"] = f"doc-{self['doctype'].lower().replace(' ', '-')}-{len(rows) + 1:04d}"
		self["_persisted"] = True
		stored = Row(self, creation=len(rows))
		stored.pop("site", None)
		rows.append(stored)
		return self

	def save(self, ignore_permissions: bool = False):
		self._validate()
		for row in self.site.tables[self["doctype"]]:
			if row["name"] == self["name"]:
				row.update({key: val for key, val in self.items() if key != "site"})
				return self
		raise LookupError(self["name"])


setattr(TrialDoc, "is_new", lambda self: not bool(self.get("_persisted")))


class TrialSite:
	"""Isolated cc-p294 trial site with its own Company, Country, Terms and Session tables."""

	def __init__(self, site_name: str, company_country: str | None = "Türkiye"):
		self.site = site_name
		self.tables = {
			VERSION_DOCTYPE: [],
			ACCEPTANCE_DOCTYPE: [],
			LINK_DOCTYPE: [],
			COMPANY_DOCTYPE: [],
			ERROR_LOG_DOCTYPE: [],
			COUNTRY_DOCTYPE: [
				Row(name="Türkiye", code="tr"),
				Row(name="United Kingdom", code="gb"),
				Row(name="Germany", code="de"),
			],
		}
		self.defaults: dict[tuple[str, str], str] = {}
		self.unique_keys: list[tuple] = []
		# Rows another connection committed after this connection's snapshot are not seen yet.
		self.snapshot: dict[str, list] | None = None
		self.rollbacks = 0
		self.deferred_logs: list[Row] = []
		self.cache: dict[str, object] = {}
		if company_country is not None:
			self.set_company("CC P294 Trial Company", company_country)
		self.frappe = SimpleNamespace(
			local=SimpleNamespace(site=site_name, request=None, form_dict={}, response_headers={}, lang="en-GB"),
			session=SimpleNamespace(user="Guest", data={}),
			PermissionError=ForbiddenError,
			ValidationError=InvalidError,
			DuplicateEntryError=DuplicateError,
			UniqueValidationError=UniqueError,
			QueryDeadlockError=DeadlockError,
			DoesNotExistError=LookupError,
			log_error=self._log_error,
			clear_messages=lambda: None,
			defaults=SimpleNamespace(get_user_default=self._get_user_default),
			throw=self._throw,
			get_all=self._get_all,
			get_doc=self._get_doc,
			delete_doc=self._delete_doc,
			cache=SimpleNamespace(get_value=self.cache.get, set_value=self.cache.__setitem__),
			db=SimpleNamespace(
				rollback=self._rollback,
				get_value=self._get_value,
				set_value=self._set_value,
				exists=self._exists,
				count=self._count,
				get_default=self._get_default,
				get_single_value=lambda *_args, **_kwargs: None,
				add_unique=lambda doctype, fields, constraint_name=None: self.unique_keys.append(
					(doctype, tuple(fields), constraint_name)
				),
			),
		)

	def set_company(self, company_name: str, country_name: str) -> None:
		self.tables[COMPANY_DOCTYPE].append(Row(name=company_name, company_name=company_name, country=country_name))
		self.defaults[(COMPANY_DOCTYPE, "__default")] = company_name

	def publish_sample_pair(self, terms_id: str = TERMS_ID, version: str = TERMS_VERSION) -> None:
		terms_acceptance.publish_version(
			terms_id,
			version,
			jurisdiction="TR",
			locale="tr",
			document_type="terms_of_use",
			text=TR_TEXT,
		)
		terms_acceptance.publish_version(
			terms_id,
			version,
			jurisdiction="GB",
			locale="en-GB",
			document_type="terms_of_use",
			text=GB_TEXT,
		)

	def link(self, user: str, subject: str) -> None:
		self.tables[LINK_DOCTYPE].append(Row(user=user, subject=subject, issuer=ISSUER))

	def sign_in(self, user: str, subject: str | None) -> None:
		session_claims = {"keycloak_iss": ISSUER, "keycloak_sub": subject} if subject else {}
		self.frappe.session = SimpleNamespace(user=user, data=session_claims)

	def request(self, path: str, http_method: str = "GET", **parameters) -> tuple[int, object]:
		"""Run a request like Frappe: before_request gate first, then whitelisted RPC method."""
		self.frappe.local.request = SimpleNamespace(path=path, method=http_method)
		self.frappe.local.form_dict = dict(parameters)
		self.frappe.local.response_headers = {}
		try:
			for hook in HOOKS["before_request"]:
				module_name, _dot, fn_name = hook.rpartition(".")
				if module_name == MODULE:
					getattr(terms_acceptance, fn_name)()
			if path.startswith(f"/api/method/{MODULE}."):
				fn = getattr(terms_acceptance, path.rpartition(".")[2])
				allowed = set(fn.__code__.co_varnames[: fn.__code__.co_argcount])
				filtered = {key: val for key, val in parameters.items() if key in allowed}
				response_body = fn(**filtered)
			else:
				response_body = {"ok": True}
		except Exception as error:
			self._rollback()
			return getattr(error, "http_status_code", 500), str(error)
		if http_method == "GET":
			self._rollback()
		return 200, response_body

	def _log_error(self, title=None, message=None, defer_insert=False, **_kwargs):
		# A deferred log is written outside the request transaction, so a rollback keeps it.
		target = self.deferred_logs if defer_insert else self.tables[ERROR_LOG_DOCTYPE]
		target.append(Row(name=f"log-{len(target) + 1}", method=title, error=message))

	def _rollback(self) -> None:
		# Frappe rolls back a GET request and an error response; logs written inside it are lost.
		self.rollbacks += 1
		self.snapshot = None
		self.tables[ERROR_LOG_DOCTYPE] = []

	@staticmethod
	def _throw(message, exception=InvalidError):
		raise exception(message)

	def _get_user_default(self, key: str, user: str | None = None):
		return self.defaults.get((key, user or ""))

	def _get_default(self, key: str, parent: str = "__default"):
		return self.defaults.get((key, parent))

	@staticmethod
	def _matches(row: dict, filters) -> bool:
		for field, wanted in (filters or {}).items():
			if isinstance(wanted, tuple) and wanted[0] == "in":
				if row.get(field) not in wanted[1]:
					return False
			elif isinstance(wanted, tuple) and wanted[0] == "is":
				if bool(row.get(field)) != (wanted[1] == "set"):
					return False
			elif row.get(field) != wanted:
				return False
		return True

	def _rows(self, doctype: str, filters=None) -> list[Row]:
		if doctype == "DocType":
			name = filters.get("name") if isinstance(filters, dict) else filters
			return [Row(name=name)] if name in self.tables else []
		if isinstance(filters, str):
			filters = {"name": filters}
		visible = (self.snapshot or {}).get(doctype, self.tables.get(doctype, []))
		return [row for row in visible if self._matches(row, filters)]

	def _get_all(self, doctype, filters=None, fields=None, pluck=None, order_by=None, limit=None, **_kwargs):
		rows = list(self._rows(doctype, filters))
		if order_by == "creation desc":
			rows.sort(key=lambda row: row.get("creation", 0), reverse=True)
		elif order_by == "creation asc":
			rows.sort(key=lambda row: row.get("creation", 0))
		if limit:
			rows = rows[:limit]
		if pluck:
			values = [row.get(pluck) for row in rows]
			return list(dict.fromkeys(values)) if _kwargs.get("distinct") else values
		if fields:
			return [Row({field: row.get(field) for field in fields}) for row in rows]
		return [Row(row) for row in rows]

	def _get_value(self, doctype, filters, fieldname="name", as_dict=False, for_update=False, **_kwargs):
		# A locking read sees the latest committed rows, not the snapshot.
		snapshot, self.snapshot = self.snapshot, (None if for_update else self.snapshot)
		try:
			rows = self._rows(doctype, filters)
		finally:
			self.snapshot = snapshot
		if not rows:
			return None
		if as_dict:
			keys = [fieldname] if isinstance(fieldname, str) else list(fieldname)
			return Row({key: rows[0].get(key) for key in keys})
		return rows[0].get(fieldname)

	def _set_value(self, doctype, name, fieldname, new_value=None, **_kwargs):
		for row in self._rows(doctype, name):
			if isinstance(fieldname, dict):
				row.update(fieldname)
			else:
				row[fieldname] = new_value

	def _exists(self, doctype, filters=None):
		rows = self._rows(doctype, filters)
		return rows[0]["name"] if rows else None

	def _count(self, doctype, filters=None) -> int:
		return len(self._rows(doctype, filters))

	def _get_doc(self, doctype_or_values, name=None):
		if isinstance(doctype_or_values, dict):
			doc = TrialDoc(doctype_or_values)
			doc.site = self
			return doc
		doc = TrialDoc(self._rows(doctype_or_values, name)[0])
		doc.site = self
		return doc

	def _delete_doc(self, doctype: str, name: str):
		if doctype == VERSION_DOCTYPE:
			version_controller.PLTTermsVersion.on_trash(self._get_doc(doctype, name))
		elif doctype == ACCEPTANCE_DOCTYPE:
			acceptance_controller.PLTTermsAcceptance.on_trash(self._get_doc(doctype, name))
		self.tables[doctype] = [row for row in self.tables[doctype] if row["name"] != name]

	def bind(self) -> list:
		return [
			patch.object(terms_acceptance, "frappe", self.frappe),
			patch.object(terms_acceptance, "_", lambda text, context=None: text),
			patch.object(terms_acceptance, "site_settings", _site_settings()),
			patch.object(version_controller, "frappe", self.frappe),
			patch.object(version_controller, "_", lambda text, context=None: text),
			patch.object(acceptance_controller, "frappe", self.frappe),
			patch.object(acceptance_controller, "_", lambda text, context=None: text),
		]


class TestCCP294(unittest.TestCase):
	def open_site(self, site_name: str, company_country: str | None = "Türkiye") -> TrialSite:
		site = TrialSite(site_name, company_country=company_country)
		for patcher in site.bind():
			patcher.start()
			self.addCleanup(patcher.stop)
		site.link(USER, SUBJECT)
		site.sign_in(USER, SUBJECT)
		return site

	def test_a_turkish_user_accepts_turkish_text_and_record_keeps_digest(self):
		"""CC-P294-A: user in a TR company accepts Turkish text; record keeps version, locale and SHA-256."""
		site = self.open_site("cc-p294-tr.localhost", company_country="Türkiye")
		site.publish_sample_pair()

		self.assertEqual(site.request(PANEL_PATH)[0], 403)
		status, shown = site.request(CURRENT_PATH, "GET", locale="tr")
		self.assertEqual(status, 200)
		self.assertEqual(shown["jurisdiction"], "TR")
		self.assertEqual(shown["locale"], "tr")
		self.assertEqual(shown["document_type"], "terms_of_use")
		self.assertEqual(shown["text"], TR_TEXT)
		self.assertEqual(shown["text_sha256"], sha256_hex(TR_TEXT))

		status, accepted = site.request(
			ACCEPT_PATH, "POST", terms_version=shown["terms_version"], shown_locale=shown["locale"]
		)
		self.assertEqual(status, 200)
		self.assertEqual(accepted["terms_version"], TERMS_VERSION)
		self.assertEqual(accepted["jurisdiction"], "TR")
		self.assertEqual(accepted["shown_locale"], "tr")
		self.assertEqual(accepted["text_sha256"], sha256_hex(TR_TEXT))
		self.assertTrue(accepted["accepted"])
		self.assertFalse(accepted["required"])

		saved = terms_acceptance.record(accepted["acceptance_id"])
		self.assertEqual(saved["terms_version"], TERMS_VERSION)
		self.assertEqual(saved["jurisdiction"], "TR")
		self.assertEqual(saved["shown_locale"], "tr")
		self.assertEqual(saved["text_sha256"], sha256_hex(TR_TEXT))
		self.assertEqual(site.request(PANEL_PATH)[0], 200)

	def test_b_missing_turkish_text_in_gb_falls_back_to_en_gb(self):
		"""CC-P294-B: GB has no Turkish text; choosing Turkish shows en-GB and records en-GB."""
		site = self.open_site("cc-p294-gb.localhost", company_country="United Kingdom")
		site.publish_sample_pair()

		status, shown = site.request(CURRENT_PATH, "GET", locale="tr")
		self.assertEqual(status, 200)
		self.assertEqual(shown["jurisdiction"], "GB")
		self.assertEqual(shown["locale"], "en-GB")
		self.assertEqual(shown["text"], GB_TEXT)
		self.assertEqual(shown["text_sha256"], sha256_hex(GB_TEXT))

		# Claiming a Turkish text that GB never published is refused before acceptance.
		refused_status, _msg = site.request(
			ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="tr"
		)
		self.assertEqual(refused_status, 422)
		self.assertEqual(site.tables[ACCEPTANCE_DOCTYPE], [])

		status, accepted = site.request(
			ACCEPT_PATH, "POST", terms_version=shown["terms_version"], shown_locale=shown["locale"]
		)
		self.assertEqual(status, 200)
		saved = terms_acceptance.record(accepted["acceptance_id"])
		self.assertEqual(saved["jurisdiction"], "GB")
		self.assertEqual(saved["shown_locale"], "en-GB")
		self.assertEqual(saved["text_sha256"], sha256_hex(GB_TEXT))

	def test_country_with_only_turkish_text_does_not_lock_english_user(self):
		"""Review 3 (1): without the chosen language, its base language or en-GB, any text of the country is shown."""
		site = self.open_site("cc-p294-tr-only.localhost", company_country="Türkiye")
		terms_acceptance.publish_version(
			TERMS_ID, TERMS_VERSION, jurisdiction="TR", locale="tr", document_type="terms_of_use", text=TR_TEXT
		)
		self.assertEqual(site.request(PANEL_PATH)[0], 403)

		status, shown = site.request(CURRENT_PATH, "GET", locale="en-GB")
		self.assertEqual(status, 200)
		self.assertEqual((shown["jurisdiction"], shown["locale"], shown["text"]), ("TR", "tr", TR_TEXT))

		status, accepted = site.request(
			ACCEPT_PATH, "POST", terms_version=shown["terms_version"], shown_locale=shown["locale"]
		)
		self.assertEqual(status, 200)
		saved = terms_acceptance.record(accepted["acceptance_id"])
		self.assertEqual((saved["shown_locale"], saved["text_sha256"]), ("tr", sha256_hex(TR_TEXT)))
		self.assertEqual(site.request(PANEL_PATH)[0], 200)

	def test_country_comes_from_company_record_not_from_client(self):
		"""Country comes from the company record; any client jurisdiction/country is ignored."""
		site = self.open_site("cc-p294-company-country.localhost", company_country="United Kingdom")
		site.publish_sample_pair()

		status, shown = site.request(CURRENT_PATH, "GET", locale="tr", jurisdiction="TR", country="TR")
		self.assertEqual(status, 200)
		self.assertEqual(shown["jurisdiction"], "GB")
		self.assertEqual(shown["locale"], "en-GB")

		refused_status, _msg = site.request(
			ACCEPT_PATH,
			"POST",
			terms_version=TERMS_VERSION,
			shown_locale="tr",
			jurisdiction="TR",
			country="TR",
		)
		self.assertEqual(refused_status, 422)
		self.assertEqual(site.tables[ACCEPTANCE_DOCTYPE], [])

		without_company = self.open_site("cc-p294-no-company.localhost", company_country=None)
		without_company.publish_sample_pair()
		self.assertEqual(without_company.request(CURRENT_PATH, "GET", locale="tr")[0], 422)
		self.assertEqual(
			without_company.request(ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="tr")[0],
			422,
		)

	def test_c_changing_published_text_is_refused_and_old_digest_stays(self):
		"""CC-P294-C: changing a published version's text is refused and the old digest stays valid."""
		site = self.open_site("cc-p294-c1.localhost", company_country="Türkiye")
		site.publish_sample_pair()

		status, before = site.request(ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="tr")
		self.assertEqual(status, 200)
		version_name = site.frappe.db.get_value(
			VERSION_DOCTYPE, {"terms_id": TERMS_ID, "jurisdiction": "TR", "locale": "tr"}
		)
		doc = site.frappe.get_doc(VERSION_DOCTYPE, version_name)
		doc.text = "Changed text."
		with self.assertRaises(ForbiddenError):
			doc.save()
		with self.assertRaises(ForbiddenError):
			site.frappe.delete_doc(VERSION_DOCTYPE, version_name)
		with self.assertRaises(terms_acceptance.TermsAcceptanceRefused):
			terms_acceptance.publish_version(
				TERMS_ID,
				TERMS_VERSION,
				jurisdiction="TR",
				locale="tr",
				document_type="terms_of_use",
				text="Changed text.",
			)

		self.assertEqual(
			site.frappe.db.get_value(VERSION_DOCTYPE, version_name, "text_sha256"),
			sha256_hex(TR_TEXT),
		)
		self.assertEqual(site.request(CURRENT_PATH, "GET", locale="tr")[1]["text_sha256"], sha256_hex(TR_TEXT))
		self.assertEqual(terms_acceptance.record(before["acceptance_id"])["text_sha256"], sha256_hex(TR_TEXT))

	def test_c_text_changed_behind_the_doctype_is_not_accepted(self):
		"""CC-P294-C: a stored text tampered with behind the DocType is refused on acceptance."""
		site = self.open_site("cc-p294-c2.localhost", company_country="Türkiye")
		site.publish_sample_pair()
		version_name = site.frappe.db.get_value(
			VERSION_DOCTYPE, {"terms_id": TERMS_ID, "jurisdiction": "TR", "locale": "tr"}
		)
		site.frappe.db.set_value(VERSION_DOCTYPE, version_name, "text", "Tampered text.")

		status, _msg = site.request(ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="tr")
		self.assertEqual(status, 422)
		self.assertEqual(site.tables[ACCEPTANCE_DOCTYPE], [])

	def test_guest_and_unlinked_session_are_refused(self):
		site = self.open_site("cc-p294-auth.localhost", company_country="Türkiye")
		site.publish_sample_pair()
		site.sign_in("Guest", None)
		self.assertEqual(site.request(CURRENT_PATH, "GET", locale="tr")[0], 403)
		self.assertEqual(
			site.request(ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="tr")[0],
			403,
		)
		site.sign_in(USER, None)
		self.assertEqual(
			site.request(ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="tr")[0],
			403,
		)
		self.assertEqual(site.tables[ACCEPTANCE_DOCTYPE], [])

	def test_document_types_and_invalid_inputs(self):
		site = self.open_site("cc-p294-types.localhost", company_country="Germany")
		for doc_type in (
			"terms_of_use",
			"data_processing_agreement",
			"imprint",
			"accessibility_statement",
		):
			published = terms_acceptance.publish_version(
				f"sample-{doc_type}",
				TERMS_VERSION,
				jurisdiction="TR",
				locale="tr",
				document_type=doc_type,
				text=f"Sample {doc_type} text.",
			)
			self.assertEqual(published.get("document_type"), doc_type)
		with self.assertRaises(terms_acceptance.TermsAcceptanceRefused):
			terms_acceptance.publish_version(
				TERMS_ID, "x", jurisdiction="TR", locale="tr", document_type="cookie_banner", text="x"
			)
		with self.assertRaises(terms_acceptance.TermsAcceptanceRefused):
			terms_acceptance.publish_version(
				TERMS_ID, "x", jurisdiction="tr", locale="tr", document_type="imprint", text="x"
			)
		# Germany has no published terms on this site.
		site.publish_sample_pair()
		self.assertEqual(site.request(CURRENT_PATH, "GET", locale="tr")[0], 422)

	def test_gate_without_company_country_stays_open_and_logs_once(self):
		"""Review 1: no company country means no text lookup, required=false and one operator log."""
		site = self.open_site("cc-p294-no-country.localhost", company_country=None)
		site.publish_sample_pair()

		self.assertEqual(site.request(PANEL_PATH)[0], 200)
		self.assertEqual(site.request(PANEL_PATH)[0], 200)
		state = terms_acceptance._status(USER)
		self.assertIsNone(state["terms_version"])
		self.assertFalse(state["required"])
		# GET and error responses roll back; the log is deferred and the cache key writes it once.
		self.assertEqual(site.request(CURRENT_PATH, "GET", locale="tr")[0], 422)
		self.assertGreaterEqual(site.rollbacks, 3)
		logs = site.deferred_logs
		self.assertEqual(len(logs), 1)
		self.assertEqual(logs[0]["method"], terms_acceptance.MISSING_COUNTRY_TITLE)
		self.assertTrue(site.cache.get(terms_acceptance.MISSING_COUNTRY_CACHE_KEY))

	def test_country_reader_reads_every_company_and_permission(self):
		"""Review 4: a sixth company in another country makes the country unknown, not the first one's."""
		site = self.open_site("cc-p294-six-companies.localhost", company_country=None)
		for index in range(5):
			site.tables[COMPANY_DOCTYPE].append(Row(name=f"TR {index}", country="Türkiye", creation=index))
		site.tables[COMPANY_DOCTYPE].append(Row(name="GB 5", country="United Kingdom", creation=5))
		self.assertIsNone(terms_acceptance.company_country(USER))

		site.tables["User Permission"] = [
			Row(user=USER, allow=COMPANY_DOCTYPE, for_value=row["name"], is_default=0)
			for row in site.tables[COMPANY_DOCTYPE]
		]
		self.assertIsNone(terms_acceptance.company_country(USER))
		site.tables["User Permission"].pop()
		self.assertEqual(terms_acceptance.company_country(USER), "TR")

	def test_parallel_acceptance_in_two_languages_returns_one_record(self):
		"""Review 3: a second parallel acceptance in another language returns the first record."""
		site = self.open_site("cc-p294-race.localhost", company_country="Türkiye")
		site.publish_sample_pair()
		terms_acceptance.publish_version(
			TERMS_ID, TERMS_VERSION, jurisdiction="TR", locale="en-GB", document_type="terms_of_use", text=GB_TEXT
		)
		acceptance_controller.on_doctype_update()
		self.assertIn((ACCEPTANCE_DOCTYPE, ACCEPTANCE_KEY, "unique_terms_acceptance"), site.unique_keys)

		status, first = site.request(ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="tr")
		self.assertEqual(status, 200)
		real_get_value = site.frappe.db.get_value
		missed = []

		def stale_read(doctype, filters, *args, **kwargs):
			# The parallel request read before the first one committed and saw no acceptance.
			if doctype == ACCEPTANCE_DOCTYPE and not missed and not kwargs.get("for_update"):
				missed.append(filters)
				return None
			return real_get_value(doctype, filters, *args, **kwargs)

		with patch.object(site.frappe.db, "get_value", stale_read):
			status, second = site.request(ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="en-GB")
		self.assertTrue(missed)
		self.assertEqual(status, 200)
		self.assertEqual(second["acceptance_id"], first["acceptance_id"])
		self.assertEqual(second["shown_locale"], "tr")
		self.assertEqual(len(site.tables[ACCEPTANCE_DOCTYPE]), 1)

	def test_second_connection_gets_existing_record_after_duplicate_or_deadlock(self):
		"""Review 1: two connections accept at once; the second rolls back and reads the first record."""
		for failure in ("duplicate", "deadlock"):
			with self.subTest(failure=failure):
				site = self.open_site(f"cc-p294-two-connections-{failure}.localhost", company_country="Türkiye")
				site.publish_sample_pair()
				# Connection two opens its transaction before connection one commits its acceptance.
				snapshot_of_two = {ACCEPTANCE_DOCTYPE: list(site.tables[ACCEPTANCE_DOCTYPE])}
				status, first = site.request(ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="tr")
				self.assertEqual(status, 200)
				site.snapshot = snapshot_of_two
				self.assertIsNone(site.frappe.db.get_value(ACCEPTANCE_DOCTYPE, {"user": SUBJECT}))
				real_insert = TrialDoc.insert

				def insert(doc, ignore_permissions=False):
					if failure == "deadlock" and doc["doctype"] == ACCEPTANCE_DOCTYPE:
						raise DeadlockError("Deadlock found when trying to get lock")
					return real_insert(doc, ignore_permissions)

				with patch.object(TrialDoc, "insert", insert):
					status, second = site.request(ACCEPT_PATH, "POST", terms_version=TERMS_VERSION, shown_locale="tr")
				self.assertEqual(status, 200, second)
				self.assertEqual(site.rollbacks, 1)
				self.assertEqual(second["acceptance_id"], first["acceptance_id"])
				self.assertEqual(len(site.tables[ACCEPTANCE_DOCTYPE]), 1)

	def _run_backfill_patch(self, site: TrialSite):
		spec = importlib.util.spec_from_file_location("cc_p294_backfill_patch", PATCH_FILE)
		module = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, {MODULE: terms_acceptance}):
			spec.loader.exec_module(module)
		with patch("builtins.print") as printed:
			backfill_counts = module.execute()
		return backfill_counts, " ".join(str(call.args[0]) for call in printed.call_args_list)

	def test_backfill_patch_sets_country_without_inventing_digest(self):
		"""Review 2: old records get the company country, no digest is made up and no user is held."""
		self.assertIn(
			"platform_core.patches.backfill_terms_jurisdiction",
			(PACKAGE / "patches.txt").read_text(encoding="utf-8").split(),
		)
		site = self.open_site("cc-p294-legacy.localhost", company_country="Türkiye")
		site.tables[VERSION_DOCTYPE].append(
			Row(name="legacy-version", terms_id=TERMS_ID, terms_version="2026-11-27", creation=0)
		)
		site.tables[ACCEPTANCE_DOCTYPE].append(
			Row(name="legacy-acceptance", terms_id=TERMS_ID, terms_version="2026-11-27", user=SUBJECT, shown_locale="tr")
		)

		counts, message = self._run_backfill_patch(site)
		self.assertEqual(counts, {"versions": 1, "acceptances": 1, "duplicates": 0, "skipped": 0, "without_digest": 1})
		self.assertIn("1 terms versions", message)
		self.assertIn("1 acceptances", message)
		self.assertEqual(site.tables[VERSION_DOCTYPE][0]["jurisdiction"], "TR")
		self.assertEqual(site.tables[ACCEPTANCE_DOCTYPE][0]["jurisdiction"], "TR")
		self.assertIsNone(site.tables[VERSION_DOCTYPE][0].get("text_sha256"))
		self.assertIsNone(site.tables[ACCEPTANCE_DOCTYPE][0].get("text_sha256"))
		# A version without a published digest cannot be accepted, so it does not hold anyone.
		site.link("cc-p294.new@example.test", "00000000-0000-4000-8000-000000000295")
		site.sign_in("cc-p294.new@example.test", "00000000-0000-4000-8000-000000000295")
		self.assertEqual(site.request(PANEL_PATH)[0], 200)
		self.assertEqual(
			self._run_backfill_patch(site)[0],
			{"versions": 0, "acceptances": 0, "duplicates": 0, "skipped": 0, "without_digest": 1},
		)

		unknown = self.open_site("cc-p294-legacy-unknown.localhost", company_country=None)
		unknown.tables[VERSION_DOCTYPE].append(Row(name="legacy", terms_id=TERMS_ID, terms_version="1"))
		counts, message = self._run_backfill_patch(unknown)
		self.assertEqual(counts, {"versions": 0, "acceptances": 0, "duplicates": 0, "skipped": 1, "without_digest": 1})
		self.assertIn("not configured", message)
		self.assertIn("Skipped 1 records", message)
		self.assertIn(f"execute {MODULE}.backfill_jurisdiction", message)
		self.assertIsNone(unknown.tables[VERSION_DOCTYPE][0].get("jurisdiction"))
		self.assertEqual(len(unknown.deferred_logs), 1)
		# Review 3 (2): the skipped count goes to the Error Log too, not only to the output.
		skipped_logs = [log for log in unknown.tables[ERROR_LOG_DOCTYPE] if log["method"] == terms_acceptance.BACKFILL_SKIPPED_TITLE]
		self.assertEqual(len(skipped_logs), 1)
		self.assertIn("Skipped 1 records", skipped_logs[0]["error"])
		self.assertIn("1 records wait for a company country", skipped_logs[0]["error"])

	def test_backfill_leaves_later_duplicate_acceptances_without_country(self):
		"""Review 2 and 4: two old acceptances of one user do not break the unique key; skips are counted."""
		site = self.open_site("cc-p294-legacy-duplicates.localhost", company_country="Türkiye")
		for index, locale in enumerate(("tr", "en-GB", "tr")):
			site.tables[ACCEPTANCE_DOCTYPE].append(
				Row(name=f"legacy-{index}", terms_id=TERMS_ID, terms_version="1", user=SUBJECT, shown_locale=locale, creation=index)
			)
		site.tables[ACCEPTANCE_DOCTYPE].append(
			Row(name="legacy-other", terms_id=TERMS_ID, terms_version="1", user="other-subject", creation=3)
		)
		real_set_value = site.frappe.db.set_value

		def set_value(doctype, name, fieldname, new_value=None, **kwargs):
			# The unique key from on_doctype_update stops migrate on a second identical acceptance.
			if doctype == ACCEPTANCE_DOCTYPE:
				row = site._rows(doctype, name)[0]
				if any(
					other is not row and all(other.get(key) == (new_value if key == fieldname else row.get(key)) for key in ACCEPTANCE_KEY)
					for other in site.tables[doctype]
				):
					raise UniqueError("unique_terms_acceptance")
			return real_set_value(doctype, name, fieldname, new_value, **kwargs)

		with patch.object(site.frappe.db, "set_value", set_value):
			counts, message = self._run_backfill_patch(site)
		self.assertEqual(counts, {"versions": 0, "acceptances": 2, "duplicates": 2, "skipped": 2, "without_digest": 0})
		self.assertEqual([row.get("jurisdiction") for row in site.tables[ACCEPTANCE_DOCTYPE]], ["TR", None, None, "TR"])
		self.assertIn("Skipped 2 records", message)
		self.assertIn("2 later duplicate acceptances", message)
		logs = site.tables[ERROR_LOG_DOCTYPE]
		self.assertEqual([log["method"] for log in logs], [terms_acceptance.BACKFILL_SKIPPED_TITLE])

	def test_contract_and_doctypes_list_new_fields_with_descriptions(self):
		schema = json.loads(terms_acceptance.contract_file().read_text(encoding="utf-8"))
		version_schema = schema["$defs"]["terms_version"]
		for field in ("jurisdiction", "locale", "document_type", "text_sha256"):
			self.assertIn(field, version_schema["required"])
			self.assertTrue(version_schema["properties"][field]["description"])
		self.assertEqual(
			set(version_schema["properties"]["document_type"]["enum"]),
			{"terms_of_use", "data_processing_agreement", "imprint", "accessibility_statement"},
		)
		for field in ("jurisdiction", "text_sha256"):
			self.assertIn(field, schema["required"])
			self.assertTrue(schema["properties"][field]["description"])
		for folder in ("plt_terms_version", "plt_terms_acceptance"):
			doctype_path = PACKAGE / "identity" / "doctype" / folder / f"{folder}.json"
			meta = json.loads(doctype_path.read_text(encoding="utf-8"))
			for field in meta["fields"]:
				self.assertTrue(field.get("description"), f"{meta['name']}.{field['fieldname']}")


if REAL_FRAPPE:
	import frappe
	from frappe.tests import IntegrationTestCase

	BENCH_TERMS = "test-cc-p294-bench-terms"
	TR_COMPANY = "CC P294 TR Test Company"
	GB_COMPANY = "CC P294 GB Test Company"

	def _ensure_bench_company(name: str, abbr: str, country_name: str, currency: str) -> None:
		if not frappe.db.exists(COMPANY_DOCTYPE, name):
			company = frappe.get_doc(
				doctype=COMPANY_DOCTYPE,
				company_name=name,
				abbr=abbr,
				default_currency=currency,
				country=country_name,
			)
			company.name = name
			company.db_insert()

	class TestCCP294Bench(IntegrationTestCase):
		def setUp(self):
			super().setUp()
			frappe.set_user("Administrator")
			self._old_default = frappe.db.get_default(COMPANY_DOCTYPE)
			self.addCleanup(frappe.db.set_default, COMPANY_DOCTYPE, self._old_default)
			frappe.db.delete(ACCEPTANCE_DOCTYPE, {"terms_id": BENCH_TERMS})
			frappe.db.delete(VERSION_DOCTYPE, {"terms_id": BENCH_TERMS})
			self.addCleanup(frappe.db.delete, ACCEPTANCE_DOCTYPE, {"terms_id": BENCH_TERMS})
			self.addCleanup(frappe.db.delete, VERSION_DOCTYPE, {"terms_id": BENCH_TERMS})
			_ensure_bench_company(TR_COMPANY, "P94T", "Türkiye", "TRY")
			_ensure_bench_company(GB_COMPANY, "P94G", "United Kingdom", "GBP")
			self.addCleanup(frappe.db.delete, COMPANY_DOCTYPE, {"name": ("in", [TR_COMPANY, GB_COMPANY])})
			terms_acceptance.publish_version(
				BENCH_TERMS,
				TERMS_VERSION,
				jurisdiction="TR",
				locale="tr",
				document_type="terms_of_use",
				text=TR_TEXT,
			)
			terms_acceptance.publish_version(
				BENCH_TERMS,
				TERMS_VERSION,
				jurisdiction="GB",
				locale="en-GB",
				document_type="terms_of_use",
				text=GB_TEXT,
			)

		def test_bench_company_country_selects_and_records_digest(self):
			frappe.db.set_default(COMPANY_DOCTYPE, TR_COMPANY)
			shown_tr = terms_acceptance.select_terms(BENCH_TERMS, "tr")
			self.assertEqual((shown_tr["jurisdiction"], shown_tr["locale"]), ("TR", "tr"))
			saved_tr = terms_acceptance.record(
				terms_acceptance.accept(BENCH_TERMS, TERMS_VERSION, shown_tr["locale"], SUBJECT).name
			)
			self.assertEqual(saved_tr["text_sha256"], sha256_hex(TR_TEXT))

			frappe.db.set_default(COMPANY_DOCTYPE, GB_COMPANY)
			shown_gb = terms_acceptance.select_terms(BENCH_TERMS, "tr")
			self.assertEqual((shown_gb["jurisdiction"], shown_gb["locale"]), ("GB", "en-GB"))
			saved_gb = terms_acceptance.record(
				terms_acceptance.accept(BENCH_TERMS, TERMS_VERSION, shown_gb["locale"], SUBJECT).name
			)
			self.assertEqual(saved_gb["shown_locale"], "en-GB")
			self.assertEqual(saved_gb["text_sha256"], sha256_hex(GB_TEXT))


if __name__ == "__main__":
	unittest.main()
