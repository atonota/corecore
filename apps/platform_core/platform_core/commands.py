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


@click.command("recalculate-wall-clock-events")
@click.option(
	"--apply", is_flag=True, default=False, help="Write the new UTC instants. Without it, only list them."
)
@pass_context
def recalculate_wall_clock_events(context, apply):
	"""Calculate future wall-time events again under the server TZDB (CC-P260).

	The HTTP form is `platform_core.api.wall_clock.recalculate_wall_clock_events`. Without `--apply` the
	command lists the events whose UTC instant would change and writes nothing.
	"""
	from platform_core import wall_clock_events

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		report = wall_clock_events.recalculate_site_events(apply)
		if apply:
			frappe.db.commit()
	finally:
		frappe.destroy()
	click.echo(f"TZDB {report['tzdb_version'] or 'unknown'}, {report['mode']} mode.")
	for change in report["changes"]:
		click.echo(
			f"{change['event']}: {change['wall_time']} {change['time_zone']}"
			f" {change['previous_at']} -> {change['at']}"
		)
	for skipped in report["skipped"]:
		click.echo(f"{skipped['event']}: skipped. {skipped['reason']}")
	click.echo(f"{len(report['changes'])} events change. {report['written']} were written.")


commands = [export_organization_memberships, recalculate_wall_clock_events]
