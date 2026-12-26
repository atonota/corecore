# SPDX-License-Identifier: MIT
"""CC-P245: the signed-in user reads and changes their own profile and notification settings (G-99).

The endpoints are in `platform_core.api.profile`. The contract is
`contracts/platform_core-identity.openapi.yaml`. Expected results come from task CC-P245:

- CC-P245-A: a user changes their language. The user record then holds the new language.
- CC-P245-B: a user tries to change their e-mail. The server refuses the request.
- CC-P245-C: a user tries to change another person's profile. The server answers 403.

The tests call the endpoints the way Frappe's RPC path does: the body becomes `frappe.form_dict`,
and only the parameters of the function signature are passed. Each test builds its own `ProfileSite`
with invented users, so the samples share no state. No bench and no Keycloak are needed. Keycloak is
represented only by its issuer address.
"""

import importlib
import inspect
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ISSUER = "http://identity.cc-p245.localhost:8660/realms/platform"
OWNER = "cc-p245.sahip@example.test"
OTHER = "cc-p245.baska@example.test"
TIME_ZONES = {"Europe/Istanbul", "Europe/London", "UTC"}


class ForbiddenError(Exception):
	"""Stands in for `frappe.PermissionError`. Frappe answers it with HTTP 403."""

	http_status_code = 403


class InvalidError(Exception):
	"""Stands in for `frappe.ValidationError`. The product subclasses set their own status."""

	http_status_code = 417


class MissingError(Exception):
	http_status_code = 404


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class Doc(SimpleNamespace):
	"""A record of the trial site. `save` writes the fields back into the site's table."""

	def __init__(self, site, doctype, **fields):
		super().__init__(**fields)
		self._site = site
		self._doctype = doctype
		self.saved_with = []

	def save(self, ignore_permissions=False):
		self.saved_with.append(ignore_permissions)
		row = {
			key: field_value
			for key, field_value in vars(self).items()
			if not key.startswith("_") and key != "saved_with"
		}
		self._site.tables[self._doctype][self.name] = row
		if self._doctype == "User":
			row["full_name"] = " ".join(
				part for part in (row.get("first_name"), row.get("last_name")) if part
			)
		return self

	def insert(self, ignore_permissions=False):
		return self.save(ignore_permissions)


class ProfileSite:
	"""One isolated trial site: its users, its languages and the session of one user."""

	def __init__(self, session_user: str):
		self.tables = {"User": {}, "Language": {"en": {}, "tr": {}, "en-GB": {}}, "Notification Settings": {}}
		self.frappe = _module(
			"frappe",
			whitelist=lambda *args, **kwargs: lambda function: function,
			_=lambda text, context=None: text,
			throw=self._throw,
			PermissionError=ForbiddenError,
			ValidationError=InvalidError,
			AuthenticationError=ForbiddenError,
			DoesNotExistError=MissingError,
			session=SimpleNamespace(user=session_user),
			form_dict={},
			db=SimpleNamespace(exists=self._exists),
			get_doc=self._get_doc,
			clear_last_message=lambda: None,
		)

	def add_user(self, email: str, first_name: str, language: str = "en", time_zone: str = "Europe/London"):
		self.tables["User"][email] = {
			"name": email,
			"email": email,
			"first_name": first_name,
			"last_name": "Ornek",
			"full_name": f"{first_name} Ornek",
			"user_image": None,
			"language": language,
			"time_zone": time_zone,
		}

	def create_notification_settings(self, user: str) -> None:
		"""Frappe's own lazy creation: the switches keep their defaults, so they are unset here."""
		self.tables["Notification Settings"].setdefault(user, {"name": user})

	def user(self, email: str) -> dict:
		return self.tables["User"][email]

	@staticmethod
	def _throw(message, exception=InvalidError):
		raise exception(message)

	def _exists(self, doctype, name):
		return name in self.tables.get(doctype, {})

	def _get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			fields = dict(doctype)
			return Doc(self, fields.pop("doctype"), **fields)
		if name not in self.tables[doctype]:
			raise MissingError(name)
		return Doc(self, doctype, **dict(self.tables[doctype][name]))


def _load_api(site: ProfileSite):
	"""Import `platform_core.api.profile` with only the framework boundary replaced."""
	settings_module = "frappe.desk.doctype.notification_settings.notification_settings"
	stand_ins = {
		settings_module: _module(
			settings_module, create_notification_settings=site.create_notification_settings
		),
		"frappe": site.frappe,
		"frappe.rate_limiter": _module(
			"frappe.rate_limiter", rate_limit=lambda *args, **kwargs: lambda function: function
		),
		# The package `__init__` imports the sign-out stack. Only the folder is needed here.
		"platform_core.api": _module("platform_core.api", __path__=[str(PACKAGE / "api")]),
		"platform_core.shell.http": _module(
			"platform_core.shell.http", require_session=lambda: site.frappe.session.user
		),
		"platform_core.identity.safe_errors": _module(
			"platform_core.identity.safe_errors", safe_errors=lambda fn: fn
		),
		"platform_core.identity.site_settings": _module(
			"platform_core.identity.site_settings", issuer=lambda: ISSUER
		),
	}
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	# The packages are imported again too, so a cached submodule never keeps an earlier site.
	reloaded = (
		"platform_core",
		"platform_core.identity",
		"platform_core.api.profile",
		"platform_core.identity.self_profile",
		"platform_core.identity.exceptions",
		"platform_core.notification_email",
	)
	with patch.dict(sys.modules, stand_ins):
		for name in reloaded:
			sys.modules.pop(name, None)
		api = importlib.import_module("platform_core.api.profile")
		service = api.self_profile
		exceptions = sys.modules["platform_core.identity.exceptions"]
		for name in reloaded:
			sys.modules.pop(name, None)
	return api, service, exceptions


class ProfileTest(unittest.TestCase):
	def make_site(self, session_user: str = OWNER) -> ProfileSite:
		site = ProfileSite(session_user)
		site.add_user(OWNER, "Deneme", language="en")
		site.add_user(OTHER, "Baska", language="en")
		self.api, self.service, self.exceptions = _load_api(site)
		patcher = patch.object(self.service, "available_timezones", lambda: TIME_ZONES)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.site = site
		return site

	def call(self, endpoint: str, body: dict):
		"""Frappe's RPC path: the body is `form_dict`, and only named parameters reach the function."""
		function = getattr(self.api, endpoint)
		self.site.frappe.form_dict = dict(body)
		parameters = inspect.signature(function).parameters
		return function(**{key: field_value for key, field_value in body.items() if key in parameters})


class TestCCP245ChangeLanguage(ProfileTest):
	"""CC-P245-A: the new language is in the user record."""

	def test_user_changes_own_language_and_the_record_holds_it(self):
		self.make_site()
		reply = self.call("update_my_profile", {"language": "tr"})

		self.assertEqual(self.site.user(OWNER)["language"], "tr")
		self.assertEqual(reply["language"], "tr")
		self.assertEqual(reply["account_url"], f"{ISSUER}/account")
		# Only the session user's record changed.
		self.assertEqual(self.site.user(OTHER)["language"], "en")

	def test_name_image_and_time_zone_change_together(self):
		self.make_site()
		reply = self.call(
			"update_my_profile",
			{
				"first_name": "Yeni",
				"last_name": "Ad",
				"user_image": "/files/cc-p245.png",
				"time_zone": "Europe/Istanbul",
			},
		)
		record = self.site.user(OWNER)
		self.assertEqual(
			(record["first_name"], record["last_name"], record["user_image"], record["time_zone"]),
			("Yeni", "Ad", "/files/cc-p245.png", "Europe/Istanbul"),
		)
		self.assertEqual(reply["full_name"], "Yeni Ad")

	def test_closed_language_and_unknown_time_zone_are_refused(self):
		self.make_site()
		for body in (
			{"language": "de"},
			{"time_zone": "Mars/Base"},
			{"user_image": "https://example.test/a.png"},
		):
			with self.subTest(body=body), self.assertRaises(self.exceptions.InvalidInput) as caught:
				self.call("update_my_profile", body)
			self.assertEqual(caught.exception.http_status_code, 400)
		self.assertEqual(self.site.user(OWNER)["language"], "en")
		self.assertEqual(self.site.user(OWNER)["time_zone"], "Europe/London")

	def test_read_own_profile_returns_keycloak_account_page(self):
		self.make_site()
		reply = self.call("get_my_profile", {})
		self.assertEqual(reply["user"], OWNER)
		self.assertEqual(reply["language"], "en")
		self.assertEqual(reply["account_url"], f"{ISSUER}/account")


class TestCCP245EmailRefused(ProfileTest):
	"""CC-P245-B: the server refuses an e-mail change and changes nothing."""

	def test_email_change_is_refused(self):
		self.make_site()
		with self.assertRaises(self.exceptions.EmailChangeNotAllowed) as caught:
			self.call("update_my_profile", {"email": "cc-p245.yeni@example.test", "language": "tr"})

		self.assertEqual(caught.exception.http_status_code, 400)
		self.assertEqual(self.site.user(OWNER)["email"], OWNER)
		# The whole request is refused. The language in the same body is not saved either.
		self.assertEqual(self.site.user(OWNER)["language"], "en")

	def test_other_unknown_field_is_refused(self):
		self.make_site()
		with self.assertRaises(self.exceptions.InvalidInput):
			self.call("update_my_profile", {"role_profiles": ["System Manager"]})


class TestCCP245OtherUserForbidden(ProfileTest):
	"""CC-P245-C: changing another person's profile gets 403."""

	def test_update_of_another_profile_gets_403(self):
		self.make_site(session_user=OWNER)
		with self.assertRaises(ForbiddenError) as caught:
			self.call("update_my_profile", {"user": OTHER, "language": "tr"})

		self.assertEqual(caught.exception.http_status_code, 403)
		self.assertEqual(self.site.user(OTHER)["language"], "en")
		self.assertEqual(self.site.user(OWNER)["language"], "en")

	def test_read_and_notifications_of_another_user_get_403(self):
		self.make_site(session_user=OWNER)
		for endpoint, body in (
			("get_my_profile", {"user": OTHER}),
			("get_my_notification_settings", {"user": OTHER}),
			("update_my_notification_settings", {"user": OTHER, "enable_email_mention": False}),
		):
			with self.subTest(endpoint=endpoint), self.assertRaises(ForbiddenError):
				self.call(endpoint, body)
		self.assertNotIn(OTHER, self.site.tables["Notification Settings"])

	def test_naming_oneself_is_allowed(self):
		self.make_site(session_user=OWNER)
		self.call("update_my_profile", {"user": OWNER, "language": "tr"})
		self.assertEqual(self.site.user(OWNER)["language"], "tr")


class TestCCP245NotificationSettings(ProfileTest):
	"""The user reads and changes their own notification switches."""

	def test_new_user_reads_defaults_and_changes_one_switch(self):
		self.make_site()
		reply = self.call("get_my_notification_settings", {})
		self.assertTrue(reply["enable_email_notifications"])
		self.assertEqual(reply["account_url"], f"{ISSUER}/account")

		reply = self.call("update_my_notification_settings", {"enable_email_mention": False})
		self.assertFalse(reply["enable_email_mention"])
		self.assertTrue(reply["enable_email_assignment"])
		self.assertEqual(self.site.tables["Notification Settings"][OWNER]["enable_email_mention"], 0)

	def test_non_boolean_switch_is_refused(self):
		self.make_site()
		with self.assertRaises(self.exceptions.InvalidInput):
			self.call("update_my_notification_settings", {"enable_email_mention": "maybe"})


if __name__ == "__main__":
	unittest.main()
