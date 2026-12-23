# SPDX-License-Identifier: AGPL-3.0
"""Internal status delivery record, unavailable to customer mutations."""

from frappe.model.document import Document


class PTRJobStatusOutbox(Document):
	pass
