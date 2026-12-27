# SPDX-License-Identifier: AGPL-3.0
"""CC-P358 (G-147): the isolation tier of each tenant site.

Press keeps one "Site" record per tenant. press_tr adds the ``ptr_isolation_tier`` field to it.
A blank tier is tier 1. ``deploy/tenant_isolation.py`` provisions and checks the tiers, and
``docs/tenant-isolation-tiers.md`` lists what each tier shares. Press code is not modified.
"""

import frappe
from frappe import _

SITE = "Site"
TIER_FIELD = "ptr_isolation_tier"
TIERS = ("1", "2", "3")
DEFAULT_TIER = "1"


def validate_site_tier(doc, method=None) -> None:
	"""Store a blank tier as tier 1 and reject any tier other than 1, 2 or 3."""
	tier = str(getattr(doc, TIER_FIELD, None) or "").strip() or DEFAULT_TIER
	if tier not in TIERS:
		frappe.throw(_("The isolation tier must be 1, 2 or 3.", context="press_tr"), exc=ValueError)
	setattr(doc, TIER_FIELD, tier)


def sync_site_fields():
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields({SITE: SITE_FIELDS})


SITE_FIELDS = [
	{
		"fieldname": TIER_FIELD,
		"fieldtype": "Select",
		"label": "Isolation Tier",
		"options": "\n".join(TIERS),
		"default": DEFAULT_TIER,
		"reqd": 1,
		"insert_after": "server",
		"description": "1: shared bench. 2: own bench, own database user and own encryption key. "
		"3: own server, own network and own secrets. New sites start at tier 1.",
	},
]
