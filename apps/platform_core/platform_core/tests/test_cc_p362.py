# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
# Turkish date assertions intentionally contain the dotless letter.
"""CC-P362: store and delete browser web push subscriptions and deliver via a provider interface.

Expected behaviour comes from task CC-P362 and `contracts/platform_core-notifications.openapi.yaml`:

- Web push is disabled by default; a member without an active subscription receives no push message.
- CC-P362-A: a member enables web push. The browser subscription is stored and notifications reach
  the configured web push provider.
- CC-P362-B: a member disables web push. The stored subscription is deleted and no push notification
  is sent afterwards.

Each test opens its own isolated `cc-p362` trial site in memory with a fake Press client and a fake
web push provider (`FakeWebPushProvider`). No request leaves the process.
"""

from __future__ import annotations

import base64
import csv
import html
import importlib
import inspect
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

TRANSLATION_CSV = APP_ROOT / "platform_core" / "translations" / "tr.csv"
SAMPLE_ENDPOINT = "https://push.cc-p362.example.test/v1/subscriptions/browser-1"
SECOND_ENDPOINT = "https://push.cc-p362.example.test/v1/subscriptions/browser-2"
SAMPLE_P256DH = (
	base64.urlsafe_b64encode(b"\x04" + b"cc-p362-p256dh-public" * 3 + b"1").decode("ascii").rstrip("=")
)
SAMPLE_AUTH = base64.urlsafe_b64encode(b"cc-p362-auth-16b").decode("ascii").rstrip("=")
SAMPLE_VAPID_PUBLIC_KEY = (
	base64.urlsafe_b64encode(b"\x04" + b"cc-p362-vapid-public-" * 3 + b"1").decode("ascii").rstrip("=")
)
SAMPLE_DUE_DATE = date(2026, 12, 27)
PRESS_BASE = "https://press.cc-p362.example.test"
PRESS_BEARER = "cc-p362-sample-bearer"


def _load_turkish_catalog() -> dict[tuple[str, str], str]:
	catalog: dict[tuple[str, str], str] = {}
	with TRANSLATION_CSV.open(encoding="utf-8-sig", newline="") as handle:
		for row in csv.reader(handle):
			if len(row) >= 3:
				source_text, translated_text, context_name = row[0], row[1], row[2]
				catalog[(source_text, context_name)] = translated_text
	return catalog


class ForbiddenError(PermissionError):
	"""Stands in for `frappe.PermissionError` (HTTP 403)."""

	http_status_code = 403


class TrialValidationError(ValueError):
	"""Stands in for `frappe.ValidationError` (HTTP 417 unless subclassed)."""

	http_status_code = 417


class TrialDoesNotExistError(LookupError):
	"""Stands in for `frappe.DoesNotExistError` (HTTP 404)."""

	http_status_code = 404


class TrialDuplicateEntryError(RuntimeError):
	"""Stands in for `frappe.DuplicateEntryError`."""


class AttributeDict(dict):
	"""Dictionary with attribute access matching `frappe._dict`."""

	def __getattr__(self, key: str):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def __setattr__(self, key: str, entry) -> None:
		self[key] = entry


class FakePressResponse:
	"""In-memory HTTP response returned by `FakePressClient`."""

	def __init__(self, status_code: int, payload: dict):
		self.status_code = status_code
		self._payload = payload

	def json(self) -> dict:
		return self._payload


class FakePressClient:
	"""Fake Press HTTP client for the `cc-p362` trial site."""

	def __init__(self, notifications: list[dict] | None = None):
		self.notifications = list(notifications or [])
		self.calls: list[dict] = []

	def __call__(self, url: str, **request_kwargs) -> FakePressResponse:
		self.calls.append({"url": url, **request_kwargs})
		return FakePressResponse(200, {"message": list(self.notifications)})


class TrialDocument(SimpleNamespace):
	"""In-memory document stand-in supporting `insert` and `save`."""

	def __init__(self, site: CcP362TrialSite, doctype: str, **fields):
		super().__init__(**fields)
		self._site = site
		self._doctype = doctype

	def insert(self, ignore_permissions: bool = False, set_name: str | None = None):
		record_name = set_name or getattr(self, "subscription_key", None) or getattr(self, "name", None)
		if not record_name:
			self._site.sequence += 1
			record_name = f"{self._doctype}-{self._site.sequence}"
		table = self._site.tables.setdefault(self._doctype, {})
		if record_name in table:
			raise TrialDuplicateEntryError(record_name)
		self.name = record_name
		if not getattr(self, "creation", None):
			self.creation = "2026-12-27 10:00:00"
		table[record_name] = self._exported_row()
		return self

	def save(self, ignore_permissions: bool = False):
		table = self._site.tables.setdefault(self._doctype, {})
		table[self.name] = self._exported_row()
		return self

	def _exported_row(self) -> dict:
		return {
			field_name: field_val
			for field_name, field_val in vars(self).items()
			if not field_name.startswith("_")
		}


def _matches_filters(row: dict, filters) -> bool:
	if filters is None:
		return True
	if isinstance(filters, str):
		return row.get("name") == filters
	for field_name, expected in filters.items():
		actual = row.get(field_name)
		if isinstance(expected, (list, tuple)) and len(expected) == 2 and expected[0] == "in":
			if actual not in expected[1]:
				return False
		elif actual != expected:
			return False
	return True


class CcP362TrialSite:
	"""Isolated `cc-p362` trial site with fake Press client and fake web push provider."""

	def __init__(
		self,
		*,
		site_name: str = "cc-p362.example.test",
		organization: str = "cc-p362-company",
		provider_setting: object = "fake",
	):
		self.site_name = site_name
		self.sequence = 0
		self.turkish_catalog = _load_turkish_catalog()
		self.press = FakePressClient(
			[
				{
					"name": "PN-362",
					"title": "CC-P362 Press Maintenance Notice",
					"read": 0,
					"creation": "2026-12-27 09:30:00",
				}
			]
		)
		self.conf: dict[str, object] = {
			"keycloak_organization_id": organization,
			"press_subscription_url": PRESS_BASE,
			"press_notification_token": PRESS_BEARER,
			"web_push_vapid_public_key": SAMPLE_VAPID_PUBLIC_KEY,
		}
		if provider_setting is not None:
			self.conf["web_push_provider"] = provider_setting
		self.tables: dict[str, dict[str, dict]] = {
			"User": {},
			"Notification Settings": {},
			"Notification Log": {},
			"Email Queue": {},
			"PLT Organization Membership": {},
			"PLT Web Push Subscription": {},
		}
		self.readable_records: dict[tuple[str, str], set[str]] = {}
		self.email_outbox: list[dict] = []
		self.frappe = self._build_frappe()

	def add_member(
		self,
		email: str,
		*,
		language: str = "tr",
		enabled: int = 1,
		organization: str | None = "cc-p362-company",
		in_app_enabled: int = 1,
		email_enabled: int = 0,
	) -> None:
		self.tables["User"][email] = {"name": email, "email": email, "language": language, "enabled": enabled}
		self.tables["Notification Settings"][email] = {
			"name": email,
			"enabled": in_app_enabled,
			"enable_email_notifications": email_enabled,
		}
		if organization:
			membership_name = f"MEM-{email}-{organization}"
			self.tables["PLT Organization Membership"][membership_name] = {
				"name": membership_name,
				"user": email,
				"organization": organization,
				"status": "active",
			}

	def grant_record_read(self, doctype: str, docname: str, *members: str) -> None:
		readers = self.readable_records.setdefault((doctype, docname), set())
		readers.update(members)

	def sign_in(self, user: str) -> None:
		self.frappe.session.user = user

	def call_endpoint(self, endpoint_fn, **payload):
		"""Invoke an HTTP endpoint the way Frappe's RPC dispatcher passes `form_dict` and signature args."""
		self.frappe.form_dict = dict(payload)
		accepted = set(inspect.signature(endpoint_fn).parameters)
		call_kwargs = {key: val for key, val in payload.items() if key in accepted}
		return endpoint_fn(**call_kwargs)

	def _translate(self, source_text: str, lang: str | None = None, context: str | None = None) -> str:
		chosen_lang = (lang or "en").partition("-")[0].lower()
		if chosen_lang == "tr":
			return self.turkish_catalog.get((source_text, context or ""), source_text)
		return source_text

	def _throw(self, message: str, exc=TrialValidationError):
		if isinstance(exc, type) and issubclass(exc, BaseException):
			raise exc(message)
		raise exc

	def _db_exists(self, doctype: str, filters=None):
		for row_name, row in self.tables.get(doctype, {}).items():
			if _matches_filters(row, filters):
				return row_name
		return None

	def _db_count(self, doctype: str, filters=None) -> int:
		return sum(1 for row in self.tables.get(doctype, {}).values() if _matches_filters(row, filters))

	def _db_get_value(self, doctype: str, filters, fieldname="name", as_dict: bool = False, **extra_options):
		if extra_options and "for_update" not in extra_options:
			pass
		for row in self.tables.get(doctype, {}).values():
			if _matches_filters(row, filters):
				if isinstance(fieldname, (list, tuple)):
					if as_dict:
						return AttributeDict({field: row.get(field) for field in fieldname})
					return tuple(row.get(field) for field in fieldname)
				if as_dict:
					return AttributeDict({fieldname: row.get(fieldname)})
				return row.get(fieldname)
		return None

	def _db_set_value(self, doctype: str, filters, fieldname, new_value=None, update_modified: bool = True):
		updates = fieldname if isinstance(fieldname, dict) else {fieldname: new_value}
		for row in self.tables.get(doctype, {}).values():
			if _matches_filters(row, filters):
				row.update(updates)

	def _db_delete(self, doctype: str, filters=None) -> None:
		table = self.tables.get(doctype, {})
		matching_names = [row_name for row_name, row in table.items() if _matches_filters(row, filters)]
		for row_name in matching_names:
			del table[row_name]

	def _get_all(
		self,
		doctype: str,
		filters=None,
		fields=None,
		order_by: str | None = None,
		limit: int | None = None,
		pluck: str | None = None,
	):
		rows = [dict(row) for row in self.tables.get(doctype, {}).values() if _matches_filters(row, filters)]
		if order_by == "creation desc":
			rows.sort(key=lambda row: str(row.get("creation") or ""), reverse=True)
		elif order_by == "creation asc":
			rows.sort(key=lambda row: str(row.get("creation") or ""))
		if limit:
			rows = rows[:limit]
		if pluck:
			return [row.get(pluck) for row in rows]
		if fields:
			return [AttributeDict({field: row.get(field) for field in fields}) for row in rows]
		return [AttributeDict(row) for row in rows]

	def _new_doc(self, doctype: str) -> TrialDocument:
		return TrialDocument(self, doctype)

	def _get_doc(self, arg1, arg2=None) -> TrialDocument:
		if isinstance(arg1, dict):
			payload = dict(arg1)
			doctype = payload.pop("doctype")
			return TrialDocument(self, doctype, **payload)
		row = self.tables.get(arg1, {}).get(arg2)
		if row is None:
			raise TrialDoesNotExistError(f"{arg1}: {arg2}")
		return TrialDocument(self, arg1, **row)

	def _has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
		active_user = user or self.frappe.session.user
		if ptype != "read" or not active_user or active_user == "Guest":
			return False
		docname = doc if isinstance(doc, str) else getattr(doc, "name", "")
		return active_user in self.readable_records.get((doctype, str(docname)), set())

	def _sendmail(self, **mail_kwargs) -> None:
		self.email_outbox.append(dict(mail_kwargs))
		self.sequence += 1
		queue_name = f"EQ-{self.sequence}"
		self.tables["Email Queue"][queue_name] = {
			"name": queue_name,
			"message_id": mail_kwargs.get("message_id"),
		}

	def _make_notification_logs(self, entry, recipients) -> None:
		raw_entry = dict(entry)
		raw_entry.pop("dedupe_on", None)
		for member in recipients:
			self.sequence += 1
			log_name = f"NL-{self.sequence}"
			self.tables["Notification Log"][log_name] = {
				"name": log_name,
				"for_user": member,
				"read": 0,
				"creation": "2026-12-27 10:05:00",
				**raw_entry,
			}

	def _build_frappe(self) -> types.ModuleType:
		frappe_mod = types.ModuleType("frappe")
		local_ctx = SimpleNamespace(
			site=self.site_name,
			response=AttributeDict(),
			lang="tr",
		)
		frappe_mod.__dict__.update(
			{
				"PermissionError": ForbiddenError,
				"AuthenticationError": ForbiddenError,
				"ValidationError": TrialValidationError,
				"DoesNotExistError": TrialDoesNotExistError,
				"DuplicateEntryError": TrialDuplicateEntryError,
				"_dict": AttributeDict,
				"_": self._translate,
				"throw": self._throw,
				"whitelist": lambda *_args, **_kwargs: lambda fn: fn,
				"conf": self.conf,
				"local": local_ctx,
				"response": local_ctx.response,
				"flags": SimpleNamespace(read_only=False),
				"session": SimpleNamespace(user="Guest"),
				"form_dict": {},
				"get_hooks": lambda _hook_name: [],
				"get_roles": lambda *_args, **_kwargs: ["Website User"],
				"has_permission": self._has_permission,
				"sendmail": self._sendmail,
				"new_doc": self._new_doc,
				"get_doc": self._get_doc,
				"get_all": self._get_all,
				"clear_last_message": lambda: None,
				"logger": lambda *_args, **_kwargs: SimpleNamespace(
					info=lambda *_a, **_k: None,
					warning=lambda *_a, **_k: None,
				),
				"utils": SimpleNamespace(escape_html=html.escape),
				"db": SimpleNamespace(
					exists=self._db_exists,
					count=self._db_count,
					get_value=self._db_get_value,
					get_single_value=lambda _dt, _field: "tr",
					set_value=self._db_set_value,
					delete=self._db_delete,
					get_all=self._get_all,
				),
				"get_attr": self._get_attr,
			}
		)
		return frappe_mod

	def _get_attr(self, dotted_path: str):
		module_path, _dot, attr_name = dotted_path.rpartition(".")
		return getattr(importlib.import_module(module_path), attr_name)

	def activate(self, test_case: unittest.TestCase) -> SimpleNamespace:
		rate_limiter_mod = types.ModuleType("frappe.rate_limiter")
		rate_limiter_mod.rate_limit = lambda *_args, **_kwargs: lambda fn: fn

		desk_pkg = types.ModuleType("frappe.desk")
		doctype_pkg = types.ModuleType("frappe.desk.doctype")
		notif_log_pkg = types.ModuleType("frappe.desk.doctype.notification_log")
		notif_log_mod = types.ModuleType("frappe.desk.doctype.notification_log.notification_log")
		notif_log_mod.make_notification_logs = self._make_notification_logs

		werkzeug_pkg = types.ModuleType("werkzeug")
		werkzeug_wrappers = types.ModuleType("werkzeug.wrappers")
		werkzeug_wrappers.Response = object

		api_pkg = types.ModuleType("platform_core.api")
		api_pkg.__path__ = [str(APP_ROOT / "platform_core" / "api")]

		patched_modules = {
			"frappe": self.frappe,
			"frappe.rate_limiter": rate_limiter_mod,
			"frappe.desk": desk_pkg,
			"frappe.desk.doctype": doctype_pkg,
			"frappe.desk.doctype.notification_log": notif_log_pkg,
			"frappe.desk.doctype.notification_log.notification_log": notif_log_mod,
		}
		if "platform_core.api" not in sys.modules:
			patched_modules["platform_core.api"] = api_pkg
		if "werkzeug" not in sys.modules:
			patched_modules["werkzeug"] = werkzeug_pkg
			patched_modules["werkzeug.wrappers"] = werkzeug_wrappers

		test_case.enterContext(patch.dict(sys.modules, patched_modules))

		for mod_name in (
			"platform_core.web_push",
			"platform_core.api.web_push",
			"platform_core.notification_email",
			"platform_core.notification_inbox",
		):
			sys.modules.pop(mod_name, None)

		web_push_mod = importlib.import_module("platform_core.web_push")
		web_push_api = importlib.import_module("platform_core.api.web_push")
		notification_email_mod = importlib.import_module("platform_core.notification_email")
		notification_inbox_mod = importlib.import_module("platform_core.notification_inbox")
		notification_inbox_mod.PRESS_HTTP_GET = self.press
		web_push_mod.reset_fake_provider()

		return SimpleNamespace(
			web_push=web_push_mod,
			api=web_push_api,
			notification_email=notification_email_mod,
			notification_inbox=notification_inbox_mod,
		)


class TestCCP362WebPushEndpointsAndDelivery(unittest.TestCase):
	"""Acceptance and security tests for CC-P362 on isolated `cc-p362` trial sites."""

	MEMBER = "uye@cc-p362.example.test"
	OTHER_MEMBER = "diger@cc-p362.example.test"
	OUTSIDER = "yabanci@other.example.test"

	def setUp(self) -> None:
		self.site = CcP362TrialSite()
		self.site.add_member(self.MEMBER, language="tr")
		self.site.add_member(self.OTHER_MEMBER, language="en")
		self.site.add_member(self.OUTSIDER, language="tr", organization="another-company")
		self.site.grant_record_read("ToDo", "CC-P362-TASK-1", self.MEMBER, self.OTHER_MEMBER, self.OUTSIDER)
		self.modules = self.site.activate(self)

	def test_push_is_disabled_by_default_and_sends_nothing(self) -> None:
		self.site.sign_in(self.MEMBER)

		status = self.site.call_endpoint(self.modules.api.get_web_push_status)
		self.assertEqual(
			status,
			{
				"enabled": False,
				"subscribed": False,
				"subscriptions": [],
				"vapid_public_key": SAMPLE_VAPID_PUBLIC_KEY,
			},
		)

		delivery = self.modules.notification_email.deliver_notification(
			recipient=self.MEMBER,
			event_key="p362-off",
			event_type="assignment",
			notification=self.modules.notification_email.TASK_ASSIGNED,
			args={"title": "Onay Bekleyen Belge", "due_date": SAMPLE_DUE_DATE},
			record=("ToDo", "CC-P362-TASK-1"),
		)
		self.assertNotIn("web_push", delivery.allowed_channels)
		self.assertNotIn("web_push", delivery.delivered_channels)
		fake_provider = self.modules.web_push.fake_provider()
		self.assertEqual(fake_provider.deliveries, [])

	def test_cc_p362_a_user_enables_push_subscription_is_stored_and_receives_push(self) -> None:
		"""CC-P362-A: User turns push on. Expected: subscription is stored (and receives push via fake provider)."""
		self.site.sign_in(self.MEMBER)

		saved = self.site.call_endpoint(
			self.modules.api.save_web_push_subscription,
			endpoint=SAMPLE_ENDPOINT,
			keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
		)
		self.assertEqual(
			saved,
			{
				"enabled": True,
				"subscribed": True,
				"endpoint": SAMPLE_ENDPOINT,
			},
		)

		stored_rows = list(self.site.tables["PLT Web Push Subscription"].values())
		self.assertEqual(len(stored_rows), 1)
		self.assertEqual(stored_rows[0]["user"], self.MEMBER)
		self.assertEqual(stored_rows[0]["endpoint"], SAMPLE_ENDPOINT)
		self.assertEqual(stored_rows[0]["p256dh_key"], SAMPLE_P256DH)
		self.assertEqual(stored_rows[0]["auth_key"], SAMPLE_AUTH)
		self.assertEqual(stored_rows[0]["enabled"], 1)

		status = self.site.call_endpoint(self.modules.api.get_web_push_status)
		self.assertTrue(status["enabled"])
		self.assertTrue(status["subscribed"])
		self.assertEqual(len(status["subscriptions"]), 1)
		self.assertEqual(status["subscriptions"][0]["endpoint"], SAMPLE_ENDPOINT)
		self.assertNotIn("p256dh_key", status["subscriptions"][0])
		self.assertNotIn("auth_key", status["subscriptions"][0])

		# Dispatch a notification and verify it goes through the fake web push provider in Turkish.
		delivery = self.modules.notification_email.deliver_notification(
			recipient=self.MEMBER,
			event_key="p362-a1",
			event_type="assignment",
			notification=self.modules.notification_email.TASK_ASSIGNED,
			args={"title": "Sozlesme Onayi", "due_date": SAMPLE_DUE_DATE},
			record=("ToDo", "CC-P362-TASK-1"),
		)
		self.assertIn("web_push", delivery.allowed_channels)
		self.assertIn("web_push", delivery.delivered_channels)

		fake_provider = self.modules.web_push.fake_provider()
		self.assertEqual(len(fake_provider.deliveries), 1)
		sent_subscription, sent_message = fake_provider.deliveries[0]
		self.assertEqual(sent_subscription.endpoint, SAMPLE_ENDPOINT)
		self.assertEqual(sent_subscription.user, self.MEMBER)
		self.assertEqual(sent_message.recipient, self.MEMBER)
		self.assertEqual(sent_message.locale, "tr")
		self.assertEqual(sent_message.title, "Yeni iş: Sozlesme Onayi")
		self.assertIn("27 Aralık 2026", sent_message.body)
		self.assertEqual(sent_message.record_type, "ToDo")
		self.assertEqual(sent_message.record_name, "CC-P362-TASK-1")

		# Fake Press client on the cc-p362 trial site serves Press inbox items without network access.
		inbox_listing = self.modules.notification_inbox.list_notifications()
		self.assertTrue(inbox_listing["press_available"])
		self.assertEqual(len(self.site.press.calls), 1)

	def test_cc_p362_b_user_disables_push_subscription_is_deleted_and_no_push_is_sent(self) -> None:
		"""CC-P362-B: User turns push off. Expected: subscription is deleted and no notification goes out."""
		self.site.sign_in(self.MEMBER)
		self.site.call_endpoint(
			self.modules.api.save_web_push_subscription,
			endpoint=SAMPLE_ENDPOINT,
			keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
		)
		self.assertEqual(len(self.site.tables["PLT Web Push Subscription"]), 1)

		removed = self.site.call_endpoint(self.modules.api.delete_web_push_subscription)
		self.assertEqual(
			removed,
			{
				"enabled": False,
				"subscribed": False,
				"deleted": 1,
			},
		)
		self.assertEqual(self.site.tables["PLT Web Push Subscription"], {})

		status = self.site.call_endpoint(self.modules.api.get_web_push_status)
		self.assertFalse(status["enabled"])
		self.assertFalse(status["subscribed"])
		self.assertEqual(status["subscriptions"], [])

		delivery = self.modules.notification_email.deliver_notification(
			recipient=self.MEMBER,
			event_key="p362-b1",
			event_type="assignment",
			notification=self.modules.notification_email.TASK_ASSIGNED,
			args={"title": "Kapatma Sonrasi", "due_date": SAMPLE_DUE_DATE},
			record=("ToDo", "CC-P362-TASK-1"),
		)
		self.assertNotIn("web_push", delivery.allowed_channels)
		self.assertNotIn("web_push", delivery.delivered_channels)
		self.assertEqual(self.modules.web_push.fake_provider().deliveries, [])

	def test_guest_and_cross_user_access_are_refused(self) -> None:
		# Guest cannot read, save, or delete.
		self.site.sign_in("Guest")
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(self.modules.api.get_web_push_status)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.save_web_push_subscription,
				endpoint=SAMPLE_ENDPOINT,
				keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
			)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(self.modules.api.delete_web_push_subscription)

		# Member saves their own subscription.
		self.site.sign_in(self.MEMBER)
		self.site.call_endpoint(
			self.modules.api.save_web_push_subscription,
			endpoint=SAMPLE_ENDPOINT,
			keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
		)

		# Another member cannot pass `user` naming MEMBER, overwrite MEMBER's endpoint, or delete it.
		self.site.sign_in(self.OTHER_MEMBER)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(self.modules.api.get_web_push_status, user=self.MEMBER)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.save_web_push_subscription,
				user=self.MEMBER,
				endpoint=SECOND_ENDPOINT,
				keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
			)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.save_web_push_subscription,
				endpoint=SAMPLE_ENDPOINT,
				keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
			)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.delete_web_push_subscription,
				user=self.MEMBER,
			)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.delete_web_push_subscription,
				endpoint=SAMPLE_ENDPOINT,
			)
		self.assertEqual(len(self.site.tables["PLT Web Push Subscription"]), 1)

	def test_non_company_member_and_unpermitted_record_are_refused(self) -> None:
		# Outsider belongs to another company, not this site's `cc-p362-company`.
		self.site.sign_in(self.OUTSIDER)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.save_web_push_subscription,
				endpoint=SAMPLE_ENDPOINT,
				keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
			)
		self.assertEqual(self.site.tables["PLT Web Push Subscription"], {})

		# Active member without read access to a confidential record receives no push notification.
		self.site.sign_in(self.MEMBER)
		self.site.call_endpoint(
			self.modules.api.save_web_push_subscription,
			endpoint=SAMPLE_ENDPOINT,
			keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
		)
		delivery = self.modules.notification_email.deliver_notification(
			recipient=self.MEMBER,
			event_key="p362-deny",
			event_type="assignment",
			notification=self.modules.notification_email.TASK_ASSIGNED,
			args={"title": "Gizli Kayit", "due_date": SAMPLE_DUE_DATE},
			record=("ToDo", "CC-P362-UNREADABLE"),
		)
		self.assertEqual(delivery.reason_code, "ACCESS_DENIED")
		self.assertEqual(delivery.delivered_channels, ())
		self.assertEqual(self.modules.web_push.fake_provider().deliveries, [])

	def test_disallowed_urls_and_invalid_keys_are_rejected(self) -> None:
		self.site.sign_in(self.MEMBER)
		disallowed_endpoints = (
			"http://push.cc-p362.example.test/v1/plain-http",
			"https://127.0.0.1/v1/loopback",
			"https://10.0.0.8/v1/private",
			"https://localhost/v1/local",
			"https://sub.localhost/v1/local",
			"https://user:pass@push.cc-p362.example.test/v1/creds",
		)
		for bad_endpoint in disallowed_endpoints:
			with self.subTest(endpoint=bad_endpoint):
				with self.assertRaises(TrialValidationError):
					self.site.call_endpoint(
						self.modules.api.save_web_push_subscription,
						endpoint=bad_endpoint,
						keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
					)

		with self.assertRaises(TrialValidationError):
			self.site.call_endpoint(
				self.modules.api.save_web_push_subscription,
				endpoint=SAMPLE_ENDPOINT,
				keys={"p256dh": "short", "auth": SAMPLE_AUTH},
			)
		self.assertEqual(self.site.tables["PLT Web Push Subscription"], {})

	def test_constructor_injected_provider_deduplication_and_expired_cleanup(self) -> None:
		custom_provider = self.modules.web_push.FakeWebPushProvider()
		store = self.modules.web_push.FrappeWebPushStore(self.site.frappe.db, self.site.frappe.new_doc)
		service = self.modules.web_push.WebPushService(
			store=store,
			provider_factory=lambda: custom_provider,
			conf_reader=lambda: self.site.conf,
		)
		service.subscribe(
			self.MEMBER,
			endpoint=SAMPLE_ENDPOINT,
			p256dh=SAMPLE_P256DH,
			auth=SAMPLE_AUTH,
		)
		# Saving the same endpoint again updates keys without duplicating rows.
		service.subscribe(
			self.MEMBER,
			endpoint=SAMPLE_ENDPOINT,
			p256dh=SAMPLE_P256DH,
			auth=SAMPLE_AUTH,
		)
		self.assertEqual(len(self.site.tables["PLT Web Push Subscription"]), 1)

		channel = self.modules.web_push.WebPushChannel(service)
		first_sent = channel.deliver(
			recipient=self.MEMBER,
			delivery_id="notification-dedupe-1@cc-p362.example.test",
			subject="Deduplicated push",
			message="First delivery",
			locale="tr",
			record=("ToDo", "CC-P362-TASK-1"),
		)
		repeat_sent = channel.deliver(
			recipient=self.MEMBER,
			delivery_id="notification-dedupe-1@cc-p362.example.test",
			subject="Deduplicated push",
			message="Duplicate delivery",
			locale="tr",
			record=("ToDo", "CC-P362-TASK-1"),
		)
		self.assertTrue(first_sent)
		self.assertFalse(repeat_sent)
		self.assertEqual(len(custom_provider.deliveries), 1)

		# When a provider reports 410 Gone (expired browser subscription), the stale row is removed.
		custom_provider.mark_expired(SAMPLE_ENDPOINT)
		expired_sent = channel.deliver(
			recipient=self.MEMBER,
			delivery_id="notification-expired-2@cc-p362.example.test",
			subject="Expired subscription check",
			message="Should prune stale row",
			locale="tr",
		)
		self.assertFalse(expired_sent)
		self.assertEqual(self.site.tables["PLT Web Push Subscription"], {})


if __name__ == "__main__":
	unittest.main()
