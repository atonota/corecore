# SPDX-License-Identifier: MIT
"""Exercise record-link requests with an isolated site and a stale read snapshot."""

import sys
import unittest
from copy import copy
from datetime import datetime, timedelta
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


def _load(path):
	spec = spec_from_file_location("cc_177", Path(__file__).parents[1] / path)
	module = module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def _decorator(**kwargs):
	return lambda function: function


class RecordLinkTest(unittest.TestCase):
	def setUp(self):
		now = datetime(2026, 1, 1)
		self.token = "a" * 43
		self.row = SimpleNamespace(
			name="b" * 32,
			owner="reader@example.test",
			target_type="Test Record",
			target_name="cc-177",
			target_created_at=now,
			expires_at=now + timedelta(days=1),
			revoked_at=None,
		)
		self.snapshot = copy(self.row)
		self.cached = {self.row.name: copy(self.row)}
		self.target = Mock(doctype=self.row.target_type, creation=now)
		self.target.name = self.row.target_name
		self.target.has_permission.return_value = True
		self.site = Mock(whitelist=_decorator, response={}, local=SimpleNamespace(response_headers={}))
		self.site.session.user = self.row.owner
		self.site.get_meta.return_value = SimpleNamespace(istable=False, issingle=False, is_virtual=False)
		self.site.get_doc.side_effect = lambda *args, **kwargs: self.target if args else Mock()
		self.site.db.get_value.side_effect = self._read
		self.site.db.set_value.side_effect = self._write
		self.site.clear_document_cache.side_effect = lambda doctype, name: self.cached.pop(name, None)
		modules = {
			"frappe": self.site,
			"frappe.permissions": Mock(),
			"frappe.rate_limiter": SimpleNamespace(rate_limit=_decorator),
			"frappe.database.database": Mock(),
			"frappe.utils": SimpleNamespace(
				now_datetime=lambda: now, get_datetime=lambda timestamp: timestamp
			),
			"platform_core.site_guard": Mock(),
			"platform_core.identity": Mock(),
		}
		with patch.dict(sys.modules, modules):
			sys.modules["platform_core.access"] = Mock(record_links=_load("access/record_links.py"))
			self.api = _load("api/access.py")

	def _read(self, doctype, filters, fields, *, as_dict, for_update, cache=False):
		self.assertEqual(doctype, "PLT Record Link")
		if isinstance(filters, dict):
			self.assertEqual(filters, {"token_hash": sha256(self.token.encode()).hexdigest()})
		else:
			self.assertEqual(filters, self.row.name)
		if cache and self.row.name in self.cached:
			return self.cached[self.row.name]
		return copy(self.row if for_update else self.snapshot)

	def _write(self, doctype, name, field, revoked_at):
		self.assertEqual((doctype, name, field), ("PLT Record Link", self.row.name, "revoked_at"))
		self.row.revoked_at = revoked_at

	def test_cc_177_a_active_key_allows_scoped_read(self):
		opened_record = self.api.open_record_link(self.token)
		self.assertEqual(opened_record, {"doctype": "Test Record", "name": "cc-177"})
		self.target.has_permission.assert_called_once_with("read", user=self.row.owner)

	def test_cc_177_b_same_request_after_revocation_is_gone(self):
		self.assertEqual(self.api.open_record_link(self.token)["name"], "cc-177")
		self.assertEqual(self.api.revoke_record_link(self.row.name), {"status": "revoked"})
		# A reader whose transaction started before the owner committed the revocation.
		self.site.response = {}
		self.assertEqual(self.api.open_record_link(self.token), {"status": "gone"})
		self.assertEqual(self.site.response["http_status_code"], 410)
		self.assertNotIn(self.row.name, self.cached)
		self.target.has_permission.assert_called_once()
