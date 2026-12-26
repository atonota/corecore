# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001, RUF002 (the tests send Cyrillic and Turkish names on purpose)
"""CC-P256: a person's name may not mix Latin letters with Cyrillic or Greek letters in one word.

Expected behaviour comes from task CC-P256:

- CC-P256-A: the display name "p\u0430ypal" carries the Cyrillic "а". The server refuses the name.
- CC-P256-B: the name "Иван" has only Cyrillic letters. The name is accepted.
- CC-P256-C: the Turkish name "Ayse Isik" with its Turkish letters (s with cedilla, dotless i) is
  accepted and the reply has no warning.
- A new name with the UTS #39 skeleton of an existing name is accepted with a warning.
- The local part of an e-mail address may not mix the scripts either.

The tests call the product where it is called: `platform_core.api.identity.provision` (the
identity-sync endpoint) and `platform_core.api.identity.invite_user` (the panel endpoint). The real
`api.identity`, `identity.provisioning`, `identity.user_admin` and `sdk.homoglyph` code runs.
Each test builds its own in-memory cc-p256 trial site, so the examples share no data. Only the
Frappe services and the identity-sync call are stood in. All people are made up.
"""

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
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

ISSUER = "https://idpass.example.test/realms/cc-p256"
MANAGER = "cc-p256.yonetici@example.test"
ORGANIZATION = "cc-p256-organization"
DIGEST = "a" * 64


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


class _DoesNotExistError(_ValidationError):
	http_status_code = 404


class _AuthenticationError(Exception):
	http_status_code = 401


class _SignInRefusedError(Exception):
	message = "refused"


def _decorator(*_args, **_kwargs):
	return lambda function: function


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Modules that need a Frappe bench, a database driver or a network client."""
	frappe = _module(
		"frappe",
		whitelist=_decorator,
		_=lambda text, context=None: text,
		ValidationError=_ValidationError,
		PermissionError=_PermissionError,
		DoesNotExistError=_DoesNotExistError,
		AuthenticationError=_AuthenticationError,
	)
	identity = _module("platform_core.identity")
	identity.__path__ = [str(PACKAGE / "identity")]
	api = _module("platform_core.api")
	api.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_decorator),
		"frappe.utils": _module("frappe.utils", validate_email_address=lambda address: address),
		"frappe.model": _module("frappe.model"),
		"frappe.model.rename_doc": _module("frappe.model.rename_doc", rename_doc=None),
		"platform_core.api": api,
		"platform_core.identity": identity,
		"platform_core.identity.site_settings": _module("platform_core.identity.site_settings", issuer=None),
		"platform_core.identity.company_status": _module("platform_core.identity.company_status"),
		"platform_core.identity.login_accounts": _module(
			"platform_core.identity.login_accounts",
			_TRANSPORT_ERRORS=(OSError,),
			_identity_sync_origin=None,
			_send=None,
		),
		"platform_core.identity.service_client": _module(
			"platform_core.identity.service_client",
			identity_sync_bearer=None,
			invalidate_identity_sync_bearer=None,
		),
		"platform_core.identity.anonymization": _module("platform_core.identity.anonymization"),
		"platform_core.identity.service_token": _module("platform_core.identity.service_token"),
		"platform_core.identity.sign_in": _module("platform_core.identity.sign_in"),
		"platform_core.identity.reconciliation": _module(
			"platform_core.identity.reconciliation", list_linked_identities=None
		),
		"platform_core.identity.safe_errors": _module(
			"platform_core.identity.safe_errors", safe_errors=lambda function: function
		),
		"platform_core.shell.http": _module("platform_core.shell.http", require_session=lambda: None),
	}


def _load():
	names = (
		"platform_core.api.identity",
		"platform_core.identity.provisioning",
		"platform_core.identity.user_admin",
		"platform_core.identity.exceptions",
		"platform_core.identity.person_name",
	)
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return tuple(importlib.import_module(name) for name in names)


identity_api, provisioning, user_admin, exceptions, person_name = _load()
homoglyph = importlib.import_module("platform_core.sdk.homoglyph")


class TrialUser:
	"""The User document of the trial site. A save stores the names as Frappe does."""

	def __init__(self, site: "CCP256Sandbox", name: str | None = None):
		self.site = site
		self.name = name
		row = site.users.get(name, {}) if name else {}
		self.email = name
		self.first_name = row.get("first_name")
		self.last_name = row.get("last_name")
		self.user_type = row.get("user_type", "Website User")
		self.enabled = row.get("enabled", 1)
		self.flags = SimpleNamespace(ignore_permissions=False)
		# Frappe's `Document.is_new`: a document without a name is not saved yet.
		self.is_new = lambda: self.name is None

	def update(self, values: dict) -> None:
		for field, field_value in values.items():
			setattr(self, field, field_value)

	def has_desk_access(self) -> bool:
		return False

	def save(self) -> None:
		self.name = self.name or self.email
		full_name = " ".join(part for part in (self.first_name, self.last_name) if part)
		self.site.users[self.name] = {
			"first_name": self.first_name,
			"last_name": self.last_name,
			"full_name": full_name,
			"user_type": self.user_type,
			"enabled": self.enabled,
		}


class CCP256Sandbox:
	"""One isolated cc-p256 trial site with its users and its identity-sync stand-in."""

	def __init__(self, site: str, users: dict[str, str] | None = None, user_type: str = "Website User"):
		self.site = site
		self.users: dict[str, dict] = {}
		self.links: list[tuple[str, str, str]] = []
		self.invitations: list[dict] = []
		self.session = SimpleNamespace(user="Administrator")
		self.roles = {MANAGER: ["Tenant Admin"], "Administrator": ["System Manager"]}
		for email, full_name in (users or {}).items():
			first, last = [*full_name.split(" ", 1), ""][:2]
			self.users[email] = {
				"first_name": first,
				"last_name": last,
				"full_name": full_name,
				"user_type": user_type,
				"enabled": 1,
			}

	def _get_all(self, doctype, filters=None, fields=None, pluck=None, limit=None, **_ignored):
		if doctype != "User":
			raise AssertionError(f"unexpected table {doctype}")
		rows = [
			{"name": name, **row}
			for name, row in self.users.items()
			if all(row.get(field) == wanted for field, wanted in (filters or {}).items())
		]
		if pluck:
			return [row[pluck] for row in rows]
		return [SimpleNamespace(**{field: row.get(field) for field in fields or ["name"]}) for row in rows]

	def _exists(self, doctype, name):
		if doctype == "User":
			return name in self.users
		if doctype == "PLT Identity Link":
			return any(link[2] == name.get("user") for link in self.links)
		if doctype == "Role Profile":
			return False
		raise AssertionError(f"unexpected exists {doctype}")

	def _get_value(self, doctype, filters, fieldname, **_ignored):
		if doctype == "User":
			name = filters.get("name") if isinstance(filters, dict) else filters
			return self.users.get(name, {}).get(fieldname)
		raise AssertionError(f"unexpected get_value {doctype}")

	@staticmethod
	def _throw(message, exc=None, title=None):
		raise (exc or _ValidationError)(message)

	def framework(self) -> SimpleNamespace:
		return SimpleNamespace(
			session=self.session,
			local=SimpleNamespace(site=self.site),
			conf={"keycloak_organization_id": ORGANIZATION},
			form_dict={},
			db=SimpleNamespace(exists=self._exists, get_value=self._get_value),
			get_all=self._get_all,
			get_doc=lambda doctype, name: TrialUser(self, name),
			new_doc=lambda doctype: TrialUser(self),
			get_roles=lambda user=None: self.roles.get(user or self.session.user, []),
			parse_json=json.loads,
			throw=self._throw,
			logger=lambda _name: SimpleNamespace(info=lambda *_args: None, warning=lambda *_args: None),
			PermissionError=_PermissionError if not REAL_FRAPPE else identity_api.frappe.PermissionError,
			ValidationError=_ValidationError if not REAL_FRAPPE else identity_api.frappe.ValidationError,
			DoesNotExistError=_DoesNotExistError
			if not REAL_FRAPPE
			else identity_api.frappe.DoesNotExistError,
		)

	def _link(self, issuer, subject, candidate_user=None):
		"""The identity link of the subject. The trial site has no deleted identity."""
		for link in self.links:
			if link[:2] == (issuer, subject):
				return SimpleNamespace(user=link[2])
		return None

	def _send(self, method, url, payload, bearer):
		self.invitations.append(payload)
		if payload["dry_run"]:
			return 200, {"subject": None, "previews": [], "preview_digest": DIGEST}
		return 200, {"subject": "subject-" + payload["email"], "previews": []}

	def _patches(self):
		framework = self.framework()
		anonymization = SimpleNamespace(
			_with_retry=lambda step, request: step(request), refuse_if_deleted=self._link
		)
		sign_in = SimpleNamespace(
			create_link=lambda issuer, subject, user: self.links.append((issuer, subject, user)),
			SignInRefusedError=_SignInRefusedError,
		)
		return [
			*(
				patch.object(target, "frappe", framework)
				for target in (identity_api, provisioning, user_admin)
			),
			patch.object(person_name, "frappe", framework),
			patch.object(provisioning, "validate_email_address", lambda address: address),
			patch.object(user_admin, "validate_email_address", lambda address: address),
			patch.object(provisioning, "site_settings", SimpleNamespace(issuer=lambda: ISSUER)),
			patch.object(provisioning, "sign_in", sign_in),
			patch.dict(sys.modules, {"platform_core.identity.anonymization": anonymization}),
			patch.object(identity_api, "service_token", SimpleNamespace(require_service=lambda _name: None)),
			patch.object(user_admin, "_identity_sync_origin", lambda: "https://identity-sync.example.test"),
			patch.object(user_admin, "identity_sync_bearer", lambda: "trial-bearer"),
			patch.object(user_admin, "_send", self._send),
		]

	def run(self, call):
		patchers = self._patches()
		for patcher in patchers:
			patcher.start()
		try:
			return call()
		finally:
			for patcher in reversed(patchers):
				patcher.stop()

	def provision(self, email: str, first_name: str, last_name: str = "") -> dict:
		"""identity-sync sends one user to the site."""
		return self.run(
			lambda: identity_api.provision(
				issuer=ISSUER,
				subject="subject-" + email,
				email=email,
				email_verified=True,
				first_name=first_name,
				last_name=last_name,
				enabled=True,
			)
		)

	def invite(self, email: str, first_name: str, last_name: str = "", dry_run: bool = True) -> dict:
		"""A “Tenant Admin” invites a person from the panel."""
		self.session.user = MANAGER
		return self.run(
			lambda: identity_api.invite_user(
				email=email,
				first_name=first_name,
				last_name=last_name,
				dry_run=dry_run,
				preview_digest=None if dry_run else DIGEST,
			)
		)


class TestCCP256MixedScriptNames(unittest.TestCase):
	def test_cc_p256_a_cyrillic_a_in_a_latin_display_name_is_refused(self):
		"""CC-P256-A: "p\u0430ypal" with the Cyrillic "а" is refused on both endpoints. Nothing is written."""
		sandbox = CCP256Sandbox("cc-p256-a.test")

		with self.assertRaises(exceptions.InvalidInput):
			sandbox.provision("trial.a@cc-p256-a.test", "p\u0430ypal")
		with self.assertRaises(exceptions.InvalidInput):
			sandbox.invite("trial.a2@cc-p256-a.test", "p\u0430ypal")

		self.assertEqual(sandbox.users, {})
		self.assertEqual(sandbox.links, [])
		self.assertEqual(sandbox.invitations, [])

	def test_cc_p256_b_only_cyrillic_name_is_accepted(self):
		"""CC-P256-B: "Иван" has one script. The user is made and linked."""
		sandbox = CCP256Sandbox("cc-p256-b.test")

		reply = sandbox.provision("trial.b@cc-p256-b.test", "Иван")

		self.assertEqual(reply["user"], "trial.b@cc-p256-b.test")
		self.assertEqual(reply["warnings"], [])
		self.assertEqual(sandbox.users["trial.b@cc-p256-b.test"]["first_name"], "Иван")
		self.assertEqual(len(sandbox.links), 1)

	def test_cc_p256_c_turkish_name_is_accepted_without_warning(self):
		"""CC-P256-C: the Turkish "Ayse Isik" is Latin only. It is accepted and no warning is given."""
		sandbox = CCP256Sandbox("cc-p256-c.test", {"trial.other@cc-p256-c.test": "Mehmet Yılmaz"})

		provisioned = sandbox.provision("trial.c@cc-p256-c.test", "Ayşe", "Işık")
		invited = sandbox.invite("trial.c2@cc-p256-c.test", "Ayşe", "Işık Kaya")

		self.assertEqual(provisioned["warnings"], [])
		self.assertEqual(sandbox.users["trial.c@cc-p256-c.test"]["full_name"], "Ayşe Işık")
		self.assertEqual(invited["warnings"], [])
		self.assertEqual(sandbox.invitations[0]["first_name"], "Ayşe")

	def test_name_with_the_skeleton_of_an_existing_name_carries_a_warning(self):
		"""Cyrillic "Ерос" looks like the Latin "Epoc" of another user. It is accepted with a warning."""
		sandbox = CCP256Sandbox("cc-p256-d.test", {"trial.latin@cc-p256-d.test": "Epoc"})

		provisioned = sandbox.provision("trial.d@cc-p256-d.test", "\u0415\u0440\u043e\u0441")
		invited = sandbox.invite("trial.d2@cc-p256-d.test", "\u0415\u0440\u043e\u0441")

		for reply in (provisioned, invited):
			self.assertEqual([warning["code"] for warning in reply["warnings"]], ["similar_name"])
			# The warning does not name the other person.
			self.assertNotIn("trial.latin", json.dumps(reply["warnings"]))
		self.assertIn("trial.d@cc-p256-d.test", sandbox.users)

	def test_repeated_provisioning_does_not_warn_about_the_same_user(self):
		"""The same request twice gives the same reply. The user's own name is not a look-alike."""
		sandbox = CCP256Sandbox("cc-p256-e.test")

		first = sandbox.provision("trial.e@cc-p256-e.test", "Ayşe", "Işık")
		second = sandbox.provision("trial.e@cc-p256-e.test", "Ayşe", "Işık")

		self.assertEqual(first, second)
		self.assertEqual(second["warnings"], [])

	def test_mixed_script_last_name_and_email_local_part_are_refused(self):
		"""The last name and the local part of the e-mail address get the same check."""
		sandbox = CCP256Sandbox("cc-p256-f.test")

		with self.assertRaises(exceptions.InvalidInput):
			sandbox.provision("trial.f@cc-p256-f.test", "Ali", "\u041ezturk")
		with self.assertRaises(exceptions.InvalidInput):
			sandbox.provision("p\u0430ypal@cc-p256-f.test", "Ali")
		with self.assertRaises(exceptions.InvalidInput):
			sandbox.invite("p\u0430ypal@cc-p256-f.test", "Ali")

		self.assertEqual(sandbox.users, {})
		self.assertEqual(sandbox.invitations, [])

	def test_invisible_character_inside_a_name_is_refused(self):
		"""A zero-width or other invisible character cannot split a mixed word into two clean words."""
		sandbox = CCP256Sandbox("cc-p256-g.test")
		for name in ("\u0410\u200dli", "p\u200b\u0430ypal", "A\u00adli", "Ali\ufe0f"):
			with self.subTest(name=ascii(name)), self.assertRaises(exceptions.InvalidInput):
				sandbox.provision("trial.g@cc-p256-g.test", name)
		with self.assertRaises(exceptions.InvalidInput):
			sandbox.invite("p\u200b\u0430ypal@cc-p256-g.test", "Ali")

		self.assertEqual(sandbox.users, {})
		self.assertEqual(sandbox.invitations, [])

	def test_greek_letter_in_a_latin_word_is_refused(self):
		sandbox = CCP256Sandbox("cc-p256-h.test")

		with self.assertRaises(exceptions.InvalidInput):
			sandbox.provision("trial.h@cc-p256-h.test", "\u03a1aul")
		reply = sandbox.provision("trial.h2@cc-p256-h.test", "\u0391\u03bb\u03ad\u03be\u03b7\u03c2")

		self.assertEqual(reply["warnings"], [])

	def test_staff_and_disabled_users_are_not_compared(self):
		"""Only active members of the company are compared, so the warning tells nothing about staff."""
		sandbox = CCP256Sandbox("cc-p256-i.test", {"staff@cc-p256-i.test": "Epoc"}, user_type="System User")
		sandbox.users["old@cc-p256-i.test"] = {
			"full_name": "Epoc",
			"user_type": "Website User",
			"enabled": 0,
		}

		reply = sandbox.provision("trial.i@cc-p256-i.test", "\u0415\u0440\u043e\u0441")

		self.assertEqual(reply["warnings"], [])


class TestCCP256Skeleton(unittest.TestCase):
	"""The SDK function `platform_core.sdk.homoglyph.skeleton` of UTS #39."""

	def test_look_alike_texts_share_one_skeleton(self):
		self.assertEqual(homoglyph.skeleton("p\u0430ypal"), homoglyph.skeleton("paypal"))
		self.assertEqual(homoglyph.skeleton("\u0415\u0440\u043e\u0441"), homoglyph.skeleton("Epoc"))
		self.assertNotEqual(homoglyph.skeleton("Ay\u015fe"), homoglyph.skeleton("Ali"))

	def test_skeleton_drops_default_ignorable_characters(self):
		"""UTS #39 section 4 removes Default_Ignorable_Code_Point characters after the first NFD."""
		self.assertEqual(homoglyph.skeleton("A\u200dli"), homoglyph.skeleton("Ali"))
		self.assertEqual(homoglyph.skeleton("pa\u00adypal"), homoglyph.skeleton("paypal"))

	def test_mixed_script_words_keep_marks_and_width_forms_inside_the_word(self):
		self.assertEqual(homoglyph.mixed_script_words("Jose\u0301 \u0130smail"), [])
		self.assertEqual(len(homoglyph.mixed_script_words("\uff50\u0430ypal")), 1)
		self.assertEqual(len(homoglyph.mixed_script_words("pa\u1dc0\u0430ypal")), 1)
		# Words are checked one by one. A hyphen separates two words in one script each.
		self.assertEqual(homoglyph.mixed_script_words("Anne-\u041c\u0430\u0440\u0438\u044f O'Brien"), [])

	def test_data_file_is_the_copied_unicode_file(self):
		import hashlib

		digest = hashlib.sha256(homoglyph.CONFUSABLES.read_bytes()).hexdigest()
		self.assertEqual(digest, "95bd0aad6dced5ebc63436f459c06ab21a8d107cd842fb57f5c3a1e91bca8611")

	def test_data_file_is_the_unicode_version_of_python(self):
		import unicodedata

		header = homoglyph.CONFUSABLES.read_text(encoding="utf-8").splitlines()[:10]
		self.assertIn(f"# Version: {homoglyph.UNICODE_VERSION}", header)
		self.assertEqual(homoglyph.UNICODE_VERSION, unicodedata.unidata_version)


if __name__ == "__main__":
	unittest.main()
