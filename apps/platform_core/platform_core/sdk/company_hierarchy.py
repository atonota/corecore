# SPDX-License-Identifier: MIT
"""CC-P676 (HYB-ORG01): pure domain model, port and fake provider for tenant company hierarchies."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class HierarchyPermissionError(PermissionError):
	"""Raised when the caller lacks role or company tree permission inside the tenant."""


class TenantBoundaryError(PermissionError):
	"""Raised when a request crosses or combines separate tenant site boundaries."""


@dataclass(frozen=True, slots=True)
class CompanyNode:
	"""One company node inside a single tenant site tree."""

	name: str
	company_name: str
	parent_company: str | None
	is_group: bool
	lft: int
	rgt: int


@dataclass(frozen=True, slots=True)
class CompanyGrant:
	"""One company permission grant for a user within a tenant."""

	company: str
	include_descendants: bool = True
	applicable_for: str | None = None


@dataclass(frozen=True, slots=True)
class CompanyTreeNode:
	"""Permitted view of a company node with unpermitted parent masked out."""

	name: str
	company_name: str
	parent_company: str | None
	is_group: bool
	children: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HierarchyView:
	"""Permitted company forest of a single tenant."""

	tenant_id: str
	companies: tuple[CompanyTreeNode, ...]


@dataclass(frozen=True, slots=True)
class GroupReportView:
	"""Permitted group report rows across a company subtree of one tenant."""

	tenant_id: str
	root_company: str
	companies: tuple[str, ...]
	rows: tuple[dict[str, object], ...]


@runtime_checkable
class CompanyHierarchyPort(Protocol):
	"""Requirement-specific port for reading one tenant's company tree and group reports."""

	def active_tenant(self) -> str:
		"""Return the identifier of the active tenant site."""

	def require_access(self, doctype: str | None = None, *, report_name: str | None = None) -> None:
		"""Raise HierarchyPermissionError when the caller lacks read or report rights."""

	def list_company_nodes(self) -> Sequence[CompanyNode]:
		"""Return readable company nodes of the active tenant."""

	def list_user_grants(self, applicable_for: str | None = None) -> Sequence[CompanyGrant] | None:
		"""Return company grants of the caller, or None when unrestricted in the tenant."""

	def fetch_report_rows(self, report_name: str, companies: Sequence[str]) -> Sequence[Mapping[str, object]]:
		"""Execute a report for permitted companies of the active tenant."""


def company_node_from_row(row: Mapping[str, object]) -> CompanyNode:
	"""Convert a plain mapping of Company tree fields into a CompanyNode."""
	raw_name = str(row["name"])
	return CompanyNode(
		name=raw_name,
		company_name=str(row.get("company_name") or raw_name),
		parent_company=str(row["parent_company"]) if row.get("parent_company") else None,
		is_group=bool(int(row.get("is_group") or 0)),
		lft=int(row.get("lft") or 0),
		rgt=int(row.get("rgt") or 0),
	)


def subtree_names(nodes: Sequence[CompanyNode], root_name: str) -> set[str]:
	"""Return root_name and its descendants within one tenant's company tree."""
	by_name = {node.name: node for node in nodes}
	root_node = by_name.get(root_name)
	if root_node is None:
		return set()
	kept = {
		node.name
		for node in nodes
		if 0 < root_node.lft < root_node.rgt and root_node.lft <= node.lft and node.rgt <= root_node.rgt
	} | {root_name}
	pending = [root_name]
	while pending:
		current = pending.pop()
		for candidate in nodes:
			if candidate.parent_company == current and candidate.name not in kept:
				kept.add(candidate.name)
				pending.append(candidate.name)
	return kept


def permitted_company_names(
	nodes: Sequence[CompanyNode], grants: Sequence[CompanyGrant] | None, *, applicable_for: str | None = None
) -> set[str]:
	"""Filter one tenant's company nodes through user permission grants and tree bounds."""
	known = {node.name for node in nodes}
	if grants is None:
		return known
	if not grants:
		return set()
	matching = [grant for grant in grants if not grant.applicable_for or grant.applicable_for == applicable_for]
	if not matching:
		return known
	allowed: set[str] = set()
	for grant in matching:
		if grant.company in known:
			allowed |= subtree_names(nodes, grant.company) if grant.include_descendants else {grant.company}
	return allowed


class CompanyHierarchyService:
	"""Pure domain service enforcing tenant isolation, tree filtering and group report boundaries."""

	def __init__(self, port: CompanyHierarchyPort) -> None:
		self.port = port

	def _require_tenant(self, tenant_id: str) -> str:
		clean = tenant_id.strip() if isinstance(tenant_id, str) else ""
		bound = self.port.active_tenant()
		if not clean or not bound or clean != bound:
			raise TenantBoundaryError("Separate tenant databases cannot be accessed or combined.")
		return bound

	def _permitted_nodes(self, *, applicable_for: str, root_company: str | None = None) -> list[CompanyNode]:
		nodes = sorted(self.port.list_company_nodes(), key=lambda entry: (entry.lft, entry.name))
		allowed = permitted_company_names(nodes, self.port.list_user_grants(applicable_for), applicable_for=applicable_for)
		if root_company is not None:
			target = root_company.strip() if isinstance(root_company, str) else ""
			if not target or target not in allowed:
				raise HierarchyPermissionError("Access to the requested company is not permitted.")
			allowed &= subtree_names(nodes, target)
		return [node for node in nodes if node.name in allowed]

	def hierarchy(self, tenant_id: str, *, root_company: str | None = None) -> HierarchyView:
		"""Return the permitted company hierarchy of one tenant."""
		bound = self._require_tenant(tenant_id)
		self.port.require_access("Company")
		kept = self._permitted_nodes(applicable_for="Company", root_company=root_company)
		kept_names = {node.name for node in kept}
		tree_nodes = tuple(
			CompanyTreeNode(
				node.name,
				node.company_name,
				node.parent_company if node.parent_company in kept_names else None,
				node.is_group,
				tuple(child.name for child in kept if child.parent_company == node.name),
			)
			for node in kept
		)
		return HierarchyView(tenant_id=bound, companies=tree_nodes)

	def group_report(
		self, tenant_id: str, *, root_company: str, report_name: str, ref_doctype: str = "Sales Invoice"
	) -> GroupReportView:
		"""Run a group report strictly across permitted companies in root_company's subtree."""
		bound = self._require_tenant(tenant_id)
		self.port.require_access(ref_doctype, report_name=report_name)
		included = tuple(node.name for node in self._permitted_nodes(applicable_for=ref_doctype, root_company=root_company))
		allowed_set = set(included)
		filtered = tuple(dict(row) for row in self.port.fetch_report_rows(report_name, included) if row.get("company") in allowed_set)
		return GroupReportView(bound, root_company.strip(), included, filtered)


class FakeOrgTenantStore:
	"""Isolated per-tenant memory store used to test CompanyHierarchyPort without external databases."""

	def __init__(self) -> None:
		self.tenants: dict[str, dict[str, object]] = {}

	def seed_tenant(
		self,
		tenant_id: str,
		*,
		companies: Sequence[CompanyNode],
		user_roles: Mapping[str, Sequence[str]],
		user_grants: Mapping[str, Sequence[CompanyGrant]],
		reports: Mapping[str, Sequence[Mapping[str, object]]],
	) -> None:
		"""Store isolated fixture records for one tenant."""
		self.tenants[tenant_id] = {
			"companies": tuple(companies),
			"roles": {user: tuple(roles) for user, roles in user_roles.items()},
			"grants": {user: tuple(grants) for user, grants in user_grants.items()},
			"reports": {name: tuple(dict(row) for row in rows) for name, rows in reports.items()},
		}


class FakeCompanyHierarchyPort:
	"""In-memory CompanyHierarchyPort bound to a single tenant and caller session."""

	def __init__(self, store: FakeOrgTenantStore, *, active_site: str, user: str, permitted_role: str) -> None:
		self._store, self._active_site, self._user, self._permitted_role = store, active_site, user, permitted_role
		self.report_calls: list[tuple[str, tuple[str, ...]]] = []

	def active_tenant(self) -> str:
		"""Return the bound tenant site."""
		return self._active_site

	def require_access(self, doctype: str | None = None, *, report_name: str | None = None) -> None:
		"""Enforce session user and permitted role before reading tenant companies or reports."""
		roles_map = self._store.tenants.get(self._active_site, {}).get("roles", {})
		roles = roles_map.get(self._user, ()) if isinstance(roles_map, Mapping) else ()
		if not self._user or self._user == "Guest" or self._permitted_role not in roles:
			raise HierarchyPermissionError(f"Access denied on {doctype or report_name or 'Company'}.")

	def list_company_nodes(self) -> Sequence[CompanyNode]:
		"""Return the active tenant's company tree nodes."""
		self.require_access("Company")
		stored = self._store.tenants.get(self._active_site, {}).get("companies", ())
		return tuple(stored) if isinstance(stored, Sequence) else ()

	def list_user_grants(self, applicable_for: str | None = None) -> Sequence[CompanyGrant] | None:
		"""Return user permission grants of the caller within the active tenant."""
		if self._user == "Administrator":
			return None
		grants_map = self._store.tenants.get(self._active_site, {}).get("grants", {})
		return tuple(grants_map[self._user]) if isinstance(grants_map, Mapping) and self._user in grants_map else None

	def fetch_report_rows(self, report_name: str, companies: Sequence[str]) -> Sequence[Mapping[str, object]]:
		"""Return stored report rows of the active tenant."""
		self.report_calls.append((report_name, tuple(companies)))
		reports_map = self._store.tenants.get(self._active_site, {}).get("reports", {})
		return tuple(reports_map.get(report_name, ())) if isinstance(reports_map, Mapping) else ()
