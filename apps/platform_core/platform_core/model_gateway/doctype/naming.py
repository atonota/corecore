# SPDX-License-Identifier: MIT
"""Name registry records with a UUID and keep the name in a text column."""

from uuid import uuid7

from frappe.model.document import Document


class UUIDNamedDocument(Document):
	"""Base class of the gateway records whose name is a UUID.

	The naming rule "UUID" of Frappe creates a column of the type uuid. MariaDB 10.6, the version of
	Press, does not have this type. The value is the same here, only the column holds text.
	"""

	def autoname(self):
		self.name = str(uuid7())
