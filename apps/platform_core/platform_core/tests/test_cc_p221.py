# SPDX-License-Identifier: MIT
"""CC-P221: a System Manager starts the cleanup of expired idempotency keys over HTTP.

Expected behaviour comes from task CC-P221 and `contracts/idempotency.md` section 3:

- CC-P221-A ("expired idempotency key row"): the endpoint deletes the row and returns the count.
- CC-P221-B ("unauthorised user calls the endpoint"): the server answers with code 403.
- Out of scope: no `scheduler_events` entry, no change to the 24-hour retention.

The tests resolve the endpoint from its path in the OpenAPI contract and call it the way Frappe's
`/api/method/` handler does. Frappe itself is a local stand-in, so the key rows live in memory.
Each test builds its own cc-p221 arena with made-up rows.
"""

from __future__ import annotations

import importlib
import re
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
BACKEND = APP_ROOT.parents[1]
CONTRACT = BACKEND / "contracts" / "platform_core-idempotency.openapi.yaml"
KEY_DOCTYPE = "PLT Idempotency Key"
NOW = datetime(2026, 12, 26, 12, 0, 0)
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))


class _PermissionError(Exception):
	"""Frappe's PermissionError: the `/api/method/` handler answers with its code."""

	http_status_code = 403


class _ValidationError(Exception):
	http_status_code = 417


class CcP221Arena:
	"""Isolated cc-p221 arena. It keeps idempotency key rows in memory and has no network."""

	def __init__(self, roles: list[str]):
		self.rows: list[dict] = []
		self.roles = roles
		self.frappe, self.extra_modules = self._build_frappe()

	@staticmethod
	def _matches(row: dict, filters: dict) -> bool:
		for field, expected in filters.items():
			actual = row.get(field)
			if isinstance(expected, tuple):
				operator, operand = expected
				if operator != "<":
					raise AssertionError(f"unexpected operator {operator}")
				if actual is None or not actual < operand:
					return False
			elif actual != expected:
				return False
		return True

	def _build_frappe(self):
		arena = self
		frappe = types.ModuleType("frappe")
		frappe.PermissionError = _PermissionError
		frappe.ValidationError = _ValidationError
		frappe._dict = dict
		frappe._ = lambda text, *args, **kwargs: text
		frappe.session = SimpleNamespace(user="cc-p221@example.test")
		frappe.local = SimpleNamespace(site="cc-p221.localhost", response_headers={})

		def whitelist(*args, **kwargs):
			def decorate(function):
				function.whitelisted_methods = kwargs.get("methods")
				return function

			return decorate

		def only_for(roles, message=False):
			roles = [roles] if isinstance(roles, str) else roles
			if not set(roles) & set(arena.roles):
				raise _PermissionError("Not permitted")

		def expect_key_doctype(doctype):
			if doctype != KEY_DOCTYPE:
				raise AssertionError(f"unexpected doctype {doctype}")

		def count(doctype, filters=None):
			expect_key_doctype(doctype)
			return sum(1 for row in arena.rows if arena._matches(row, filters or {}))

		def delete(doctype, filters=None):
			expect_key_doctype(doctype)
			arena.rows = [row for row in arena.rows if not arena._matches(row, filters or {})]

		frappe.whitelist = whitelist
		frappe.only_for = only_for
		frappe.get_roles = lambda user=None: list(arena.roles)
		frappe.db = SimpleNamespace(count=count, delete=delete)

		document = types.ModuleType("frappe.model.document")
		document.Document = type("Document", (), {})
		model = types.ModuleType("frappe.model")
		model.document = document
		frappe.model = model

		frappe_utils = types.ModuleType("frappe.utils")
		frappe_utils.now_datetime = lambda: NOW
		frappe_utils.get_datetime = lambda moment: moment
		frappe_utils.add_to_date = lambda date, hours=0, seconds=0: date + timedelta(
			hours=hours, seconds=seconds
		)
		frappe.utils = frappe_utils
		return frappe, {
			"frappe": frappe,
			"frappe.model": model,
			"frappe.model.document": document,
			"frappe.utils": frappe_utils,
		}

	def activate(self, test_case: unittest.TestCase):
		# patch.dict puts sys.modules back as it was, so the stand-in modules leave with the test.
		test_case.enterContext(patch.dict(sys.modules, self.extra_modules))
		for name in [name for name in sys.modules if name.startswith("platform_core.idempotency")]:
			sys.modules.pop(name)
		return self.endpoint()

	def endpoint(self):
		"""Resolve the endpoint from its contract path, as `/api/method/<dotted path>` does."""
		text = CONTRACT.read_text(encoding="utf-8")
		match = re.search(r"^  /api/method/([\w.]+purge_expired_keys):\n    post:", text, re.M)
		if match is None:
			raise AssertionError("The contract has no POST path for purge_expired_keys.")
		module_path, _dot, function_name = match.group(1).rpartition(".")
		function = getattr(importlib.import_module(module_path), function_name)
		if getattr(function, "whitelisted_methods", None) != ["POST"]:
			raise AssertionError("The endpoint is not a whitelisted POST method.")
		return function

	def add(self, key: str, **values):
		self.rows.append({"idempotency_key": key, **values})

	def keys(self) -> set[str]:
		return {row["idempotency_key"] for row in self.rows}


def seed(arena: CcP221Arena):
	"""Two expired rows and two live rows of a made-up organisation."""
	arena.add("cc-p221-old-done", status="done", finished_at=NOW - timedelta(hours=30))
	arena.add("cc-p221-fresh-done", status="done", finished_at=NOW - timedelta(hours=1))
	arena.add("cc-p221-stale-lock", status="processing", lock_expires_at=NOW - timedelta(hours=25))
	arena.add("cc-p221-live-lock", status="processing", lock_expires_at=NOW + timedelta(seconds=60))


class TestCCP221AExpiredKeyIsDeleted(unittest.TestCase):
	"""CC-P221-A: an expired key row exists. The endpoint deletes it and returns the count."""

	def setUp(self):
		self.arena = CcP221Arena(roles=["System Manager"])
		self.purge = self.arena.activate(self)
		seed(self.arena)

	def test_cc_p221_a_endpoint_deletes_expired_rows_and_returns_count(self):
		reply = self.purge()

		self.assertEqual(reply, {"removed": 2})
		self.assertEqual(self.arena.keys(), {"cc-p221-fresh-done", "cc-p221-live-lock"})

	def test_second_call_finds_nothing_to_delete(self):
		self.purge()
		self.assertEqual(self.purge(), {"removed": 0})
		self.assertEqual(len(self.arena.rows), 2)


class TestCCP221BUnauthorisedUser(unittest.TestCase):
	"""CC-P221-B: a user without the System Manager role calls the endpoint."""

	def setUp(self):
		self.arena = CcP221Arena(roles=["Employee", "Desk User"])
		self.purge = self.arena.activate(self)
		seed(self.arena)

	def test_cc_p221_b_server_answers_403_and_keeps_rows(self):
		with self.assertRaises(_PermissionError) as raised:
			self.purge()

		self.assertEqual(raised.exception.http_status_code, 403)
		self.assertEqual(len(self.arena.rows), 4)


if __name__ == "__main__":
	unittest.main()
