# SPDX-License-Identifier: MIT
"""CC-69: a company address belongs to one application only.

The tests call the endpoint `platform_core.api.identity.reserve_company_address`, the place where
the product is called. Each test builds its own sandbox: its own database and its
own request state. "An empty sandbox" and "a second application for the same address" share nothing.

No site is created. The fake database stands in for the site's MariaDB:
- the address is the primary key, so a second row for it raises `DuplicateEntryError`;
- a write stays private to its request until the request commits;
- a second insert of the same key waits until the first request commits or rolls back,
  as InnoDB does with its row lock.
"""

import datetime
import threading
from contextlib import ExitStack
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.identity import reserve_company_address
from platform_core.identity import company_address
from platform_core.identity.exceptions import CompanyAddressTaken, InvalidInput

DOCTYPE = "PLT Company Address"
# Turkish spellings of the test data. "\u0131" is the dotless i, "\u0130" the dotted capital I.
YAZILIM = "Yaz\u0131l\u0131m"
NOW = datetime.datetime(2026, 12, 23, 21, 0, 0)


class _Database:
	"""Committed rows are shared. Each thread's uncommitted rows stay private to that thread."""

	def __init__(self):
		self.committed: dict[str, dict] = {}
		self.inserts = 0
		# Plain reads may see an old snapshot under REPEATABLE READ. The owner check must lock.
		self.snapshot_reads = 0
		self._local = threading.local()
		self._guard = threading.Lock()
		self._key_locks: dict[str, threading.Lock] = {}

	@property
	def _pending(self) -> dict[str, dict]:
		if not hasattr(self._local, "rows"):
			self._local.rows = {}
			self._local.savepoints = {}
		return self._local.rows

	def insert(self, doctype: str, name: str, row: dict) -> None:
		if doctype != DOCTYPE:
			raise AssertionError(f"unexpected DocType {doctype}")
		self.inserts += 1
		if name in self._pending:
			self.refuse(doctype, name)
		with self._guard:
			key_lock = self._key_locks.setdefault(name, threading.Lock())
		# The row lock of the primary key: wait for the other request to end.
		key_lock.acquire()
		with self._guard:
			taken = name in self.committed
		if taken:
			key_lock.release()
			self.refuse(doctype, name)
		self._pending[name] = {**row, "name": name, "_lock": key_lock}

	@staticmethod
	def refuse(doctype: str, name: str):
		"""Frappe shows "already exists" and raises on a primary key clash (model/document.py)."""
		frappe.local.message_log.append({"message": f"{doctype} {name} already exists"})
		raise frappe.DuplicateEntryError(doctype, name)

	def get_value(self, doctype, name, fieldname="name", *args, for_update=False, **kwargs):
		if doctype != DOCTYPE:
			raise AssertionError(f"unexpected DocType {doctype}")
		if not for_update:
			self.snapshot_reads += 1
		row = self._pending.get(name)
		if row is None:
			with self._guard:
				row = self.committed.get(name)
		return None if row is None else row.get(fieldname)

	def savepoint(self, save_point):
		self._pending
		self._local.savepoints[save_point] = set(self._local.rows)

	def rollback(self, save_point=None):
		keep = self._local.savepoints.pop(save_point, set()) if save_point else set()
		for name in set(self._pending) - keep:
			self._pending.pop(name)["_lock"].release()

	def commit(self):
		with self._guard:
			for name, row in self._pending.items():
				self.committed[name] = {field: stored for field, stored in row.items() if field != "_lock"}
		for row in self._pending.values():
			row["_lock"].release()
		self._local.rows = {}

	def rows(self) -> dict[str, str]:
		return {name: row["application"] for name, row in self.committed.items()}


class _Doc:
	def __init__(self, database: _Database, values: dict):
		self._database = database
		self._values = values

	def insert(self, ignore_permissions=False, set_name=None):
		if not ignore_permissions:
			raise AssertionError("the reservation insert must skip the role check")
		self._database.insert(self._values["doctype"], set_name, self._values)
		return self


class _Sandbox:
	"""One isolated sandbox: a new database and a System Manager session."""

	def __init__(self, test: TestCase):
		self.db = _Database()
		self.roles = ["System Manager"]
		stack = ExitStack()
		test.addCleanup(stack.close)
		stack.enter_context(patch.object(frappe, "db", self.db))
		stack.enter_context(
			patch.object(company_address.frappe, "get_doc", side_effect=lambda values: _Doc(self.db, values))
		)
		stack.enter_context(patch.object(frappe, "get_roles", side_effect=lambda *args: list(self.roles)))
		stack.enter_context(patch.object(company_address, "now_datetime", return_value=NOW))
		# The sandbox has no translation cache. Messages stay in English.
		stack.enter_context(patch("frappe.translate.get_all_translations", return_value={}))

	@staticmethod
	def open_request(application, address, **extra) -> None:
		"""The request state Frappe builds for each request. Every thread is its own request."""
		frappe.local.session = frappe._dict(user="manager@example.test")
		frappe.local.flags = frappe._dict()
		frappe.local.lang = "en"
		frappe.local.message_log = []
		frappe.local.form_dict = frappe._dict(application=application, address=address, **extra)

	def call(self, application, address) -> dict:
		"""One request: the endpoint runs, then the request commits, or rolls back on an error."""
		self.open_request(application, address)
		try:
			reply = reserve_company_address(application=application, address=address)
		except BaseException:
			self.db.rollback()
			raise
		self.db.commit()
		return reply


class CompanyAddressTest(TestCase):
	def setUp(self):
		self.sandbox = _Sandbox(self)

	def test_cc_69_a_empty_sandbox_reserves_address_for_first_application(self):
		self.assertEqual(self.sandbox.db.rows(), {})

		reply = self.sandbox.call("basvuru-a", f"  ACME {YAZILIM} ")

		self.assertEqual(reply, {"address": "acme-yazilim", "application": "basvuru-a", "replayed": False})
		self.assertEqual(self.sandbox.db.rows(), {"acme-yazilim": "basvuru-a"})

	def test_cc_69_b_same_address_cannot_be_reserved_by_second_application(self):
		self.sandbox.call("basvuru-a", "acme-yazilim")

		# The second application writes the address in another spelling. It is the same address.
		for spelling in ("acme-yazilim", "ACME YAZILIM", f"Acme_{YAZILIM}", " acme--yazilim "):
			with self.subTest(spelling=spelling), self.assertRaises(CompanyAddressTaken) as refused:
				self.sandbox.call("basvuru-b", spelling)
			self.assertEqual(refused.exception.http_status_code, 409)

		self.assertEqual(self.sandbox.db.rows(), {"acme-yazilim": "basvuru-a"})

	def test_same_application_gets_the_same_reply_again(self):
		self.sandbox.call("basvuru-a", "acme-yazilim")
		reply = self.sandbox.call("basvuru-a", f"Acme {YAZILIM}")
		self.assertEqual(reply, {"address": "acme-yazilim", "application": "basvuru-a", "replayed": True})
		self.assertEqual(frappe.local.message_log, [])
		self.assertEqual(self.sandbox.db.snapshot_reads, 0)
		self.assertEqual(self.sandbox.db.rows(), {"acme-yazilim": "basvuru-a"})

	def test_two_applications_at_the_same_moment_get_one_address(self):
		start = threading.Barrier(2)
		results: dict[str, object] = {}

		def ask(application):
			start.wait()
			try:
				results[application] = self.sandbox.call(application, f"Acme {YAZILIM}")
			except CompanyAddressTaken as error:
				results[application] = error

		threads = [threading.Thread(target=ask, args=(name,)) for name in ("basvuru-a", "basvuru-b")]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(5)

		winners = [name for name, outcome in results.items() if isinstance(outcome, dict)]
		losers = [name for name, outcome in results.items() if isinstance(outcome, CompanyAddressTaken)]
		self.assertEqual(len(winners), 1)
		self.assertEqual(len(losers), 1)
		self.assertEqual(self.sandbox.db.rows(), {"acme-yazilim": winners[0]})

	def test_refused_reservation_keeps_other_writes_of_the_request(self):
		self.sandbox.call("basvuru-a", "acme-yazilim")
		self.sandbox.db.insert(DOCTYPE, "baska-adres", {"application": "basvuru-c"})
		self.sandbox.open_request("basvuru-b", "acme-yazilim")
		with self.assertRaises(CompanyAddressTaken):
			reserve_company_address(application="basvuru-b", address="acme-yazilim")
		self.sandbox.db.commit()
		self.assertEqual(self.sandbox.db.rows(), {"acme-yazilim": "basvuru-a", "baska-adres": "basvuru-c"})

	def test_address_is_normalized_to_one_subdomain_label(self):
		cases = {
			"İSTANBUL Çiçek": "istanbul-cicek",
			"I\u015f\u0131k Ödeme": "isik-odeme",
			"  şirket_42  ": "sirket-42",
			"-ab-c-": "ab-c",
			"ACME\u2013Yaz\u0131l\u0131m": "acme-yazilim",
			"Caf\u00e9 Bah\u00e7e": "cafe-bahce",
		}
		for raw, expected in cases.items():
			with self.subTest(raw=raw):
				self.assertEqual(company_address.normalize_address(raw), expected)

	def test_invalid_addresses_are_refused_and_nothing_is_written(self):
		for raw in (
			"",
			"   ",
			"ab",
			"acme.example.test",
			"acme/x",
			"a" * 64,
			"www",
			"API",
			None,
			42,
			"x" * 300,
			"\u03a9mega",
			"Stra\u00dfe",
			"acme\U0001f680",
		):
			with self.subTest(raw=raw), self.assertRaises(InvalidInput):
				self.sandbox.call("basvuru-a", raw)
		for application in ("", "  ", None, "a" * 141, ["basvuru-a"]):
			with self.subTest(application=application), self.assertRaises(InvalidInput):
				self.sandbox.call(application, "acme-yazilim")
		self.assertEqual(self.sandbox.db.inserts, 0)
		self.assertEqual(self.sandbox.db.rows(), {})

	def test_unknown_field_is_refused(self):
		self.sandbox.open_request("basvuru-a", "acme-yazilim", site="x")
		with self.assertRaises(InvalidInput):
			reserve_company_address(application="basvuru-a", address="acme-yazilim")
		self.assertEqual(self.sandbox.db.inserts, 0)

	def test_only_the_system_manager_reserves(self):
		for roles in ([], ["Tenant Admin"], ["Guest"]):
			self.sandbox.roles = roles
			with self.subTest(roles=roles), self.assertRaises(frappe.PermissionError):
				self.sandbox.call("basvuru-a", "acme-yazilim")
		self.assertEqual(self.sandbox.db.inserts, 0)
