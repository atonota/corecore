# SPDX-License-Identifier: MIT
"""CC-P695 (Utopia HYB-DDD10): verify the repository port with one contract test across two providers."""

from __future__ import annotations

import ast
import copy
import importlib.util
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
if str(PACKAGE_ROOT) not in sys.path:
	sys.path.insert(0, str(PACKAGE_ROOT))

from platform_core.sdk import repository_port
from platform_core.sdk.frappe_repository import (
	LINE_DOCTYPE,
	ORDER_DOCTYPE,
	PERMITTED_ROLE,
	UNPERMITTED_ROLE,
	FrappeSupplyOrderRepository,
	IncompatibleTrialProfileError,
	ProductionTrialRefusedError,
	ensure_ddd10_trial_schema,
	verify_ddd10_trial_profile,
)
from platform_core.sdk.repository_port import (
	AggregateNotFoundError,
	DomainInvariantError,
	InMemorySupplyOrderRepository,
	InMemoryTenantStore,
	OrderLine,
	RepositoryPermissionError,
	StaleAggregateVersionError,
	SupplyOrder,
	SupplyOrderRepository,
	SupplyOrderService,
	TenantMismatchError,
)

TENANT_A = "ddd10-a.localhost"
TENANT_B = "ddd10-b.localhost"
CLERK_USER = "clerk@ddd10.example.test"
VIEWER_USER = "viewer@ddd10.example.test"


def _real_frappe_bench() -> bool:
	loaded = sys.modules.get("frappe")
	return (getattr(loaded, "__file__", None) is not None) if loaded is not None else (importlib.util.find_spec("frappe") is not None)


REAL_FRAPPE_BENCH = _real_frappe_bench()


class SupplyOrderRepositoryContractChecks:
	"""Shared contract suite executed against both the memory adapter and the Frappe adapter."""

	def service_for(self, tenant_id: str, *, permitted: bool = True) -> SupplyOrderService:
		raise NotImplementedError

	def test_cc_p695_a_service_loads_and_saves_versioned_aggregate(self) -> None:
		service = self.service_for(TENANT_A)
		self.assertIsInstance(service.repository, SupplyOrderRepository)
		opened = service.open_order(TENANT_A, "ORD-1001", [OrderLine("SKU-PUMP", 3)])
		self.assertEqual(opened, SupplyOrder(TENANT_A, "ORD-1001", "draft", (OrderLine("SKU-PUMP", 3),), 1))

		grown = service.append_line(TENANT_A, "ORD-1001", sku="SKU-VALVE", quantity=2, expected_version=1)
		self.assertEqual(grown.version, 2)
		self.assertEqual(grown.lines, (OrderLine("SKU-PUMP", 3), OrderLine("SKU-VALVE", 2)))

		submitted = service.submit_order(TENANT_A, "ORD-1001", expected_version=2)
		self.assertEqual(submitted.status, "submitted")
		self.assertEqual(submitted.version, 3)

		reloaded = service.get_order(TENANT_A, "ORD-1001")
		self.assertIsInstance(reloaded, SupplyOrder)
		self.assertEqual(reloaded, submitted)
		with self.assertRaises(DomainInvariantError):
			service.append_line(TENANT_A, "ORD-1001", sku="SKU-SEAL", quantity=1, expected_version=3)
		self.assertEqual(service.get_order(TENANT_A, "ORD-1001").version, 3)

	def test_cc_p695_b_tenant_isolation_stale_version_missing_and_unpermitted_role(self) -> None:
		tenant_a = self.service_for(TENANT_A)
		tenant_b = self.service_for(TENANT_B)
		tenant_a.open_order(TENANT_A, "ORD-2001", [OrderLine("SKU-FILTER", 4)])
		tenant_a.append_line(TENANT_A, "ORD-2001", sku="SKU-GASKET", quantity=1, expected_version=1)

		with self.assertRaises(AggregateNotFoundError):
			tenant_b.get_order(TENANT_B, "ORD-2001")
		with self.assertRaises(TenantMismatchError):
			tenant_b.get_order(TENANT_A, "ORD-2001")
		with self.assertRaises(TenantMismatchError):
			tenant_b.open_order(TENANT_A, "ORD-2002", [OrderLine("SKU-PIPE", 1)])

		isolated = tenant_b.open_order(TENANT_B, "ORD-2001", [OrderLine("SKU-BOLT", 9)])
		self.assertEqual(isolated.version, 1)
		self.assertEqual(tenant_a.get_order(TENANT_A, "ORD-2001").version, 2)

		with self.assertRaises(StaleAggregateVersionError):
			tenant_a.open_order(TENANT_A, "ORD-2001", [OrderLine("SKU-FILTER", 4)])
		with self.assertRaises(StaleAggregateVersionError):
			tenant_a.submit_order(TENANT_A, "ORD-2001", expected_version=1)
		self.assertEqual(tenant_a.get_order(TENANT_A, "ORD-2001").status, "draft")
		self.assertEqual(tenant_a.get_order(TENANT_A, "ORD-2001").version, 2)

		with self.assertRaises(AggregateNotFoundError):
			tenant_a.get_order(TENANT_A, "ORD-MISSING")
		with self.assertRaises(AggregateNotFoundError):
			tenant_a.submit_order(TENANT_A, "ORD-MISSING", expected_version=1)

		unpermitted = self.service_for(TENANT_A, permitted=False)
		with self.assertRaises(RepositoryPermissionError):
			unpermitted.get_order(TENANT_A, "ORD-2001")
		with self.assertRaises(RepositoryPermissionError):
			unpermitted.open_order(TENANT_A, "ORD-2003", [OrderLine("SKU-HOSE", 2)])


class InMemoryRepositoryContractTest(SupplyOrderRepositoryContractChecks, unittest.TestCase):
	def setUp(self) -> None:
		self.store = InMemoryTenantStore()

	def service_for(self, tenant_id: str, *, permitted: bool = True) -> SupplyOrderService:
		roles = (PERMITTED_ROLE,) if permitted else (UNPERMITTED_ROLE,)
		return SupplyOrderService(InMemorySupplyOrderRepository(self.store, active_tenant=tenant_id, roles=roles))


class _ScopedRepository:
	"""Activates the site and role session around the two SupplyOrderRepository methods."""

	def __init__(self, inner: SupplyOrderRepository, activate) -> None:
		self._inner = inner
		self._activate = activate

	def load_for_tenant(self, tenant_id: str, order_id: str) -> SupplyOrder:
		with self._activate():
			return self._inner.load_for_tenant(tenant_id, order_id)

	def save_order(self, order: SupplyOrder, *, expected_version: int) -> SupplyOrder:
		with self._activate():
			return self._inner.save_order(order, expected_version=expected_version)


class _StandInDoc:
	"""Document stand-in matching Frappe 16.68.0 `frappe/model/document.py` save, lock and permission checks."""

	def __init__(self, host: _TrialFrappeHost, fields: dict, *, stored_revision: int | None = None) -> None:
		self._host, self._fields, self._stored_revision = host, copy.deepcopy(fields), stored_revision
		self.doctype = fields["doctype"]

	def get(self, key: str, default=None):
		return self._fields.get(key, default)

	def set(self, key: str, field_value) -> None:
		self._fields[key] = copy.deepcopy(field_value)

	def append(self, table_field: str, row: dict) -> None:
		self._fields.setdefault(table_field, []).append(copy.deepcopy(row))

	def check_permission(self, permtype: str = "read") -> None:
		if not self._host.has_permission(self.doctype, permtype):
			raise self._host.PermissionError(permtype)

	def insert(self):
		self.check_permission("create")
		site_tables = self._host.tables[self._host.local.site].setdefault(self.doctype, {})
		key = self._fields.get("name") or self._fields.get("record_key") or self._fields.get("role_name")
		if key in site_tables:
			raise self._host.DuplicateEntryError(key)
		self._fields["name"], self._fields["_revision"] = key, 1
		site_tables[key] = copy.deepcopy(self._fields)
		return self

	def save(self):
		self.check_permission("write")
		site_tables = self._host.tables[self._host.local.site].setdefault(self.doctype, {})
		key = self._fields["name"]
		current = site_tables.get(key)
		if current is None:
			raise self._host.DoesNotExistError(key)
		if self._stored_revision is not None and current["_revision"] != self._stored_revision:
			raise self._host.TimestampMismatchError(key)
		self._fields["_revision"] = current["_revision"] + 1
		site_tables[key] = copy.deepcopy(self._fields)
		return self


class _TrialPermissionError(PermissionError):
	pass


class _TrialFrappeHost:
	"""Two-tenant Frappe 16.68.0 trial stand-in used when no bench database is running."""

	class DoesNotExistError(LookupError):
		pass

	class TimestampMismatchError(Exception):
		pass

	class DuplicateEntryError(Exception):
		pass

	def __init__(self, *, frappe_version: str = "16.68.0", frappe_license: str = "MIT", in_test: bool = True, site_environment: str = "trial") -> None:
		self.PermissionError = _TrialPermissionError
		self.__version__ = frappe_version
		self._licenses = {"frappe": frappe_license, "platform_core": "mit"}
		self.flags = SimpleNamespace(in_test=in_test)
		self.conf = {"site_environment": site_environment}
		self.local = SimpleNamespace(site=TENANT_A)
		self.roles = (PERMITTED_ROLE,)
		self.tables: dict[str, dict[str, dict[str, dict]]] = {TENANT_A: {}, TENANT_B: {}}
		self.db = SimpleNamespace(exists=lambda doctype, name: name in self.tables[self.local.site].get(doctype, {}))

	def get_hooks(self, hook_name: str, app_name: str | None = None):
		return [self._licenses[app_name]] if hook_name == "app_license" and app_name in self._licenses else []

	def has_permission(self, doctype: str, ptype: str = "read") -> bool:
		if doctype in {"Role", "DocType"}:
			return "System Manager" in self.roles or PERMITTED_ROLE in self.roles
		return PERMITTED_ROLE in self.roles and ptype in {"read", "write", "create"}

	def get_doc(self, first, name: str | None = None, *, for_update: bool = False):
		if isinstance(first, dict):
			return _StandInDoc(self, first)
		stored = self.tables[self.local.site].get(first, {}).get(name or "")
		if stored is None:
			raise self.DoesNotExistError(f"{first} {name}")
		return _StandInDoc(self, stored, stored_revision=stored["_revision"])


class FrappeTrialRepositoryContractTest(SupplyOrderRepositoryContractChecks, unittest.TestCase):
	def setUp(self) -> None:
		self.host = _TrialFrappeHost()
		for site in (TENANT_A, TENANT_B):
			self.host.local.site, self.host.roles = site, ("System Manager",)
			ensure_ddd10_trial_schema(self.host)

	def service_for(self, tenant_id: str, *, permitted: bool = True) -> SupplyOrderService:
		roles = (PERMITTED_ROLE,) if permitted else (UNPERMITTED_ROLE,)

		@contextmanager
		def activate():
			previous_site, previous_roles = self.host.local.site, self.host.roles
			self.host.local.site, self.host.roles = tenant_id, roles
			module = types.ModuleType("frappe")
			module.__dict__.update(self.host.__dict__)
			for attr in ("get_hooks", "has_permission", "get_doc", "DoesNotExistError", "PermissionError", "TimestampMismatchError", "DuplicateEntryError"):
				setattr(module, attr, getattr(self.host, attr))
			with patch.dict(sys.modules, {"frappe": module}):
				try:
					yield
				finally:
					self.host.local.site, self.host.roles = previous_site, previous_roles

		return SupplyOrderService(_ScopedRepository(FrappeSupplyOrderRepository(), activate))


if REAL_FRAPPE_BENCH:
	import frappe as _bench_frappe
	from frappe.tests import IntegrationTestCase as _BenchCase

	class FrappeBenchRepositoryContractTest(SupplyOrderRepositoryContractChecks, _BenchCase):
		@classmethod
		def setUpClass(cls) -> None:
			super().setUpClass()
			_bench_frappe.set_user("Administrator")
			ensure_ddd10_trial_schema()
			for email, role in ((CLERK_USER, PERMITTED_ROLE), (VIEWER_USER, UNPERMITTED_ROLE)):
				if not _bench_frappe.db.exists("User", email):
					_bench_frappe.get_doc({"doctype": "User", "email": email, "first_name": "DDD10", "send_welcome_email": 0, "roles": [{"role": role}]}).insert()

		def setUp(self) -> None:
			_bench_frappe.set_user("Administrator")
			for name in _bench_frappe.get_all(ORDER_DOCTYPE, pluck="name"):
				_bench_frappe.delete_doc(ORDER_DOCTYPE, name, force=1)

		def service_for(self, tenant_id: str, *, permitted: bool = True) -> SupplyOrderService:
			user = CLERK_USER if permitted else VIEWER_USER

			@contextmanager
			def activate():
				previous_user = _bench_frappe.session.user
				_bench_frappe.set_user(user)
				try:
					yield
				finally:
					_bench_frappe.set_user(previous_user)

			return SupplyOrderService(_ScopedRepository(FrappeSupplyOrderRepository(active_tenant=tenant_id), activate))


class RepositoryBoundaryAndTrialProfileTest(unittest.TestCase):
	def test_cc_p695_b_domain_excludes_document_and_generic_crud(self) -> None:
		tree = ast.parse(Path(repository_port.__file__).read_text(encoding="utf-8"))
		imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names} | {
			node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
		}
		identifiers = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
		self.assertFalse(any(name == "frappe" or name.startswith("frappe.") for name in imported))
		self.assertNotIn("Document", identifiers)
		self.assertEqual({name for name in dir(SupplyOrderRepository) if not name.startswith("_")}, {"load_for_tenant", "save_order"})

	def test_cc_p695_trial_profile_verifies_version_range_license_and_refuses_production(self) -> None:
		host = _TrialFrappeHost(frappe_version="16.68.0", frappe_license="MIT")
		report = verify_ddd10_trial_profile(host)
		self.assertTrue(report["compatible"])
		self.assertEqual((report["frappe_version"], report["frappe_range"], report["sdk_range"], report["license"]), ("16.68.0", ">=16.0.0,<17.0.0", ">=1.0.0,<2.0.0", "MIT"))

		with self.assertRaises(IncompatibleTrialProfileError):
			verify_ddd10_trial_profile(_TrialFrappeHost(frappe_version="15.40.0"), ensure_compatible=True)
		with self.assertRaises(IncompatibleTrialProfileError):
			verify_ddd10_trial_profile(_TrialFrappeHost(frappe_license="AGPL-3.0"), ensure_compatible=True)

		for live_env in ("production", ""):
			production = _TrialFrappeHost(in_test=False, site_environment=live_env)
			with self.assertRaises(ProductionTrialRefusedError):
				ensure_ddd10_trial_schema(production)
			self.assertEqual(production.tables[TENANT_A], {})

		host.roles = ("System Manager",)
		self.assertEqual(ensure_ddd10_trial_schema(host)["doctypes"], [LINE_DOCTYPE, ORDER_DOCTYPE])
		self.assertEqual(ensure_ddd10_trial_schema(host)["doctypes"], [LINE_DOCTYPE, ORDER_DOCTYPE])


if __name__ == "__main__":
	unittest.main()
