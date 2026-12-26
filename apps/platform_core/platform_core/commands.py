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


@click.command("count-unnormalized-text")
@click.option("--doctype", default=None, help="Scan only one DocType. Omit to scan all site DocTypes.")
@pass_context
def count_unnormalized_text(context, doctype=None):
	"""Count stored plain-text fields and legacy records outside Unicode NFC (CC-P254).

	The same report comes from `platform_core.api.meta.count_unnormalized_text`. The command only
	reads the site. It changes no record and prints no stored field text.
	"""
	from platform_core.shell import text_normalization

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		report = text_normalization.count_unnormalized_text_report(doctype=doctype)
	finally:
		frappe.destroy()
	click.echo(json.dumps(report, sort_keys=True))


commands = [export_organization_memberships, count_unnormalized_text]
