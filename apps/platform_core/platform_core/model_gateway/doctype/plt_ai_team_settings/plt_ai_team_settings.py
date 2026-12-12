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

	def on_update(self):
		# A rolled-back settings change must never enable another site of the team.
		frappe.db.after_commit.add(partial(policy.publish_team_setting, bool(self.disable_ai)))
