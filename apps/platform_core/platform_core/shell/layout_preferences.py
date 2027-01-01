# SPDX-License-Identifier: MIT
"""CC-P750: the precedence of one user's form layout over the tenant's layout. No Frappe needed.

Three layers decide the order and the hidden flag of a form field, from the lowest:

1. The product default: the DocType of the application.
2. The tenant layout: Frappe applies the site's Property Setters to the DocType itself.
3. The user's own layout: the order and the hidden fields the user saved in Frappe's
   `User Settings` record under `SETTINGS_KEY`. No other store is used.

The server permissions are applied last: only a field in the permitted schema enters the result.
A user cannot show a field the tenant hid, and cannot hide a required field.
A field the user saved but that is gone, or that the user may not read, is never returned. It is
listed as unavailable, so the editor can tell the user. The saved layout itself is never changed:
nothing is deleted silently, and the layout comes back if the field comes back.
A layout saved for another schema version is still applied, and `current` is false.
"""

SETTINGS_KEY = "platform_form_layout"


def _names(saved_names) -> list[str]:
	"""The field names of a saved list, once each, in order. Anything else is ignored."""
	if not isinstance(saved_names, list):
		return []
	return list(dict.fromkeys(name for name in saved_names if isinstance(name, str) and name))


def resolve_layout(fields: list[dict], preference, version: str) -> dict:
	"""Return the user's effective order, hidden fields and unavailable saved fields.

	`fields` is the permitted schema in the tenant's order. `preference` is the saved layout.
	"""
	permitted = [field["fieldname"] for field in fields]
	tenant_hidden = {field["fieldname"] for field in fields if field.get("hidden")}
	required = {field["fieldname"] for field in fields if field.get("reqd")}
	saved = preference if isinstance(preference, dict) else {}
	saved_order = _names(saved.get("order"))
	saved_hidden = _names(saved.get("hidden"))
	if not saved_order and not saved_hidden:
		return {
			"source": "tenant",
			"current": True,
			"order": permitted,
			"hidden": sorted(tenant_hidden),
			"unavailable": [],
		}

	allowed = set(permitted)
	order = [name for name in saved_order if name in allowed]
	# A field the user never placed, such as one an upgrade added, follows its tenant predecessor.
	for index, name in enumerate(permitted):
		if name in order:
			continue
		before = next((order.index(prev) for prev in reversed(permitted[:index]) if prev in order), -1)
		order.insert(before + 1, name)
	hidden = tenant_hidden | {name for name in saved_hidden if name in allowed and name not in required}
	unavailable = [name for name in dict.fromkeys(saved_order + saved_hidden) if name not in allowed]
	return {
		"source": "user",
		"current": saved.get("schema_version") == version,
		"order": order,
		"hidden": sorted(hidden),
		"unavailable": unavailable,
	}
