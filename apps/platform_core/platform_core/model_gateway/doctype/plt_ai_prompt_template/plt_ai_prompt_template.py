# SPDX-License-Identifier: MIT
"""Validation and uniqueness rules for versioned prompt templates (CC-150)."""

from hashlib import sha256

import frappe
from frappe import _
from frappe.utils import cint

from platform_core.model_gateway import prompt_templates
from platform_core.model_gateway.doctype.naming import UUIDNamedDocument

TEMPLATE_DOCTYPE = prompt_templates.DOCTYPE
UNIQUE_FIELDS = ("template_id", "locale", "version")


class PLTAIPromptTemplate(UUIDNamedDocument):
	def validate(self):
		self.template_id = (self.template_id or "").strip()
		if not prompt_templates.valid_template_id(self.template_id):
			frappe.throw(_("Enter a valid prompt template identifier.", context=TEMPLATE_DOCTYPE))
		raw_locale = getattr(self, "locale", None)
		if raw_locale is None or (isinstance(raw_locale, str) and not raw_locale.strip()):
			normalized_locale = prompt_templates.DEFAULT_LOCALE
		else:
			normalized_locale = prompt_templates.normalize_locale(raw_locale)
		if normalized_locale is None:
			frappe.throw(_("Enter a valid prompt template locale.", context=TEMPLATE_DOCTYPE))
		self.locale = normalized_locale
		parsed_version = cint(self.version)
		if not prompt_templates.valid_version(parsed_version):
			frappe.throw(_("Prompt template version must be at least 1.", context=TEMPLATE_DOCTYPE))
		self.version = parsed_version
		if self.status not in prompt_templates.STATUSES:
			frappe.throw(_("Select a valid prompt template status.", context=TEMPLATE_DOCTYPE))
		self.message_role = self.message_role or "system"
		if self.message_role not in prompt_templates.TEMPLATE_ROLES:
			frappe.throw(_("Select a valid prompt template message role.", context=TEMPLATE_DOCTYPE))
		if not isinstance(self.prompt_content, str) or not self.prompt_content.strip():
			frappe.throw(_("Enter prompt template content.", context=TEMPLATE_DOCTYPE))
		duplicate = frappe.get_all(
			TEMPLATE_DOCTYPE,
			filters={
				"template_id": self.template_id,
				"locale": self.locale,
				"version": self.version,
				"name": ("!=", self.name or ""),
			},
			fields=["name"],
			limit=1,
		)
		if duplicate:
			frappe.throw(_("This prompt template version already exists.", context=TEMPLATE_DOCTYPE))
		before = self.get_doc_before_save()
		if before is not None and getattr(before, "status", None) == prompt_templates.PUBLISHED:
			before_locale = (
				prompt_templates.normalize_locale(getattr(before, "locale", None))
				or prompt_templates.DEFAULT_LOCALE
			)
			if (
				self.template_id != getattr(before, "template_id", None)
				or self.locale != before_locale
				or self.version != cint(getattr(before, "version", 0))
				or self.message_role != getattr(before, "message_role", None)
				or self.prompt_content != getattr(before, "prompt_content", None)
				or self.status == prompt_templates.DRAFT
			):
				frappe.throw(
					_("A published prompt template version cannot be modified.", context=TEMPLATE_DOCTYPE)
				)


def _has_equivalent_mariadb_index():
	indexes = {}
	for row in frappe.db.sql(
		"""select INDEX_NAME, SEQ_IN_INDEX, COLUMN_NAME, SUB_PART
		   from information_schema.STATISTICS
		   where TABLE_SCHEMA = database() and TABLE_NAME = %s and NON_UNIQUE = 0""",
		(f"tab{TEMPLATE_DOCTYPE}",),
	):
		index_name, position, column, prefix = row
		indexes.setdefault(index_name, {})[position] = column if prefix is None else None
	return any(
		tuple(fields[position] for position in sorted(fields)) == UNIQUE_FIELDS for fields in indexes.values()
	)


def on_doctype_update():
	if frappe.db.db_type == "mariadb" and _has_equivalent_mariadb_index():
		return
	database_key = sha256(frappe.db.cur_db_name.encode()).hexdigest()[:32]
	frappe.db.add_unique(
		TEMPLATE_DOCTYPE,
		list(UNIQUE_FIELDS),
		constraint_name=f"unique_prompt_template_locale_{database_key}",
	)
