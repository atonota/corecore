# SPDX-License-Identifier: MIT
"""Exercise the HTTP methods with isolated sites and an in-memory HD Ticket store."""

import sys
import unittest
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from platform_core import __version__


class Ticket(SimpleNamespace):
	def insert(self):
		self.name = str(len(self.store) + 1)
		self.status = "Open"
		self.store.append(self)
		return self


class Row(dict):
	__getattr__ = dict.__getitem__


class FakeHelpdesk:
	def __init__(self):
		self.tickets = []

	def get_doc(self, ticket_fields, name=None, **kwargs):
		if name:
			return next(ticket for ticket in self.tickets if ticket.name == name)
		return Ticket(store=self.tickets, **ticket_fields)

	def get_list(self, doctype, *, filters, fields, start, page_length, **kwargs):
		return [
			Row({field: getattr(ticket, field) for field in fields})
			for ticket in self.tickets
			if ticket.doctype == doctype and all(getattr(ticket, k) == v for k, v in filters.items())
		][start : start + page_length]


def throw(message, error=ValueError):
	raise error(message)


class SupportFixture(unittest.TestCase):
	def setUp(self):
		self.helpdesk = FakeHelpdesk()
		self.body = {"subject": "Test", "description": "Example"}
		self.headers = {"Idempotency-Key": str(uuid4())}
		self.frappe = SimpleNamespace(
			session=SimpleNamespace(user="ada@example.test"),
			conf={"keycloak_organization_id": "company-a"},
			local=SimpleNamespace(
				site="cc-p233.test",
				request=SimpleNamespace(headers=self.headers),
				form_dict=self.body,
				response_headers={},
			),
			db=Mock(),
			PermissionError=PermissionError,
			ValidationError=ValueError,
			_=lambda text, **kwargs: text,
			throw=throw,
			whitelist=lambda **kwargs: lambda fn: fn,
			get_installed_apps=lambda: ["helpdesk"],
			get_doc=self.helpdesk.get_doc,
			get_list=self.helpdesk.get_list,
			has_permission=Mock(return_value=True),
		)
		modules = {
			"frappe": self.frappe,
			"frappe.model.document": SimpleNamespace(Document=Ticket),
			"frappe.utils": Mock(),
		}
		for package in ("api", "identity", "idempotency"):
			module = ModuleType("platform_core." + package)
			module.__path__ = [str(Path(__file__).parents[1] / package)]
			modules[module.__name__] = module
		with patch.dict(sys.modules, modules):
			for name in (
				"platform_core.api.support",
				"platform_core.idempotency.core",
				"platform_core.identity.site_membership",
			):
				sys.modules.pop(name, None)
			self.api = import_module("platform_core.api.support")
			core = import_module("platform_core.idempotency.core")
		self.core = core
		self.keys = {}
		self.enterContext(patch.object(core, "reserve", self.reserve))
		self.enterContext(patch.object(core, "locked_row", lambda scope: self.keys[scope["key"]]))
		self.enterContext(patch.object(core, "finish", self.finish))

	def reserve(self, *, key, digest, **scope):
		if key not in self.keys:
			self.keys[key] = Row(request_digest=digest)
			return key, "attempt"
		return None

	def finish(self, name, attempt, record):
		self.keys[name].update(
			status="done",
			finished_at=None,
			result_doctype=record.doctype,
			result_name=record.name,
			response_status=200,
		)


class SupportTests(SupportFixture):
	def test_create_and_list_site_ticket(self):
		created_ticket = self.api.create_ticket(**self.body)
		(ticket,) = self.helpdesk.tickets
		self.assertEqual(ticket.doctype, "HD Ticket")
		self.assertEqual(ticket.custom_platform_company, "company-a")
		self.assertEqual(ticket.custom_platform_site, "cc-p233.test")
		self.assertEqual(ticket.raised_by, "ada@example.test")
		self.assertEqual(ticket.custom_platform_version, __version__)
		self.assertEqual(self.api.list_tickets(), [created_ticket])
		self.assertEqual(self.api.list_tickets(start=1), [])

	def test_same_key_creates_one_ticket(self):
		first = self.api.create_ticket(**self.body)
		self.assertEqual(self.api.create_ticket(**self.body), first)
		self.assertEqual(len(self.helpdesk.tickets), 1)
		self.body["subject"] = "Changed"
		with self.assertRaises(self.core.IdempotencyKeyReusedError):
			self.api.create_ticket(**self.body)

	def test_other_company_cannot_list_ticket(self):
		self.api.create_ticket(**self.body)
		self.frappe.session.user = "ben@example.test"
		self.frappe.conf["keycloak_organization_id"] = "company-b"
		self.assertEqual(self.api.list_tickets(), [])

	def test_missing_key_cannot_create(self):
		self.headers.clear()
		with self.assertRaises(self.core.IdempotencyKeyMissingError):
			self.api.create_ticket(**self.body)
		self.assertFalse(self.helpdesk.tickets)

	def test_revoked_member_cannot_list_or_replay(self):
		self.api.create_ticket(**self.body)
		self.frappe.db.exists.return_value = None
		with self.assertRaises(PermissionError):
			self.api.list_tickets()
		with self.assertRaises(PermissionError):
			self.api.create_ticket(**self.body)

	def test_other_site_cannot_list_ticket(self):
		self.api.create_ticket(**self.body)
		self.frappe.local.site = "other.example.test"
		self.assertEqual(self.api.list_tickets(), [])

	def test_replay_checks_record_permission(self):
		self.api.create_ticket(**self.body)
		self.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.api.create_ticket(**self.body)
		self.assertEqual(len(self.helpdesk.tickets), 1)
