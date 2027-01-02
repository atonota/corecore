# SPDX-License-Identifier: MIT
"""Open SDK contract for the roles of a party (PARTY-06, CC-P594; PARTY-07, CC-P595; PARTY-08, CC-P596)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CustomerRole:
	"""A person (Frappe Contact) with the customer role.

	`provider_doctype` and `provider_name` name the linked ERPNext Customer. They are empty when
	the site has no open sales app; the role is then kept in its `PLT Party Role` row alone.
	"""

	contact: str
	provider_doctype: str | None = None
	provider_name: str | None = None


def mark_as_customer(contact: str) -> CustomerRole:
	"""Give the Contact the customer role. A second call returns the same role and creates no copy."""
	from platform_core import party

	return party.mark_as_customer(contact)


@dataclass(frozen=True, slots=True)
class SupplierRole:
	"""A person (Frappe Contact) with the supplier role, next to any other role it has.

	`provider_doctype` and `provider_name` name the linked ERPNext Supplier. They are empty when
	the site has no open sales app; the role is then kept in its `PLT Party Role` row alone.
	"""

	contact: str
	provider_doctype: str | None = None
	provider_name: str | None = None


def mark_as_supplier(contact: str) -> SupplierRole:
	"""Give the Contact the supplier role. A second call returns the same role and creates no copy."""
	from platform_core import party

	return party.mark_as_supplier(contact)


def remove_customer_role(contact: str) -> None:
	"""End the customer role of the Contact. The supplier role and the Contact itself stay."""
	from platform_core import party

	party.remove_customer_role(contact)


@dataclass(frozen=True, slots=True)
class OrganizationSupplierRole:
	"""An organization (PARTY-02 organization ID) with the supplier role.

	`provider_doctype` and `provider_name` name the ERPNext Supplier that shares the organization ID.
	They are empty when the site has no open accounting app; the role is then a light
	`PLT Party Role` row alone, which can be removed and added again.
	"""

	organization_id: str
	provider_doctype: str | None = None
	provider_name: str | None = None


def mark_organization_as_supplier(organization_id: str) -> OrganizationSupplierRole:
	"""Give the organization the supplier role. A second call returns the same role and creates no copy."""
	from platform_core import party

	return party.mark_organization_as_supplier(organization_id)


def remove_organization_supplier_role(organization_id: str) -> None:
	"""Remove the organization's supplier role. A Supplier record and its accounting history are kept."""
	from platform_core import party

	party.remove_organization_supplier_role(organization_id)
