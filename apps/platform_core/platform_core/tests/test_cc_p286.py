# SPDX-License-Identifier: MIT
"""CC-P286: versioned and gzip-compressed mobile language pack endpoint.

Expected behaviour comes from task CC-P286 and
`contracts/platform_core-mobile.openapi.yaml`:

- CC-P286-A: requesting the `tr` pack returns HTTP 200 with `Content-Encoding: gzip`,
  a gzip-compressed JSON body, the SHA-256 `version` digest (matching `ETag`),
  the requested language, its root language, and the offline collation rule version.
- CC-P286-B: requesting the same version with `If-None-Match` returns HTTP 304
  with an empty body.
- CC-P286-C: requesting a language that is not open in `contracts/locales.json`
  is rejected with HTTP 400 (`language_not_open`).
"""

from __future__ import annotations

import gzip
import importlib
import importlib.util
import json
import sys
import tempfile
import time
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

APP_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = APP_ROOT.parents[1]
SITE_NAME = "cc-p286.localhost"
ACCOUNT_EMAIL = "phone.reader@cc-p286.test"
FOREIGN_EMAIL = "other.reader@cc-p286.test"
ISSUER_URL = "https://identity.cc-p286.test/realms/tenant"


class _FakePipeline:
	def __init__(self, counters: dict[str, int]) -> None:
		self._counters = counters
		self._queued: list[tuple[str, str]] = []

	def __enter__(self) -> _FakePipeline:
		return self

	def __exit__(self, exc_type, exc, traceback) -> bool:
		return False

	def incr(self, cache_key: str) -> None:
		self._queued.append(("incr", cache_key))

	def expire(self, cache_key: str, seconds: int) -> None:
		self._queued.append(("expire", f"{cache_key}:{seconds}"))

	def execute(self) -> list[int | bool]:
		outcomes: list[int | bool] = []
		for operation_kind, target_key in self._queued:
			if operation_kind == "incr":
				updated_count = self._counters.get(target_key, 0) + 1
				self._counters[target_key] = updated_count
				outcomes.append(updated_count)
			else:
				outcomes.append(True)
		return outcomes


class _FakeCache:
	def __init__(self) -> None:
		self._counters: dict[str, int] = {}

	@staticmethod
	def make_key(raw_key: str) -> str:
		return raw_key

	def pipeline(self) -> _FakePipeline:
		return _FakePipeline(self._counters)

	def eval(self, *_args, **_kwargs) -> int:
		return 1

	def get_value(self, *_args, **_kwargs):
		return None


class _FakeDatabase:
	def __init__(self, installations: dict[str, SimpleNamespace]) -> None:
		self._installations = installations

	def exists(self, doctype: str, filters=None) -> bool:
		if doctype == "DocType":
			return filters in {
				"PLT Identity Link",
				"PLT Mobile Installation",
				"PLT Revoked Mobile Session",
				"Translation",
			}
		if doctype == "PLT Revoked Mobile Session":
			return False
		if doctype == "PLT Mobile Installation" and isinstance(filters, str):
			return filters in self._installations
		return False

	def get_value(self, doctype: str, filters, fieldname=None, as_dict: bool = False, **_kwargs):
		if doctype == "User":
			if fieldname == "enabled":
				return 1
			if as_dict:
				return SimpleNamespace(name=str(filters), enabled=1, mobile_tokens_revoked_before="0")
		if doctype == "PLT Identity Link":
			return (ISSUER_URL, "subject-reader-01")
		if doctype == "PLT Mobile Revoked Session":
			return None
		if doctype == "PLT Mobile Sequence" and filters == "site":
			return SimpleNamespace(sequence=1, retention_floor=0)
		if doctype == "PLT Mobile Installation" and isinstance(filters, str):
			return self._installations.get(filters)
		return None

	def get_all(self, *_args, **_kwargs) -> list[dict[str, str]]:
		return []

	def rollback(self) -> None:
		return None


class _DeadlockError(Exception):
	pass


class _TimeoutError(Exception):
	pass


def _build_stand_in_frappe(
	request_obj: SimpleNamespace,
	mobile_claims: dict | None,
	installations: dict[str, SimpleNamespace],
	*,
	closed_apps: list[str] | None = None,
) -> types.ModuleType:
	stand_in = types.ModuleType("frappe")
	stand_in.__path__ = []
	stand_in.local = SimpleNamespace(
		request=request_obj,
		site=SITE_NAME,
		login_manager=SimpleNamespace(user="Guest"),
		mobile_identity=mobile_claims,
		response={},
		response_headers={},
	)
	stand_in.session = SimpleNamespace(
		user=mobile_claims["account"]
		if isinstance(mobile_claims, dict) and mobile_claims.get("account")
		else "Guest"
	)
	stand_in.conf = {"closed_app_modules": list(closed_apps or [])}
	stand_in.cache = _FakeCache()
	stand_in.db = _FakeDatabase(installations)
	stand_in.QueryDeadlockError = _DeadlockError
	stand_in.QueryTimeoutError = _TimeoutError
	stand_in.ValidationError = ValueError
	stand_in.PermissionError = PermissionError
	stand_in.AuthenticationError = PermissionError
	stand_in.DoesNotExistError = LookupError
	stand_in.whitelist = lambda **_kwargs: (lambda fn: fn)
	stand_in._ = lambda text, **_kwargs: text
	stand_in.get_installed_apps = lambda: ["platform_core"]
	stand_in.get_app_path = lambda app_name, *parts: str((APP_ROOT / app_name).joinpath(*parts))

	class _DynamicUtilsModule(types.ModuleType):
		def __getattr__(self, attr_name: str):
			return lambda *_args, **_kwargs: None

	utils_module = _DynamicUtilsModule("frappe.utils")
	utils_module.get_system_timezone = lambda: "Europe/Istanbul"
	utils_module.now_datetime = lambda: None
	utils_module.get_datetime = lambda raw_dt=None: raw_dt
	utils_module.cint = int
	utils_module.cstr = str
	rate_limiter_module = types.ModuleType("frappe.rate_limiter")
	rate_limiter_module.rate_limit = lambda **_kwargs: (lambda fn: fn)
	sessions_module = types.ModuleType("frappe.sessions")
	sessions_module.delete_session = lambda *_args, **_kwargs: None
	stand_in.utils = utils_module
	stand_in.rate_limiter = rate_limiter_module
	stand_in.sessions = sessions_module
	return stand_in


class MobileLanguagePackHarness:
	"""Invoke `platform_core.api.mobile.v1_language_pack` through the mobile request boundary."""

	def __init__(self, *, closed_apps: list[str] | None = None) -> None:
		self.installation_id = str(uuid4())
		self.foreign_installation_id = str(uuid4())
		self.now = int(time.time())
		self.closed_apps = list(closed_apps or [])
		self.installations = {
			self.installation_id: SimpleNamespace(
				name=self.installation_id,
				account=ACCOUNT_EMAIL,
				principal="",
				scope="mobile",
				revoked=0,
				session_id="kc-session-01",
				session_subject="subject-reader-01",
				session_bound_at=str(self.now - 20),
				last_user_activity_at=str(self.now - 5),
				creation=None,
			),
			self.foreign_installation_id: SimpleNamespace(
				name=self.foreign_installation_id,
				account=FOREIGN_EMAIL,
				principal="foreign-principal",
				scope="mobile",
				revoked=0,
				session_id="kc-session-02",
				session_subject="subject-reader-02",
				session_bound_at=str(self.now - 20),
				last_user_activity_at=str(self.now - 5),
				creation=None,
			),
		}

	def call(
		self,
		payload: dict,
		*,
		if_none_match: str | None = None,
		authenticated: bool = True,
		idle_seconds: int = 5,
		service_override=None,
	) -> tuple[int, dict[str, str], bytes]:
		raw_body = json.dumps(payload).encode("utf-8")
		headers = {
			"Content-Type": "application/json",
			"X-Mobile-App-Version": "1.0.0",
			"X-Mobile-Contract-Version": "1",
		}
		if authenticated:
			headers["Authorization"] = "Bearer synthetic-mobile-token"
		if if_none_match is not None:
			headers["If-None-Match"] = if_none_match

		request_obj = SimpleNamespace(
			path="/api/method/platform_core.api.mobile.v1_language_pack",
			args={},
			cookies={},
			content_length=len(raw_body),
			is_json=True,
			headers=headers,
			get_data=lambda cache=True: raw_body,
		)
		auth_timestamp = self.now - idle_seconds
		self.installations[self.installation_id].session_bound_at = str(auth_timestamp)
		self.installations[self.installation_id].last_user_activity_at = str(auth_timestamp)
		mobile_claims = (
			{
				"site": SITE_NAME,
				"account": ACCOUNT_EMAIL,
				"scope": "mobile",
				"installation": self.installation_id,
				"issuer": ISSUER_URL,
				"subject": "subject-reader-01",
				"iat": self.now - 2,
				"auth_time": auth_timestamp,
				"sid": "kc-session-01",
			}
			if authenticated
			else None
		)
		stand_in = _build_stand_in_frappe(
			request_obj,
			mobile_claims,
			self.installations,
			closed_apps=self.closed_apps,
		)

		with ExitStack() as stack:
			extra_paths = [
				str(APP_ROOT),
				str(REPO_ROOT / "libs" / "oidc_verify" / "src"),
				str(REPO_ROOT / "identity"),
			]
			stack.enter_context(patch.object(sys, "path", [*extra_paths, *sys.path]))
			if importlib.util.find_spec("frappe") is None and "frappe" not in sys.modules:
				api_package = types.ModuleType("platform_core.api")
				api_package.__path__ = [str(APP_ROOT / "platform_core" / "api")]
				stack.enter_context(
					patch.dict(
						sys.modules,
						{
							"frappe": stand_in,
							"frappe.utils": stand_in.utils,
							"frappe.rate_limiter": stand_in.rate_limiter,
							"frappe.sessions": stand_in.sessions,
							"platform_core.api": api_package,
						},
					)
				)

			protocol_mod = importlib.import_module("platform_core.mobile.protocol")
			self.installations[self.installation_id].principal = protocol_mod.content_digest(
				[ISSUER_URL, "subject-reader-01"]
			)

			mobile_api = importlib.import_module("platform_core.api.mobile")
			request_mod = importlib.import_module("platform_core.mobile.request")
			lifecycle_mod = importlib.import_module("platform_core.mobile.lifecycle")
			sessions_mod = importlib.import_module("platform_core.mobile.sessions")
			store_mod = importlib.import_module("platform_core.mobile.store")
			language_pack_mod = importlib.import_module("platform_core.mobile.language_pack")

			for target_module in (
				mobile_api,
				request_mod,
				lifecycle_mod,
				sessions_mod,
				store_mod,
				language_pack_mod,
			):
				if hasattr(target_module, "frappe"):
					stack.enter_context(patch.object(target_module, "frappe", stand_in))

			if service_override is not None:
				stack.enter_context(
					patch.object(mobile_api, "_default_language_pack_service", return_value=service_override)
				)

			endpoint_reply = mobile_api.v1_language_pack()

		if endpoint_reply is not None and hasattr(endpoint_reply, "status_code"):
			reply_headers = dict(stand_in.local.response_headers)
			reply_headers.update(dict(endpoint_reply.headers))
			return endpoint_reply.status_code, reply_headers, endpoint_reply.get_data()

		status_code = int(stand_in.local.response.get("http_status_code", 200))
		envelope = {key: field for key, field in stand_in.local.response.items() if key != "http_status_code"}
		if endpoint_reply is not None:
			envelope["message"] = endpoint_reply
		return status_code, dict(stand_in.local.response_headers), json.dumps(envelope).encode("utf-8")


class TestCCP286LanguagePackEndpoint(unittest.TestCase):
	def test_cc_p286_a_turkish_pack_returns_gzip_json_and_version_digest(self):
		harness = MobileLanguagePackHarness()
		status_code, headers, raw_payload = harness.call(
			{"installation_id": harness.installation_id, "language": "tr"}
		)

		self.assertEqual(status_code, 200)
		self.assertEqual(headers.get("Content-Encoding"), "gzip")
		self.assertEqual(raw_payload[:2], b"\x1f\x8b")

		uncompressed = json.loads(gzip.decompress(raw_payload).decode("utf-8"))
		self.assertIsInstance(uncompressed["server_time"], int)
		pack = uncompressed["message"]
		self.assertEqual(pack["language"], "tr")
		self.assertEqual(pack["root_language"], "tr")
		self.assertRegex(pack["version"], r"^[0-9a-f]{64}$")
		self.assertEqual(headers.get("ETag"), f'"{pack["version"]}"')
		self.assertIsInstance(pack["collation_version"], str)
		self.assertTrue(pack["collation_version"])
		self.assertIn("tr", pack["catalogs"])
		self.assertEqual(pack["catalogs"]["tr"].get("API Connection"), "API Bağlant\u0131s\u0131")
		self.assertEqual(pack["messages"].get("API Connection"), "API Bağlant\u0131s\u0131")

	def test_cc_p286_b_matching_if_none_match_returns_304(self):
		harness = MobileLanguagePackHarness()
		first_status, first_headers, first_raw = harness.call(
			{"installation_id": harness.installation_id, "language": "tr"}
		)
		self.assertEqual(first_status, 200)
		etag = first_headers["ETag"]
		pack_version = json.loads(gzip.decompress(first_raw).decode("utf-8"))["message"]["version"]

		for validator in (etag, f"W/{etag}", pack_version):
			with self.subTest(validator=validator):
				second_status, second_headers, second_raw = harness.call(
					{"installation_id": harness.installation_id, "language": "tr"},
					if_none_match=validator,
				)
				self.assertEqual(second_status, 304)
				self.assertEqual(second_raw, b"")
				self.assertEqual(second_headers.get("ETag"), etag)

		stale_status, _stale_headers, stale_raw = harness.call(
			{"installation_id": harness.installation_id, "language": "tr"},
			if_none_match=f'"{"0" * 64}"',
		)
		self.assertEqual(stale_status, 200)
		self.assertEqual(stale_raw[:2], b"\x1f\x8b")

	def test_cc_p286_c_unopened_language_is_rejected(self):
		harness = MobileLanguagePackHarness()
		for closed_tag in ("de", "fr-FR", "es"):
			with self.subTest(language=closed_tag):
				status_code, headers, raw_payload = harness.call(
					{"installation_id": harness.installation_id, "language": closed_tag}
				)
				self.assertEqual(status_code, 400)
				self.assertNotEqual(headers.get("Content-Encoding"), "gzip")
				error_body = json.loads(raw_payload.decode("utf-8"))
				self.assertEqual(error_body["code"], "language_not_open")

		for malformed_tag in ("", "tr_TR", "../tr", 42):
			with self.subTest(malformed=malformed_tag):
				status_code, _headers, raw_payload = harness.call(
					{"installation_id": harness.installation_id, "language": malformed_tag}
				)
				self.assertEqual(status_code, 400)
				error_body = json.loads(raw_payload.decode("utf-8"))
				self.assertEqual(error_body["code"], "invalid_language")

	def test_variant_pack_carries_requested_language_and_root_language(self):
		harness = MobileLanguagePackHarness()
		with tempfile.TemporaryDirectory() as temp_folder:
			sample_app = Path(temp_folder) / "sample_app"
			translations_dir = sample_app / "translations"
			translations_dir.mkdir(parents=True)
			(translations_dir / "tr.csv").write_text(
				"Save,Kaydet,\nReceipt,Makbuz,\n",
				encoding="utf-8",
			)
			(translations_dir / "tr-TR.csv").write_text(
				"Receipt,Fiş,\n",
				encoding="utf-8",
			)

			with ExitStack() as stack:
				if str(APP_ROOT) not in sys.path:
					stack.enter_context(patch.object(sys, "path", [str(APP_ROOT), *sys.path]))
				if importlib.util.find_spec("frappe") is None and "frappe" not in sys.modules:
					dummy_frappe = _build_stand_in_frappe(SimpleNamespace(), None, {})
					stack.enter_context(
						patch.dict(
							sys.modules,
							{
								"frappe": dummy_frappe,
								"frappe.utils": dummy_frappe.utils,
								"frappe.rate_limiter": dummy_frappe.rate_limiter,
								"frappe.sessions": dummy_frappe.sessions,
							},
						)
					)
				language_pack_mod = importlib.import_module("platform_core.mobile.language_pack")

			injected_service = language_pack_mod.LanguagePackService(
				catalog_provider=language_pack_mod.SiteTranslationCatalogProvider(app_paths=(sample_app,)),
			)
			status_code, _headers, raw_payload = harness.call(
				{"installation_id": harness.installation_id, "language": "tr-TR"},
				service_override=injected_service,
			)

		self.assertEqual(status_code, 200)
		pack = json.loads(gzip.decompress(raw_payload).decode("utf-8"))["message"]
		self.assertEqual(pack["language"], "tr-TR")
		self.assertEqual(pack["root_language"], "tr")
		self.assertEqual(pack["catalogs"]["tr"], {"Save": "Kaydet", "Receipt": "Makbuz"})
		self.assertEqual(pack["catalogs"]["tr-TR"], {"Receipt": "Fiş"})
		self.assertEqual(pack["messages"], {"Save": "Kaydet", "Receipt": "Fiş"})

	def test_collation_version_advances_pack_digest(self):
		class _FixedCollationVersion:
			def __init__(self, rule_tag: str) -> None:
				self._rule_tag = rule_tag

			def collation_version(self, root_language: str) -> str:
				return f"{root_language}-{self._rule_tag}"

		harness = MobileLanguagePackHarness()
		with tempfile.TemporaryDirectory() as temp_folder:
			sample_app = Path(temp_folder) / "sample_app"
			(sample_app / "translations").mkdir(parents=True)
			(sample_app / "translations" / "tr.csv").write_text("City,Şehir,\n", encoding="utf-8")

			with ExitStack() as stack:
				if str(APP_ROOT) not in sys.path:
					stack.enter_context(patch.object(sys, "path", [str(APP_ROOT), *sys.path]))
				if importlib.util.find_spec("frappe") is None and "frappe" not in sys.modules:
					dummy_frappe = _build_stand_in_frappe(SimpleNamespace(), None, {})
					stack.enter_context(
						patch.dict(
							sys.modules,
							{
								"frappe": dummy_frappe,
								"frappe.utils": dummy_frappe.utils,
								"frappe.rate_limiter": dummy_frappe.rate_limiter,
								"frappe.sessions": dummy_frappe.sessions,
							},
						)
					)
				language_pack_mod = importlib.import_module("platform_core.mobile.language_pack")

			catalog_source = language_pack_mod.SiteTranslationCatalogProvider(app_paths=(sample_app,))
			initial_service = language_pack_mod.LanguagePackService(
				catalog_provider=catalog_source,
				collation_provider=_FixedCollationVersion("uca-1"),
			)
			updated_service = language_pack_mod.LanguagePackService(
				catalog_provider=catalog_source,
				collation_provider=_FixedCollationVersion("uca-2"),
			)

			first_status, first_headers, first_raw = harness.call(
				{"language": "tr"},
				service_override=initial_service,
			)
			self.assertEqual(first_status, 200)
			first_pack = json.loads(gzip.decompress(first_raw).decode("utf-8"))["message"]
			self.assertEqual(first_pack["collation_version"], "tr-uca-1")

			second_status, _second_headers, second_raw = harness.call(
				{"language": "tr"},
				if_none_match=first_headers["ETag"],
				service_override=updated_service,
			)
			self.assertEqual(second_status, 200)
			second_pack = json.loads(gzip.decompress(second_raw).decode("utf-8"))["message"]
			self.assertEqual(second_pack["collation_version"], "tr-uca-2")
			self.assertNotEqual(first_pack["version"], second_pack["version"])

	def test_authentication_and_installation_checks_run_before_conditional_match(self):
		harness = MobileLanguagePackHarness()
		ok_status, ok_headers, _ok_raw = harness.call({"language": "tr"})
		self.assertEqual(ok_status, 200)
		etag = ok_headers["ETag"]

		guest_status, _guest_headers, guest_raw = harness.call(
			{"language": "tr"},
			if_none_match=etag,
			authenticated=False,
		)
		self.assertEqual(guest_status, 401)
		self.assertEqual(json.loads(guest_raw.decode("utf-8"))["code"], "mobile_token_required")

		foreign_status, _foreign_headers, foreign_raw = harness.call(
			{"installation_id": harness.foreign_installation_id, "language": "tr"},
			if_none_match=etag,
		)
		self.assertEqual(foreign_status, 403)
		self.assertEqual(json.loads(foreign_raw.decode("utf-8"))["code"], "installation_unavailable")

		idle_status, _idle_headers, idle_raw = harness.call(
			{"language": "tr"},
			if_none_match=etag,
			idle_seconds=3601,
		)
		self.assertEqual(idle_status, 401)
		self.assertEqual(json.loads(idle_raw.decode("utf-8"))["code"], "reauthentication_required")

	def test_po_catalog_and_english_regional_variant_pack(self):
		harness = MobileLanguagePackHarness()
		with tempfile.TemporaryDirectory() as temp_folder:
			sample_app = Path(temp_folder) / "sample_app"
			locale_dir = sample_app / "locale"
			locale_dir.mkdir(parents=True)
			(locale_dir / "tr.po").write_text(
				'msgid ""\n'
				'msgstr "Language: tr\\n"\n\n'
				'msgctxt "billing"\n'
				'msgid "Tax Office"\n'
				'msgstr "Vergi Dairesi"\n\n'
				"#, fuzzy\n"
				'msgid "Draft"\n'
				'msgstr "Taslak"\n',
				encoding="utf-8",
			)

			with ExitStack() as stack:
				extra_paths = [
					str(APP_ROOT),
					str(REPO_ROOT / "libs" / "oidc_verify" / "src"),
					str(REPO_ROOT / "identity"),
				]
				stack.enter_context(patch.object(sys, "path", [*extra_paths, *sys.path]))
				if importlib.util.find_spec("frappe") is None and "frappe" not in sys.modules:
					dummy_frappe = _build_stand_in_frappe(SimpleNamespace(), None, {})
					stack.enter_context(
						patch.dict(
							sys.modules,
							{
								"frappe": dummy_frappe,
								"frappe.utils": dummy_frappe.utils,
								"frappe.rate_limiter": dummy_frappe.rate_limiter,
								"frappe.sessions": dummy_frappe.sessions,
							},
						)
					)
				language_pack_mod = importlib.import_module("platform_core.mobile.language_pack")

			injected_service = language_pack_mod.LanguagePackService(
				catalog_provider=language_pack_mod.SiteTranslationCatalogProvider(app_paths=(sample_app,)),
			)
			tr_status, _tr_headers, tr_raw = harness.call(
				{"language": "tr"},
				service_override=injected_service,
			)
			en_status, _en_headers, en_raw = harness.call(
				{"language": "en-GB"},
				service_override=injected_service,
			)

		self.assertEqual(tr_status, 200)
		tr_pack = json.loads(gzip.decompress(tr_raw).decode("utf-8"))["message"]
		self.assertEqual(tr_pack["messages"], {"Tax Office:billing": "Vergi Dairesi"})

		self.assertEqual(en_status, 200)
		en_pack = json.loads(gzip.decompress(en_raw).decode("utf-8"))["message"]
		self.assertEqual(en_pack["language"], "en-GB")
		self.assertEqual(en_pack["root_language"], "en")
		self.assertEqual(set(en_pack["catalogs"]), {"en", "en-GB"})


if __name__ == "__main__":
	unittest.main()
