# SPDX-License-Identifier: AGPL-3.0
"""Keep a US dollar price from becoming a Turkish lira amount.

Press v0.154.1 reads ``price_usd`` for every currency except INR. Only "Site Plan" has a lira
price (``press_tr.pricing.SitePlanPricing``). Without this module a 60 dollar server costs a lira
team 60 lira. The decision record is ``docs/decisions/0052-dollar-plans-closed-to-lira-teams.md``.

- A team that pays in lira cannot take a paid server or a paid Marketplace app plan. The check also
  runs before Press opens a machine, so a refusal leaves no server at the cloud provider.
- Press opens storage, snapshot, audit log and static IP subscriptions on its own, for example
  after a disk has grown. They still open, because an error there would leave a server half done.
  Their usage is kept with a zero amount, and one error log a day gives the reason.

Free accounts and plans with a zero dollar price are not affected.
"""

import frappe
from frappe import _

LIRA = "TRY"
# "Site Plan" has its own lira price.
LIRA_PRICED = "Site Plan"
# Plans that a person picks. Press opens the other plan types on its own.
CHOSEN_PLAN_TYPES = ("Server Plan", "Marketplace App Plan")
TEAM_FIELDS = ["currency", "free_account", "parent_team", "billing_team", "payment_mode"]


def paying_team(team):
	"""The team that gets the invoice, found as in Press's ``Subscription.create_usage_record``."""
	row = frappe.db.get_value("Team", team, TEAM_FIELDS, as_dict=True)
	if row and row.parent_team:
		row = frappe.db.get_value("Team", row.parent_team, TEAM_FIELDS, as_dict=True)
	if row and row.billing_team and row.payment_mode == "Paid By Partner":
		row = frappe.db.get_value("Team", row.billing_team, TEAM_FIELDS, as_dict=True)
	return row


def lacks_lira_price(team, plan_type, plan) -> bool:
	"""Whether Press would write the dollar price of this plan on a lira invoice."""
	if not (team and plan_type and plan) or plan_type == LIRA_PRICED:
		return False
	payer = paying_team(team)
	if not payer or payer.currency != LIRA or payer.free_account:
		return False
	return (frappe.db.get_value(plan_type, plan, "price_usd") or 0) > 0


def reject_dollar_plan(team, plan_type, plan):
	if lacks_lira_price(team, plan_type, plan):
		frappe.throw(
			_(
				"The {0} plan has no Turkish lira price, so this team cannot use it. Contact support.",
				context="press_tr",
			).format(plan)
		)


class SubscriptionLiraPrice:
	def validate(self):
		super().validate()
		if not self.enabled or self.plan_type not in CHOSEN_PLAN_TYPES:
			return
		before = self.get_doc_before_save()
		if before and all(
			before.get(field) == self.get(field) for field in ("team", "plan_type", "plan", "enabled")
		):
			# An older subscription can still be saved. Its usage is stopped below.
			return
		reject_dollar_plan(self.team, self.plan_type, self.plan)

	def create_usage_record(self, date=None):
		# Press works out the amount and inserts the row inside this call. The flag tells
		# clear_dollar_amount that the amount is Press's, not one an operator typed.
		previous = frappe.flags.press_priced_usage
		frappe.flags.press_priced_usage = True
		try:
			return super().create_usage_record(date=date)
		finally:
			frappe.flags.press_priced_usage = previous


class ClusterLiraPrice:
	def create_server(
		self, doctype, title, plan=None, domain=None, team=None, create_subscription=True, **options
	):
		# Without a plan Press uses its free basic plan.
		if plan and create_subscription:
			self._reject_dollar_server(plan, team)
		return super().create_server(
			doctype,
			title,
			plan=plan,
			domain=domain,
			team=team,
			create_subscription=create_subscription,
			**options,
		)

	def create_unified_server(self, title, plan, team=None, **options):
		self._reject_dollar_server(plan, team)
		return super().create_unified_server(title, plan, team=team, **options)

	def _reject_dollar_server(self, plan, team):
		from press.utils import get_current_team

		reject_dollar_plan(team or get_current_team(), "Server Plan", plan.name)


def clear_dollar_amount(doc, method=None):
	"""Keep the Usage Record that Press priced in dollars, with a zero amount.

	The row marks the day as done. Without it Press's job tries again every 15 minutes, logs each
	try and uses a place in its batch. Auto scale also writes hourly rows here after it has stopped
	the second server, so an error would leave the scale down unfinished.
	"""
	if not doc.amount or not (doc.interval == "Hourly" or frappe.flags.press_priced_usage):
		return
	if lacks_lira_price(doc.team, doc.plan_type, doc.plan):
		doc.amount = 0
		frappe.log_error(
			title=_("Usage has no Turkish lira price", context="press_tr"),
			message=_(
				"The {0} plan has no Turkish lira price. The usage was not billed.", context="press_tr"
			).format(doc.plan),
		)
