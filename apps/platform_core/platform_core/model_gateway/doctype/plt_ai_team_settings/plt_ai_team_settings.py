from functools import partial
from uuid import uuid4

import frappe
from frappe.model.document import Document

from platform_core.model_gateway import policy

RECEIPT = "platform_core_ai_team_save"


class PLTAITeamSettings(Document):
	def load_from_db(self, *args, **kwargs):
		loaded = super().load_from_db(*args, **kwargs)
		shared = policy.shared_team_setting()
		if shared is not None:
			self.disable_ai = int(shared)
		return loaded

	def on_update(self):
		version = str(self.modified)
		decision = str(self.disable_ai)
		# Read the last tenant receipt before any before_commit callback writes a new one.
		# Its decision is part of the random token registered with the team authority.
		shared = bool(frappe.conf.get("keycloak_organization_id"))
		previous = None
		if shared:
			previous = frappe.db.get_value(
				"DefaultValue", {"parent": "__default", "defkey": RECEIPT}, "defvalue", for_update=True
			)
			if previous and ":" in previous and previous.partition(":")[2] != frappe.local.site:
				previous = None

		def publish():
			# Savepoint rollback can leave a callback for a discarded document version.
			row = frappe.db.get_singles_dict("PLT AI Team Settings")
			if str(row.get("modified")) != version or str(row.get("disable_ai")) != decision:
				return
			if decision in ("0", "1"):
				token = decision + uuid4().hex
				if shared:
					token += ":" + frappe.local.site
				frappe.db.after_rollback.add(partial(policy.update_team_decision, token, "rollback"))
				policy.update_team_decision(token, "reserve", previous=previous)
				if shared:
					if previous:
						policy.update_team_decision(previous, previous[0])
					frappe.db.set_default(RECEIPT, token, "__default")
				frappe.db.after_commit.add(partial(policy.update_team_decision, token, decision))

		frappe.db.before_commit.add(publish)
