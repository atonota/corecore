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
one site. Every move of a trial site to a paid plan, by card, by an operator or by a period, locks a
free period of the plan and writes the site into it in the same transaction, so a card that is
deleted later frees no period. A card or operator move without a free period is not stopped. A
period of an archived site is free again. When Press refuses the move, the period gets no site.
Press's own ``can_change_plan`` cannot see the period, so a paid move calls Press with
``ignore_card_setup=True``.

Sites that moved before the ``site`` field existed left their period empty. Such a site of the
team on the same plan, with no current period, used the free period that Press's last "Site Plan
Change" to this plan could see: the newest free period created before that move. A period created
after the move is not counted, because the site cannot have used it. When the move time is
unknown, the period stays free. Both rules favour the customer: a team that paid after the move
is never asked to pay again.
"""

import frappe

from press_tr import entitlement, iyzico, plans

CHECKOUT_METHOD = "billing.start_plan_checkout"
RESPONSE_KEY = "card_required"
ARCHIVED = "Archived"
# Press writes one record of this DocType in each Site.change_plan.
PLAN_CHANGE_DOCTYPE = "Site Plan Change"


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


def is_upgrade(site, plan) -> bool:
	return is_trial_plan(site.plan) and not is_trial_plan(plan)


def is_archived(site_name) -> bool:
	return frappe.db.get_value("Site", site_name, "status") == ARCHIVED


def holds_period(owner, site_name) -> bool:
	"""Whether a period with this site still belongs to another, not archived site."""
	return owner not in (None, "", site_name) and not is_archived(owner)


def moved_at(site_name, plan):
	"""The time of Press's last "Site Plan Change" of the site to the plan, or None."""
	rows = frappe.get_all(
		PLAN_CHANGE_DOCTYPE,
		filters={"site": site_name, "to_plan": plan},
		fields=["creation"],
		order_by="creation desc",
		limit=1,
	)
	return rows[0].get("creation") if rows else None


def legacy_sites(site, plan, recorded) -> list[str]:
	"""Not archived sites of the teams on the plan that no current period records."""
	names = []
	for team in billing_teams(site.team):
		# list-limit: the sites of one team on one plan are few, Press caps them per team.
		rows = frappe.get_all("Site", filters={"team": team, "plan": plan}, fields=["name", "status"])
		names.extend(
			row["name"]
			for row in rows
			if row.get("status") != ARCHIVED and row["name"] not in recorded and row["name"] != site.name
		)
	return names


def free_periods(site, plan) -> list[str]:
	"""The paid periods of the plan that cover today and that no other site holds."""
	today = frappe.utils.getdate()
	rows = []
	for team in billing_teams(site.team):
		# list-limit: one team has a few paid periods of one plan that cover today.
		rows += frappe.get_all(
			entitlement.PERIOD_DOCTYPE,
			filters={"team": team, "plan": plan, "period_start": ["<=", today], "period_end": [">=", today]},
			fields=["name", "site", "creation"],
		)
	own = [row["name"] for row in rows if row.get("site") == site.name]
	if own:
		return own
	free = sorted(
		(row for row in rows if not holds_period(row.get("site"), site.name)), key=lambda row: row["creation"]
	)
	recorded = {row.get("site") for row in rows if row.get("site")}
	for other in legacy_sites(site, plan, recorded):
		moved = moved_at(other, plan)
		used = [row for row in free if moved is not None and row["creation"] <= moved]
		if used:
			free.remove(used[-1])
	return [row["name"] for row in free]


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
		if not holds_period(owner, site.name):
			frappe.db.set_value(entitlement.PERIOD_DOCTYPE, name, "site", site.name, update_modified=False)
			return name
	return None


class TrialUpgradeCardPolicy:
	def change_plan(self, plan, ignore_card_setup=False):
		# ignore_card_setup does not skip this rule: the trial ends only with a stored card.
		if needs_card(self, plan):
			return refuse(self, plan)
		pays = needs_payment(self, plan)
		# Every trial move, by card, by an operator or by a period, records the period it uses.
		period = claim_period(self, plan) if is_upgrade(self, plan) else None
		if pays and not period:
			# Another request took the last free period first.
			return refuse(self, plan)
		# Press's can_change_plan wants a card or credit balance (Press 7a4384d5, site.py 3051-3082).
		# A Paddle payment leaves neither, so the claimed paid period of this plan skips that check.
		try:
			return super().change_plan(plan, ignore_card_setup=True if pays else ignore_card_setup)
		except Exception:
			if period:
				frappe.db.set_value(entitlement.PERIOD_DOCTYPE, period, "site", None, update_modified=False)
			raise


def refuse(site, plan) -> dict:
	answer = card_required_answer(site.name, plan)
	# Press's set_plan and press.api.site.change_plan drop the return value. Frappe adds every key
	# of frappe.local.response to the JSON answer, so the panel still gets it.
	frappe.local.response[RESPONSE_KEY] = answer
	return answer
