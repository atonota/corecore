# SPDX-License-Identifier: MIT
"""PARTY-01 (CC-P589), PARTY-02 (CC-P590), PARTY-06 (CC-P594), PARTY-07 (CC-P595) and PARTY-10 (CC-P598): counterparties.

- PARTY-01: a person is a Frappe Contact without a login account or a second person table
  (frappe/contacts/doctype/contact/contact.py:54-63).
- PARTY-02: a counterparty organization is stored in the site's corporate provider
  (`CRM Organization`, corporate `Customer` or corporate `Supplier`), never as an ERPNext
  `Company`, a new tenant or an IDPass account. `PLT Party Organization` stores only the missing
  common persistent ID, while the commercial name lives in the provider record.
- PARTY-06: the customer role of a person is one `PLT Party Role` row with a fixed name, so the
  Contact owned by Frappe gets no new field. When ERPNext is open, the Contact also links to one
  individual `Customer` through its Dynamic Link rows.
- PARTY-07: the supplier role of an organization is one `PLT Party Role` row keyed by its
  organization ID. When ERPNext is open, one corporate `Supplier` shares that ID.
- PARTY-08 (CC-P596): each role of a person (customer, supplier) has its own role row and
  Dynamic Link, so ending one role keeps the others and the Contact.
- PARTY-10: possible duplicate people are read from the Contacts the user may see
  (`frappe.get_list`) and compared with the existing `sdk.name_match` keys. Nothing is merged.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping

import frappe
from frappe import _

from platform_core.sdk import PersonName
from platform_core.sdk.homoglyph import invisible_characters, mixed_script_words
from platform_core.sdk.name_match import NameMatchError, site_name_match_key
from platform_core.sdk.organization_party import (
	MAX_COMMERCIAL_NAME_LENGTH,
	ORGANIZATION_ID_PATTERN,
	PROVIDER_DOCTYPES,
	OrganizationParty,
	OrganizationProviderUnavailableError,
	new_organization_id,
)
from platform_core.sdk.party_duplicates import DuplicateCandidate
from platform_core.sdk.party_role import CustomerRole, OrganizationSupplierRole, SupplierRole

NAME_FIELDS = ("salutation", "first_name", "middle_name", "last_name")
PARTY_CONTEXT = "platform_core.party"
REFERENCE_DOCTYPE = "PLT Party Organization"
PROVIDER_SETTING = "party_organization_provider"
PROVIDER_APPS = {"CRM Organization": "crm", "Customer": "erpnext", "Supplier": "erpnext"}
COMMERCIAL_NAME_FIELDS = {
	"CRM Organization": "organization_name",
	"Customer": "customer_name",
	"Supplier": "supplier_name",
}
CORPORATE_TYPE_FIELDS = {"Customer": "customer_type", "Supplier": "supplier_type"}
ROLE_DOCTYPE = "PLT Party Role"
CUSTOMER_ROLE = "Customer"
SUPPLIER_ROLE = "Supplier"
DUPLICATE_FIELDS = ("name", *NAME_FIELDS[1:], "email_id", "mobile_no", "phone")
DUPLICATE_SCAN_LIMIT = 2000
MIN_PHONE_DIGITS = 7


def person_name(doc) -> PersonName:
	"""The SDK name of a Contact. A middle name is a given name, so it follows the first name."""
	given = " ".join(
		part.strip() for part in (doc.get("first_name"), doc.get("middle_name")) if part and part.strip()
	)
	return PersonName(
		first_name=given,
		last_name=(doc.get("last_name") or "").strip(),
		title=(doc.get("salutation") or "").strip(),
	)


def check_contact_name(doc, method=None) -> None:
	"""`validate` of Contact: every name part follows the SDK person name rules."""
	for field in NAME_FIELDS:
		_check_script_and_invisible(doc.get(field) or "", field)


def clean_links(doc, method=None) -> None:
	"""`before_validate` of Contact: drop stored Dynamic Link rows of uninstalled DocTypes."""
	if doc.is_new():
		return
	before = getattr(doc, "get_doc_before_save", lambda: None)()
	stored = {
		(row.get("link_doctype"), row.get("link_name"))
		for row in ((before.get("links") if before else None) or [])
	}
	if not stored:
		return
	rows = list(doc.get("links") or [])
	kept = [
		row
		for row in rows
		if (row.get("link_doctype"), row.get("link_name")) not in stored
		or bool(row.get("link_doctype") and frappe.db.exists("DocType", row.get("link_doctype")))
	]
	if len(kept) != len(rows):
		doc.set("links", kept)


def _check_script_and_invisible(text: str, field: str) -> None:
	if text and invisible_characters(text):
		frappe.throw(
			_("Field {0} contains an invisible character.", context="platform_core.identity").format(field),
			frappe.ValidationError,
		)
	if text and mixed_script_words(text):
		frappe.throw(
			_(
				"Field {0} mixes Latin letters with Cyrillic or Greek letters in one word.",
				context="platform_core.identity",
			).format(field),
			frappe.ValidationError,
		)


def _site_conf() -> Mapping[str, object]:
	site_conf = getattr(frappe, "conf", None)
	if hasattr(site_conf, "get"):
		return site_conf
	local_conf = getattr(getattr(frappe, "local", None), "conf", None)
	return local_conf if hasattr(local_conf, "get") else {}


def _require_signed_in() -> None:
	if getattr(getattr(frappe, "session", None), "user", None) in (None, "", "Guest"):
		frappe.throw(_("Sign in to continue.", context=PARTY_CONTEXT), frappe.PermissionError)


def _require_permission(doctype: str, right: str, doc: str | None = None) -> None:
	allowed = (
		frappe.has_permission(doctype, right)
		if doc is None
		else frappe.has_permission(doctype, right, doc=doc)
	)
	if not allowed:
		frappe.throw(_("Not permitted.", context=PARTY_CONTEXT), frappe.PermissionError)


def _doctype_of(doc) -> str:
	return str(getattr(doc, "doctype", None) or (doc.get("doctype") if hasattr(doc, "get") else "") or "")


def _is_corporate(doc) -> bool:
	doctype = _doctype_of(doc)
	type_field = CORPORATE_TYPE_FIELDS.get(doctype)
	return doctype in COMMERCIAL_NAME_FIELDS and (
		type_field is None or (doc.get(type_field) or "Company") != "Individual"
	)


def _check_organization_field(raw_text: object, field: str) -> str:
	cleaned = raw_text.strip() if isinstance(raw_text, str) else ""
	if not cleaned or len(cleaned) > MAX_COMMERCIAL_NAME_LENGTH:
		frappe.throw(
			_("Enter the commercial name of the organization.", context=PARTY_CONTEXT), frappe.ValidationError
		)
	_check_script_and_invisible(cleaned, field)
	return cleaned


def _reference_table_ready() -> bool:
	db = getattr(frappe, "db", None)
	return bool(db is not None and hasattr(db, "exists") and db.exists("DocType", REFERENCE_DOCTYPE))


def _provider_open(doctype: str) -> bool:
	closed = _site_conf().get("closed_app_modules")
	db = getattr(frappe, "db", None)
	return (
		doctype in COMMERCIAL_NAME_FIELDS
		and not (isinstance(closed, list) and PROVIDER_APPS[doctype] in closed)
		and bool(db is not None and hasattr(db, "exists") and db.exists("DocType", doctype))
	)


def choose_organization_provider(provider_doctype: str | None = None) -> str:
	"""Pick the open corporate counterparty provider for this site without falling back silently."""
	chosen = provider_doctype if provider_doctype is not None else _site_conf().get(PROVIDER_SETTING)
	if chosen is not None:
		if not isinstance(chosen, str) or chosen not in PROVIDER_DOCTYPES:
			frappe.throw(
				_("Only corporate counterparty providers are allowed.", context=PARTY_CONTEXT),
				frappe.ValidationError,
			)
		if not _provider_open(chosen):
			raise OrganizationProviderUnavailableError(chosen, "chosen_provider_unavailable")
		return chosen
	for candidate in PROVIDER_DOCTYPES:
		if _provider_open(candidate):
			return candidate
	raise OrganizationProviderUnavailableError("organization", "no_provider")


def _find_reference(provider_doctype: str, provider_name: str) -> dict | None:
	rows = frappe.get_all(
		REFERENCE_DOCTYPE,
		filters={"provider_doctype": provider_doctype, "provider_name": provider_name},
		fields=["name", "organization_id", "provider_doctype", "provider_name"],
		order_by="creation asc",
		limit=1,
	)
	return rows[0] if rows else None


def _ensure_reference(provider_doctype: str, provider_name: str, organization_id: str | None = None) -> str:
	existing = _find_reference(provider_doctype, provider_name)
	if existing is not None:
		stored_id = str(existing["organization_id"])
		if organization_id is not None and organization_id != stored_id:
			frappe.throw(
				_("The organization ID cannot be changed.", context=PARTY_CONTEXT), frappe.ValidationError
			)
		return stored_id
	chosen_id = organization_id or new_organization_id()
	frappe.get_doc(
		{
			"doctype": REFERENCE_DOCTYPE,
			"name": f"por_{secrets.token_hex(12)}",
			"organization_id": chosen_id,
			"provider_doctype": provider_doctype,
			"provider_name": provider_name,
		}
	).db_insert()
	return chosen_id


def _verify_existing_organization_id(organization_id: str) -> str:
	if not isinstance(organization_id, str) or not ORGANIZATION_ID_PATTERN.fullmatch(organization_id):
		frappe.throw(_("Invalid organization ID.", context=PARTY_CONTEXT), frappe.ValidationError)
	rows = frappe.get_all(
		REFERENCE_DOCTYPE,
		filters={"organization_id": organization_id},
		fields=["provider_doctype", "provider_name"],
		order_by="creation asc",
		limit=10,
	)
	if not rows or not any(
		frappe.has_permission(str(row["provider_doctype"]), "read", doc=str(row["provider_name"]))
		for row in rows
	):
		frappe.throw(_("Not permitted.", context=PARTY_CONTEXT), frappe.PermissionError)
	return organization_id


def validate_organization(doc, method=None) -> None:
	"""`doc_events["*"]["validate"]`: check commercial names and prevent corporate-to-individual drift."""
	doctype = _doctype_of(doc)
	if doctype not in COMMERCIAL_NAME_FIELDS:
		return
	if not _is_corporate(doc):
		if doc.get("name") and _reference_table_ready() and _find_reference(doctype, str(doc.get("name"))):
			frappe.throw(
				_("A mapped organization cannot be changed to an individual.", context=PARTY_CONTEXT),
				frappe.ValidationError,
			)
		return
	field = COMMERCIAL_NAME_FIELDS[doctype]
	cleaned = _check_organization_field(doc.get(field), field)
	if hasattr(doc, "set"):
		doc.set(field, cleaned)


def sync_organization_reference(doc, method=None) -> None:
	"""`doc_events["*"]["on_change"]`: ensure one persistent reference row for a corporate record."""
	doctype = _doctype_of(doc)
	record_name = doc.get("name") if hasattr(doc, "get") else None
	if doctype in COMMERCIAL_NAME_FIELDS and record_name and _is_corporate(doc) and _reference_table_ready():
		_ensure_reference(
			doctype, str(record_name), getattr(getattr(doc, "flags", None), "plt_organization_id", None)
		)


def guard_organization_rename(doc, method=None, old_name="", new_name="", merge=False) -> None:
	"""`doc_events["*"]["before_rename"]`: refuse merging two organizations with different IDs."""
	doctype = _doctype_of(doc)
	if (
		doctype not in COMMERCIAL_NAME_FIELDS
		or not merge
		or not old_name
		or not new_name
		or not _reference_table_ready()
	):
		return
	old_ref, new_ref = _find_reference(doctype, str(old_name)), _find_reference(doctype, str(new_name))
	if old_ref and new_ref and old_ref["organization_id"] != new_ref["organization_id"]:
		frappe.throw(
			_("Two organizations with different IDs cannot be merged.", context=PARTY_CONTEXT),
			frappe.ValidationError,
		)


def rename_organization_reference(doc, method=None, old_name="", new_name="", merge=False) -> None:
	"""`doc_events["*"]["after_rename"]`: keep the organization ID when the provider record is renamed."""
	doctype = _doctype_of(doc)
	if doctype not in COMMERCIAL_NAME_FIELDS or not old_name or not new_name or not _reference_table_ready():
		return
	old_ref = _find_reference(doctype, str(old_name))
	if old_ref is None:
		return
	if merge and _find_reference(doctype, str(new_name)):
		frappe.db.delete(REFERENCE_DOCTYPE, str(old_ref["name"]))
	else:
		frappe.db.set_value(
			REFERENCE_DOCTYPE, str(old_ref["name"]), "provider_name", str(new_name), update_modified=False
		)


def delete_organization_reference(doc, method=None) -> None:
	"""`doc_events["*"]["on_trash"]`: remove the deleted provider record's reference row."""
	doctype = _doctype_of(doc)
	record_name = doc.get("name") if hasattr(doc, "get") else None
	if doctype in COMMERCIAL_NAME_FIELDS and record_name and _reference_table_ready():
		existing = _find_reference(doctype, str(record_name))
		if existing is not None:
			frappe.db.delete(REFERENCE_DOCTYPE, str(existing["name"]))


def record_organization(
	commercial_name: str, *, provider_doctype: str | None = None, organization_id: str | None = None
) -> OrganizationParty:
	"""Record a counterparty organization in the site's corporate provider without opening a tenant."""
	_require_signed_in()
	target_doctype = choose_organization_provider(provider_doctype)
	field = COMMERCIAL_NAME_FIELDS[target_doctype]
	cleaned = _check_organization_field(commercial_name, field)
	linked_id = _verify_existing_organization_id(organization_id) if organization_id is not None else None
	_require_permission(target_doctype, "create")
	fields: dict[str, object] = {"doctype": target_doctype, field: cleaned}
	if target_doctype in CORPORATE_TYPE_FIELDS:
		fields[CORPORATE_TYPE_FIELDS[target_doctype]] = "Company"
	doc = frappe.get_doc(fields)
	if linked_id is not None and hasattr(doc, "flags"):
		doc.flags.plt_organization_id = linked_id
	doc.insert()
	stored_id = _ensure_reference(target_doctype, str(doc.name), linked_id)
	return OrganizationParty(stored_id, cleaned, target_doctype, str(doc.name))


def map_organization(
	provider_doctype: str, provider_name: str, *, organization_id: str | None = None
) -> OrganizationParty:
	"""Map an existing corporate provider record to a persistent common organization ID."""
	_require_signed_in()
	target_doctype = choose_organization_provider(provider_doctype)
	clean_record_name = provider_name.strip() if isinstance(provider_name, str) else ""
	if not clean_record_name:
		frappe.throw(_("Enter the provider record name.", context=PARTY_CONTEXT), frappe.ValidationError)
	existing = _find_reference(target_doctype, clean_record_name)
	read_only = existing is not None and (
		organization_id is None or organization_id == existing["organization_id"]
	)
	_require_permission(target_doctype, "read" if read_only else "write", doc=clean_record_name)
	linked_id = _verify_existing_organization_id(organization_id) if organization_id is not None else None
	doc = frappe.get_doc(target_doctype, clean_record_name)
	if not _is_corporate(doc):
		frappe.throw(
			_("Only corporate counterparty records can be mapped.", context=PARTY_CONTEXT),
			frappe.ValidationError,
		)
	cleaned = _check_organization_field(
		doc.get(COMMERCIAL_NAME_FIELDS[target_doctype]), COMMERCIAL_NAME_FIELDS[target_doctype]
	)
	return OrganizationParty(
		_ensure_reference(target_doctype, str(doc.name), linked_id), cleaned, target_doctype, str(doc.name)
	)


def get_organization(organization_id: str, *, provider_doctype: str | None = None) -> OrganizationParty:
	"""Resolve a counterparty organization on this site by its persistent organization ID."""
	_require_signed_in()
	if not isinstance(organization_id, str) or not ORGANIZATION_ID_PATTERN.fullmatch(organization_id):
		frappe.throw(_("Invalid organization ID.", context=PARTY_CONTEXT), frappe.ValidationError)
	if provider_doctype is not None and provider_doctype not in PROVIDER_DOCTYPES:
		frappe.throw(
			_("Only corporate counterparty providers are allowed.", context=PARTY_CONTEXT),
			frappe.ValidationError,
		)
	filters = {
		"organization_id": organization_id,
		**({"provider_doctype": provider_doctype} if provider_doctype else {}),
	}
	rows = frappe.get_all(
		REFERENCE_DOCTYPE,
		filters=filters,
		fields=["provider_doctype", "provider_name"],
		order_by="creation asc",
		limit=10,
	)
	if not rows:
		raise LookupError(organization_id)
	open_rows = [row for row in rows if _provider_open(str(row["provider_doctype"]))]
	if not open_rows:
		raise OrganizationProviderUnavailableError(provider_doctype or "organization", "no_provider")
	chosen = next(
		(
			row
			for row in open_rows
			if frappe.has_permission(str(row["provider_doctype"]), "read", doc=str(row["provider_name"]))
		),
		None,
	)
	if chosen is None:
		frappe.throw(_("Not permitted.", context=PARTY_CONTEXT), frappe.PermissionError)
	target_doctype = str(chosen["provider_doctype"])
	doc = frappe.get_doc(target_doctype, str(chosen["provider_name"]))
	return OrganizationParty(
		organization_id,
		str(doc.get(COMMERCIAL_NAME_FIELDS[target_doctype]) or "").strip(),
		target_doctype,
		str(doc.name),
	)


def organization_party(doc) -> OrganizationParty:
	"""Read a saved corporate provider document and its persistent common ID into OrganizationParty."""
	_require_signed_in()
	doctype = _doctype_of(doc)
	if doctype not in COMMERCIAL_NAME_FIELDS:
		frappe.throw(
			_("Only corporate counterparty providers are allowed.", context=PARTY_CONTEXT),
			frappe.ValidationError,
		)
	if not _is_corporate(doc):
		frappe.throw(
			_("Only corporate counterparty records can be mapped.", context=PARTY_CONTEXT),
			frappe.ValidationError,
		)
	record_name = str(doc.get("name") or "").strip()
	if not record_name:
		frappe.throw(_("Enter the provider record name.", context=PARTY_CONTEXT), frappe.ValidationError)
	_require_permission(doctype, "read", doc=record_name)
	existing = _find_reference(doctype, record_name)
	if existing is None:
		raise LookupError(record_name)
	cleaned = _check_organization_field(
		doc.get(COMMERCIAL_NAME_FIELDS[doctype]), COMMERCIAL_NAME_FIELDS[doctype]
	)
	return OrganizationParty(str(existing["organization_id"]), cleaned, doctype, record_name)


def role_record_name(contact: str, role: str) -> str:
	"""Fixed name of the role row, so a second grant finds the first one and adds no copy."""
	return "prl_" + hashlib.sha256(f"{role}\n{contact}".encode()).hexdigest()[:24]


def _role_contact(contact: str):
	_require_signed_in()
	name = contact.strip() if isinstance(contact, str) else ""
	if not name:
		frappe.throw(_("Enter the contact.", context=PARTY_CONTEXT), frappe.ValidationError)
	_require_permission("Contact", "write", doc=name)
	return name, frappe.get_doc("Contact", name)


def _grant_role(contact: str, role: str) -> tuple[str, str | None]:
	"""Give a Contact one role. A Contact that has it keeps its one role row and provider record."""
	name, doc = _role_contact(contact)
	provider = None
	if _provider_open(role):
		provider = next(
			(
				str(link.get("link_name"))
				for link in doc.get("links") or []
				if link.get("link_doctype") == role and link.get("link_name")
			),
			None,
		)
		if provider is None:
			_require_permission(role, "create")
			created = frappe.get_doc(
				{
					"doctype": role,
					COMMERCIAL_NAME_FIELDS[role]: person_name(doc).display_name() or name,
					CORPORATE_TYPE_FIELDS[role]: "Individual",
				}
			)
			created.insert()
			provider = str(created.name)
			doc.append("links", {"link_doctype": role, "link_name": provider})
			doc.save()
	role_name = role_record_name(name, role)
	if not frappe.db.exists(ROLE_DOCTYPE, role_name):
		frappe.get_doc(
			{"doctype": ROLE_DOCTYPE, "name": role_name, "contact": name, "role": role}
		).db_insert()
	return name, provider


def mark_as_customer(contact: str) -> CustomerRole:
	"""Give a Contact the customer role. A Contact that has it keeps its one role and Customer."""
	name, customer = _grant_role(contact, CUSTOMER_ROLE)
	return CustomerRole(name, CUSTOMER_ROLE if customer else None, customer)


def mark_as_supplier(contact: str) -> SupplierRole:
	"""Give a Contact the supplier role next to its other roles. A second call adds no copy."""
	name, supplier = _grant_role(contact, SUPPLIER_ROLE)
	return SupplierRole(name, SUPPLIER_ROLE if supplier else None, supplier)


def remove_customer_role(contact: str) -> None:
	"""End the customer role of a Contact. Its other roles, the Contact and the Customer stay."""
	name, doc = _role_contact(contact)
	links = doc.get("links") or []
	kept = [link for link in links if link.get("link_doctype") != CUSTOMER_ROLE]
	if len(kept) != len(links):
		doc.set("links", kept)
		doc.save()
	role_name = role_record_name(name, CUSTOMER_ROLE)
	if frappe.db.exists(ROLE_DOCTYPE, role_name):
		frappe.db.delete(ROLE_DOCTYPE, {"name": role_name})


def _writable_organization(organization_id: str) -> list[dict]:
	"""Open provider rows of the organization, once the user may write one of its records."""
	_require_signed_in()
	if not isinstance(organization_id, str) or not ORGANIZATION_ID_PATTERN.fullmatch(organization_id):
		frappe.throw(_("Invalid organization ID.", context=PARTY_CONTEXT), frappe.ValidationError)
	rows = frappe.get_all(
		REFERENCE_DOCTYPE,
		filters={"organization_id": organization_id},
		fields=["provider_doctype", "provider_name"],
		order_by="creation asc",
		limit=10,
	)
	if not rows:
		raise LookupError(organization_id)
	open_rows = [row for row in rows if _provider_open(str(row["provider_doctype"]))]
	if not open_rows:
		raise OrganizationProviderUnavailableError("organization", "no_provider")
	if not any(
		frappe.has_permission(str(row["provider_doctype"]), "write", doc=str(row["provider_name"]))
		for row in open_rows
	):
		frappe.throw(_("Not permitted.", context=PARTY_CONTEXT), frappe.PermissionError)
	return open_rows


def _organization_supplier_key(organization_id: str) -> str:
	"""Keep an organization's role separate from a Contact with the same spelling."""
	return "org_" + role_record_name(organization_id, SUPPLIER_ROLE)


def mark_organization_as_supplier(organization_id: str) -> OrganizationSupplierRole:
	"""Give an organization the supplier role. It keeps its one role row and its one Supplier."""
	rows = _writable_organization(organization_id)
	supplier = next((str(row["provider_name"]) for row in rows if row["provider_doctype"] == "Supplier"), None)
	if supplier is None and _provider_open("Supplier"):
		_require_permission("Supplier", "create")
		source = frappe.get_doc(str(rows[0]["provider_doctype"]), str(rows[0]["provider_name"]))
		created = frappe.get_doc(
			{
				"doctype": "Supplier",
				"supplier_name": source.get(COMMERCIAL_NAME_FIELDS[_doctype_of(source)]),
				"supplier_type": "Company",
			}
		)
		created.flags.plt_organization_id = organization_id
		created.insert()
		supplier = str(created.name)
		_ensure_reference("Supplier", supplier, organization_id)
	role_name = _organization_supplier_key(organization_id)
	if not frappe.db.exists(ROLE_DOCTYPE, role_name):
		frappe.get_doc(
			{
				"doctype": ROLE_DOCTYPE,
				"name": role_name,
				"organization_id": organization_id,
				"role": SUPPLIER_ROLE,
			}
		).db_insert()
	return OrganizationSupplierRole(organization_id, "Supplier" if supplier else None, supplier)


def remove_supplier_role(organization_id: str) -> None:
	"""Remove the supplier role row. The Supplier and its accounting history stay untouched."""
	_writable_organization(organization_id)
	role_name = _organization_supplier_key(organization_id)
	if frappe.db.exists(ROLE_DOCTYPE, role_name):
		frappe.db.delete(ROLE_DOCTYPE, role_name)


def _match_traits(matcher, row) -> dict[str, str]:
	"""Comparable traits of a Contact row. A name the site cannot transliterate keeps its contacts."""
	traits: dict[str, str] = {}
	full_name = person_name(row).display_name()
	try:
		traits["same_name"] = matcher.key(full_name)
		traits["similar_sound"] = matcher.phonetic_key(full_name)
	except NameMatchError:
		pass
	traits["same_email"] = str(row.get("email_id") or "").strip().lower()
	for field in ("mobile_no", "phone"):
		digits = "".join(char for char in str(row.get(field) or "") if char.isdigit())
		if len(digits) >= MIN_PHONE_DIGITS:
			traits.setdefault("same_phone", digits[-10:])
	return {reason: trait for reason, trait in traits.items() if trait}


def find_possible_duplicates(contact: str) -> tuple[DuplicateCandidate, ...]:
	"""List permitted Contacts that may be the same person, with reasons. Nothing is merged."""
	_require_signed_in()
	name = contact.strip() if isinstance(contact, str) else ""
	if not name:
		frappe.throw(_("Enter the contact.", context=PARTY_CONTEXT), frappe.ValidationError)
	_require_permission("Contact", "read", doc=name)
	matcher = site_name_match_key()
	wanted = _match_traits(matcher, frappe.get_doc("Contact", name))
	rows = frappe.get_list(
		"Contact", fields=list(DUPLICATE_FIELDS), limit_page_length=DUPLICATE_SCAN_LIMIT, order_by="name asc"
	)
	candidates = []
	for row in rows:
		if str(row.get("name")) == name:
			continue
		traits = _match_traits(matcher, row)
		reasons = tuple(reason for reason, trait in wanted.items() if traits.get(reason) == trait)
		if reasons:
			candidates.append(DuplicateCandidate(str(row["name"]), reasons))
	return tuple(sorted(candidates, key=lambda candidate: -len(candidate.reasons)))
