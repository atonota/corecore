from functools import partial
from uuid import uuid4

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
		version = str(self.modified)
		decision = str(self.disable_ai)

		def publish():
			# Savepoint rollback can leave a callback for a discarded document version.
			row = frappe.db.get_singles_dict("PLT AI Team Settings")
			if str(row.get("modified")) != version or str(row.get("disable_ai")) != decision:
				return
			if decision == "1":
				policy.disable_team_ai()
			elif decision == "0":
				token = uuid4().hex
				policy.reserve_team_enable(token)
				frappe.db.after_commit.add(partial(policy.finish_team_enable, token))

		frappe.db.before_commit.add(publish)
