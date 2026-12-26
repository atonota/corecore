# SPDX-License-Identifier: MIT
"""Consent Preference: the measurement consent of one visitor or one user (CC-P216)."""

from frappe.model.document import Document


class PLTConsentPreference(Document):
	"""Only `platform_core.identity.consent_preferences` writes this record."""
