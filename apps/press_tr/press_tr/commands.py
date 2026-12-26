# SPDX-License-Identifier: AGPL-3.0
"""Bench commands of press_tr. Frappe reads the ``commands`` list of this module.

CC-P337: ``bench --site <site> update-ecb-rates`` fetches today's ECB rates by hand. The
``press_tr.ecb_rates.refresh_rates`` HTTP endpoint does the same work. No scheduled job runs it.

CC-P350: ``bench --site <site> export-revenue-schedule`` builds the monthly revenue table and writes
it as CSV. The ``press_tr.revenue_schedule.export_revenue_schedule`` HTTP endpoint does the same work.
"""

import csv
import io

import click
from frappe.commands import get_site, pass_context


@click.command("update-ecb-rates", help="Fetch and record today's ECB reference rates.")
@pass_context
def update_ecb_rates_command(context):
	import frappe

	frappe.init(get_site(context))
	frappe.connect()
	try:
		from press_tr.ecb_rates import update_ecb_rates

		update_summary = update_ecb_rates()
		frappe.db.commit()
		click.echo(f"ECB {update_summary['rate_date']}: {', '.join(update_summary['currencies'])}")
	finally:
		frappe.destroy()


@click.command("export-revenue-schedule", help="Build the monthly revenue table and print it as CSV.")
@pass_context
def export_revenue_schedule_command(context):
	import frappe

	frappe.init(get_site(context))
	frappe.connect()
	try:
		from press_tr.revenue_schedule import EXPORT_FIELDS, build_and_export

		table = build_and_export()
		frappe.db.commit()
		output = io.StringIO()
		writer = csv.DictWriter(
			output, fieldnames=[field for field in EXPORT_FIELDS if field != "name"], lineterminator="\n"
		)
		writer.writeheader()
		writer.writerows(table["lines"])
		click.echo(output.getvalue().rstrip("\n"))
	finally:
		frappe.destroy()


commands = [update_ecb_rates_command, export_revenue_schedule_command]
