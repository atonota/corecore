# SPDX-License-Identifier: MIT
"""Hand-started bench commands of platform_core. Frappe loads the `commands` list.

No scheduled job runs these commands. Each one has an HTTP endpoint too.
"""

import json
from pathlib import Path

import click
import frappe
from frappe.commands import get_site, pass_context
from frappe.utils.synchronization import filelock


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


def _read_exported_events_file(events_path: str) -> list[dict]:
	raw_text = Path(events_path).read_text(encoding="utf-8").strip()
	if not raw_text:
		return []
	if raw_text.startswith("["):
		parsed = json.loads(raw_text)
		if not isinstance(parsed, list):
			raise click.ClickException("events file must contain a JSON list or JSON Lines.")
		return parsed
	return [json.loads(line) for line in raw_text.splitlines() if line.strip()]


@click.command("deliver-audit-events")
@pass_context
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
	click.echo(json.dumps(summary, ensure_ascii=False, sort_keys=True))
	if summary.get("failed"):
		raise click.ClickException("Audit event delivery failed.")


@click.command("verify-audit-chain")
@click.option(
	"--events-path",
	default=None,
	help="Optional JSON or JSONL file of exported audit events to verify.",
)
@pass_context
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
	click.echo(json.dumps(report, ensure_ascii=False, sort_keys=True))
	if not report.get("valid"):
		raise click.ClickException("Audit chain verification failed.")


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


@click.command("anonymize-ended-memberships")
@pass_context
def anonymize_ended_memberships(context):
	"""Anonymize ended memberships whose retention period is over (CC-P348).

	The HTTP endpoint `platform_core.api.membership_retention.anonymize_ended_memberships` does the
	same cleanup. Members with an active "PLT Legal Hold" record stay as they are.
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


commands = [
	export_organization_memberships,
	deliver_audit_events,
	verify_audit_chain,
	sync_commercial_consents,
	count_unnormalized_text,
	import_work_calendar,
	anonymize_ended_memberships,
]
