# SPDX-License-Identifier: MIT
"""PARTY-12 (CC-P600): link a party (Contact) to another application by record reference.

Uses Corecore `record_identity` (`custom_plt_surrogate_id`) with Frappe 16 `Dynamic Link` rows on
`Contact.links` (`frappe/core/doctype/dynamic_link/dynamic_link.json`). Nothing is written to the
other application's table. Uninstalling an application detaches its Contact links without deleting
any Contact, so the party remains resolvable, readable and editable.
"""

from __future__ import annotations

from collections.abc import Mapping

import frappe
from frappe import _

from platform_core import record_identity
from platform_core.record_identity import FIELD
from platform_core.sdk.party_reference import SURROGATE_ID_PATTERN, PartyRecordReference

CONTACT = "Contact"
PARTY_CONTEXT = "platform_core.party"
SDK_CONTEXT = "platform_core.sdk"
CORE_APPS = frozenset({"frappe", "platform_core"})
FORBIDDEN_TARGETS = frozenset({"Contact", "DocType", "Dynamic Link", "User"})


def _clean_key(raw: object) -> str:
	return raw.strip() if isinstance(raw, str) else ""


def _require_signed_in() -> None:
	if getattr(getattr(frappe, "session", None), "user", None) in (None, "", "Guest"):
		frappe.throw(_("Sign in to continue.", context=PARTY_CONTEXT), frappe.PermissionError)


def _closed_apps() -> set[str]:
	conf = getattr(frappe, "conf", None)
	if not hasattr(conf, "get"):
		conf = getattr(getattr(frappe, "local", None), "conf", None)
	closed = conf.get("closed_app_modules") if isinstance(conf, Mapping) else None
	return {app for app in closed if isinstance(app, str)} if isinstance(closed, list) else set()


def _target_open(doctype: str) -> bool:
	if not doctype or len(doctype) > 140 or doctype in FORBIDDEN_TARGETS:
		return False
	if not frappe.db.exists("DocType", doctype):
		return False
	get_meta = getattr(frappe, "get_meta", None)
	if callable(get_meta):
		meta = get_meta(doctype)
		if getattr(meta, "istable", False) or getattr(meta, "issingle", False):
			return False
	get_app = getattr(frappe, "get_doctype_app", None)
	if callable(get_app):
		try:
			app = get_app(doctype)
		except Exception:
			return False
		get_installed = getattr(frappe, "get_installed_apps", None)
		if app in CORE_APPS or app in _closed_apps():
			return False
		if callable(get_installed) and app not in set(get_installed() or ()):
			return False
	return True


def _readable(doctype: str, name: str) -> bool:
	flags = getattr(frappe, "flags", None)
	previous = getattr(flags, "mute_messages", False)
	if flags is not None:
		flags.mute_messages = True
	try:
		return bool(frappe.has_permission(doctype, "read", doc=name))
	except Exception:
		return False
	finally:
		if flags is not None:
			flags.mute_messages = previous


def _surrogate_of(doc) -> str:
	surrogate_id = _clean_key(doc.get(FIELD))
	if not surrogate_id:
		record_identity.fill(CONTACT, str(doc.name))
		surrogate_id = _clean_key(frappe.db.get_value(CONTACT, str(doc.name), FIELD))
		doc.set(FIELD, surrogate_id)
	return surrogate_id


def _resolve_contact(party: object, right: str) -> tuple[object, str]:
	_require_signed_in()
	key = _clean_key(party)
	if not key or len(key) > 140:
		frappe.throw(_("Enter the contact.", context=PARTY_CONTEXT), frappe.ValidationError)
	name = (
		frappe.db.get_value(CONTACT, {FIELD: key}, "name")
		if SURROGATE_ID_PATTERN.fullmatch(key)
		else (key if frappe.db.exists(CONTACT, key) else None)
	)
	if not name or not frappe.has_permission(CONTACT, right, doc=str(name)):
		frappe.throw(_("Not permitted.", context=PARTY_CONTEXT), frappe.PermissionError)
	doc = frappe.get_doc(CONTACT, str(name))
	return doc, _surrogate_of(doc)


def _require_target(link_doctype: object, link_name: object) -> tuple[str, str]:
	dt, ln = _clean_key(link_doctype), _clean_key(link_name)
	if not (
		dt and ln and len(ln) <= 140 and _target_open(dt) and frappe.db.exists(dt, ln) and _readable(dt, ln)
	):
		frappe.throw(
			_("{0}: the linked record could not be found in {1}.", context=SDK_CONTEXT).format(
				"link_name", dt or "-"
			),
			getattr(frappe, "LinkValidationError", frappe.ValidationError),
		)
	return dt, ln


def link_party_reference(party: str, link_doctype: str, link_name: str) -> PartyRecordReference:
	"""Link a Contact (by name or surrogate ID) to an external app record via Dynamic Link."""
	doc, surrogate_id = _resolve_contact(party, "write")
	dt, ln = _require_target(link_doctype, link_name)
	if not any(r.get("link_doctype") == dt and r.get("link_name") == ln for r in (doc.get("links") or [])):
		doc.append("links", {"link_doctype": dt, "link_name": ln})
		doc.save()
	return PartyRecordReference(str(doc.name), surrogate_id, dt, ln)


def party_references(party: str, *, link_doctype: str | None = None) -> tuple[PartyRecordReference, ...]:
	"""Return active, readable Dynamic Link record references of a Contact."""
	doc, surrogate_id = _resolve_contact(party, "read")
	wanted = _clean_key(link_doctype) if link_doctype is not None else None
	if link_doctype is not None and not wanted:
		return ()
	refs, seen = [], set()
	for row in doc.get("links") or []:
		dt, ln = _clean_key(row.get("link_doctype")), _clean_key(row.get("link_name"))
		if (
			dt
			and ln
			and (wanted is None or dt == wanted)
			and (dt, ln) not in seen
			and _target_open(dt)
			and frappe.db.exists(dt, ln)
			and _readable(dt, ln)
		):
			seen.add((dt, ln))
			refs.append(PartyRecordReference(str(doc.name), surrogate_id, dt, ln))
	return tuple(refs)


def parties_for_reference(link_doctype: str, link_name: str) -> tuple[PartyRecordReference, ...]:
	"""Find readable Contacts linked to an external app record, each with its surrogate ID."""
	_require_signed_in()
	dt, ln = _require_target(link_doctype, link_name)
	parents = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": CONTACT, "link_doctype": dt, "link_name": ln},
		pluck="parent",
		order_by="idx asc",
		limit=100,
	)
	found, seen = [], set()
	for contact_name in parents:
		name = _clean_key(contact_name)
		if name and name not in seen and _readable(CONTACT, name):
			seen.add(name)
			doc = frappe.get_doc(CONTACT, name)
			found.append(PartyRecordReference(str(doc.name), _surrogate_of(doc), dt, ln))
	return tuple(found)


def before_app_uninstall(app_name: str) -> None:
	"""Detach Contact Dynamic Link rows of an uninstalled app without deleting any Contact."""
	# list-limit: uninstall detaches every module owned by the removed application.
	modules = frappe.get_all("Module Def", filters={"app_name": app_name}, pluck="name")
	if modules:
		# list-limit: uninstall detaches every DocType owned by the removed application's modules.
		doctypes = frappe.get_all("DocType", filters={"module": ("in", modules)}, pluck="name")
		if doctypes:
			frappe.db.delete("Dynamic Link", {"parenttype": CONTACT, "link_doctype": ("in", doctypes)})
