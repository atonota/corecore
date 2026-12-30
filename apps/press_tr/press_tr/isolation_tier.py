# SPDX-License-Identifier: AGPL-3.0
"""CC-P358 (G-147): the requested isolation tier of each tenant site.

Press keeps one "Site" record per tenant. press_tr adds the ``ptr_requested_isolation_tier`` field
to it. The field records the tier an operator requested; ``deploy/tenant_isolation.py`` checks
whether a tier 2 bench really keeps tenants apart. A blank tier is tier 1. Only an operator sets or
changes the tier. ``docs/tenant-isolation-tiers.md`` lists what each tier shares. Press code is not
modified.
"""

import frappe
from frappe import _

SITE = "Site"
TIER_FIELD = "ptr_requested_isolation_tier"
TIERS = ("1", "2", "3")
DEFAULT_TIER = "1"
OPERATOR_ROLE = "Press Ops Admin"


def normalized(tier) -> str:
	return str(tier or "").strip() or DEFAULT_TIER


def is_operator() -> bool:
	return frappe.session.user == "Administrator" or OPERATOR_ROLE in frappe.get_roles()


def validate_site_tier(doc, method=None) -> None:
	"""Store a blank tier as tier 1, reject unknown tiers and let only an operator change the tier."""
	tier = normalized(getattr(doc, TIER_FIELD, None))
	if tier not in TIERS:
		frappe.throw(_("The isolation tier must be 1, 2 or 3.", context="press_tr"), exc=ValueError)
	# Frappe keeps no earlier copy for a new document, so a new site starts from tier 1.
	before = doc.get_doc_before_save()
	previous = normalized(getattr(before, TIER_FIELD, None)) if before else DEFAULT_TIER
	if tier != previous and not is_operator():
		frappe.throw(
			_("Only an operator can change the requested isolation tier.", context="press_tr"),
			exc=frappe.PermissionError,
		)
	setattr(doc, TIER_FIELD, tier)


def sync_site_fields():
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields({SITE: SITE_FIELDS})


SITE_FIELDS = [
	{
		"fieldname": TIER_FIELD,
		"fieldtype": "Select",
		"label": "Requested Isolation Tier",
		"options": "\n".join(TIERS),
		"default": DEFAULT_TIER,
		"reqd": 1,
		"insert_after": "server",
		"description": "The isolation tier requested for this site. Only an operator changes it. "
		"1: shared bench. 2: own bench, own database user and own encryption key. "
		"3: own server, own network and own secrets. New sites start at tier 1.",
	},
]
