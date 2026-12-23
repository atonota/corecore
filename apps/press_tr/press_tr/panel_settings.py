"""Apply G-4 through the site console or HTTP, with normal document validation."""

import json
from pathlib import Path

import frappe

TEMPLATE = Path(__file__).with_suffix(".json")
INTEGER_FIELDS = {"enable_site_pooling", "tls_renewal_queue_size"}


def apply(private_settings_path: str | Path | None = None) -> bool:
	"""Save only when managed settings differ. The caller handles the transaction."""
	template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
	desired = {field: setting_value for field, setting_value in template.items() if setting_value is not None}
	if private_settings_path is not None:
		private_values = json.loads(Path(private_settings_path).read_text(encoding="utf-8"))
		placeholders = template.keys() - desired.keys()
		if not isinstance(private_values, dict) or private_values.keys() - placeholders:
			raise ValueError("Only G-4 placeholder fields may be set in the private file.")
		for field, setting_value in private_values.items():
			if setting_value is None:
				continue
			expected_type = int if field in INTEGER_FIELDS else str
			if type(setting_value) is not expected_type:
				raise ValueError(f"Invalid value type for {field}.")
			if field == "enable_site_pooling" and setting_value not in (0, 1):
				raise ValueError("Site pooling must be 0 or 1.")
			if field == "docker_registry_password" and not setting_value.strip("*"):
				raise ValueError("The registry password must not be empty or masked.")
			desired[field] = setting_value

	settings = frappe.get_single("Press Settings")
	changes = {}
	for field, setting_value in desired.items():
		if field == "docker_registry_password":
			current_value = settings.get_password(field, raise_exception=False)
		else:
			current_value = settings.get(field)
		if current_value != setting_value:
			changes[field] = setting_value
	if not changes:
		return False

	for field, setting_value in changes.items():
		settings.set(field, setting_value)
	settings.save()
	return True


@frappe.whitelist(methods=["POST"])
def apply_panel_settings() -> dict[str, bool]:
	"""Apply managed settings from the server's configuration."""
	frappe.only_for("System Manager")
	if not frappe.has_permission("Press Settings", "write"):
		frappe.throw(
			frappe._("You do not have permission to write panel settings.", context="press_tr"),
			frappe.PermissionError,
		)
	return {"changed": apply(frappe.conf.get("panel_settings_path"))}
