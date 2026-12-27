# SPDX-License-Identifier: AGPL-3.0
# ruff: noqa: RUF001
"""CC-P316: outage, maintenance and recovery announcement templates in every open language.

Expected behaviour from task CC-P316 and contracts/locale-and-notifications.md:

- Three templates exist for outage, scheduled maintenance and service recovery announcements.
- Their keys are listed in contracts/critical_messages.json and checked across every open
  language in contracts/locales.json.
- CC-P316-A: when a template is missing its Turkish translation, the contract test fails.
- CC-P316-B: when a maintenance announcement goes to a Turkish user, the date is written in
  the recipient's language and time zone as `27 Kasım 2026`.

Each test case runs on an isolated synthetic Press trial site ("cc-p316.test") without live
network calls or a status page service. Operations triggers announcement delivery explicitly.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p316.py' -v
"""

from __future__ import annotations

import copy
import csv
import hashlib
import importlib
import importlib.util
import json
import re
import shutil
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
APP_ROOT = TESTS_DIR.parent
APP_DIR = APP_ROOT / "press_tr"
REPO_ROOT = APP_ROOT.parents[1]
CONTRACTS_DIR = REPO_ROOT / "contracts"

TRIAL_SITE = "cc-p316.test"
SERVICE_NAME = "cc-p316.example.test"
OPERATOR = "operator@cc-p316.test"
TURKISH_USER = "tr.user@cc-p316.test"
BRITISH_USER = "gb.user@cc-p316.test"
NEW_YORK_USER = "ny.user@cc-p316.test"
TENANT_FALLBACK_USER = "tenant.user@cc-p316.test"
CLOSED_LOCALE_USER = "closed.user@cc-p316.test"
SUPPRESSED_USER = "blocked.user@cc-p316.test"

ANNOUNCEMENT_KEYS = (
	"status.outage_announcement",
	"status.maintenance_announcement",
	"status.recovery_announcement",
)


def _load_module(module_name: str, path: Path) -> ModuleType:
	spec = importlib.util.spec_from_file_location(module_name, path)
	if spec is None or spec.loader is None:
		raise ImportError(f"Cannot load {path}")
	loaded = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(loaded)
	return loaded


class PermissionDenied(Exception):
	pass


class CCP316TrialSite:
	"""Isolated synthetic trial site ('cc-p316.test') with users, settings and an Email Queue."""

	def __init__(
		self,
		*,
		roles: tuple[str, ...] = ("System Manager",),
		operator_lang: str = "en",
		tenant_language: str = "en-GB",
		site_time_zone: str = "UTC",
	):
		self.site = TRIAL_SITE
		self.roles = set(roles)
		self.operator_lang = operator_lang
		self.tenant_language = tenant_language
		self.site_time_zone = site_time_zone
		self.users: dict[str, dict[str, object]] = {}
		self.blocked_addresses: set[str] = set()
		self.queued_messages: list[dict[str, object]] = []
		self.stored_announcements: dict[str, dict[str, object]] = {}
		self.failing: set[str] = set()
		self.steps: list[str] = []
		self.jobs: list[tuple[str, dict[str, object]]] = []
		self.logged_errors: list[dict[str, str]] = []
		self.translations = self._read_catalog(APP_DIR / "translations" / "tr.csv")

	@staticmethod
	def _read_catalog(csv_path: Path) -> dict[tuple[str, str | None], str]:
		catalog: dict[tuple[str, str | None], str] = {}
		with csv_path.open(encoding="utf-8", newline="") as stream:
			for row in csv.reader(stream):
				if len(row) == 3:
					catalog[(row[0], row[2] or None)] = row[1]
		return catalog

	def add_user(
		self,
		email: str,
		*,
		language: str | None = None,
		time_zone: str | None = None,
		enabled: int = 1,
	) -> None:
		self.users[email] = {
			"language": language or "",
			"time_zone": time_zone or "",
			"enabled": enabled,
		}

	def fail_if_asked(self, step: str) -> None:
		if step in self.failing:
			raise RuntimeError(f"{step} failed for {BRITISH_USER}")

	def run_jobs(self) -> None:
		"""Run the queued background jobs, as a worker does after the commit."""
		while self.jobs:
			method, arguments = self.jobs.pop(0)
			module_name, _dot, function = method.rpartition(".")
			getattr(importlib.import_module(module_name), function)(**arguments)

	def translate(self, source_text: str, lang: str | None = None, context: str | None = None) -> str:
		chosen_lang = (lang or self.operator_lang or "en").split("-", 1)[0].lower()
		if chosen_lang == "tr":
			return self.translations.get((source_text, context), source_text)
		return source_text

	def frappe_modules(self) -> dict[str, ModuleType]:
		framework = ModuleType("frappe")
		framework.__path__ = []
		framework.PermissionError = PermissionDenied
		framework._ = self.translate
		framework.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
		framework.QueryTimeoutError = type("QueryTimeoutError", (Exception,), {})
		framework._dict = lambda **fields: SimpleNamespace(**fields)
		framework.local = SimpleNamespace(
			site=self.site,
			lang=self.operator_lang,
			response={},
		)
		framework.session = SimpleNamespace(user=OPERATOR)

		def only_for(role: str) -> None:
			if role not in self.roles:
				raise PermissionDenied(role)

		def get_value(doctype: str, name: str, fieldname: str):
			if doctype == "User":
				user_row = self.users.get(name)
				return user_row.get(fieldname) if user_row else None
			raise AssertionError(f"Unexpected get_value({doctype!r}, {name!r}, {fieldname!r})")

		def get_single_value(doctype: str, fieldname: str):
			if doctype == "System Settings":
				if fieldname == "language":
					return self.tenant_language
				if fieldname == "time_zone":
					return self.site_time_zone
			raise AssertionError(f"Unexpected get_single_value({doctype!r}, {fieldname!r})")

		def exists(doctype: str, filters=None) -> bool:
			if doctype == "Email Queue" and isinstance(filters, dict):
				wanted_id = filters.get("message_id")
				return any(queued.get("message_id") == wanted_id for queued in self.queued_messages)
			if doctype == "PTR Email Suppression" and isinstance(filters, str):
				blocked_keys = {
					hashlib.sha256(addr.strip().lower().encode("utf-8")).hexdigest()
					for addr in self.blocked_addresses
				}
				return filters in blocked_keys
			if doctype == "PTR Status Announcement":
				return filters in self.stored_announcements
			return False

		def get_doc(payload: dict[str, object]):
			def insert() -> None:
				self.fail_if_asked("insert")
				self.stored_announcements[str(payload["announcement_key"])] = payload

			return SimpleNamespace(insert=insert)

		def sendmail(**kwargs) -> None:
			self.steps.append("mail")
			self.queued_messages.append(kwargs)

		framework.get_doc = get_doc
		framework.get_all = lambda *_args, **_kwargs: []
		framework.only_for = only_for
		framework.sendmail = sendmail
		framework.db = SimpleNamespace(
			get_value=get_value,
			get_single_value=get_single_value,
			exists=exists,
			rollback=lambda: self.fail_if_asked("rollback"),
		)

		def log_error(**fields) -> None:
			self.fail_if_asked("log")
			self.logged_errors.append(fields)

		def enqueue(method: str, *, queue: str, enqueue_after_commit: bool, **arguments) -> None:
			self.fail_if_asked("enqueue")
			if not enqueue_after_commit:
				raise AssertionError("The panel job must wait for the commit of the mails.")
			self.steps.append("job")
			self.jobs.append((method, copy.deepcopy(arguments)))

		framework.log_error = log_error
		framework.logger = lambda *_args, **_kwargs: SimpleNamespace(error=lambda *_fields: None)
		framework.enqueue = enqueue

		framework_utils = ModuleType("frappe.utils")
		framework_utils.strip_html_tags = lambda raw: re.sub(r"<[^>]+>", "", raw or "")
		framework_utils.get_system_timezone = lambda: self.site_time_zone
		framework.utils = framework_utils

		return {"frappe": framework, "frappe.utils": framework_utils}


class CCP316ContractTest(unittest.TestCase):
	"""CC-P316-A: contract tests enforce all three announcement templates in every open language."""

	def setUp(self):
		self.locale_contract = _load_module(
			"cc_p316_locale_contract",
			CONTRACTS_DIR / "tests" / "test_locale_contract.py",
		)
		self.translation_contract = _load_module(
			"cc_p316_translation_contract",
			TESTS_DIR / "test_translation_contract.py",
		)

	def _critical_entries(self) -> dict[str, dict]:
		entries = json.loads((CONTRACTS_DIR / "critical_messages.json").read_text(encoding="utf-8"))["messages"]
		return {entry["key"]: entry for entry in entries}

	def _run_case(self, test_case: unittest.TestCase) -> unittest.TestResult:
		outcome = unittest.TestResult()
		test_case.run(outcome)
		return outcome

	def test_critical_messages_lists_outage_maintenance_and_recovery_templates(self):
		by_key = self._critical_entries()
		for required_key in ANNOUNCEMENT_KEYS:
			with self.subTest(key=required_key):
				self.assertIn(required_key, by_key)
				places = by_key[required_key]["used_in"]
				self.assertTrue(places)
				for place in places:
					self.assertEqual(place["surface"], "backend")
					self.assertEqual(place["app"], "apps/press_tr/press_tr")
					self.assertTrue(place.get("template"))
					self.assertTrue((REPO_ROOT / place["app"] / place["template"]).is_file())

		for check_name in (
			"test_every_entry_has_name_purpose_and_places",
			"test_backend_message_exists_in_every_translated_language",
		):
			with self.subTest(contract_check=check_name):
				outcome = self._run_case(self.locale_contract.CriticalMessagesTest(check_name))
				self.assertTrue(outcome.wasSuccessful(), outcome.failures + outcome.errors)

	def test_cc_p316_a_missing_turkish_template_fails_contract_test(self):
		by_key = self._critical_entries()
		for required_key in ANNOUNCEMENT_KEYS:
			source_to_drop = by_key[required_key]["used_in"][0]["source"]
			with self.subTest(missing_key=required_key), tempfile.TemporaryDirectory() as tmp_dir:
				sandbox_root = Path(tmp_dir)
				sandbox_app = sandbox_root / "apps" / "press_tr" / "press_tr"
				shutil.copytree(APP_DIR / "templates", sandbox_app / "templates")
				shutil.copy2(APP_DIR / "status_pages.py", sandbox_app / "status_pages.py")
				(sandbox_app / "translations").mkdir(parents=True)

				with (
					(APP_DIR / "translations" / "tr.csv").open(encoding="utf-8", newline="") as original,
					(sandbox_app / "translations" / "tr.csv").open("w", encoding="utf-8", newline="") as edited,
				):
					writer = csv.writer(edited, lineterminator="\n")
					for row in csv.reader(original):
						if row and row[0] == source_to_drop and row[2] == "press_tr.announcement":
							continue
						writer.writerow(row)

				only_announcements = {
					"info": {"title": "Critical message keys", "version": "0.1.0"},
					"paths": {},
					"$comment": "Isolated CC-P316-A check.",
					"messages": [by_key[key] for key in ANNOUNCEMENT_KEYS],
				}
				sandbox_critical = sandbox_root / "critical_messages.json"
				sandbox_critical.write_text(json.dumps(only_announcements), encoding="utf-8")

				with (
					patch.object(self.locale_contract, "ROOT", sandbox_root),
					patch.object(self.locale_contract, "CRITICAL", sandbox_critical),
				):
					outcome = self._run_case(
						self.locale_contract.CriticalMessagesTest(
							"test_backend_message_exists_in_every_translated_language"
						)
					)
				self.assertFalse(outcome.wasSuccessful(), f"Contract test should fail when {required_key} misses tr")

				with patch.object(self.translation_contract, "APP", sandbox_app):
					translation_outcome = self._run_case(
						self.translation_contract.TranslationContractTest(
							"test_html_templates_have_turkish_translations"
						)
					)
				self.assertFalse(
					translation_outcome.wasSuccessful(),
					f"Translation contract test should fail when {required_key} misses tr",
				)

	def test_contract_test_searches_every_newly_opened_language_and_template_body_strings(self):
		by_key = self._critical_entries()
		with tempfile.TemporaryDirectory() as tmp_dir:
			sandbox_root = Path(tmp_dir)
			sandbox_app = sandbox_root / "apps" / "press_tr" / "press_tr"
			shutil.copytree(APP_DIR / "templates", sandbox_app / "templates")
			shutil.copy2(APP_DIR / "status_pages.py", sandbox_app / "status_pages.py")
			shutil.copytree(APP_DIR / "translations", sandbox_app / "translations")

			only_announcements = {
				"info": {"title": "Critical message keys", "version": "0.1.0"},
				"paths": {},
				"$comment": "Isolated open-language check.",
				"messages": [by_key[key] for key in ANNOUNCEMENT_KEYS],
			}
			sandbox_critical = sandbox_root / "critical_messages.json"
			sandbox_critical.write_text(json.dumps(only_announcements), encoding="utf-8")
			sandbox_locales = sandbox_root / "locales.json"
			locales_payload = json.loads((CONTRACTS_DIR / "locales.json").read_text(encoding="utf-8"))
			locales_payload["translated_languages"] = ["en", "tr", "fr"]
			sandbox_locales.write_text(json.dumps(locales_payload), encoding="utf-8")

			with (
				patch.object(self.locale_contract, "ROOT", sandbox_root),
				patch.object(self.locale_contract, "CRITICAL", sandbox_critical),
				patch.object(self.locale_contract, "LOCALES", sandbox_locales),
			):
				outcome = self._run_case(
					self.locale_contract.CriticalMessagesTest(
						"test_backend_message_exists_in_every_translated_language"
					)
				)
			self.assertFalse(outcome.wasSuccessful(), "Opening fr without translations must fail contract test")

			# Even if OPEN_LANGUAGES is updated to include fr, missing MONTHS['fr'] fails the contract check.
			patched_status_pages = sandbox_app / "status_pages.py"
			patched_status_pages.write_text(
				patched_status_pages.read_text(encoding="utf-8").replace(
					'OPEN_LANGUAGES = ("en", "tr")',
					'OPEN_LANGUAGES = ("en", "tr", "fr")',
				),
				encoding="utf-8",
			)
			with (
				patch.object(self.locale_contract, "LOCALES", sandbox_locales),
				patch.object(self.locale_contract, "PRESS_STATUS_PAGES", patched_status_pages),
			):
				months_outcome = self._run_case(
					self.locale_contract.CriticalMessagesTest(
						"test_press_status_announcement_locales_match_contract"
					)
				)
			self.assertFalse(months_outcome.wasSuccessful(), "Opening fr without MONTHS['fr'] must fail contract test")


class CCP316AnnouncementDeliveryTest(unittest.TestCase):
	"""CC-P316-B: announcements format dates and times in the recipient's language and time zone."""

	def _load_status_pages(self, site: CCP316TrialSite) -> ModuleType:
		modules = site.frappe_modules()
		active_patch = patch.dict(sys.modules, modules)
		active_patch.start()
		self.addCleanup(active_patch.stop)
		# Each site needs its own copy of the modules that keep a reference to the framework.
		for loaded in ("press_tr.service_announcements", "press_tr.panel_values"):
			sys.modules.pop(loaded, None)
		status_pages = _load_module("press_tr.status_pages", APP_DIR / "status_pages.py")
		package = ModuleType("press_tr")
		package.__path__ = [str(APP_DIR)]
		package.status_pages = status_pages
		pkg_patch = patch.dict(sys.modules, {"press_tr": package, "press_tr.status_pages": status_pages})
		pkg_patch.start()
		self.addCleanup(pkg_patch.stop)
		return status_pages

	def test_cc_p316_b_maintenance_announcement_writes_turkish_date_in_recipient_timezone(self):
		site = CCP316TrialSite(operator_lang="en", tenant_language="en-GB", site_time_zone="UTC")
		site.add_user(TURKISH_USER, language="tr", time_zone="Europe/Istanbul")
		site.add_user(BRITISH_USER, language="en-GB", time_zone="Europe/London")
		status_pages = self._load_status_pages(site)

		# 2026-11-26 22:30 UTC is 27 November 2026 at 01:30 in Europe/Istanbul (UTC+03:00),
		# while still 26 November 2026 at 22:30 in Europe/London (UTC+00:00).
		announcement = status_pages.MaintenanceAnnouncement(
			service=SERVICE_NAME,
			starts_at=datetime(2026, 11, 26, 22, 30, tzinfo=UTC),
			ends_at=datetime(2026, 11, 27, 0, 30, tzinfo=UTC),
			event_key="maint-1",
		)

		deliveries = status_pages.send_status_announcement([TURKISH_USER, BRITISH_USER], announcement)

		self.assertEqual(len(deliveries), 2)
		self.assertTrue(all(delivery.delivered for delivery in deliveries))
		self.assertEqual(len(site.queued_messages), 2)

		turkish_mail, british_mail = site.queued_messages
		self.assertEqual(turkish_mail["recipients"], [TURKISH_USER])
		self.assertEqual(turkish_mail["email_headers"]["Content-Language"], "tr")
		self.assertEqual(turkish_mail["subject"], f"Planlı bakım duyurusu: {SERVICE_NAME}")
		self.assertIn('<html lang="tr" dir="ltr">', turkish_mail["message"])
		self.assertIn("27 Kasım 2026, 01:30", turkish_mail["message"])
		self.assertIn("27 Kasım 2026, 03:30", turkish_mail["message"])
		self.assertIn("Europe/Istanbul (UTC+03:00)", turkish_mail["message"])
		self.assertNotIn("November", turkish_mail["message"])

		self.assertEqual(british_mail["recipients"], [BRITISH_USER])
		self.assertEqual(british_mail["email_headers"]["Content-Language"], "en-GB")
		self.assertEqual(british_mail["subject"], f"Scheduled maintenance: {SERVICE_NAME}")
		self.assertIn('<html lang="en-GB" dir="ltr">', british_mail["message"])
		self.assertIn("26 November 2026, 22:30", british_mail["message"])
		self.assertIn("27 November 2026, 00:30", british_mail["message"])
		self.assertIn("Europe/London (UTC+00:00)", british_mail["message"])

		# Sending an announcement never mutates the operator's active session language.
		self.assertEqual(sys.modules["frappe"].local.lang, "en")

	def test_outage_and_recovery_templates_format_date_and_time_per_recipient(self):
		site = CCP316TrialSite()
		site.add_user(TURKISH_USER, language="tr-TR", time_zone="Europe/Istanbul")
		site.add_user(BRITISH_USER, language="en-GB", time_zone="Europe/London")
		site.add_user(NEW_YORK_USER, language="en-US", time_zone="America/New_York")
		status_pages = self._load_status_pages(site)

		outage = status_pages.OutageAnnouncement(
			service=SERVICE_NAME,
			started_at="2026-11-27T09:15:00Z",
			event_key="outage-1",
		)
		recovery = status_pages.RecoveryAnnouncement(
			service=SERVICE_NAME,
			resolved_at=datetime(2026, 11, 27, 11, 45, tzinfo=UTC),
			event_key="recovery-1",
		)

		status_pages.send_status_announcement([TURKISH_USER, BRITISH_USER, NEW_YORK_USER], outage)
		status_pages.send_status_announcement([TURKISH_USER, BRITISH_USER, NEW_YORK_USER], recovery)

		self.assertEqual(len(site.queued_messages), 6)
		tr_outage, gb_outage, ny_outage, tr_recovery, gb_recovery, ny_recovery = site.queued_messages

		self.assertEqual(tr_outage["subject"], f"Hizmet kesintisi: {SERVICE_NAME}")
		self.assertIn("27 Kasım 2026, 12:15", tr_outage["message"])
		self.assertIn("Europe/Istanbul (UTC+03:00)", tr_outage["message"])

		self.assertEqual(gb_outage["subject"], f"Service outage: {SERVICE_NAME}")
		self.assertIn("27 November 2026, 09:15", gb_outage["message"])
		self.assertIn("Europe/London (UTC+00:00)", gb_outage["message"])

		self.assertEqual(ny_outage["subject"], f"Service outage: {SERVICE_NAME}")
		self.assertIn("November 27, 2026, 04:15", ny_outage["message"])
		self.assertIn("America/New_York (UTC-05:00)", ny_outage["message"])

		self.assertEqual(tr_recovery["subject"], f"Hizmet normale döndü: {SERVICE_NAME}")
		self.assertIn("27 Kasım 2026, 14:45", tr_recovery["message"])
		self.assertEqual(gb_recovery["subject"], f"Service restored: {SERVICE_NAME}")
		self.assertIn("27 November 2026, 11:45", gb_recovery["message"])
		self.assertIn("November 27, 2026, 06:45", ny_recovery["message"])

	def test_fallbacks_deduplication_suppression_escaping_and_operator_guard(self):
		site = CCP316TrialSite(tenant_language="tr", site_time_zone="Europe/Istanbul")
		site.add_user(TENANT_FALLBACK_USER, language=None, time_zone=None)
		site.add_user(CLOSED_LOCALE_USER, language="de", time_zone="Mars/Olympus")
		site.add_user(SUPPRESSED_USER, language="tr", time_zone="Europe/Istanbul")
		site.blocked_addresses.add(SUPPRESSED_USER)
		status_pages = self._load_status_pages(site)

		unsafe_service = "<script>alert(1)</script> & core"
		maintenance = status_pages.MaintenanceAnnouncement(
			service=unsafe_service,
			starts_at="2026-11-27T09:00:00+00:00",
			ends_at="2026-11-27T10:00:00+00:00",
			event_key="dedupe-1",
		)

		first_batch = status_pages.send_status_announcement(
			[TENANT_FALLBACK_USER, CLOSED_LOCALE_USER, SUPPRESSED_USER],
			maintenance,
			show_in_panel=True,
		)
		second_batch = status_pages.send_status_announcement(
			[TENANT_FALLBACK_USER],
			maintenance,
			show_in_panel=True,
		)

		self.assertEqual([row.delivered for row in first_batch], [True, True, False])
		self.assertEqual([row.delivered for row in second_batch], [False])
		self.assertEqual(len(site.queued_messages), 2)
		site.run_jobs()
		# CW-P47: the panel band reads one stored record of the same event.
		stored = list(site.stored_announcements.values())
		self.assertEqual([(row["kind"], row["service"]) for row in stored], [("maintenance", unsafe_service)])

		for queued in site.queued_messages:
			self.assertEqual(queued["email_headers"]["Content-Language"], "tr")
			self.assertIn("27 Kasım 2026, 12:00", queued["message"])
			self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; core", queued["message"])
			self.assertNotIn("<script>", queued["message"])

		with self.assertRaises(ValueError):
			status_pages.OutageAnnouncement(service=SERVICE_NAME, started_at=datetime(2026, 11, 27, 9, 0))
		with self.assertRaises(ValueError):
			status_pages.MaintenanceAnnouncement(
				service=SERVICE_NAME,
				starts_at=datetime(2026, 11, 27, 10, 0, tzinfo=UTC),
				ends_at=datetime(2026, 11, 27, 9, 0, tzinfo=UTC),
			)

		non_operator_site = CCP316TrialSite(roles=())
		non_operator_site.add_user(TURKISH_USER, language="tr", time_zone="Europe/Istanbul")
		restricted_module = self._load_status_pages(non_operator_site)
		with self.assertRaises(PermissionDenied):
			restricted_module.send_status_announcement(
				[TURKISH_USER],
				restricted_module.OutageAnnouncement(
					service=SERVICE_NAME,
					started_at=datetime(2026, 11, 27, 9, 0, tzinfo=UTC),
					event_key="denied-1",
				),
			)
		self.assertEqual(non_operator_site.queued_messages, [])
		self.assertEqual(non_operator_site.stored_announcements, {})

	def test_an_announcement_reaches_the_panel_only_when_the_operator_asks(self):
		site = CCP316TrialSite()
		site.add_user(BRITISH_USER, language="en-GB", time_zone="Europe/London")
		status_pages = self._load_status_pages(site)
		outage = status_pages.OutageAnnouncement(
			service=SERVICE_NAME, started_at=datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
		)
		status_pages.send_status_announcement([BRITISH_USER], outage)
		self.assertEqual(len(site.queued_messages), 1)
		self.assertEqual((site.jobs, site.stored_announcements), ([], {}))
		status_pages.send_status_announcement([BRITISH_USER], outage, show_in_panel=True)
		site.run_jobs()
		self.assertEqual(len(site.stored_announcements), 1)

	def test_a_failed_panel_step_never_stops_or_undoes_the_mails(self):
		"""The mails are queued first. The panel record is written later in its own transaction."""
		for failing in ("enqueue", "insert", "rollback", "log"):
			with self.subTest(failing=failing):
				site = CCP316TrialSite()
				site.add_user(BRITISH_USER, language="en-GB", time_zone="Europe/London")
				site.failing = {failing} if failing in ("enqueue", "insert") else {"insert", failing}
				status_pages = self._load_status_pages(site)
				outage = status_pages.OutageAnnouncement(
					service="x" * 141, started_at=datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
				)
				sent = status_pages.send_status_announcement([BRITISH_USER], outage, show_in_panel=True)
				self.assertEqual([row.delivered for row in sent], [True])
				self.assertEqual(site.steps[0], "mail")
				self.assertEqual(site.stored_announcements, {})
				site.run_jobs()
				self.assertEqual(len(site.queued_messages), 1)
				self.assertEqual(site.stored_announcements, {})
				self.assertNotIn(BRITISH_USER, str(site.logged_errors))
				if failing in ("enqueue", "insert"):
					self.assertEqual([row["message"] for row in site.logged_errors], ["RuntimeError"])

	def test_the_worker_can_retry_the_panel_job_after_a_deadlock_or_lock_timeout(self):
		for error_name in ("QueryDeadlockError", "QueryTimeoutError"):
			with self.subTest(error=error_name):
				site = CCP316TrialSite()
				site.add_user(BRITISH_USER, language="en-GB", time_zone="Europe/London")
				status_pages = self._load_status_pages(site)
				outage = status_pages.OutageAnnouncement(
					service=SERVICE_NAME, started_at=datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
				)
				status_pages.send_status_announcement([BRITISH_USER], outage, show_in_panel=True)
				error = getattr(sys.modules["frappe"], error_name)
				with patch("press_tr.service_announcements.record", side_effect=error), self.assertRaises(error):
					site.run_jobs()
				self.assertEqual(site.logged_errors, [])

	def test_rendered_announcements_contain_no_banned_white_label_words(self):
		status_page_tests = _load_module("cc_p316_status_scan", TESTS_DIR / "test_status_pages.py")
		site = CCP316TrialSite()
		site.add_user(TURKISH_USER, language="tr", time_zone="Europe/Istanbul")
		site.add_user(BRITISH_USER, language="en-GB", time_zone="Europe/London")
		status_pages = self._load_status_pages(site)
		service = status_pages.default_announcement_service()

		samples = (
			status_pages.OutageAnnouncement(
				service=SERVICE_NAME,
				started_at=datetime(2026, 11, 27, 9, 0, tzinfo=UTC),
			),
			status_pages.MaintenanceAnnouncement(
				service=SERVICE_NAME,
				starts_at=datetime(2026, 11, 27, 9, 0, tzinfo=UTC),
				ends_at=datetime(2026, 11, 27, 11, 0, tzinfo=UTC),
			),
			status_pages.RecoveryAnnouncement(
				service=SERVICE_NAME,
				resolved_at=datetime(2026, 11, 27, 11, 0, tzinfo=UTC),
			),
		)
		for sample in samples:
			for recipient in (TURKISH_USER, BRITISH_USER):
				with self.subTest(kind=sample.kind, recipient=recipient):
					rendered = service.render_for_recipient(recipient, sample)
					self.assertEqual(status_page_tests.banned_words(rendered.subject), [])
					self.assertEqual(status_page_tests.banned_words(rendered.html), [])
					self.assertEqual(status_page_tests.banned_words(rendered.text), [])
					self.assertNotIn("100vh", rendered.html)

	def test_maintenance_crossing_dst_transition_shows_both_utc_offsets(self):
		site = CCP316TrialSite()
		site.add_user(BRITISH_USER, language="en-GB", time_zone="Europe/London")
		status_pages = self._load_status_pages(site)
		service = status_pages.default_announcement_service()

		# London moves clocks back on 25 October 2026: 00:30Z is 01:30 UTC+01:00, 02:30Z is 02:30 UTC+00:00.
		dst_maintenance = status_pages.MaintenanceAnnouncement(
			service=SERVICE_NAME,
			starts_at=datetime(2026, 10, 25, 0, 30, tzinfo=UTC),
			ends_at=datetime(2026, 10, 25, 2, 30, tzinfo=UTC),
		)
		rendered = service.render_for_recipient(BRITISH_USER, dst_maintenance)
		self.assertIn("25 October 2026, 01:30 (UTC+01:00)", rendered.html)
		self.assertIn("25 October 2026, 02:30 (UTC+00:00)", rendered.html)
		self.assertIn("Europe/London (UTC+01:00, UTC+00:00)", rendered.html)
		self.assertIn("UTC+01:00", rendered.text)
		self.assertIn("UTC+00:00", rendered.text)


if __name__ == "__main__":
	unittest.main()
