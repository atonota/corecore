# SPDX-License-Identifier: MIT
"""SU-12: a fingerprint of the eight Suite products for the upgrade rollback drill.

deploy/suite_rollback_drill.py reads it on a trial site before a Suite upgrade, and again on a
separate copy restored from the backup with the previous image. A product is a Suite module
(suite/modules.txt at Suite commit 66a0209221d1eaee26042cdaadda8d26ff3a6f1a). The fingerprint
holds the record count of each DocType, a digest of its link values, and a digest of the role
permissions, shares and user permissions on those DocTypes. It reads through frappe.get_all,
writes nothing and imports no Suite file. Only a System Manager may read it.
"""

from __future__ import annotations

import hashlib
import json

SUITE_PRODUCTS = ("Drive", "Writer", "Sheets", "Slides", "Draw", "Meet", "Mail", "Calendar")
ALLOWED_ROLE = "System Manager"
ROLE_FIELDS = ["parent", "role", "permlevel", "if_owner", "read", "write", "create", "delete", "submit", "share"]
# Each source: DocType, the field that names the product DocType, the fields compared.
PERMISSION_SOURCES = (
	("DocPerm", "parent", ROLE_FIELDS),
	("Custom DocPerm", "parent", ROLE_FIELDS),
	("DocShare", "share_doctype", ["share_doctype", "share_name", "user", "everyone", "read", "write", "share"]),
	("User Permission", "allow", ["user", "allow", "for_value", "applicable_for", "apply_to_all_doctypes"]),
)


def digest(rows: list[dict]) -> dict:
	"""Row count and an order-free SHA-256 of the rows; record values never leave the site."""
	lines = sorted(json.dumps(row, sort_keys=True, default=str) for row in rows)
	return {"rows": len(lines), "sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest()}


def link_rows(frappe, doctype: str) -> list[dict]:
	meta = frappe.get_meta(doctype)
	fields = [field.fieldname for field in meta.get_link_fields()]
	for field in meta.get_dynamic_link_fields():
		fields += [field.fieldname, field.options]
	if not fields:
		return []
	# list-limit: the drill compares every link on an isolated trial copy; a limit would hide a lost row.
	rows = frappe.get_all(doctype, fields=["name", *dict.fromkeys(fields)], order_by="name")
	return [{"doctype": doctype, **row} for row in rows]


def product_fingerprint(frappe, product: str) -> dict:
	# list-limit: a Suite module has a fixed, small set of DocTypes.
	doctypes = frappe.get_all(
		"DocType", filters={"module": product, "issingle": 0, "is_virtual": 0}, pluck="name", order_by="name"
	)
	permissions = []
	for source, field, fields in PERMISSION_SOURCES:
		if doctypes:
			# list-limit: every permission row of the trial copy is compared; a limit would hide a lost one.
			permissions += [{"source": source, **row} for row in frappe.get_all(
				source, filters={field: ["in", doctypes]}, fields=fields)]
	return {
		"objects": {doctype: frappe.db.count(doctype) for doctype in doctypes},
		"links": digest([row for doctype in doctypes for row in link_rows(frappe, doctype)]),
		"permissions": digest(permissions),
	}


def product_snapshot() -> dict:
	"""Fingerprint of each Suite product, run by `bench execute` in the rollback drill."""
	import frappe

	frappe.only_for(ALLOWED_ROLE)
	return {product: product_fingerprint(frappe, product) for product in SUITE_PRODUCTS}
