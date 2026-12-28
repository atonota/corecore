# SPDX-License-Identifier: MIT
"""Validation rules for machine translation job records (CC-P300)."""

import math

import frappe
from frappe import _
from frappe.utils import flt

from platform_core.model_gateway import translation
from platform_core.model_gateway.doctype.naming import UUIDNamedDocument

TRANSLATION_JOB_DOCTYPE = translation.JOB_DOCTYPE


class PLTAITranslationJob(UUIDNamedDocument):
	def validate(self):
		if self.source_language:
			self.source_language = self.source_language.strip()
			if not translation.valid_language_tag(self.source_language):
				frappe.throw(_("Enter a valid source language tag.", context=TRANSLATION_JOB_DOCTYPE))
		self.target_language = (self.target_language or "").strip()
		if not translation.valid_language_tag(self.target_language):
			frappe.throw(_("Enter a valid target language tag.", context=TRANSLATION_JOB_DOCTYPE))
		if self.status not in translation.JOB_STATUSES:
			frappe.throw(_("Select a valid translation review status.", context=TRANSLATION_JOB_DOCTYPE))
		score = flt(self.quality_score)
		threshold = flt(self.quality_threshold)
		if not math.isfinite(score) or not 0.0 <= score <= 1.0:
			frappe.throw(_("Quality score must be between 0 and 1.", context=TRANSLATION_JOB_DOCTYPE))
		if not math.isfinite(threshold) or not 0.0 <= threshold <= 1.0:
			frappe.throw(_("Quality threshold must be between 0 and 1.", context=TRANSLATION_JOB_DOCTYPE))
		self.quality_score = score
		self.quality_threshold = threshold
		if not isinstance(self.source_text, str) or not self.source_text.strip():
			frappe.throw(_("Enter source text.", context=TRANSLATION_JOB_DOCTYPE))
		if not isinstance(self.translated_text, str) or not self.translated_text.strip():
			frappe.throw(_("Enter translated text.", context=TRANSLATION_JOB_DOCTYPE))
		translation.TranslationOutputGuard().require_safe(
			self.translated_text,
			allowed_placeholders=translation.source_placeholders(self.source_text),
		)
