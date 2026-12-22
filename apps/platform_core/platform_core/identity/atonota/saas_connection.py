# SPDX-License-Identifier: MIT
"""Connection record of one SaaS owner in the identity product (decision note 0024, feature 3, AJA-5886).

A SaaS owner is a firm that connects the identity product to its own product. Its record holds the "Panel path"
switch and the client ids of the panels that may use the panel path. The record lives in the identity product
only. A panel keeps no copy in its own settings. It reads the values through `get_saas_connection`.

The switch starts off. The "My account" pages stay open in every state: no setting closes them.
"""

import json

import frappe
from frappe import _

DOCTYPE = "PLT SaaS Connection"


def clean_client_ids(value) -> list[str]:
	"""The panel client id list as trimmed texts in first-seen order. Any other shape is refused."""
	if value is None or value == "":
		return []
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			value = None
	if not isinstance(value, list):
		frappe.throw(_("Allowed panel client ids must be a list of texts.", context="platform_core.identity"))
	result = []
	for item in value:
		if not isinstance(item, str) or not item.strip():
			frappe.throw(
				_("Each allowed panel client id must be a non-empty text.", context="platform_core.identity")
			)
		if item.strip() not in result:
			result.append(item.strip())
	return result


def get_saas_connection(saas_owner: str) -> dict:
	"""The single reader of the connection record of one SaaS owner.

	Returns `saas_owner`, `panel_path_enabled` (bool) and `allowed_panel_client_ids` (list of str).
	A SaaS owner without a record reads as closed: the switch is off and no panel is allowed.
	A stored list in a broken shape raises `frappe.ValidationError`. The caller must then refuse the call.
	"""
	owner = saas_owner.strip() if isinstance(saas_owner, str) else ""
	if not owner:
		frappe.throw(_("SaaS owner is required.", context="platform_core.identity"))
	row = frappe.db.get_value(
		DOCTYPE, owner, ["panel_path_enabled", "allowed_panel_client_ids"], as_dict=True
	)
	if not row:
		return {"saas_owner": owner, "panel_path_enabled": False, "allowed_panel_client_ids": []}
	return {
		"saas_owner": owner,
		"panel_path_enabled": bool(row.panel_path_enabled),
		"allowed_panel_client_ids": clean_client_ids(row.allowed_panel_client_ids),
	}
