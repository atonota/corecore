# SPDX-License-Identifier: MIT
"""Hand-started bench commands of platform_core. Frappe loads the `commands` list.

No scheduled job runs these commands. Each one has an HTTP endpoint too.
"""

import json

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


@click.command("check-data-region")
@pass_context
def check_data_region(context):
	"""List the targets outside the organization's `data_region` (CC-P270).

	The same list comes from `platform_core.data_region.region_mismatches`. The command only reads
	the site settings. It changes no setting and sends nothing to a storage, model or backup target. It
	exits with code 1 when it lists a mismatch.
	"""
	from platform_core import data_region

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		report = data_region.mismatch_report()
	finally:
		frappe.destroy()
	click.echo(json.dumps(report, indent=1, sort_keys=True))
	if report["mismatches"]:
		raise SystemExit(1)


commands = [export_organization_memberships, check_data_region]
