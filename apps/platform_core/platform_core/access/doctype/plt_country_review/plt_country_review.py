# SPDX-License-Identifier: MIT
# Copyright (c) 2026, Platform and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class PLTCountryReview(Document):
	"""Opened only by `platform_core.country_check.review_purchase` (CC-P329)."""

	pass
