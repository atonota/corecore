# SPDX-License-Identifier: MIT
"""Hand-started bench commands of platform_core. Frappe loads the `commands` list.

No scheduled job runs these commands. Each one has an HTTP endpoint too.
"""

import click
import frappe
from frappe.commands import get_site, pass_context


@click.command("export-organization-memberships")
@click.option("--path", required=True, help="File to write. It is written with mode 0600.")
@pass_context
def export_organization_memberships(context, path):
	"""Write the active organisation memberships for `atonota-login compare-memberships` (CC-P183).

	The same list comes from `platform_core.identity.enterprise_sync.active_memberships`. The command
	only reads the site. It writes no record and does not reach Keycloak.
	"""
	from platform_core.identity import enterprise_sync

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		count = enterprise_sync.export_memberships(path)
	finally:
		frappe.destroy()
	click.echo(f"{count} active memberships were written.")


@click.command("import-work-calendar")
@click.option("--country", required=True, help="Country record name, for example Türkiye.")
@click.option("--year", required=True, type=int, help="Calendar year, for example 2027.")
@pass_context
def import_work_calendar(context, country, year):
	"""Import one work calendar from the site's holiday source (CC-P261).

	The HTTP endpoint `platform_core.api.work_calendar.import_work_calendar` does the same import.
	"""
	from platform_core.sdk import work_calendar

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		frappe.set_user("Administrator")
		summary = work_calendar.import_calendar(country, year)
		frappe.db.commit()
	finally:
		frappe.destroy()
	click.echo(f"{summary['name']}: {summary['holidays']} holidays, {summary['working_day_exceptions']} make-up working days.")


commands = [export_organization_memberships, import_work_calendar]
