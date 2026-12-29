# SPDX-License-Identifier: MIT
from frappe.model.document import Document


class PLTActivityEvent(Document):
	"""Only AuditHistory inserts events. The global audit hooks guard later writes."""
