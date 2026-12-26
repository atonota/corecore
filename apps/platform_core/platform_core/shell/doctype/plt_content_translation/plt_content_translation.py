# SPDX-License-Identifier: MIT
"""Translations are addressed by the canonical source and language, never by free text."""

import hashlib
import json

from frappe.model.document import Document


def translation_key(doctype: str, name: str, fieldname: str, language: str) -> str:
	return hashlib.sha256(json.dumps([doctype, name, fieldname, language]).encode()).hexdigest()


class PLTContentTranslation(Document):
	def autoname(self):
		self.name = translation_key(self.source_doctype, self.source_name, self.source_field, self.language)
