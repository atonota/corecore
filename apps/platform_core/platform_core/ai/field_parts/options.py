# SPDX-License-Identifier: MIT
"""Select options: the defined option list and the gateway option suggestion."""

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai import policy
from platform_core.ai.errors import CONTEXT, ToolDenied

if TYPE_CHECKING:
	pass

from platform_core.ai.field_parts.access import (
	readable,
	writable,
)
from platform_core.ai.field_parts.meta import (
	get_meta,
	is_personal,
)
from platform_core.ai.field_parts.type_policy import (
	FieldPolicyService,
	field_policy_service,
)


class InvalidSelectOptionError(ValueError):
	"""Raised when a proposed Select code is absent from the field's defined option list."""


@dataclass(frozen=True, slots=True)
class SelectOption:
	"""One defined Select option code paired with its localized display label."""

	code: str
	label: str

	def as_choice(self) -> dict[str, str]:
		return {"value": self.code, "label": self.label}


def _translate_option_label(option_code: str, doctype: str) -> str:
	return str(frappe._(option_code, context=doctype))


class SelectOptionCatalog:
	"""Read current Select option codes and localized labels from live DocType definitions."""

	def __init__(self, meta_reader=None, translator=None):
		if meta_reader is not None and not callable(meta_reader):
			raise TypeError("SelectOptionCatalog meta_reader must be callable.")
		if translator is not None and not callable(translator):
			raise TypeError("SelectOptionCatalog translator must be callable.")
		self._meta_reader = get_meta if meta_reader is None else meta_reader
		self._translator = _translate_option_label if translator is None else translator

	@staticmethod
	def allows_blank(field) -> bool:
		if bool(getattr(field, "reqd", False)):
			return False
		raw_options = getattr(field, "options", None)
		if not isinstance(raw_options, str):
			return False
		return "" in [line.rstrip("\r") for line in raw_options.split("\n")]

	def options_of(self, doctype: str, field) -> tuple[SelectOption, ...]:
		if getattr(field, "fieldtype", None) != "Select":
			return ()
		raw_options = getattr(field, "options", None)
		if not isinstance(raw_options, str):
			return ()
		seen: set[str] = set()
		collected: list[SelectOption] = []
		for raw_line in raw_options.split("\n"):
			cleaned_code = raw_line.rstrip("\r")
			if not cleaned_code or cleaned_code in seen:
				continue
			seen.add(cleaned_code)
			collected.append(
				SelectOption(code=cleaned_code, label=self._translator(cleaned_code, doctype))
			)
		return tuple(collected)

	def read_current(self, doctype: str, fieldname: str) -> tuple[SelectOption, ...]:
		meta = self._meta_reader(doctype)
		target_field = meta.get_field(fieldname)
		if target_field is None or getattr(target_field, "fieldtype", None) != "Select":
			raise InvalidSelectOptionError("Field is not a Select field.")
		return self.options_of(doctype, target_field)


def _read_select_route() -> str | None:
	site_conf = getattr(frappe, "conf", None)
	if isinstance(site_conf, dict) or hasattr(site_conf, "get"):
		configured_route = site_conf.get("ai_select_suggestion_route")
		if isinstance(configured_route, str) and configured_route.strip():
			return configured_route.strip()
	return None


def _call_select_gateway(route: str, messages: list[dict[str, str]], schema: dict[str, Any]) -> dict[str, Any]:
	from platform_core.model_gateway.api import complete

	return complete(route, messages, schema=schema, limit=128)


class GatewayOptionSuggester:
	"""Request one candidate Select code through the model gateway when a route is configured."""

	def __init__(self, route_reader=None, gateway_caller=None):
		if route_reader is not None and not callable(route_reader):
			raise TypeError("GatewayOptionSuggester route_reader must be callable.")
		if gateway_caller is not None and not callable(gateway_caller):
			raise TypeError("GatewayOptionSuggester gateway_caller must be callable.")
		self._route_reader = _read_select_route if route_reader is None else route_reader
		self._gateway_caller = _call_select_gateway if gateway_caller is None else gateway_caller

	def is_configured(self) -> bool:
		configured_route = self._route_reader()
		return isinstance(configured_route, str) and bool(configured_route.strip())

	def suggest(
		self,
		doctype: str,
		fieldname: str,
		option_codes: tuple[str, ...],
		hint: str = "",
	) -> str | None:
		configured_route = self._route_reader()
		if not isinstance(configured_route, str) or not configured_route.strip() or not option_codes:
			return None
		bounded_hint = hint[:500] if isinstance(hint, str) else ""
		prompt_body = json.dumps(
			{
				"doctype": doctype,
				"field": fieldname,
				"allowed_options": list(option_codes),
				"hint": bounded_hint,
			},
			ensure_ascii=False,
		)
		reply_schema = {
			"type": "object",
			"additionalProperties": False,
			"required": ["option"],
			"properties": {"option": {"type": "string", "enum": list(option_codes)}},
		}
		gateway_reply = self._gateway_caller(
			configured_route.strip(),
			[{"role": "user", "content": prompt_body}],
			reply_schema,
		)
		reply_text = gateway_reply.get("text") if isinstance(gateway_reply, dict) else None
		if not isinstance(reply_text, str) or not reply_text.strip():
			raise InvalidSelectOptionError("Model reply did not carry an option code.")
		stripped_reply = reply_text.strip()
		if stripped_reply.startswith("{"):
			try:
				parsed_reply = json.loads(stripped_reply)
			except ValueError as parse_failure:
				raise InvalidSelectOptionError("Model reply is not valid JSON.") from parse_failure
			if not isinstance(parsed_reply, dict) or set(parsed_reply) != {"option"}:
				raise InvalidSelectOptionError("Model reply has an invalid option shape.")
			return parsed_reply["option"]
		return stripped_reply


class SelectOptionService:
	"""Constrain Select field AI suggestions and write proposals to the defined option list."""

	def __init__(
		self,
		catalog: SelectOptionCatalog,
		policy_service: FieldPolicyService,
		suggester=None,
	):
		if catalog is None or not callable(getattr(catalog, "options_of", None)):
			raise TypeError("SelectOptionService requires a catalog with options_of(doctype, field).")
		if policy_service is None or not callable(getattr(policy_service, "assign", None)):
			raise TypeError("SelectOptionService requires a policy_service with assign(...).")
		if suggester is not None and not callable(getattr(suggester, "suggest", None)):
			raise TypeError("SelectOptionService suggester must expose suggest(...).")
		self.catalog = catalog
		self.policy_service = policy_service
		self.suggester = suggester

	def current_options(self, doctype: str, field) -> tuple[SelectOption, ...]:
		return self.catalog.options_of(doctype, field)

	def match(self, doctype: str, field, candidate_code: Any) -> SelectOption:
		if type(candidate_code) is not str or not candidate_code:
			raise InvalidSelectOptionError("Suggested option is not in the defined list.")
		for defined_option in self.catalog.options_of(doctype, field):
			if defined_option.code == candidate_code:
				return defined_option
		raise InvalidSelectOptionError("Suggested option is not in the defined list.")

	def check_write_option(self, doctype: str, field, submitted: Any) -> SelectOption | None:
		if getattr(field, "fieldtype", None) != "Select":
			return None
		if submitted in ("", None) and self.catalog.allows_blank(field):
			return None
		try:
			return self.match(doctype, field, submitted)
		except InvalidSelectOptionError:
			raise ToolDenied(
				"invalid_arguments",
				_("Field {0} accepts only a defined option.", context=CONTEXT).format(field.fieldname),
			) from None

	def _authorize_select_field(self, doc, fieldname: str):
		doctype = getattr(doc, "doctype", "")
		if (
			not isinstance(doctype, str)
			or not doctype
			or frappe.session.user == "Guest"
			or doctype in policy.READ_BLOCKED | policy.WRITE_BLOCKED | policy.ADMIN_DOCTYPES
		):
			raise PermissionError("Field is closed to option suggestions.")
		if not frappe.has_permission(doctype, ptype="read", doc=doc) or not frappe.has_permission(
			doctype, ptype="write", doc=doc
		):
			raise PermissionError("Field is closed to option suggestions.")
		meta = get_meta(doctype)
		if policy.is_closed_by_app(doctype) or policy.is_framework_doctype(meta) or meta.istable:
			raise PermissionError("Field is closed to option suggestions.")
		target_field = meta.get_field(fieldname)
		if (
			target_field is None
			or getattr(target_field, "fieldtype", None) != "Select"
			or bool(getattr(target_field, "hidden", False))
			or bool(getattr(target_field, "read_only", False))
			or policy.is_secret_field(target_field)
			or is_personal(target_field)
		):
			raise PermissionError("Field is closed to option suggestions.")
		if fieldname not in readable(meta) or fieldname not in writable(meta):
			raise PermissionError("Field is closed to option suggestions.")
		assigned = self.policy_service.assign(
			doctype,
			target_field,
			can_read_field=True,
			can_write_field=True,
		)
		if (
			not assigned.outbound_allowed
			or "classify" not in assigned.capabilities
			or "propose" not in assigned.capabilities
		):
			raise PermissionError("Field is closed to option suggestions.")
		site_conf = getattr(frappe, "conf", None)
		sdk_config = site_conf.get("sdk_ai_fields") if hasattr(site_conf, "get") else None
		allowed_fields = sdk_config.get(doctype, []) if isinstance(sdk_config, dict) else []
		if not isinstance(allowed_fields, list) or fieldname not in allowed_fields:
			raise PermissionError("Field is closed to option suggestions.")
		return doctype, target_field

	def suggest(
		self,
		doc,
		fieldname: str,
		expected_version: str,
		*,
		hint: str = "",
	) -> dict[str, Any]:
		if not isinstance(expected_version, str) or not expected_version or str(doc.modified) != expected_version:
			raise ValueError("Document version changed.")
		if not isinstance(fieldname, str) or not fieldname:
			raise ValueError("Field name is required.")
		doctype, target_field = self._authorize_select_field(doc, fieldname)
		defined_options = self.catalog.options_of(doctype, target_field)
		if not defined_options:
			raise PermissionError("Field has no defined options.")
		suggester_ready = self.suggester is not None and (
			not callable(getattr(self.suggester, "is_configured", None)) or self.suggester.is_configured()
		)
		if not suggester_ready:
			return {
				"type": "field",
				"field": fieldname,
				"editable": True,
				"mode": "manual",
				"choices": [defined_option.as_choice() for defined_option in defined_options],
			}
		raw_candidate = self.suggester.suggest(
			doctype,
			fieldname,
			tuple(defined_option.code for defined_option in defined_options),
			hint,
		)
		if raw_candidate is None:
			return {
				"type": "field",
				"field": fieldname,
				"editable": True,
				"mode": "manual",
				"choices": [defined_option.as_choice() for defined_option in defined_options],
			}
		if str(doc.modified) != expected_version:
			raise ValueError("Document version changed.")
		refreshed_doctype, refreshed_field = self._authorize_select_field(doc, fieldname)
		refreshed_options = self.catalog.options_of(refreshed_doctype, refreshed_field)
		candidate_code = (
			raw_candidate["option"]
			if isinstance(raw_candidate, dict) and set(raw_candidate) == {"option"}
			else raw_candidate
		)
		matched = self.match(refreshed_doctype, refreshed_field, candidate_code)
		return {
			"type": "option-preview",
			"field": fieldname,
			"option": matched.code,
			"label": matched.label,
			"choices": [defined_option.as_choice() for defined_option in refreshed_options],
			"version": expected_version,
		}


def select_option_service(suggester=None) -> SelectOptionService:
	"""Build the production Select option service with its injected collaborators."""
	return SelectOptionService(
		SelectOptionCatalog(),
		field_policy_service(),
		GatewayOptionSuggester() if suggester is None else suggester,
	)
