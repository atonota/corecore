# SPDX-License-Identifier: MIT
"""CC-P215: an endpoint for the terms acceptance, and a gate on the panel.

Before this task no code called `terms_acceptance.accept` except the tests. A user who had not
accepted the current terms could still use the panel. Expected behaviour comes from task CC-P215:

- CC-P215-A: the user accepts the current terms. One acceptance record is written and the panel works.
- CC-P215-B: a new terms version is published. The user's next panel request stops with 403.
- CC-P215-C: the user accepts the same version twice. Only one acceptance record remains.

The accept endpoint, the read endpoint and sign-out are not held by the gate.

Each test builds its own `TrialSite` with its own site name, records and session, so the samples
share no state. A request runs the way Frappe runs it: first the `before_request` hooks of
`hooks.py` that belong to the module, then the whitelisted method of the path. Keycloak is not
called. All names and subjects are made up.
"""

import ast
import hashlib
import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
MODULE = "platform_core.identity.terms_acceptance"
ISSUER = "http://identity.cc-p215.localhost:8660/realms/platform"
VERSION = "PLT Terms Version"
ACCEPTANCE = "PLT Terms Acceptance"
LINK = "PLT Identity Link"
USER = "cc-p215.ayse@example.test"
SUBJECT = "00000000-0000-4000-8000-000000000215"
OTHER_USER = "cc-p215.mehmet@example.test"
OTHER_SUBJECT = "00000000-0000-4000-8000-000000002150"
ACCEPT = f"/api/method/{MODULE}.accept_terms"
CURRENT = f"/api/method/{MODULE}.current_terms"
PANEL_DATA = "/api/method/platform_core.api.shell.get_boot"


def _real_frappe() -> bool:
	"""True only on a bench. A stand-in left in `sys.modules` by another test has no file."""
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()


class ForbiddenError(Exception):
	"""Stands in for `frappe.PermissionError`. Frappe answers it with HTTP 403."""

	http_status_code = 403


class InvalidError(Exception):
	"""Stands in for `frappe.ValidationError`."""

	http_status_code = 417


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _site_settings() -> types.ModuleType:
	return _module(
		"platform_core.identity.site_settings", issuer=lambda: ISSUER, brand_name=lambda: "corecore"
	)


def _load():
	if REAL_FRAPPE:
		return importlib.import_module(MODULE)
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))

	def whitelist(*_args, **_kwargs):
		return lambda function: function

	stand_ins = {
		"frappe": _module(
			"frappe",
			whitelist=whitelist,
			_=lambda text, context=None: text,
			PermissionError=ForbiddenError,
			ValidationError=InvalidError,
			DuplicateEntryError=type("DuplicateEntryError", (Exception,), {"http_status_code": 409}),
			AuthenticationError=type("AuthenticationError", (Exception,), {"http_status_code": 401}),
			DoesNotExistError=type("DoesNotExistError", (Exception,), {"http_status_code": 404}),
		),
		"frappe.model": _module("frappe.model"),
		"frappe.model.document": _module("frappe.model.document", Document=object),
		"platform_core.identity.site_settings": _site_settings(),
	}
	with patch.dict(sys.modules, stand_ins):
		for name in (
			MODULE,
			"platform_core.identity.doctype.plt_terms_version.plt_terms_version",
			"platform_core.identity.exceptions",
		):
			sys.modules.pop(name, None)
		return importlib.import_module(MODULE)


terms_acceptance = _load()


def _hooks() -> dict:
	"""The list values of `hooks.py`, read without importing Frappe."""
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


class Doc(Row):
	def insert(self, ignore_permissions=False):
		self.site.inserted.append((self["doctype"], ignore_permissions))
		self["name"] = f"acc-{len(self.site.tables[self['doctype']]) + 1:04d}"
		self.site.tables[self["doctype"]].append(Row(self, creation=len(self.site.tables[self["doctype"]])))
		return self


class TrialSite:
	"""One isolated trial site: its records, its session and a database stand-in."""

	def __init__(self, site: str):
		self.site = site
		self.inserted: list[tuple] = []
		self.locks: list[tuple] = []
		self.tables = {
			VERSION: [],
			ACCEPTANCE: [],
			LINK: [],
			"Company": [Row(name="CC P215 Company", country="TR")],
		}
		self.frappe = SimpleNamespace(
			local=SimpleNamespace(site=site, request=None, form_dict={}, response_headers={}),
			session=SimpleNamespace(user="Guest", data={}),
			PermissionError=ForbiddenError,
			throw=self._throw,
			get_all=self._get_all,
			get_doc=self._get_doc,
			db=SimpleNamespace(get_value=self._get_value, exists=self._exists),
		)

	# Records of the trial site.
	def publish(self, version: str, terms_id: str = "terms-of-use"):
		rows = self.tables[VERSION]
		for locale in ("tr", "en", "en-GB"):
			text = f"Sample terms {version} {locale}. Not legal content."
			digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
			rows.append(
				Row(
					name=f"ver-{len(rows) + 1}",
					terms_id=terms_id,
					terms_version=version,
					jurisdiction="TR",
					locale=locale,
					document_type="terms_of_use",
					text=text,
					text_sha256=digest,
					creation=len(rows),
				)
			)

	def link(self, user: str, subject: str, issuer: str = ISSUER):
		self.tables[LINK].append(Row(user=user, subject=subject, issuer=issuer))

	def sign_in(self, user: str, subject: str | None):
		session_data = {"keycloak_iss": ISSUER, "keycloak_sub": subject} if subject else {}
		self.frappe.session = SimpleNamespace(user=user, data=session_data)

	def acceptances(self, subject: str = SUBJECT) -> list[Row]:
		return [row for row in self.tables[ACCEPTANCE] if row["user"] == subject]

	# A request, run the way Frappe runs it.
	def request(self, path: str, http_method: str = "GET", **form) -> tuple[int, object]:
		self.frappe.local.request = SimpleNamespace(path=path, method=http_method)
		self.frappe.local.form_dict = dict(form)
		self.frappe.local.response_headers = {}
		try:
			for hook in HOOKS["before_request"]:
				module, _dot, function = hook.rpartition(".")
				if module == MODULE:
					getattr(terms_acceptance, function)()
			if path.startswith("/api/method/" + MODULE + "."):
				return 200, getattr(terms_acceptance, path.rpartition(".")[2])(**form)
			# Any other panel page or call answers when the gate lets it through.
			return 200, {"ok": True}
		except Exception as error:
			return getattr(error, "http_status_code", 500), str(error)

	# The database stand-in.
	@staticmethod
	def _throw(message, exception=InvalidError):
		raise exception(message)

	@staticmethod
	def _matches(row, filters):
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

	def _rows(self, doctype, filters):
		if doctype == "DocType":
			name = filters.get("name") if isinstance(filters, dict) else filters
			return [Row(name=name)] if name in self.tables else []
		if isinstance(filters, str):
			filters = {"name": filters}
		return [row for row in self.tables.get(doctype, []) if self._matches(row, filters)]

	def _get_all(self, doctype, filters=None, fields=None, pluck=None, order_by=None, limit=None, **_options):
		rows = self._rows(doctype, filters)
		if order_by == "creation desc":
			rows = sorted(rows, key=lambda row: row["creation"], reverse=True)
		if limit:
			rows = rows[:limit]
		if pluck:
			return [row.get(pluck) for row in rows]
		return [Row({field: row.get(field) for field in fields}) for row in rows]

	def _get_value(self, doctype, filters, fieldname="name", as_dict=False, for_update=False, **_options):
		if for_update:
			self.locks.append((doctype, tuple(sorted(filters.items()))))
		rows = self._rows(doctype, filters)
		if not rows:
			return None
		if as_dict:
			return Row({field: rows[0].get(field) for field in fieldname})
		return rows[0].get(fieldname)

	def _exists(self, doctype, filters):
		rows = self._rows(doctype, filters)
		return rows[0]["name"] if rows else None

	def _get_doc(self, doctype_or_values, name=None):
		if isinstance(doctype_or_values, dict):
			document = Doc(doctype_or_values)
			document.site = self
			return document
		return Doc(self._rows(doctype_or_values, name)[0])

	def open(self):
		"""Bind the product module to this site for the test."""
		return [
			patch.object(terms_acceptance, "frappe", self.frappe),
			patch.object(terms_acceptance, "_", lambda text, context=None: text),
			patch.object(terms_acceptance, "site_settings", _site_settings()),
		]


class SiteTest(unittest.TestCase):
	def make_site(self, name: str) -> TrialSite:
		site = TrialSite(name)
		for patcher in site.open():
			patcher.start()
			self.addCleanup(patcher.stop)
		site.link(USER, SUBJECT)
		site.link(OTHER_USER, OTHER_SUBJECT)
		site.sign_in(USER, SUBJECT)
		return site

	def accept(self, site: TrialSite, version: str, locale: str = "tr"):
		return site.request(ACCEPT, "POST", terms_version=version, shown_locale=locale)


class TestCCP215Hooks(unittest.TestCase):
	def test_gate_runs_for_cookie_sessions_and_for_tokens(self):
		hook = f"{MODULE}.check_request"
		self.assertIn(hook, HOOKS["before_request"])
		self.assertIn(hook, HOOKS["auth_hooks"])
		# The gate runs after the credential hooks name the user.
		auth = HOOKS["auth_hooks"]
		self.assertGreater(auth.index(hook), auth.index("platform_core.identity.service_token.validate"))
		# A panel account is often a Website User. Frappe lets it call only the listed methods.
		for name in ("current_terms", "accept_terms"):
			self.assertIn(f"{MODULE}.{name}", HOOKS["website_user_allowed_methods"])


class TestCCP215AcceptCurrentTerms(SiteTest):
	"""CC-P215-A: the user accepts the current terms. One record is written and the panel works."""

	def test_accept_writes_record_and_opens_panel(self):
		site = self.make_site("cc-p215-a.localhost")
		site.publish("2026-12-01")
		self.assertEqual(site.request(PANEL_DATA)[0], 403)
		self.assertEqual(site.request("/panel")[0], 403)

		status, body = site.request(CURRENT)
		self.assertEqual(status, 200)
		self.assertEqual(
			body,
			{"terms_id": "terms-of-use", "terms_version": "2026-12-01", "accepted": False, "required": True},
		)

		status, body = self.accept(site, "2026-12-01")
		self.assertEqual(status, 200)
		self.assertEqual(body["terms_version"], "2026-12-01")
		self.assertEqual(body["shown_locale"], "tr")
		self.assertEqual(body["user"], SUBJECT)
		self.assertTrue(body["accepted"])
		self.assertFalse(body["required"])
		self.assertEqual(len(site.acceptances()), 1)
		self.assertEqual(site.inserted, [(ACCEPTANCE, True)])
		self.assertIn(
			(
				VERSION,
				(
					("jurisdiction", "TR"),
					("locale", "tr"),
					("terms_id", "terms-of-use"),
					("terms_version", "2026-12-01"),
				),
			),
			site.locks,
		)

		self.assertEqual(site.request(PANEL_DATA), (200, {"ok": True}))
		self.assertEqual(site.request("/panel/records")[0], 200)

	def test_subject_comes_from_session_not_from_parameter(self):
		site = self.make_site("cc-p215-a2.localhost")
		site.publish("2026-12-01")
		status, _body = site.request(
			ACCEPT, "POST", terms_version="2026-12-01", shown_locale="tr", user=OTHER_SUBJECT
		)
		self.assertNotEqual(status, 200)
		self.assertEqual(site.tables[ACCEPTANCE], [])

	def test_guest_and_unlinked_session_cannot_accept(self):
		site = self.make_site("cc-p215-a3.localhost")
		site.publish("2026-12-01")
		site.sign_in("Guest", None)
		self.assertEqual(self.accept(site, "2026-12-01")[0], 403)
		self.assertEqual(site.request(CURRENT)[0], 403)
		# A session whose subject is another user's link writes nothing.
		site.sign_in(USER, OTHER_SUBJECT)
		self.assertEqual(self.accept(site, "2026-12-01")[0], 403)
		self.assertEqual(site.tables[ACCEPTANCE], [])

	def test_unpublished_version_is_refused(self):
		site = self.make_site("cc-p215-a4.localhost")
		site.publish("2026-12-01")
		self.assertEqual(self.accept(site, "1999-01-01")[0], 422)
		self.assertEqual(site.tables[ACCEPTANCE], [])
		self.assertEqual(site.request(PANEL_DATA)[0], 403)


class TestCCP215NewVersion(SiteTest):
	"""CC-P215-B: after a new version the user's next panel request stops with 403."""

	def test_new_version_stops_panel_until_accepted(self):
		site = self.make_site("cc-p215-b.localhost")
		site.publish("2026-11-01")
		self.assertEqual(self.accept(site, "2026-11-01")[0], 200)
		self.assertEqual(site.request(PANEL_DATA)[0], 200)

		site.publish("2026-12-01")
		status, message = site.request(PANEL_DATA)
		self.assertEqual(status, 403)
		self.assertEqual(message, "Accept the current terms of use to continue.")
		self.assertEqual(site.request("/panel")[0], 403)
		self.assertEqual(site.request("/panel.html")[0], 403)
		self.assertEqual(site.request("/./panel")[0], 403)
		self.assertEqual(site.request("/", "POST", cmd="platform_core.api.shell.get_boot")[0], 403)

		# Reading, accepting and signing out stay open.
		status, body = site.request(CURRENT)
		self.assertEqual((status, body["terms_version"], body["required"]), (200, "2026-12-01", True))
		for path in ("/api/method/logout", "/api/method/platform_core.api.auth.logout"):
			self.assertEqual(site.request(path, "POST")[0], 200, path)
		self.assertEqual(site.request("/api/method/platform_core.api.auth.get_csrf_token")[0], 200)

		self.assertEqual(self.accept(site, "2026-12-01")[0], 200)
		self.assertEqual(site.request(PANEL_DATA)[0], 200)
		self.assertEqual([row["terms_version"] for row in site.acceptances()], ["2026-11-01", "2026-12-01"])

	def test_other_users_and_sites_without_terms_are_not_held(self):
		site = self.make_site("cc-p215-b2.localhost")
		# No version is published yet, so no user is held.
		self.assertEqual(site.request(PANEL_DATA)[0], 200)
		site.publish("2026-12-01")
		# Another user's acceptance does not open the panel for this user.
		site.sign_in(OTHER_USER, OTHER_SUBJECT)
		self.assertEqual(self.accept(site, "2026-12-01")[0], 200)
		site.sign_in(USER, SUBJECT)
		self.assertEqual(site.request(PANEL_DATA)[0], 403)
		# Administrator and service accounts have no identity link and are not held.
		site.sign_in("Administrator", None)
		self.assertEqual(site.request(PANEL_DATA)[0], 200)
		# A page outside the panel and the API is not held.
		site.sign_in(USER, SUBJECT)
		self.assertEqual(site.request("/login")[0], 200)


class TestCCP215SameVersionTwice(SiteTest):
	"""CC-P215-C: the user accepts the same version twice. Only one record remains."""

	def test_second_acceptance_returns_first_record(self):
		site = self.make_site("cc-p215-c.localhost")
		site.publish("2026-12-01")
		first_status, first = self.accept(site, "2026-12-01", "tr")
		second_status, second = self.accept(site, "2026-12-01", "en")
		self.assertEqual((first_status, second_status), (200, 200))
		self.assertEqual(len(site.acceptances()), 1)
		self.assertEqual(second["acceptance_id"], first["acceptance_id"])
		# The first record stays as it was written.
		self.assertEqual(second["shown_locale"], "tr")
		self.assertEqual(site.inserted, [(ACCEPTANCE, True)])
		self.assertEqual(site.request(PANEL_DATA)[0], 200)


if __name__ == "__main__":
	unittest.main()
