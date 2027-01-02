# SPDX-License-Identifier: MIT
"""Selective approval of model changes across several fields."""

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai import policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.ai.field_parts.access import (
	writable,
)
from platform_core.ai.field_parts.meta import (
	_permitted,
	get_meta,
	is_personal,
)
from platform_core.ai.field_parts.references import (
	_find_meta_field,
)
from platform_core.ai.field_parts.type_policy import (
	FieldPolicyService,
	field_policy_service,
)

if TYPE_CHECKING:
	from frappe.model.meta import Meta

CHANGE_PENDING = "pending"
CHANGE_ACCEPTED = "accepted"
CHANGE_REJECTED = "rejected"
CHANGE_STATUSES = frozenset({CHANGE_PENDING, CHANGE_ACCEPTED, CHANGE_REJECTED})
MAX_CHANGE_FIELDS = 50
MAX_CHANGE_TEXT = 4096
SCALAR_CHANGE_CATEGORIES = frozenset({"text", "number", "boolean", "choice", "temporal", "reference"})
# A reject reason is a fixed code. Free text could carry content, so it is never accepted.
REJECT_REASONS = frozenset({"incorrect", "not_needed", "unsafe", "personal_data", "other"})
REJECT_REASON_UNSPECIFIED = "unspecified"
MODEL_VERSION_UNKNOWN = "unknown"
# A model version is a short identifier from the model gateway, never message content.
MODEL_VERSION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,139}")
FIELD_CHANGE_TOOL = "field_change"


def record_field_decision(entry: dict[str, Any]) -> str:
	"""Write one field decision to the "AI Action Log". Return the log row name.

	The row keeps only permitted information: record, field id, decision type, reject reason
	code and model version. The proposed value and its digest are never written.
	"""
	from platform_core.ai import access

	accepted = entry["status"] == CHANGE_ACCEPTED
	return access.record(
		"approve" if accepted else "reject",
		decision="allowed",
		tool=FIELD_CHANGE_TOOL,
		tool_class="write",
		target_doctype=entry["doctype"],
		target_name=entry["name"],
		target_field=entry["field"],
		reject_reason=None if accepted else entry["reject_reason"],
		model_version=entry["model_version"],
	)


def save_field_changes(doctype: str, name: str, changes: dict[str, Any], expected_version: str) -> str:
	"""Write the accepted field changes to the record in one save. Return the new version.

	This is the only record update request of the selective approval flow. The record is loaded
	under a row lock. The user's write permission is queried again on the locked record, so a
	permission removed before the approval stops the write. Field write rules are read again after
	the lock, so a field that turned read-only while the user approved is not written. A record
	that changed since the offer is refused. Frappe's own `save` runs the normal DocType validation.
	"""
	record = frappe.get_doc(doctype, name, for_update=True)
	if not frappe.has_permission(doctype, ptype="write", doc=record):
		raise ToolDenied("permission", _("You do not have permission for this action.", context=CONTEXT))
	closed = sorted(set(changes) - writable(get_meta(doctype)))
	if closed:
		raise ToolDenied(
			"field_not_permitted", _("You may not write field {0}.", context=CONTEXT).format(closed[0])
		)
	if str(getattr(record, "modified", "")) != expected_version:
		raise ToolDenied("stale_record", _("The record changed. Review the changes again.", context=CONTEXT))
	record.update(changes)
	record.save()
	return str(getattr(record, "modified", ""))


class FieldChangeApprovalService:
	"""Offer model changes for several fields and apply only the ones the user accepts.

	Changes are kept apart by field id. An offer never changes the record. A decision sends one
	update request with the accepted changes only. Changes left out of the decision stay pending.
	When nothing is accepted, no update request is made. Field values are never logged.
	Every accepted or rejected field gets one audit row with its decision, reject reason code
	and model version. Pending fields get no audit row.
	"""

	def __init__(
		self,
		policies: FieldPolicyService,
		record_writer: Callable[..., str],
		decision_recorder: Callable[[dict[str, Any]], str],
	):
		if policies is None or not callable(getattr(policies, "assign", None)):
			raise TypeError("FieldChangeApprovalService requires a field policy service.")
		if not callable(record_writer):
			raise TypeError("FieldChangeApprovalService requires a callable record writer.")
		if not callable(decision_recorder):
			raise TypeError("FieldChangeApprovalService requires a callable decision recorder.")
		self._policies = policies
		self._record_writer = record_writer
		self._decision_recorder = decision_recorder

	def offer(self, doc, proposed_changes: dict[str, Any], model_version: Any = None) -> dict[str, Any]:
		if not isinstance(proposed_changes, dict) or not 0 < len(proposed_changes) <= MAX_CHANGE_FIELDS:
			raise ToolDenied("invalid_arguments", _("Send between 1 and 50 field changes.", context=CONTEXT))
		version_id = self._model_version(MODEL_VERSION_UNKNOWN if model_version is None else model_version)
		meta = self._check_record(doc)
		changes = []
		for fieldname, proposed in proposed_changes.items():
			self._check_change(meta, fieldname, proposed)
			changes.append({"field": fieldname, "proposed": proposed, "status": CHANGE_PENDING})
		return {
			"doctype": meta.name,
			"version": str(doc.modified),
			"model_version": version_id,
			"changes": changes,
		}

	def decide(self, doc, offer: dict[str, Any], accepted=(), rejected=(), reasons=None) -> dict[str, Any]:
		offered = self._offered_changes(offer)
		model_version = self._model_version(offer.get("model_version", MODEL_VERSION_UNKNOWN))
		accepted_ids = self._field_ids(accepted)
		rejected_ids = self._field_ids(rejected)
		reject_reasons = self._reject_reasons(reasons, rejected_ids)
		if accepted_ids & rejected_ids:
			raise ToolDenied(
				"invalid_arguments", _("A field cannot be accepted and rejected together.", context=CONTEXT)
			)
		if not (accepted_ids | rejected_ids) <= set(offered):
			raise ToolDenied(
				"invalid_arguments", _("The decision names a field that was not offered.", context=CONTEXT)
			)
		version = offer.get("version")
		if not isinstance(version, str) or str(doc.modified) != version:
			raise ToolDenied(
				"stale_record", _("The record changed. Review the changes again.", context=CONTEXT)
			)
		meta = self._check_record(doc)
		for fieldname in accepted_ids:
			self._check_change(meta, fieldname, offered[fieldname])
		if accepted_ids:
			selected = {fieldname: offered[fieldname] for fieldname in offered if fieldname in accepted_ids}
			version = self._record_writer(meta.name, doc.name, selected, version)
		decided = []
		audit = []
		for fieldname, proposed in offered.items():
			change = {"field": fieldname, "proposed": proposed}
			if fieldname in accepted_ids:
				change["status"] = CHANGE_ACCEPTED
			elif fieldname in rejected_ids:
				change["status"] = CHANGE_REJECTED
				change["reject_reason"] = reject_reasons[fieldname]
			else:
				change["status"] = CHANGE_PENDING
			decided.append(change)
			if change["status"] != CHANGE_PENDING:
				audit.append(
					self._decision_recorder(
						{
							"doctype": meta.name,
							"name": doc.name,
							"field": fieldname,
							"status": change["status"],
							"reject_reason": change.get("reject_reason"),
							"model_version": model_version,
						}
					)
				)
		return {
			"doctype": meta.name,
			"version": version,
			"model_version": model_version,
			"changes": decided,
			"audit": audit,
		}

	@staticmethod
	def _model_version(candidate: Any) -> str:
		if not isinstance(candidate, str) or not MODEL_VERSION_PATTERN.fullmatch(candidate):
			raise ToolDenied("invalid_arguments", _("The model version is not valid.", context=CONTEXT))
		return candidate

	@staticmethod
	def _reject_reasons(reasons: Any, rejected_ids: set[str]) -> dict[str, str]:
		if reasons is None:
			reasons = {}
		if not isinstance(reasons, dict) or not set(reasons) <= rejected_ids:
			raise ToolDenied(
				"invalid_arguments", _("Give a reject reason only for a rejected field.", context=CONTEXT)
			)
		if not all(isinstance(code, str) and code in REJECT_REASONS for code in reasons.values()):
			raise ToolDenied("invalid_arguments", _("The reject reason is not valid.", context=CONTEXT))
		return {fieldname: reasons.get(fieldname, REJECT_REASON_UNSPECIFIED) for fieldname in rejected_ids}

	@staticmethod
	def _field_ids(fieldnames) -> set[str]:
		if isinstance(fieldnames, str) or not isinstance(fieldnames, (list, tuple, set, frozenset)):
			raise ToolDenied("invalid_arguments", _("Send the field ids as a list.", context=CONTEXT))
		if not all(isinstance(fieldname, str) for fieldname in fieldnames):
			raise ToolDenied("invalid_arguments", _("Send the field ids as a list.", context=CONTEXT))
		return set(fieldnames)

	@staticmethod
	def _offered_changes(offer: Any) -> dict[str, Any]:
		changes = offer.get("changes") if isinstance(offer, dict) else None
		if not isinstance(changes, list) or not 0 < len(changes) <= MAX_CHANGE_FIELDS:
			raise ToolDenied("invalid_arguments", _("The offer has no valid changes.", context=CONTEXT))
		offered: dict[str, Any] = {}
		for change in changes:
			fieldname = change.get("field") if isinstance(change, dict) else None
			if (
				not isinstance(fieldname, str)
				or fieldname in offered
				or "proposed" not in change
				or change.get("status") != CHANGE_PENDING
			):
				raise ToolDenied("invalid_arguments", _("The offer has no valid changes.", context=CONTEXT))
			offered[fieldname] = change["proposed"]
		return offered

	@staticmethod
	def _check_record(doc) -> "Meta":
		doctype = getattr(doc, "doctype", None)
		if frappe.session.user == "Guest" or not isinstance(doctype, str) or not doctype:
			raise ToolDenied("permission", _("Authentication required", context=CONTEXT))
		if doctype in policy.READ_BLOCKED | policy.WRITE_BLOCKED | policy.ADMIN_DOCTYPES:
			raise ToolDenied(
				"blocked_doctype",
				_("DocType {0} is closed to AI write tools.", context=CONTEXT).format(doctype),
			)
		if not frappe.has_permission(doctype, ptype="read", doc=doc) or not frappe.has_permission(
			doctype, ptype="write", doc=doc
		):
			raise ToolDenied("permission", _("You do not have permission for this action.", context=CONTEXT))
		meta = get_meta(doctype)
		if policy.is_closed_by_app(doctype) or policy.is_framework_doctype(meta) or meta.istable:
			raise ToolDenied(
				"blocked_doctype",
				_("DocType {0} is closed to AI write tools.", context=CONTEXT).format(doctype),
			)
		return meta

	def _check_change(self, meta: "Meta", fieldname: Any, proposed: Any) -> None:
		field = (
			_find_meta_field(meta, fieldname)
			if isinstance(fieldname, str) and fieldname.isidentifier()
			else None
		)
		if field is None:
			raise ToolDenied("invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(fieldname))
		denied = ToolDenied(
			"field_not_permitted", _("You may not write field {0}.", context=CONTEXT).format(fieldname)
		)
		if (
			policy.is_secret_field(field)
			or is_personal(field)
			or bool(getattr(field, "hidden", False))
			or bool(getattr(field, "read_only", False))
		):
			raise denied
		rule = self._policies.classifier.classify(getattr(field, "fieldtype", None))
		if rule.category not in SCALAR_CHANGE_CATEGORIES:
			raise denied
		assigned = self._policies.assign(
			meta.name,
			field,
			can_read_field=fieldname in _permitted(meta, "read", None),
			can_write_field=fieldname in _permitted(meta, "write", None),
		)
		if not assigned.outbound_allowed or not set(rule.write_capabilities) & set(assigned.capabilities):
			raise denied
		if not (
			proposed is None
			or isinstance(proposed, (bool, int, float))
			or (isinstance(proposed, str) and len(proposed) <= MAX_CHANGE_TEXT)
		):
			raise ToolDenied(
				"invalid_arguments", _("Field {0} has an invalid value.", context=CONTEXT).format(fieldname)
			)


def field_change_approval_service() -> FieldChangeApprovalService:
	"""Build the production selective approval service with its injected collaborators."""
	return FieldChangeApprovalService(field_policy_service(), save_field_changes, record_field_decision)


def offer_field_changes(doc, proposed_changes: dict[str, Any], model_version: Any = None) -> dict[str, Any]:
	"""Offer model changes for several fields. Every change waits for the user's decision.

	`model_version` is the model id the gateway reported. A missing value is kept as "unknown".
	"""
	return field_change_approval_service().offer(doc, proposed_changes, model_version=model_version)


def decide_field_changes(
	doc, offer: dict[str, Any], accepted=(), rejected=(), reasons=None
) -> dict[str, Any]:
	"""Apply only the accepted changes of an offer. Rejected and undecided changes are not sent.

	`reasons` maps a rejected field id to a fixed reject reason code. Each decided field gets one
	audit row without its value.
	"""
	return field_change_approval_service().decide(
		doc, offer, accepted=accepted, rejected=rejected, reasons=reasons
	)
