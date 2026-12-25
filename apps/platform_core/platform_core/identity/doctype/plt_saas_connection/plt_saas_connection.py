# SPDX-License-Identifier: MIT
# Copyright (c) 2026, Platform and contributors
# For license information, please see license.txt

import json

from frappe.model.document import Document

from platform_core.identity.atonota.saas_connection import clean_client_ids


class PLTSaaSConnection(Document):
	"""Connection record of one SaaS owner (decision note 0024, feature 3). Read it through
	`platform_core.identity.atonota.saas_connection.get_saas_connection`."""

	def before_insert(self):
		self.saas_owner = (self.saas_owner or "").strip()

	def validate(self):
		self.allowed_panel_client_ids = json.dumps(clean_client_ids(self.allowed_panel_client_ids))
