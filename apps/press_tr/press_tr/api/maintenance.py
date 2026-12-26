import frappe
from frappe.sessions import get_expired_threshold
from frappe.utils import get_datetime

from press_tr import plans


@frappe.whitelist(methods=["POST"])
def cleanup_expired_sessions() -> dict[str, int]:
	frappe.only_for("System Manager")
	threshold = get_datetime(get_expired_threshold())
	removed = 0
	page_size = 100
	filters = {}
	while names := frappe.get_all(
		"PTR Keycloak Session", filters=filters, pluck="name", order_by="name asc", limit=page_size
	):
		for name in names:
			try:
				record = frappe.get_doc("PTR Keycloak Session", name, for_update=True)
			except frappe.DoesNotExistError:
				continue
			sid = record.get_password("press_sid")
			last_update = frappe.db.get_value(
				"Sessions", {"sid": sid}, "lastupdate", for_update=True, order_by=None
			)
			if not last_update or get_datetime(last_update) < threshold:
				# ignore-permissions: System Manager maintenance deletes expired internal PTR Keycloak Session mappings that grant no DocType permissions.
				record.delete(ignore_permissions=True)
				removed += 1
		if len(names) < page_size:
			break
		filters = {"name": [">", names[-1]]}
	return {"removed": removed}


@frappe.whitelist(methods=["POST"])
def suspend_expired_trials() -> dict:
	"""Suspend each active site whose trial ended (CC-P221). An operator starts this by hand."""
	frappe.only_for(plans.OPERATOR_ROLE)
	sites = plans.suspend_expired_trials()
	return {"suspended": len(sites), "sites": sites}
