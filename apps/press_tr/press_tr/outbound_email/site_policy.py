"""Project the active Press Site Plan quota into protected tenant configuration."""

import json

import frappe
from outbound_mail.delivery import POLICY_KEY, QUOTA_FEATURE

from press_tr.plans import QUOTA_FIELD


class SiteEmailPolicy:
	def get_plan_config(self, plan=None):
		config = super().get_plan_config(plan)
		plan = self.get_plan_name(plan)
		limit = frappe.db.get_value("Site Plan", plan, QUOTA_FIELD) if plan else 0
		row = next((row for row in self.configuration if row.key == POLICY_KEY), None)
		raw_policy = row.value if row else {}
		policy = json.loads(raw_policy) if isinstance(raw_policy, str) else raw_policy
		policy = dict(policy) if isinstance(policy, dict) else {}
		policy["quota"] = {
			"feature": QUOTA_FEATURE,
			"plan": plan or "",
			"limit": limit if type(limit) is int and limit > 0 else 0,
		}
		config[POLICY_KEY] = policy
		return config
