# SPDX-License-Identifier: MIT
"""CC-P315 acceptance and unit tests for support ticket locale and follow-the-sun queue routing.

Each test opens an isolated "cc-p315" trial site directory with fictional customer records and two
fake support queues (`tr` and `en`) written to a configuration file:

- CC-P315-A: A Turkish customer opens a support ticket during Turkish business hours; the ticket
  records the customer's language and time zone from user settings and lands in the `tr` queue.
- CC-P315-B: A Turkish customer opens a support ticket at night while the `tr` queue is closed;
  follow-the-sun routing sends the ticket to the `en` queue.
- CC-P315-C: A customer whose language is not open opens a support ticket; routing sends the ticket
  to the configured default queue.
"""

from __future__ import annotations

import importlib
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from platform_core.tests import test_cc_p234 as support_harness

REPO_ROOT = Path(__file__).resolve().parents[4]
OPENAPI_CONTRACT_PATH = REPO_ROOT / "contracts" / "platform_core-support.openapi.yaml"
BUNDLED_QUEUE_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "support_queues.json"


def two_fake_queues_config(*, default_queue: str = "en") -> dict[str, object]:
	"""Return the two fake queues (`tr` and `en`) required for the isolated `cc-p315` trial site."""
	return {
		"status": "example",
		"default_queue": default_queue,
		"fallback_languages": ["en"],
		"queues": [
			{
				"queue": "tr",
				"description": "Turkish business-hours support queue.",
				"languages": ["tr"],
				"time_zone": "Europe/Istanbul",
				"working_days": ["monday", "tuesday", "wednesday", "thursday", "friday"],
				"start_time": "09:00",
				"end_time": "18:00",
			},
			{
				"queue": "en",
				"description": "English follow-the-sun support queue active around the clock.",
				"languages": ["en"],
				"time_zone": "UTC",
				"working_days": [
					"monday",
					"tuesday",
					"wednesday",
					"thursday",
					"friday",
					"saturday",
					"sunday",
				],
				"start_time": "00:00",
				"end_time": "24:00",
			},
		],
	}


@dataclass
class MutableClock:
	"""Test clock collaborator controlling the exact UTC instant when a ticket is opened."""

	current_moment: datetime

	def now(self) -> datetime:
		return self.current_moment

	def set_moment(self, next_moment: datetime) -> None:
		self.current_moment = next_moment


@dataclass
class FakeRoutedTicket:
	"""In-memory ticket stored by the `cc-p315` trial Helpdesk double."""

	name: str
	company: str
	site: str
	raised_by: str
	subject: str
	description: str
	customer_language: str
	customer_time_zone: str
	support_queue: str
	status: str = "Open"
	modified: str = "2026-12-28 08:00:00.000000"


@dataclass
class FakeQueueHelpdesk:
	"""Helpdesk gateway double recording created tickets and their routed support queues."""

	tickets: dict[str, FakeRoutedTicket] = field(default_factory=dict)
	sequence: int = 0

	def create_ticket(
		self,
		*,
		scope,
		subject: str,
		description: str,
		customer_language: str,
		customer_time_zone: str,
		support_queue: str,
		helpdesk_team: str = "",
	):
		self.sequence += 1
		ticket_id = f"HD-P315-{self.sequence:04d}"
		stored = FakeRoutedTicket(
			name=ticket_id,
			company=scope.company,
			site=scope.site,
			raised_by=scope.user,
			subject=subject,
			description=description,
			customer_language=customer_language,
			customer_time_zone=customer_time_zone,
			support_queue=support_queue,
		)
		self.tickets[ticket_id] = stored
		return support_harness.customer_support.SupportTicketRecord(
			name=stored.name,
			company=stored.company,
			site=stored.site,
			subject=stored.subject,
			description=stored.description,
			status=stored.status,
			modified=stored.modified,
			raised_by=stored.raised_by,
			customer_language=stored.customer_language,
			customer_time_zone=stored.customer_time_zone,
			support_queue=stored.support_queue,
		)

	def read_ticket(self, ticket_name: str):
		stored = self.tickets.get(ticket_name)
		if stored is None:
			return None
		return support_harness.customer_support.SupportTicketRecord(
			name=stored.name,
			company=stored.company,
			site=stored.site,
			subject=stored.subject,
			description=stored.description,
			status=stored.status,
			modified=stored.modified,
			raised_by=stored.raised_by,
			customer_language=stored.customer_language,
			customer_time_zone=stored.customer_time_zone,
			support_queue=stored.support_queue,
		)

	def verify_private_attachments(self, ticket_name: str, attachment_ids):
		return tuple(attachment_ids)

	def create_reply(self, *, scope, ticket_name: str, message: str, attachments):
		raise AssertionError("Replies are not part of CC-P315.")

	def update_ticket_with_version(self, *, scope, ticket_name: str, version: str, changes):
		raise AssertionError("Ticket edits are not part of CC-P315.")


@dataclass
class CcP315TrialSite:
	"""Isolated `cc-p315` trial environment with user settings, queue config file and support API."""

	site_name: str
	company_id: str
	site_dir: Path
	queue_config_file: Path
	frappe_runtime: object
	support_api: object
	customer_support_mod: object
	helpdesk: FakeQueueHelpdesk
	clock: MutableClock
	user_settings: dict[str, dict[str, str | None]]
	system_settings: dict[str, str | None]
	active_memberships: set[tuple[str, str]]
	creatable_users: set[str]
	response_headers: dict[str, str]

	def set_user_locale(self, user: str, *, language: str | None, time_zone: str | None) -> None:
		self.user_settings[user] = {
			"language": language,
			"time_zone": time_zone,
		}

	def write_queue_config(self, config_document: dict[str, object]) -> None:
		self.queue_config_file.write_text(
			json.dumps(config_document, indent=2),
			encoding="utf-8",
		)

	def switch_request(
		self,
		*,
		user: str,
		moment: datetime | None = None,
		idempotency_key: str | None = None,
		payload: dict[str, object] | None = None,
	) -> None:
		if moment is not None:
			self.clock.set_moment(moment)
		headers: dict[str, str] = {"Host": self.site_name}
		if idempotency_key is not None:
			headers["Idempotency-Key"] = idempotency_key
		request_double = SimpleNamespace(
			headers=headers,
			host=self.site_name,
			files={},
		)
		self.response_headers.clear()
		session_sid = "Guest" if user == "Guest" else f"sid-{user}"
		local_ctx = self.frappe_runtime.local
		local_ctx.site = self.site_name
		local_ctx.session.user = user
		local_ctx.session["sid"] = session_sid
		local_ctx.request = request_double
		local_ctx.form_dict = dict(payload or {})
		local_ctx.response = {}
		local_ctx.response_headers = self.response_headers
		self.frappe_runtime.conf["keycloak_organization_id"] = self.company_id
		if not support_harness.REAL_FRAPPE:
			self.frappe_runtime.session.user = user
			self.frappe_runtime.session["sid"] = session_sid
			self.frappe_runtime.request = request_double
			self.frappe_runtime.form_dict = dict(payload or {})


@contextmanager
def open_cc_p315_trial(
	*,
	site_name: str = "cc-p315.example.test",
	company_id: str = "org-cc-p315",
	queue_config: dict[str, object] | None = None,
	helpdesk: object | None = None,
):
	"""Open an isolated `cc-p315` trial site with fake `tr` and `en` support queues."""
	customer_support_mod = support_harness.customer_support
	support_api_mod = support_harness.support_api

	with tempfile.TemporaryDirectory(prefix="cc-p315-") as raw_dir, ExitStack() as cleanup_stack:
		if not support_harness.REAL_FRAPPE and support_harness._STAND_IN_MODULES is not None:
			cleanup_stack.enter_context(patch.dict(sys.modules, support_harness._STAND_IN_MODULES))
		frappe_runtime = sys.modules["frappe"]
		site_dir = Path(raw_dir) / site_name
		(site_dir / "logs").mkdir(parents=True, exist_ok=True)
		if support_harness.REAL_FRAPPE and getattr(frappe_runtime, "cache", None) is None:
			cleanup_stack.enter_context(patch.object(frappe_runtime, "_", lambda text, context=None: text))
		queue_config_file = site_dir / "support_queues.json"
		queue_config_file.write_text(
			json.dumps(queue_config or two_fake_queues_config(), indent=2),
			encoding="utf-8",
		)

		turkish_customer = "ayse@cc-p315.example.test"
		german_customer = "hans@cc-p315.example.test"
		default_customer = "alex@cc-p315.example.test"

		user_settings: dict[str, dict[str, str | None]] = {
			turkish_customer: {"language": "tr-TR", "time_zone": "Europe/Istanbul"},
			german_customer: {"language": "de-DE", "time_zone": "Europe/Berlin"},
			default_customer: {"language": None, "time_zone": None},
		}
		system_settings: dict[str, str | None] = {
			"language": "en-GB",
			"time_zone": "Europe/London",
		}
		active_memberships: set[tuple[str, str]] = {
			(turkish_customer, company_id),
			(german_customer, company_id),
			(default_customer, company_id),
		}
		creatable_users: set[str] = {
			turkish_customer,
			german_customer,
			default_customer,
		}
		response_headers: dict[str, str] = {}
		# Monday 2026-12-28 11:00 in Europe/Istanbul (+03:00) is 08:00 UTC.
		clock = MutableClock(datetime(2026, 12, 28, 8, 0, 0, tzinfo=UTC))
		helpdesk = FakeQueueHelpdesk() if helpdesk is None else helpdesk

		def db_get_value(doctype: str, filters: object, fieldname: object = None, **_unused_kwargs):
			if doctype == "User" and isinstance(filters, str):
				profile = user_settings.get(filters, {})
				if isinstance(fieldname, str):
					return profile.get(fieldname)
			return None

		def db_get_single_value(doctype: str, fieldname: str):
			if doctype == "System Settings":
				return system_settings.get(fieldname)
			return None

		def db_exists(doctype: str, filters: object = None):
			if doctype == "DocType":
				return filters in ("HD Ticket", "File", "User")
			if doctype == "HD Ticket" and isinstance(filters, str):
				return filters in helpdesk.tickets
			return False

		def has_permission(
			doctype: str,
			ptype: str = "read",
			doc: object = None,
			user: str | None = None,
		) -> bool:
			effective_user = user or getattr(frappe_runtime.local.session, "user", "Guest")
			if doctype == "HD Ticket" and ptype == "create":
				return effective_user in creatable_users
			return False

		def get_site_path(*parts: str) -> str:
			return str(site_dir.joinpath(*parts))

		db_double = SimpleNamespace(
			exists=db_exists,
			get_value=db_get_value,
			get_single_value=db_get_single_value,
		)

		scope_gateway = customer_support_mod.FrappeSupportScopeGateway()
		upload_chunk_store = support_harness.access_files.SiteDirectoryChunkStore(
			directory_resolver=lambda: site_dir / "chunks"
		)
		upload_access_gateway = customer_support_mod.SupportUploadAccessGateway(
			scope_gateway=scope_gateway,
			helpdesk_gateway=helpdesk,
		)
		upload_service = support_harness.access_files.ResumableUploadService(
			access_gateway=upload_access_gateway,
			chunk_store=upload_chunk_store,
			file_writer=support_harness.access_files.FrappeAssembledFileWriter(),
		)
		idempotency_service = support_harness.write_guard.WriteIdempotencyService(
			store=support_harness.write_guard.InMemoryWriteIdempotencyStore(),
			clock=clock,
		)
		locale_reader = customer_support_mod.FrappeCustomerLocaleReader()
		queue_config_loader = customer_support_mod.FileSupportQueueConfigLoader(
			config_path=lambda: Path(frappe_runtime.get_site_path("support_queues.json"))
		)
		language_directory = customer_support_mod.ContractOpenLanguageDirectory()
		queue_router = customer_support_mod.SupportQueueRouter(
			config_source=queue_config_loader,
			language_directory=language_directory,
		)
		service = customer_support_mod.CustomerSupportService(
			scope_gateway=scope_gateway,
			helpdesk_gateway=helpdesk,
			upload_service=upload_service,
			idempotency_service=idempotency_service,
			locale_reader=locale_reader,
			queue_router=queue_router,
			clock=clock,
		)

		trial_session = frappe_runtime._dict(user=turkish_customer, sid=f"sid-{turkish_customer}")
		response_container: dict[str, object] = {}

		cleanup_stack.enter_context(patch.object(frappe_runtime, "db", db_double, create=True))
		cleanup_stack.enter_context(
			patch.object(frappe_runtime, "has_permission", has_permission, create=True)
		)
		cleanup_stack.enter_context(patch.object(frappe_runtime, "get_site_path", get_site_path, create=True))
		cleanup_stack.enter_context(
			patch.object(
				frappe_runtime,
				"get_installed_apps",
				lambda: ["frappe", "platform_core", "helpdesk"],
				create=True,
			)
		)
		if support_harness.REAL_FRAPPE:
			existing_conf = getattr(frappe_runtime.local, "conf", None)
			merged_conf = dict(existing_conf) if isinstance(existing_conf, dict) else {}
			merged_conf["keycloak_organization_id"] = company_id
			cleanup_stack.enter_context(
				support_harness._preserve_local_attributes(
					frappe_runtime.local,
					site=site_name,
					request=SimpleNamespace(host=site_name, headers={}, files={}),
					form_dict={},
					response=response_container,
					response_headers=response_headers,
					session=trial_session,
					conf=merged_conf,
					flags=frappe_runtime._dict(mute_messages=True),
					message_log=[],
				)
			)
		else:
			cleanup_stack.enter_context(
				patch.object(
					frappe_runtime,
					"local",
					SimpleNamespace(
						site=site_name,
						request=SimpleNamespace(host=site_name, headers={}, files={}),
						form_dict={},
						response=response_container,
						response_headers=response_headers,
						session=trial_session,
					),
					create=True,
				)
			)
			cleanup_stack.enter_context(patch.object(frappe_runtime, "session", trial_session, create=True))
			cleanup_stack.enter_context(
				patch.object(
					frappe_runtime,
					"conf",
					{"keycloak_organization_id": company_id},
					create=True,
				)
			)
			cleanup_stack.enter_context(
				patch.object(frappe_runtime, "response", response_container, create=True)
			)
		cleanup_stack.enter_context(
			patch.object(
				customer_support_mod.site_membership,
				"site_organization",
				lambda: company_id,
			)
		)
		cleanup_stack.enter_context(
			patch.object(
				customer_support_mod.site_membership,
				"active_membership",
				lambda account, organization: (account, organization) in active_memberships,
			)
		)
		cleanup_stack.enter_context(
			patch.object(
				support_api_mod,
				"customer_support_service",
				lambda: service,
			)
		)

		trial = CcP315TrialSite(
			site_name=site_name,
			company_id=company_id,
			site_dir=site_dir,
			queue_config_file=queue_config_file,
			frappe_runtime=frappe_runtime,
			support_api=support_api_mod,
			customer_support_mod=customer_support_mod,
			helpdesk=helpdesk,
			clock=clock,
			user_settings=user_settings,
			system_settings=system_settings,
			active_memberships=active_memberships,
			creatable_users=creatable_users,
			response_headers=response_headers,
		)
		trial.switch_request(user=turkish_customer)
		yield trial


class TestCcP315SupportTicketRouting(unittest.TestCase):
	"""Verify CC-P315-A, CC-P315-B, CC-P315-C and contract/field descriptions."""

	def test_cc_p315_a_turkish_customer_during_business_hours_routes_to_tr_queue(self):
		# Monday 2026-12-28 11:30 Europe/Istanbul (+03:00) == 08:30 UTC (inside 09:00-18:00 tr shift).
		daytime_istanbul = datetime(2026, 12, 28, 8, 30, 0, tzinfo=UTC)
		with open_cc_p315_trial(site_name="cc-p315-a.example.test") as trial:
			body = {
				"subject": "Fatura PDF indirilemiyor",
				"description": "Aralik faturasini indirirken zaman asimi aliyorum.",
			}
			request_key = str(uuid4())
			trial.switch_request(
				user="ayse@cc-p315.example.test",
				moment=daytime_istanbul,
				idempotency_key=request_key,
				payload=body,
			)

			created = trial.support_api.create_ticket(**body)

			self.assertEqual(created["support_queue"], "tr")
			self.assertEqual(created["customer_language"], "tr-TR")
			self.assertEqual(created["customer_time_zone"], "Europe/Istanbul")
			self.assertEqual(created["company"], trial.company_id)
			self.assertEqual(created["site"], "cc-p315-a.example.test")
			self.assertEqual(created["raised_by"], "ayse@cc-p315.example.test")
			stored = trial.helpdesk.tickets[created["name"]]
			self.assertEqual(stored.support_queue, "tr")
			self.assertEqual(stored.customer_language, "tr-TR")
			self.assertEqual(stored.customer_time_zone, "Europe/Istanbul")

			# Replaying with the same Idempotency-Key returns the same ticket without creating a second one.
			replayed = trial.support_api.create_ticket(**body)
			self.assertEqual(replayed["name"], created["name"])
			self.assertEqual(len(trial.helpdesk.tickets), 1)

	def test_cc_p315_b_turkish_customer_at_night_when_tr_closed_routes_to_en_queue(self):
		# Monday 2026-12-28 23:30 Europe/Istanbul (+03:00) == 20:30 UTC (tr queue 09:00-18:00 is closed).
		night_istanbul = datetime(2026, 12, 28, 20, 30, 0, tzinfo=UTC)
		with open_cc_p315_trial(site_name="cc-p315-b.example.test") as trial:
			body = {
				"subject": "Gece erisim kesintisi",
				"description": "Depo sayimi sirasinda oturum yenilenmiyor.",
			}
			trial.switch_request(
				user="ayse@cc-p315.example.test",
				moment=night_istanbul,
				idempotency_key=str(uuid4()),
				payload=body,
			)

			created = trial.support_api.create_ticket(**body)

			self.assertEqual(created["support_queue"], "en")
			self.assertEqual(created["customer_language"], "tr-TR")
			self.assertEqual(created["customer_time_zone"], "Europe/Istanbul")
			stored = trial.helpdesk.tickets[created["name"]]
			self.assertEqual(stored.support_queue, "en")

	def test_cc_p315_c_customer_with_unopened_language_falls_back_to_default_queue(self):
		# German (`de-DE`) is not in contracts/locales.json `open_languages` (`["en", "tr"]`).
		daytime_moment = datetime(2026, 12, 28, 10, 0, 0, tzinfo=UTC)
		with open_cc_p315_trial(site_name="cc-p315-c.example.test") as trial:
			# Verify both with the two-queue trial default (`en`) and a distinct default queue name (`general`)
			# so the test proves routing explicitly selects `default_queue` rather than matching an open queue.
			body_two_queues = {
				"subject": "Rechnung kann nicht geladen werden",
				"description": "Bitte pruefen Sie den Zugriff fuer unser Konto.",
			}
			trial.switch_request(
				user="hans@cc-p315.example.test",
				moment=daytime_moment,
				idempotency_key=str(uuid4()),
				payload=body_two_queues,
			)
			first_created = trial.support_api.create_ticket(**body_two_queues)
			self.assertEqual(first_created["support_queue"], "en")
			self.assertEqual(first_created["customer_language"], "de-DE")
			self.assertEqual(first_created["customer_time_zone"], "Europe/Berlin")

			trial.write_queue_config(two_fake_queues_config(default_queue="general"))
			body_distinct_default = {
				"subject": "Zweite Anfrage auf Deutsch",
				"description": "Sprache ist noch nicht geoeffnet.",
			}
			trial.switch_request(
				user="hans@cc-p315.example.test",
				moment=daytime_moment,
				idempotency_key=str(uuid4()),
				payload=body_distinct_default,
			)
			second_created = trial.support_api.create_ticket(**body_distinct_default)
			self.assertEqual(second_created["support_queue"], "general")
			self.assertEqual(second_created["customer_language"], "de-DE")
			self.assertEqual(second_created["customer_time_zone"], "Europe/Berlin")

	def test_all_queues_closed_falls_back_to_configured_default_queue(self):
		# Sunday 2026-12-27 03:00 UTC when weekday-only `tr` and `en` shifts are both closed.
		sunday_night = datetime(2026, 12, 27, 3, 0, 0, tzinfo=UTC)
		weekday_only_config = {
			"status": "example",
			"default_queue": "en",
			"fallback_languages": ["en"],
			"queues": [
				{
					"queue": "tr",
					"description": "Turkish weekday support queue.",
					"languages": ["tr"],
					"time_zone": "Europe/Istanbul",
					"working_days": ["monday", "tuesday", "wednesday", "thursday", "friday"],
					"start_time": "09:00",
					"end_time": "18:00",
				},
				{
					"queue": "en",
					"description": "US East weekday support queue.",
					"languages": ["en"],
					"time_zone": "America/New_York",
					"working_days": ["monday", "tuesday", "wednesday", "thursday", "friday"],
					"start_time": "09:00",
					"end_time": "18:00",
				},
			],
		}
		with open_cc_p315_trial(
			site_name="cc-p315-weekend.example.test",
			queue_config=weekday_only_config,
		) as trial:
			body = {"subject": "Pazar sabahi bildirimi", "description": "Acil olmayan kayit."}
			trial.switch_request(
				user="ayse@cc-p315.example.test",
				moment=sunday_night,
				idempotency_key=str(uuid4()),
				payload=body,
			)
			created = trial.support_api.create_ticket(**body)
			self.assertEqual(created["support_queue"], "en")

	def test_empty_user_settings_fall_back_to_tenant_system_settings_and_reject_spoofed_fields(self):
		with open_cc_p315_trial(site_name="cc-p315-fallback.example.test") as trial:
			body = {"subject": "Account question", "description": "Checking billing contact."}
			trial.switch_request(
				user="alex@cc-p315.example.test",
				moment=datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC),
				idempotency_key=str(uuid4()),
				payload=body,
			)
			created = trial.support_api.create_ticket(**body)
			self.assertEqual(created["customer_language"], "en-GB")
			self.assertEqual(created["customer_time_zone"], "Europe/London")
			self.assertEqual(created["support_queue"], "en")

			# Client-supplied locale or queue spoofing fields in the request body must be rejected.
			spoofed_payload = {
				"subject": "Spoof attempt",
				"description": "Trying to force queue.",
				"support_queue": "tr",
			}
			trial.switch_request(
				user="alex@cc-p315.example.test",
				idempotency_key=str(uuid4()),
				payload=spoofed_payload,
			)
			with self.assertRaises(trial.frappe_runtime.ValidationError):
				trial.support_api.create_ticket(
					subject="Spoof attempt",
					description="Trying to force queue.",
				)

	def test_queue_config_loader_rejects_duplicate_json_keys_and_invalid_hours(self):
		customer_support_mod = support_harness.customer_support
		duplicate_json = '{"default_queue":"en","default_queue":"tr","queues":[]}'
		with self.assertRaises(customer_support_mod.SupportQueueConfigError):
			customer_support_mod.load_support_queue_config(duplicate_json)

		invalid_hours_json = json.dumps(
			{
				"default_queue": "en",
				"queues": [
					{
						"queue": "tr",
						"description": "Equal start and end time is invalid.",
						"languages": ["tr"],
						"time_zone": "Europe/Istanbul",
						"working_days": ["monday"],
						"start_time": "09:00",
						"end_time": "09:00",
					}
				],
			}
		)
		with self.assertRaises(customer_support_mod.SupportQueueConfigError):
			customer_support_mod.load_support_queue_config(invalid_hours_json)

	def test_every_ticket_custom_field_queue_entry_and_contract_field_has_description(self):
		support_setup = importlib.import_module("platform_core.setup.support")
		self.assertGreaterEqual(len(support_setup.SUPPORT_TICKET_CUSTOM_FIELDS), 5)
		field_names = {entry["fieldname"] for entry in support_setup.SUPPORT_TICKET_CUSTOM_FIELDS}
		self.assertIn("custom_plt_customer_language", field_names)
		self.assertIn("custom_plt_customer_time_zone", field_names)
		self.assertIn("custom_plt_support_queue", field_names)
		for entry in support_setup.SUPPORT_TICKET_CUSTOM_FIELDS:
			with self.subTest(fieldname=entry["fieldname"]):
				self.assertIsInstance(entry.get("description"), str)
				self.assertTrue(str(entry["description"]).strip())

		self.assertTrue(BUNDLED_QUEUE_CONFIG_PATH.is_file())
		bundled_config = support_harness.customer_support.read_support_queue_config_file(
			BUNDLED_QUEUE_CONFIG_PATH
		)
		self.assertEqual(bundled_config.default_queue, "en")
		for rule in bundled_config.queues:
			with self.subTest(queue=rule.queue):
				self.assertTrue(rule.description.strip())

		contract_text = OPENAPI_CONTRACT_PATH.read_text(encoding="utf-8")
		self.assertIn("/api/method/platform_core.api.support.create_ticket:", contract_text)
		self.assertIn("customer_language:", contract_text)
		self.assertIn("customer_time_zone:", contract_text)
		self.assertIn("support_queue:", contract_text)

	def test_frappe_gateway_persists_locale_and_queue_and_setup_installs_custom_fields(self):
		support_setup = importlib.import_module("platform_core.setup.support")
		installed_fields: list[tuple[str, dict[str, object]]] = []
		created_docs: dict[str, object] = {}

		with ExitStack() as cleanup_stack:
			if not support_harness.REAL_FRAPPE and support_harness._STAND_IN_MODULES is not None:
				cleanup_stack.enter_context(patch.dict(sys.modules, support_harness._STAND_IN_MODULES))
			frappe_runtime = sys.modules["frappe"]
			custom_pkg = support_harness._stand_in_module("frappe.custom")
			custom_doctype_pkg = support_harness._stand_in_module("frappe.custom.doctype")
			custom_field_pkg = support_harness._stand_in_module("frappe.custom.doctype.custom_field")
			custom_field_mod = support_harness._stand_in_module(
				"frappe.custom.doctype.custom_field.custom_field",
				create_custom_field=lambda doctype, definition: installed_fields.append(
					(doctype, definition)
				),
			)
			cleanup_stack.enter_context(
				patch.dict(
					sys.modules,
					{
						"frappe.custom": custom_pkg,
						"frappe.custom.doctype": custom_doctype_pkg,
						"frappe.custom.doctype.custom_field": custom_field_pkg,
						"frappe.custom.doctype.custom_field.custom_field": custom_field_mod,
					},
				)
			)

			def fake_get_doc(arg_one: object, arg_two: object = None):
				if isinstance(arg_one, dict):
					permission_calls: list[str] = []

					def insert_doc():
						doc_record.name = "HD-REAL-0001"
						doc_record.modified = "2026-12-28 08:30:00.000000"
						created_docs[doc_record.name] = doc_record
						return doc_record

					doc_record = SimpleNamespace(
						**arg_one,
						name="",
						modified="",
						permission_calls=permission_calls,
						check_permission=lambda action: permission_calls.append(action),
						insert=insert_doc,
					)
					return doc_record
				return created_docs[str(arg_two)]

			db_double = SimpleNamespace(
				exists=lambda doctype, name=None: (
					True if (doctype, name) == ("DocType", "HD Ticket") else str(name) in created_docs
				),
			)
			cleanup_stack.enter_context(patch.object(frappe_runtime, "db", db_double, create=True))
			cleanup_stack.enter_context(patch.object(frappe_runtime, "get_doc", fake_get_doc, create=True))

			# Unrelated app installation leaves HD Ticket untouched; helpdesk installation creates fields.
			support_setup.ensure_fields("other_app")
			self.assertEqual(installed_fields, [])
			support_setup.ensure_fields("helpdesk")
			self.assertEqual(len(installed_fields), len(support_setup.SUPPORT_TICKET_CUSTOM_FIELDS))
			self.assertTrue(all(target == "HD Ticket" for target, _field in installed_fields))

			gateway = support_harness.customer_support.FrappeHelpdeskTicketGateway()
			scope = support_harness.customer_support.TenantSupportScope(
				company="org-cc-p315",
				site="cc-p315.example.test",
				user="ayse@cc-p315.example.test",
			)
			snapshot = gateway.create_ticket(
				scope=scope,
				subject="Gercek gecit testi",
				description="Alanlar HD Ticket uzerine yazilir.",
				customer_language="tr-TR",
				customer_time_zone="Europe/Istanbul",
				support_queue="tr",
			)
			self.assertEqual(snapshot.name, "HD-REAL-0001")
			self.assertEqual(snapshot.customer_language, "tr-TR")
			self.assertEqual(snapshot.customer_time_zone, "Europe/Istanbul")
			self.assertEqual(snapshot.support_queue, "tr")
			reloaded = gateway.read_ticket("HD-REAL-0001")
			self.assertIsNotNone(reloaded)
			self.assertEqual(reloaded.support_queue, "tr")
			self.assertEqual(reloaded.customer_language, "tr-TR")
			self.assertEqual(reloaded.customer_time_zone, "Europe/Istanbul")


if __name__ == "__main__":
	unittest.main()
