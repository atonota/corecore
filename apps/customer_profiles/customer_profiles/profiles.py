# SPDX-License-Identifier: MIT
"""CC-P436: join the events of one customer into one company profile.

A module sends an event through the versioned `customer_profiles.event` contract. The exact
identity is the Frappe Contact name, so two customers with the same name stay apart. A merge needs
an email address or phone number that both contacts share, and `split` undoes it. Every query
names the company, so companies never share a profile.
"""

import json
import re
from collections.abc import Callable
from datetime import datetime

from platform_core.sdk import Module, Registry

CONTRACT = "customer_profiles.event"
CONTRACT_VERSION = 1
EVENT_DOCTYPE = "CPF Customer Event"
MEMBERSHIP_DOCTYPE = "PLT Organization Membership"
_REQUIRED = ("company", "module", "event_id", "event_type", "occurred_at", "contact")
_FIELDS = ["name", "contact", "profile_contact", "module", "event_id", "event_type", "occurred_at", "data"]


class ContractError(ValueError):
	"""The event does not follow the customer_profiles.event contract."""


class NoSharedIdentityError(ValueError):
	"""The two contacts share no exact identifier, so they are not merged."""


class FrappeEventStore:
	"""Event rows of the site. Every filter the service passes names the company."""

	def __init__(self, frappe_module) -> None:
		self._frappe = frappe_module

	def rows(self, filters: dict) -> list[dict]:
		return self._frappe.get_all(
			EVENT_DOCTYPE, filters=filters, fields=_FIELDS, order_by="occurred_at asc, creation asc"
		)

	def exists(self, event_key: str) -> bool:
		return bool(self._frappe.get_all(EVENT_DOCTYPE, filters={"event_key": event_key}, pluck="name"))

	def insert(self, values: dict) -> None:
		event_doc = self._frappe.get_doc({"doctype": EVENT_DOCTYPE, **values})
		# ignore-permissions: the module action already checked company membership and Contact permission.
		event_doc.insert(ignore_permissions=True)  # nosemgrep: frappe-ignore-permissions

	def move(self, names: list[str], profile_contact: str) -> None:
		for name in names:
			self._frappe.db.set_value(EVENT_DOCTYPE, name, "profile_contact", profile_contact)

	def delete(self, names: list[str]) -> None:
		for name in names:
			# ignore-permissions: erase_profile already checked company membership and Contact delete permission.
			self._frappe.delete_doc(  # nosemgrep: frappe-ignore-permissions
				EVENT_DOCTYPE, name, ignore_permissions=True, force=True
			)


class FrappeContacts:
	"""Exact identifiers of a Frappe Contact: its email addresses and phone numbers, never its name."""

	def __init__(self, frappe_module) -> None:
		self._frappe = frappe_module

	def identifiers(self, contact: str) -> set[str]:
		owner = {"parenttype": "Contact", "parent": contact}
		emails = self._frappe.get_all("Contact Email", filters=owner, pluck="email_id")
		phones = self._frappe.get_all("Contact Phone", filters=owner, pluck="phone")
		found = {f"email:{email.strip().lower()}" for email in emails if isinstance(email, str) and email.strip()}
		digits = (re.sub(r"\D", "", phone) for phone in phones if isinstance(phone, str))
		return found | {f"phone:{number}" for number in digits if len(number) >= 7}


class CompanyAccess:
	"""The session user must be an active member of the company and hold the Contact permission."""

	def __init__(self, frappe_module) -> None:
		self._frappe = frappe_module

	def require(self, company: str, contact: str, ptype: str) -> None:
		user = getattr(self._frappe.session, "user", "Guest")
		member = self._frappe.get_all(
			MEMBERSHIP_DOCTYPE, filters={"organization": company, "user": user, "status": "active"}, pluck="name"
		)
		if user in ("", "Guest") or not member or self._frappe.has_permission("Contact", ptype, doc=contact) is not True:
			raise PermissionError(company)


def _text(event: dict, key: str) -> str:
	text = event.get(key)
	if not isinstance(text, str) or not text.strip():
		raise ContractError(key)
	return text.strip()


def clean_event(event) -> dict:
	"""Check one event against contract version 1 and return the stored values."""
	if not isinstance(event, dict) or event.get("contract") != CONTRACT:
		raise ContractError("contract")
	if event.get("version") != CONTRACT_VERSION:
		raise ContractError("version")
	values = {key: _text(event, key) for key in _REQUIRED}
	try:
		occurred = datetime.fromisoformat(values["occurred_at"])
	except ValueError as error:
		raise ContractError("occurred_at") from error
	if occurred.tzinfo is not None:
		raise ContractError("occurred_at")
	details = event.get("data", {})
	if not isinstance(details, dict):
		raise ContractError("data")
	values.update(occurred_at=occurred.strftime("%Y-%m-%d %H:%M:%S.%f"), data=details, contract_version=CONTRACT_VERSION)
	return values


class CustomerProfiles:
	"""Record, read, merge, split and erase the profiles of one site."""

	def __init__(self, store, contacts, open_modules: Callable[[], set[str]]) -> None:
		self._store = store
		self._contacts = contacts
		self._open_modules = open_modules

	def _root(self, company: str, contact: str) -> str:
		rows = self._store.rows({"company": company, "contact": contact})
		return rows[-1]["profile_contact"] if rows else contact

	def _rows(self, company: str, contact: str) -> list[dict]:
		return self._store.rows({"company": company, "profile_contact": self._root(company, contact)})

	def record(self, event) -> dict:
		values = clean_event(event)
		if values["module"] not in self._open_modules():
			raise ContractError("module")
		company, contact = values["company"], values["contact"]
		event_key = f"{company}:{values['module']}:{values['event_id']}"
		stored = not self._store.exists(event_key)
		if stored:
			self._store.insert({**values, "event_key": event_key, "profile_contact": self._root(company, contact)})
		return {"stored": stored, "profile": self._root(company, contact)}

	def profile(self, company: str, contact: str) -> dict:
		rows = self._rows(company, contact)
		events = [
			{
				"module": row["module"],
				"event_id": row["event_id"],
				"event_type": row["event_type"],
				"occurred_at": str(row["occurred_at"]),
				"contact": row["contact"],
				"data": json.loads(row["data"]) if isinstance(row.get("data"), str) else (row.get("data") or {}),
			}
			for row in rows
		]
		contacts = sorted({row["contact"] for row in rows} or {contact})
		return {"company": company, "profile": self._root(company, contact), "contacts": contacts, "events": events}

	def merge(self, company: str, source: str, target: str) -> dict:
		if source == target or not self._contacts.identifiers(source) & self._contacts.identifiers(target):
			raise NoSharedIdentityError(source)
		moving = self._rows(company, source)
		self._store.move([row["name"] for row in moving], self._root(company, target))
		return self.profile(company, target)

	def split(self, company: str, contact: str) -> dict:
		root = self._root(company, contact)
		rows = self._rows(company, contact)
		others = [row for row in rows if row["contact"] != contact]
		if root == contact and others:
			self._store.move([row["name"] for row in others], min(row["contact"] for row in others))
		else:
			self._store.move([row["name"] for row in rows if row["contact"] == contact], contact)
		return self.profile(company, contact)

	def erase(self, company: str, contact: str) -> dict:
		rows = self._rows(company, contact)
		self._store.delete([row["name"] for row in rows])
		return {"company": company, "erased_events": len(rows), "contacts": sorted({row["contact"] for row in rows})}


def _open_modules() -> set[str]:
	return {f"{entry.app}.{entry.name}" for entry in Registry.current().catalog()}


class ProfilesModule(Module):
	"""SDK module `customer_profiles.profiles`. Each action checks company and Contact permission."""

	actions = ("record_event", "customer_profile", "merge_profiles", "split_profile", "erase_profile")

	def __init__(self, service: CustomerProfiles | None = None, access: CompanyAccess | None = None) -> None:
		import frappe

		self._frappe = frappe
		self._service = service or CustomerProfiles(FrappeEventStore(frappe), FrappeContacts(frappe), _open_modules)
		self._access = access or CompanyAccess(frappe)

	def permitted(self, action: str) -> bool:
		return getattr(self._frappe.session, "user", "Guest") not in ("", "Guest")

	def _run(self, work: Callable[[], dict]) -> dict:
		try:
			return work()
		except ContractError as error:
			message = self._frappe._("The event contract is not valid: {0}").format(error)
			self._frappe.throw(message, self._frappe.ValidationError)
		except NoSharedIdentityError:
			message = self._frappe._("The contacts share no email address or phone number.")
			self._frappe.throw(message, self._frappe.ValidationError)

	def record_event(self, event) -> dict:
		if isinstance(event, dict) and isinstance(event.get("company"), str) and isinstance(event.get("contact"), str):
			self._access.require(event["company"].strip(), event["contact"].strip(), "read")
		return self._run(lambda: self._service.record(event))

	def customer_profile(self, company: str, contact: str) -> dict:
		self._access.require(company, contact, "read")
		return self._service.profile(company, contact)

	def merge_profiles(self, company: str, source: str, target: str) -> dict:
		self._access.require(company, source, "write")
		self._access.require(company, target, "write")
		return self._run(lambda: self._service.merge(company, source, target))

	def split_profile(self, company: str, contact: str) -> dict:
		self._access.require(company, contact, "write")
		return self._service.split(company, contact)

	def erase_profile(self, company: str, contact: str) -> dict:
		self._access.require(company, contact, "delete")
		return self._service.erase(company, contact)
