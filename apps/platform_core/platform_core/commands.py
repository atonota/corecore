# SPDX-License-Identifier: MIT
"""Hand-started bench commands of platform_core. Frappe loads the `commands` list.

No scheduled job runs these commands.
"""

import json

import click
import frappe
from frappe.commands import get_site, pass_context
from frappe.utils.synchronization import filelock

from platform_core.command_output import CommandOutput

COMMAND_OUTPUT = CommandOutput()


@COMMAND_OUTPUT.bind_command
@click.command("export-organization-memberships")
@click.option("--path", required=True, help="File to write. It is written with mode 0600.")
@pass_context
@COMMAND_OUTPUT.wrap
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
	COMMAND_OUTPUT.write_line(f"{count} active memberships were written.")


def _read_exported_events_file(events_path: str) -> list[dict]:
	raw_text = COMMAND_OUTPUT.read_file(events_path).strip()
	if not raw_text:
		return []
	if raw_text.startswith("["):
		parsed = json.loads(raw_text)
		if not isinstance(parsed, list):
			raise click.ClickException("events file must contain a JSON list or JSON Lines.")
		return parsed
	return [json.loads(line) for line in raw_text.splitlines() if line.strip()]


@COMMAND_OUTPUT.bind_command
@click.command("deliver-audit-events")
@pass_context
@COMMAND_OUTPUT.wrap
def deliver_audit_events(context):
	"""Deliver a bounded batch of chained audit history records by hand (CC-P227)."""
	from platform_core.access import audit_delivery
	from platform_core.net import safe_fetch

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		with filelock("audit_delivery"):
			summary = audit_delivery.AuditDelivery(frappe, safe_fetch).deliver()
	finally:
		frappe.destroy()
	COMMAND_OUTPUT.write_json(summary)
	if summary.get("failed"):
		raise click.ClickException("Audit event delivery failed.")


@COMMAND_OUTPUT.bind_command
@click.command("verify-audit-chain")
@click.option(
	"--events-path",
	default=None,
	help="Optional JSON or JSONL file of exported audit events to verify.",
)
@pass_context
@COMMAND_OUTPUT.wrap
def verify_audit_chain(context, events_path=None):
	"""Verify the SHA-256 hash chain of exported audit records by hand (CC-P227)."""
	from platform_core.access import audit_delivery

	supplied_events = _read_exported_events_file(events_path) if events_path else None
	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		with filelock("audit_delivery"):
			report = audit_delivery.AuditDelivery(frappe).verify(supplied_events)
	finally:
		frappe.destroy()
	COMMAND_OUTPUT.write_json(report)
	if not report.get("valid"):
		raise click.ClickException("Audit chain verification failed.")


@COMMAND_OUTPUT.bind_command
@click.command("sync-commercial-consents")
@pass_context
@COMMAND_OUTPUT.wrap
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
	COMMAND_OUTPUT.write_line(f"Updated {count} consent records.")


@COMMAND_OUTPUT.bind_command
@click.command("count-unnormalized-text")
@click.option("--doctype", default=None, help="Scan only one DocType. Omit to scan all site DocTypes.")
@pass_context
@COMMAND_OUTPUT.wrap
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
	COMMAND_OUTPUT.write_json(report)


@COMMAND_OUTPUT.bind_command
@click.command("import-work-calendar")
@click.option("--country", required=True, help="Country record name, for example Türkiye.")
@click.option("--year", required=True, type=int, help="Calendar year, for example 2027.")
@pass_context
@COMMAND_OUTPUT.wrap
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
	COMMAND_OUTPUT.write_line(
		f"{summary['name']}: {summary['holidays']} holidays, "
		f"{summary['working_day_exceptions']} make-up working days."
	)


@click.command("report-duplicate-memberships")
@pass_context
def report_duplicate_memberships(context):
	"""List duplicate active memberships on the selected site without changing them."""
	from platform_core.identity.membership_uniqueness import duplicate_memberships

	frappe.init(site=get_site(context))
	try:
		frappe.connect()
		click.echo(json.dumps(duplicate_memberships(), ensure_ascii=False))
	finally:
		frappe.destroy()


@COMMAND_OUTPUT.bind_command
@click.command("retire-language")
@click.option("--language", required=True, help="Closed language code, for example de.")
@click.option("--confirm", is_flag=True, help="Move the matching users and record each change.")
@pass_context
@COMMAND_OUTPUT.wrap
def retire_language(context, language, confirm):
	"""Report users of a closed language on one site. Use --confirm to migrate them."""
	from platform_core.closed_language import retire_language as run_retirement

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		report = run_retirement(language, confirm=confirm)
		if report["moved"]:
			frappe.db.commit()
	finally:
		frappe.destroy()
	COMMAND_OUTPUT.write_json(report)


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


@click.command("anonymize-ended-memberships")
@pass_context
def anonymize_ended_memberships(context):
	"""Anonymize ended memberships whose retention period is over (CC-P348).

	The HTTP endpoint `platform_core.api.membership_retention.anonymize_ended_memberships` does the
	same cleanup. A membership under an active "PLT Legal Hold" record stays as it is.
	"""
	from platform_core.identity import membership_retention

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		frappe.set_user("Administrator")
		summary = membership_retention.anonymize_expired_memberships()
		frappe.db.commit()
	finally:
		frappe.destroy()
	click.echo(json.dumps(summary, sort_keys=True))


@click.command("delete-expired-raven-messages")
@pass_context
def delete_expired_raven_messages(context):
	"""Delete Raven messages whose company retention period is over (CC-P441).

	The rules are in `platform_core.privacy.raven_retention`. A message under an active "PLT Legal
	Hold" record stays and the output names the hold. The output carries no message text.
	"""
	from platform_core.privacy import raven_retention

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		frappe.set_user("Administrator")
		summary = raven_retention.delete_expired_messages()
		frappe.db.commit()
	finally:
		frappe.destroy()
	click.echo(json.dumps(summary, sort_keys=True))


commands = [
	export_organization_memberships,
	report_duplicate_memberships,
	deliver_audit_events,
	verify_audit_chain,
	sync_commercial_consents,
	count_unnormalized_text,
	import_work_calendar,
	retire_language,
	recalculate_wall_clock_events,
	check_data_region,
	anonymize_ended_memberships,
	delete_expired_raven_messages,
]
