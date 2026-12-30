# SPDX-License-Identifier: AGPL-3.0
"""CC-P220 (G-31): a trial site moves to a paid plan only when its team has a stored card.

Press changes a site plan with ``Site.change_plan`` (Press 7a4384d5, ``site.py`` line 3103).
Press's own ``can_change_plan`` accepts credit balance instead of a card and skips the check
for system users and for ``ignore_card_setup``. This class runs before Press's method through
``extend_doctype_class``, so Press stays unchanged.

When the card is missing, the plan stays and the answer tells the panel to open the payment form
with ``billing.start_plan_checkout`` and card storage. A finished payment stores the card
(CC-P206), and the same move then works.

Press's ``Site.set_plan`` and ``press.api.site.change_plan`` drop the answer of ``change_plan``.
So the answer is also written to ``frappe.local.response["card_required"]``, and the panel's HTTP
call receives it. ``set_plan`` keeps Press's dashboard whitelist because this class does not
override it.

An operator (``System Manager``) may move a site without a card, as with the Enterprise plan.

CC-P357: Paddle keeps the card, press_tr stores none. A paid period of the same plan that covers
today (CC-P174) counts like a stored card, so the team does not pay twice. One paid period moves
one site: the move locks a period with no site and writes the site into it in the same
transaction. A period of another site, or of the parent team that another site took, moves no
site. When Press refuses the move, the period gets no site. Press's own ``can_change_plan``
cannot see that period, so the move then calls Press with ``ignore_card_setup=True``.
"""

import frappe

from press_tr import entitlement, iyzico, plans

CHECKOUT_METHOD = "billing.start_plan_checkout"
RESPONSE_KEY = "card_required"


def is_trial_plan(plan) -> bool:
	if not plan:
		return False
	return plan in plans.plan_names(trial=True) or bool(
		frappe.db.get_value("Site Plan", plan, "is_trial_plan")
	)


def billing_teams(team) -> list[str]:
	"""The site team and, as in Press billing, its parent team."""
	parent = frappe.db.get_value("Team", team, "parent_team")
	return [team, parent] if parent else [team]


def card_required_answer(site, plan) -> dict:
	return {
		"plan_changed": False,
		"card_required": True,
		"site": site,
		"plan": plan,
		"payment_form": {"method": CHECKOUT_METHOD, "plan": plan, "store_card": True},
	}


def has_stored_card(team) -> bool:
	"""Whether the team has a stored iyzico card (CC-P206 record)."""
	return bool(frappe.get_all(iyzico.STORED_CARD_DOCTYPE, filters={"team": team}, pluck="name", limit=1))


def free_periods(site, plan) -> list[str]:
	"""The paid periods of the plan that cover today and belong to no site or to this site."""
	today = frappe.utils.getdate()
	names = []
	for team in billing_teams(site.team):
		rows = frappe.get_all(
			entitlement.PERIOD_DOCTYPE,
			filters={"team": team, "plan": plan, "period_start": ["<=", today], "period_end": [">=", today]},
			fields=["name", "site"],
		)
		names.extend(row["name"] for row in rows if row.get("site") in (None, "", site.name))
	return names


def needs_payment(site, plan, has_card=has_stored_card) -> bool:
	"""Whether the move needs a stored card or a paid period of the plan."""
	if plans.OPERATOR_ROLE in frappe.get_roles():
		return False
	if not is_trial_plan(site.plan) or is_trial_plan(plan):
		return False
	return not any(has_card(team) for team in billing_teams(site.team))


def needs_card(site, plan, has_card=has_stored_card) -> bool:
	return needs_payment(site, plan, has_card) and not free_periods(site, plan)


def claim_period(site, plan):
	"""Lock a free paid period of the plan and write the site into it. Return its name or None."""
	for name in free_periods(site, plan):
		# A second request waits on this row lock and then reads the site of the first one.
		owner = frappe.db.get_value(entitlement.PERIOD_DOCTYPE, name, "site", for_update=True)
		if owner in (None, "", site.name):
			frappe.db.set_value(entitlement.PERIOD_DOCTYPE, name, "site", site.name, update_modified=False)
			return name
	return None


class TrialUpgradeCardPolicy:
	def change_plan(self, plan, ignore_card_setup=False):
		# ignore_card_setup does not skip this rule: the trial ends only with a stored card.
		if needs_card(self, plan):
			answer = card_required_answer(self.name, plan)
			# Press's set_plan and press.api.site.change_plan drop the return value. Frappe adds
			# every key of frappe.local.response to the JSON answer, so the panel still gets it.
			frappe.local.response[RESPONSE_KEY] = answer
			return answer
		if not needs_payment(self, plan):
			return super().change_plan(plan, ignore_card_setup=ignore_card_setup)
		period = claim_period(self, plan)
		if not period:
			# Another request took the last free period first.
			answer = card_required_answer(self.name, plan)
			frappe.local.response[RESPONSE_KEY] = answer
			return answer
		# Press's can_change_plan wants a card or credit balance (Press 7a4384d5, site.py 3051-3082).
		# A Paddle payment leaves neither, so the claimed paid period of this plan skips that check.
		try:
			return super().change_plan(plan, ignore_card_setup=True)
		except Exception:
			frappe.db.set_value(entitlement.PERIOD_DOCTYPE, period, "site", None, update_modified=False)
			raise
