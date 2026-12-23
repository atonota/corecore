"""G-9 and G-10: the press_tr plan set, the trial and the plan limits.

Every plan value lives in this file only. The product owner gave the prices on 24 November 2026.
Prices are stored and shown in US dollars. The Enterprise plan has no price: the panel shows a
contact message and an operator opens the tenant.

The product owner gave the storage and database limits on 24 November 2026. Press keeps both in
MiB, so one GB is written as 1024 MiB.

CPU time (``cpu_time_per_day``) holds a trial value (`deneme değeri`) from 2 December 2026. The
Business Owner chose the values for the MVP tests. They are not measured and they are not a sales
promise. The real values are measured after the MVP, when the production servers join Press.
Press reads the field in hours per day. A plan with an empty limit warns on every migrate, and an
empty limit is never written to Press. The warning reads the stored Press plan, so a plan that an
older release created without a limit also warns.

The backup schedule, the four tenant roles and the custom app rule are plan data only. The backup
copy job belongs to G-5, and the roles are created by G-62.

The Turkish lira price is never stored. ``public_plans`` computes it from the daily rate in
``press_tr.exchange_rates``.

``sync_plans`` creates a missing plan closed (``enabled=0``). It never edits an existing plan
record: a price changes only through a new plan record.

The hooks do not call these functions yet. The plan hooks wait for the G-7 and G-8 steps and for
the pricing work in PR #53.
"""

import frappe

from press_tr import exchange_rates

QUOTA_FIELD = "ptr_outbound_email_daily"
CURRENCY = "USD"
TRIAL_DAYS = 14
OPERATOR_ROLE = "System Manager"
CUSTOMER_ROLE = "Press User"
TRIAL_SETTING = ("Press Settings", "press_trial_plan")

# Press labels both size fields "(MiB)" in site_plan.json.
MIB_PER_GB = 1024
# The warning counts these Press fields. Press pushes the size limits to a site only when
# cpu_time_per_day is above zero (press.press.doctype.site_plan.site_plan.get_plan_config).
LIMIT_FIELDS = ("max_database_usage", "max_storage_usage", "cpu_time_per_day")
# Trial value (`deneme değeri`): CPU hours per day for each plan, doubling with the plan size.
# Press multiplies the field by 3600 to get seconds in a day (get_plan_config, Press 7a4384d5).
# These values are not measured. Replace them after the MVP with measured values.
CPU_HOURS_PER_DAY = {
	"press-tr-trial": 2,
	"press-tr-starter": 4,
	"press-tr-growth": 8,
	"press-tr-enterprise": 16,
}
# G-47: emails a site may send in a day. Each recipient counts as one email. The Enterprise number
# is set in the offer, so none is written. The requirement gives no number for the trial plan.
OUTBOUND_EMAIL_DAILY = {
	"press-tr-trial": None,
	"press-tr-starter": 500,
	"press-tr-growth": 2000,
	"press-tr-enterprise": None,
}

# Same schedule on every plan. Each kind keeps its last backup, the twice weekly kind keeps two.
BACKUP_SCHEDULE = (
	{"kind": "on_demand", "keep": 1},
	{"kind": "daily", "keep": 1},
	{"kind": "twice_weekly", "weekdays": ("Wednesday", "Saturday"), "keep": 2},
	{"kind": "fortnightly", "keep": 1},
	{"kind": "monthly", "keep": 1},
	{"kind": "quarterly", "keep": 1},
	{"kind": "half_yearly", "keep": 1},
	{"kind": "yearly", "keep": 1},
)
# Every plan has these roles. They have no count limit.
TENANT_ROLES = ("Tenant Admin", "Tenant Admin Assistant", "Reseller Admin", "Reseller Admin Assistant")


def _plan(name, title, price_usd, gigabytes, *, self_service=True, trial=False, outbound_email_daily=None):
	plan = {
		"name": name,
		"title": title,
		"price_usd": price_usd,
		"self_service": self_service,
		"trial": trial,
		"limits": {
			"max_database_usage": gigabytes * MIB_PER_GB,
			"max_storage_usage": gigabytes * MIB_PER_GB,
			# Trial value (`deneme değeri`). See CPU_HOURS_PER_DAY.
			"cpu_time_per_day": CPU_HOURS_PER_DAY[name],
		},
		"outbound_email_daily": OUTBOUND_EMAIL_DAILY[name],
		"backups": BACKUP_SCHEDULE,
		"tenant_roles": TENANT_ROLES,
		# Apps have no limit. Only the Enterprise plan may install a custom app.
		"custom_apps": not self_service,
	}
	if outbound_email_daily is not None:
		plan[QUOTA_FIELD] = outbound_email_daily
	return plan


PLANS = (
	# The titles are Turkish product names. The dotless i is correct here.
	_plan("press-tr-starter", "Başlangıç", 400, 5, outbound_email_daily=500),  # noqa: RUF001
	_plan("press-tr-growth", "Büyüme", 750, 10, outbound_email_daily=2000),
	# No price is written. The panel shows a contact message for this plan.
	_plan("press-tr-enterprise", "Kurumsal", None, 20, self_service=False),
	_plan("press-tr-trial", "Deneme", 0, 1, trial=True, outbound_email_daily=0),
)


def plan_names(*, self_service=None, trial=None):
	return [
		plan["name"]
		for plan in PLANS
		if (self_service is None or plan["self_service"] is self_service)
		and (trial is None or plan["trial"] is trial)
	]


def public_plans():
	"""The plan list for the panel. Prices are US dollars with a Turkish lira price from the rate.

	The Enterprise plan shows a contact message. ``rate_warning`` is set when there is no rate yet
	or the rate is older than three days.
	"""
	rate = exchange_rates.current_rate()
	warning = exchange_rates.rate_warning(rate)
	shown_rate = {key: rate[key] for key in ("rate", "rate_date", "source")} if rate else None
	return [
		{
			"name": plan["name"],
			"title": plan["title"],
			"currency": CURRENCY,
			"price_usd": plan["price_usd"],
			"price_try": exchange_rates.to_try(plan["price_usd"], rate["rate"])
			if rate and plan["price_usd"] is not None
			else None,
			"try_rate": shown_rate,
			"rate_warning": warning,
			"self_service": plan["self_service"],
			"contact_us": plan["price_usd"] is None,
			"custom_apps": plan["custom_apps"],
			"trial_days": TRIAL_DAYS if plan["trial"] else None,
		}
		for plan in PLANS
	]


def missing_limits(plan):
	return [field for field in LIMIT_FIELDS if plan["limits"].get(field) is None]


def stored_missing_limits(plan):
	"""Missing limits on the stored Press plan, or on the plan data when Press has no record.

	``sync_plans`` never edits an existing record, so a plan created by an older release keeps
	its old values. Press stores an empty Int field as 0, and 0 sends no limit to the site.
	"""
	if not frappe.db.exists("Site Plan", plan["name"]):
		return missing_limits(plan)
	stored = frappe.db.get_value("Site Plan", plan["name"], list(LIMIT_FIELDS), as_dict=True)
	return [field for field in LIMIT_FIELDS if not getattr(stored, field, None)]


def limit_warnings():
	warnings = []
	for plan in PLANS:
		missing = stored_missing_limits(plan)
		if missing:
			message = frappe._("The {0} plan has missing limits: {1}.", context="press_tr")
			warnings.append(message.format(plan["title"], ", ".join(missing)))
	return warnings


def _site_plan(plan):
	role = CUSTOMER_ROLE if plan["self_service"] else OPERATOR_ROLE
	values = {
		"doctype": "Site Plan",
		"plan_title": plan["title"],
		"document_type": "Site",
		"interval": "Monthly",
		"price_usd": plan["price_usd"] or 0,
		"price_inr": 0,
		"is_trial_plan": int(plan["trial"]),
		"private_benches": int(plan["custom_apps"]),
		"enabled": 0,
		# Press lists a plan only to the roles on it, so customers never see the Enterprise plan.
		"roles": [{"role": role}],
	}
	if QUOTA_FIELD in plan:
		values[QUOTA_FIELD] = plan[QUOTA_FIELD]
	for field in LIMIT_FIELDS:
		if plan["limits"][field] is not None:
			values[field] = plan["limits"][field]
	return values


def sync_email_quota_fields():
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields(
		{
			"Site Plan": [
				{
					"fieldname": QUOTA_FIELD,
					"fieldtype": "Int",
					"label": "Daily Outbound Email Quota",
					"default": "0",
					"read_only": 1,
					"insert_after": "cpu_time_per_day",
				}
			],
		}
	)
	for plan in PLANS:
		if QUOTA_FIELD in plan and frappe.db.exists("Site Plan", plan["name"]):
			frappe.db.set_value("Site Plan", plan["name"], QUOTA_FIELD, plan[QUOTA_FIELD])


def sync_plans():
	"""Create missing plans and point Press at our trial plan. Return the limit warnings."""
	for plan in PLANS:
		if not frappe.db.exists("Site Plan", plan["name"]):
			frappe.get_doc(_site_plan(plan)).insert(set_name=plan["name"])
	# Press must use our trial plan. The G-8 cleanup will close the Press trial plans.
	frappe.db.set_single_value(*TRIAL_SETTING, plan_names(trial=True)[0])
	warnings = limit_warnings()
	for warning in warnings:
		print(warning)
	return warnings


def reject_operator_plan(doc, method=None):
	"""Only an operator puts a subscription on the Enterprise plan."""
	if doc.get("plan_type") != "Site Plan" or doc.get("plan") not in plan_names(self_service=False):
		return
	if OPERATOR_ROLE not in frappe.get_roles():
		frappe.throw(frappe._("Contact us to open an Enterprise plan.", context="press_tr"))


def set_trial_end_date(doc, method=None):
	"""A new site on a trial plan gets its last trial day. Press sets it only for SaaS sites."""
	plan = doc.get("subscription_plan") or doc.get("plan")
	if doc.get("trial_end_date") or not plan:
		return
	if plan in plan_names(trial=True) or frappe.db.get_value("Site Plan", plan, "is_trial_plan"):
		doc.trial_end_date = frappe.utils.add_days(frappe.utils.getdate(), TRIAL_DAYS)


def suspend_expired_trials():
	"""Stop each active site whose trial ended. An operator runs this with ``bench execute``.

	Press has no step that stops a site when its trial ends. Choosing a paid plan runs Press's
	``Site.change_plan``, which unsuspends the site and clears ``trial_end_date``.
	"""
	frappe.only_for(OPERATOR_ROLE)
	press_trials = frappe.get_all("Site Plan", filters={"is_trial_plan": 1}, pluck="name")
	trial_plans = sorted({*plan_names(trial=True), *press_trials})
	sites = frappe.get_all(
		"Site",
		filters={
			"status": "Active",
			"plan": ["in", trial_plans],
			"trial_end_date": ["<", frappe.utils.getdate()],
		},
		pluck="name",
	)
	for name in sites:
		frappe.get_doc("Site", name).suspend(reason="Trial ended")
	return sites
