# SPDX-License-Identifier: MIT
"""CC-P323: legal hold record and the conflict rule between erasure and statutory retention.

Expected behaviour comes from task CC-P323:

- CC-P323-A: the deletion request of a person under legal hold is accepted. No data is deleted and the
  answer names the legal hold as the reason. The entry is the account deletion of the identity-sync
  service, `platform_core.identity.anonymization.anonymize_user`.
- CC-P323-B: the right to erasure meets a ten-year financial retention. The record stays and its personal
  fields are masked. The entry is `platform_core.api.privacy.erase_record`.
- CC-P323-C: a user without the legal hold manager role releases a hold. The endpoint
  `platform_core.api.privacy.release_legal_hold` answers 403.

Each test builds its own `TrialSite` with its own records, roles and session, so the samples share no
state. The retention rule stands in for the country rule of the data protection law: this task writes no
retention period. The product modules are loaded under their own names with framework stand-ins, so a
bench run keeps its real `frappe` module.
"""

import importlib.util
import sys
import types
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
APP_ROOT = PACKAGE.parent
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.privacy import legal_hold


def _real_frappe() -> bool:
	"""True only on a bench. A stand-in left in `sys.modules` by another test has no file."""
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()

LEGAL_HOLD = "PLT Legal Hold"
LINK = "PLT Identity Link"
DELETION = "PLT Identity Deletion"
LEDGER = "CC P323 Ledger Entry"
ISSUER = "http://identity.cc-p323.localhost:8660/realms/platform"
MANAGER = "cc-p323.hukuk@example.test"
CLERK = "cc-p323.memur@example.test"
HELD_PERSON = "cc-p323.bekletilen@example.test"
HELD_SUBJECT = "33333333-3333-4333-8333-000000000323"
FREE_PERSON = "cc-p323.serbest@example.test"
FREE_SUBJECT = "33333333-3333-4333-8333-000000000324"
CUSTOMER = "cc-p323.musteri@example.test"
TEN_YEAR_BASIS = "Financial records are kept for ten years under the tax law."


class ForbiddenError(Exception):
	"""Stands in for `frappe.PermissionError`. Frappe answers it with HTTP 403."""

	http_status_code = 403


class InvalidError(Exception):
	"""Stands in for `frappe.ValidationError`. Frappe answers it with HTTP 417."""

	http_status_code = 417


class MissingError(Exception):
	http_status_code = 404


class Row(dict):
	__getattr__ = dict.get


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _field(fieldname, fieldtype, options=None):
	return SimpleNamespace(fieldname=fieldname, fieldtype=fieldtype, options=options)


LEDGER_FIELDS = [
	_field("customer_email", "Data", "Email"),
	_field("customer_phone", "Phone"),
	_field("tax_id", "Data"),
	_field("amount", "Currency"),
	_field("posting_date", "Date"),
]


class TrialSite:
	"""One isolated company site: its tables, its session user and roles, and every write."""

	def __init__(self, user: str, roles: list[str], retention_rules=()):
		self.user = user
		self.roles = set(roles)
		self.writes: list[tuple] = []
		self.audit: list[tuple] = []
		self.tables: dict[str, dict[str, Row]] = {LEGAL_HOLD: {}, LINK: {}, DELETION: {}, LEDGER: {}}
		self.retention_rules = list(retention_rules)
		db = SimpleNamespace(
			get_value=self._get_value,
			exists=self._exists,
			set_value=self._set_value,
			delete=lambda *args, **kwargs: self.writes.append(("delete", args)),
			commit=lambda: None,
			rollback=lambda: None,
			table_exists=lambda doctype: True,
			after_commit=SimpleNamespace(add=lambda callback: None),
		)
		self.frappe = _module(
			"frappe",
			_=lambda text, context=None: text,
			_dict=Row,
			PermissionError=ForbiddenError,
			ValidationError=InvalidError,
			DoesNotExistError=MissingError,
			QueryDeadlockError=type("QueryDeadlockError", (Exception,), {}),
			session=SimpleNamespace(user=user),
			flags=SimpleNamespace(),
			conf={"kimlik_deletion_hmac_key": "test-deletion-key-fake"},
			db=db,
			throw=self._throw,
			get_all=self._get_all,
			get_roles=lambda user=None: sorted(self.roles),
			get_hooks=self._get_hooks,
			get_attr=lambda path: self.retention_rules[int(path.rsplit(".", 1)[1])],
			get_meta=lambda doctype: SimpleNamespace(
				fields=LEDGER_FIELDS if doctype == LEDGER else [],
				has_field=lambda field: any(df.fieldname == field for df in LEDGER_FIELDS),
			),
			has_permission=lambda doctype, ptype="read", doc=None, **kwargs: self.user != CLERK
			or ptype == "read",
			delete_doc=self._delete_doc,
			get_doc=self._get_doc,
			whitelist=lambda **kwargs: (lambda function: function),
			form_dict={},
		)

	@staticmethod
	def _throw(message, exception=InvalidError):
		raise exception(message)

	def _get_hooks(self, name, app_name=None):
		if name == legal_hold.RETENTION_HOOK:
			return [f"trial.retention.{index}" for index in range(len(self.retention_rules))]
		return []

	@staticmethod
	def _matches(row, filters):
		for field, wanted in (filters or {}).items():
			if isinstance(wanted, tuple) and wanted[0] == "in":
				if row.get(field) not in wanted[1]:
					return False
			elif row.get(field) != wanted:
				return False
		return True

	def _find(self, doctype, filters):
		if isinstance(filters, str):
			row = self.tables.get(doctype, {}).get(filters)
			return [row] if row else []
		return [row for row in self.tables.get(doctype, {}).values() if self._matches(row, filters)]

	def _get_all(self, doctype, filters=None, fields=None, order_by=None, limit=None, **kwargs):
		rows = sorted(self._find(doctype, filters), key=lambda row: row["name"])
		return [Row({field: row.get(field) for field in fields}) for row in rows][:limit]

	def _get_value(self, doctype, filters, fields, as_dict=False, for_update=False, **kwargs):
		rows = self._find(doctype, filters)
		if not rows:
			return None
		if isinstance(fields, str):
			return rows[0].get(fields)
		return Row({field: rows[0].get(field) for field in fields})

	def _exists(self, doctype, filters=None):
		if doctype == "DocType":
			return filters in self.tables or filters == "User"
		if doctype == "User":
			return filters in (HELD_PERSON, FREE_PERSON, CUSTOMER, MANAGER, CLERK)
		rows = self._find(doctype, filters)
		return rows[0]["name"] if rows else None

	def _set_value(self, doctype, name, values, single=None, update_modified=True):
		self.writes.append(("set_value", doctype, name, values))
		if isinstance(values, dict) and isinstance(name, str) and name in self.tables.get(doctype, {}):
			self.tables[doctype][name].update(values)

	def _delete_doc(self, doctype, name, **kwargs):
		self.writes.append(("delete_doc", doctype, name))
		self.tables[doctype].pop(name, None)

	def _get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			return SimpleNamespace(insert=lambda: self.writes.append(("insert", doctype)), get=doctype.get)
		row = self.tables[doctype][name]
		doc = SimpleNamespace(**row)
		doc.get = lambda field: getattr(doc, field, None)
		doc.save = lambda: self.writes.append(("save", doctype, name, doc.status))
		return doc

	def hold(self, name, scope, reason, **fields):
		self.tables[LEGAL_HOLD][name] = Row(
			name=name, scope=scope, status=legal_hold.ACTIVE, reason=reason, started_by=MANAGER, **fields
		)

	@contextmanager
	def active(self):
		"""The site is the current `frappe` while the product code runs."""
		with patch.dict(sys.modules, {"frappe": self.frappe}):
			yield


def _load(name: str, path: Path, stand_ins: dict[str, types.ModuleType], frappe_module):
	"""Load a product module under its own name, so the real module of a bench stays in place."""
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	with patch.dict(sys.modules, {"frappe": frappe_module, **stand_ins}):
		spec.loader.exec_module(module)
	return module


def _anonymization(site: TrialSite):
	frappe = site.frappe

	def refuse(*args, **kwargs):
		raise AssertionError("The deletion must not touch held data.")

	provisioning = _module(
		"platform_core.identity.provisioning",
		LINK=LINK,
		MAX_SUBJECT=255,
		_issuer=lambda request: request["issuer"],
		_text=lambda request, key, limit: request[key],
	)
	exceptions = _module(
		"platform_core.identity.exceptions",
		AnonymizationPending=InvalidError,
		DeletionKeyMissing=InvalidError,
		IdentityConflict=InvalidError,
		IdentityDeleted=InvalidError,
		IdentityNotFound=MissingError,
	)
	stand_ins = {
		"frappe.model": _module("frappe.model"),
		"frappe.model.rename_doc": _module("frappe.model.rename_doc", rename_doc=refuse),
		"frappe.sessions": _module(
			"frappe.sessions", delete_session=refuse, get_sessions_to_clear=lambda **k: []
		),
		"frappe.utils": _module("frappe.utils", now_datetime=lambda: datetime(2026, 12, 26, 14, 0)),
		"frappe.utils.password": _module("frappe.utils.password", delete_all_passwords_for=refuse),
		"platform_core.identity": _module(
			"platform_core.identity",
			anonymization_scope=_module("scope", anonymize=refuse, scrub_after_rename=refuse),
			keycloak_session=_module("keycloak_session", forget=refuse),
			provisioning=provisioning,
		),
		"platform_core.identity.exceptions": exceptions,
	}
	return _load(
		"platform_core_identity_anonymization_cc_p323",
		PACKAGE / "identity" / "anonymization.py",
		stand_ins,
		frappe,
	)


def _privacy_api(site: TrialSite):
	frappe = site.frappe

	def reject_parameters(*allowed):
		if set(frappe.form_dict) - set(allowed) - {"cmd"}:
			raise InvalidError("This endpoint does not take this parameter.")

	stand_ins = {
		"frappe.rate_limiter": _module(
			"frappe.rate_limiter", rate_limit=lambda **kwargs: (lambda function: function)
		),
		"platform_core.identity": _module(
			"platform_core.identity",
			login_accounts=_module("login_accounts", reject_parameters=reject_parameters),
			parental_consent=_module("parental_consent"),
			personal_data=_module("personal_data"),
		),
		"platform_core.identity.safe_errors": _module(
			"platform_core.identity.safe_errors", safe_errors=lambda function: function
		),
		"platform_core.shell.http": _module(
			"platform_core.shell.http", no_store=lambda: None, require_session=lambda: site.user
		),
	}
	return _load("platform_core_api_privacy_cc_p323", PACKAGE / "api" / "privacy.py", stand_ins, frappe)


class LegalHoldDeletionTest(unittest.TestCase):
	def test_held_person_deletion_is_accepted_and_keeps_every_record(self):
		"""CC-P323-A: the data stays and the answer names the legal hold as the reason."""
		site = TrialSite("Administrator", ["System Manager"])
		site.tables[LINK]["link-held"] = Row(
			name="link-held", issuer=ISSUER, subject=HELD_SUBJECT, user=HELD_PERSON
		)
		site.hold("hold-a", legal_hold.PERSON, "Court order in an open labour case.", user=HELD_PERSON)
		anonymization = _anonymization(site)

		with site.active():
			answer = anonymization.anonymize_user({"issuer": ISSUER, "subject": HELD_SUBJECT})

		self.assertEqual(answer["decision"], legal_hold.HOLD)
		self.assertEqual(answer["reason"], "legal_hold")
		self.assertEqual(answer["legal_hold"], "hold-a")
		self.assertEqual(answer["status"], "On Legal Hold")
		self.assertFalse(answer["anonymized"])
		self.assertTrue(answer["found"])
		self.assertEqual(site.writes, [])
		self.assertIn("link-held", site.tables[LINK])
		self.assertEqual(site.tables[DELETION], {})

	def test_hold_on_a_record_of_the_person_also_stops_the_deletion(self):
		"""Deletion and anonymization never touch a held record of the person."""
		site = TrialSite("Administrator", ["System Manager"])
		site.tables[LINK]["link-held"] = Row(
			name="link-held", issuer=ISSUER, subject=HELD_SUBJECT, user=HELD_PERSON
		)
		site.tables[LEDGER]["LED-1"] = Row(name="LED-1", owner=HELD_PERSON, amount=100)
		site.hold("hold-r", legal_hold.RECORD, "Tax audit.", reference_doctype=LEDGER, reference_name="LED-1")
		anonymization = _anonymization(site)

		with site.active():
			answer = anonymization.anonymize_user({"issuer": ISSUER, "subject": HELD_SUBJECT})

		self.assertEqual((answer["decision"], answer["legal_hold"]), (legal_hold.HOLD, "hold-r"))
		self.assertEqual(site.writes, [])

	def test_person_without_hold_goes_on_to_the_deletion(self):
		"""A released hold and another person's hold do not stop the deletion."""
		site = TrialSite("Administrator", ["System Manager"])
		site.tables[LINK]["link-free"] = Row(
			name="link-free", issuer=ISSUER, subject=FREE_SUBJECT, user=FREE_PERSON
		)
		site.hold("hold-other", legal_hold.PERSON, "Another case.", user=HELD_PERSON)
		site.hold("hold-old", legal_hold.PERSON, "Closed case.", user=FREE_PERSON)
		site.tables[LEGAL_HOLD]["hold-old"]["status"] = legal_hold.RELEASED
		anonymization = _anonymization(site)

		with site.active():
			self.assertIsNone(anonymization._legal_hold(ISSUER, FREE_SUBJECT))

	def test_held_record_is_never_deleted_by_any_delete_call(self):
		"""The `on_trash` guard of every DocType refuses to delete a held record with 403."""
		site = TrialSite("Administrator", ["System Manager"])
		site.hold("hold-t", legal_hold.DOCUMENT_TYPE, "Litigation.", reference_doctype=LEDGER)

		with site.active(), self.assertRaises(ForbiddenError) as refused:
			legal_hold.guard_trash(SimpleNamespace(doctype=LEDGER, name="LED-9"), "on_trash")
		self.assertEqual(refused.exception.http_status_code, 403)

		with site.active():
			legal_hold.guard_trash(SimpleNamespace(doctype="Note", name="N-1"), "on_trash")


class RetentionConflictTest(unittest.TestCase):
	def _site(self, retention=True):
		def financial(doctype, name):
			return TEN_YEAR_BASIS if doctype == LEDGER else None

		site = TrialSite(MANAGER, [legal_hold.MANAGER_ROLE], retention_rules=[financial] if retention else [])
		site.tables[LEDGER]["LED-7"] = Row(
			name="LED-7",
			owner=CUSTOMER,
			customer_email=CUSTOMER,
			customer_phone="+90 555 000 00 00",
			tax_id="1234567890",
			amount=2500,
			posting_date="2026-12-26",
		)
		return site

	def test_erasure_against_financial_retention_keeps_the_record_and_masks_personal_fields(self):
		"""CC-P323-B: the record is kept and its personal fields are masked."""
		site = self._site()
		api = _privacy_api(site)

		with site.active():
			answer = api.erase_record(doctype=LEDGER, name="LED-7")

		self.assertEqual(answer["decision"], legal_hold.RETAIN)
		self.assertEqual(answer["reason"], "statutory_retention")
		self.assertEqual(answer["retention_basis"], TEN_YEAR_BASIS)
		self.assertFalse(answer["erased"])
		self.assertEqual(answer["masked"], ["customer_email", "customer_phone", "tax_id"])
		record = site.tables[LEDGER]["LED-7"]
		self.assertEqual(record["customer_email"], "[REDACTED]")
		self.assertIsNone(record["customer_phone"])
		self.assertEqual(record["tax_id"], "[REDACTED]")
		self.assertEqual((record["amount"], record["posting_date"]), (2500, "2026-12-26"))
		self.assertNotIn("delete_doc", [write[0] for write in site.writes])

	def test_legal_hold_comes_before_statutory_retention(self):
		"""The order is legal hold, statutory retention, erasure."""
		site = self._site()
		site.hold(
			"hold-b", legal_hold.RECORD, "Open dispute.", reference_doctype=LEDGER, reference_name="LED-7"
		)
		api = _privacy_api(site)

		with site.active():
			answer = api.erase_record(doctype=LEDGER, name="LED-7")

		self.assertEqual((answer["decision"], answer["legal_hold"]), (legal_hold.HOLD, "hold-b"))
		self.assertEqual(site.writes, [])

	def test_record_without_hold_or_retention_is_deleted(self):
		site = self._site(retention=False)
		api = _privacy_api(site)

		with site.active():
			answer = api.erase_record(doctype=LEDGER, name="LED-7")

		self.assertEqual(answer["decision"], legal_hold.ERASE)
		self.assertTrue(answer["erased"])
		self.assertNotIn("LED-7", site.tables[LEDGER])

	def test_erasure_needs_the_delete_permission(self):
		site = self._site()
		site.user = CLERK
		api = _privacy_api(site)

		with site.active(), self.assertRaises(ForbiddenError):
			api.erase_record(doctype=LEDGER, name="LED-7")
		self.assertEqual(site.writes, [])


class LegalHoldRoleTest(unittest.TestCase):
	def _site(self, user, roles):
		site = TrialSite(user, roles)
		site.hold("hold-c", legal_hold.PERSON, "Regulator request.", user=HELD_PERSON)
		return site

	def test_user_without_the_manager_role_cannot_release_a_hold(self):
		"""CC-P323-C: the endpoint answers 403 and the hold stays active."""
		site = self._site(CLERK, ["System Manager", "Accounts User"])
		api = _privacy_api(site)

		with site.active(), self.assertRaises(ForbiddenError) as refused:
			api.release_legal_hold(name="hold-c", release_reason="Case closed.")

		self.assertEqual(refused.exception.http_status_code, 403)
		self.assertEqual(site.tables[LEGAL_HOLD]["hold-c"]["status"], legal_hold.ACTIVE)
		self.assertEqual(site.writes, [])

	def test_user_without_the_manager_role_cannot_place_a_hold(self):
		site = self._site(CLERK, ["System Manager"])
		api = _privacy_api(site)

		with site.active(), self.assertRaises(ForbiddenError):
			api.place_legal_hold(scope=legal_hold.PERSON, reason="Test.", user=FREE_PERSON)
		self.assertEqual(site.writes, [])

	def test_manager_releases_a_hold(self):
		site = self._site(MANAGER, [legal_hold.MANAGER_ROLE])
		api = _privacy_api(site)

		with site.active():
			api.release_legal_hold(name="hold-c", release_reason="Case closed.")

		self.assertEqual(site.writes, [("save", LEGAL_HOLD, "hold-c", legal_hold.RELEASED)])


class LegalHoldRecordTest(unittest.TestCase):
	"""The DocType controller sets the start and release fields and writes every change to the audit history."""

	def _controller(self, site: TrialSite):
		class Flags(dict):
			__getattr__ = dict.get

			def __setattr__(self, key, flag):
				self[key] = flag

		class Document:
			def __init__(self, **values):
				self.__dict__.update(values)
				self.flags = Flags()
				self._before = None

			def get(self, field):
				return self.__dict__.get(field)

			def get_doc_before_save(self):
				return self._before

		# `is_new` is Frappe's own method name, so the stand-in sets it by that name.
		setattr(Document, "is_new", lambda doc: doc._before is None)  # noqa: B010

		stand_ins = {
			"frappe.model": _module("frappe.model"),
			"frappe.model.document": _module("frappe.model.document", Document=Document),
			"frappe.utils": _module("frappe.utils", now_datetime=lambda: datetime(2026, 12, 26, 14, 0)),
		}
		module = _load(
			"platform_core_plt_legal_hold_cc_p323",
			PACKAGE / "identity" / "doctype" / "plt_legal_hold" / "plt_legal_hold.py",
			stand_ins,
			site.frappe,
		)
		module.append_audit_event = lambda event: site.audit.append((event.subject, event.reference_name))
		return module.PLTLegalHold

	def _save(self, site, doc):
		with site.active():
			doc.validate()
			doc.on_update()

	def test_place_and_release_set_the_fields_and_write_the_audit_history(self):
		site = TrialSite(MANAGER, [legal_hold.MANAGER_ROLE])
		hold = self._controller(site)(
			name="hold-d", scope=legal_hold.PERSON, user=HELD_PERSON, reason="Court order.", status=None
		)
		self._save(site, hold)
		self.assertEqual((hold.status, hold.started_by), (legal_hold.ACTIVE, MANAGER))
		self.assertEqual(hold.started_at, datetime(2026, 12, 26, 14, 0))

		hold._before = Row(hold.__dict__)
		hold.status, hold.release_reason = legal_hold.RELEASED, "Case closed."
		self._save(site, hold)
		self.assertEqual(hold.released_by, MANAGER)
		self.assertEqual(site.audit, [("Legal hold placed", "hold-d"), ("Legal hold released", "hold-d")])

	def test_released_or_placed_fields_never_change(self):
		site = TrialSite(MANAGER, [legal_hold.MANAGER_ROLE])
		hold = self._controller(site)(
			name="hold-e", scope=legal_hold.PERSON, user=HELD_PERSON, reason="Court order.", status=None
		)
		self._save(site, hold)
		hold._before = Row(hold.__dict__)
		hold.reason = "Another reason."
		with self.assertRaises(ForbiddenError):
			self._save(site, hold)

	def test_record_scope_needs_an_existing_record(self):
		site = TrialSite(MANAGER, [legal_hold.MANAGER_ROLE])
		hold = self._controller(site)(
			name="hold-f",
			scope=legal_hold.RECORD,
			reference_doctype=LEDGER,
			reference_name="LED-404",
			reason="Audit.",
			status=None,
		)
		with self.assertRaises(InvalidError):
			self._save(site, hold)
		self.assertEqual(site.audit, [])

	def test_user_without_the_role_cannot_save_a_hold_from_the_desk(self):
		site = TrialSite(CLERK, ["System Manager"])
		hold = self._controller(site)(
			name="hold-g", scope=legal_hold.PERSON, user=HELD_PERSON, reason="Court order.", status=None
		)
		with self.assertRaises(ForbiddenError):
			self._save(site, hold)


@unittest.skipUnless(REAL_FRAPPE, "needs a Frappe bench with platform_core installed")
class BenchLegalHoldTest(unittest.TestCase):
	"""The same rules on a real trial site: DocType, controller, `on_trash` guard and audit history."""

	def setUp(self):
		import frappe

		self.frappe = frappe
		frappe.set_user("Administrator")
		self.note = frappe.get_doc({"doctype": "Note", "title": "cc-p323 held note"}).insert()

	def tearDown(self):
		self.frappe.set_user("Administrator")
		self.frappe.db.rollback()

	def test_held_record_cannot_be_deleted_until_the_hold_is_released(self):
		from platform_core.api import privacy

		frappe = self.frappe
		# The HTTP session check needs a browser cookie. The trial runs as Administrator without one.
		self.enterContext(patch.object(privacy, "require_session", lambda: "Administrator"))
		hold = privacy.place_legal_hold(
			scope=legal_hold.RECORD,
			reason="cc-p323 trial",
			reference_doctype="Note",
			reference_name=self.note.name,
		)
		self.assertEqual((hold["status"], hold["started_by"]), (legal_hold.ACTIVE, "Administrator"))
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc("Note", self.note.name)
		answer = legal_hold.erase_record("Note", self.note.name)
		self.assertEqual((answer["decision"], answer["legal_hold"]), (legal_hold.HOLD, hold["name"]))

		released = privacy.release_legal_hold(name=hold["name"], release_reason="cc-p323 trial closed")
		self.assertEqual(released["status"], legal_hold.RELEASED)
		subjects = frappe.get_all(
			"Activity Log",
			filters={"reference_doctype": LEGAL_HOLD, "reference_name": hold["name"]},
			pluck="subject",
		)
		self.assertEqual(sorted(subjects), ["Legal hold placed", "Legal hold released"])
		frappe.delete_doc("Note", self.note.name)
		self.assertFalse(frappe.db.exists("Note", self.note.name))

	def test_user_without_the_role_gets_403(self):
		frappe = self.frappe
		hold = frappe.get_doc(
			{
				"doctype": LEGAL_HOLD,
				"scope": legal_hold.DOCUMENT_TYPE,
				"reference_doctype": "Note",
				"reason": "t",
			}
		).insert()
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError) as refused:
			hold.reload()
			hold.status, hold.release_reason = legal_hold.RELEASED, "no role"
			hold.save()
		self.assertEqual(refused.exception.http_status_code, 403)


if __name__ == "__main__":
	unittest.main()
