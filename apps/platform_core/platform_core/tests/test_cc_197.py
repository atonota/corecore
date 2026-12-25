# SPDX-License-Identifier: MIT
"""CC-197: an uploaded file goes to the storage area the organization selected.

Expected behaviour comes from task CC-197:

- CC-197-A: an organization with its own storage area uploads a file. The file goes only to the
  selected area, under the organization's own part of it.
- CC-197-B: the selected area has no connection. The upload is refused and the file does not go
  to the site's own folders or to any other area. There is no hidden fallback.

Both cases send a real upload over HTTP (rule D-6). The object store is not called: a local
sample backend stands in for it. Each case has its own user, file name, site setting and storage
area, so the cases stay apart.
"""

import io
import os
import threading
from typing import ClassVar
from unittest.mock import patch

import frappe
from frappe.installer import update_site_config
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_files_path, get_test_client

from platform_core import file_storage

SAMPLE_BACKEND = "cc197_sample"
SAMPLE_PATH = "platform_core.tests.test_cc_197.LocalSampleStorage"


class LocalSampleStorage(file_storage.FileStorage):
	"""Local stand-in for an object store. It never calls the network.

	`areas` maps an area name to its stored objects. An area that is not in `online` has no
	connection. The test client answers in another thread, so a lock guards the shared state.
	"""

	areas: ClassVar[dict[str, dict[str, bytes]]] = {}
	online: ClassVar[set[str]] = set()
	lock = threading.Lock()

	@property
	def base_url(self) -> str:
		return f"https://{self.settings['area']}.storage.example.test"

	def check(self) -> None:
		if self.settings.get("area") not in self.online:
			raise file_storage.StorageUnavailableError("The sample area has no connection.")

	def put(self, key, content, content_type):
		with self.lock:
			self.areas.setdefault(self.settings["area"], {})[key] = bytes(content)

	def remove(self, key):
		with self.lock:
			self.areas.get(self.settings["area"], {}).pop(key, None)


class TestCC197TenantFileStorage(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.created_users = []
		self.created_files = []
		LocalSampleStorage.areas = {}
		LocalSampleStorage.online = set()
		real_get_hooks = frappe.get_hooks

		def get_hooks(hook=None, *args, **kwargs):
			found = real_get_hooks(hook, *args, **kwargs)
			if hook == file_storage.HOOK:
				return {**(found or {}), SAMPLE_BACKEND: [SAMPLE_PATH]}
			return found

		hooks = patch.object(frappe, "get_hooks", side_effect=get_hooks)
		hooks.start()
		self.addCleanup(hooks.stop)

	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		update_site_config(file_storage.SETTING, "None")
		for name in self.created_files:
			for file in frappe.get_all("File", filters={"file_name": ("like", f"{name}%")}, pluck="name"):
				frappe.delete_doc("File", file, ignore_permissions=True, force=True)
		for user in self.created_users:
			frappe.delete_doc("User", user, ignore_permissions=True, force=True)
		frappe.db.commit()
		super().tearDown()

	def select_storage(self, setting):
		update_site_config(file_storage.SETTING, setting)

	def token_user(self):
		email = f"cc197-{frappe.generate_hash(length=8)}@example.test"
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "CC197", "send_welcome_email": 0}
		).insert(ignore_permissions=True)
		user.add_roles("System Manager")
		user.api_key = frappe.generate_hash(length=15)
		user.api_secret = frappe.generate_hash(length=15)
		user.save(ignore_permissions=True)
		self.created_users.append(email)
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

	def site_copies(self, stem):
		"""Files of this case in the site's own shared folders."""
		found = []
		for is_private in (0, 1):
			folder = get_files_path(is_private=is_private)
			found += [name for name in os.listdir(folder) if name.startswith(stem)]
		return found

	def test_cc_197_a_file_goes_only_to_the_selected_area(self):
		LocalSampleStorage.online = {"kurum-a-alani", "baska-alan"}
		self.select_storage({"backend": SAMPLE_BACKEND, "area": "kurum-a-alani"})
		stem = f"cc197-a-{frappe.generate_hash(length=10)}"

		response = self.upload(self.token_user(), stem, b"CC-197-A ornek icerik")

		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:300])
		stored = LocalSampleStorage.areas.get("kurum-a-alani", {})
		self.assertEqual(len(stored), 1, stored.keys())
		key, content = next(iter(stored.items()))
		self.assertEqual(key, f"{frappe.local.site}/private/{stem}.txt")
		self.assertEqual(content, b"CC-197-A ornek icerik")
		self.assertNotIn("baska-alan", LocalSampleStorage.areas)
		self.assertEqual(self.site_copies(stem), [])
		file_url = frappe.db.get_value("File", {"file_name": ("like", f"{stem}%")}, "file_url")
		self.assertEqual(
			file_url, f"https://kurum-a-alani.storage.example.test/{frappe.local.site}/private/{stem}.txt"
		)

	def test_cc_197_b_no_hidden_fallback_without_a_connection(self):
		LocalSampleStorage.online = {"ortak-alan"}
		headers = self.token_user()
		cases = {
			"offline": {"backend": SAMPLE_BACKEND, "area": "kurum-b-alani"},
			"unregistered": {"backend": "cc197_not_installed", "area": "kurum-b-alani"},
		}
		for case, setting in cases.items():
			with self.subTest(case=case):
				self.select_storage(setting)
				stem = f"cc197-b-{case}-{frappe.generate_hash(length=10)}"

				response = self.upload(headers, stem, b"CC-197-B ornek icerik")

				self.assertEqual(response.status_code, 503, response.get_data(as_text=True)[:300])
				self.assertIn("StorageUnavailableError", response.get_data(as_text=True))
				self.assertFalse(frappe.db.exists("File", {"file_name": ("like", f"{stem}%")}))
				self.assertEqual(self.site_copies(stem), [])
				self.assertEqual(LocalSampleStorage.areas, {})

	def test_cc_197_key_stays_inside_the_organization(self):
		storage = LocalSampleStorage({"area": "kurum-a-alani"}, tenant=frappe.local.site)
		base = storage.base_url
		own = f"{base}/{frappe.local.site}/private/rapor.txt"
		self.assertEqual(file_storage.key_of(storage, own), f"{frappe.local.site}/private/rapor.txt")
		for url in (
			f"{base}/baska-kurum.example.test/private/rapor.txt",
			f"{base}/{frappe.local.site}/private/../../baska/rapor.txt",
			f"{base}/{frappe.local.site}/private/%2e%2e",
			"https://baska.storage.example.test/x",
		):
			with self.subTest(url=url):
				self.assertIsNone(file_storage.key_of(storage, url))
		for name in ("../rapor.txt", "a/b.txt", ".."):
			with self.subTest(name=name):
				self.assertRaises(frappe.ValidationError, file_storage.file_key, frappe.local.site, name, 1)
