# SPDX-License-Identifier: AGPL-3.0
"""Bench commands of press_tr. Frappe reads the ``commands`` list of this module.

CC-P337: ``bench --site <site> update-ecb-rates`` fetches today's ECB rates by hand. The
``press_tr.ecb_rates.refresh_rates`` HTTP endpoint does the same work. No scheduled job runs it.
"""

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


@click.command("update-cbr-rate", help="Record the Bank of Russia daily ruble rate.")
@pass_context
def update_cbr_rate_command(context):
	import frappe

	frappe.init(get_site(context))
	frappe.connect()
	try:
		from press_tr.ecb_rates import update_ruble_rate

		update_summary = update_ruble_rate()
		frappe.db.commit()
		click.echo(f"CBR {update_summary['rate_date']}: RUB")
	finally:
		frappe.destroy()


commands = [update_ecb_rates_command, update_cbr_rate_command]
