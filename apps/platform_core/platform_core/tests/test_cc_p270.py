# SPDX-License-Identifier: MIT
"""CC-P270: the organization keeps its data in the one region that `data_region` names.

Expected behaviour comes from task CC-P270:

- CC-P270-A: `data_region` is `tr` and the storage backend reports `eu`. The upload is refused.
- CC-P270-B: the model target is outside `data_region`. The model call is refused.
- CC-P270-C: the audit endpoint runs. It lists the mismatches and changes no setting.

Each case writes its own sample settings into the test site's own `site_config.json`. No object
store, model provider or backup service is called: local sample classes stand in for them.
"""

import io
import json
import os
import threading
from typing import ClassVar
from unittest.mock import patch

import frappe
from click.testing import CliRunner
from frappe.installer import update_site_config
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_files_path, get_test_client

from platform_core import backup_target, commands, data_region, file_storage
from platform_core.model_gateway import gateway, policy
from platform_core.tests import test_cc_128 as cc128

STORAGE_BACKEND = "cc_p270_storage"
STORAGE_PATH = "platform_core.tests.test_cc_p270.SampleRegionStorage"
BACKUP_BACKEND = "cc_p270_backup"
BACKUP_PATH = "platform_core.tests.test_cc_p270.SampleRegionBackup"
SETTINGS = (
	data_region.SETTING,
	file_storage.SETTING,
	backup_target.SETTING,
	"ai_data_regions",
	"model_gateway_endpoints",
)


class SampleRegionStorage(file_storage.FileStorage):
	"""Local stand-in for an object store in the region its settings name. No network call."""

	stored: ClassVar[dict[str, bytes]] = {}
	lock = threading.Lock()

	@property
	def base_url(self) -> str:
		return f"https://{self.settings['region']}.storage.example.test"

	def check(self) -> None:
		return None

	def put(self, key, content, content_type):
		with self.lock:
			self.stored[key] = bytes(content)

	def remove(self, key):
		with self.lock:
			self.stored.pop(key, None)


class SampleRegionBackup(backup_target.BackupTarget):
	"""Local stand-in for a backup store in the region its settings name. No network call."""

	stored: ClassVar[dict[str, bytes]] = {}

	def check(self) -> None:
		return None

	def put(self, key, path):
		with open(path, "rb") as stream:
			self.stored[key] = stream.read()


class TestCCP270DataRegion(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.created_users = []
		self.created_files = []
		SampleRegionStorage.stored = {}
		SampleRegionBackup.stored = {}
		cc128.FixtureProvider.sent = []
		real_get_hooks = frappe.get_hooks

		def get_hooks(hook=None, *args, **kwargs):
			found = real_get_hooks(hook, *args, **kwargs)
			if hook == file_storage.HOOK:
				return {**(found or {}), STORAGE_BACKEND: [STORAGE_PATH]}
			if hook == backup_target.HOOK:
				return {**(found or {}), BACKUP_BACKEND: [BACKUP_PATH]}
			return found

		hooks = patch.object(frappe, "get_hooks", side_effect=get_hooks)
		hooks.start()
		self.addCleanup(hooks.stop)

	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		for key in SETTINGS:
			update_site_config(key, "None")
		for name in self.created_files:
			for file in frappe.get_all("File", filters={"file_name": ("like", f"{name}%")}, pluck="name"):
				frappe.delete_doc("File", file, ignore_permissions=True, force=True)
		for user in self.created_users:
			frappe.delete_doc("User", user, ignore_permissions=True, force=True)
		frappe.db.commit()
		super().tearDown()

	def configure(self, **settings):
		for key, setting in settings.items():
			update_site_config(key, setting)

	def token_user(self, role="System Manager"):
		email = f"ccp270-{frappe.generate_hash(length=8)}@example.test"
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "CCP270", "send_welcome_email": 0}
		).insert(ignore_permissions=True)
		if role:
			user.add_roles(role)
		user.api_key = frappe.generate_hash(length=15)
		user.api_secret = frappe.generate_hash(length=15)
		user.save(ignore_permissions=True)
		self.created_users.append(email)
		frappe.db.commit()
		return {"Authorization": f"token {user.api_key}:{user.get_password('api_secret')}"}

	def upload(self, headers, stem, content):
		self.created_files.append(stem)
		frappe.db.commit()
		form = {"file": (io.BytesIO(content), f"{stem}.txt"), "is_private": "1"}
		return make_request(
			target=get_test_client().post,
			args=("/api/method/upload_file",),
			kwargs={
				"base_url": f"http://{frappe.local.site}",
				"data": form,
				"content_type": "multipart/form-data",
				"headers": headers,
			},
		)

	def audit_request(self, headers):
		return make_request(
			target=get_test_client().get,
			args=("/api/method/platform_core.data_region.region_mismatches",),
			kwargs={"base_url": f"http://{frappe.local.site}", "headers": headers},
		)

	def site_copies(self, stem):
		found = []
		for is_private in (0, 1):
			folder = get_files_path(is_private=is_private)
			found += [name for name in os.listdir(folder) if name.startswith(stem)]
		return found

	def own_config_bytes(self):
		with open(os.path.join(frappe.local.site_path, "site_config.json"), "rb") as stream:
			return stream.read()

	def test_cc_p270_a_upload_to_storage_outside_the_region_is_refused(self):
		self.configure(data_region="tr", file_storage={"backend": STORAGE_BACKEND, "region": "eu"})
		headers = self.token_user()
		stem = f"ccp270-a-{frappe.generate_hash(length=10)}"

		response = self.upload(headers, stem, b"CC-P270-A ornek icerik")

		self.assertEqual(response.status_code, 403, response.get_data(as_text=True)[:300])
		self.assertIn("DataRegionMismatchError", response.get_data(as_text=True))
		self.assertEqual(SampleRegionStorage.stored, {})
		self.assertFalse(frappe.db.exists("File", {"file_name": ("like", f"{stem}%")}))
		self.assertEqual(self.site_copies(stem), [])

	def test_cc_p270_a_upload_to_storage_in_the_region_is_stored(self):
		self.configure(data_region="tr", file_storage={"backend": STORAGE_BACKEND, "region": "TR"})
		stem = f"ccp270-a-ok-{frappe.generate_hash(length=10)}"

		response = self.upload(self.token_user(), stem, b"CC-P270-A bolge ici")

		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:300])
		self.assertEqual(list(SampleRegionStorage.stored), [f"{frappe.local.site}/private/{stem}.txt"])

	def test_cc_p270_b_model_call_outside_the_region_is_refused(self):
		# The company AI policy still allows `us`, but the organization's data region is `tr`.
		self.configure(data_region="tr", ai_data_regions=["us", "tr"])
		conf = {**cc128.site_config(["us", "tr"])}
		with (
			cc128.Sandbox(None, cc128.us_target(), cc128.eu_target()) as sandbox,
			patch.object(gateway.frappe, "conf", conf, create=True),
			self.assertRaises(policy.Denied) as failure,
		):
			gateway.complete("fixture-route", cc128.MESSAGES, provider_class=cc128.FixtureProvider)
		self.assertEqual((failure.exception.status, failure.exception.code), (503, "region_unavailable"))
		self.assertEqual(cc128.FixtureProvider.sent, [])
		sandbox.reserve.assert_not_called()

	def test_cc_p270_b_model_call_inside_the_region_goes_there(self):
		self.configure(data_region="eu")
		with cc128.Sandbox(None, cc128.us_target(), cc128.eu_target()):
			answer = gateway.complete("fixture-route", cc128.MESSAGES, provider_class=cc128.FixtureProvider)
		self.assertEqual(answer["api"], "eu-api")
		self.assertEqual(cc128.FixtureProvider.sent, [("eu-api", "eu-model-id")])

	def test_cc_p270_backup_to_target_outside_the_region_is_refused(self):
		path = os.path.join(frappe.get_site_path("private", "backups"), "ccp270-sample.sql.gz")
		os.makedirs(os.path.dirname(path), exist_ok=True)
		with open(path, "wb") as stream:
			stream.write(b"CC-P270 ornek yedek")
		self.addCleanup(os.remove, path)

		self.configure(data_region="tr", backup_target={"backend": BACKUP_BACKEND, "region": "us"})
		self.assertRaises(data_region.DataRegionMismatchError, backup_target.copy_backup_files, [path])
		self.assertEqual(SampleRegionBackup.stored, {})

		self.configure(backup_target={"backend": BACKUP_BACKEND, "region": "tr"})
		self.assertEqual(
			backup_target.copy_backup_files([path]), [f"{frappe.local.site}/ccp270-sample.sql.gz"]
		)
		self.assertEqual(
			SampleRegionBackup.stored, {f"{frappe.local.site}/ccp270-sample.sql.gz": b"CC-P270 ornek yedek"}
		)

	def mismatched_site(self):
		self.configure(
			data_region="tr",
			file_storage={"backend": STORAGE_BACKEND, "region": "eu"},
			backup_target={"backend": BACKUP_BACKEND, "region": "tr"},
			ai_data_regions=["eu", "tr"],
			model_gateway_endpoints={
				cc128.EU_URL: {"kind": "external", "region": "eu"},
				"https://tr.provider.invalid": {"kind": "external", "region": "tr"},
				cc128.LOCAL_URL: {"kind": "local", "addresses": ["10.0.0.5"]},
			},
		)

	def test_cc_p270_c_audit_endpoint_lists_mismatches_and_changes_nothing(self):
		self.mismatched_site()
		headers = self.token_user()
		before = self.own_config_bytes()

		response = self.audit_request(headers)

		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:300])
		report = response.json["message"]
		self.assertEqual(report["data_region"], "tr")
		self.assertEqual(
			sorted(
				(mismatch["target"], mismatch["name"], mismatch["region"], mismatch["problem"])
				for mismatch in report["mismatches"]
			),
			[
				("ai_data_regions", "eu", "eu", "region_mismatch"),
				("file_storage", STORAGE_BACKEND, "eu", "region_mismatch"),
				("model_endpoint", cc128.LOCAL_URL, None, "region_missing"),
				("model_endpoint", cc128.EU_URL, "eu", "region_mismatch"),
			],
		)
		self.assertEqual(self.own_config_bytes(), before)
		self.assertEqual(SampleRegionStorage.stored, {})
		self.assertEqual(SampleRegionBackup.stored, {})

	def test_cc_p270_c_audit_endpoint_refuses_other_roles(self):
		self.mismatched_site()
		response = self.audit_request(self.token_user(role=None))
		self.assertEqual(response.status_code, 403, response.get_data(as_text=True)[:300])

	def test_cc_p270_c_audit_command_lists_the_same_mismatches(self):
		self.mismatched_site()
		before = self.own_config_bytes()
		context = frappe._dict(sites=[frappe.local.site])
		with (
			patch.object(commands.frappe, "init"),
			patch.object(commands.frappe, "connect"),
			patch.object(commands.frappe, "destroy"),
		):
			command_run = CliRunner().invoke(commands.check_data_region, obj=context)
		self.assertEqual(command_run.exit_code, 1, command_run.output)
		report = json.loads(command_run.output)
		self.assertEqual(report, data_region.mismatch_report())
		self.assertEqual(len(report["mismatches"]), 4)
		self.assertEqual(self.own_config_bytes(), before)

	def test_without_a_data_region_nothing_is_refused(self):
		self.configure(file_storage={"backend": STORAGE_BACKEND, "region": "eu"})
		self.assertIsNone(data_region.site_region())
		self.assertEqual(data_region.mismatch_report(), {"data_region": None, "mismatches": []})
		stem = f"ccp270-none-{frappe.generate_hash(length=10)}"
		response = self.upload(self.token_user(), stem, b"CC-P270 bolge yok")
		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:300])

	def test_invalid_data_region_fails_closed(self):
		for invalid in (["tr"], "t r", "ç", 5):
			with self.subTest(invalid=invalid):
				self.configure(data_region=invalid)
				self.assertRaises(data_region.DataRegionError, data_region.site_region)
				self.assertRaises(data_region.DataRegionError, data_region.require_region, "x", "tr")
				report = data_region.mismatch_report()
				self.assertEqual(report["mismatches"][0]["problem"], "setting_invalid")

	def test_audit_reports_a_broken_backend_and_a_gateway_region_entry(self):
		self.configure(
			data_region="tr",
			file_storage={"backend": STORAGE_BACKEND, "region": "tr"},
			ai_data_regions=["tr", "eu.west"],
		)
		with patch.object(file_storage, "configured_storage", side_effect=ImportError("missing")):
			report = data_region.mismatch_report()
		self.assertEqual(
			report["mismatches"],
			[
				{
					"target": "ai_data_regions",
					"name": "eu.west",
					"region": "eu.west",
					"problem": "region_mismatch",
				},
				{
					"target": "file_storage",
					"name": STORAGE_BACKEND,
					"region": None,
					"problem": "setting_invalid",
				},
			],
		)
