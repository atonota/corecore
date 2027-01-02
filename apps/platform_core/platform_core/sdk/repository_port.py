# SPDX-License-Identifier: MIT
"""CC-P695 (HYB-DDD10): requirement-specific aggregate repository port and memory adapter."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

DEFAULT_PERMITTED_ROLE = "DDD10 Order Clerk"
ORDER_STATUSES = frozenset({"draft", "submitted"})


class AggregateNotFoundError(LookupError):
	http_status_code = 404


class StaleAggregateVersionError(ValueError):
	http_status_code = 409


class TenantMismatchError(PermissionError):
	http_status_code = 403


class RepositoryPermissionError(PermissionError):
	http_status_code = 403


class DomainInvariantError(ValueError):
	http_status_code = 417


def require_expected_version(expected_version: int) -> int:
	if not isinstance(expected_version, int) or isinstance(expected_version, bool) or expected_version < 0:
		raise ValueError("Expected version must be a non-negative integer.")
	return expected_version


@dataclass(frozen=True, slots=True)
class OrderLine:
	sku: str
	quantity: int

	def __post_init__(self) -> None:
		if not isinstance(self.sku, str) or not self.sku.strip():
			raise DomainInvariantError("Order line SKU is required.")
		if not isinstance(self.quantity, int) or isinstance(self.quantity, bool) or self.quantity <= 0:
			raise DomainInvariantError("Order line quantity must be a positive integer.")


@dataclass(frozen=True, slots=True)
class SupplyOrder:
	tenant_id: str
	order_id: str
	status: str = "draft"
	lines: tuple[OrderLine, ...] = ()
	version: int = 0

	def __post_init__(self) -> None:
		if not isinstance(self.tenant_id, str) or not self.tenant_id.strip():
			raise DomainInvariantError("Tenant identifier is required.")
		if not isinstance(self.order_id, str) or not self.order_id.strip():
			raise DomainInvariantError("Order identifier is required.")
		if self.status not in ORDER_STATUSES:
			raise DomainInvariantError("Unknown supply order status.")
		require_expected_version(self.version)
		if self.status == "submitted" and not self.lines:
			raise DomainInvariantError("A submitted supply order requires at least one line.")

	def add_line(self, sku: str, quantity: int) -> SupplyOrder:
		if self.status != "draft":
			raise DomainInvariantError("Lines can only be added while the supply order is in draft.")
		return replace(self, lines=(*self.lines, OrderLine(sku=sku, quantity=quantity)))

	def submit(self) -> SupplyOrder:
		if self.status != "draft" or not self.lines:
			raise DomainInvariantError("Only a non-empty draft supply order can be submitted.")
		return replace(self, status="submitted")


@runtime_checkable
class SupplyOrderRepository(Protocol):
	"""Domain repository port for SupplyOrder: requirement-specific load and versioned save only."""

	def load_for_tenant(self, tenant_id: str, order_id: str) -> SupplyOrder: ...

	def save_order(self, order: SupplyOrder, *, expected_version: int) -> SupplyOrder: ...


class SupplyOrderService:
	"""Domain command service driving the aggregate through its repository port."""

	def __init__(self, repository: SupplyOrderRepository) -> None:
		self._repository = repository

	@property
	def repository(self) -> SupplyOrderRepository:
		return self._repository

	def open_order(self, tenant_id: str, order_id: str, lines: Sequence[OrderLine]) -> SupplyOrder:
		draft = SupplyOrder(tenant_id=tenant_id, order_id=order_id, status="draft", lines=tuple(lines))
		return self._repository.save_order(draft, expected_version=0)

	def append_line(
		self, tenant_id: str, order_id: str, *, sku: str, quantity: int, expected_version: int
	) -> SupplyOrder:
		current = self._repository.load_for_tenant(tenant_id, order_id)
		return self._repository.save_order(current.add_line(sku, quantity), expected_version=expected_version)

	def submit_order(self, tenant_id: str, order_id: str, *, expected_version: int) -> SupplyOrder:
		current = self._repository.load_for_tenant(tenant_id, order_id)
		return self._repository.save_order(current.submit(), expected_version=expected_version)

	def get_order(self, tenant_id: str, order_id: str) -> SupplyOrder:
		return self._repository.load_for_tenant(tenant_id, order_id)


class InMemoryTenantStore:
	"""Isolated in-memory storage partitioned per tenant."""

	def __init__(self) -> None:
		self._partitions: dict[str, dict[str, SupplyOrder]] = {}

	def bucket(self, tenant_id: str) -> dict[str, SupplyOrder]:
		return self._partitions.setdefault(tenant_id, {})


class InMemorySupplyOrderRepository:
	"""In-memory adapter implementing SupplyOrderRepository with tenant, role and version checks."""

	def __init__(
		self,
		store: InMemoryTenantStore,
		*,
		active_tenant: str,
		roles: Collection[str],
		permitted_role: str = DEFAULT_PERMITTED_ROLE,
	) -> None:
		self._store = store
		self._active_tenant = active_tenant
		self._roles = frozenset(roles)
		self._permitted_role = permitted_role

	def _authorized_bucket(self, tenant_id: str) -> dict[str, SupplyOrder]:
		if not self._active_tenant or tenant_id != self._active_tenant:
			raise TenantMismatchError("Tenant does not match the active repository scope.")
		if self._permitted_role not in self._roles:
			raise RepositoryPermissionError("Role is not permitted to access supply orders.")
		return self._store.bucket(self._active_tenant)

	def load_for_tenant(self, tenant_id: str, order_id: str) -> SupplyOrder:
		stored = self._authorized_bucket(tenant_id).get(order_id)
		if stored is None:
			raise AggregateNotFoundError(f"Supply order {order_id} was not found.")
		return stored

	def save_order(self, order: SupplyOrder, *, expected_version: int) -> SupplyOrder:
		require_expected_version(expected_version)
		bucket = self._authorized_bucket(order.tenant_id)
		existing = bucket.get(order.order_id)
		if expected_version == 0:
			if existing is not None:
				raise StaleAggregateVersionError(f"Supply order {order.order_id} already exists.")
		elif existing is None:
			raise AggregateNotFoundError(f"Supply order {order.order_id} was not found.")
		elif existing.version != expected_version:
			raise StaleAggregateVersionError(f"Expected version {expected_version}, found {existing.version}.")
		persisted = replace(order, version=expected_version + 1)
		bucket[order.order_id] = persisted
		return persisted
