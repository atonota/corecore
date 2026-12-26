# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
# Turkish date assertions intentionally contain the dotless letter.
"""CC-192: enforce recipient channel preferences and select event-matched queues.

Each test creates its own isolated cc-192 arena (distinct site, company, users, Notification Settings,
in-app Notification Log store, Email Queue, and background worker queues) and calls the real product
entry points in `platform_core.notification_email`. No message is ever transmitted to a real recipient.
"""

from __future__ import annotations

import csv
import html
import importlib
import importlib.util
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
TRANSLATION_CSV = APP_ROOT / "platform_core" / "translations" / "tr.csv"
DUE_DAY = date(2026, 11, 27)
SAMPLE_TASK_TITLE = "Sozlesme Kontrolu"


def _load_turkish_catalog() -> dict[tuple[str, str], str]:
	catalog: dict[tuple[str, str], str] = {}
	with TRANSLATION_CSV.open(encoding="utf-8-sig", newline="") as handle:
		for row in csv.reader(handle):
			if len(row) >= 3:
				source_text, translated_text, context_name = row[0], row[1], row[2]
				catalog[(source_text, context_name)] = translated_text
	return catalog


TURKISH_CATALOG = _load_turkish_catalog()


class _AttributeDict(dict):
	"""Minimal dictionary with attribute access matching frappe._dict."""

	def __getattr__(self, key: str):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def __setattr__(self, key: str, entry) -> None:
		self[key] = entry


def _install_frappe_boundary_if_missing() -> None:
	if "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None:
		return

	class StandInValidationError(ValueError):
		pass

	class StandInPermissionError(PermissionError):
		pass

	class StandInDoesNotExistError(LookupError):
		pass

	def raise_validation(message: str, exc_type=StandInValidationError):
		raise exc_type(message)

	frappe_module = types.ModuleType("frappe")
	frappe_module.ValidationError = StandInValidationError
	frappe_module.PermissionError = StandInPermissionError
	frappe_module.DoesNotExistError = StandInDoesNotExistError
	frappe_module._dict = _AttributeDict
	frappe_module.throw = raise_validation
	frappe_module._ = lambda text, **_options: text
	frappe_module.get_hooks = lambda key: []
	frappe_module.conf = {}
	frappe_module.local = SimpleNamespace(site="standin.localhost")
	frappe_module.db = SimpleNamespace(
		exists=lambda *_args, **_kwargs: False,
		get_value=lambda *_args, **_kwargs: None,
		get_single_value=lambda *_args, **_kwargs: None,
	)
	frappe_module.utils = SimpleNamespace(escape_html=html.escape)
	frappe_module.has_permission = lambda *_args, **_kwargs: False
	frappe_module.sendmail = lambda **_kwargs: None
	frappe_module.enqueue = lambda *_args, **_kwargs: None
	frappe_module.clear_last_message = lambda: None

	desk_pkg = types.ModuleType("frappe.desk")
	doctype_pkg = types.ModuleType("frappe.desk.doctype")
	notif_log_pkg = types.ModuleType("frappe.desk.doctype.notification_log")
	notif_log_mod = types.ModuleType("frappe.desk.doctype.notification_log.notification_log")
	notif_log_mod.make_notification_logs = lambda *_args, **_kwargs: None

	sys.modules.update(
		{
			"frappe": frappe_module,
			"frappe.desk": desk_pkg,
			"frappe.desk.doctype": doctype_pkg,
			"frappe.desk.doctype.notification_log": notif_log_pkg,
			"frappe.desk.doctype.notification_log.notification_log": notif_log_mod,
		}
	)


if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))
_install_frappe_boundary_if_missing()
notification_email = importlib.import_module("platform_core.notification_email")


class CC192NotificationArena:
	"""Isolated cc-192 trial environment with its own site, preferences, logs, and queues."""

	def __init__(
		self,
		*,
		site_name: str,
		organization: str = "",
		tenant_language: str = "tr",
	):
		self.site_name = site_name
		self.site_config: dict[str, object] = (
			{"keycloak_organization_id": organization} if organization else {}
		)
		self.tenant_language = tenant_language
		self.users: dict[str, dict[str, object]] = {}
		self.settings: dict[str, dict[str, object]] = {}
		self.memberships: set[tuple[str, str]] = set()
		self.readable_records: dict[tuple[str, str], set[str]] = {}
		self.in_app_logs: list[dict[str, object]] = []
		self.email_queue: list[dict[str, object]] = []
		self.worker_queues: dict[str, list[dict[str, object]]] = {
			"short": [],
			"default": [],
			"long": [],
		}
		self.framework = self._build_framework()

	def add_user(
		self,
		email: str,
		*,
		language: str = "tr",
		enabled: int = 1,
		organization: str | None = None,
		in_app_enabled: int | None = 1,
		email_enabled: int | None = 1,
		extra_preferences: dict[str, object] | None = None,
	) -> None:
		self.users[email] = {"email": email, "language": language, "enabled": enabled}
		active_org = (
			organization
			if organization is not None
			else str(self.site_config.get("keycloak_organization_id") or "")
		)
		if active_org:
			self.memberships.add((email, active_org))
		prefs: dict[str, object] = {}
		if in_app_enabled is not None:
			prefs["enabled"] = in_app_enabled
		if email_enabled is not None:
			prefs["enable_email_notifications"] = email_enabled
		if extra_preferences:
			prefs.update(extra_preferences)
		if prefs:
			self.settings[email] = prefs

	def grant_record_read(self, doctype: str, docname: str, *readers: str) -> None:
		allowed = self.readable_records.setdefault((doctype, docname), set())
		allowed.update(readers)

	def _translate(self, source_text: str, lang: str | None = None, context: str | None = None) -> str:
		effective_lang = (lang or self.tenant_language or "en").partition("-")[0].lower()
		if effective_lang == "tr":
			return TURKISH_CATALOG.get((source_text, context or ""), source_text)
		return source_text

	def _db_exists(self, doctype: str, filters) -> bool:
		if doctype == "Email Queue" and isinstance(filters, dict):
			wanted_id = filters.get("message_id")
			return any(queued.get("message_id") == wanted_id for queued in self.email_queue)
		if doctype == "Notification Log" and isinstance(filters, dict):
			return any(
				all(entry.get(field) == expected for field, expected in filters.items())
				for entry in self.in_app_logs
			)
		if doctype == "PLT Organization Membership" and isinstance(filters, dict):
			if filters.get("status") != "active":
				return False
			return (str(filters.get("user")), str(filters.get("organization"))) in self.memberships
		return False

	def _db_get_value(self, doctype: str, record_name: str, fieldname: str):
		if doctype == "User":
			account = self.users.get(record_name)
			return None if account is None else account.get(fieldname)
		if doctype == "Notification Settings":
			prefs = self.settings.get(record_name)
			return None if prefs is None else prefs.get(fieldname)
		return None

	def _db_get_single_value(self, doctype: str, fieldname: str):
		if doctype == "System Settings" and fieldname == "language":
			return self.tenant_language
		return None

	def _has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
		if ptype != "read" or not user:
			return False
		docname = doc if isinstance(doc, str) else getattr(doc, "name", "")
		return user in self.readable_records.get((doctype, str(docname)), set())

	def _queue_email(self, **mail_fields) -> None:
		# Stored in the local Email Queue double only; never transmitted over SMTP.
		self.email_queue.append(dict(mail_fields))

	def _make_notification_logs(self, log_doc, recipients) -> None:
		raw_entry = dict(log_doc)
		dedupe_fields = raw_entry.pop("dedupe_on", None) or []
		for recipient in recipients:
			account = self.users.get(recipient)
			if not account or not account.get("enabled"):
				continue
			prefs = self.settings.get(recipient, {})
			if prefs.get("enabled", 1) in (0, False):
				continue
			if dedupe_fields:
				filters = {"for_user": recipient, **{field: raw_entry.get(field) for field in dedupe_fields}}
				if self._db_exists("Notification Log", filters):
					continue
			self.in_app_logs.append({"for_user": recipient, "read": 0, **raw_entry})

	def _enqueue_job(
		self,
		method,
		queue: str = "default",
		job_id: str | None = None,
		deduplicate: bool = False,
		enqueue_after_commit: bool = False,
		**job_kwargs,
	):
		bucket = self.worker_queues[queue]
		if deduplicate and job_id and any(queued["job_id"] == job_id for queued in bucket):
			return None
		job_record = {
			"method": method,
			"queue": queue,
			"job_id": job_id,
			"deduplicate": deduplicate,
			"enqueue_after_commit": enqueue_after_commit,
			"kwargs": job_kwargs,
		}
		bucket.append(job_record)
		return job_record

	def drain_queue(self, queue_name: str) -> list:
		pending = list(self.worker_queues[queue_name])
		self.worker_queues[queue_name].clear()
		outcomes = []
		with self.activate():
			for job_record in pending:
				target = job_record["method"]
				if isinstance(target, str):
					module_path, _dot, attr_name = target.rpartition(".")
					target = getattr(importlib.import_module(module_path), attr_name)
				outcomes.append(target(**job_record["kwargs"]))
		return outcomes

	def _build_framework(self):
		class ArenaValidationError(ValueError):
			pass

		class ArenaPermissionError(PermissionError):
			pass

		class ArenaDoesNotExistError(LookupError):
			pass

		def throw_error(message: str, exc_type=ArenaValidationError):
			raise exc_type(message)

		return SimpleNamespace(
			ValidationError=ArenaValidationError,
			PermissionError=ArenaPermissionError,
			DoesNotExistError=ArenaDoesNotExistError,
			_dict=_AttributeDict,
			throw=throw_error,
			_=self._translate,
			conf=self.site_config,
			get_hooks=lambda key: [],
			local=SimpleNamespace(site=self.site_name),
			db=SimpleNamespace(
				exists=self._db_exists,
				get_value=self._db_get_value,
				get_single_value=self._db_get_single_value,
			),
			utils=SimpleNamespace(escape_html=html.escape),
			has_permission=self._has_permission,
			sendmail=self._queue_email,
			enqueue=self._enqueue_job,
			clear_last_message=lambda: None,
		)

	def activate(self):
		notif_log_mod = types.ModuleType("frappe.desk.doctype.notification_log.notification_log")
		notif_log_mod.make_notification_logs = self._make_notification_logs
		return _PatchGroup(
			patch.object(notification_email, "frappe", self.framework),
			patch.dict(
				sys.modules,
				{"frappe.desk.doctype.notification_log.notification_log": notif_log_mod},
			),
		)


class _PatchGroup:
	def __init__(self, *patches):
		self._patches = patches

	def __enter__(self):
		for active_patch in self._patches:
			active_patch.__enter__()
		return self

	def __exit__(self, exc_type, exc_val, exc_tb):
		for active_patch in reversed(self._patches):
			active_patch.__exit__(exc_type, exc_val, exc_tb)
		return False


class TestCC192ChannelPreferences(unittest.TestCase):
	"""CC-192-A and CC-192-B run in separate cc-192 arenas and share no state."""

	def test_cc_192_a_in_app_only_preference_delivers_solely_to_in_app_channel(self):
		arena_a = CC192NotificationArena(site_name="cc-192-a.localhost", organization="cc-192-org-a")
		recipient = "inapp.only@cc-192-a.example.invalid"
		arena_a.add_user(
			recipient,
			language="tr",
			in_app_enabled=1,
			email_enabled=0,
		)
		arena_a.grant_record_read("ToDo", "CC192-TASK-A", recipient)

		with arena_a.activate():
			queued = notification_email.enqueue_notification(
				recipient=recipient,
				event_key="cc-192-a-assign-1",
				event_type="assignment",
				notification=notification_email.TASK_ASSIGNED,
				args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
				record=("ToDo", "CC192-TASK-A"),
			)

		self.assertEqual(queued.allowed_channels, ("in_app",))
		self.assertEqual(queued.queue, "short")
		self.assertEqual(len(arena_a.worker_queues["short"]), 1)
		self.assertEqual(arena_a.worker_queues["default"], [])
		self.assertEqual(arena_a.worker_queues["long"], [])

		deliveries = arena_a.drain_queue("short")
		self.assertEqual(len(deliveries), 1)
		delivery = deliveries[0]
		self.assertEqual(delivery.allowed_channels, ("in_app",))
		self.assertEqual(delivery.delivered_channels, ("in_app",))
		self.assertEqual(delivery.queue, "short")

		# Message arrived only in the in-app Notification Log channel in Turkish.
		self.assertEqual(len(arena_a.in_app_logs), 1)
		in_app_entry = arena_a.in_app_logs[0]
		self.assertEqual(in_app_entry["for_user"], recipient)
		self.assertEqual(in_app_entry["type"], "Alert")
		self.assertEqual(in_app_entry["document_type"], "ToDo")
		self.assertEqual(in_app_entry["document_name"], "CC192-TASK-A")
		self.assertEqual(in_app_entry["subject"], f"Yeni iş: {SAMPLE_TASK_TITLE}")
		self.assertIn("27 Kasım 2026", str(in_app_entry["description"]))
		self.assertEqual(arena_a.email_queue, [])

		# Re-running the same event does not create a duplicate in-app notification.
		with arena_a.activate():
			repeat = notification_email.deliver_notification(
				recipient=recipient,
				event_key="cc-192-a-assign-1",
				event_type="assignment",
				notification=notification_email.TASK_ASSIGNED,
				args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
				record=("ToDo", "CC192-TASK-A"),
			)
		self.assertEqual(repeat.delivered_channels, ())
		self.assertEqual(len(arena_a.in_app_logs), 1)
		self.assertEqual(arena_a.email_queue, [])

	def test_cc_192_b_closed_email_channel_adds_nothing_to_email_queue(self):
		arena_b = CC192NotificationArena(site_name="cc-192-b.localhost", organization="cc-192-org-b")
		global_closed_user = "email.closed@cc-192-b.example.invalid"
		assignment_closed_user = "assignment.email.off@cc-192-b.example.invalid"
		arena_b.add_user(
			global_closed_user,
			language="tr",
			in_app_enabled=0,
			email_enabled=0,
		)
		arena_b.add_user(
			assignment_closed_user,
			language="tr",
			in_app_enabled=0,
			email_enabled=1,
			extra_preferences={"enable_email_assignment": 0},
		)
		arena_b.grant_record_read("ToDo", "CC192-TASK-B", global_closed_user, assignment_closed_user)

		with arena_b.activate():
			sent_direct = notification_email.send_notification(
				recipient=global_closed_user,
				event_key="cc-192-b-direct-1",
				notification=notification_email.TASK_ASSIGNED,
				args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
			)
			self.assertFalse(sent_direct)
			self.assertEqual(arena_b.email_queue, [])

			delivered_global = notification_email.deliver_notification(
				recipient=global_closed_user,
				event_key="cc-192-b-deliver-1",
				event_type="task_assigned",
				notification=notification_email.TASK_ASSIGNED,
				args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
				record=("ToDo", "CC192-TASK-B"),
			)
			queued_global = notification_email.enqueue_notification(
				recipient=global_closed_user,
				event_key="cc-192-b-enqueue-1",
				event_type="task_assigned",
				notification=notification_email.TASK_ASSIGNED,
				args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
				record=("ToDo", "CC192-TASK-B"),
			)
			delivered_feature_closed = notification_email.deliver_notification(
				recipient=assignment_closed_user,
				event_key="cc-192-b-feature-1",
				event_type="assignment",
				notification=notification_email.TASK_ASSIGNED,
				args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
				record=("ToDo", "CC192-TASK-B"),
			)

		self.assertFalse(sent_direct)
		self.assertEqual(delivered_global.allowed_channels, ())
		self.assertEqual(delivered_global.delivered_channels, ())
		self.assertEqual(queued_global.delivered_channels, ())
		self.assertEqual(delivered_feature_closed.allowed_channels, ())
		self.assertEqual(delivered_feature_closed.delivered_channels, ())
		self.assertEqual(arena_b.email_queue, [])
		self.assertEqual(arena_b.in_app_logs, [])
		self.assertEqual(arena_b.worker_queues["short"], [])
		self.assertEqual(arena_b.worker_queues["default"], [])
		self.assertEqual(arena_b.worker_queues["long"], [])

	def test_event_types_route_to_matching_queues(self):
		arena = CC192NotificationArena(site_name="cc-192-queues.localhost")
		recipient = "queues@cc-192.example.invalid"
		arena.add_user(recipient, language="tr", in_app_enabled=1, email_enabled=0)

		cases = (
			("mention", "cc-192-q-mention", "short"),
			("assignment", "cc-192-q-assignment", "short"),
			("task_assigned", "cc-192-q-task", "default"),
			("event_reminder", "cc-192-q-reminder", "default"),
			("digest", "cc-192-q-digest", "long"),
			("bulk", "cc-192-q-bulk", "long"),
		)
		with arena.activate():
			for event_kind, event_key, expected_queue in cases:
				with self.subTest(event_type=event_kind):
					outcome = notification_email.enqueue_notification(
						recipient=recipient,
						event_key=event_key,
						event_type=event_kind,
						notification=notification_email.TASK_ASSIGNED,
						args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
					)
					self.assertEqual(outcome.queue, expected_queue)

		self.assertEqual(len(arena.worker_queues["short"]), 2)
		self.assertEqual(len(arena.worker_queues["default"]), 2)
		self.assertEqual(len(arena.worker_queues["long"]), 2)

		with self.assertRaises(ValueError):
			notification_email.EventQueueSelector({"custom_event": "unsupported_queue"})

	def test_both_channels_open_delivers_to_in_app_and_email_queue(self):
		arena = CC192NotificationArena(site_name="cc-192-both.localhost", organization="cc-192-org-both")
		recipient = "both.open@cc-192.example.invalid"
		arena.add_user(recipient, language="tr", in_app_enabled=1, email_enabled=1)
		arena.grant_record_read("ToDo", "CC192-TASK-BOTH", recipient)

		with arena.activate():
			delivery = notification_email.deliver_notification(
				recipient=recipient,
				event_key="cc-192-both-1",
				event_type="task_assigned",
				notification=notification_email.TASK_ASSIGNED,
				args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
				record=("ToDo", "CC192-TASK-BOTH"),
			)

		self.assertEqual(delivery.queue, "default")
		self.assertEqual(delivery.allowed_channels, ("in_app", "email"))
		self.assertEqual(delivery.delivered_channels, ("in_app", "email"))
		self.assertEqual(len(arena.in_app_logs), 1)
		self.assertEqual(len(arena.email_queue), 1)
		self.assertEqual(arena.email_queue[0]["recipients"], [recipient])
		self.assertEqual(arena.email_queue[0]["email_headers"]["Content-Language"], "tr")
		self.assertIn("27 Kasım 2026", arena.email_queue[0]["message"])

	def test_company_and_record_permissions_block_unauthorized_recipients(self):
		arena = CC192NotificationArena(site_name="cc-192-auth.localhost", organization="cc-192-company")
		outsider = "outsider@other-company.example.invalid"
		unpermitted_member = "no.read@cc-192.example.invalid"
		disabled_member = "disabled@cc-192.example.invalid"

		arena.add_user(outsider, organization="another-company", in_app_enabled=1, email_enabled=1)
		arena.add_user(unpermitted_member, in_app_enabled=1, email_enabled=1)
		arena.add_user(disabled_member, enabled=0, in_app_enabled=1, email_enabled=1)
		arena.grant_record_read("ToDo", "CC192-CONFIDENTIAL", outsider, disabled_member)

		with arena.activate():
			for candidate in (outsider, unpermitted_member, disabled_member):
				with self.subTest(recipient=candidate):
					delivery = notification_email.deliver_notification(
						recipient=candidate,
						event_key=f"cc-192-auth-{candidate}",
						event_type="assignment",
						notification=notification_email.TASK_ASSIGNED,
						args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
						record=("ToDo", "CC192-CONFIDENTIAL"),
					)
					self.assertEqual(delivery.delivered_channels, ())

		self.assertEqual(arena.in_app_logs, [])
		self.assertEqual(arena.email_queue, [])

	def test_dispatcher_receives_services_through_constructor(self):
		delivered_in_app: list[dict[str, object]] = []
		delivered_emails: list[dict[str, object]] = []

		class StubPreferences:
			def allowed_channels(self, recipient: str, event_type: str | None = None):
				return ("in_app",) if recipient == "member@cc-192.example.invalid" else ()

		class StubInAppSink:
			def deliver(self, **fields) -> bool:
				delivered_in_app.append(fields)
				return True

		class StubEmailSink:
			def deliver(self, **fields) -> bool:
				delivered_emails.append(fields)
				return True

		dispatcher = notification_email.NotificationDispatcher(
			preferences=StubPreferences(),
			queue_selector=notification_email.EventQueueSelector({"custom_alert": "short"}),
			in_app_channel=StubInAppSink(),
			email_channel=StubEmailSink(),
			locale_resolver=lambda _recipient: "tr",
			translate=lambda text, **_kw: TURKISH_CATALOG.get((text, "platform_core.notification"), text),
			escape_html=html.escape,
			id_builder=lambda event_key, recipient: f"{event_key}:{recipient}",
		)

		outcome = dispatcher.deliver(
			recipient="member@cc-192.example.invalid",
			event_key="cc-192-di-1",
			event_type="custom_alert",
			notification=notification_email.TASK_ASSIGNED,
			args={"title": SAMPLE_TASK_TITLE, "due_date": DUE_DAY},
		)
		self.assertEqual(outcome.queue, "short")
		self.assertEqual(outcome.delivered_channels, ("in_app",))
		self.assertEqual(len(delivered_in_app), 1)
		self.assertEqual(delivered_emails, [])


if __name__ == "__main__":
	unittest.main()
