# SPDX-License-Identifier: AGPL-3.0
"""Bench commands of press_tr. Frappe reads the ``commands`` list of this module.

CC-P337: ``bench --site <site> update-ecb-rates`` fetches today's ECB rates by hand. The
``press_tr.ecb_rates.refresh_rates`` HTTP endpoint does the same work. No scheduled job runs it.

``settle-withholding`` closes a short-paid invoice with a certificate (CC-P328). It calls an HTTP
endpoint with the same checks.

CC-P350: ``bench --site <site> export-revenue-schedule`` builds the monthly revenue table and writes
it as CSV. The ``press_tr.revenue_schedule.export_revenue_schedule`` HTTP endpoint does the same work.
"""

import csv
import io
import json

import click
import frappe
from frappe.commands import get_site, pass_context


@click.command("update-ecb-rates", help="Fetch and record today's ECB reference rates.")
@pass_context
def update_ecb_rates_command(context):
	frappe.init(get_site(context))
	frappe.connect()
	try:
		from press_tr.ecb_rates import update_ecb_rates

		update_summary = update_ecb_rates()
		frappe.db.commit()
		click.echo(f"ECB {update_summary['rate_date']}: {', '.join(update_summary['currencies'])}")
	finally:
		frappe.destroy()


@click.command("update-cbr-rate", help="Record the Bank of Russia daily ruble rate.")
@pass_context
def update_cbr_rate_command(context):
	frappe.init(get_site(context))
	frappe.connect()
	try:
		from press_tr.ecb_rates import update_ruble_rate

		update_summary = update_ruble_rate()
		frappe.db.commit()
		click.echo(f"CBR {update_summary['rate_date']}: RUB")
	finally:
		frappe.destroy()


@click.command("settle-withholding")
@click.option("--operator", required=True, help="User of the registered billing operator.")
@click.option("--bank-transfer", required=True, help="Name of the recorded PTR Bank Transfer.")
@click.option("--bank-description", required=True, help="Bank description of the transfer.")
@click.option("--certificate-number", required=True, help="Number of the withholding tax certificate.")
@click.option("--certificate-amount", required=True, help="Amount on the certificate, for example 200.00.")
@click.option("--certificate-file", required=True, help="URL of the uploaded private certificate file.")
@click.option("--reason", required=True, help="Reason written to the invoice comment.")
@click.option("--invoice", default=None, help="Invoice name. Leave it out to find it from the description.")
@pass_context
def settle_withholding(
	context,
	operator,
	bank_transfer,
	bank_description,
	certificate_number,
	certificate_amount,
	certificate_file,
	reason,
	invoice=None,
):
	"""Close a short-paid invoice with a bank transfer and a withholding certificate (CC-P328).

	The command runs as the given operator. press_tr.api.ops.settle_withholding checks the
	operator, the roles and the record permissions as for an HTTP request.
	"""
	from press_tr.api import ops

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		frappe.set_user(operator)
		try:
			settlement = ops.settle_withholding(
				bank_transfer=bank_transfer,
				bank_description=bank_description,
				certificate_number=certificate_number,
				certificate_amount=certificate_amount,
				certificate_file=certificate_file,
				reason=reason,
				invoice=invoice,
			)
		except Exception:
			frappe.db.rollback()
			raise
		frappe.db.commit()
	finally:
		frappe.destroy()
	click.echo(json.dumps(settlement, ensure_ascii=False, sort_keys=True))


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


commands = [
	update_ecb_rates_command,
	update_cbr_rate_command,
	settle_withholding,
	export_revenue_schedule_command,
]
