# SPDX-License-Identifier: MIT
from frappe.model.document import Document


class PLTModulePayment(Document):
	"""Payment a module opened with the payment provider of the site's region (CC-P419). See `platform_core.sdk.payments`."""
