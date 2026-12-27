# SPDX-License-Identifier: MIT
"""CC-P257: server-side text length measurement and truncation by UAX #29 grapheme clusters.

Expected behaviour comes from task CC-P257:

- CC-P257-A: measuring "👩‍👩‍👧" yields perceived length 1.
- CC-P257-B: measuring "e" followed by combining acute accent ("e\\u0301") yields perceived length 1.
- CC-P257-C: truncating "ab👩‍👩‍👧" to 2 perceived characters yields "ab" without half an emoji.
- Product entry 1 (`platform_core.api.collection.save_record` -> `record_edit.save_record`):
  text field length validation counts perceived characters (grapheme clusters) instead of Python
  code points.
- Product entry 2 (`platform_core.notification_email.deliver_notification`):
  notification subject and preview text are truncated by grapheme clusters so multi-codepoint
  emojis and combining sequences are never split.
"""

from __future__ import annotations

import html
import importlib
import importlib.util
import sys
import types
import unittest
from datetime import date
from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from platform_core import sdk

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

FAMILY_EMOJI = "👩‍👩‍👧"
DECOMPOSED_E_ACUTE = "e\u0301"
# CC-P254 stores plain-text fields in the composed form (Unicode NFC).
STORED_E_ACUTE = "\u00e9"
PREFIXED_FAMILY = f"ab{FAMILY_EMOJI}"


def _build_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


class _AttributeDict(dict):
	def __getattr__(self, key: str):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def __setattr__(self, key: str, assigned) -> None:
		self[key] = assigned


def _stand_in_modules() -> dict[str, types.ModuleType]:
	def passthrough_decorator(*_args, **_kwargs):
		return lambda fn: fn

	class StandInValidationError(Exception):
		http_status_code = 417

	class StandInTimestampMismatchError(StandInValidationError):
		pass

	frappe_stub = _build_module(
		"frappe",
		conf={},
		whitelist=passthrough_decorator,
		has_permission=lambda kind, action, doc=None, user=None: True,
		get_hooks=lambda _name: [],
		_=lambda text, lang=None, context=None: text,
		PermissionError=PermissionError,
		ValidationError=StandInValidationError,
		DoesNotExistError=LookupError,
		TimestampMismatchError=StandInTimestampMismatchError,
		local=SimpleNamespace(
			site="cc-p257.localhost",
			response={},
			response_headers={},
			session=SimpleNamespace(user="Guest"),
		),
		db=SimpleNamespace(
			exists=lambda *_args, **_kwargs: False,
			get_value=lambda *_args, **_kwargs: None,
			get_single_value=lambda *_args, **_kwargs: None,
		),
		utils=SimpleNamespace(sbool=bool, escape_html=html.escape),
		sendmail=lambda **_kwargs: None,
		enqueue=lambda *_args, **_kwargs: None,
		log_error=lambda *_args, **_kwargs: None,
		clear_messages=lambda: None,
		clear_last_message=lambda: None,
		only_for=lambda *_args, **_kwargs: None,
		_dict=_AttributeDict,
	)
	frappe_stub.__path__ = []
	api_package = _build_module("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_stub,
		"platform_core.api": api_package,
		"frappe.rate_limiter": _build_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
		"frappe.utils": _build_module("frappe.utils", sbool=bool, escape_html=html.escape),
		"frappe.model": _build_module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			get_permitted_fields=None,
		),
		"frappe.permissions": _build_module(
			"frappe.permissions", has_permission=lambda *_a, **_k: True, is_system_user=lambda *_a: True
		),
		"frappe.desk.doctype.notification_log.notification_log": _build_module(
			"frappe.desk.doctype.notification_log.notification_log",
			make_notification_logs=lambda *_a, **_k: None,
		),
		"platform_core.shell.http": _build_module(
			"platform_core.shell.http",
			conditional_response=None,
			no_store=lambda: None,
			require_session=lambda: "writer@cc-p257.example.invalid",
		),
		"platform_core.shell.collection": _build_module(
			"platform_core.shell.collection",
			read_list=None,
			read_list_query=None,
			read_query=None,
			read_summary=None,
		),
		"platform_core.shell.list_export": _build_module(
			"platform_core.shell.list_export", export_list=None, read_query=None
		),
		"platform_core.subscription": _build_module(
			"platform_core.subscription", require_export=lambda *_a, **_k: None
		),
	}


def _load_product_modules():
	target_names = (
		"platform_core.api.collection",
		"platform_core.shell.record_edit",
		"platform_core.shell.error_response",
		"platform_core.version_check",
		"platform_core.notification_email",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(mod_name) for mod_name in target_names]
	with patch.dict(sys.modules, _stand_in_modules()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(mod_name) for mod_name in target_names]


collection_api, record_edit, error_response, version_check, notification_email = _load_product_modules()


class _DocField(SimpleNamespace):
	def get(self, key: str, default=None):
		return getattr(self, key, default)


class _DocMeta:
	def __init__(self, doctype_name: str, field_rows: list[dict]):
		self.name = doctype_name
		self.istable = 0
		self.issingle = 0
		self.fields = [_DocField(permlevel=0, read_only=0, **row) for row in field_rows]

	def get_field(self, fieldname: str):
		return next((entry for entry in self.fields if entry.fieldname == fieldname), None)

	def get_masked_fields(self, parenttype=None):
		return []


class _StoredDocument:
	def __init__(self, doctype: str, doc_name: str, version: str, meta: _DocMeta, stored_fields: dict):
		self.doctype = doctype
		self.name = doc_name
		self.modified = version
		self.meta = meta
		self._stored_fields = stored_fields
		for field_key, current_val in stored_fields.items():
			setattr(self, field_key, current_val)

	def check_permission(self, permission_type: str) -> None:
		return None

	def get_valid_dict(self, ignore_virtual: bool = True) -> dict[str, object]:
		return {
			entry.fieldname: getattr(self, entry.fieldname, None)
			for entry in self.meta.fields
		}

	def throw_length_exceeded_error(self, field_def, max_length: int, bad_val: object) -> None:
		raise ValueError(f"{field_def.fieldname} exceeded {max_length}: {bad_val!r}")

	def _validate_length(self) -> None:
		for entry in self.meta.fields:
			if entry.fieldtype == "Data":
				limit = int(entry.get("length") or 140)
				current = str(getattr(self, entry.fieldname, "") or "")
				if len(current) > limit:
					self.throw_length_exceeded_error(entry, limit, current)

	def update(self, incoming: dict[str, object]) -> None:
		for field_key, next_val in incoming.items():
			setattr(self, field_key, next_val)

	def save(self) -> None:
		self._validate_length()
		for entry in self.meta.fields:
			self._stored_fields[entry.fieldname] = getattr(self, entry.fieldname, None)
		self.modified = "2026-12-26 14:30:00.000000"


class CC257RecordArena:
	"""Isolated cc-p257 record save sandbox calling `platform_core.api.collection.save_record`."""

	def __init__(self):
		self.user = "writer@cc-p257.example.invalid"
		self.doctype = "CC257 Profile"
		self.record_name = "CC257-REC-0001"
		self.version = "2026-12-26 14:00:00.000000"
		self.meta = _DocMeta(
			self.doctype,
			[
				{"fieldname": "badge", "fieldtype": "Data", "label": "Badge", "length": 1},
				{"fieldname": "summary", "fieldtype": "Small Text", "label": "Summary", "length": 2},
				{"fieldname": "headline", "fieldtype": "Data", "label": "Headline"},
			],
		)
		self.stored = {"badge": "A", "summary": "OK", "headline": "Initial"}
		self.response_store: dict[str, object] = {}

	def save(self, field_updates: dict[str, object]) -> dict[str, str]:
		self.response_store.clear()

		def raise_throw(message: str, exc_type=None):
			chosen = exc_type or error_response._VALIDATION_BASE
			raise chosen(message)

		frappe_runtime = SimpleNamespace(
			form_dict={
				"doctype": self.doctype,
				"name": self.record_name,
				"version": self.version,
				"values": dict(field_updates),
			},
			session=SimpleNamespace(user=self.user),
			local=SimpleNamespace(response=self.response_store, session=SimpleNamespace(user=self.user)),
			PermissionError=PermissionError,
			ValidationError=error_response._VALIDATION_BASE,
			UniqueValidationError=ValueError,
			DoesNotExistError=LookupError,
			_=lambda text, context=None: text,
			throw=raise_throw,
			clear_messages=lambda: None,
			log_error=lambda *_a, **_k: None,
			has_permission=lambda *_a, **_k: True,
			db=SimpleNamespace(
				type_map={"Data": ("varchar", 140), "Small Text": ("text", "")},
			),
			flags=SimpleNamespace(in_install=False),
			get_meta=lambda requested_doctype: self.meta,
			get_doc=lambda requested_doctype, requested_name, for_update=False: _StoredDocument(
				requested_doctype, requested_name, self.version, self.meta, self.stored
			),
		)
		writable_names = [entry.fieldname for entry in self.meta.fields]
		with (
			patch.object(collection_api, "frappe", frappe_runtime),
			patch.object(collection_api, "require_session", return_value=self.user),
			patch.object(record_edit, "frappe", frappe_runtime),
			patch.object(record_edit, "get_permitted_fields", return_value=writable_names),
			patch.object(record_edit, "refuse_audit_history_update", return_value=None),
			patch.object(error_response, "frappe", frappe_runtime),
			patch.object(version_check, "frappe", frappe_runtime),
			patch.object(version_check, "refuse_audit_history_update", return_value=None),
		):
			outcome = unwrap(collection_api.save_record)()
			self.version = outcome["version"]
			return outcome


class CC257NotificationArena:
	"""Isolated cc-p257 notification sandbox calling `platform_core.notification_email`."""

	def __init__(self):
		self.site_name = "cc-p257.localhost"
		self.organization = "cc-p257-org"
		self.recipient = "member@cc-p257.example.invalid"
		self.email_queue: list[dict[str, object]] = []
		self.in_app_logs: list[dict[str, object]] = []

	def _db_exists(self, doctype: str, filters=None) -> bool:
		if doctype == "PLT Organization Membership" and isinstance(filters, dict):
			return (
				filters.get("user") == self.recipient
				and filters.get("organization") == self.organization
				and filters.get("status") == "active"
			)
		if doctype == "Email Queue" and isinstance(filters, dict):
			return any(queued.get("message_id") == filters.get("message_id") for queued in self.email_queue)
		if doctype == "Notification Log" and isinstance(filters, dict):
			return any(
				logged.get("for_user") == filters.get("for_user")
				and logged.get("email_header") == filters.get("email_header")
				for logged in self.in_app_logs
			)
		return False

	def _db_get_value(self, doctype: str, doc_name: str, fieldname: str):
		if doctype == "User" and doc_name == self.recipient:
			if fieldname == "enabled":
				return 1
			if fieldname == "language":
				return "tr"
		if doctype == "Notification Settings" and doc_name == self.recipient:
			return 1
		return None

	def _make_logs(self, log_entry, recipients) -> None:
		copied = dict(log_entry)
		copied.pop("dedupe_on", None)
		for target_user in recipients:
			self.in_app_logs.append({"for_user": target_user, "read": 0, **copied})

	def deliver(self, *, event_key: str, notification: dict[str, str], args: dict[str, object]):
		def raise_runtime(msg: str, exc=ValueError):
			raise exc(msg)

		runtime = SimpleNamespace(
			ValidationError=ValueError,
			PermissionError=PermissionError,
			DoesNotExistError=LookupError,
			_dict=_AttributeDict,
			throw=raise_runtime,
			_=lambda text, **_kw: text,
			conf={"keycloak_organization_id": self.organization},
			local=SimpleNamespace(site=self.site_name),
			db=SimpleNamespace(
				exists=self._db_exists,
				get_value=self._db_get_value,
				get_single_value=lambda *_a, **_k: "tr",
			),
			utils=SimpleNamespace(escape_html=html.escape),
			has_permission=lambda *_a, **_k: True,
			sendmail=lambda **mail_fields: self.email_queue.append(dict(mail_fields)),
			enqueue=None,
			get_hooks=lambda _name: [],
			clear_last_message=lambda: None,
		)
		notif_log_module = _build_module(
			"frappe.desk.doctype.notification_log.notification_log",
			make_notification_logs=self._make_logs,
		)
		with (
			patch.object(notification_email, "frappe", runtime),
			patch.dict(
				sys.modules,
				{"frappe.desk.doctype.notification_log.notification_log": notif_log_module},
			),
		):
			return notification_email.deliver_notification(
				recipient=self.recipient,
				event_key=event_key,
				notification=notification,
				args=args,
				record=("ToDo", "CC257-TODO-1"),
			)


class TestGraphemeSdk(unittest.TestCase):
	def test_cc_p257_a_family_emoji_counts_as_one_grapheme(self):
		self.assertEqual(len(FAMILY_EMOJI), 5)
		self.assertEqual(sdk.grapheme_length(FAMILY_EMOJI), 1)

	def test_cc_p257_b_decomposed_accented_letter_counts_as_one_grapheme(self):
		self.assertEqual(len(DECOMPOSED_E_ACUTE), 2)
		self.assertEqual(sdk.grapheme_length(DECOMPOSED_E_ACUTE), 1)

	def test_cc_p257_c_truncate_cuts_at_grapheme_boundary_without_half_emoji(self):
		truncated = sdk.grapheme_truncate(PREFIXED_FAMILY, 2)
		self.assertEqual(truncated, "ab")
		self.assertNotIn("\u200d", truncated)
		self.assertEqual(sdk.grapheme_truncate(PREFIXED_FAMILY, 3), PREFIXED_FAMILY)

	def test_uax29_extended_grapheme_cluster_boundaries(self):
		cases = (
			("", 0),
			("\r\n", 1),
			("\r\n\r", 2),
			("a\nb", 3),
			("e\u0301\u0327", 1),
			("\u1100\u1161\u11a8", 1),
			("\uac00\u11a8", 1),
			("👩🏽‍🔬", 1),
			("🇹🇷", 1),
			("🇹🇷🇬🇧", 2),
			("🇹🇷🇹", 2),
			("क्षि", 1),
			("a\u200db", 2),
		)
		for sample_text, expected_count in cases:
			with self.subTest(sample_text=sample_text):
				self.assertEqual(sdk.grapheme_length(sample_text), expected_count)

		self.assertEqual(sdk.grapheme_truncate("🇹🇷🇬🇧", 1), "🇹🇷")
		self.assertEqual(sdk.grapheme_truncate("क्षिa", 1), "क्षि")
		self.assertEqual(sdk.grapheme_truncate(PREFIXED_FAMILY, 0), "")
		with self.assertRaises(ValueError):
			sdk.grapheme_truncate("abc", -1)


class TestRecordSaveGraphemeLength(unittest.TestCase):
	def test_save_record_accepts_multi_codepoint_graphemes_within_visual_limit(self):
		arena = CC257RecordArena()
		arena.save({"badge": FAMILY_EMOJI, "summary": f"a{FAMILY_EMOJI}"})
		self.assertEqual(arena.stored["badge"], FAMILY_EMOJI)
		self.assertEqual(arena.stored["summary"], f"a{FAMILY_EMOJI}")

		arena.save({"badge": DECOMPOSED_E_ACUTE})
		self.assertEqual(arena.stored["badge"], STORED_E_ACUTE)

	def test_save_record_rejects_text_exceeding_visual_grapheme_limit(self):
		arena = CC257RecordArena()
		with self.assertRaises(error_response.FieldValidationError) as raised:
			arena.save({"summary": PREFIXED_FAMILY})
		self.assertEqual(raised.exception.http_status_code, 400)
		self.assertEqual(raised.exception.field, "summary")
		self.assertEqual(raised.exception.code, "max_length_exceeded")
		self.assertEqual(arena.stored["summary"], "OK")


class TestNotificationGraphemeTruncation(unittest.TestCase):
	def test_notification_subject_and_preview_truncate_on_grapheme_boundaries(self):
		arena = CC257NotificationArena()
		subject_limit = notification_email.MAX_SUBJECT_LENGTH
		preview_limit = notification_email.MAX_PREVIEW_LENGTH

		over_subject = ("s" * subject_limit) + FAMILY_EMOJI
		over_preview = ("p" * preview_limit) + FAMILY_EMOJI
		delivery_over = arena.deliver(
			event_key="cc-p257-over",
			notification={"subject": "{subject_text}", "message": "{body_text}"},
			args={"subject_text": over_subject, "body_text": over_preview},
		)

		self.assertEqual(delivery_over.delivered_channels, ("in_app", "email"))
		self.assertEqual(arena.email_queue[0]["subject"], "s" * subject_limit)
		self.assertNotIn("\u200d", str(arena.email_queue[0]["subject"]))
		self.assertEqual(arena.in_app_logs[0]["subject"], "s" * subject_limit)
		self.assertEqual(arena.in_app_logs[0]["title"], "s" * subject_limit)
		self.assertEqual(arena.in_app_logs[0]["description"], "p" * preview_limit)
		self.assertNotIn("\u200d", str(arena.in_app_logs[0]["description"]))
		# Full email body retains the untruncated text.
		# CC-P275 wraps the email body with the reader's direction and language.
		self.assertEqual(
			arena.email_queue[0]["message"], f'<div dir="ltr" lang="tr">{over_preview}</div>'
		)
		self.assertEqual(arena.in_app_logs[0]["email_content"], over_preview)

		fit_subject = ("s" * (subject_limit - 1)) + FAMILY_EMOJI
		fit_preview = ("p" * (preview_limit - 1)) + DECOMPOSED_E_ACUTE
		arena.deliver(
			event_key="cc-p257-fit",
			notification={"subject": "{subject_text}", "message": "{body_text}"},
			args={"subject_text": fit_subject, "body_text": fit_preview},
		)
		self.assertEqual(arena.email_queue[1]["subject"], fit_subject)
		self.assertEqual(arena.in_app_logs[1]["description"], fit_preview)

	def test_dispatcher_accepts_injected_text_formatter(self):
		captured_in_app: list[dict[str, object]] = []
		formatter = notification_email.NotificationTextFormatter(subject_limit=2, preview_limit=2)
		dispatcher = notification_email.NotificationDispatcher(
			preferences=SimpleNamespace(allowed_channels=lambda *_a, **_k: ("in_app",)),
			queue_selector=notification_email.EventQueueSelector(),
			in_app_channel=SimpleNamespace(
				deliver=lambda **payload: captured_in_app.append(payload) or True
			),
			email_channel=SimpleNamespace(deliver=lambda **_payload: False),
			locale_resolver=lambda _recipient: "tr",
			translate=lambda text, **_kw: text,
			escape_html=html.escape,
			id_builder=lambda event_key, recipient: f"{event_key}:{recipient}",
			text_formatter=formatter,
		)
		outcome = dispatcher.deliver(
			recipient="member@cc-p257.example.invalid",
			event_key="cc-p257-di",
			notification={"subject": "{headline}", "message": "{body}", "preview": "{snippet}"},
			args={
				"headline": PREFIXED_FAMILY,
				"body": f"Full details {FAMILY_EMOJI} {date(2026, 12, 26).isoformat()}",
				"snippet": PREFIXED_FAMILY,
			},
		)
		self.assertEqual(outcome.subject, "ab")
		self.assertEqual(outcome.preview, "ab")
		self.assertEqual(captured_in_app[0]["subject"], "ab")
		self.assertEqual(captured_in_app[0]["preview"], "ab")


if REAL_FRAPPE:
	import frappe as live_frappe
	from frappe.tests import IntegrationTestCase

	class TestLiveFrappeSiteGrapheme(IntegrationTestCase):
		"""End-to-end verification on a live test site (test-cc-p257.localhost)."""

		def test_live_save_record_and_notification_delivery(self):
			live_frappe.set_user("Administrator")
			member_email = "cc-p257-live@example.test"
			if not live_frappe.db.exists("User", member_email):
				live_frappe.get_doc(
					{
						"doctype": "User",
						"email": member_email,
						"first_name": "CC257",
						"send_welcome_email": 0,
						"roles": [{"role": "System Manager"}],
					}
				).insert()
			live_frappe.db.set_value("User", member_email, "language", "tr")

			setter_doc = live_frappe.get_doc(
				{
					"doctype": "Property Setter",
					"doctype_or_field": "DocField",
					"doc_type": "Note",
					"field_name": "title",
					"property": "length",
					"property_type": "Int",
					"value": "1",
				}
			)
			setter_doc.db_insert()
			live_frappe.clear_cache(doctype="Note")

			def remove_setter() -> None:
				for local_attr in ("request", "session_obj"):
					if hasattr(live_frappe.local, local_attr):
						delattr(live_frappe.local, local_attr)
				live_frappe.db.delete("Property Setter", {"name": setter_doc.name})
				live_frappe.clear_cache(doctype="Note")
				live_frappe.set_user("Administrator")

			self.addCleanup(remove_setter)

			live_frappe.set_user(member_email)
			note_doc = live_frappe.get_doc(
				{"doctype": "Note", "title": "A"}
			).insert()
			self.addCleanup(
				lambda: live_frappe.db.delete("Note", {"name": note_doc.name})
			)

			live_frappe.local.request = SimpleNamespace(
				method="POST",
				path="/api/method/platform_core.api.collection.save_record",
				host=live_frappe.local.site,
				headers={},
				cookies={"sid": live_frappe.session.sid},
				args={},
			)
			live_frappe.local.session_obj = SimpleNamespace(
				sid=live_frappe.session.sid,
				user=live_frappe.session.user,
				data={"site": live_frappe.local.site},
			)
			live_frappe.local.form_dict = live_frappe._dict(
				{
					"doctype": "Note",
					"name": note_doc.name,
					"version": str(note_doc.modified),
					"values": {"title": FAMILY_EMOJI},
				}
			)
			first_save = unwrap(collection_api.save_record)()
			self.assertEqual(
				live_frappe.db.get_value("Note", note_doc.name, "title"), FAMILY_EMOJI
			)

			live_frappe.local.form_dict = live_frappe._dict(
				{
					"doctype": "Note",
					"name": note_doc.name,
					"version": first_save["version"],
					"values": {"title": DECOMPOSED_E_ACUTE},
				}
			)
			second_save = unwrap(collection_api.save_record)()
			self.assertEqual(
				live_frappe.db.get_value("Note", note_doc.name, "title"), STORED_E_ACUTE
			)

			live_frappe.local.form_dict = live_frappe._dict(
				{
					"doctype": "Note",
					"name": note_doc.name,
					"version": second_save["version"],
					"values": {"title": "ab"},
				}
			)
			with self.assertRaises(error_response.FieldValidationError) as rejected:
				unwrap(collection_api.save_record)()
			self.assertEqual(rejected.exception.code, "max_length_exceeded")
			self.assertEqual(
				live_frappe.db.get_value("Note", note_doc.name, "title"), STORED_E_ACUTE
			)

			live_frappe.set_user("Administrator")
			subject_limit = notification_email.MAX_SUBJECT_LENGTH
			preview_limit = notification_email.MAX_PREVIEW_LENGTH
			over_subject = ("s" * subject_limit) + FAMILY_EMOJI
			over_preview = ("p" * preview_limit) + FAMILY_EMOJI
			with patch.dict(live_frappe.conf, {"keycloak_organization_id": ""}):
				delivered = notification_email.deliver_notification(
					recipient=member_email,
					event_key=f"cc-p257-live-{note_doc.name}",
					notification={"subject": "{subject_line}", "message": "{body_line}"},
					args={"subject_line": over_subject, "body_line": over_preview},
				)
			self.assertIn("in_app", delivered.delivered_channels)
			delivery_id = notification_email.message_id(f"cc-p257-live-{note_doc.name}", member_email)
			log_row = live_frappe.db.get_value(
				"Notification Log",
				{"for_user": member_email, "email_header": delivery_id},
				["subject", "description", "email_content"],
				as_dict=True,
			)
			self.assertIsNotNone(log_row)
			self.assertEqual(log_row.subject, "s" * subject_limit)
			self.assertEqual(log_row.description, "p" * preview_limit)
			self.assertEqual(log_row.email_content, over_preview)


if __name__ == "__main__":
	unittest.main()
