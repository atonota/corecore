# SPDX-License-Identifier: MIT
"""CC-P199: heavy endpoints are limited per company, next to the per-user limit.

The tests call the product endpoints in `platform_core.api.collection`,
`platform_core.api.table_import` and `platform_core.api.file_upload`. The real
`company_rate_limit` code runs. Frappe's request state, the shared Redis counter, the
site guard and the services behind each endpoint are replaced by test doubles.
Every example uses its own invented company site, so no example shares a counter.
When Frappe is not installed, small stand-in modules supply only the imported names.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REPOSITORY = PACKAGE.parents[2]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
TRIAL_LIMIT = 3
FIXED_NOW = 1_798_200_020.0  # 20 seconds into a 60 second window.
USER_LIMITS: dict[str, dict] = {}


class TooManyRequestsError(Exception):
	pass


class DeniedError(Exception):
	pass


class InvalidError(Exception):
	pass


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _package(name: str, path: Path) -> types.ModuleType:
	module = _module(name)
	module.__path__ = [str(path)]
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	def whitelist(*_args, **_kwargs):
		return lambda function: function

	def rate_limit(**options):
		def decorator(function):
			USER_LIMITS[function.__name__] = options
			return function

		return decorator

	def unused(*_args, **_kwargs):
		raise AssertionError("the test replaces this name")

	frappe = _module(
		"frappe",
		whitelist=whitelist,
		_=lambda text, context=None: text,
		PermissionError=DeniedError,
		ValidationError=InvalidError,
		TooManyRequestsError=TooManyRequestsError,
	)
	return {
		"frappe": frappe,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=rate_limit),
		"platform_core": _package("platform_core", PACKAGE),
		"platform_core.api": _package("platform_core.api", PACKAGE / "api"),
		"platform_core.shell": _package("platform_core.shell", PACKAGE / "shell"),
		"platform_core.access": _package("platform_core.access", PACKAGE / "access"),
		"platform_core.sdk": _package("platform_core.sdk", PACKAGE / "sdk"),
		"platform_core.sdk.delivery": _module(
			"platform_core.sdk.delivery",
			DeliveryPackage=unused,
			PackageIncompleteError=InvalidError,
			PackageRefusedError=DeniedError,
			SiteSource=unused,
			package_file_name=unused,
		),
		"platform_core.shell.collection": _module(
			"platform_core.shell.collection",
			read_list=unused,
			read_list_query=unused,
			read_query=unused,
			read_summary=unused,
		),
		"platform_core.shell.http": _module(
			"platform_core.shell.http", no_store=unused, require_session=unused
		),
		"platform_core.shell.list_export": _module(
			"platform_core.shell.list_export", export_list=unused, read_query=unused
		),
		"platform_core.shell.record_edit": _module("platform_core.shell.record_edit", save_record=unused),
		"platform_core.shell.row_order": _module("platform_core.shell.row_order", reorder_rows=unused),
		"platform_core.shell.table_import": _module("platform_core.shell.table_import", preview_table=unused),
		"platform_core.subscription": _module("platform_core.subscription", require_export=unused),
		"platform_core.access.files": _module(
			"platform_core.access.files", default_resumable_upload_service=unused
		),
	}


def _load():
	names = (
		"platform_core.api.collection",
		"platform_core.api.table_import",
		"platform_core.api.file_upload",
		"platform_core.company_rate_limit",
	)
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		return tuple(importlib.import_module(name) for name in names)


collection, table_import, file_upload, limiter_module = _load()


class SharedCounter:
	"""One Redis-like counter shared by every company, like the bench cache."""

	def __init__(self):
		self.counts: dict[str, int] = {}

	def increment(self, key: str, ttl_seconds: int) -> int:
		self.counts[key] = self.counts.get(key, 0) + 1
		return self.counts[key]


class UploadService:
	"""Stands in for the resumable upload service. It records each chunk it would write."""

	def __init__(self):
		self.written: list[tuple[str, int, bytes]] = []

	def store_chunk(self, *, upload_id: str, chunk_index: int, content: bytes):
		self.written.append((upload_id, chunk_index, content))
		return SimpleNamespace(to_dict=lambda: {"upload_id": upload_id, "received": [chunk_index]})


class CompanyHeavyEndpointCase(unittest.TestCase):
	def setUp(self):
		self.counter = SharedCounter()
		self.conf = {"company_request_limit": TRIAL_LIMIT}
		self.local = SimpleNamespace(site="", response_headers={}, request=None)
		self.exported: list[tuple[str, str]] = []
		self.previewed: list[tuple[str, str]] = []
		self.uploads = UploadService()

		def throw(message, exception=Exception):
			raise exception(message)

		fake_frappe = SimpleNamespace(
			local=self.local,
			conf=self.conf,
			session=SimpleNamespace(user="cc-p199-user@example.test"),
			db=SimpleNamespace(exists=lambda *_args: True),
			has_permission=lambda *_args, **_kwargs: True,
			request=None,
			_=lambda text, context=None: text,
			throw=throw,
			PermissionError=DeniedError,
			ValidationError=InvalidError,
			TooManyRequestsError=TooManyRequestsError,
		)
		limiter = limiter_module.CompanyRateLimiter(self.counter, clock=lambda: FIXED_NOW)
		query = SimpleNamespace(doctype="CC P199 Note")
		for patcher in (
			patch.object(limiter_module, "frappe", fake_frappe),
			patch.object(limiter_module, "verify_current_request", lambda *_args, **_kwargs: None),
			patch.object(limiter_module, "default_limiter", lambda: limiter),
			patch.object(collection, "require_session", lambda: "cc-p199-user@example.test"),
			patch.object(collection, "read_export_query", lambda: query),
			patch.object(collection, "require_export", lambda _doctype: None),
			patch.object(
				collection,
				"write_export",
				lambda _query, user: self.exported.append((self.local.site, user)),
			),
			patch.object(table_import, "frappe", fake_frappe),
			patch.object(
				table_import.table_import,
				"preview_table",
				lambda doctype, content, user: (
					self.previewed.append((self.local.site, content)) or {"written": 0}
				),
			),
			patch.object(file_upload, "frappe", fake_frappe),
			patch.object(file_upload.files, "default_resumable_upload_service", lambda: self.uploads),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def on_site(self, site: str) -> None:
		self.local.site = site
		self.local.response_headers = {}

	def test_export_over_company_limit_gets_429_and_retry_after(self):
		"""CC-P199-A: users of one company fill the export limit; the next export is refused."""
		self.on_site("cc-p199-a.example.test")
		for _number in range(TRIAL_LIMIT):
			collection.export_list()
		self.assertEqual(len(self.exported), TRIAL_LIMIT)

		with self.assertRaises(TooManyRequestsError) as refused:
			collection.export_list()

		self.assertEqual(self.local.response_headers.get("Retry-After"), "40")
		self.assertIn("40 seconds", str(refused.exception))
		self.assertEqual(len(self.exported), TRIAL_LIMIT)

	def test_second_company_still_exports_when_first_is_over_limit(self):
		"""CC-P199-B: the first company fills the limit; the second company's export succeeds."""
		busy = "cc-p199-b-busy.example.test"
		quiet = "cc-p199-b-quiet.example.test"
		self.on_site(busy)
		for _number in range(TRIAL_LIMIT):
			collection.export_list()
		with self.assertRaises(TooManyRequestsError):
			collection.export_list()

		self.on_site(quiet)
		collection.export_list()

		self.assertNotIn("Retry-After", self.local.response_headers)
		self.assertEqual(self.exported[-1], (quiet, "cc-p199-user@example.test"))
		quiet_keys = [key for key in self.counter.counts if f":{quiet}:" in key]
		self.assertEqual([self.counter.counts[key] for key in quiet_keys], [1])

	def test_upload_over_company_limit_gets_429_and_writes_nothing(self):
		"""CC-P199-C: an upload request over the limit is refused before any chunk is written."""
		self.on_site("cc-p199-c.example.test")
		for index in range(TRIAL_LIMIT):
			file_upload.upload_file_chunk(upload_id="cc-p199-upload", chunk_index=index, content="YWJj")
		self.assertEqual(len(self.uploads.written), TRIAL_LIMIT)

		with self.assertRaises(TooManyRequestsError):
			file_upload.upload_file_chunk(upload_id="cc-p199-upload", chunk_index=TRIAL_LIMIT, content="ZGVm")

		self.assertEqual(self.local.response_headers.get("Retry-After"), "40")
		self.assertEqual(len(self.uploads.written), TRIAL_LIMIT)
		self.assertNotIn(b"def", [content for _upload, _index, content in self.uploads.written])

	def test_table_preview_is_limited_per_company(self):
		"""The table preview counts per company and refuses the request over the limit."""
		self.on_site("cc-p199-preview.example.test")
		for number in range(TRIAL_LIMIT):
			table_import.preview_table("CC P199 Note", f"title\nrow {number}")

		with self.assertRaises(TooManyRequestsError):
			table_import.preview_table("CC P199 Note", "title\nrow over")

		self.assertEqual(len(self.previewed), TRIAL_LIMIT)

	def test_endpoint_limit_in_site_config_wins_over_general_limit(self):
		"""A site may set one endpoint's limit in `company_request_limits`."""
		self.conf["company_request_limits"] = {"platform_core.api.collection.export_list": 1}
		self.on_site("cc-p199-config.example.test")
		collection.export_list()

		with self.assertRaises(TooManyRequestsError):
			collection.export_list()

		self.assertEqual(len(self.exported), 1)

	def test_each_endpoint_uses_its_documented_default(self):
		"""Without site_config every endpoint uses the default written in its contract."""
		self.conf.clear()
		expected = {
			"platform_core.api.collection.group_summary": 600,
			"platform_core.api.collection.list_records": 1200,
			"platform_core.api.collection.export_list": 60,
			"platform_core.api.table_import.preview_table": 60,
			"platform_core.api.file_upload.start_file_upload": 120,
			"platform_core.api.file_upload.upload_file_chunk": 2400,
			"platform_core.api.file_upload.get_file_upload_status": 600,
			"platform_core.api.file_upload.complete_file_upload": 120,
		}
		modules = {"collection": collection, "table_import": table_import, "file_upload": file_upload}
		for scope, limit in expected.items():
			with self.subTest(scope=scope):
				module_name, function_name = scope.rsplit(".", 2)[1:]
				endpoint = getattr(modules[module_name], function_name)
				self.assertEqual(endpoint.company_limit, (limit, 60))
				self.assertEqual(limiter_module.configured_limit(limit, scope), limit)

		contracts = (
			(REPOSITORY / "contracts/platform_core-collection.openapi.yaml").read_text(encoding="utf-8")
			+ (REPOSITORY / "contracts/platform_core-table-import.openapi.yaml").read_text(encoding="utf-8")
			+ (REPOSITORY / "contracts/platform_core-access.openapi.yaml").read_text(encoding="utf-8")
		)
		for scope, limit in expected.items():
			with self.subTest(contract=scope):
				sentence = f"`{scope}`: the default company limit is {limit} requests per 60 seconds"
				self.assertTrue(sentence in contracts, sentence)

	@unittest.skipIf(REAL_FRAPPE, "the stand-in decorator records the per-user limits")
	def test_per_user_limits_are_kept(self):
		"""The company limit is added next to the existing per-user limits."""
		for name in ("group_summary", "export_list", "list_records"):
			with self.subTest(endpoint=name):
				self.assertEqual(
					USER_LIMITS[name],
					{"limit": 120, "seconds": 60, "user_based": True, "ip_based": False, "methods": ["GET"]},
				)


if __name__ == "__main__":
	unittest.main()
