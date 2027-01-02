# SPDX-License-Identifier: MIT
"""Two orders race for the last stock unit through Stock Reservation Entry (CC-P690).

The fake entry repeats the submit order of Frappe's `Document.submit` for ERPNext's
`StockReservationEntry` (erpnext commit 3eb2a94): controller `validate`, the app `validate`
hooks from `erpnext_bridge.hooks.doc_events`, then `before_submit`, where ERPNext reads
`get_available_qty_to_reserve` and checks the quantity. Each thread is one request with its own
transaction. Each tenant has its own stock. Frappe and ERPNext are represented in the test only.

(cd apps/erpnext_bridge && PYTHONPATH=../platform_core python3 -B -m unittest erpnext_bridge.test_stock_reservation -v)
"""

import importlib
import sys
import threading
import types
import unittest
from unittest.mock import patch

DOCTYPE = "Stock Reservation Entry"
ITEM, WAREHOUSE = "LAST-UNIT-690", "Stores - DEMO"


class FakeValidationError(Exception):
	pass


class Tenant:
	"""One site: committed stock and submitted reservations, with row locks held until commit."""

	def __init__(self, stock):
		self.stock, self.reservations, self.locks = dict(stock), [], {}
		self.guard, self.local = threading.Lock(), threading.local()

	def available(self, item_code, warehouse, ignore_sre=None):
		reserved = sum(r.reserved_qty for r in self.reservations if r.docstatus == 1 and r.name != ignore_sre
			and (r.item_code, r.warehouse) == (item_code, warehouse))
		return self.stock.get((item_code, warehouse), 0) - reserved

	def get_value(self, doctype, filters, fieldname="name", for_update=False):
		key = (doctype, filters["item_code"], filters["warehouse"])
		if key[1:] not in self.stock:
			return None
		if for_update:
			with self.guard:
				lock = self.locks.setdefault(key, threading.Lock())
			held = self.local.__dict__.setdefault("held", [])
			if lock not in held:
				lock.acquire()
				held.append(lock)
		return f"BIN-{key[1]}"

	def commit(self, entry=None):
		if entry is not None:
			self.reservations.append(entry)
		for lock in self.local.__dict__.pop("held", []):
			lock.release()


def fake_modules(tenant):
	runtime = types.ModuleType("frappe")
	runtime.ValidationError = FakeValidationError
	runtime._ = lambda text: text
	runtime.bold = lambda text: text

	def throw(message, exc=FakeValidationError):
		raise exc(message)

	runtime.throw = throw
	runtime.db = types.SimpleNamespace(get_value=tenant.get_value)
	sre_module = types.ModuleType("erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry")
	sre_module.get_available_qty_to_reserve = tenant.available
	return {"frappe": runtime, sre_module.__name__: sre_module}


class ReservationEntry(types.SimpleNamespace):
	doctype = DOCTYPE

	def get(self, field, default=None):
		return getattr(self, field, default)

	def submit(self, tenant, race):
		try:
			self._action = "submit"
			hooks = importlib.import_module("erpnext_bridge.hooks")
			for path in hooks.doc_events.get(DOCTYPE, {}).get("validate", []):
				module, name = path.rsplit(".", 1)
				getattr(importlib.import_module(module), name)(self, "validate")
			# ERPNext before_submit: validate_with_allowed_qty.
			if self.reserved_qty > tenant.available(self.item_code, self.warehouse, ignore_sre=self.name):
				raise FakeValidationError("Cannot reserve more than Allowed Qty")
			try:
				race.wait()  # the other request reads before this one commits, unless a lock holds it
			except threading.BrokenBarrierError:
				pass
			self.docstatus = 1
			tenant.commit(self)
			return "submitted"
		except FakeValidationError as refused:
			tenant.commit()
			return refused


class StockReservationRaceTest(unittest.TestCase):
	def open_tenant(self, stock):
		tenant = Tenant(stock)
		patcher = patch.dict(sys.modules, fake_modules(tenant))
		patcher.start()
		self.addCleanup(patcher.stop)
		sys.modules.pop("erpnext_bridge.stock_reservation", None)
		return tenant

	def race(self, tenant, *entries):
		barrier, results = threading.Barrier(len(entries), timeout=0.3), {}
		threads = [threading.Thread(target=lambda e=e: results.__setitem__(e.name, e.submit(tenant, barrier)))
			for e in entries]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(5)
		return [results[e.name] for e in entries]

	def entry(self, name, order, qty=1):
		return ReservationEntry(name=name, voucher_type="Sales Order", voucher_no=order, item_code=ITEM,
			warehouse=WAREHOUSE, reserved_qty=qty, docstatus=0)

	def test_cc_p690_a_last_unit_is_reserved_once_and_again_after_cancel(self):
		tenant = self.open_tenant({(ITEM, WAREHOUSE): 1})
		first, second = self.entry("SRE-A1", "SO-A1"), self.entry("SRE-A2", "SO-A2")

		results = self.race(tenant, first, second)

		self.assertEqual(results.count("submitted"), 1, results)
		refused = next(r for r in results if r != "submitted")
		self.assertIsInstance(refused, FakeValidationError)
		self.assertEqual(len([r for r in tenant.reservations if r.docstatus == 1]), 1)
		winner = next(r for r in tenant.reservations if r.docstatus == 1)
		winner.docstatus = 2  # cancel
		self.assertEqual(self.race(tenant, self.entry("SRE-A3", "SO-A3")), ["submitted"])
		self.assertEqual(tenant.available(ITEM, WAREHOUSE), 0)

	def test_cc_p690_b_second_order_makes_no_double_or_negative_reservation(self):
		other = Tenant({(ITEM, WAREHOUSE): 1})
		tenant = self.open_tenant({(ITEM, WAREHOUSE): 1})

		results = self.race(tenant, self.entry("SRE-B1", "SO-B1"), self.entry("SRE-B2", "SO-B2", qty=1))
		late = self.race(tenant, self.entry("SRE-B3", "SO-B3"))

		self.assertEqual(results.count("submitted"), 1, results)
		self.assertIsInstance(late[0], FakeValidationError)
		self.assertEqual(sum(r.reserved_qty for r in tenant.reservations if r.docstatus == 1), 1)
		self.assertEqual(tenant.available(ITEM, WAREHOUSE), 0)
		self.assertEqual((other.reservations, other.available(ITEM, WAREHOUSE)), ([], 1))


if __name__ == "__main__":
	unittest.main()
