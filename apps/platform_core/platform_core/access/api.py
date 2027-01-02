"""Public functions of the access rule engine.

Other modules of `platform_core` may import this module and nothing else from the engine
(`dev/modul-sinirlari.json`). The AI layer calls `report_guard` before it runs a report.
"""

from platform_core.access import (
	assistant_core_records,
	customization,
	files,
	link_search,
	panel_reports,
	raven_access,
	reports,
	tenant_customizations,
	term_overrides,
	workspace_layout,
)

# CC-P400: the record rule of the read-only Assistant Core gate, for its site binding in the AI layer.
ASSISTANT_CORE_APP = assistant_core_records.FAC_APP
ASSISTANT_CORE_RUN_FLAG = assistant_core_records.GATE_RUN_FLAG
assistant_core_doctypes = assistant_core_records.assistant_core_doctypes
assistant_core_record_closed = assistant_core_records.record_closed

# CC-P398: the Raven rules the conductor's Raven channel in the AI layer reads.
is_raven_doctype = raven_access.is_raven_doctype
raven_membership_closed = raven_access.membership_closed
raven_model_calls_on = raven_access.model_calls_on


def report_guard(report_name: str, user: str | None = None) -> None:
	"""Raise `frappe.PermissionError` when the report may not run for the user.

	`user` defaults to the session user. The same check runs again inside the Report document
	when the report executes, so calling this is an early answer, not the only protection.
	"""
	reports.guard(report_name, user)


def panel_report_runner() -> panel_reports.PanelReportRunner:
	"""The panel's report runner (CC-P246). `check` refuses a report the user may not run.

	`narrow` keeps only the rows of the user's own companies.
	"""
	return panel_reports.runner()


def panel_report_companies(user: str, columns: list) -> list[str] | None:
	"""The companies whose rows `narrow` keeps for the user. None: the rows are not limited by company."""
	if user == "Administrator" or panel_reports.CompanyScope.company_column(columns) is None:
		return None
	return list(dict.fromkeys(panel_reports.user_companies(user)))


def user_report_companies(user: str) -> list[str] | None:
	"""The companies assigned to the user for reports, or None for Administrator."""
	if user == "Administrator":
		return None
	return list(dict.fromkeys(panel_reports.user_companies(user)))


def report_company_bound(doctype: str | None) -> bool:
	"""Whether `doctype` belongs to a Company (`panel_reports.company_bound`)."""
	return panel_reports.company_bound(doctype)


def narrow_report_companies(columns: list, rows: list, companies: set[str] | list[str]) -> list:
	"""Keep only the rows of `companies` when `columns` shows a company."""
	return panel_reports.CompanyScope(companies).rows(columns, rows)


def execute_panel_report(report_name: str, filters: dict) -> dict:
	"""Run a report through Frappe after `panel_report_runner().check` allowed it."""
	return panel_reports.execute_report(report_name, filters)


def link_search_guard(doctype: str, query: str | None = None) -> None:
	"""Raise `frappe.PermissionError` for a custom search function on a governed document type."""
	link_search.guard(doctype, query)


def search_link(doctype: str, txt: str, query: str | None = None, **kwargs) -> list:
	"""Link search for Python callers. It follows the same rule as the HTTP endpoint."""
	return link_search.search_link(doctype, txt, query, **kwargs)


def list_field_properties(doctype: str) -> dict:
	"""The label and hidden records of a type (G-97). The engine checks the caller."""
	return customization.list_field_properties(doctype)


def set_field_property(doctype: str, fieldname: str, prop: str, property_value: object = None) -> dict:
	"""Adds or changes the label or the hidden flag of a field. The engine checks the caller."""
	return customization.set_field_property(doctype, fieldname, prop, property_value)


def remove_field_property(doctype: str, fieldname: str, prop: str) -> dict:
	"""Deletes the label or hidden record of a field. The engine checks the caller."""
	return customization.remove_field_property(doctype, fieldname, prop)


def list_workspaces() -> dict:
	"""The shared workspaces with their hidden flag and order. The engine checks the caller."""
	return workspace_layout.list_workspaces()


def set_workspace_layout(workspace: str, hidden: object = None, sequence_id: object = None) -> dict:
	"""Hides or shows a standard shared workspace and sets its order. The engine checks the caller."""
	return workspace_layout.set_workspace_layout(workspace, hidden, sequence_id)


def reset_workspace_layout(workspace: str) -> dict:
	"""The workspace shows the values of the application again. The engine checks the caller."""
	return workspace_layout.reset_workspace_layout(workspace)


def list_term_overrides(language: str | None = None) -> dict:
	"""The tenant's own terms of one language (CC-P304). The engine checks the caller."""
	return term_overrides.list_term_overrides(language)


def set_term_override(
	source_text: object, translated_text: object, language: object = None, context: object = None
) -> dict:
	"""Adds or changes the tenant's text of one source text. The engine checks the caller."""
	return term_overrides.set_term_override(source_text, translated_text, language, context)


def remove_term_override(source_text: object, language: object = None, context: object = None) -> dict:
	"""Deletes the tenant's text of one source text. The engine checks the caller."""
	return term_overrides.remove_term_override(source_text, language, context)


def resumable_upload_service() -> files.ResumableUploadService:
	"""Return a `ResumableUploadService` wired to the active Frappe site adapters (CC-195)."""
	return files.default_resumable_upload_service()


def export_tenant_customizations(doctype: str | None = None) -> dict:
	"""Export the tenant's own Custom Fields and unlocked Property Setters (G-153)."""
	return tenant_customizations.export_customizations(doctype)


def import_tenant_customizations(export_file: object) -> dict:
	"""Import a tenant customization export through the G-97 and G-153 guards."""
	return tenant_customizations.import_customizations(export_file)


def check_customization_upgrade() -> dict:
	"""Inspect whether incoming application upgrades preserve this site's customizations (CC-P719)."""
	return tenant_customizations.check_upgrade_compatibility()
