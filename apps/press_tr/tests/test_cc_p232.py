# SPDX-License-Identifier: AGPL-3.0
"""Operator support requests through the public Press endpoints, using synthetic data."""

import html
import importlib
import json
import sys
import unittest
from types import ModuleType
from unittest.mock import Mock, patch

import test_support_service as base
from test_support_tenant_session import FakeCache


class OperatorSupportTests(unittest.TestCase):
	def setUp(self):
		base.SupportServiceTest.setUp(self)
		self.framework.ValidationError = ValueError
		self.framework.whitelist = lambda **kwargs: lambda fn: fn
		self.framework.only_for = Mock()
		self.framework.has_permission = Mock(return_value=True)
		self.framework.cache = FakeCache()
		api = ModuleType("press_tr.api")
		api.__path__ = [str(base.APP / "api")]
		sys.modules["press_tr.api"] = api
		sys.modules["requests"] = ModuleType("requests")
		limiter = ModuleType("frappe.rate_limiter")
		limiter.rate_limit = self.framework.whitelist
		sys.modules["frappe.rate_limiter"] = limiter
		self.ops = importlib.import_module("press_tr.api.ops")
		service = patch("press_tr.support.service", self.service, create=True)
		service.start()
		self.addCleanup(service.stop)
		self.support = importlib.import_module("press_tr.api.support")
		self.framework.get_doc.side_effect = self.get_doc

	def get_doc(self, values, name=None, **kwargs):
		if values == "Support Access":
			self.assertEqual(name, self.doc.name)
			return self.doc
		self.assertEqual(
			values["resources"], [{"document_type": "Site", "document_name": "cc-p232.example.test"}]
		)
		self.doc = base.FakeDocument(
			dict(values, name="consent-1", target_team="customer-team", access_allowed_till=None)
		)
		self.doc.check_permission = Mock()

		def insert():
			self.service.validate_support_access(self.doc)
			self.service.audit_support_access(self.doc)

		self.doc.insert.side_effect = insert
		return self.doc

	def create(self, reason="Investigate backup"):
		method = self.ops.create_support_access_on_behalf
		self.targets[method.__name__] = method
		self.service.enforce_support_routes(method)
		return method(site="cc-p232.example.test", reason=reason)

	def test_cc_p232_a_pending_request_audits_operator_and_reason(self):
		self.assertEqual(self.create(), {"name": "consent-1", "status": "Pending"})
		self.framework.has_permission.assert_called_once_with("Support Access", ptype="create")
		self.doc.add_comment.assert_called_once()
		audit = json.loads(html.unescape(self.doc.add_comment.call_args.kwargs["text"]))
		self.assertEqual(audit["actor"], "support@example.test")
		self.assertEqual(audit["requested_by"], audit["actor"])
		self.assertEqual(audit["reason"], "Investigate backup")
		self.assertFalse(audit["administrator"])

	def test_cc_p232_b_pending_request_cannot_open_tenant_session(self):
		consent = self.create()
		with self.assertRaises(PermissionError):
			self.support.open_tenant_session(consent["name"])
		self.assertFalse(self.framework.cache.values)

	def test_blank_reason_denied(self):
		with self.assertRaises(PermissionError):
			self.create("   ")

	def test_missing_support_role_denied(self):
		self.framework.get_roles.return_value = []
		with self.assertRaises(PermissionError):
			self.create()
		self.framework.get_doc.assert_not_called()

	def test_missing_create_permission_denied(self):
		self.framework.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.create()
		self.framework.get_doc.assert_not_called()
