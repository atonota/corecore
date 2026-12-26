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


@click.command("sync-commercial-consents")
@pass_context
def sync_commercial_consents(context):
	"""Pull IYS decisions for one explicitly selected site."""
	from platform_core.commercial_consent import sync_commercial_consents as sync

	frappe.init(site=get_site(context))
	try:
		frappe.connect()
		count = sync()
		frappe.db.commit()
	finally:
		frappe.destroy()
	click.echo(f"Updated {count} consent records.")


commands = [export_organization_memberships, sync_commercial_consents]
