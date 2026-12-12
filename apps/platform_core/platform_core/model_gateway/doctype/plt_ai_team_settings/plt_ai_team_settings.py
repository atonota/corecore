from functools import partial

import frappe
from frappe.model.document import Document

from platform_core.model_gateway import policy


class PLTAITeamSettings(Document):
	def load_from_db(self, *args, **kwargs):
		loaded = super().load_from_db(*args, **kwargs)
		shared = policy.shared_team_setting()
		if shared is not None:
			self.disable_ai = int(shared)
		return loaded

	def before_save(self):
		team_key = policy._team_key()
		if team_key is None:
			self._shared_change = None
			return
		# The shared store owns this team's decision. Keep the tenant's original
		# rollout value even if the subsequent publication fails.
		self._shared_change = (team_key, self.disable_ai)
		self.disable_ai = frappe.db.get_singles_dict("PLT AI Team Settings").get("disable_ai")

	def on_update(self):
		shared_change = self.__dict__.pop("_shared_change", None)
		if shared_change is None:
			return
		team_key, requested_setting = shared_change
		self.disable_ai = requested_setting
		saved_version = str(self.modified)
		decision = str(requested_setting)

		def register_committed_decision():
			# Savepoint rollback keeps callbacks but restores the previous document.
			settings_row = frappe.db.get_singles_dict("PLT AI Team Settings")
			if str(settings_row.get("modified")) == saved_version and decision in {"0", "1"}:
				revision = policy.reserve_team_revision(team_key)
				frappe.db.after_commit.add(partial(policy.publish_team_decision, team_key, decision, revision))

		frappe.db.before_commit.add(register_committed_decision)
