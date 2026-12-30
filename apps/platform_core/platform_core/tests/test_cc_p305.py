# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
# Turkish sample translations intentionally use the dotless letter.
"""CC-P305: carry language context into background jobs and event notifications.

Expected behaviour comes from task CC-P305:

- CC-P305-A: a user in a Turkish session queues a background job. The job produces `_()`
  text in Turkish. Recipient notifications sent from that job still choose the recipient's
  own language with `platform_core.notification_email.choose_locale`.
- CC-P305-B: the job finishes and the same worker takes another job. The language returns
  to its previous setting and the next job never sees the earlier job's language.
- CC-P305-C: an event notification is sent. The HTTP header carries `Content-Language` and
  machine codes in the JSON body remain in English.

Each test case opens its own isolated `cc-p305` trial site with synthetic accounts, keys and
transport doubles. No network request leaves the machine.
"""

import base64
import hashlib
import hmac
import importlib
import importlib.util
import json
import secrets
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

PACKAGE = Path(__file__).resolve().parents[1]
HAS_REQUESTS = "requests" in sys.modules or importlib.util.find_spec("requests") is not None

TURKISH_MESSAGES = {
	"Invoice summary is ready.": "Fatura özeti hazır.",
	"Review the new gateway registry record.": "Yeni geçit kaydını inceleyin.",
	"Order completed.": "Sipariş tamamlandı.",
	"New task: {title}": "Yeni iş: {title}",
	"You have a new task: {title}. Due date: {due_date}.": "Yeni işiniz var: {title}. Son tarih: {due_date}.",
	# Words that also appear as machine codes. Machine fields must never pass through `_()`.
	"order.completed": "siparis.tamamlandi",
	"completed": "tamamlandi",
	"approved": "onaylandi",
	"paid": "odendi",
	"Enabled": "Açık",
}


def _stand_in_module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _transport_stand_ins() -> dict[str, types.ModuleType]:
	"""Provide minimal HTTP client modules when running outside a full bench environment."""
	adapters = _stand_in_module("requests.adapters", HTTPAdapter=object, BaseAdapter=object)
	requests_mod = _stand_in_module("requests", Session=object, RequestException=OSError, adapters=adapters)
	urllib3_mod = _stand_in_module("urllib3")
	urllib3_conn = _stand_in_module("urllib3.connection", HTTPConnection=object, HTTPSConnection=object)
	urllib3_pool = _stand_in_module("urllib3.connectionpool", HTTPSConnectionPool=object)
	urllib3_exc = _stand_in_module(
		"urllib3.exceptions",
		ConnectTimeoutError=TimeoutError,
		NewConnectionError=ConnectionError,
	)
	return {
		"requests": requests_mod,
		"requests.adapters": adapters,
		"urllib3": urllib3_mod,
		"urllib3.connection": urllib3_conn,
		"urllib3.connectionpool": urllib3_pool,
		"urllib3.exceptions": urllib3_exc,
	}


def _load_sdk_modules():
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if HAS_REQUESTS:
		jobs_mod = importlib.import_module("platform_core.sdk.jobs")
		webhooks_mod = importlib.import_module("platform_core.sdk.webhooks")
		return jobs_mod, webhooks_mod
	with patch.dict(sys.modules, _transport_stand_ins()):
		jobs_mod = importlib.import_module("platform_core.sdk.jobs")
		webhooks_mod = importlib.import_module("platform_core.sdk.webhooks")
		return jobs_mod, webhooks_mod


jobs, webhooks = _load_sdk_modules()

JOB_OUTPUTS: list[tuple[str | None, str | None, str]] = []


def render_job_banner(label: str = "") -> str:
	"""Background job body that translates a user-facing message via `frappe._`."""
	frappe_mod = sys.modules["frappe"]
	rendered = frappe_mod._("Review the new gateway registry record.")
	JOB_OUTPUTS.append((getattr(frappe_mod.local, "site", None), getattr(frappe_mod.local, "lang", None), f"{label}:{rendered}"))
	return rendered


def failing_turkish_job() -> None:
	"""Background job body that translates text and then raises an error."""
	frappe_mod = sys.modules["frappe"]
	JOB_OUTPUTS.append((getattr(frappe_mod.local, "site", None), getattr(frappe_mod.local, "lang", None), frappe_mod._("Invoice summary is ready.")))
	raise RuntimeError("synthetic failure inside cc-p305 job")


def notify_recipient_from_job(recipient: str, event_key: str) -> tuple[str, bool]:
	"""Background job body that renders requester text and sends a recipient notification."""
	frappe_mod = sys.modules["frappe"]
	requester_banner = frappe_mod._("Invoice summary is ready.")
	notification_mod = importlib.import_module("platform_core.notification_email")
	sent = notification_mod.send_notification(
		recipient=recipient,
		event_key=event_key,
		notification=notification_mod.TASK_ASSIGNED,
		args={"title": "CC-P305", "due_date": "2026-12-26"},
		record=("ToDo", "CC-P305-TODO-1"),
	)
	return requester_banner, sent


class TrialJobRecord(dict):
	"""Models `frappe._dict` on `frappe.local.job` where attributes map to dictionary keys."""

	def __getattr__(self, key: str):
		return self.get(key)

	def __setattr__(self, key: str, setting) -> None:
		self[key] = setting


class TrialFrappeSite:
	"""Isolated `cc-p305` trial site modelling request sessions, worker lifecycle and `_()`."""

	def __init__(
		self,
		site_name: str,
		*,
		site_default_language: str = "en-GB",
		tenant_language: str = "en-GB",
		organization: str = "org-cc-p305",
		user_languages: dict[str, str | None] | None = None,
	) -> None:
		self.site_name = site_name
		self.site_default_language = site_default_language
		self.tenant_language = tenant_language
		self.user_languages = dict(user_languages or {})
		self.conf = {"keycloak_organization_id": organization}
		self.local = SimpleNamespace()
		self.queue: list[tuple[str, dict[str, object]]] = []
		self.sent_emails: list[dict[str, object]] = []
		self._ = self.translate
		self.utils = SimpleNamespace(escape_html=str)
		self.DoesNotExistError = LookupError
		self.db = SimpleNamespace(
			exists=self._db_exists,
			get_value=self._db_get_value,
			get_single_value=self._db_get_single_value,
		)

	def get_hooks(self, _hook_name: str) -> list[str]:
		return []

	def _db_exists(self, doctype: str, filters: dict[str, object]) -> bool:
		if doctype == "Email Queue":
			return any(mail.get("message_id") == filters.get("message_id") for mail in self.sent_emails)
		if doctype == "PLT Organization Membership":
			return (
				filters.get("organization") == self.conf.get("keycloak_organization_id")
				and filters.get("status") == "active"
				and filters.get("user") in self.user_languages
			)
		return False

	def _db_get_value(self, doctype: str, name: str, fieldname: str):
		if doctype == "User":
			if fieldname == "enabled":
				return 1 if name in self.user_languages else 0
			if fieldname == "language":
				return self.user_languages.get(name)
		if doctype == "Notification Settings":
			return 1
		return None

	def _db_get_single_value(self, doctype: str, fieldname: str):
		if doctype == "System Settings" and fieldname == "language":
			return self.tenant_language
		return None

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
		return bool(doctype and ptype == "read" and doc and user in self.user_languages)

	def sendmail(self, **kwargs) -> None:
		self.sent_emails.append(dict(kwargs))

	def open_request(self, *, user: str = "requester@cc-p305.test", session_language: str | None = None) -> None:
		self.local = SimpleNamespace(
			site=self.site_name,
			initialised=True,
			session=SimpleNamespace(user=user),
		)
		if session_language is not None:
			self.local.lang = session_language

	def init(self, site: str, force: bool = False) -> None:
		self.local = SimpleNamespace(
			site=site,
			initialised=True,
			lang=self.site_default_language,
		)

	def connect(self) -> None:
		pass

	def set_user(self, user: str) -> None:
		self.local.session = SimpleNamespace(user=user)

	def destroy(self) -> None:
		self.local = SimpleNamespace()

	def enqueue(self, method: str, **kwargs) -> dict[str, object]:
		queued_user = getattr(getattr(self.local, "session", None), "user", "Administrator")
		entry = (method, {**kwargs, "_queued_user": queued_user})
		self.queue.append(entry)
		return entry[1]

	def get_attr(self, dotted_path: str):
		module_name, attr_name = dotted_path.rsplit(".", 1)
		return getattr(importlib.import_module(module_name), attr_name)

	def translate(self, message: str, lang: str | None = None, context: str | None = None) -> str:
		if not hasattr(self.local, "lang"):
			self.local.lang = lang or self.site_default_language
		effective = lang
		if not effective:
			# Mirror Frappe 16 `frappe/utils/translations.py`: resolve `job.user` language once
			# unless `job.lang_resolved` is already true.
			active_job = getattr(self.local, "job", None)
			if active_job is not None and not active_job.lang_resolved:
				user_lang = self.user_languages.get(active_job.user) or self.tenant_language or "en"
				self.local.lang = user_lang
				active_job.lang_resolved = True
			effective = getattr(self.local, "lang", None) or "en"
		root_language = str(effective).replace("_", "-").partition("-")[0].lower()
		if root_language == "tr":
			return TURKISH_MESSAGES.get(message, message)
		return message


def _strip_enqueue_options(raw_kwargs: dict[str, object]) -> dict[str, object]:
	cleaned = {key: field for key, field in raw_kwargs.items() if not key.startswith("_")}
	for option_name in ("queue", "timeout", "enqueue_after_commit"):
		cleaned.pop(option_name, None)
	return cleaned


def _run_cold_worker(trial_site: TrialFrappeSite) -> list[object]:
	"""Run queued jobs one after another in one worker process starting with no open site."""
	trial_site.local = SimpleNamespace()
	outcomes: list[object] = []
	while trial_site.queue:
		method_path, raw_kwargs = trial_site.queue.pop(0)
		job_fields = _strip_enqueue_options(raw_kwargs)
		outcomes.append(trial_site.get_attr(method_path)(**job_fields))
	return outcomes


def _run_execute_job_worker(trial_site: TrialFrappeSite) -> list[object]:
	"""Run queued jobs like Frappe's `execute_job`, where the worker opens the site and sets `local.job`."""
	outcomes: list[object] = []
	while trial_site.queue:
		method_path, raw_kwargs = trial_site.queue.pop(0)
		queued_user = str(raw_kwargs.get("_queued_user") or "Administrator")
		job_fields = _strip_enqueue_options(raw_kwargs)
		trial_site.init(trial_site.site_name, force=True)
		trial_site.connect()
		trial_site.local.job = TrialJobRecord(
			site=trial_site.site_name,
			method=method_path,
			user=queued_user,
		)
		try:
			outcomes.append(trial_site.get_attr(method_path)(**job_fields))
		finally:
			# Verify that `run_site_job` already restored `local.lang` before `execute_job` tears down.
			outcomes.append(("post_job_lang", getattr(trial_site.local, "lang", None)))
			trial_site.destroy()
	return outcomes


class TestCCP305BackgroundJobLanguage(unittest.TestCase):
	def setUp(self) -> None:
		JOB_OUTPUTS.clear()

	def test_cc_p305_a_turkish_session_queues_job_and_job_produces_turkish_text(self) -> None:
		# Even when the user's saved profile language is English, the active Turkish session wins.
		trial_site = TrialFrappeSite(
			"a.cc-p305.test",
			site_default_language="en-GB",
			tenant_language="en-GB",
			user_languages={"ayse@a.cc-p305.test": "en-GB"},
		)
		with patch.dict(sys.modules, {"frappe": trial_site}):
			trial_site.open_request(user="ayse@a.cc-p305.test", session_language="tr")
			jobs.enqueue(f"{__name__}.render_job_banner", label="cold")
			cold_outcomes = _run_cold_worker(trial_site)

			trial_site.open_request(user="ayse@a.cc-p305.test", session_language="tr-TR")
			jobs.enqueue(f"{__name__}.render_job_banner", label="rq")
			rq_outcomes = _run_execute_job_worker(trial_site)

		self.assertEqual(cold_outcomes, ["Yeni geçit kaydını inceleyin."])
		self.assertEqual(
			rq_outcomes,
			["Yeni geçit kaydını inceleyin.", ("post_job_lang", "en-GB")],
		)
		self.assertEqual(
			JOB_OUTPUTS,
			[
				("a.cc-p305.test", "tr", "cold:Yeni geçit kaydını inceleyin."),
				("a.cc-p305.test", "tr-TR", "rq:Yeni geçit kaydını inceleyin."),
			],
		)

	def test_cc_p305_a_recipient_email_inside_turkish_job_still_uses_choose_locale(self) -> None:
		trial_site = TrialFrappeSite(
			"mail.cc-p305.test",
			site_default_language="en-GB",
			tenant_language="en-GB",
			user_languages={
				"sender.tr@mail.cc-p305.test": "en-GB",
				"reader.en@mail.cc-p305.test": "en-GB",
			},
		)
		with patch.dict(sys.modules, {"frappe": trial_site}):
			notification_mod = importlib.import_module("platform_core.notification_email")
			with patch.object(notification_mod, "frappe", trial_site):
				trial_site.open_request(user="sender.tr@mail.cc-p305.test", session_language="tr")
				jobs.enqueue(
					f"{__name__}.notify_recipient_from_job",
					recipient="reader.en@mail.cc-p305.test",
					event_key="cc-p305-mail-1",
				)
				outcomes = _run_execute_job_worker(trial_site)

		self.assertEqual(outcomes[0], ("Fatura özeti hazır.", True))
		self.assertEqual(len(trial_site.sent_emails), 1)
		delivered_email = trial_site.sent_emails[0]
		self.assertEqual(delivered_email["email_headers"]["Content-Language"], "en-GB")
		self.assertEqual(delivered_email["subject"], "New task: CC-P305")
		self.assertIn("You have a new task: CC-P305.", delivered_email["message"])

	def test_cc_p305_b_language_restores_and_next_job_never_sees_previous_language(self) -> None:
		trial_site = TrialFrappeSite(
			"b.cc-p305.test",
			site_default_language="en-GB",
			tenant_language="en-GB",
			user_languages={
				"tr.member@b.cc-p305.test": "tr",
				"en.member@b.cc-p305.test": "en-GB",
			},
		)
		with patch.dict(sys.modules, {"frappe": trial_site}):
			trial_site.open_request(user="tr.member@b.cc-p305.test", session_language="tr")
			jobs.enqueue(f"{__name__}.render_job_banner", label="first")

			trial_site.open_request(user="en.member@b.cc-p305.test", session_language="en-GB")
			jobs.enqueue(f"{__name__}.render_job_banner", label="second")

			# A third request has no explicit `local.lang`; the worker must not leak Turkish into it.
			trial_site.open_request(user="en.member@b.cc-p305.test", session_language=None)
			jobs.enqueue(f"{__name__}.render_job_banner", label="third")

			outcomes = _run_cold_worker(trial_site)

			# Even when the worker keeps the site open across a failing Turkish job, `lang` reverts.
			trial_site.open_request(user="en.member@b.cc-p305.test", session_language="en-GB")
			with self.assertRaises(RuntimeError):
				jobs.run_site_job(
					job_site="b.cc-p305.test",
					job_method=f"{__name__}.failing_turkish_job",
					job_kwargs={},
					job_language="tr",
				)
			restored_after_error = trial_site.local.lang
			after_error_banner = jobs.run_site_job(
				job_site="b.cc-p305.test",
				job_method=f"{__name__}.render_job_banner",
				job_kwargs={"label": "fourth"},
			)

			# Callers cannot spoof `job_language` via `enqueue`.
			with self.assertRaises(ValueError):
				jobs.enqueue(f"{__name__}.render_job_banner", job_language="tr")

		self.assertEqual(
			outcomes,
			[
				"Yeni geçit kaydını inceleyin.",
				"Review the new gateway registry record.",
				"Review the new gateway registry record.",
			],
		)
		self.assertEqual(restored_after_error, "en-GB")
		self.assertEqual(after_error_banner, "Review the new gateway registry record.")
		self.assertEqual(
			JOB_OUTPUTS,
			[
				("b.cc-p305.test", "tr", "first:Yeni geçit kaydını inceleyin."),
				("b.cc-p305.test", "en-GB", "second:Review the new gateway registry record."),
				("b.cc-p305.test", "en-GB", "third:Review the new gateway registry record."),
				("b.cc-p305.test", "tr", "Fatura özeti hazır."),
				("b.cc-p305.test", "en-GB", "fourth:Review the new gateway registry record."),
			],
		)


class TestCCP305EventNotificationLanguage(unittest.TestCase):
	@staticmethod
	def _signature_valid(secret: bytes, headers: dict[str, str], raw_body: bytes) -> bool:
		signed_prefix = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode("ascii")
		expected = hmac.new(secret, signed_prefix + raw_body, hashlib.sha256).digest()
		scheme, encoded_sig = headers["webhook-signature"].split(",", 1)
		return scheme == "v1" and hmac.compare_digest(expected, base64.b64decode(encoded_sig, validate=True))

	def test_cc_p305_c_event_notification_sets_content_language_and_keeps_codes_english(self) -> None:
		trial_site = TrialFrappeSite(
			"c.cc-p305.test",
			site_default_language="tr",
			tenant_language="tr",
			user_languages={"operator@c.cc-p305.test": "tr"},
		)
		transport = Mock(return_value=Mock(status_code=202))
		tr_key = secrets.token_bytes(32)
		tenant_fallback_key = secrets.token_bytes(32)
		en_key = secrets.token_bytes(32)

		subscriptions = [
			webhooks.EventSubscription(
				event="order.completed",
				company="cc-p305-company",
				url="https://tr-hook.cc-p305.example.invalid/events",
				key=tr_key,
				language="tr-TR",
			),
			webhooks.EventSubscription(
				event="order.completed",
				company="cc-p305-company",
				url="https://closed-lang-hook.cc-p305.example.invalid/events",
				key=tenant_fallback_key,
				# Closed language `de` falls back to tenant language `tr` via `choose_locale`.
				language="de",
			),
			webhooks.EventSubscription(
				event="order.completed",
				company="cc-p305-company",
				url="https://en-hook.cc-p305.example.invalid/events",
				key=en_key,
				language="en-GB",
			),
		]
		payload = webhooks.EventPayload(
			event="order.completed",
			status="completed",
			code="paid",
			details={"order_id": "ORD-305", "state": "Enabled", "decision": "approved"},
			message="Order completed.",
		)

		with patch.dict(sys.modules, {"frappe": trial_site}):
			trial_site.open_request(user="operator@c.cc-p305.test", session_language="tr")
			publisher = webhooks.EventPublisher(subscriptions, request=transport)
			publisher.publish("order.completed", "cc-p305-company", payload)

		self.assertEqual(transport.call_count, 3)
		expected_deliveries = [
			(tr_key, "tr-TR", "Sipariş tamamlandı."),
			(tenant_fallback_key, "tr", "Sipariş tamamlandı."),
			(en_key, "en-GB", "Order completed."),
		]
		for call_entry, (secret, expected_lang, expected_message) in zip(
			transport.call_args_list, expected_deliveries, strict=True
		):
			headers = call_entry.kwargs["headers"]
			raw_body = call_entry.kwargs["body"]
			self.assertEqual(headers["Content-Language"], expected_lang)
			self.assertTrue(self._signature_valid(secret, headers, raw_body))
			decoded = json.loads(raw_body.decode("utf-8"))
			# Machine codes stay in English regardless of `Content-Language`.
			self.assertEqual(decoded["type"], "order.completed")
			self.assertEqual(decoded["status"], "completed")
			self.assertEqual(decoded["code"], "paid")
			self.assertEqual(
				decoded["data"],
				{"order_id": "ORD-305", "state": "Enabled", "decision": "approved"},
			)
			self.assertEqual(decoded["message"], expected_message)

	def test_cc_p305_c_direct_webhook_sender_sets_default_and_explicit_content_language(self) -> None:
		secret = secrets.token_bytes(32)
		transport = Mock(return_value=Mock(status_code=200))
		sender = webhooks.WebhookSender(secret, request=transport)
		raw_event = b'{"type":"invoice.approved","status":"approved","code":"paid"}'

		sender.send("https://default.cc-p305.example.invalid/hook", raw_event)
		sender.send("https://turkish.cc-p305.example.invalid/hook", raw_event, language="tr")

		first_headers = transport.call_args_list[0].kwargs["headers"]
		second_headers = transport.call_args_list[1].kwargs["headers"]
		self.assertEqual(first_headers["Content-Language"], "en-GB")
		self.assertEqual(second_headers["Content-Language"], "tr")
		for call_entry in transport.call_args_list:
			self.assertEqual(call_entry.kwargs["body"], raw_event)
			self.assertTrue(
				self._signature_valid(secret, call_entry.kwargs["headers"], call_entry.kwargs["body"])
			)


if __name__ == "__main__":
	unittest.main()
