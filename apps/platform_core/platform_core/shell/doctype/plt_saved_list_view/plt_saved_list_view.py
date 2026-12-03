"""The “Saved List View” record: one user's saved view of one DocType list (G-70)."""

from frappe.model.document import Document


class PLTSavedListView(Document):
	"""Written only through `platform_core.api.list_view`. The name is a random hash."""
