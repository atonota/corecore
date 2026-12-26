# SPDX-License-Identifier: AGPL-3.0
"""CC-P202: HTTP endpoints for billing operator bank transfers and credit allocation."""

from decimal import Decimal

import frappe
from frappe import _

from press_tr.press_billing.ops import (
	BALANCE_TRANSACTION_DOCTYPE,
	BANK_TRANSFER_DOCTYPE,
	BankReferenceConflictError,
	FrappeBillingLedger,
	OperatorAuthorizer,
	OperatorBillingService,
	require_team_name,
)
from press_tr.press_identity import operators

__all__ = ["BankReferenceConflictError", "allocate_credit", "record_bank_transfer"]


@frappe.whitelist(methods=["POST"])
def record_bank_transfer(
	team: str | None = None,
	amount: str | int | float | Decimal | None = None,
	bank_account: str | None = None,
	bank_reference: str | None = None,
	reason: str | None = None,
	currency: str | None = None,
) -> dict:
	"""Record one received bank transfer for a team and add its credit once."""
	authorizer = OperatorAuthorizer(frappe, operators)
	operator_user = authorizer.require_billing_operator()
	team_name = require_team_name(team)
	team_document = frappe.get_doc("Team", team_name)
	team_document.check_permission("read")
	if (
		not frappe.has_permission(BANK_TRANSFER_DOCTYPE, "read")
		or not frappe.has_permission(BANK_TRANSFER_DOCTYPE, "create")
		or not frappe.has_permission(BANK_TRANSFER_DOCTYPE, "write")
		or not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "create")
		or not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "submit")
	):
		frappe.throw(
			_("Financial changes require a billing operator.", context="press_tr"),
			frappe.PermissionError,
		)
	service = OperatorBillingService(authorizer, FrappeBillingLedger(frappe))
	return service.record_bank_transfer(
		operator_user=operator_user,
		team_document=team_document,
		amount=amount,
		bank_account=bank_account,
		bank_reference=bank_reference,
		reason=reason,
		currency=currency,
	)


@frappe.whitelist(methods=["POST"])
def allocate_credit(
	team: str | None = None,
	amount: str | int | float | Decimal | None = None,
	source: str | None = None,
	reason: str | None = None,
) -> dict:
	"""Allocate positive credit to a team with an explicit source and mandatory reason."""
	authorizer = OperatorAuthorizer(frappe, operators)
	operator_user = authorizer.require_billing_operator()
	team_name = require_team_name(team)
	team_document = frappe.get_doc("Team", team_name)
	team_document.check_permission("read")
	if not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "create") or not frappe.has_permission(
		BALANCE_TRANSACTION_DOCTYPE, "submit"
	):
		frappe.throw(
			_("Financial changes require a billing operator.", context="press_tr"),
			frappe.PermissionError,
		)
	service = OperatorBillingService(authorizer, FrappeBillingLedger(frappe))
	return service.allocate_credit(
		operator_user=operator_user,
		team_document=team_document,
		amount=amount,
		source=source,
		reason=reason,
	)
